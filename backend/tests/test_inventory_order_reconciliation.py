"""Inventory intake uses physical identities, independently of shipping gates."""
from copy import deepcopy
from datetime import datetime, timezone
from types import SimpleNamespace
import pytest
from fastapi import HTTPException

from inventory_order_reconciliation import select_line_stock, intake_status, validate_source_items


def row(key="lot-a", quantity=100, variant="red", specs=None):
    return {"key": key, "location_id": "bin-a", "warehouse_id": "warehouse-a",
            "item_index": 0, "receipt_id": key, "remaining": quantity,
            "on_hand": quantity, "salla_variant_id": variant,
            "partial_product_ids": {"10", "product-a"},
            "identifiers": {"10", "product-a", "shared-sku"},
            "preparation_state": "ready_complete", "specifications": specs or {}}


def item(**changes):
    return SimpleNamespace(order_item_id="line-a", product_id="10", parent_product_id=None,
        variant_id="red", sku="shared-sku", quantity=2, options_raw=[], options_normalized={},
        custom_fields=[], color=None, size=None, material=None, **changes)


def test_reservation_is_independent_of_address_payment_and_shipping_readiness():
    order = SimpleNamespace(status="under_review", status_native="pending_review",
        payment=SimpleNamespace(method="cod", status="unpaid"), shipping=None,
        cancelled_at=None, refunded_at=None)
    assert intake_status(order) == "pending_review"


def test_unpaid_abandoned_outside_pending_review_is_not_automatically_reserved():
    order = SimpleNamespace(status="pending_payment", status_native="pending_payment",
        cancelled_at=None, refunded_at=None)
    assert intake_status(order) == "outside_intake"


def test_exact_variant_never_takes_a_sibling_with_the_same_product_or_sku():
    rows = [row("wrong", 100, "blue"), row("right", 2, "red")]
    selected = select_line_stock(item(), {"salla_product_id": "10", "mezan_product_id": "product-a"}, rows)
    assert [a["inventory_row_key"] for a in selected["inventory_allocations"]] == ["right"]
    assert rows[0]["remaining"] == 100
    assert rows[1]["remaining"] == 0


def test_partial_stock_is_reserved_with_an_explicit_shortage():
    rows = [row(quantity=1)]
    selected = select_line_stock(item(), {"salla_product_id": "10", "mezan_product_id": "product-a"}, rows)
    assert selected["stock_quantity"] == 1
    assert selected["shortage_quantity"] == 1
    assert selected["inventory_available"] is True


def test_shared_pool_cannot_be_proposed_twice_inside_one_order():
    rows = [row(quantity=3)]
    product = {"salla_product_id": "10", "mezan_product_id": "product-a"}
    first = select_line_stock(item(), product, rows)
    second = select_line_stock(item(), product, rows)
    assert first["stock_quantity"] == 2
    assert second["stock_quantity"] == 1
    assert second["shortage_quantity"] == 1


def test_issued_units_are_not_reserved_again_on_source_replay():
    selected = select_line_stock(item(), {"salla_product_id": "10", "mezan_product_id": "product-a"},
        [row(quantity=98)], issued_quantity=2)
    assert selected["stock_quantity"] == 0
    assert selected["shortage_quantity"] == 0


def test_sku_alone_is_not_authoritative_product_identity():
    stock = row()
    stock["partial_product_ids"] = {"other-product"}
    stock["identifiers"] = {"other-product", "shared-sku"}
    selected = select_line_stock(item(), {"salla_product_id": "10", "mezan_product_id": "product-a"}, [stock])
    assert selected["stock_quantity"] == 0


def test_absent_variant_cannot_select_an_arbitrary_sibling():
    source = item()
    source.variant_id = None
    with pytest.raises(HTTPException) as exc:
        select_line_stock(source, {"salla_product_id": "10", "mezan_product_id": "product-a"},
            [row("red", 1, "red"), row("blue", 1, "blue")])
    assert exc.value.detail["code"] == "inventory_variant_identity_required"


@pytest.mark.parametrize("quantity", [None, True, False, "bad", 0, -1, float("inf")])
def test_display_quantity_defaults_cannot_authorize_stock(quantity):
    source = item()
    source.source_item_id = "source-line"
    source.quantity = 1
    result = validate_source_items(SimpleNamespace(items=[source]), {"items": [{"id": "source-line", "quantity": quantity}]})
    assert result["source_line_errors"][source.order_item_id] == "inventory_source_quantity_required"


def test_generated_display_identity_is_not_a_physical_line_identity():
    source = item()
    source.source_item_id = None
    source.order_item_id = "salla:order:generated:hash"
    result = validate_source_items(SimpleNamespace(items=[source]), {"items": [{"quantity": 2}]})
    assert result["source_identity_uncertain"] is True
    assert result["source_line_errors"][source.order_item_id] == "inventory_source_line_identity_required"


def test_customization_must_match_finished_physical_stock():
    rows = [row(specs={"الاسم": "اسم مختلف"})]
    selected = select_line_stock(item(), {"salla_product_id": "10", "mezan_product_id": "product-a"}, rows)
    assert selected["stock_quantity"] == 0


def test_cancel_and_refund_release_only_unissued_reservations():
    for value in ("cancelled", "refunded", "ملغي"):
        assert intake_status(SimpleNamespace(status=value, status_native=None,
            cancelled_at=None, refunded_at=None)) == "cancelled"
