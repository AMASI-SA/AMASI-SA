"""Tenant-scoped Mongo state. Reservations and the limit share one document.

Reservations are conservative: failed/uncertain sends never free money for a
second attempt. The UI labels this as a reserved allowance, not a Meta bill.
"""
from __future__ import annotations

import re
import secrets
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

COLLECTION = "mezan_whatsapp_outreach_v1"
DEFAULT_LIMIT_HALALAS = 1000
MAX_LIMIT_HALALAS = 100_000
RIYADH = ZoneInfo("Asia/Riyadh")


def aware(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError("aware_timestamp_required")
    return value.astimezone(timezone.utc)


def riyadh_day(now: datetime) -> str:
    return aware(now).astimezone(RIYADH).date().isoformat()


def money_units(value: Any) -> int:
    # Reject exponent notation, bool/float coercion and fractional halalas.
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        raise ValueError("invalid_daily_limit")
    text = str(value)
    if not re.fullmatch(r"(?:0|[1-9][0-9]{0,3})(?:\.[0-9]{1,2})?", text):
        raise ValueError("invalid_daily_limit")
    units = int(Decimal(text) * 100)
    if not 1 <= units <= MAX_LIMIT_HALALAS:
        raise ValueError("invalid_daily_limit")
    return units


def sar(units: int) -> str:
    return f"{units // 100}.{units % 100:02d}"


class OutreachStore:
    def __init__(self, db):
        self.rows = getattr(db, COLLECTION)

    @staticmethod
    def settings_id(owner: str) -> str:
        if not isinstance(owner, str) or not owner or len(owner) > 200:
            raise ValueError("invalid_owner")
        return "settings:" + owner

    async def ensure_indexes(self):
        await self.rows.create_index(
            [("kind", 1), ("owner", 1), ("state", 1), ("due_at", 1)],
            name="whatsapp_outreach_due",
        )

    async def create(self, owner: str, *, now: datetime):
        await self.rows.update_one(
            {"_id": self.settings_id(owner)},
            {"$setOnInsert": {
                "kind": "settings", "owner": owner, "version": 0,
                "enabled": False, "daily_limit_halalas": DEFAULT_LIMIT_HALALAS,
                "days": {}, "created_at": aware(now),
            }}, upsert=True,
        )

    async def settings(self, owner: str):
        return await self.rows.find_one({"_id": self.settings_id(owner)})

    async def configure(self, owner: str, *, version: int, daily_limit: str,
                        now: datetime, changes: dict | None = None):
        if type(version) is not int or version < 0:
            raise ValueError("settings_changed")
        changes = changes or {}
        allowed = {
            "token_ciphertext", "phone_number_id", "waba_id", "store_origin",
            "channel_id", "merchant_id", "phone_suffix", "callback_verified_at",
            "cart_enabled", "review_enabled", "connection_verified_at",
            "cart_delay_minutes", "review_delay_minutes",
        }
        if set(changes) - allowed:
            raise ValueError("invalid_settings_fields")
        result = await self.rows.update_one(
            {"_id": self.settings_id(owner), "version": version},
            {"$set": {**changes, "daily_limit_halalas": money_units(daily_limit),
                      "updated_at": aware(now)}, "$inc": {"version": 1}},
        )
        if result.modified_count != 1:
            raise ValueError("settings_changed")

    async def set_enabled(self, owner: str, *, version: int, enabled: bool,
                          now: datetime, release_sha: str | None = None):
        # A fresh activation boundary is kept after pauses, preventing a
        # disabled interval from becoming an implicit historical campaign.
        values = {"enabled": enabled, "updated_at": aware(now)}
        if enabled:
            if not isinstance(release_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", release_sha):
                raise ValueError("verified_release_required")
            values["active_since"] = aware(now)
            values["activation_id"] = secrets.token_hex(16)
            values["active_release_sha"] = release_sha
        result = await self.rows.update_one(
            {"_id": self.settings_id(owner), "version": version},
            {"$set": values, "$inc": {"version": 1}},
        )
        if result.modified_count != 1:
            raise ValueError("settings_changed")

    async def reserve(self, owner: str, *, job_id: str, cost_halalas: int,
                      now: datetime, required_version: int | None = None) -> bool:
        if type(cost_halalas) is not int or not 1 <= cost_halalas <= MAX_LIMIT_HALALAS:
            raise ValueError("invalid_message_cost")
        if not isinstance(job_id, str) or not re.fullmatch(r"[A-Za-z0-9:_-]{1,180}", job_id):
            raise ValueError("invalid_job_id")
        day = riyadh_day(now)
        counter = f"days.{day}.reserved"
        reservation_id = f"reservation:{owner}:{job_id}"
        attempt = secrets.token_hex(16)
        try:
            # Unique durable admission claim before the money increment.
            # Only a definitively denied admission is retryable. A crash or
            # unknown write leaves checking/admitted and can never spend twice.
            claim = await self.rows.update_one(
                {"_id": reservation_id, "state": {"$in": [None, "denied"]}},
                {"$set": {"kind": "reservation", "owner": owner, "state": "checking",
                          "attempt": attempt, "day": day, "created_at": aware(now)}}, upsert=True,
            )
        except DuplicateKeyError:
            return False
        if not claim.modified_count and claim.upserted_id is None:
            return False
        query = {
            "_id": self.settings_id(owner),
            "$expr": {"$lte": [
                {"$add": [{"$ifNull": ["$" + counter, 0]}, cost_halalas]},
                "$daily_limit_halalas",
            ]},
        }
        if required_version is not None:
            query.update({"version": required_version, "enabled": True})
        result = await self.rows.update_one(query, {
            "$inc": {counter: cost_halalas},
            "$set": {f"days.{day}.updated_at": aware(now)},
        })
        admitted = result.modified_count == 1
        await self.rows.update_one({"_id": reservation_id, "attempt": attempt, "state": "checking"},
                                  {"$set": {"state": "admitted" if admitted else "denied", "cost_halalas": cost_halalas}})
        return admitted

    async def status(self, owner: str, *, now: datetime):
        settings = await self.settings(owner) or {}
        used = int(settings.get("days", {}).get(riyadh_day(now), {}).get("reserved", 0))
        limit = int(settings.get("daily_limit_halalas", DEFAULT_LIMIT_HALALAS))
        in_flight = await self.rows.count_documents({
            "kind": "job", "owner": owner, "state": {"$in": ["checking", "dispatching"]},
        })
        return {
            "version": settings.get("version", 0), "enabled": settings.get("enabled", False),
            "daily_limit_sar": sar(limit), "reserved_sar": sar(used),
            "remaining_sar": sar(max(0, limit - used)),
            "day": riyadh_day(now), "timezone": "Asia/Riyadh", "currency": "SAR",
            "phone_suffix": settings.get("phone_suffix"),
            "phone_number_id": settings.get("phone_number_id", ""),
            "waba_id": settings.get("waba_id", ""),
            "store_origin": settings.get("store_origin", ""),
            "has_token": bool(settings.get("token_ciphertext")),
            "callback_verified": bool(settings.get("callback_verified_at")),
            "cart_enabled": settings.get("cart_enabled", True),
            "review_enabled": settings.get("review_enabled", True),
            "cart_delay_minutes": settings.get("cart_delay_minutes", 120),
            "review_delay_minutes": settings.get("review_delay_minutes", 2880),
            "scope": "automated_cart_and_delivered_order_review_templates_only",
            "in_flight_count": in_flight,
        }

    async def enqueue(self, owner: str, *, job_id: str, kind: str,
                      payload_ciphertext: bytes, customer_key: str,
                      resource_id: str, observed_at: datetime, due_at: datetime,
                      activation_id: str):
        if kind not in {"cart", "review"} or not payload_ciphertext:
            raise ValueError("invalid_job")
        settings = await self.settings(owner) or {}
        active_since = settings.get("active_since")
        if (not settings.get("enabled") or active_since is None
                or settings.get("activation_id") != activation_id
                or aware(observed_at) < _utc(active_since)):
            return False
        result = await self.rows.update_one(
            {"_id": f"job:{owner}:{job_id}"}, {"$setOnInsert": {
                "kind": "job", "template_kind": kind, "owner": owner,
                "job_id": job_id, "customer_key": customer_key,
                "resource_id": resource_id, "state": "queued",
                "payload_ciphertext": payload_ciphertext,
                "observed_at": aware(observed_at), "due_at": aware(due_at),
                "activation_at": active_since,
                "activation_id": activation_id,
            }}, upsert=True,
        )
        return result.upserted_id is not None

    async def claim(self, owner: str, *, now: datetime):
        # The durable claim precedes all external operations. Neither a
        # restart nor an expired lease ever makes this job eligible again.
        return await self.rows.find_one_and_update(
            {"kind": "job", "owner": owner, "state": "queued", "due_at": {"$lte": aware(now)}},
            {"$set": {"state": "checking", "claimed_at": aware(now)}},
            sort=[("due_at", 1)], return_document=ReturnDocument.AFTER,
        )

    async def finish(self, job: dict, *, state: str, reason: str, now: datetime,
                     extra: dict | None = None):
        await self.rows.update_one(
            {"_id": job["_id"], "owner": job["owner"], "state": {"$in": ["checking", "dispatching"]}},
            {"$set": {"state": state, "reason": reason, "updated_at": aware(now), **(extra or {})}},
        )


def _utc(value: datetime) -> datetime:
    # Mongo's UTC datetime projection is naive unless tz_aware is configured.
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else aware(value)
