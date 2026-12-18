"""Read-only payment evidence monitor from an existing Salla review queue."""
import asyncio
import hashlib
import sys
import types
from copy import deepcopy
from datetime import datetime, timezone

import pytest

from operational_payment_evidence_review import PENDING_KEY
from operational_monitor_saved_payment_reviews import (
    prepared_saved_payment_reviews, collect_saved_payment_evidence_reviews,
    MAX_REVIEWS,
)

KEY = hashlib.sha256(b"test-salla-payment-1").hexdigest()


def review(**changes):
    row = {
        "key": KEY, "order_id": "salla:123", "provider": "tamara",
        "event_type": "order.payment.updated",
        "reason_codes": ["provider_capture_evidence_incomplete"],
        "status": "pending_evidence", "source_ref": "private-source-event-id",
        "created_at": "2026-12-12T10:00:00+03:00",
        "customer_phone": "DO-NOT-LEAK", "amount": "500.00",
    }
    row.update(changes)
    return row


def state(rows=None):
    return {"_id": "owner", "owner_id": "owner", "status": "active",
            "started_at": "2026-12-01T00:00:00+03:00",
            PENDING_KEY: {KEY: review()} if rows is None else rows}


def scan(rows=None, *, stored=None):
    return prepared_saved_payment_reviews(
        state(rows) if stored is None else stored, owner_id="owner")


def test_existing_pending_payment_inbox_is_review_not_unposted_money():
    result = scan()
    assert result["category"] == "order_payments"
    assert result["coverage"] == "partial" and result["count"] is None
    assert result["observed_count"] == 1
    item = result["findings"][0]
    assert item["status"] == "needs_review"
    assert item["reason_code"] == "payment_capture_evidence_pending"
    assert item["reference"] == "salla:123"
    assert "amount" not in item
    assert "DO-NOT-LEAK" not in repr(result)
    assert "private-source-event-id" not in repr(result)
    assert result["financial_posting_performed"] is False


def test_empty_inbox_never_proves_all_paid_orders_have_been_posted():
    result = scan({})
    assert result["observed_count"] == 0
    assert result["count"] is None
    assert result["coverage"] == "partial"


def test_resolved_review_is_not_an_unposted_order():
    result = scan({KEY: review(status="resolved")})
    assert result["findings"] == []
    assert result["count"] is None


def test_incomplete_provider_or_amount_evidence_is_never_assumed_paid():
    result = scan({KEY: review(provider="missing", reason_codes=["unknown"])})
    assert result["observed_count"] == 1
    assert result["findings"][0]["status"] == "source_unavailable"
    assert "amount" not in result["findings"][0]


def test_mismatched_key_or_owner_fails_closed():
    with pytest.raises(ValueError, match="identity"):
        scan({KEY: review(key="wrong")})
    with pytest.raises(ValueError, match="owner"):
        scan(stored={**state(), "owner_id": "foreign"})
    with pytest.raises(ValueError, match="unbounded"):
        scan({hashlib.sha256(str(i).encode()).hexdigest(): {"key": hashlib.sha256(str(i).encode()).hexdigest()}
              for i in range(MAX_REVIEWS + 1)})


def test_worker_reads_existing_saved_queue_without_salla_or_posting(monkeypatch):
    async def read_view(db, scope, projection):
        assert scope == {"_id": "owner", "owner_id": "owner"}
        assert PENDING_KEY in projection
        return state()
    monkeypatch.setitem(sys.modules, "operational_state_pages",
                        types.SimpleNamespace(read_view=read_view))
    value = asyncio.run(collect_saved_payment_evidence_reviews(object(), "owner"))
    assert value["observed_count"] == 1
    assert value["source_reads_performed"] is True
    assert value["financial_posting_performed"] is False


@pytest.mark.parametrize("created_at", [
    "2026-06-30T12:00:00+03:00", "2099-06-30T12:00:00+03:00",
])
def test_review_action_outside_current_period_is_not_current_payment_gap(created_at):
    result = scan({KEY: review(created_at=created_at, provider="invalid")})
    assert result["findings"] == []
    assert result["count"] is None and result["coverage"] == "partial"


@pytest.mark.parametrize("created_at", [None, "2026-12-12", "2026-12-12T10:00:00", "invalid"])
def test_review_without_zoned_action_date_remains_unknown(created_at):
    result = scan({KEY: review(created_at=created_at)})
    assert result["observed_count"] == 1
    assert result["findings"][0]["status"] == "source_unavailable"
    assert result["findings"][0]["reason_code"] == "payment_evidence_review_date_unverified"


def test_current_review_on_old_order_uses_inclusive_action_instants_and_keeps_sources_immutable():
    record = review(created_at="2026-11-01T00:30:01+03:00",
                    order_created_at="2026-06-30T12:00:00+03:00")
    saved = {**state({KEY: record}), "started_at": "2026-10-31T21:30:01Z"}
    before = deepcopy(saved)
    now = datetime(2026,10,31,21,30,1,tzinfo=timezone.utc)
    out = prepared_saved_payment_reviews(saved,owner_id="owner",as_of=now)
    assert out["observed_count"] == 1
    assert out["findings"][0]["reason_code"] == "payment_capture_evidence_pending"
    assert saved == before and out["financial_posting_performed"] is False


@pytest.mark.parametrize("clock", [datetime(2026,12,18), "2026-12-18T00:00:00Z"])
def test_unzoned_or_non_datetime_observation_cannot_certify_payment_period(clock):
    with pytest.raises(ValueError, match="window"):
        prepared_saved_payment_reviews(state(),owner_id="owner",as_of=clock)


@pytest.mark.parametrize("started", ["invalid", "2026-12-01T00:00:00", "2099-01-01T00:00:00Z"])
def test_bad_or_future_start_cannot_publish_empty_payment_review_period(started):
    with pytest.raises(ValueError, match="window"):
        prepared_saved_payment_reviews({**state({}),"started_at":started},owner_id="owner")
