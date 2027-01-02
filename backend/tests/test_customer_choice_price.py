import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from order_cost_authority import calculate_catalog_line_cost
import supplier_receiving_routes as receiving


def test_customer_choice_base_and_extras():
    for label, amount, base, expected in [
        ("المنتج", 150, None, 150), ("المنتج", 200, 0, 200),
        ("المنتج", 350, 10, 360), ("التطريز", 8, None, 98),
    ]:
        for salla in [0, 90]:
            with patch("report_option_identity.resolve_report_choices", return_value=([True, False], [])):
                result = calculate_catalog_line_cost(
                    {"quantity": 2, "sku": "AMS13422"}, product={"cost_price": salla},
                    profile={"base_cost": base}, product_bindings=[], resources={},
                    option_bindings=[dict(id=str(i), mode="direct", option_id="122452799",
                                          value_id=str(i), option_name=label, direct_amount=price)
                                     for i, price in enumerate([amount, 999], 1)])
            if label == "التطريز" and not salla:
                assert not result["base_complete"]
            else:
                assert result["base_complete"] and result["line_total"] == 2 * expected


def test_choice_receipt_only_updates_matched_binding():
    choice = dict(id="girl", option_id="122452799", value_id="769376234",
                  amount=150, halalas=15000, currency="SAR", quantity="1")
    delta = receiving._choice_price_change({"product_choice_targets": [choice]}, 16300, 16800)
    assert delta["after_choice_halalas"] == 14500
    bindings = SimpleNamespace(update_one=AsyncMock(return_value=SimpleNamespace(matched_count=1)))
    db = {receiving.PRODUCTS: SimpleNamespace(find_one=AsyncMock(return_value={"salla_product_id": "165436168"})),
          receiving.BINDINGS: bindings, receiving.AUDIT: SimpleNamespace(insert_many=AsyncMock()),
          receiving.PIECES: SimpleNamespace(count_documents=AsyncMock(return_value=1))}
    change = dict(delta, change_type="product_price", product_id="165436168", after_halalas=16300)
    asyncio.run(receiving.apply_supplier_invoice_price_changes(
        db, user_id="owner", actor={"id": "staff"}, invoice_id="invoice", changes=[change, change],
        changed_at=None, mongo_session="session"))
    bindings.update_one.assert_awaited_once()
    selector, update = bindings.update_one.await_args.args
    assert selector["value_id"] == "769376234" and selector["user_id"] == "owner"
    assert update["$set"]["direct_amount"] == 145 and "price" not in update["$set"]


def test_reference_matches_customer_value_without_base():
    rows = [dict(id=key, mode="direct", option_id="122452799", option_name="المنتج",
                 value_id=key, value_name=name, direct_amount=price)
            for key, name, price in [("769376234", "بناتي", 150), ("2141249259", "نسائي", 200),
                                     ("1234042356", "بناتي+نسائي", 350)]]
    db = {receiving.PRODUCTS: SimpleNamespace(find_one=AsyncMock(return_value={"salla_product_id": "165436168"})),
          receiving.COST_PROFILES: SimpleNamespace(find_one=AsyncMock(return_value={})),
          receiving.BINDINGS: SimpleNamespace(find=lambda *a, **kw: SimpleNamespace(to_list=AsyncMock(return_value=rows)))}
    for row in rows:
        piece = {"product_id": "165436168", "product_options_snapshot": {"المنتج": row["value_name"]}}
        ref = asyncio.run(receiving._supplier_product_reference_price(db, user_id="owner", piece=piece))
        assert ref["reference_product_price_complete"]
        assert ref["reference_product_unit_price_halalas"] == row["direct_amount"] * 100
        assert [x["id"] for x in ref["product_choice_targets"]] == [row["id"]]


def test_choice_invoice_keeps_base_and_requires_permission():
    choice = dict(id="girl", option_id="122452799", value_id="769376234",
                  amount=150, halalas=15000, currency="SAR", quantity="1")
    scan = dict(product_id="165436168", piece_id="one", product_choice_targets=[choice],
                reference_product_price_complete=True, reference_product_price_source="mezan_v2_base",
                reference_product_unit_price_halalas=16800, reference_product_option_cost_halalas=15800)
    line = receiving.SupplierReceivingInvoiceLineRequest(piece_ids=["one"], services=[],
                                                           product_unit_price_halalas=15300)
    def build(permissions):
        return receiving.build_supplier_receiving_invoice(session={}, scans=[scan],
            requested_lines=[line], saved_at=None, permissions=permissions)

    try:
        build(set())
    except receiving.HTTPException as exc:
        assert exc.status_code == 403
    else:
        raise AssertionError("missing edit permission")
    allowed = {receiving.EDIT_PRODUCT_PRICE_PERMISSION}
    invoice = build(allowed)
    assert invoice["total_halalas"] == 15300 and not invoice["liability_created"]
    change, = invoice["price_changes"]
    assert change["after_base_halalas"] == change["before_base_halalas"] == 1000
    assert change["after_choice_halalas"] == 13500
    scan["product_choice_targets"].append(dict(choice, id="other"))
    try:
        build(allowed)
    except receiving.HTTPException as exc:
        assert exc.status_code == 409
    else:
        raise AssertionError("ambiguous price must not change a product")
