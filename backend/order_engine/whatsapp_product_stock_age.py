"""Private stock age evidence from verified original posted receipts.

The current location's placed_at/updated_at and a preparation order's received_at
are not necessarily the origin of a lot. Only an exact original posted receipt
with verified lineage may contribute to age; unknown lots remain unknown.
No source scan, storage, stock availability promise, or discount authority.
"""
from datetime import timedelta
from decimal import Decimal

if __package__:
    from .whatsapp_product_commercial_facts import _number, _stamp, MAX_ROWS
else:
    from whatsapp_product_commercial_facts import _number, _stamp, MAX_ROWS


def summarize_lot_age(lots, receipts, *, now, coverage_verified):
    """Accept completed owner/product-scoped available-lot evidence only.

    The trusted producer must establish exact origin lineage and completeness.
    Amounts here are pieces, not product values. Return weighted age only if
    every positive available lot can be joined to its original posted receipt.
    """
    current = _stamp(now)
    if (coverage_verified is not True or current is None or type(lots) is not list
            or type(receipts) is not list or len(lots) > MAX_ROWS or len(receipts) > MAX_ROWS):
        return None
    by_id = {}
    for receipt in receipts:
        if type(receipt) is not dict or type(receipt.get("receipt_id")) is not str:
            return None
        key = receipt["receipt_id"]
        if not key or key in by_id:
            return None
        by_id[key] = receipt
    total, weighted = Decimal(0), Decimal(0)
    oldest = None
    seen = set()
    product_scope = None
    for lot in lots:
        if (type(lot) is not dict or type(lot.get("lot_id")) is not str
                or not lot["lot_id"] or lot["lot_id"] in seen
                or lot.get("unit") != "piece" or lot.get("availability_verified") is not True):
            return None
        seen.add(lot["lot_id"])
        product = lot.get("product_id")
        if type(product) is not str or not product or (product_scope is not None and product != product_scope):
            return None
        product_scope = product
        quantity = _number(lot.get("available"))
        if quantity is None:
            return None
        if quantity == 0:
            continue
        if lot.get("origin_lineage_verified") is not True:
            return None
        key = lot.get("origin_receipt_id")
        if type(key) is not str:
            return None
        receipt = by_id.get(key)
        if (receipt is None or receipt.get("status") != "posted"
                or receipt.get("original_receipt_verified") is not True
                or type(lot.get("product_id")) is not str or not lot["product_id"]
                or receipt.get("product_id") != lot["product_id"]
                or receipt.get("variant_id") != lot.get("variant_id")):
            return None
        posted = _stamp(receipt.get("posted_at"))
        if posted is None or posted > current:
            return None
        days = (current-posted).days
        total += quantity
        weighted += quantity*days
        oldest = days if oldest is None else max(oldest, days)
    if not total:
        return None
    return {"basis": "verified_origin_posted_receipt_age",
            "weighted_age_days": str((weighted/total).quantize(Decimal("0.01"))),
            "oldest_available_lot_days": oldest,
            "inventory_age_verified": True,
            "saleability_verified": False, "can_commit_offer": False}
