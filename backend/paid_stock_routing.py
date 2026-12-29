"""Paid intake only. File eligibility never certifies assembly completion."""
from fastapi import HTTPException

from option_preparation_plan import INTERNAL, READY
from stock_order_files import (classify, conflict, enabled, manual_payment, order_is_active,
                               payment_is_eligible, positive, shipping_address_is_complete, verify)


def candidate(order, workflow):
    from order_review_routes import _is_pending_review_order
    from review_local_policy import execution_status_allowed

    workflow = workflow or {}
    if (not enabled() or not order.items or workflow.get("stage", "pending_review") != "pending_review"
            or any(workflow.get(k) for k in (
                "items", "operational_items", "review_completion_operation_id", "completion_mode",
                "claim_batch_id", "stock_route", "stock_file", "customer_service_instructions",
                "default_actions", "experiment_mode", "reviewed_at", "salla_status_sync_state"))):
        return False
    payment = order.payment
    return bool(payment and order_is_active(order) and _is_pending_review_order(order)
                and execution_status_allowed(order.status, getattr(order, "status_native", None))
                and shipping_address_is_complete(order.shipping) and not manual_payment(order)
                and payment_is_eligible(payment)
                and float(getattr(payment, "remaining_amount", None) or 0) == 0
                and not getattr(payment, "has_remaining_amount", False))


async def intake_rows(db, owner, order):
    from order_item_engine.mapper import map_order_item_identities
    from order_review_export_controls import ASSIGNMENT_DEFAULTS
    from order_review_product_defaults import DEFAULTS, append_template_cards, product_key, specifications
    from order_review_routes import _now
    from review_gift_address import require_gift_address

    source = await db.unified_orders.find_one({"user_id": owner, "order_number": order.order_number}) or {}
    require_gift_address(source)
    raw = (source.get("raw_by_source") or {}).get("salla_direct") or {}
    if raw.get("address_incomplete") or raw.get("notes") or not raw.get("items"):
        conflict("stock_review_required")
    identities = map_order_item_identities(order)
    keys = {product_key(i) for i in identities}
    if None in keys or len(identities) != len(order.items):
        conflict("stock_identity_changed")

    async def settings(collection):
        records = await db[collection].find({"user_id": owner, "product_key": {"$in": list(keys)}}).to_list(len(keys)+1)
        result = {r["product_key"]: r for r in records}
        if len(result) != len(records):
            conflict("stock_identity_changed")
        return result

    assignments = await settings(ASSIGNMENT_DEFAULTS)
    defaults = await settings(DEFAULTS)
    items = {i.order_item_id: i for i in order.items}
    rows, cards = [], []
    for identity in identities:
        key = product_key(identity)
        item = items.get(identity.order_item_id)
        if not item or not item.order_item_id or not key.startswith('product:'):
            conflict("stock_identity_changed")
        assignment = assignments.get(key) or {}
        employee = assignment.get("assigned_employee_id")
        route = assignment.get("preparation_route") or (INTERNAL if employee else None)
        if route and route not in (READY, INTERNAL):
            conflict("stock_service_requires_review")
        rows.append(dict(order_item_id=item.order_item_id, product_id=getattr(item, "product_id", None),
                         product_name=item.name, sku=item.sku, quantity=positive(item.quantity),
                         selected_image_url=item.image_url, assigned_employee_id=employee,
                         route_source="product_default", preparation_route=route, _resolve_options=True))
        append_template_cards(cards, defaults.get(key) or {}, specifications(identity),
                              order, identity, key, _now())
    return rows, cards


async def route(db, owner, order, workflow, ticket):
    from fulfillment_v2_routes import (WORKFLOWS, assert_component_acceptance,
        build_order_fulfillment_decision, operational_owner, _store_auto_route)
    selector = {"user_id": owner, "order_number": order.order_number}

    async def promote(scoped):
        await assert_component_acceptance(scoped, ticket=ticket)
        latest = await scoped[WORKFLOWS].find_one(selector, {"_id": 0})
        if latest != workflow or not candidate(order, latest):
            conflict("stock_review_changed")
        rows, cards = await intake_rows(scoped, owner, order)
        decision = await build_order_fulfillment_decision(
            scoped, user_id=owner, order=order, review_items=rows, operational_items=cards,
            paid_intake=True)
        for row in rows:
            row.pop("_resolve_options")
        fields = await classify(scoped, owner, order, decision, intake=rows)
        fields.update(operational_items=cards, paid_stock_intake=True)
        await verify(scoped, {**selector, **fields, "stage": "ready_to_ship",
                              "fulfillment_decision": decision}, order)
        result = await _store_auto_route(scoped, user_id=owner, order=order, workflow=latest,
            current_stage="pending_review", decision=decision, stock_fields=fields)
        if not result["promoted"]:
            conflict("stock_review_changed")
        return result

    try:
        return await operational_owner(db, owner, promote)
    except HTTPException as error:
        # Catch outside the transaction. A rejected file must leave no partial holds.
        code = error.detail.get("code") if isinstance(error.detail, dict) else None
        if error.status_code != 409 or not code or not code.startswith((
                "option_", "stock_", "invalid_stock_", "gift_recipient_", "preparation_catalog",
                "inventory_ineligible_", "inventory_reservation_")):
            raise
        return {"promoted": False, "reverted": False, "stage": "pending_review", "reason": code}
