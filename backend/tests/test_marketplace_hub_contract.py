"""Synthetic acceptance examples for #2677; no application/database import."""
from copy import deepcopy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pytest
from marketplace_hub.contract import CHANNELS, ContractError, identity, reduce_event, validate_event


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
        assert outcome in {"stale", "duplicate", "conflict_terminal_evidence"}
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
    retained, outcome = reduce_event(after, {**created, "event_id": "synthetic-reopen", "occurred_at": "2026-12-30T12:03:00+03:00"})
    assert outcome == "conflict_terminal_evidence"
    assert retained == after


def test_cancellation_snapshot_cannot_hide_completed_return_evidence():
    candidate = sample(event="synthetic-cancelled-and-returned")
    candidate["status"] = "cancelled"
    candidate["lines"][0].update(shipped_quantity=1, cancelled_quantity=1, returned_quantity=1)
    with pytest.raises(ContractError, match="status_quantity_unproven"):
        validate_event(candidate)


def terminal_pair(channel, scenario):
    first = sample(channel=channel, event="synthetic-terminal-proof")
    first["occurred_at"] = "2026-12-30T12:00:00+00:00"
    second = sample(channel=channel, event="synthetic-competing-source")
    second["occurred_at"] = "2026-12-30T12:00:01+00:00"
    if scenario == "cancelled_then_newer_confirmed":
        first["status"] = "cancelled"
        first["lines"][0]["cancelled_quantity"] = 2
    elif scenario == "returned_then_newer_shipped":
        first["status"] = "returned"
        first["lines"][0].update(shipped_quantity=2, returned_quantity=2)
        second["status"] = "shipped"
        second["lines"][0]["shipped_quantity"] = 2
    elif scenario == "same_time_mixed_shipped_cancelled":
        first["status"], second["status"] = "cancelled", "shipped"
        first["lines"][0].update(shipped_quantity=1, cancelled_quantity=1)
        second["lines"][0].update(shipped_quantity=1, cancelled_quantity=1)
        second["occurred_at"] = first["occurred_at"]
    else:
        raise AssertionError("unknown synthetic PM example")
    return first, second


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("scenario", ["cancelled_then_newer_confirmed", "returned_then_newer_shipped", "same_time_mixed_shipped_cancelled"])
def test_pm_terminal_evidence_requires_the_same_review_in_both_arrival_orders(channel, scenario):
    first, second = terminal_pair(channel, scenario)
    inputs = deepcopy((first, second))
    dispositions = []
    for previous, candidate in ((first, second), (second, first)):
        snapshot, _ = reduce_event(None, previous)
        retained, outcome = reduce_event(snapshot, candidate)
        dispositions.append(outcome)
        assert outcome == "conflict_terminal_evidence"
        # Neither source clock nor first arrival proves which contradictory
        # snapshot is authoritative. Both payloads remain available for review.
        assert retained == snapshot
        assert retained["lines"][0] == previous["lines"][0]
    assert dispositions == ["conflict_terminal_evidence", "conflict_terminal_evidence"]
    assert (first, second) == inputs


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("when", ["2026-12-30T11:59:59+00:00", "2026-12-30T12:00:00+00:00", "2026-12-30T12:00:01+00:00"])
def test_incomparable_shipping_cannot_make_cancellation_evidence_discardable(channel, when):
    cancelled, shipped = terminal_pair(channel, "cancelled_then_newer_confirmed")
    shipped.update(status="shipped", occurred_at=when)
    shipped["lines"][0]["shipped_quantity"] = 2
    for previous, candidate in ((cancelled, shipped), (shipped, cancelled)):
        snapshot, _ = reduce_event(None, previous)
        retained, outcome = reduce_event(snapshot, candidate)
        assert outcome == "conflict_terminal_evidence"
        assert retained == snapshot


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("status", ["confirmed", "pending"])
def test_later_active_state_cannot_remove_the_shipped_portion_of_a_terminal_cancellation(channel, status):
    cancelled, active = terminal_pair(channel, "same_time_mixed_shipped_cancelled")
    active.update(status=status, occurred_at="2026-12-30T12:00:01+00:00")
    active["lines"][0]["shipped_quantity"] = 0
    for previous, candidate in ((cancelled, active), (active, cancelled)):
        snapshot, _ = reduce_event(None, previous)
        retained, outcome = reduce_event(snapshot, candidate)
        assert outcome == "conflict_terminal_evidence"
        assert retained == snapshot


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("scenario", ["cancelled_then_newer_confirmed", "returned_then_newer_shipped"])
def test_legitimately_older_preterminal_snapshot_does_not_reopen_or_create_new_ambiguity(channel, scenario):
    terminal, historical = terminal_pair(channel, scenario)
    historical["occurred_at"] = "2026-12-30T11:59:59+00:00"
    snapshot, _ = reduce_event(None, terminal)
    retained, outcome = reduce_event(snapshot, historical)
    assert outcome == "stale"
    assert retained == snapshot
    historical_snapshot, _ = reduce_event(None, historical)
    advanced, outcome = reduce_event(historical_snapshot, terminal)
    assert outcome == "updated"
    assert advanced["status"] == terminal["status"]
    assert advanced["lines"] == terminal["lines"]


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("clock", [None, "2026-12-30T12:00:00", "not-a-source-clock"])
def test_terminal_policy_does_not_replace_missing_source_clock_with_arrival_time(channel, clock):
    terminal, candidate = terminal_pair(channel, "cancelled_then_newer_confirmed")
    candidate["occurred_at"] = clock
    snapshot, _ = reduce_event(None, terminal)
    with pytest.raises(ContractError, match="invalid_timestamp|timezone_required"):
        reduce_event(snapshot, candidate)
