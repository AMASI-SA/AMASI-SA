"""Tenant-scoped Mongo staging with one atomic order-and-receipt document.

Only the three named staging collections can be touched. There is no outbox to
operational systems. CAS works across workers; an in-process lock is insufficient.
"""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json

from pymongo.errors import DuplicateKeyError

from .contract import CHANNELS, ContractError, identity, reduce_event, text, validate_event

ACCOUNTS = "marketplace_hub_staging_accounts_v1"
MAPPINGS = "marketplace_hub_staging_mappings_v1"
ORDERS = "marketplace_hub_staging_orders_v1"
STAGING_COLLECTIONS = (ACCOUNTS, MAPPINGS, ORDERS)
MAX_EVENTS = 128
MAX_ROWS = 200


def scope(owner_id, channel=None, seller_id=None):
    result = {"owner_id": text(owner_id)}
    if channel is not None:
        if channel not in CHANNELS:
            raise ContractError("unsupported_channel")
        result["channel"] = channel
    if seller_id is not None:
        result["seller_id"] = text(seller_id)
    return result


class StagingStore:
    def __init__(self, db):
        self.db = db

    async def initialize(self):
        for name in STAGING_COLLECTIONS:
            await self.db[name].create_index([("owner_id", 1), ("channel", 1), ("seller_id", 1)])

    async def register_account(self, owner_id, channel, seller_id, display_name):
        row = {**scope(owner_id, channel, seller_id), "display_name": text(display_name, limit=80),
               "connection_status": "disconnected", "live_enabled": False, "synthetic": True}
        row["_id"] = identity(row["owner_id"], row["channel"], row["seller_id"])
        await self.db[ACCOUNTS].update_one({"_id": row["_id"]}, {"$setOnInsert": row}, upsert=True)
        row = await self.db[ACCOUNTS].find_one({"_id": row["_id"]})
        return {key: value for key, value in row.items() if key not in {"_id", "owner_id"}}

    async def require_account(self, owner_id, channel, seller_id):
        canonical = scope(owner_id, channel, seller_id)
        row = await self.db[ACCOUNTS].find_one({"_id": identity(canonical["owner_id"], canonical["channel"], canonical["seller_id"]),
                                                 **canonical})
        if row is None:
            raise ContractError("staging_account_required")

    async def put_mapping(self, owner_id, raw):
        owner_id = text(owner_id)
        row = {**scope(owner_id, raw.get("channel"), raw.get("seller_id"))}
        await self.require_account(owner_id, row["channel"], row["seller_id"])
        row.update({key: text(raw.get(key)) for key in ("seller_sku", "mezan_product_id")})
        row.update({key: text(raw.get(key), optional=True) for key in (
            "variant_id", "listing_id", "mezan_variant_id")})
        components = raw.get("components", [])
        if not isinstance(components, list) or len(components) > 30:
            raise ContractError("invalid_components")
        row["components"] = []
        seen = set()
        for component in components:
            if not isinstance(component, dict) or type(component.get("units")) is not int or not 1 <= component["units"] <= 10000:
                raise ContractError("invalid_components")
            sku = text(component.get("component_sku"))
            if sku in seen:
                raise ContractError("duplicate_component")
            seen.add(sku)
            row["components"].append({"component_sku": sku, "units": component["units"]})
        row["_id"] = identity(owner_id, row["channel"], row["seller_id"], row["seller_sku"],
                              row["variant_id"], row["listing_id"])
        row["synthetic"] = True
        await self.db[MAPPINGS].replace_one({"_id": row["_id"]}, row, upsert=True)
        return {key: value for key, value in row.items() if key not in {"_id", "owner_id"}}

    async def ingest(self, owner_id, raw_event):
        owner_id = text(owner_id)
        event = validate_event(raw_event)
        await self.require_account(owner_id, event["channel"], event["seller_id"])
        order_key = identity(owner_id, event["channel"], event["seller_id"], event["external_order_id"])
        event_key = identity(event["event_id"])
        digest = sha256(json.dumps(event, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
        collection = self.db[ORDERS]
        for _ in range(12):
            current = await collection.find_one({"_id": order_key, "owner_id": owner_id})
            if current and event_key in current["receipts"]:
                if current["receipts"][event_key] != digest:
                    raise ContractError("event_identity_conflict")
                return {"outcome": "duplicate", "order": await self.project(owner_id, current)}
            snapshot, outcome = reduce_event(current["snapshot"] if current else None, event)
            # Ignored events also receive a durable receipt in the same CAS.
            # A later reuse of that identity cannot turn into a different event.
            receipts = dict(current["receipts"]) if current else {}
            if len(receipts) >= MAX_EVENTS:
                raise ContractError("staging_event_limit")
            receipts[event_key] = digest
            row = {"_id": order_key, **scope(owner_id, event["channel"], event["seller_id"]),
                   "revision": (current["revision"] + 1) if current else 1,
                   "receipts": receipts, "snapshot": snapshot}
            if current is None:
                try:
                    await collection.insert_one(row)
                except DuplicateKeyError:
                    continue
            else:
                result = await collection.replace_one(
                    {"_id": order_key, "owner_id": owner_id, "revision": current["revision"]}, row)
                if result.modified_count != 1:
                    continue
            return {"outcome": outcome, "order": await self.project(owner_id, row)}
        raise ContractError("staging_concurrency_retry_required")

    async def project(self, owner_id, row):
        snapshot = deepcopy(row["snapshot"])
        snapshot["revision"] = row["revision"]
        for line in snapshot["lines"]:
            key = identity(owner_id, snapshot["channel"], snapshot["seller_id"], line["seller_sku"],
                           line["variant_id"], line["listing_id"])
            mapping = await self.db[MAPPINGS].find_one({"_id": key, "owner_id": owner_id})
            line["mapping_status"] = "matched" if mapping else "unmatched"
            if mapping:
                line["mapping"] = {key: value for key, value in mapping.items() if key not in {"_id", "owner_id"}}
        return snapshot

    async def list_orders(self, owner_id, channel=None, seller_id=None):
        rows = await self.db[ORDERS].find(scope(owner_id, channel, seller_id)).sort("_id", 1).to_list(length=MAX_ROWS + 1)
        return {"orders": [await self.project(owner_id, row) for row in rows[:MAX_ROWS]],
                "truncated": len(rows) > MAX_ROWS}

    async def overview(self, owner_id):
        owner_id = text(owner_id)
        result = await self.list_orders(owner_id)
        accounts = await self.db[ACCOUNTS].find(scope(owner_id), {"_id": 0, "owner_id": 0}).limit(MAX_ROWS).to_list(length=MAX_ROWS)
        mappings = await self.db[MAPPINGS].find(scope(owner_id), {"_id": 0, "owner_id": 0}).limit(MAX_ROWS).to_list(length=MAX_ROWS)
        channels = []
        for channel, label in (("amazon_sa", "Amazon.sa"), ("noon_ksa", "نون السعودية"),
                               ("trendyol_ksa", "ترينديول السعودية"), ("salla", "سلة")):
            channels.append({"channel": channel, "label": label, "connection_status": "disconnected" if channel != "salla" else "not_inspected",
                             "live_enabled": False, "products_count": None, "orders_count": None,
                             "staged_orders_count": await self.db[ORDERS].count_documents({"owner_id": owner_id, "channel": channel}),
                             "accounts": [row for row in accounts if row["channel"] == channel]})
        result.update(mode="synthetic_staging", live_enabled=False, synthetic=True,
                      channels=channels, accounts=accounts, mappings=mappings,
                      component_preview=component_preview(result["orders"]))
        return result


def component_preview(orders):
    """Demand arithmetic only; no availability, allocation or reservation claim."""
    requirements = {}
    unknown = 0
    platform_lines = 0
    unknown_fulfillment_lines = 0
    for order in orders:
        for line in order["lines"]:
            if order["fulfillment"] == "platform":
                platform_lines += 1
                continue
            if order["fulfillment"] != "merchant":
                unknown_fulfillment_lines += 1
                continue
            outstanding = line["quantity"] - line["shipped_quantity"] - line["cancelled_quantity"]
            if not outstanding:
                continue
            components = line.get("mapping", {}).get("components")
            if line.get("mapping_status") != "matched" or not components:
                unknown += 1
                continue
            for component in components:
                sku = component["component_sku"]
                requirements[sku] = requirements.get(sku, 0) + component["units"] * outstanding
    return {"requirements": [{"component_sku": sku, "required_units": units} for sku, units in sorted(requirements.items())],
            "unknown_lines": unknown, "excluded_platform_lines": platform_lines,
            "unproven_fulfillment_lines": unknown_fulfillment_lines,
            "synthetic": True, "stock_effect": False}
