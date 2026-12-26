"""Bind an existing operational lot to an approved G47 opening, without a second receipt of goods."""
import hashlib
import json
from decimal import Decimal

from salla_opening_amount import saved_opening


def amount_matches(entry, proof, quantity, cost):
    result = entry.get("result") or {}
    amounts = saved_opening(result)
    if not amounts or amounts["approved_quantity"] != quantity or Decimal(amounts["approved_cost"]) != cost:
        return False
    line = result["lines"][0]
    return (line.get("kind") == "product"
            and line.get("inventory_identity") == proof.get("inventory_identity")
            and ("purchase_configuration" not in proof or line.get("purchase_configuration") == proof["purchase_configuration"])
            and line.get("unit_cost") == proof.get("operational_unit_cost")
            and line.get("total_cost") == proof.get("operational_total_cost")
            and all(line.get(k) == proof.get(k) for k in (
                "location_id", "warehouse_id", "quantity", "specifications", "unit", "preparation_state")))


async def verify_lot(db, owner, location, item, identity, quantity, cost):
    from operational_balance_store import digest
    from operational_opening_inventory import PENDING, RECEIPTS, projected_evidence
    from standalone_inventory_entry import ENTRIES, SOURCE
    from opening_inventory_service import fail

    provider = identity.get("salla_product_id")
    variant = str(identity.get("variant_id") or "")
    key = json.dumps([str(provider), variant], separators=(",", ":")).encode()
    token = "salla-opening-" + hashlib.sha256(key).hexdigest()
    batch = digest([SOURCE, owner, token])
    rid = digest([SOURCE, owner, batch, 0])
    if (not provider or identity["item_type"] != "product" or item.get("condition") != "good"
            or item.get("valuation_status") != PENDING or item.get("source_type") != SOURCE
            or item.get("source_id") != batch or item.get("source_line_id") != "0"
            or item.get("receipt_id") != rid or item.get("lot_id") != rid
            or item.get("quantity") != quantity or not item.get("configuration_key")
            or any(item.get(k) != identity.get(k) for k in ("item_type", "sku", "product_id", "mezan_product_id", "salla_variant_id"))):
        fail("opening_lot_identity_mismatch")
    for row in (item, location):
        if (row.get("receipt_confirmed") is False or any(
                row.get(k) and row[k] not in ("good", "sellable", "accepted", "passed")
                for k in ("condition", "quality_status", "inspection_status", "saleability_status"))):
            fail("opening_lot_condition_blocked")
    entry = await db[ENTRIES].find_one({"_id": batch, "user_id": owner, "source_type": SOURCE}) or {}
    proof = await db[RECEIPTS].find_one({"_id": rid, "user_id": owner}) or {}
    if (entry.get("id") != batch or entry.get("financial_effect") != "none"
            or (entry.get("result") or {}).get("batch_id") != batch
            or not isinstance(proof.get("inventory_identity"), dict)
            or proof.get("configuration_key") != item.get("configuration_key")
            or not projected_evidence(location, item, [proof])
            or not amount_matches(entry, proof, quantity, cost)):
        fail("opening_lot_evidence_mismatch")
    if await db[RECEIPTS].find_one({"user_id": owner, "adopted_receipt_ids": rid}):
        fail("opening_lot_already_adopted")
    if (await db["mezan_inventory_reservations_v2"].find_one({"user_id": owner, "status": "active",
            "allocations.inventory_row_key": "receipt:" + rid})
            or await db["mezan_component_consumption_units_v1"].find_one({"user_id": owner, "state": "reserved",
                "allocations.lot_id": rid})):
        fail("opening_reservations_require_reconciliation")
    return {"prior_lot": item, "prior_proof_digest": digest(proof), "entry_digest": digest(entry)}

