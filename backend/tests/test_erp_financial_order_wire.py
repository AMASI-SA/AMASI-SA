"""Fixed accounting-order contract, with source tax retained as evidence."""
from copy import deepcopy
from datetime import timedelta

import pytest

from erp_order_source import financial_order_wire as wire
from test_erp_financial_wire import CONFIG, NOW


def request(nonce=1):
    return wire.make_request(**CONFIG.expected_scope(), order_id="60001", order_number="60002",
                             request_id=f"{nonce:064x}", requested_at=NOW.isoformat())


def ready():
    canonical = {"order_id": "60001", "order_number": "60002", "created_at": "2026-12-15T20:59:00+00:00",
        "customer_source_id": "customer-2457", "currency": "SAR", "total_amount": "326.24",
        "accounting_currency": "SAR", "exchange_rate_to_sar": "1", "total_amount_sar": "326.24",
        "items": [
            {"id": "60003", "sku": "SKU-1", "quantity": "1", "unit_price": "86.96",
             "discount_amount": "0.00", "tax_amount": "13.04", "total": "100.00"},
            {"id": "60004", "sku": "SKU-2", "quantity": "1", "unit_price": "173.91",
             "discount_amount": "0.00", "tax_amount": "26.09", "total": "200.00"}],
        "shipping_amount": "26.24", "discount_amount": "0.00", "tax_amount": "42.55", "tax_percent": "15",
        "cod_fee_amount": None, "cod_fee_tax_amount": None, "cod_fee_total": None, "cod_fee_source": None,
        "order_state": {"code": "processing", "label": "قيد التنفيذ"},
        "payment": {"method": "mada", "status": "paid", "paid_amount": "326.24", "remaining_amount": "0.00",
                    "is_pending_payment": False, "receiving_bank_key": None, "receiving_bank_name": None}}
    return {"status": "ready", "canonical": canonical,
        "basis": {"policy": "canonical_invoice_total_v1", "chosen_path": "unified_orders.total_amount",
            "field_source": "make", "source_record_id": "unified-row-2457", "financial_revision": "a" * 64,
            "reconciliation": "mezan_salla_matched", "items_path": "original_order.items"},
        "source_proof": {"scope": CONFIG.expected_scope(), "order_id": "60001", "order_number": "60002",
            "original_order_sha256": "b" * 64, "source_revision": "original-revision-2457", "observed_at": NOW.isoformat(),
            "complete_items": True, "original_tax_amount": "42.55", "original_tax_percent": "15"}}


def seal(result=None):
    req = request()
    raw = wire.seal_response(req, result or ready(), key_id=CONFIG.key_id, secret=CONFIG.secret,
                             observed_at=NOW.isoformat(), exported_at=NOW.isoformat())
    return req, raw


def test_matched_official_total_two_items_and_original_tax_round_trip_without_a_difference_approval():
    req, raw = seal()
    accepted = wire.verify_response(raw, expected_request=req, key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW)
    assert accepted["result"]["canonical"]["total_amount"] == "326.24"
    assert len(accepted["result"]["canonical"]["items"]) == 2
    assert accepted["result"]["source_proof"]["original_tax_percent"] == "15"
    body = wire.canonical(req)
    headers = wire.make_request_headers(body, key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW)
    assert wire.verify_request(body, headers, key_id=CONFIG.key_id, secret=CONFIG.secret,
                               expected_scope=CONFIG.expected_scope(), now=NOW) == req


@pytest.mark.parametrize("path,value", [
    (("canonical", "total_amount"), 326.24),
    (("canonical", "created_at"), "2026-12-15T20:59:00"),
    (("canonical", "customer_name"), "private"),
    (("canonical", "items"), []),
    (("source_proof", "complete_items"), False),
    (("source_proof", "order_id"), "other-order"),
    (("canonical", "exchange_rate_to_sar"), "2"),
    (("basis", "reconciliation"), "larger_amount_wins"),
])
def test_incomplete_ambiguous_private_or_conflicting_ready_evidence_cannot_be_sealed(path, value):
    result = ready()
    result[path[0]][path[1]] = value
    with pytest.raises(wire.FinancialProtocolError):
        seal(result)


def test_unknown_financial_values_stay_null_and_a_proven_zero_stays_zero():
    result = ready()
    result["canonical"].update(tax_percent=None, tax_amount=None, discount_amount=None)
    result["canonical"]["items"][0].update(discount_amount=None)
    req, raw = seal(result)
    accepted = wire.verify_response(raw, expected_request=req, key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW)
    assert accepted["result"]["canonical"]["tax_amount"] is None
    assert accepted["result"]["canonical"]["items"][0]["discount_amount"] is None
    assert accepted["result"]["canonical"]["payment"]["remaining_amount"] == "0.00"


def test_signed_per_order_conflict_is_diagnostic_and_never_a_ready_zero_order():
    result = {"status": "conflict", "order_id": "60001", "order_number": "60002",
        "code": "canonical_salla_total_conflict", "observed": {"mezan_total_amount": "326.24",
            "salla_total_amount": "327.24", "mezan_currency": "SAR", "salla_currency": "SAR"}}
    req, raw = seal(result)
    assert wire.verify_response(raw, expected_request=req, key_id=CONFIG.key_id,
                                secret=CONFIG.secret, now=NOW)["result"] == result
    with pytest.raises(wire.FinancialProtocolError):
        wire.verify_response(raw, expected_request=request(2), key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW)
    with pytest.raises(wire.FinancialProtocolError):
        wire.verify_response(raw, expected_request=req, key_id=CONFIG.key_id, secret=CONFIG.secret,
                             now=NOW + timedelta(minutes=6))


def test_same_grant_cannot_replay_financial_events_auth_on_financial_order_path():
    from erp_order_source import financial_wire as events
    from test_erp_financial_wire import request as events_request
    req = events_request()
    raw = events.canonical(req)
    headers = events.make_request_headers(raw, key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW)
    with pytest.raises(wire.FinancialProtocolError):
        wire.verify_request(raw, headers, key_id=CONFIG.key_id, secret=CONFIG.secret,
                             expected_scope=CONFIG.expected_scope(), now=NOW)
