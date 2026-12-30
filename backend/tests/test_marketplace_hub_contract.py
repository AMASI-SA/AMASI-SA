"""Synthetic acceptance examples for #2677; no application/database import."""
from copy import deepcopy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from marketplace_hub.contract import identity, reduce_event


def sample(seller="synthetic-seller-a", channel="amazon_sa", event="demo-created"):
    return {"channel": channel, "seller_id": seller, "external_order_id": "SYNTHETIC-ORDER-001",
            "event_id": event, "occurred_at": "2026-12-30T12:00:00+03:00",
            "status": "confirmed", "currency": "SAR", "fulfillment": "merchant",
            "lines": [{"external_line_id": "synthetic-line-1", "seller_sku": "DEMO-RED",
                       "variant_id": "red", "listing_id": None, "title": "منتج اصطناعي",
                       "quantity": 2, "shipped_quantity": 0, "cancelled_quantity": 0,
                       "returned_quantity": 0, "unit_price": None,
                       "options": [{"name": "اللون", "value": "أحمر"}]}]}


def test_two_sellers_same_order_number_have_distinct_persisted_identity():
    first, _ = reduce_event(None, sample())
    second, _ = reduce_event(None, sample(seller="synthetic-seller-b"))
    keys = [identity("synthetic-owner", row["channel"], row["seller_id"], row["external_order_id"])
            for row in (first, second)]
    assert keys[0] != keys[1]
    assert first["external_order_id"] == second["external_order_id"]
    assert first["lines"][0]["options"] == [{"name": "اللون", "value": "أحمر"}]
    assert first["lines"][0]["unit_price"] is None


def test_replayed_or_later_active_event_cannot_reopen_cancelled_line():
    created = sample()
    before = deepcopy(created)
    cancelled = sample(event="demo-cancelled")
    cancelled.update(status="cancelled", occurred_at="2026-12-30T12:01:00+03:00")
    cancelled["lines"][0]["cancelled_quantity"] = 2
    staged, _ = reduce_event(None, created)
    staged, outcome = reduce_event(staged, cancelled)
    assert outcome == "updated"
    for replay in (created, cancelled, {**created, "event_id": "demo-new-active", "occurred_at": "2026-12-30T13:00:00+03:00"}):
        after, outcome = reduce_event(staged, replay)
        assert outcome in {"stale", "duplicate", "terminal"}
        assert after == staged
        assert after["lines"][0]["cancelled_quantity"] == 2
    # Reduction is pure: source quantities are unchanged and there is no stock writer.
    assert created == before
