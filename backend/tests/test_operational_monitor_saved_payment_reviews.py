"""Read-only payment evidence monitor from an existing Salla review queue."""
import asyncio
import hashlib
import sys
import types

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
