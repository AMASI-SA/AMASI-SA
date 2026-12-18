"""Saved product returns and return shipping are not implicit refund debits."""
import asyncio
import sys
import types
from copy import deepcopy
from datetime import datetime, timezone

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
        "created_at": "2026-12-12T10:00:00+03:00",
        "items": [{"id": "piece-1", "quantity": 1}],
        "shipping": {"kind": "courier", "status": "pending", "reference": "RET-1"},
        "customer_phone": "SECRET-DO-NOT-LEAK",
        "note": "PRIVATE CUSTOMER NOTE",
    }
    result.update(patch)
    if result["status"] == "refunded":
        result.setdefault("refunded_at", "2026-12-13T10:00:00+03:00")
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


@pytest.mark.parametrize("category", ["returns", "return_shipping"])
@pytest.mark.parametrize("created_at", [
    "2026-06-30T12:00:00+03:00", "2099-06-30T12:00:00+03:00",
])
def test_pending_return_request_outside_period_is_not_current_gap(category, created_at):
    result = classify(category, [item_case(created_at=created_at, shipping=None)])
    assert result["findings"] == []
    assert result["count"] is None and result["coverage"] == "partial"


@pytest.mark.parametrize("refunded_at", [
    "2026-06-30T12:00:00+03:00", "2099-06-30T12:00:00+03:00",
])
def test_refund_execution_outside_period_is_not_current_missing_account(refunded_at):
    result = classify(cases=[item_case(
        status="refunded", created_at="2026-05-01T12:00:00+03:00",
        refunded_at=refunded_at, refund_source_type=None,
    )])
    assert result["findings"] == []


def test_old_return_request_with_current_refund_execution_stays_visible():
    result = classify(cases=[item_case(
        status="refunded", created_at="2026-06-30T12:00:00+03:00",
        refunded_at="2026-12-12T12:00:00+03:00", refund_source_type=None,
    )])
    assert result["findings"][0]["reason_code"] == "item_return_payout_account_unverified"


@pytest.mark.parametrize("category", ["returns", "return_shipping"])
@pytest.mark.parametrize("created_at", [None, "2026-12-12T10:00:00", "invalid"])
def test_pending_return_unknown_action_date_remains_unknown(category, created_at):
    result = classify(category, [item_case(created_at=created_at)])
    assert result["observed_count"] == 1
    assert result["findings"][0]["status"] == "source_unavailable"
    assert result["findings"][0]["reason_code"] == "item_return_action_date_unverified"


def test_refunded_case_without_execution_date_stays_unknown():
    result = classify(cases=[item_case(status="refunded", refunded_at=None)])
    assert result["findings"][0]["status"] == "source_unavailable"
    assert result["findings"][0]["reason_code"] == "item_return_action_date_unverified"


@pytest.mark.parametrize("category", ["returns", "return_shipping"])
def test_case_action_at_exact_start_and_now_is_included_even_for_older_order(category):
    saved = {**snapshot([item_case(created_at="2026-11-01T00:30:01+03:00",
                                 order_created_at="2026-06-01T00:00:00+03:00")]),
             "started_at":"2026-10-31T21:30:01Z"}
    before = deepcopy(saved)
    out = prepared_saved_item_returns(saved,owner_id="owner",category=category,
        as_of=datetime(2026,10,31,21,30,1,tzinfo=timezone.utc))
    assert out["observed_count"] == 1 and out["financial_posting_performed"] is False
    assert saved == before


@pytest.mark.parametrize("clock", [datetime(2026,12,18), "2026-12-18T00:00:00Z"])
def test_return_period_requires_actual_aware_observation(clock):
    with pytest.raises(ValueError, match="window"):
        prepared_saved_item_returns(snapshot(),owner_id="owner",category="returns",as_of=clock)


@pytest.mark.parametrize("started", ["invalid", "2026-12-01T00:00:00", "2099-01-01T00:00:00Z"])
def test_unknown_or_future_return_opening_never_silently_publishes_zero(started):
    with pytest.raises(ValueError, match="window"):
        prepared_saved_item_returns({**snapshot(),"started_at":started},owner_id="owner",category="returns")
