"""Read and verify a bin as independent physical lots, not a single product.

No writer or reservation state is modified here. UI hints are separate from
admission: writes re-check exact receipt provenance in their transaction.
"""
from decimal import Decimal, InvalidOperation

QUANTITY_TOLERANCE = Decimal(".000001")


def _number(value):
    if type(value) not in (int, float):
        return None
    try:
        value = Decimal(str(value))
    except (TypeError, ValueError, InvalidOperation):
        return None
    return value if value.is_finite() and 0 <= value <= Decimal("1000000000000") else None


def _typed_identity(item):
    if item.get("item_type") == "stock_component" or item.get("resource_id"):
        key = item.get("resource_id")
        return ("component", str(key)) if isinstance(key, (int, str)) and not isinstance(key, bool) and str(key).strip() else None
    # Prefer canonical identity. Do not group across guessed SKU/name aliases.
    key = item.get("mezan_product_id") or item.get("product_id")
    return ("product", str(key)) if isinstance(key, (int, str)) and not isinstance(key, bool) and str(key).strip() else None


def read_occupancy(location):
    """Return (rows, total) or None. A malformed occupied bin is not empty."""
    occupancy = location.get("occupancy")
    if occupancy is None:
        return ([], Decimal(0)) if location.get("state") == "empty" else None
    if not isinstance(occupancy, dict) or not isinstance(occupancy.get("items"), list):
        return None
    total = _number(occupancy.get("total_quantity"))
    if total is None:
        return None
    rows = occupancy["items"]
    summed = Decimal(0)
    for row in rows:
        if not isinstance(row, dict):
            return None
        qty = _number(row.get("quantity"))
        if qty is None:
            return None
        summed += qty
    if abs(total - summed) > QUANTITY_TOLERANCE:
        return None
    if summed and location.get("state") == "empty":
        return None
    return rows, summed


def as_number(value):
    return int(value) if value == value.to_integral_value() else float(value)


def occupancy_summary(location):
    known = read_occupancy(location)
    unknown = {"occupancy_known": False, "total_quantity": None,
               "distinct_product_count": None, "distinct_component_count": None,
               "product_piece_count": None, "remaining_capacity": None}
    if known is None:
        return unknown
    items, qty = known
    products = set(); components = set(); pieces = Decimal(0)
    for item in items:
        amount = _number(item["quantity"])
        if not amount:
            continue
        identity = _typed_identity(item)
        if identity is None or identity[0] == "product" and amount != amount.to_integral_value():
            return {**unknown, "total_quantity": as_number(qty)}
        if identity[0] == "component":
            components.add(identity[1])
        else:
            products.add(identity[1])
            pieces += amount
    limit = location.get("max_items")
    maximum = _number(limit) if limit is not None else None
    if limit is not None and maximum is None:
        return unknown
    return {"occupancy_known": True, "total_quantity": as_number(qty),
            "distinct_product_count": len(products), "distinct_component_count": len(components),
            "product_piece_count": int(pieces),
            "remaining_capacity": as_number(max(Decimal(0), maximum-qty)) if maximum is not None else None}


async def verified_bin_lots(db, owner, location, *, allow_standalone=True):
    """Admit a mix only when every positive existing lot has native evidence.

    Standalone proofs are immutable and receipt-ID-bound; a consumed Salla
    opening uses the existing eligibility certificate instead. Costed lots
    and cutover physical pending receipts use established source-specific
    evidence readers. Unknown or duplicate lots never become eligible.
    """
    parsed = read_occupancy(location)
    if parsed is None or not occupancy_summary(location)["occupancy_known"]:
        return False
    items, _ = parsed
    positive = [row for row in items if _number(row["quantity"])]
    if not positive:
        return True
    from operational_opening_inventory import STANDALONE_SOURCES, projected_evidence
    from operational_balance_store import digest
    from operational_physical_receipts import SOURCE as PHYSICAL, verified_pending
    from fulfillment_v2_routes import _inventory_eligibility, _load_inventory_evidence
    seen = set(); unresolved = []
    for item in positive:
        rid = item.get("receipt_id") or item.get("lot_id")
        if not isinstance(rid, str) or not rid or rid in seen:
            return False
        seen.add(rid)
        source = item.get("source_type")
        if source in STANDALONE_SOURCES:
            if not allow_standalone:
                return False
            proof = await db["mezan_inventory_receipts_v2"].find(
                {"_id": rid, "id": rid, "user_id": owner}).limit(2).to_list(2)
            source_line = item.get("source_line_id")
            if (len(proof)!=1 or not isinstance(source_line,str) or not source_line.isascii()
                    or not source_line.isdigit() or len(source_line)>4
                    or item.get("lot_id")!=rid or item.get("receipt_id")!=rid
                    or not isinstance(item.get("source_id"),str)
                    or digest([source,owner,item["source_id"],int(source_line)]) != rid):
                return False
            if projected_evidence(location,item,proof):
                continue
            if source == 'standalone_inventory_purchase_receipt':
                from operational_inventory_purchase_returns import residual_evidence
                key = (str(location['id']), rid)
                evidence = {key: proof}
                await residual_evidence(db,owner,{key[0]:location},evidence)
                if projected_evidence(location,item,evidence[key]):
                    continue
                return False
            # Salla may already have a consumed residual; never fabricate
            # a changed receipt quantity or override the original cost.
        elif source == PHYSICAL:
            if await verified_pending(db,owner,location,item):
                continue
            return False
        unresolved.append(item)
    if unresolved:
        evidence = await _load_inventory_evidence(db,owner,[location])
        for item in unresolved:
            if _inventory_eligibility(location,item,evidence):
                return False
    return True
