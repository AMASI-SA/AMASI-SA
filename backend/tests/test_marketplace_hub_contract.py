"""Synthetic acceptance examples for #2677; no application/database import."""
from copy import deepcopy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pytest
from marketplace_hub.contract import ContractError, identity, reduce_event, validate_event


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


@pytest.mark.parametrize("status", ["returned", "shipped", "partially_shipped", "partially_returned"])
def test_status_cannot_invent_missing_quantity_evidence(status):
    event = sample()
    event["status"] = status
    with pytest.raises(ContractError, match="status_quantity_unproven"):
        validate_event(event)


def test_line_option_evidence_cannot_change_to_another_variant():
    old, _ = reduce_event(None, sample())
    event = sample(event="synthetic-option-change")
    event["occurred_at"] = "2026-12-30T12:02:00+03:00"
    event["lines"][0]["options"][0]["value"] = "أزرق"
    with pytest.raises(ContractError, match="line_identity_conflict"):
        reduce_event(old, event)


@pytest.mark.parametrize("amount", ["1e999999999", "NaN", "-0.01", "0.001"])
def test_unrepresentable_money_is_rejected_without_formatting(amount):
    event = sample()
    event["lines"][0]["unit_price"] = amount
    with pytest.raises(ContractError, match="invalid_money"):
        validate_event(event)


def test_return_of_shipped_portion_after_cancelled_remainder_preserves_cancellation():
    created = sample()
    old, _ = reduce_event(None, created)
    cancelled = sample(event="synthetic-mixed-cancellation")
    cancelled.update(status="cancelled", occurred_at="2026-12-30T12:01:00+03:00")
    cancelled["lines"][0].update(shipped_quantity=1, cancelled_quantity=1)
    old, _ = reduce_event(old, cancelled)
    returned = deepcopy(cancelled)
    returned.update(status="returned", event_id="synthetic-returned-shipped", occurred_at="2026-12-30T12:02:00+03:00")
    returned["lines"][0]["returned_quantity"] = 1
    after, outcome = reduce_event(old, returned)
    assert outcome == "updated"
    assert after["lines"][0]["returned_quantity"] == 1
    assert after["lines"][0]["cancelled_quantity"] == 1
    assert reduce_event(after, {**created, "event_id": "synthetic-reopen", "occurred_at": "2026-12-30T12:03:00+03:00"})[1] == "terminal"


def test_cancellation_snapshot_cannot_hide_completed_return_evidence():
    candidate = sample(event="synthetic-cancelled-and-returned")
    candidate["status"] = "cancelled"
    candidate["lines"][0].update(shipped_quantity=1, cancelled_quantity=1, returned_quantity=1)
    with pytest.raises(ContractError, match="status_quantity_unproven"):
        validate_event(candidate)
