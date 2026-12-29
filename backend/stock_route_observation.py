"""Owner-only projection of current stock routing. No retries or reservations."""
from stock_order_files import WORKFLOWS, enabled, manual_payment, shipping_address_is_complete, payment_is_eligible


async def stock_route_observation(db, owner, order):
    from fulfillment_v2_routes import COMPONENT_LIFECYCLES
    from paid_stock_routing import candidate
    from review_gift_address import gift_address_review
    from order_review_routes import _is_pending_review_order
    query = {"user_id": owner, "order_number": order.order_number}
    w = await db[WORKFLOWS].find_one(query, {"_id": 0}) or {}
    if w.get("stock_route") in ("mixed", "full"):
        if w.get("assembly_status") == "completed":
            return "assembled"
        if w.get("stage") not in ("ready_to_ship", "reviewed", "in_progress"):
            return "stage"
        if w["stock_route"] == "mixed":
            return "mixed"
        return "working" if w.get("stock_file") else "waiting"
    if not _is_pending_review_order(order):
        return None
    if not enabled():
        return "disabled"
    if not order.items:
        return "items"
    if not order.payment or not payment_is_eligible(order.payment):
        return "payment"
    if manual_payment(order):
        return "manual"
    if order.payment.has_remaining_amount or float(order.payment.remaining_amount or 0) != 0:
        return "payment"
    if not shipping_address_is_complete(order.shipping):
        return "address"
    if not candidate(order, w):
        return "workflow"
    source = await db.unified_orders.find_one(query) or {}
    raw = (source.get("raw_by_source") or {}).get("salla_direct") or {}
    if raw.get("address_incomplete") or gift_address_review(source)["blocked"]:
        return "address"
    if raw.get("notes"):
        return "notes"
    lifecycle = await db[COMPONENT_LIFECYCLES].find_one(query, {"error_code": 1, "state": 1}) or {}
    code = lifecycle.get("error_code")
    if isinstance(code, str) and code.startswith(("stock_", "option_", "component_", "inventory_", "bundle_", "gift_recipient_", "preparation_catalog")):
        import re
        if re.fullmatch("[a-z_]{3,80}", code):
            return code
    return {"blocked": "blocked", "awaiting_eligibility": "eligibility", "pending": "pending"}.get(lifecycle.get("state"), "unrouted")
