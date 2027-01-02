"""Official read control plane, isolated from synthetic and operational stores.

Network access requires both an operator switch and an already approved channel
record. The browser can configure or STOP a channel, never grant that approval.
No provider is created while disabled. Every HTTP request and final publication
rechecks the persisted generation/lease, so stop does not require redeployment.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
import os
import re
from uuid import uuid4

import httpx
from pymongo import ReturnDocument

from .contract import CHANNELS, ContractError, ReviewConflict, identity, text, timestamp
from .impact import preview_impact
from .providers.base import ProviderReadError, ReadPage
from .retry import read_retry_plan
from .readiness import project_readiness

CONNECTIONS = "marketplace_hub_readonly_connections_v1"
MAX_SEEN = 512
HOSTS = {"amazon_sa": "https://sellingpartnerapi-eu.amazon.com",
         "noon_ksa": "https://noon-api-gateway.noon.partners", "trendyol_ksa": "https://apigw.trendyol.com"}
AUTH_HOSTS = {**HOSTS, "amazon_sa": "https://api.amazon.com"}
ALIAS = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")


def utcnow():
    return datetime.now(timezone.utc)


def network_enabled():
    return os.environ.get("MEZAN_MARKETPLACE_READ_NETWORK_ENABLED") == "1"


def secret_variable(owner_id, channel, alias):
    """Only a dedicated owner+channel-bound environment namespace is readable."""
    return "MEZAN_MARKETPLACE_SECRET_" + identity(owner_id, channel, alias).upper()


async def private_secret(owner_id, channel, alias):
    if not isinstance(alias, str) or not ALIAS.fullmatch(alias):
        raise ProviderReadError("credentials_missing")
    raw = os.environ.get(secret_variable(owner_id, channel, alias), "")
    if not raw or len(raw) > 32768:
        raise ProviderReadError("credentials_missing")
    try:
        value = json.loads(raw)
    except (ValueError, TypeError):
        raise ProviderReadError("credentials_missing") from None
    if not isinstance(value, dict) or not value or any(not isinstance(key, str) or not isinstance(item, str) for key, item in value.items()):
        raise ProviderReadError("credentials_missing")
    return value


def operation_allowed(channel, request):
    url = request.url
    if url.scheme != "https" or url.port not in {None, 443} or url.username or url.password:
        return False
    if channel == "amazon_sa":
        if str(url.copy_with(query=None)).startswith(AUTH_HOSTS[channel] + "/auth/o2/token"):
            return url.host == "api.amazon.com" and url.path == "/auth/o2/token" and request.method == "POST"
        return (url.host == "sellingpartnerapi-eu.amazon.com" and request.method == "GET"
                and (url.path == "/orders/2026-01-01/orders" or re.fullmatch(r"/orders/2026-01-01/orders/[A-Za-z0-9_-]{1,200}", url.path))
                and not any(word in ",".join(url.params.get_list("includedData")).upper() for word in ("BUYER", "RECIPIENT")))
    if channel == "noon_ksa":
        return (url.host == "noon-api-gateway.noon.partners" and request.method == "POST"
                and url.path in {"/identity/public/v1/api/login", "/fbpi/v1/fbpi-orders/list"})
    if channel == "trendyol_ksa":
        return (url.host == "apigw.trendyol.com" and request.method == "GET"
                and re.fullmatch(r"/integration/order/sellers/[0-9]{1,20}/v2/orders", url.path) is not None)
    return False


@asynccontextmanager
async def official_clients(channel, request_hook, response_hook):
    options = {"timeout": httpx.Timeout(8), "follow_redirects": False, "trust_env": False,
               "event_hooks": {"request": [request_hook], "response": [response_hook]}}
    async with httpx.AsyncClient(base_url=HOSTS[channel], **options) as client:
        if AUTH_HOSTS[channel] == HOSTS[channel]:
            yield client, client
        else:
            async with httpx.AsyncClient(base_url=AUTH_HOSTS[channel], **options) as auth:
                yield client, auth


def default_provider(channel, client, auth_client):
    if channel == "amazon_sa":
        from .providers.amazon import AmazonReadProvider
        return AmazonReadProvider(client, auth_client=auth_client)
    if channel == "noon_ksa":
        from .providers.noon import NoonReadProvider
        return NoonReadProvider(client, auth_client=auth_client)
    from .providers.trendyol import TrendyolReadProvider
    return TrendyolReadProvider(client, auth_client=auth_client)


def safe_records(records, limit):
    """Persist identifiers, enums and quantities only, never raw provider data.

    Free-form product titles/options can contain buyer personalization, so even
    those are deliberately omitted from the official non-PII review plane.
    """
    if not isinstance(records, list) or len(records) > limit:
        raise ProviderReadError("request_limit")
    result = []
    for record in records:
        if not isinstance(record, dict):
            raise ProviderReadError("invalid_response")
        try:
            row = {"external_order_id": text(record.get("external_order_id")),
                   "package_id": text(record.get("package_id"), optional=True),
                   "status": text(record.get("status"), optional=True, limit=80),
                   "currency": text(record.get("currency"), optional=True, limit=8),
                   "occurred_at": timestamp(record["occurred_at"]) if record.get("occurred_at") else None,
                   "fulfillment": record.get("fulfillment") if record.get("fulfillment") in {"merchant", "platform"} else "unknown"}
            lines = record.get("lines")
            if lines is None:
                row["lines"] = None
            else:
                if not isinstance(lines, list) or len(lines) > 100:
                    raise ContractError("invalid_lines")
                row["lines"] = []
                for source in lines:
                    line = {"external_line_id": text(source.get("external_line_id")),
                            "seller_sku": text(source.get("seller_sku"), optional=True), "options": None}
                    for key in ("quantity", "shipped_quantity", "cancelled_quantity", "returned_quantity"):
                        value = source.get(key)
                        if value is not None and (type(value) is not int or not 0 <= value <= 100000):
                            raise ContractError("invalid_quantity")
                        line[key] = value
                    price = source.get("unit_price")
                    if price is not None:
                        from decimal import Decimal
                        value = Decimal(str(price))
                        if not value.is_finite() or value < 0 or value > 1000000000:
                            raise ContractError("invalid_money")
                        price = str(value)
                    line["unit_price"] = price
                    row["lines"].append(line)
            result.append(row)
        except (ValueError, TypeError, AttributeError, ArithmeticError):
            raise ProviderReadError("invalid_response") from None
    return result


class ReadBroker:
    def __init__(self, db, *, secret_resolver=private_secret, allow_network=network_enabled,
                 client_factory=official_clients, provider_factory=default_provider, now=utcnow, sleep=asyncio.sleep, impact_resolver=None):
        self.db, self.secrets, self.allowed = db, secret_resolver, allow_network
        self.clients, self.provider, self.now, self.sleep = client_factory, provider_factory, now, sleep
        self.impact_resolver = impact_resolver

    async def initialize(self):
        await self.db[CONNECTIONS].create_index([("owner_id", 1), ("channel", 1)])

    async def configure(self, owner_id, body):
        owner_id, channel = text(owner_id), body.get("channel")
        if channel not in CHANNELS or not ALIAS.fullmatch(body.get("secret_ref") or ""):
            raise ContractError("invalid_readonly_configuration")
        config = {key: body.get(key) for key in ("seller_id", "secret_ref", "warehouse_code", "merchant_code", "last_updated_after", "last_updated_before")}
        config["seller_id"] = text(config["seller_id"], limit=80)
        config["last_updated_after"] = timestamp(config["last_updated_after"])
        if config["last_updated_before"]:
            config["last_updated_before"] = timestamp(config["last_updated_before"])
            start, end = (datetime.fromisoformat(config[key]) for key in ("last_updated_after", "last_updated_before"))
            if end <= start or end - start > timedelta(days=7):
                raise ContractError("invalid_readonly_window")
        elif channel != "amazon_sa":
            raise ContractError("readonly_window_end_required")
        config.update(country="SA", region="SA", fulfillment_model="FBPI" if channel == "noon_ksa" else None)
        key = identity(owner_id, channel)
        current = await self.db[CONNECTIONS].find_one({"_id": key, "owner_id": owner_id})
        row = {"_id": key, "owner_id": owner_id, "channel": channel, "config": config,
               "enabled": False, "generation": uuid4().hex, "revision": current["revision"] + 1 if current else 1,
               "status": "disabled", "seen": {}, "preview": None, "last_read_at": None}
        if current and current.get("config", {}).get("seller_id") == config["seller_id"]:
            for field in ("store_setup_evidence", "last_successful_read", "last_read_at"):
                if field in current:
                    row[field] = deepcopy(current[field])
        if current:
            changed = await self.db[CONNECTIONS].replace_one({"_id": key, "revision": current["revision"]}, row)
            if changed.modified_count != 1:
                raise ReviewConflict("readonly_configuration_changed")
        else:
            from pymongo.errors import DuplicateKeyError
            try:
                await self.db[CONNECTIONS].insert_one(row)
            except DuplicateKeyError:
                raise ReviewConflict("readonly_configuration_changed") from None
        return await self.connection(owner_id, channel, row)

    async def stop(self, owner_id, channel, expected_revision=None):
        if channel not in CHANNELS:
            raise ContractError("unsupported_channel")
        query = {"_id": identity(owner_id, channel), "owner_id": owner_id}
        # A STOP is fail-closed even from a stale display. It cannot grant or
        # widen anything and must win over a concurrently completed preview.
        row = await self.db[CONNECTIONS].find_one_and_update(query,
            {"$set": {"enabled": False, "status": "disabled", "generation": uuid4().hex},
             "$unset": {"lease_id": "", "lease_until": ""}, "$inc": {"revision": 1}}, return_document=ReturnDocument.AFTER)
        return await self.connection(owner_id, channel, row)

    async def connection(self, owner_id, channel, row=None):
        if row is None:
            row = await self.db[CONNECTIONS].find_one({"_id": identity(owner_id, channel), "owner_id": owner_id})
        config = row.get("config", {}) if row else {}
        config = config if isinstance(config, dict) else {}
        configured = False
        if row:
            try:
                configured = bool(await self.secrets(owner_id, channel, config.get("secret_ref")))
            except ProviderReadError:
                pass
        enabled = bool(row and row.get("enabled") is True)
        live = self.allowed() is True
        eligible = enabled and live and configured
        row_status = row.get("status", "ready") if row else "not_configured"
        row_status = row_status if isinstance(row_status, str) else "invalid_configuration"
        status = ("not_configured" if not row else "disabled" if not enabled else
                  "waiting_approval" if not live else "credentials_missing" if not configured else row_status)
        if eligible and status in {"disabled", "waiting_approval"}:
            status = "ready"
        readiness = project_readiness(row, channel, credentials_available=configured, status=status,
                                      eligible=eligible, now=self.now())
        return {"channel": channel, "label": {"amazon_sa": "Amazon.sa", "noon_ksa": "Noon KSA", "trendyol_ksa": "Trendyol KSA"}[channel],
                "status": status, "enabled": enabled, "secret_configured": configured,
                "config": {key: deepcopy(config[key]) for key in ("seller_id", "secret_ref", "warehouse_code", "merchant_code",
                    "last_updated_after", "last_updated_before", "country", "region", "fulfillment_model") if key in config},
                "revision": row.get("revision", 0) if row else 0,
                "last_read_at": row.get("last_read_at") if row else None,
                "connection_verified": readiness["orders_read_permission"]["state"] == "proven",
                "readiness": readiness,
                "preview_available": eligible, "preferred_limit": 50 if channel == "noon_ksa" else 20,
                "gaps": ["seller_registration_is_not_app_authorization"] + ([] if live else ["live_network_approval_required"])}

    async def connections(self, owner_id):
        return {"live_network_enabled": self.allowed() is True, "can_manage": True,
                "connections": [await self.connection(owner_id, channel) for channel in CHANNELS]}

    async def preview(self, owner_id, channel, *, cursor=None, limit=20):
        if channel not in CHANNELS or type(limit) is not int or not 1 <= limit <= 50:
            raise ContractError("invalid_preview_request")
        if cursor is not None and (not isinstance(cursor, str) or not 1 <= len(cursor) <= 8192):
            raise ContractError("invalid_preview_cursor")
        if self.allowed() is not True:
            raise ProviderReadError("disabled")
        collection = self.db[CONNECTIONS]
        row = await collection.find_one({"_id": identity(owner_id, channel), "owner_id": owner_id, "enabled": True})
        if not row:
            raise ProviderReadError("disabled")
        credentials = await self.secrets(owner_id, channel, row["config"]["secret_ref"])
        lease_id, now = uuid4().hex, self.now()
        selector = {"_id": row["_id"], "owner_id": owner_id, "generation": row["generation"], "enabled": True}
        lease = await collection.find_one_and_update({**selector, "$or": [{"lease_id": {"$exists": False}}, {"lease_until": {"$lte": now}}]},
            {"$set": {"lease_id": lease_id, "lease_until": now + timedelta(seconds=45)}}, return_document=ReturnDocument.AFTER)
        if not lease:
            raise ReviewConflict("readonly_preview_in_progress")
        selector.update(lease_id=lease_id)

        async def guard():
            if self.allowed() is not True or self.now() >= now + timedelta(seconds=30):
                raise ProviderReadError("disabled")
            if not await collection.find_one({**selector, "lease_until": {"$gt": self.now()}}):
                raise ProviderReadError("disabled")

        async def request_hook(request):
            await guard()
            if not operation_allowed(channel, request):
                raise ProviderReadError("contract_unproven")

        async def response_hook(response):
            await guard()

        async def run():
            async with self.clients(channel, request_hook, response_hook) as (client, auth_client):
                provider = self.provider(channel, client, auth_client)
                for attempt in range(4):
                    await guard()
                    try:
                        return await provider.read_orders(deepcopy(row["config"]), credentials, cursor=cursor, limit=limit)
                    except ProviderReadError as exc:
                        status = 429 if exc.code == "rate_limited" else 503 if exc.code == "provider_unavailable" and exc.retryable else None
                        retry_after = str(exc.retry_after) if type(exc.retry_after) is int else exc.retry_after
                        plan = read_retry_plan(status, attempt=attempt, read_only=True, retry_after=retry_after, now=self.now())
                        if not plan.retry or attempt == 3:
                            raise
                        await self.sleep(plan.delay_seconds)

        try:
            page = await asyncio.wait_for(run(), timeout=30)
            if not isinstance(page, ReadPage):
                raise ProviderReadError("invalid_response")
            if page.next_cursor is not None and (not isinstance(page.next_cursor, str) or not 1 <= len(page.next_cursor) <= 8192):
                raise ProviderReadError("invalid_response")
            if page.complete is not None and type(page.complete) is not bool:
                raise ProviderReadError("invalid_response")
            records = safe_records(page.records, limit)
            seen, unique, duplicates = dict(lease.get("seen", {})), {}, 0
            for record in records:
                key = identity(channel, row["config"]["seller_id"], record["external_order_id"], record["package_id"])
                digest = identity(json.dumps(record, sort_keys=True, ensure_ascii=False))
                if key in unique and unique[key] != record:
                    raise ProviderReadError("invalid_response")
                if key in unique or seen.get(key) == digest:
                    duplicates += 1
                unique[key] = record
                seen[key] = digest
            if len(seen) > MAX_SEEN:
                raise ProviderReadError("request_limit")
            approved_context = await self.impact_resolver(owner_id, channel, list(unique.values())) if self.impact_resolver else None
            result = {"channel": channel, "records": list(unique.values()), "next_cursor": page.next_cursor,
                      "complete": page.complete, "gaps": list(page.gaps), "source_version": page.source_version,
                      "country_evidence": page.country_evidence, "observed_at": self.now().isoformat(),
                      "duplicate_records": duplicates, "impact_preview": preview_impact(list(unique.values()), approved_context)}
            successful = {"observed_at": result["observed_at"], "scope": {
                "resource": "orders", "country": "SA", "channel": channel, "seller_id": row["config"]["seller_id"],
                "last_updated_after": row["config"]["last_updated_after"],
                "last_updated_before": row["config"].get("last_updated_before"),
                "source_version": page.source_version, "record_count": len(result["records"]), "complete": page.complete}}
            await guard()
            changed = await collection.find_one_and_update({**selector, "lease_until": {"$gt": self.now()}},
                {"$set": {"seen": seen, "preview": result, "last_read_at": result["observed_at"],
                          "last_successful_read": successful,
                          "last_read_generation": row["generation"], "status": "ready"},
                 "$unset": {"lease_id": "", "lease_until": ""}, "$inc": {"revision": 1}}, return_document=ReturnDocument.AFTER)
            if not changed:
                raise ProviderReadError("disabled")
            return {**result, "readiness": (await self.connection(owner_id, channel, changed))["readiness"]}
        except (asyncio.TimeoutError, httpx.HTTPError):
            await collection.update_one(selector, {"$set": {"status": "provider_unavailable"}, "$unset": {"lease_id": "", "lease_until": ""}})
            raise ProviderReadError("provider_unavailable", retryable=True) from None
        except ProviderReadError as exc:
            cleared = {"lease_id": "", "lease_until": ""}
            if exc.code in {"authorization_expired", "permission_missing", "credentials_missing"}:
                cleared["last_read_generation"] = ""
            await collection.update_one(selector, {"$set": {"status": exc.code}, "$unset": cleared})
            raise
        except Exception:
            await collection.update_one(selector, {"$set": {"status": "provider_unavailable"}, "$unset": {"lease_id": "", "lease_until": ""}})
            raise ProviderReadError("provider_unavailable") from None
        finally:
            await collection.update_one(selector, {"$unset": {"lease_id": "", "lease_until": ""}})
