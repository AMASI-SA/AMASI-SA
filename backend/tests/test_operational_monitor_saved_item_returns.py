"""Saved product returns and return shipping are not implicit refund debits."""
import asyncio
import sys
import types

import pytest

from operational_monitor_saved_item_returns import (
    MAX_CASES, prepared_saved_item_returns, collect_saved_item_return_cases,
)


def snapshot(cases=None):
    return {
        "_id": "owner", "owner_id": "owner", "status": "active",
        "started_at": "2026-12-01T00:00:00+03:00",
        "customer_returns": [] if cases is None else cases,
    }


def item_case(**patch):
    result = {
        "id": "case-1", "order_id": "order-123",
        "order_number": "123",
        "case_type": "item_return", "status": "pending",
        "items": [{"id": "piece-1", "quantity": 1}],
        "shipping": {"kind": "courier", "status": "pending", "reference": "RET-1"},
        "customer_phone": "SECRET-DO-NOT-LEAK",
        "note": "PRIVATE CUSTOMER NOTE",
    }
    result.update(patch)
    return result


def classify(category="returns", cases=None):
    return prepared_saved_item_returns(
        snapshot([item_case()] if cases is None else cases),
        owner_id="owner", category=category,
    )


def test_pending_partial_product_return_is_open_review_not_missing_money():
    result = classify()
    assert result["category"] == "returns"
    assert result["coverage"] == "partial" and result["count"] is None
    assert result["findings"][0]["status"] == "awaiting_execution"
    assert result["findings"][0]["reference"] == "123"
    assert result["financial_posting_performed"] is False
    assert "SECRET-DO-NOT-LEAK" not in repr(result)
    assert "PRIVATE CUSTOMER NOTE" not in repr(result)


def test_return_shipping_pending_is_distinct_from_refund_account_source():
    result = classify("return_shipping")
    assert result["observed_count"] == 1
    assert result["findings"][0]["reason_code"] == "return_shipping_pending_completion"
    assert result["findings"][0]["status"] == "awaiting_execution"


def test_executed_return_with_known_actual_bank_never_posted_twice():
    result = classify(cases=[item_case(
        status="refunded", refund_source_type="bank",
        refund_source_id="bank-1", refund_reference="REF-1",
        shipping={"kind": "none", "status": "completed"},
    )])
    assert result["findings"] == []
    assert result["count"] is None


def test_refunded_item_case_without_payout_account_needs_source():
    result = classify(cases=[item_case(
        status="refunded", refund_source_type=None, refund_source_id=None)])
    assert result["findings"][0]["status"] == "awaiting_account_source"
    assert result["findings"][0]["reason_code"] == "item_return_payout_account_unverified"


def test_compensation_and_financial_refund_do_not_duplicate_item_return():
    for case_type in ("financial_refund", "order_compensation"):
        result = classify(cases=[item_case(case_type=case_type)])
        assert result["findings"] == []


def test_no_return_shipping_needed_does_not_claim_complete_source_inventory():
    result = classify("return_shipping", cases=[item_case(
        shipping={"kind": "none", "status": "completed"})])
    assert result["observed_count"] == 0
    assert result["count"] is None


def test_malformed_return_shipping_is_reviewable_without_guessing_amount():
    result = classify("return_shipping", cases=[item_case(shipping=None)])
    assert result["findings"][0]["status"] == "source_unavailable"
    assert "amount" not in result["findings"][0]


def test_invalid_case_identity_or_owner_scope_fails_closed():
    with pytest.raises(ValueError, match="duplicate"):
        classify(cases=[item_case(), item_case()])
    with pytest.raises(ValueError, match="tenant"):
        classify(cases=[item_case(owner_id="foreign")])
    with pytest.raises(ValueError, match="category"):
        prepared_saved_item_returns(
            snapshot(), owner_id="owner", category="expenses")
    with pytest.raises(ValueError, match="bounded"):
        classify(cases=[item_case(id=f"case-{i}") for i in range(MAX_CASES+1)])


def test_worker_reads_just_owner_scoped_saved_return_metadata(monkeypatch):
    async def read_view(db, selector, projection):
        assert selector == {"_id": "owner", "owner_id": "owner"}
        assert "customer_returns" in projection
        return snapshot([item_case()])
    monkeypatch.setitem(sys.modules, "operational_state_pages",
                        types.SimpleNamespace(read_view=read_view))
    value = asyncio.run(collect_saved_item_return_cases(
        object(), "owner", category="returns"))
    assert value["category"] == "returns"
    assert value["observed_count"] == 1
    assert value["financial_posting_performed"] is False
