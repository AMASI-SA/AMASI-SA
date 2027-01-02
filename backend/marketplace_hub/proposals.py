"""One synthetic balance snapshot and atomic proposed claims; no stock writer.

The immutable source is already net of existing operational allocations. Only
this lab's proposed claims are subtracted. No operational collection is touched.
"""
from copy import deepcopy
from datetime import datetime, timezone
import re

from pymongo.errors import DuplicateKeyError

from .contract import CHANNELS, ContractError, ReviewConflict, identity, text

POOLS = "marketplace_hub_proposal_pools_v1"
MAX_RECEIPTS = 2048
MAX_ORDERS = 200
ZERO_EFFECTS = {"salla": 0, "erp": 0, "qoyod": 0, "inventory": 0, "financial": 0}


def _units(value):
    if type(value) is not int or not 0 <= value <= 10**12:
        raise ContractError("invalid_proposal_units")
    return value


def _snapshot(value):
    if (not isinstance(value, dict) or value.get("synthetic") is not True
            or value.get("source") != "synthetic_single_balance_authority"):
        raise ContractError("synthetic_balance_required")
    available = value.get("available")
    if not isinstance(available, dict) or not 1 <= len(available) <= 100:
        raise ContractError("invalid_proposal_balance")
    source = {"synthetic": True, "source": value["source"], "generation": text(value.get("generation")),
              "warehouse_id": text(value.get("warehouse_id")), "available": {}}
    for sku, units in available.items():
        sku = text(sku)
        if sku in source["available"]:
            raise ContractError("duplicate_proposal_resource")
        source["available"][sku] = None if units is None else _units(units)
    return source


def _request(value):
    if not isinstance(value, dict) or value.get("synthetic") is not True:
        raise ContractError("synthetic_proposal_required")
    channel = value.get("channel")
    if channel not in CHANNELS:
        raise ContractError("unsupported_channel")
    row = {"synthetic": True, "channel": channel}
    row.update({key: text(value.get(key)) for key in ("seller_id", "external_order_id", "event_id")})
    row["package_id"] = text(value.get("package_id"), optional=True)
    revision = value.get("synthetic_revision")
    if type(revision) is not int or not 1 <= revision <= 10**9:
        raise ContractError("synthetic_revision_required")
    row["synthetic_revision"] = revision
    status = value.get("match_status")
    if not isinstance(status, str) or status not in {"matched", "held", "excluded_platform"}:
        raise ContractError("invalid_proposal_match_status")
    row["match_status"] = status
    reasons = value.get("hold_reasons", [])
    if (not isinstance(reasons, list) or len(reasons) > 20
            or any(not isinstance(code, str) or re.fullmatch(r"[a-z][a-z0-9_]{0,79}", code) is None for code in reasons)):
        raise ContractError("invalid_proposal_hold_reasons")
    if status == "matched" and reasons:
        raise ContractError("matched_proposal_has_hold")
    row["hold_reasons"] = sorted(set(reasons))
    demands = value.get("demands")
    if not isinstance(demands, list) or len(demands) > 100:
        raise ContractError("invalid_proposal_demands")
    seen, canonical = set(), []
    for part in demands:
        if not isinstance(part, dict):
            raise ContractError("invalid_proposal_demands")
        sku, units = text(part.get("component_sku")), _units(part.get("required_units"))
        if sku in seen:
            raise ContractError("duplicate_proposal_resource")
        seen.add(sku)
        if units:
            canonical.append({"component_sku": sku, "required_units": units})
    row["demands"] = sorted(canonical, key=lambda part: part["component_sku"])
    return row


def proposal_order_key(request):
    return identity(request["channel"], request["seller_id"], request["external_order_id"], request.get("package_id"))


def _used(orders, *, excluding=None):
    result = {}
    for key, order in orders.items():
        if key == excluding:
            continue
        for part in order["claim_demands"]:
            sku = part["component_sku"]
            result[sku] = result.get(sku, 0) + part["required_units"]
    return result


def project_pool(row, *, outcome=None, order_key=None):
    source = row["balance_snapshot"]
    used = _used(row["orders"])
    resources = [{"component_sku": sku, "source_available": available,
                  "proposed_units": used.get(sku, 0),
                  "remaining_units": None if available is None else available - used.get(sku, 0)}
                 for sku, available in sorted(source["available"].items())]
    result = {"mode": "synthetic_proposal", "operational_effect": False, "effects": dict(ZERO_EFFECTS),
              "pool_id": row["pool_id"], "warehouse_id": source["warehouse_id"],
              "source_generation": source["generation"], "revision": row["revision"],
              "orders": deepcopy(sorted(row["orders"].values(), key=lambda order: order["source_key"])),
              "resources": resources}
    if outcome:
        result["outcome"] = outcome
    if order_key:
        result["order"] = deepcopy(row["orders"].get(order_key))
    return result


class ProposalStore:
    def __init__(self, db):
        self.db = db

    async def initialize(self):
        await self.db[POOLS].create_index([("owner_id", 1), ("pool_id", 1)])

    async def seed_pool(self, owner_id, pool_id, snapshot):
        owner_id, pool_id = text(owner_id), text(pool_id)
        source = _snapshot(snapshot)
        await self.initialize()
        key = identity(owner_id, pool_id)
        row = {"_id": key, "owner_id": owner_id, "pool_id": pool_id, "balance_snapshot": source,
               "revision": 1, "orders": {}, "receipts": {}}
        try:
            await self.db[POOLS].insert_one(row)
            return project_pool(row, outcome="seeded")
        except DuplicateKeyError:
            current = await self.db[POOLS].find_one({"_id": key, "owner_id": owner_id})
            if not current or current["balance_snapshot"] != source:
                raise ContractError("proposal_balance_snapshot_conflict") from None
            return project_pool(current, outcome="seed_duplicate")

    async def overview(self, owner_id, pool_id):
        owner_id, pool_id = text(owner_id), text(pool_id)
        row = await self.db[POOLS].find_one({"_id": identity(owner_id, pool_id), "owner_id": owner_id})
        if not row:
            raise ContractError("proposal_pool_required")
        return project_pool(row)

    async def propose(self, owner_id, pool_id, request):
        owner_id, pool_id = text(owner_id), text(pool_id)
        request = _request(request)
        key = identity(owner_id, pool_id)
        order_key = proposal_order_key(request)
        event_key = identity(order_key, request["event_id"])
        digest = identity(request)
        collection = self.db[POOLS]
        for _ in range(40):
            current = await collection.find_one({"_id": key, "owner_id": owner_id})
            if not current:
                raise ContractError("proposal_pool_required")
            receipt = current["receipts"].get(event_key)
            if receipt:
                if receipt != digest:
                    raise ContractError("proposal_event_identity_conflict")
                return project_pool(current, outcome="duplicate", order_key=order_key)
            if len(current["receipts"]) >= MAX_RECEIPTS:
                raise ContractError("proposal_receipt_limit")
            previous = current["orders"].get(order_key)
            if previous and request["synthetic_revision"] == previous["synthetic_revision"]:
                raise ReviewConflict("proposal_revision_conflict")
            updated = deepcopy(current)
            updated["receipts"][event_key] = digest
            if previous and request["synthetic_revision"] < previous["synthetic_revision"]:
                outcome = "stale"
            else:
                if not previous and len(current["orders"]) >= MAX_ORDERS:
                    raise ContractError("proposal_order_limit")
                reasons = list(request["hold_reasons"])
                claims = deepcopy(previous["claim_demands"]) if previous else []
                outcome = request["match_status"]
                if outcome == "matched":
                    used = _used(current["orders"], excluding=order_key)
                    available = current["balance_snapshot"]["available"]
                    if any(part["component_sku"] not in available or available[part["component_sku"]] is None for part in request["demands"]):
                        outcome, reasons = "held", ["balance_unproven"]
                    elif any(used.get(part["component_sku"], 0) + part["required_units"] > available[part["component_sku"]] for part in request["demands"]):
                        outcome, reasons = "held", ["insufficient_proposal_capacity"]
                    else:
                        claims = deepcopy(request["demands"])
                        outcome = "allocated" if claims else "released"
                updated["orders"][order_key] = {key: deepcopy(request[key]) for key in (
                    "channel", "seller_id", "external_order_id", "package_id", "event_id", "synthetic_revision", "match_status")}
                updated["orders"][order_key].update(source_key=order_key, proposal_status=outcome,
                    requested_demands=deepcopy(request["demands"]), claim_demands=claims,
                    capacity_held=bool(claims and outcome in {"held", "excluded_platform"}), hold_reasons=reasons)
            updated["revision"] += 1
            updated["updated_at"] = datetime.now(timezone.utc).isoformat()
            changed = await collection.replace_one({"_id": key, "owner_id": owner_id, "revision": current["revision"]}, updated)
            if changed.modified_count == 1:
                return project_pool(updated, outcome=outcome, order_key=order_key)
        raise ReviewConflict("proposal_concurrent_update")
