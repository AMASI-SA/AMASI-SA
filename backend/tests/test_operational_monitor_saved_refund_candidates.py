"""Synthetic saved-Salla refund screening tests. No posting or live provider calls."""
from copy import deepcopy

import pytest

from operational_monitor_saved_refund_candidates import (
    MAX_CANDIDATES, prepared_candidates,
)


def snapshot(*cases, start="2026-12-01T00:00:00+03:00"):
    return {
        "_id": "owner", "owner_id": "owner", "status": "active",
        "started_at": start, "customer_returns": list(cases),
    }


def case(id="case1", *, order_id="999", status="salla_refund_recorded",
         amount="80.00", source=None):
    return {
        "id": id, "order_id": order_id, "order_number": "999",
        "status": status, "case_type": "order_compensation",
        "amount": amount, "refund_reference": id,
        "refund_source_type": "bank" if source else None,
        "refund_source_id": source,
        "refunded_at": "2026-12-12T10:00:00+03:00",
    }


def order(id=999, *, obs="80.00", created="2026-12-05T10:00:00+03:00",
          stale=False):
    return {
        "user_id": "owner",
        "raw_by_source": {"salla_direct": {
            "id": id, "reference_id": "999",
            "currency": "SAR", "created_at": created,
            "payment_actions": {
                "refund_action": {"refunded_transactions": [
                    {"amount": {"amount": obs, "currency": "SAR"}}
                ]},
            },
        }},
        "g47_salla_snapshot": {"requires_authoritative_refresh": stale},
        "customer_phone": "DO-NOT-LEAK", "customer_address": "DO-NOT-LEAK",
    }


def observe(raw):
    txns = raw["payment_actions"]["refund_action"]["refunded_transactions"]
    return {"status": "observed_requires_execution_evidence",
            "amount": txns[0]["amount"]["amount"], "count": len(txns)}


def scan(rows=None, *, cases=(), **kw):
    return prepared_candidates(snapshot(*cases), rows if rows is not None else [order()],
                               owner_id="owner", observe=observe, **kw)


def test_catches_saved_salla_refund_without_any_accountant_case():
    result = scan()
    assert result["category"] == "refund_sources"
    assert result["coverage"] == "partial"
    assert result["count"] is None
    assert result["observed_count"] == 1
    assert result["findings"][0]["reason_code"] == "salla_refund_unmatched"
    assert result["findings"][0]["status"] == "awaiting_account_source"
    assert result["financial_posting_performed"] is False
    assert result["provenance"] == "saved_salla_refund_hints_not_original_source"


def test_saved_partial_refund_with_accountant_case_still_requires_real_payout_account():
    result = scan(cases=[case()])
    assert result["observed_count"] == 1
    assert result["findings"][0]["reason_code"] == "refund_payout_account_missing"
    assert result["findings"][0]["amount"] == "80.00"
    # Without independently verified original capture the scope is unknown.
    assert result["findings"][0]["refund_scope"] == "unknown"


def test_existing_accountant_bank_source_does_not_infer_effect_or_double_debit():
    result = scan(cases=[case(status="refunded", source="bank-A")])
    assert result["coverage"] == "partial"
    assert result["count"] is None
    assert all(r.get("reason_code") != "refund_accounting_effect_missing"
               for r in result["findings"])


def test_stale_saved_source_is_not_converted_to_payout_proof():
    result = scan(rows=[order(stale=True)])
    assert result["coverage"] == "partial"
    assert result["count"] is None
    assert any(row["reason_code"] == "salla_refund_observation_invalid"
               for row in result["findings"])


def test_saved_refund_case_missing_original_order_stays_visible_unknown():
    result = scan(rows=[], cases=[case()])
    assert result["findings"][0]["reason_code"] == "original_refund_order_source_missing"
    assert result["count"] is None


def test_old_original_order_with_new_refund_case_not_excluded_by_order_date():
    doc = order(created="2026-10-01T12:00:00+03:00")
    result = scan(rows=[doc], cases=[case()])
    assert result["observed_count"] == 1
    assert result["findings"][0]["status"] == "awaiting_account_source"


def test_duplicate_order_identity_or_cross_owner_source_is_rejected():
    with pytest.raises(ValueError, match="duplicated"):
        scan(rows=[order(), order()])
    with pytest.raises(ValueError, match="tenant"):
        scan(rows=[{**order(), "user_id": "other"}])


def test_duplicate_case_identity_rejected_not_silently_double_counted():
    with pytest.raises(ValueError, match="duplicated"):
        scan(cases=[case(), case()])


def test_missing_accepted_opening_or_unbounded_source_never_claims_zero():
    with pytest.raises(ValueError, match="opening"):
        prepared_candidates(snapshot(start=None), [], owner_id="owner", observe=observe)
    with pytest.raises(ValueError, match="capacity"):
        scan(rows=[order() for _ in range(MAX_CANDIDATES + 1)])


def test_saved_raw_order_pii_not_published_in_monitor_results():
    result = scan(rows=[order()], cases=[])
    assert "DO-NOT-LEAK" not in repr(result)
    assert result["source_reads_performed"] is False
