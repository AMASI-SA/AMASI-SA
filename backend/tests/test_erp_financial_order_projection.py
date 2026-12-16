"""Canonical total versus complete original details, with explicit unknowns."""
from copy import deepcopy

import pytest

from erp_order_source.financial_order_projection import financial_revision, project_financial_order
from erp_order_source import financial_order_projection as projection_module
from test_erp_financial_order_wire import ready, request
from test_erp_financial_wire import CONFIG, NOW


PRIVATE = "SYNTHETIC_PRIVATE_OPTIONS_AND_CONTACT_2457"


def facts():
    expected = ready()
    order = expected["canonical"]
    original = {"id": 60001, "reference_id": "60002", "currency": "SAR",
        "created_at": order["created_at"], "payment_method": "mada", "status": {"slug": "processing", "name": "قيد التنفيذ"},
        "amounts": {"total": {"amount": "326.24", "currency": "SAR"},
            "shipping": {"amount": "26.24", "currency": "SAR"}, "discount": {"amount": "0.00", "currency": "SAR"},
            "tax": {"percent": "15", "amount": {"amount": "42.55", "currency": "SAR"}}},
        "is_pending_payment": False, "customer": {"id": "customer-2457", "name": PRIVATE, "mobile": PRIVATE},
        "payment_actions": {"remaining_action": {"paid_amount": {"amount": "326.24", "currency": "SAR"},
                "remaining_amount": {"amount": "0.00", "currency": "SAR"}, "has_remaining_amount": False}},
        "items": [{"id": item["id"], "sku": item["sku"], "name": PRIVATE, "quantity": item["quantity"], "options": [PRIVATE],
            "amounts": {"price_without_tax": {"amount": item["unit_price"], "currency": "SAR"},
                "total_discount": {"amount": item["discount_amount"], "currency": "SAR"},
                "tax": {"amount": {"amount": item["tax_amount"], "currency": "SAR"}},
                "total": {"amount": item["total"], "currency": "SAR"}}} for item in order["items"]]}
    row = {"_id": "unified-row-2457", "user_id": CONFIG.owner_id, "order_id": "60001", "order_number": "60002",
        "currency": "SAR", "total_amount": 326.24, "order_status_slug": "processing", "order_status": "قيد التنفيذ",
        "field_sources": {"total_amount": "make"}, "customer_name": PRIVATE, "customer_mobile": PRIVATE,
        "products": [deepcopy(item) for item in order["items"]]}
    observation = {"original_order": original, "order_sha256": "b" * 64,
                   "source_revision": "original-revision-2457", "observed_at": NOW.isoformat()}
    return row, observation


def line_discount_facts(header):
    row, observation = facts()
    original = observation["original_order"]
    item = original["items"][0]
    item["quantity"] = "2"
    item["amounts"]["price_without_tax"]["amount"] = "100.00"
    item["amounts"]["total_discount"]["amount"] = "10.00"
    item["amounts"]["tax"]["amount"]["amount"] = "28.50"
    item["amounts"]["total"]["amount"] = "218.50"
    original["items"] = [item]
    amounts = original["amounts"]
    amounts["total"]["amount"] = "218.50"
    amounts["shipping"]["amount"] = "0.00"
    amounts["tax"]["amount"]["amount"] = "28.50"
    amounts.pop("discount")
    if header == "array":
        amounts["discounts"] = []
    elif header == "zero":
        amounts["discount"] = {"amount": "0.00", "currency": "SAR"}
    original["payment_actions"]["remaining_action"]["paid_amount"]["amount"] = "218.50"
    row["total_amount"] = "218.50"
    row["products"] = [{"id": item["id"], "sku": item["sku"], "quantity": "2", "unit_price": "100.00",
                        "discount_amount": "10.00", "tax_amount": "28.50", "total": "218.50"}]
    return row, observation


def project(row=None, observation=None):
    first, second = facts()
    return project_financial_order(row if row is not None else first, observation or second, request())


def test_existing_canonical_total_32624_reconciles_with_two_complete_original_lines():
    row, observation = facts()
    before = deepcopy((row, observation))
    result = project(row, observation)
    assert result["status"] == "ready", result
    assert result["canonical"]["total_amount"] == "326.24"
    assert len(result["canonical"]["items"]) == 2
    assert result["canonical"]["payment"]["paid_amount"] == "326.24"
    assert result["canonical"]["payment"]["remaining_amount"] == "0.00"
    assert result["basis"]["chosen_path"] == "unified_orders.total_amount"
    assert result["basis"]["items_path"] == "original_order.items"
    assert result["source_proof"]["original_tax_amount"] == "42.55"
    assert result["source_proof"]["original_tax_percent"] == "15"
    assert PRIVATE not in str(result)
    assert before == (row, observation)


@pytest.mark.parametrize("discounts,expected", [
    ([], "0"),
    ([{"discount": "0.75", "currency": "SAR", "discounted_shipping": "0.25"}], "0.75"),
    ([{"discount": "1.25", "currency": "SAR"},
      {"discount": "2.50", "currency": "SAR"}], "3.75"),
])
def test_salla_discount_array_preserves_explicit_money_and_invoice_total(discounts, expected):
    row, observation = facts()
    amounts = observation["original_order"]["amounts"]
    amounts.pop("discount")
    amounts["discounts"] = deepcopy(discounts)
    amounts["shipping_cost"] = amounts.pop("shipping")
    before = deepcopy((row, observation))
    result = project(row, observation)
    assert result["status"] == "ready", result
    assert result["canonical"]["discount_amount"] == expected
    assert result["canonical"]["total_amount"] == "326.24"
    assert result["canonical"]["shipping_amount"] == "26.24"
    assert before == (row, observation)


@pytest.mark.parametrize("entry,code", [
    ({}, "financial_fields_missing"),
    ({"discount": None}, "financial_fields_missing"),
    ({"discount": True}, "financial_fields_missing"),
    ({"discount": "not-money"}, "financial_fields_missing"),
    ({"discount": "-1.00"}, "financial_fields_missing"),
    ({"discount": "NaN"}, "financial_fields_missing"),
    ({"discount": "1.00", "currency": "AED"}, "canonical_salla_currency_conflict"),
    ({"discount": {"amount": "1.00", "currency": "AED"}, "currency": "SAR"},
     "canonical_salla_currency_conflict"),
    (None, "financial_fields_missing"),
])
def test_salla_discount_array_never_skips_unknown_or_foreign_money(entry, code):
    row, observation = facts()
    amounts = observation["original_order"]["amounts"]
    amounts.pop("discount")
    amounts["discounts"] = [{"discount": "0.75", "currency": "SAR"}, entry]
    result = project(row, observation)
    assert result["status"] == "conflict" and result["code"] == code
    assert "canonical" not in result


@pytest.mark.parametrize("header,expected", [("array", "0"), ("zero", "0.00"), ("missing", None)])
def test_line_discounts_remain_separate_from_original_header_discount(header, expected):
    row, observation = line_discount_facts(header)
    result = project(row, observation)
    assert result["status"] == "ready", result
    canonical = result["canonical"]
    assert canonical["discount_amount"] == expected
    assert canonical["items"][0]["discount_amount"] == "10.00"
    assert canonical["items"][0]["quantity"] == "2"
    assert canonical["total_amount"] == "218.50"


@pytest.mark.parametrize("incorrect", [0.0, 11.0])
def test_line_discount_dto_aggregate_is_still_verified(monkeypatch, incorrect):
    actual_normalize = projection_module.normalize
    def altered(raw):
        return actual_normalize(raw).model_copy(update={"discount_amount": incorrect})
    monkeypatch.setattr(projection_module, "normalize", altered)
    row, observation = line_discount_facts("array")
    result = project(row, observation)
    assert result["status"] == "conflict" and result["code"] == "canonical_normalization_conflict"
    assert "canonical" not in result


def test_line_discount_dto_retains_existing_cent_rounding_without_rounding_source_evidence():
    row, observation = line_discount_facts("array")
    original = observation["original_order"]
    item = original["items"][0]
    item["amounts"]["total_discount"]["amount"] = "1.005"
    item["amounts"]["tax"]["amount"]["amount"] = "29.84925"
    item["amounts"]["total"]["amount"] = "228.84425"
    original["amounts"]["total"]["amount"] = "228.84425"
    original["amounts"]["tax"]["amount"]["amount"] = "29.84925"
    original["payment_actions"]["remaining_action"]["paid_amount"]["amount"] = "228.84425"
    row["total_amount"] = "228.84425"
    row["products"][0].update(discount_amount="1.005", tax_amount="29.84925", total="228.84425")
    result = project(row, observation)
    assert result["status"] == "ready", result
    assert result["canonical"]["discount_amount"] == "0"
    assert result["canonical"]["items"][0]["discount_amount"] == "1.005"
    assert result["canonical"]["total_amount"] == "228.84425"


@pytest.mark.parametrize("change,code", [
    ({"total_amount": None}, "canonical_total_missing"),
    ({"total_amount": True}, "canonical_total_invalid"),
    ({"total_amount": -1}, "canonical_total_invalid"),
    ({"total_amount": 327.24}, "canonical_salla_total_conflict"),
    ({"currency": None}, "canonical_currency_missing"),
    ({"currency": "AED"}, "canonical_salla_currency_conflict"),
    ({"order_id": "99999"}, "canonical_identity_conflict"),
    ({"user_id": "foreign-owner"}, "canonical_identity_conflict"),
])
def test_financial_conflict_is_specific_without_a_larger_newer_or_zero_fallback(change, code):
    row, observation = facts()
    row.update(change)
    result = project(row, observation)
    assert result["status"] == "conflict" and result["code"] == code
    assert "canonical" not in result


@pytest.mark.parametrize("field,value", [("sku", "DIFFERENT-SKU"), ("quantity", "2"),
                                           ("unit_price", "87.96"), ("total", "101.00")])
def test_saved_commercial_item_conflicts_are_not_hidden_by_matching_order_totals(field, value):
    row, observation = facts()
    row["products"][0][field] = value
    assert project(row, observation)["code"] in {"item_identity_conflict", "item_financial_conflict"}


def test_missing_optional_tax_discount_shipping_and_payment_values_remain_null_after_normalization():
    row, observation = facts()
    original = observation["original_order"]
    for field in ("tax", "shipping", "discount"):
        original["amounts"].pop(field)
    original.pop("payment_actions")
    original.pop("is_pending_payment")
    for item in original["items"]:
        item["amounts"].pop("tax")
        item["amounts"].pop("total_discount")
    row.pop("products")
    result = project(row, observation)
    assert result["status"] == "ready", result
    canonical = result["canonical"]
    assert canonical["shipping_amount"] is None and canonical["tax_amount"] is None
    assert canonical["discount_amount"] is None and canonical["tax_percent"] is None
    assert canonical["items"][0]["tax_amount"] is None
    assert canonical["items"][0]["discount_amount"] is None
    assert canonical["payment"]["paid_amount"] is None and canonical["payment"]["remaining_amount"] is None


def test_real_zero_price_and_missing_quantity_are_distinguished_before_legacy_defaults():
    row, observation = facts()
    row.pop("products")
    observation["original_order"]["items"][0]["amounts"]["price_without_tax"]["amount"] = "0.00"
    assert project(row, observation)["canonical"]["items"][0]["unit_price"] == "0.00"
    observation["original_order"]["items"][0].pop("quantity")
    assert project(row, observation)["code"] == "financial_fields_missing"


def test_original_fx_converts_once_and_never_relabels_an_unproved_foreign_amount():
    row, observation = facts()
    row.update(currency="AED", total_amount="326.24")
    original = observation["original_order"]
    original["currency"] = "AED"
    def currency(node):
        if type(node) is dict:
            for key, value in node.items():
                if key == "currency":
                    node[key] = "AED"
                else:
                    currency(value)
        elif type(node) is list:
            for value in node:
                currency(value)
    currency(original)
    original["exchange_rate"] = {"rate": "1.021", "base_currency": "SAR", "exchange_currency": "AED"}
    result = project(row, observation)
    assert result["status"] == "ready", result
    assert result["canonical"]["total_amount"] == "326.24"
    assert result["canonical"]["total_amount_sar"] == "333.09"
    assert result["canonical"]["exchange_rate_to_sar"] == "1.021"
    original.pop("exchange_rate")
    assert project(row, observation)["code"] == "fx_unverified"


def test_root_contact_or_item_label_changes_do_not_change_financial_revision():
    row, _ = facts()
    expected = financial_revision(row)
    row.update(customer_name="different", customer_mobile="broken", updated_at=NOW.isoformat())
    row["products"][0].update(name="different engraving", options=["different"])
    assert financial_revision(row) == expected
    row["products"][0]["unit_price"] = "87.96"
    assert financial_revision(row) != expected


def test_explicit_original_tax_is_retained_without_relabeling_it_as_native_vat15():
    row, observation = facts()
    observation["original_order"]["amounts"]["tax"]["percent"] = "5"
    result = project(row, observation)
    assert result["status"] == "ready"
    assert result["canonical"]["tax_percent"] == "5"
    assert result["source_proof"]["original_tax_percent"] == "5"


def test_internal_bank_processing_uses_canonical_state_without_manufacturing_original_paid_money():
    row, observation = facts()
    row.update(order_status_slug="in_progress", order_status="قيد التنفيذ", paid_amount="326.24")
    original = observation["original_order"]
    original["payment_method"] = "bank_transfer"
    original["status"] = {"slug": "under_review"}
    original["payment_actions"]["remaining_action"]["paid_amount"]["amount"] = "0.00"
    original["payment_actions"]["remaining_action"]["remaining_amount"]["amount"] = "326.24"
    result = project(row, observation)
    assert result["status"] == "ready", result
    assert result["canonical"]["order_state"]["code"] == "in_progress"
    assert result["canonical"]["payment"]["paid_amount"] == "0.00"
    assert result["canonical"]["payment"]["remaining_amount"] == "326.24"


@pytest.mark.parametrize("target", ["item", "paid"])
def test_foreign_money_node_is_not_relabelled_or_converted_using_the_order_currency(target):
    row, observation = facts()
    original = observation["original_order"]
    node = original["items"][0]["amounts"]["total"] if target == "item" else original["payment_actions"]["remaining_action"]["paid_amount"]
    node["currency"] = "AED"
    result = project(row, observation)
    assert result["status"] == "conflict" and result["code"] == "canonical_salla_currency_conflict"


def test_canonical_label_only_status_never_inherits_a_stale_original_review_code():
    row, observation = facts()
    row.pop("order_status_slug")
    observation["original_order"]["status"] = {"slug": "under_review", "name": "قيد المراجعة"}
    result = project(row, observation)
    assert result["status"] == "ready"
    assert result["canonical"]["order_state"] == {"code": None, "label": "قيد التنفيذ"}


def test_explicit_cod_fee_and_its_original_tax_are_preserved_without_residual_guessing():
    row, observation = facts()
    row["total_amount"] = "337.74"
    original = observation["original_order"]
    original["amounts"]["total"]["amount"] = "337.74"
    original["amounts"]["tax"]["amount"]["amount"] = "44.05"
    original["amounts"]["cash_on_delivery"] = {"amount": "10.00", "currency": "SAR"}
    original["payment_actions"]["remaining_action"]["paid_amount"]["amount"] = "337.74"
    result = project(row, observation)
    assert result["status"] == "ready", result
    canonical = result["canonical"]
    assert canonical["cod_fee_amount"] == "10.00"
    assert canonical["cod_fee_tax_amount"] == "1.50" and canonical["cod_fee_total"] == "11.50"
    assert canonical["cod_fee_source"] == "data.amounts.cash_on_delivery"
    row, observation = facts()
    observation["original_order"]["amounts"]["cash_on_delivery"] = {"amount": "0.00", "currency": "SAR"}
    zero = project(row, observation)["canonical"]
    assert zero["cod_fee_amount"] == "0.00" and zero["cod_fee_source"] == "data.amounts.cash_on_delivery"
