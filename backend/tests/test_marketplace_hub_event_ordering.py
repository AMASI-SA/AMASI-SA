"""PM #2680: arrival order cannot decide same-time lifecycle evidence."""
from copy import deepcopy
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from marketplace_hub.contract import CHANNELS, reduce_event


def event(channel="amazon_sa", status="confirmed", *, event_id=None,
          shipped=0, cancelled=0, returned=0, when="2026-12-30T12:00:00Z"):
    return {"channel": channel, "seller_id": "synthetic-review-seller", "external_order_id": "SYNTHETIC-PM-ORDER",
            "event_id": event_id or f"synthetic-{status}", "occurred_at": when,
            "status": status, "currency": "SAR", "fulfillment": "merchant",
            "lines": [{"external_line_id": "synthetic-line", "seller_sku": "SYNTHETIC-SKU",
                       "variant_id": "synthetic-blue", "listing_id": None, "title": "منتج اصطناعي",
                       "quantity": 2, "shipped_quantity": shipped, "cancelled_quantity": cancelled,
                       "returned_quantity": returned, "unit_price": None,
                       "options": [{"name": "اللون", "value": "أزرق"}]}]}


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("before,after,expected", [
    ({"status": "confirmed"}, {"status": "shipped", "shipped": 2}, "shipped"),
    ({"status": "partially_returned", "shipped": 2, "returned": 1},
     {"status": "returned", "shipped": 2, "returned": 2}, "returned"),
])
def test_equal_time_quantity_progress_converges_in_both_arrival_orders(channel, before, after, expected):
    first, second = event(channel, **before), event(channel, **after)
    results = []
    for events in ((first, second), (second, first)):
        snapshot = None
        for item in events:
            snapshot, _ = reduce_event(snapshot, item)
        results.append(snapshot)
        assert snapshot["status"] == expected
    assert results[0] == results[1]


@pytest.mark.parametrize("channel", CHANNELS)
def test_newer_pending_is_reviewable_conflict_and_never_downgrades_confirmed(channel):
    previous, _ = reduce_event(None, event(channel))
    candidate = event(channel, "pending", when="2026-12-30T12:00:01Z")
    snapshot, outcome = reduce_event(previous, candidate)
    assert snapshot == previous
    assert outcome == "conflict_state_regression"


@pytest.mark.parametrize("channel", CHANNELS)
def test_incomparable_line_progress_is_reviewable_and_never_merged(channel):
    first = event(channel, "partially_shipped", shipped=1)
    first["lines"].append({**deepcopy(first["lines"][0]), "external_line_id": "synthetic-line-b", "shipped_quantity": 0})
    second = deepcopy(first)
    second["event_id"] = "synthetic-other-line-progress"
    second["lines"][0]["shipped_quantity"] = 0
    second["lines"][1]["shipped_quantity"] = 1
    for previous, candidate in ((first, second), (second, first)):
        snapshot, _ = reduce_event(None, previous)
        retained, outcome = reduce_event(snapshot, candidate)
        assert retained == snapshot
        assert outcome == "conflict_line_progress"


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("when", ["2026-12-30T12:00:00Z", "2026-12-30T12:00:01Z"])
def test_partial_cancellation_does_not_prove_backwards_state_in_either_direction(channel, when):
    confirmed = event(channel)
    pending = event(channel, "pending", cancelled=1, when=when)
    for previous, candidate in ((confirmed, pending), (pending, confirmed)):
        snapshot, _ = reduce_event(None, previous)
        retained, outcome = reduce_event(snapshot, candidate)
        assert retained == snapshot
        assert outcome == "conflict_state_regression"
