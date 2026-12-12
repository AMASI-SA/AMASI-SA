"""Synthetic original Salla refund monitoring; no financial writes."""
from copy import deepcopy

import pytest

from operational_monitor_refund_detector import monitor_refunds


def order(value="80.00", *, paid="500.00", status="observed_requires_execution_evidence"):
    return {
        "owner_id": "amasi", "order_id": "salla:123", "order_number": "123",
        "paid_original_sar": paid, "salla_refund_observation": {
            "amount": value, "count": 1, "status": status,
        },
    }


def case(*, key="r-1", value="80.00", status="salla_refund_recorded",
         kind=None, account=None, ref="SR-1", case_type="order_compensation", resolved_by=None):
    return {
        "owner_id": "amasi", "id": key, "order_id": "salla:123",
        "case_type": case_type, "status": status, "amount": value,
        "refund_source_type": kind, "refund_source_id": account,
        "refund_reference": ref, "resolved_by_case_id": resolved_by,
    }


def scan(order_=None, cases=None, *, effects=None, effects_complete=False,
         source_complete=True, within_period=True):
    return monitor_refunds(
        owner_id="amasi", order=order_ if order_ is not None else order(),
        cases=[] if cases is None else cases, effect_by_case=effects,
        effects_complete=effects_complete,
        source_complete=source_complete, within_period=within_period,
    )


def test_partially_refunded_order_without_actual_payout_account_is_monitored():
    r = scan(cases=[case()])
    assert r["financial_posting_performed"] is False
    assert r["findings"][0]["status"] == "awaiting_account_source"
    assert r["findings"][0]["amount"] == "80.00"
    assert r["findings"][0]["refund_scope"] == "partial"
    assert r["findings"][0]["reference"] == "123"
    assert "البنك أو منصة الدفع" in r["findings"][0]["reason_label"]


def test_whole_order_refund_without_source_is_full_not_partial():
    r = scan(order("500.00"), [case(value="500.00")])
    assert r["findings"][0]["refund_scope"] == "full"
    assert r["findings"][0]["status"] == "awaiting_account_source"


def test_documented_refund_resolved_by_confirmed_bank_and_effect_is_not_recounted():
    documented = case(key="doc", resolved_by="posted")
    completed = case(key="posted", status="salla_refund_confirmed", kind="bank", account="bank-1")
    r = scan(cases=[documented, completed], effects={"posted": True}, effects_complete=True)
    assert r["count"] == 0
    assert r["coverage"] == "complete"
    assert r["findings"] == []


def test_actual_bank_different_from_original_gateway_is_preserved_and_not_inferred():
    o = order()
    o["original_provider"] = "tamara"
    r = scan(order_=o, cases=[case(status="refunded", kind="bank", account="bank-1")],
             effects={"r-1": False}, effects_complete=True)
    assert r["count"] == 1
    assert r["findings"][0]["status"] == "not_posted"
    assert r["findings"][0]["expected_effect"] == "customer_refund_debit"
    assert "tamara" not in str(r["findings"])


def test_confirmed_gateway_payout_without_verified_effect_is_unknown_not_missing():
    r = scan(cases=[case(status="refunded", kind="provider", account="tamara")],
             effects_complete=False)
    assert r["count"] is None
    assert r["coverage"] == "partial"
    assert r["findings"] == []


def test_partial_refund_multiple_executions_are_compared_by_amount_not_order_status():
    cases = [
        case(key="a", value="20.00", status="refunded", kind="bank", account="bank-1", ref="B-20"),
        case(key="b", value="60.00", status="refunded", kind="provider", account="tamara", ref="T-60"),
    ]
    r = scan(cases=cases, effects={"a": True, "b": True}, effects_complete=True)
    assert r["count"] == 0
    assert r["coverage"] == "complete"


def test_salla_refund_hint_without_source_record_needs_review_not_assumed_paid_from_provider():
    r = scan(cases=[])
    assert r["coverage"] == "partial"
    assert r["findings"][0]["status"] == "awaiting_account_source"
    assert r["findings"][0]["amount"] == "80.00"
    assert r["findings"][0]["reason_code"] == "salla_refund_unmatched"
    assert r["count"] is None


def test_pending_refund_request_does_not_impersonate_failed_posting():
    o = order(value="0.00", status="not_observed")
    r = scan(order_=o, cases=[case(status="pending", case_type="financial_refund")])
    assert r["findings"][0]["status"] == "awaiting_execution"
    assert r["findings"][0]["reason_code"] == "refund_request_pending"


def test_split_or_stale_refund_source_remains_unknown():
    r = scan(source_complete=False, within_period=None)
    assert r["coverage"] == "partial"
    assert r["count"] is None
    r = scan(order_={**order(), "salla_refund_observation": {"status": "invalid_evidence", "amount": None}})
    assert r["coverage"] == "partial"
    assert any(i["status"] == "source_unavailable" for i in r["findings"])


def test_documented_case_conflicting_link_refuses_to_clear():
    r = scan(cases=[case(resolved_by="missing")])
    assert any(i["reason_code"] == "refund_resolution_link_conflict" for i in r["findings"])
    assert r["coverage"] == "partial"


def test_proven_existing_payout_effect_is_not_double_counted():
    r = scan(cases=[case(status="refunded", kind="provider", account="salla")],
             effects={"r-1": True}, effects_complete=True)
    assert r["findings"] == []
    assert r["count"] == 0


def test_duplicate_payout_reference_and_wrong_owner_fail_closed():
    a = case(key="a", status="refunded", kind="provider", account="salla")
    b = case(key="b", status="refunded", kind="provider", account="salla")
    r = scan(cases=[a, b], effects={"a": True, "b": True}, effects_complete=True)
    assert r["coverage"] == "partial"
    assert any(i["reason_code"] == "refund_execution_duplicate" for i in r["findings"])
    with pytest.raises(ValueError, match="tenant"):
        scan(order_={**order(), "owner_id": "other"})
    with pytest.raises(ValueError, match="tenant"):
        scan(cases=[{**a, "owner_id": "other"}])


def test_preopening_refund_events_are_not_new_posting_obligations():
    r = scan(within_period=False, cases=[case()])
    assert r["findings"] == []
    assert r["count"] == 0


def test_partial_source_evidence_cannot_certify_zero_even_when_posting_effects_exist():
    r = scan(cases=[case(status="refunded", kind="bank", account="bank-2")],
             effects={"r-1": True}, source_complete=False, effects_complete=True)
    assert r["coverage"] == "partial"
    assert r["count"] is None


def test_missing_original_paid_basis_never_certifies_full_or_partial_refund_coverage():
    original = order()
    original.pop("paid_original_sar")
    result = scan(order_=original, cases=[case()])
    assert result["coverage"] == "partial"
    assert result["count"] is None
    assert result["findings"][0]["refund_scope"] == "unknown"


def test_integer_cutoff_flag_does_not_impersonate_valid_period_proof():
    with pytest.raises(ValueError, match="operating period"):
        scan(within_period=1)


def test_reconciled_provider_refund_uses_canonical_evidence_reference_not_empty_manual_ref():
    c = case(status="provider_matched", kind="provider", account="salla", ref="")
    c["provider_evidence_reference"] = "PROVIDER-REF-80"
    result = scan(cases=[c], effects={"r-1": True}, effects_complete=True)
    assert result["coverage"] == "complete"
    assert result["count"] == 0
    assert result["findings"] == []
