"""Tenant-scoped Mongo staging with one atomic order-and-receipt document.

Only the three named staging collections can be touched. There is no outbox to
operational systems. CAS works across workers; an in-process lock is insufficient.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import json

from pymongo.errors import DuplicateKeyError

from .contract import CHANNELS, POLICY_VERSION, ContractError, ReviewConflict, identity, reduce_event, text, validate_event

ACCOUNTS = "marketplace_hub_staging_accounts_v1"
MAPPINGS = "marketplace_hub_staging_mappings_v1"
ORDERS = "marketplace_hub_staging_orders_v1"
STAGING_COLLECTIONS = (ACCOUNTS, MAPPINGS, ORDERS)
MAX_EVENTS = 128
MAX_ROWS = 200


def event_digest(event):
    return sha256(json.dumps(event, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def recorded_history(row):
    """Retain old digest-only receipts until their exact payload is replayed."""
    history = deepcopy(row.get("event_history", {})) if row else {}
    if row and row.get("policy_version") != POLICY_VERSION:
        # An old disposition is not proof under a stricter reduction policy.
        # Keep the receipt fingerprints; exact payload replay is still required
        # for all evidence except the full stored snapshot we can inspect now.
        history = {key: value for key, value in history.items()
                   if value.get("policy_version") == POLICY_VERSION}
    if row:
        snapshot = validate_event(row["snapshot"])
        key = identity(snapshot["event_id"])
        if key not in history and row["receipts"].get(key) == event_digest(snapshot):
            history[key] = {"event_id": snapshot["event_id"], "status": snapshot["status"],
                            "occurred_at": snapshot["occurred_at"], "outcome": "legacy_snapshot_evidence",
                            "policy_version": POLICY_VERSION}
    return history


def terminal_reconciliation_required(snapshot, conflict):
    """Retaining the arrival winner cannot resolve protected quantity evidence."""
    snapshot = conflict.get("baseline", snapshot)
    if conflict.get("reason") == "conflict_terminal_evidence":
        return True
    candidate = conflict.get("candidate")
    if not isinstance(candidate, dict):
        return True
    old_lines = {line["external_line_id"]: line for line in snapshot["lines"]}
    new_lines = {line["external_line_id"]: line for line in candidate.get("lines", [])}
    if old_lines.keys() != new_lines.keys():
        return True
    if any(old_lines[key].get(field) != new_lines[key].get(field)
           for key in old_lines for field in ("cancelled_quantity", "returned_quantity")):
        return True
    return (snapshot["status"] != candidate.get("status")
            and bool({snapshot["status"], candidate.get("status")} & {"cancelled", "returned"}))


def projected_conflicts(row):
    conflicts = deepcopy(row.get("conflicts", {}))
    for conflict in conflicts.values():
        blocked = terminal_reconciliation_required(row["snapshot"], conflict)
        conflict["can_retain_confirmed"] = not blocked
        conflict["resolution_blocked_reason"] = "terminal_evidence_requires_reconciliation" if blocked else None
        if blocked and conflict.get("status") == "resolved":
            # A v2 first-arrival override cannot erase terminal evidence. Keep
            # its audit record visible while withdrawing the old acceptance.
            conflict["status"] = "open"
            conflict["resolution_invalidated_by_policy"] = POLICY_VERSION
    return conflicts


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
        digest = event_digest(event)
        collection = self.db[ORDERS]
        for _ in range(12):
            current = await collection.find_one({"_id": order_key, "owner_id": owner_id})
            history = recorded_history(current)
            if current and event_key in current["receipts"]:
                if current["receipts"][event_key] != digest:
                    raise ContractError("event_identity_conflict")
                if event_key in history:
                    return {"outcome": "duplicate", "order": await self.project(owner_id, current)}
                # v1 stored only a digest for ignored events. An exact replay is
                # eligible for the new policy; the old receipt is not a veto.
            snapshot, outcome = reduce_event(current["snapshot"] if current else None, event)
            # Ignored events also receive a durable receipt in the same CAS.
            # A later reuse of that identity cannot turn into a different event.
            receipts = dict(current["receipts"]) if current else {}
            if event_key not in receipts and len(receipts) >= MAX_EVENTS:
                raise ContractError("staging_event_limit")
            conflicts = projected_conflicts(current) if current else {}
            if outcome.startswith("conflict_"):
                prior_conflict = conflicts.get(event_key, {})
                conflicts[event_key] = {**prior_conflict, "event_id": event["event_id"], "reason": outcome,
                                        "status": "open", "candidate": deepcopy(event),
                                        "baseline": deepcopy(prior_conflict.get("baseline", current["snapshot"]))}
            history[event_key] = {"event_id": event["event_id"], "status": event["status"],
                                  "occurred_at": event["occurred_at"], "outcome": outcome,
                                  "reprocessed_legacy_receipt": event_key in receipts,
                                  "policy_version": POLICY_VERSION}
            receipts[event_key] = digest
            row = {"_id": order_key, **scope(owner_id, event["channel"], event["seller_id"]),
                   "revision": (current["revision"] + 1) if current else 1,
                   "receipts": receipts, "snapshot": snapshot, "conflicts": conflicts,
                   "event_history": history, "policy_version": POLICY_VERSION}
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

    async def resolve_review(self, owner_id, raw, *, actor_id):
        """Record an explicit rejection of a candidate; never invent a rollback.

        The reviewer must supply a reason and the displayed revision. This
        operation can only retain the proved snapshot, not accept a backwards
        lifecycle edge or edit a line quantity. Decisions survive restarts.
        """
        owner_id, actor_id = text(owner_id), text(actor_id)
        canonical = scope(owner_id, raw.get("channel"), raw.get("seller_id"))
        order_id, event_id = text(raw.get("external_order_id")), text(raw.get("event_id"))
        note = raw.get("note")
        if (not isinstance(note, str) or not note.strip() or len(note) > 500
                or any(ord(char) < 32 and char not in {"\n", "\r", "\t"} for char in note)):
            raise ContractError("invalid_review_note")
        note = note.strip()
        expected = raw.get("expected_revision")
        if type(expected) is not int or expected < 1 or raw.get("decision") != "retain_confirmed":
            raise ContractError("invalid_review_decision")
        order_key = identity(owner_id, canonical["channel"], canonical["seller_id"], order_id)
        row = await self.db[ORDERS].find_one({"_id": order_key, "owner_id": owner_id})
        if not row:
            raise ContractError("staging_order_not_found")
        key = identity(event_id)
        conflict = row.get("conflicts", {}).get(key)
        if not conflict:
            raise ContractError("staging_review_not_found")
        if terminal_reconciliation_required(row["snapshot"], conflict):
            raise ContractError("terminal_evidence_requires_reconciliation")
        decision = {"decision": "retain_confirmed", "note": note, "reviewed_by": actor_id,
                    "expected_revision": expected}
        if conflict["status"] == "resolved":
            old = conflict.get("resolution", {})
            if all(old.get(field) == value for field, value in decision.items()):
                return {"outcome": "resolution_duplicate", "order": await self.project(owner_id, row)}
            raise ReviewConflict("review_already_resolved")
        if row["revision"] != expected:
            raise ReviewConflict("staging_review_revision_changed")
        if set(row["receipts"]) - set(recorded_history(row)):
            raise ContractError("legacy_events_require_replay")
        if row["snapshot"]["status"] == "unknown":
            raise ContractError("known_snapshot_required_for_review")
        updated = deepcopy(row)
        updated["conflicts"][key].update(status="resolved", resolution={**decision,
            "reviewed_at": datetime.now(timezone.utc).isoformat(), "policy_version": POLICY_VERSION})
        updated["revision"] += 1
        result = await self.db[ORDERS].replace_one(
            {"_id": order_key, "owner_id": owner_id, "revision": expected}, updated)
        if result.modified_count != 1:
            raise ReviewConflict("staging_review_revision_changed")
        return {"outcome": "resolved", "order": await self.project(owner_id, updated)}

    async def project(self, owner_id, row):
        snapshot = deepcopy(row["snapshot"])
        snapshot["revision"] = row["revision"]
        snapshot["order_key"] = row["_id"]
        history = recorded_history(row)
        snapshot["event_history"] = sorted(history.values(), key=lambda item: (item["occurred_at"], item["event_id"]))
        snapshot["conflicts"] = sorted(projected_conflicts(row).values(), key=lambda item: item["event_id"])
        snapshot["legacy_receipts_pending"] = len(set(row["receipts"]) - set(history))
        snapshot["review_required"] = bool(snapshot["legacy_receipts_pending"] or any(item["status"] == "open" for item in snapshot["conflicts"]))
        snapshot["review_status"] = "conflicted" if snapshot["review_required"] else "clear"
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
        accounts_page = await self.db[ACCOUNTS].find(scope(owner_id)).sort("_id", 1).limit(MAX_ROWS + 1).to_list(length=MAX_ROWS + 1)
        mappings_page = await self.db[MAPPINGS].find(scope(owner_id)).sort("_id", 1).limit(MAX_ROWS + 1).to_list(length=MAX_ROWS + 1)
        accounts = [{key: value for key, value in row.items() if key not in {"_id", "owner_id"}} for row in accounts_page[:MAX_ROWS]]
        mappings = [{key: value for key, value in row.items() if key not in {"_id", "owner_id"}} for row in mappings_page[:MAX_ROWS]]
        channels = []
        for channel, label in (("amazon_sa", "Amazon.sa"), ("noon_ksa", "نون السعودية"),
                               ("trendyol_ksa", "ترينديول السعودية"), ("salla", "سلة")):
            channels.append({"channel": channel, "label": label, "connection_status": "disconnected" if channel != "salla" else "not_inspected",
                             "live_enabled": False, "products_count": None, "orders_count": None,
                             "staged_orders_count": await self.db[ORDERS].count_documents({"owner_id": owner_id, "channel": channel}),
                             "accounts": [row for row in accounts if row["channel"] == channel]})
        result.update(mode="synthetic_staging", live_enabled=False, synthetic=True,
                      channels=channels, accounts=accounts, mappings=mappings,
                      accounts_truncated=len(accounts_page) > MAX_ROWS,
                      mappings_truncated=len(mappings_page) > MAX_ROWS,
                      orders_truncated=result["truncated"],
                      component_preview=component_preview(result["orders"]))
        return result


def component_preview(orders):
    """Demand arithmetic only; no availability, allocation or reservation claim."""
    requirements = {}
    unknown = 0
    platform_lines = 0
    unknown_fulfillment_lines = 0
    conflicted_orders = 0
    for order in orders:
        if order.get("review_required") or order.get("review_status") == "conflicted":
            conflicted_orders += 1
            continue
        if order["status"] == "unknown":
            unknown += len(order["lines"])
            continue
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
            "excluded_conflicted_orders": conflicted_orders,
            "synthetic": True, "stock_effect": False}
