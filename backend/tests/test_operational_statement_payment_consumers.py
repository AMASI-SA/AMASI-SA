"""Statement principal reaches reports and guards without becoming a native capture."""
from copy import deepcopy
from decimal import Decimal
import json

import pytest

from operational_bank_credit_recognition import BankCreditRecognition
from operational_balance_recovery_proof import build_recovery_proof
from operational_customer_collection_effects import (
    collection_match, collection_projection, destination_paid_basis, provider_recognition,
)
from operational_financial_position_core import _provider_collection_table
from operational_payment_direct_provider import InitialCaptureHold, apply_first_provider_capture
from operational_provider_report_coverage import provider_customer_payments, provider_evidence_coverage
from operational_statement_payment import BASIS, PREFIX, SCHEMA, proof_hash


NOW = "2026-11-20T12:00:00+03:00"
CREATED = "2026-11-10T22:30:00+03:00"
ORDER = "synthetic-order"


def saved_statement(provider="salla", amount="60.00", *, suffix=True, currency="SAR", refunded="0.00"):
    identity = "provider:" + ORDER + (":" + provider if suffix else "")
    record = {
        "schema": SCHEMA, "recognition_basis": BASIS, "owner_id": "owner",
        "order_id": ORDER, "order_number": "synthetic-number", "provider": provider,
        "currency": currency, "amount": amount, "refunded_amount": refunded,
        "obligation_id": identity, "business_date": "2026-11-10", "order_created_at": CREATED,
        "fee_net": "1.00", "fee_vat": "0.15", "fee_total": "1.15",
        "sources": [{"statement_id": "c" * 64, "file_hash": "a" * 64,
            "row_fingerprint": "b" * 64, "statement_date": "2026-11-18",
            "event_date": None, "file_received_at": "2026-11-19T09:00:00+03:00",
            "event_reference": "source-reference-" + provider, "principal_amount": amount,
            "fee_net": "1.00", "fee_vat": "0.15", "fee_total": "1.15"}],
    }
    record["proof_hash"] = proof_hash(record)
    claim = {"id": identity, "kind": "provider", "party_type": "provider", "party_id": provider,
        "currency": currency, "direction": "receivable", "confirmed": format(Decimal(amount) - Decimal(refunded), ".2f"),
        "expected": "0.00", "settled": "0.00", "business_date": "2026-11-10",
        "business_date_basis": BASIS, "recognition_basis": BASIS}
    return record, claim


def state(*, suffix=True, currency="SAR", refunded="0.00"):
    record, claim = saved_statement(suffix=suffix, currency=currency, refunded=refunded)
    return {"owner_id": "owner", "status": "active", "revision": 4,
        "started_at": "2026-11-01T00:00:00+03:00", "openings": {}, "requests": {}, "movements": [],
        "engine": {"as_of": "2026-11-18T12:00:00+03:00", "facts": {PREFIX + ORDER + ":salla": record},
            "obligations": {claim["id"]: claim}, "provider_reports": {}, "provider_fee_inputs": {},
            "order_versions": {}, "issues": []}}


def source_order():
    return {"id": ORDER, "order_number": "synthetic-number", "currency": "SAR", "created_at": CREATED}


def projection(snapshot):
    return {"owner_id": snapshot["owner_id"], "obligations": list(snapshot["engine"]["obligations"].values()),
        "details": {"facts": snapshot["engine"]["facts"], "provider_balances": {}}, "issues": []}


def test_statement_shares_replace_page_attribution_without_charging_the_wallet():
    snapshot = state()
    second, second_claim = saved_statement("tabby", "25.00")
    snapshot["engine"]["facts"][PREFIX + ORDER + ":tabby"] = second
    snapshot["engine"]["obligations"][second_claim["id"]] = second_claim
    snapshot["engine"]["facts"]["provider_order_balance:" + ORDER] = {
        "owner_id": "owner", "order_id": ORDER, "provider": "salla", "currency": "SAR",
        "paid": "100.00", "gross": "100.00", "remaining": "0.00"}
    before = deepcopy(snapshot)
    payments, totals = provider_customer_payments(projection(snapshot))
    assert {row["provider"]: row["paid"] for row in totals["SAR"]} == {"salla": "60.00", "tabby": "25.00"}
    assert sum(Decimal(row["paid"]) for row in payments["SAR"]) == Decimal("85.00")
    coverage = provider_evidence_coverage(projection(snapshot))
    assert all(row["observed_order_counts"]["statement"] == 1 and row["confirmed_orders"] == 1 for row in coverage)
    assert snapshot == before


@pytest.mark.parametrize("suffix", [False, True])
@pytest.mark.parametrize("captured", ["60.00", "70.00"])
def test_corroborating_capture_and_statement_are_one_paid_principal(suffix, captured):
    snapshot = state(suffix=suffix)
    snapshot["engine"]["facts"]["capture:source-reference-salla"] = {
        "order_id": ORDER, "provider": "salla", "amount": captured}
    next(iter(snapshot["engine"]["obligations"].values()))["confirmed"] = captured
    _, totals = provider_customer_payments(projection(snapshot))
    assert totals["SAR"] == [{"provider": "salla", "name": "سلة", "orders": 1, "paid": captured}]


@pytest.mark.parametrize("suffix", [False, True])
def test_statement_share_does_not_appear_as_an_unproved_future_collection(suffix):
    snapshot = state(suffix=suffix)
    table = _provider_collection_table(list(snapshot["engine"]["obligations"].values()),
        {"facts": snapshot["engine"]["facts"]}, [])
    assert table["rows"] == [] and table["complete"] is True


def test_statement_recognition_preserves_manual_receipt_and_removes_amount_overlap_once():
    snapshot = state(refunded="5.00")
    snapshot["engine"]["facts"]["provider_order_balance:" + ORDER] = {
        "provider": "salla", "currency": "SAR", "paid": "100.00"}
    case = {"id": "manual", "status": "confirmed", "order_id": ORDER, "destination_type": "provider",
        "destination_id": "salla", "currency": "SAR", "reference": "manual-reference", "amount": "10.00",
        "paid_basis": "50.00", "destination_paid_basis": "50.00", "fee_mode": "new_transaction"}
    snapshot["customer_collections"] = [case]
    before = deepcopy(snapshot)
    assert provider_recognition(snapshot, ORDER, "salla") == {
        "gross": Decimal("60.00"), "refunded": Decimal("5.00"), "confirmed": Decimal("55.00")}
    assert destination_paid_basis(snapshot, ORDER, "salla") == Decimal("60.00")
    projected = collection_projection(snapshot, case)
    assert projected["principal_delta"] == 0 and projected["matched_evidence_id"] is None
    assert projected["review_code"] == "customer_collection_source_overlap"
    assert snapshot == before


def test_statement_recognition_requires_its_exact_claim_and_preserves_stronger_capture():
    snapshot = state()
    claim = next(iter(snapshot["engine"]["obligations"].values()))
    claim["confirmed"] = "70.00"
    assert provider_recognition(snapshot, ORDER, "salla") is None
    snapshot["engine"]["facts"]["capture:independent"] = {
        "order_id": ORDER, "provider": "salla", "amount": "70.00"}
    assert provider_recognition(snapshot, ORDER, "salla")["gross"] == Decimal("70.00")
    snapshot["engine"]["obligations"] = {"provider:" + ORDER: {**claim, "id": "provider:" + ORDER}}
    assert provider_recognition(snapshot, ORDER, "salla") is None


@pytest.mark.parametrize("baseline,approved", [("75.00", True), ("100.00", False), ("100.00", True)])
def test_statement_links_only_approved_manual_case_within_its_paid_boundary(baseline, approved):
    snapshot = state()
    record, claim = saved_statement(amount="100.00")
    case = {"id": "manual-addition", "status": "confirmed", "order_id": ORDER,
        "destination_type": "provider", "destination_id": "salla", "currency": "SAR",
        "reference": "manual-proof", "amount": "25.00", "paid_basis": baseline,
        "destination_paid_basis": baseline, "fee_mode": "new_transaction"}
    record["matched_customer_collection_ids"] = [case["id"]] if approved else []
    record["proof_hash"] = proof_hash(record)
    snapshot["engine"]["facts"][PREFIX + ORDER + ":salla"] = record
    snapshot["engine"]["obligations"] = {claim["id"]: claim}
    snapshot["customer_collections"] = [case]
    snapshot["movements"] = [{"id": "preserved-manual-movement", "amount": "25.00", "reference": "manual-proof"}]
    before = deepcopy(snapshot)
    included = approved and baseline == "75.00"
    key = PREFIX + ORDER + ":salla" if included else None
    assert collection_match(snapshot, case) == key
    projected = collection_projection(snapshot, case)
    assert projected["matched_evidence_id"] == key
    assert projected["principal_delta"] == (0 if included else Decimal("25.00"))
    assert destination_paid_basis(snapshot, ORDER, "salla") == Decimal("100.00" if included else "125.00")
    assert snapshot == before


def test_bank_guard_indexes_statement_reference_across_orders_and_keeps_resolved_identity():
    snapshot = state()
    before = deepcopy(snapshot)
    guard = BankCreditRecognition(None, "owner", snapshot, {}, NOW)
    raw = {"payment_methods": [{"transaction_reference": "source-reference-salla", "payment_method": "bank", "amount": "60.00"}]}
    assert guard._provider_conflict(raw, {"id": "another-order", "order_number": "another-number", "currency": "SAR"}) is True
    assert guard.provider_facts[ORDER][0][0] == PREFIX + ORDER + ":salla"
    assert guard.provider_claims[ORDER][0][0] == "provider:" + ORDER + ":salla"
    assert snapshot == before


@pytest.mark.parametrize("same_order", [False, True])
def test_later_native_capture_cannot_rebook_statement_principal(same_order):
    snapshot = state()
    before = deepcopy(snapshot)
    payment = {"provider": "salla", "currency": "SAR", "gross": "60.00", "order_created_at": CREATED,
        "captures": [{"id": "source-reference-salla", "amount": "60.00", "captured_at": "2026-11-19T10:00:00+03:00"}],
        "refunds": []}
    with pytest.raises(InitialCaptureHold, match="preexisting_order_financial_effect" if same_order else "capture_reference_reused"):
        apply_first_provider_capture(snapshot, order_id=ORDER if same_order else "another-order",
            order_number="synthetic-number" if same_order else "another-number", normalized=payment, as_of=NOW)
    assert snapshot == before


@pytest.mark.parametrize("fault", [None, "wrong_claim", "file_day", "changed_order", "preopening", "forged_hash"])
def test_recovery_proof_verifies_creation_policy_separately_from_native_capture(fault):
    after = state()
    before = deepcopy(after)
    before["engine"]["facts"].clear()
    before["engine"]["obligations"].clear()
    order = source_order()
    claim = next(iter(after["engine"]["obligations"].values()))
    if fault == "wrong_claim":
        claim["confirmed"] = "61.00"
    elif fault == "file_day":
        claim["business_date"] = "2026-11-18"
    elif fault == "changed_order":
        order["created_at"] = "2026-11-11T22:30:00+03:00"
    elif fault == "preopening":
        after["started_at"] = before["started_at"] = "2026-11-11T00:00:00+03:00"
    elif fault == "forged_hash":
        next(iter(after["engine"]["facts"].values()))["proof_hash"] = "forged"
    unchanged = deepcopy((before, after, order))
    result = build_recovery_proof(before, after, {"orders": [order]}, NOW)
    assert result["complete"] is True
    assert result["original_dates_verified"] is (fault is None)
    if fault is None:
        assert result["new_original_dated"]["obligations"][0]["business_date"] == "2026-11-10"
        assert result["date_basis_counts"] == {"provider_statement_order_created_at": 1}
        assert "provider_capture_event" not in json.dumps(result)
    else:
        assert not result["new_original_dated"]["obligations"]
        assert sum(row["count"] for row in result["new_date_unverified"]["obligations"]) == 1
    assert (before, after, order) == unchanged


def test_foreign_statement_remains_in_its_native_payment_summary():
    snapshot = state(currency="USD")
    _, totals = provider_customer_payments(projection(snapshot))
    assert "SAR" not in totals
    assert totals["USD"][0]["paid"] == "60.00"

