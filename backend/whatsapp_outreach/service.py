"""Prospective Salla jobs, consent, fresh preflight and one-attempt sending."""
from __future__ import annotations

import hashlib
import os
import re
import secrets
from datetime import datetime, timedelta, timezone

from customer_identity import decrypt_private_payload, encrypt_private_payload
from salla_integration.crypto import decrypt_token

from .policy import (
    MESSAGE_ALLOWANCE_HALALAS, RATE_VALID_UNTIL, STOP_PAYLOAD,
    customer_key, link_suffix, message_body, phone,
)
from .provider import MetaProvider, ProviderUnavailable, identifier
from .store import OutreachStore, _utc, aware, riyadh_day


def utcnow():
    return datetime.now(timezone.utc)


def mapping(value):
    return value if isinstance(value, dict) else {}


def timestamp(value):
    if isinstance(value, datetime):
        return _utc(value)
    from salla_integration.abandoned_carts import parse_salla_datetime
    parsed = parse_salla_datetime(value)
    if parsed is None:
        raise ValueError("event_timestamp_invalid")
    return aware(parsed)


def ingress_ready():
    return (os.getenv("MEZAN_WHATSAPP_INGRESS_ENABLED", "").lower() in {"1", "true", "yes", "on"}
            and bool(os.getenv("MEZAN_WHATSAPP_APP_SECRET", ""))
            and bool(os.getenv("MEZAN_WHATSAPP_WEBHOOK_VERIFY_TOKEN", "")))


def current_release():
    # The application already validates/caches its complete governed source
    # manifest at boot. This performs no new hashing, DB or provider request.
    from release_identity import release_health_payload
    release = release_health_payload().get("release", {})
    sha = release.get("source_git_sha")
    if (release.get("verified_identity_available") is True
            and release.get("backend_runtime_source_verified") is True
            and release.get("frontend_build_verified") is True
            and release.get("branch") == "hotfix/prod-snap-meta-final"
            and isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{40}", sha)):
        return sha
    return None


class Resources:
    def __init__(self, db):
        self.db = db

    async def details(self, owner, kind, resource_id, *, merchant_id):
        identifier(resource_id)
        binding = await self.db.salla_integrations.find_one({"user_id": owner}, {"store_id": 1})
        if not binding or str(binding.get("store_id")) != str(merchant_id):
            raise ValueError("salla_store_binding_changed")
        from salla_integration.service import call_salla
        if kind == "cart":
            from salla_integration.abandoned_carts import require_carts_read
            await require_carts_read(self.db, owner)
        path = f"/carts/abandoned/{resource_id}" if kind == "cart" else f"/orders/{resource_id}"
        result = await call_salla(self.db, owner, "GET", path)
        if result.get("success") is not True or not isinstance(result.get("data"), dict):
            raise ValueError("salla_detail_unverified")
        return result["data"]


class OutreachService:
    def __init__(self, db, *, clock=utcnow, provider_factory=MetaProvider, resources=None, release_reader=None):
        self.db = db
        self.store = OutreachStore(db)
        self.clock = clock
        self.provider_factory = provider_factory
        self.resources = resources or Resources(db)
        self.release_reader = release_reader or current_release

    async def consent(self, owner, recipient, *, granted, source):
        recipient = phone(recipient)
        if type(granted) is not bool or not isinstance(source, str) or not 3 <= len(source.strip()) <= 500:
            raise ValueError("explicit_consent_evidence_required")
        key = customer_key(owner, recipient)
        now = aware(self.clock())
        await self.store.rows.update_one(
            {"_id": f"consent:{owner}:{key}"},
            {"$set": {"kind": "consent", "owner": owner, "customer_key": key,
                      "granted": granted, "updated_at": now,
                      "proof_ciphertext": encrypt_private_payload({"source": source.strip(), "recorded_at": now.isoformat()})}},
            upsert=True,
        )
        return {"saved": True, "granted": granted}

    async def _consented(self, owner, key):
        result = await self.store.rows.find_one({"_id": f"consent:{owner}:{key}", "granted": True})
        return bool(result and _utc(result["updated_at"]) >= aware(self.clock()) - timedelta(days=365))

    async def capture_verified_salla(self, owner, event):
        """Internal hook only, after the existing signed owner verification.

        It queues metadata/private ciphertext. It never sends from a webhook,
        imports historical carts, interprets AI output, or grants consent.
        """
        settings = await self.store.settings(owner) or {}
        if not settings.get("enabled") or str(event.get("merchant")) != str(settings.get("merchant_id")):
            return False
        name = event.get("event")
        if name not in {"abandoned.cart", "abandoned.cart.updated", "abandoned.cart.status.changed", "order.status.updated"}:
            return False
        now = aware(self.clock())
        observed = timestamp(event.get("created_at"))
        active = _utc(settings["active_since"])
        if observed < active or observed > now + timedelta(minutes=5):
            return False
        raw = mapping(event.get("data"))
        kind = "cart" if name.startswith("abandoned.") else "review"
        raw = mapping(raw.get("cart" if kind == "cart" else "order")) or raw
        if not settings.get(kind + "_enabled", True):
            return False
        if kind == "cart":
            if raw.get("created_at") and timestamp(raw.get("created_at")) < active:
                return False
        elif not delivered(raw):
            return False
        customer = mapping(raw.get("customer"))
        recipient = (phone(customer.get("mobile") or customer.get("phone"), customer.get("mobile_code"))
                     if customer.get("mobile") or customer.get("phone") else None)
        key = customer_key(owner, recipient) if recipient else "unresolved"
        resource = identifier(str(raw.get("id") or ""))
        job_id = kind + ":" + hashlib.sha256(resource.encode()).hexdigest()
        delay = settings.get(kind + "_delay_minutes", 120 if kind == "cart" else 2880)
        return await self.store.enqueue(
            owner, job_id=job_id, kind=kind, customer_key=key, resource_id=resource,
            payload_ciphertext=encrypt_private_payload({"recipient": recipient}),
            observed_at=observed, due_at=observed + timedelta(minutes=delay),
            activation_id=settings["activation_id"],
        )

    async def activate(self, owner, *, version, enabled):
        settings = await self.store.settings(owner) or {}
        if type(version) is not int or settings.get("version") != version:
            raise ValueError("settings_changed")
        if enabled:
            release_sha = self.release_reader()
            if not release_sha:
                raise ValueError("verified_release_required")
            if not settings.get("token_ciphertext") or not settings.get("channel_id"):
                raise ValueError("verified_whatsapp_connection_required")
            if not settings.get("callback_verified_at"):
                raise ValueError("verified_inbound_callback_required")
            if not ingress_ready():
                raise ValueError("verified_inbound_callback_required")
            if aware(self.clock()) >= RATE_VALID_UNTIL:
                raise ValueError("pricing_review_required")
            provider = self.provider_factory(decrypt_token(settings["token_ciphertext"]))
            await provider.binding(settings["waba_id"], settings["phone_number_id"])
            approved = []
            for kind in ("cart", "review"):
                if settings.get(kind + "_enabled", True):
                    approved.append(await provider.approved_template(settings, kind))
            if not any(approved):
                raise ValueError("approved_template_required")
        await self.store.set_enabled(owner, version=version, enabled=enabled, now=self.clock(),
                                     release_sha=release_sha if enabled else None)

    async def _defer(self, job, reason, *, hours=1):
        # This path is reachable only before any reservation/provider POST.
        await self.store.finish(job, state="queued", reason=reason, now=self.clock(),
                                extra={"due_at": self.clock() + timedelta(hours=hours)})

    async def process_one(self, owner):
        job = await self.store.claim(owner, now=self.clock())
        if not job:
            return "idle"
        reserved = False
        try:
            now = aware(self.clock())
            settings = await self.store.settings(owner) or {}
            if (not settings.get("enabled") or not settings.get("active_since")
                    or _utc(job["activation_at"]) != _utc(settings["active_since"])
                    or job.get("activation_id") != settings.get("activation_id")
                    or not settings.get(job["template_kind"] + "_enabled", True)):
                raise ValueError("automation_paused_or_reactivated")
            if now >= RATE_VALID_UNTIL:
                await self._defer(job, "pricing_review_required", hours=24)
                return "held"
            if now - _utc(job["observed_at"]) > timedelta(days=7):
                raise ValueError("job_expired")
            if not settings.get("callback_verified_at") or not ingress_ready():
                await self._defer(job, "verified_inbound_callback_required")
                return "held"
            if not self.release_reader() or self.release_reader() != settings.get("active_release_sha"):
                await self._defer(job, "verified_release_required")
                return "held"
            used = settings.get("days", {}).get(riyadh_day(now), {}).get("reserved", 0)
            if used + MESSAGE_ALLOWANCE_HALALAS > settings.get("daily_limit_halalas", 0):
                await self._defer(job, "daily_limit_or_settings_changed")
                return "held"
            payload = decrypt_private_payload(job["payload_ciphertext"])
            recipient = phone(payload["recipient"]) if payload.get("recipient") else None
            provider = self.provider_factory(decrypt_token(settings["token_ciphertext"]))
            kind = job["template_kind"]
            await provider.binding(settings["waba_id"], settings["phone_number_id"])
            if not await provider.approved_template(settings, kind):
                await self._defer(job, "template_not_approved")
                return "held"
            details = await self.resources.details(owner, kind, job["resource_id"], merchant_id=settings["merchant_id"])
            if str(details.get("id")) != job["resource_id"]:
                raise ValueError("resource_identity_changed")
            customer = mapping(details.get("customer"))
            actual = phone(customer.get("mobile") or customer.get("phone"), customer.get("mobile_code"))
            if recipient and actual != recipient:
                raise ValueError("resource_recipient_changed")
            recipient = actual
            key = customer_key(owner, recipient)
            if job["customer_key"] not in {"unresolved", key}:
                raise ValueError("resource_recipient_changed")
            if not await self._consented(owner, key):
                raise ValueError("recipient_not_consented")
            urls = mapping(details.get("urls"))
            if kind == "cart":
                if details.get("status") != "active" or details.get("purchased") is True:
                    raise ValueError("cart_not_active")
                if timestamp(details.get("created_at")) < _utc(settings["active_since"]):
                    raise ValueError("cart_predates_activation")
                url = details.get("checkout_url")
            else:
                if not delivered(details) or details.get("is_rated") is True:
                    raise ValueError("order_not_eligible_for_review")
                url = details.get("review_url") or urls.get("rating") or urls.get("review")
                if not url:
                    await self._defer(job, "private_order_review_link_required", hours=6)
                    return "held"
            suffix = link_suffix(url, settings["store_origin"])
            names = str(customer.get("first_name") or customer.get("name") or "عميلنا").strip().split()
            first = names[0][:80] if names else "عميلنا"
            body = message_body(kind, recipient=recipient, first_name=first, suffix=suffix,
                                order_number=details.get("reference_id") or details.get("order_number") or "")
            now = aware(self.clock())
            if now >= RATE_VALID_UNTIL or not await self._consented(owner, key):
                raise ValueError("send_authorization_changed")
            reserved = await self.store.reserve(owner, job_id=job["job_id"],
                cost_halalas=MESSAGE_ALLOWANCE_HALALAS, now=now, required_version=settings["version"])
            if not reserved:
                await self._defer(job, "daily_limit_or_settings_changed")
                return "held"
            callback_key = secrets.token_hex(24)
            result = await self.store.rows.update_one(
                {"_id": job["_id"], "owner": owner, "state": "checking"},
                {"$set": {"state": "dispatching", "callback_key": callback_key,
                          "customer_key": key, "reserved_at": now,
                          "reserved_halalas": MESSAGE_ALLOWANCE_HALALAS}},
            )
            if result.modified_count != 1:
                raise ValueError("dispatch_claim_changed")
            body["biz_opaque_callback_data"] = callback_key
            if aware(self.clock()) >= RATE_VALID_UNTIL:
                raise ValueError("pricing_review_required")
            result = await provider.send_once(settings["phone_number_id"], body)
            await self.store.finish(job, state=result["state"], reason=result["reason"], now=self.clock(),
                extra={k: v for k, v in result.items() if k not in {"state", "reason"}})
            return result["state"]
        except ProviderUnavailable:
            if not reserved:
                await self._defer(job, "provider_preflight_unavailable")
                return "held"
            await self.store.finish(job, state="uncertain", reason="provider_ack_unknown", now=self.clock())
            return "uncertain"
        except ValueError as exc:
            # Reasons are local fixed codes, never provider bodies/customer data.
            reason = str(exc) if str(exc) in SAFE_REASONS else "preflight_unverified"
            await self.store.finish(job, state="uncertain" if reserved else "skipped", reason=reason, now=self.clock())
            return "uncertain" if reserved else "skipped"
        except Exception:
            # Includes persistence failure after provider acceptance. Keep the
            # durable claim and reservation; do not automatically resend.
            if not reserved:
                await self._defer(job, "preflight_unavailable")
                return "held"
            await self.store.finish(job, state="uncertain", reason="dispatch_outcome_unknown", now=self.clock())
            return "uncertain"


def delivered(details):
    status = details.get("status")
    status = status.get("slug") if isinstance(status, dict) else status
    if status in {"canceled", "cancelled", "refunded", "partially_refunded", "returned"}:
        return False
    if status == "delivered":
        return True
    shipments = details.get("shipments")
    return bool(isinstance(shipments, list) and shipments
                and all(isinstance(s, dict) and s.get("status") == "delivered" for s in shipments))


SAFE_REASONS = frozenset({
    "automation_paused_or_reactivated", "job_expired", "recipient_not_consented",
    "resource_identity_changed", "resource_recipient_changed", "cart_not_active",
    "order_not_eligible_for_review", "send_authorization_changed", "dispatch_claim_changed",
    "private_link_origin_mismatch", "private_link_missing", "per_customer_link_required",
    "recipient_market_not_priced", "order_number_missing",
    "cart_predates_activation",
    "salla_store_binding_changed",
})
