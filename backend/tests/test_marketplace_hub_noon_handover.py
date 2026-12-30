"""Noon evidence stages and one batch trip cost, with no operating effects."""
from copy import deepcopy
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from marketplace_hub.contract import ContractError
from marketplace_hub.fulfillment import ZERO_EFFECTS
from marketplace_hub.noon_handover_preview import (
    build_noon_handover_demo, preview_noon_handover, snapshot_noon_shipment,
)


def context(**changes):
    value = {"synthetic": True, "approved": True, "source": "synthetic_server_context",
        "scope": {"channel": "noon_ksa", "country": "SA", "seller_id": "SYN-NOON-SELLER",
                  "warehouse_id": "SYN-NOON-WAREHOUSE", "currency": "SAR"},
        "visible_methods": ["drop_off", "pickup"], "saved_default": {"method": "drop_off", "revision": 1},
        "selling_eligible": True, "fbpi_authorized": True}
    value.update(changes)
    return value


def money(amount):
    return {"amount": amount, "currency": "SAR"}


def shipment(ctx, shipment_id="SYN-SHIP-1", *, batch="SYN-BATCH-1", fee="2.50", fulfillment="merchant"):
    return snapshot_noon_shipment(ctx, shipment_id=shipment_id, batch_id=batch,
        shipment_fee=money(fee) if fee is not None else None, fulfillment=fulfillment)


def batch(ctx, batch_id="SYN-BATCH-1", *, cost="10.00"):
    return {"synthetic": True, "scope": deepcopy(ctx["scope"]), "batch_id": batch_id,
            "transport_cost": money(cost) if cost is not None else None}


@pytest.mark.parametrize("visible,saved,eligible,authorized,expected", [
    (["drop_off", "pickup"], None, None, None, {"saved_default_unproven", "selling_eligibility_unproven", "fbpi_authorization_unproven"}),
    (["drop_off"], {"method": "drop_off", "revision": 1}, None, None, {"selling_eligibility_unproven", "fbpi_authorization_unproven"}),
    (["drop_off"], {"method": "drop_off", "revision": 1}, True, None, {"fbpi_authorization_unproven"}),
    (["drop_off"], {"method": "drop_off", "revision": 1}, False, True, {"selling_not_eligible"}),
    (["drop_off"], {"method": "drop_off", "revision": 1}, True, False, {"fbpi_not_authorized"}),
    (None, {"method": "drop_off", "revision": 1}, True, True, {"handover_visibility_unproven"}),
])
def test_visibility_saved_default_selling_and_fbpi_are_independent(visible, saved, eligible, authorized, expected):
    result = preview_noon_handover(context(visible_methods=visible, saved_default=saved,
        selling_eligible=eligible, fbpi_authorized=authorized))
    assert expected <= set(result["blockers"])
    assert result["new_shipment_handover"]["status"] == "held"
    assert result["authorization_proven"] is False and result["effects"] == ZERO_EFFECTS


def test_default_change_cannot_rewrite_an_existing_method_snapshot():
    before_context = context()
    old = shipment(before_context)
    old_snapshot = deepcopy(old)
    changed_context = context(saved_default={"method": "pickup", "revision": 2})
    new = shipment(changed_context, "SYN-SHIP-2", batch="SYN-BATCH-2", fee=None)
    result = preview_noon_handover(changed_context, shipments=[old, new], batches=[batch(before_context)])
    by_id = {row["shipment_id"]: row for row in result["shipments"]}
    assert result["stages"]["saved_default"]["method"] == "pickup"
    assert by_id[old["shipment_id"]]["method_snapshot"] == {"method": "drop_off", "default_revision": 1}
    assert by_id[new["shipment_id"]]["method_snapshot"] == {"method": "pickup", "default_revision": 2}
    assert old == old_snapshot
    assert result["new_shipment_handover"]["status"] == "proved_synthetic"


def test_one_dropoff_trip_is_separate_from_two_parcel_fees_and_replays_once():
    ctx = context()
    shipments = [shipment(ctx), shipment(ctx, "SYN-SHIP-2", fee="3.50")]
    trips = [batch(ctx)]
    before = deepcopy((ctx, shipments, trips))
    first = preview_noon_handover(ctx, shipments=shipments, batches=trips)
    repeated = preview_noon_handover(ctx, shipments=shipments * 2, batches=trips * 3)
    for result in (first, repeated):
        assert result["summary"]["transport_total"] == "10.00"
        assert result["summary"]["shipment_fee_total"] == "6.00"
        assert result["summary"]["total_cost"] == "16.00"
        assert result["summary"]["trip_count"] == 1
        assert len(result["shipments"]) == 2 and len(result["batches"]) == 1
        assert result["batches"][0]["transport_cost"]["counted_once"] is True
        assert all("transport_cost" not in row for row in result["shipments"])
        assert result["effects"] == ZERO_EFFECTS and result["authorization_proven"] is False
    assert (ctx, shipments, trips) == before


@pytest.mark.parametrize("missing", ["trip", "parcel"])
def test_unknown_trip_or_parcel_cost_does_not_become_zero(missing):
    ctx = context()
    result = preview_noon_handover(ctx,
        shipments=[shipment(ctx, fee=None if missing == "parcel" else "2.50")],
        batches=[batch(ctx, cost=None if missing == "trip" else "10.00")])
    assert result["summary"]["total_cost"] is None
    assert result["summary"]["unknown_batches"] == 1
    assert result["summary"]["known_total_subtotal"] is None
    if missing == "trip":
        assert result["summary"]["transport_total"] is None
    else:
        assert result["summary"]["shipment_fee_total"] is None


def test_explicit_zero_trip_and_parcel_cost_is_proved_zero():
    ctx = context()
    result = preview_noon_handover(ctx, shipments=[shipment(ctx, fee="0.00")], batches=[batch(ctx, cost="0.00")])
    assert result["summary"]["total_cost"] == "0.00"
    assert result["summary"]["unknown_batches"] == 0


def test_aggregate_of_valid_bounded_fees_is_not_lost_at_the_per_fee_limit():
    ctx = context()
    result = preview_noon_handover(ctx,
        shipments=[shipment(ctx, fee="1000000000.00"), shipment(ctx, "SYN-SHIP-2", fee="1000000000.00")],
        batches=[batch(ctx, cost="0.00")])
    assert result["summary"]["shipment_fee_total"] == result["summary"]["total_cost"] == "2000000000.00"
    assert result["summary"]["unknown_batches"] == 0


def test_unknown_cost_and_proved_zero_for_the_same_batch_conflict_instead_of_selecting_zero():
    ctx = context()
    result = preview_noon_handover(ctx, shipments=[shipment(ctx)],
        batches=[batch(ctx, cost=None), batch(ctx, cost="0.00")])
    assert "batch_transport_cost_conflict" in result["batches"][0]["blockers"]
    assert result["summary"]["transport_total"] is result["summary"]["total_cost"] is None


def test_same_shipment_presented_with_a_changed_method_holds_instead_of_rewriting_old_method():
    ctx = context()
    old = shipment(ctx)
    changed = deepcopy(old)
    changed["method_snapshot"] = {"method": "pickup", "default_revision": 2}
    result = preview_noon_handover(ctx, shipments=[old, changed], batches=[batch(ctx)])
    assert result["shipments"][0]["status"] == "held"
    assert "shipment_snapshot_conflict" in result["shipments"][0]["blockers"]
    assert result["summary"]["total_cost"] is None


def test_platform_parcel_in_the_same_batch_does_not_add_a_merchant_fee():
    ctx = context()
    platform = shipment(ctx, "SYN-PLATFORM-SAME-BATCH", fulfillment="platform", fee="999.00")
    result = preview_noon_handover(ctx, shipments=[shipment(ctx), platform], batches=[batch(ctx)])
    assert result["summary"]["shipment_fee_total"] == "2.50"
    assert result["summary"]["total_cost"] == "12.50"
    assert result["summary"]["excluded_platform_shipments"] == 1


@pytest.mark.parametrize("amount", ["-1.00", "NaN", 0.0, "1.001", {"private": "SYN-UNTRUSTED"}])
def test_invalid_money_never_becomes_a_known_trip_cost(amount):
    ctx = context()
    result = preview_noon_handover(ctx, shipments=[shipment(ctx)], batches=[batch(ctx, cost=amount)])
    assert result["summary"]["transport_total"] is result["summary"]["total_cost"] is None
    assert "SYN-UNTRUSTED" not in str(result)


def test_malformed_context_and_platform_scope_are_held_without_echoing_private_fields():
    ctx = context()
    ctx["scope"]["country"] = "AE"
    ctx["private"] = "SYN-PRIVATE-CONTEXT"
    result = preview_noon_handover(ctx)
    assert result["status"] == "held" and result["scope"] is None
    assert "SYN-PRIVATE-CONTEXT" not in str(result)


def test_conflicting_batch_cost_holds_it_and_keeps_independent_batch_known():
    ctx = context()
    result = preview_noon_handover(ctx,
        shipments=[shipment(ctx), shipment(ctx, "SYN-SHIP-GOOD", batch="SYN-BATCH-GOOD", fee="1.00")],
        batches=[batch(ctx), batch(ctx, cost="20.00"), batch(ctx, "SYN-BATCH-GOOD", cost="2.00")])
    rows = {row["batch_id"]: row for row in result["batches"]}
    assert rows["SYN-BATCH-1"]["status"] == "held" and rows["SYN-BATCH-1"]["total_cost"]["amount"] is None
    assert rows["SYN-BATCH-GOOD"]["total_cost"]["amount"] == "3.00"
    assert result["summary"]["total_cost"] is None and result["summary"]["known_total_subtotal"] == "3.00"


def test_conflicting_same_shipment_cannot_duplicate_its_fee_or_batch():
    ctx = context()
    old = shipment(ctx)
    changed = deepcopy(old)
    changed["shipment_fee"] = money("9.00")
    result = preview_noon_handover(ctx, shipments=[old, changed], batches=[batch(ctx)])
    assert len(result["shipments"]) == 1
    assert "shipment_snapshot_conflict" in result["shipments"][0]["blockers"]
    assert result["summary"]["shipment_fee_total"] is result["summary"]["total_cost"] is None


def test_platform_shipments_and_their_costs_do_not_enter_merchant_batch_totals():
    ctx = context()
    platform = shipment(ctx, "SYN-PLATFORM-SHIP", batch="SYN-PLATFORM-BATCH", fulfillment="platform", fee="999.00")
    result = preview_noon_handover(ctx, shipments=[platform, shipment(ctx)],
        batches=[batch(ctx, "SYN-PLATFORM-BATCH", cost="999.00"), batch(ctx)])
    rows = {row["batch_id"]: row for row in result["batches"]}
    assert rows["SYN-PLATFORM-BATCH"]["status"] == "isolated_platform"
    assert rows["SYN-PLATFORM-BATCH"]["total_cost"]["amount"] is None
    assert result["summary"]["total_cost"] == "12.50" and result["summary"]["trip_count"] == 1
    assert result["summary"]["excluded_platform_shipments"] == 1


@pytest.mark.parametrize("field,value", [("seller_id", "SYN-OTHER-SELLER"), ("warehouse_id", "SYN-OTHER-WAREHOUSE"), ("currency", "USD")])
def test_batch_scope_cannot_borrow_a_foreign_seller_warehouse_or_currency(field, value):
    ctx = context()
    trip = batch(ctx)
    trip["scope"][field] = value
    result = preview_noon_handover(ctx, shipments=[shipment(ctx)], batches=[trip])
    assert result["summary"]["total_cost"] is None
    assert "batch_scope_unproven" in result["batches"][0]["blockers"]


@pytest.mark.parametrize("key", ["selling_eligible", "fbpi_authorized"])
def test_boolean_stage_proof_cannot_be_forged_with_integer_one(key):
    result = preview_noon_handover(context(**{key: 1}))
    assert result["new_shipment_handover"]["status"] == "held"


def test_visible_pickup_does_not_choose_it_without_saved_default():
    ctx = context(visible_methods=["pickup"], saved_default=None)
    result = preview_noon_handover(ctx)
    assert result["new_shipment_handover"]["method"] is None
    with pytest.raises(ContractError, match="saved_default_unproven"):
        shipment(ctx)


def test_saved_pickup_can_remain_visible_as_saved_without_qualifying_a_new_selection():
    ctx = context(visible_methods=["drop_off"], saved_default={"method": "pickup", "revision": 2})
    result = preview_noon_handover(ctx)
    assert result["stages"]["saved_default"]["method"] == "pickup"
    assert result["new_shipment_handover"]["status"] == "held"
    assert "saved_default_not_visible" in result["blockers"]


def test_missing_trip_record_does_not_manufacture_a_zero_transport_fee():
    ctx = context()
    result = preview_noon_handover(ctx, shipments=[shipment(ctx)])
    assert result["summary"]["transport_total"] is result["summary"]["total_cost"] is None
    assert result["summary"]["trip_count"] is None
    assert result["summary"]["shipment_fee_total"] == "2.50"


def test_legacy_boolean_readiness_does_not_supply_any_of_the_four_new_evidence_stages():
    ctx = context()
    for key in ("visible_methods", "saved_default", "selling_eligible", "fbpi_authorized"):
        ctx.pop(key)
    ctx.update(merchant_approved=True, credentials_configured=True, read_access_verified=True,
               account_prerequisites_met=True, handover_mode="pickup")
    result = preview_noon_handover(ctx)
    assert all(stage["proof"] == "unproven" for stage in result["stages"].values())
    assert result["new_shipment_handover"]["method"] is None and result["authorization_proven"] is False


def test_missing_context_or_non_synthetic_context_is_not_account_readiness():
    for ctx in (None, context(synthetic=False), context(approved=False)):
        result = preview_noon_handover(ctx)
        assert result["status"] == "held" and result["scope"] is None
        assert result["authorization_proven"] is False
        assert result["summary"]["total_cost"] is None


def test_empty_batch_list_does_not_assert_a_known_zero_cost():
    result = preview_noon_handover(context())
    assert result["summary"]["trip_count"] is result["summary"]["total_cost"] is None


def test_inputs_are_bounded_and_method_snapshots_have_explicit_revision():
    ctx = context()
    with pytest.raises(ContractError, match="noon_preview_limit"):
        preview_noon_handover(ctx, shipments=[shipment(ctx)] * 201)
    bad = shipment(ctx)
    bad["method_snapshot"]["default_revision"] = True
    result = preview_noon_handover(ctx, shipments=[bad], batches=[batch(ctx)])
    assert result["summary"]["total_cost"] is None


def test_demo_is_fixed_synthetic_and_json_safe_without_official_permission_claim():
    import json
    result = build_noon_handover_demo()
    assert result == build_noon_handover_demo()
    assert result["mode"] == "synthetic_noon_handover_demo"
    assert result["authorization_proven"] is False and result["effects"] == ZERO_EFFECTS
    assert {row["id"] for row in result["scenarios"]} >= {"visible_only", "saved_not_eligible", "eligible_without_fbpi", "default_snapshot", "batch_cost_once", "unknown_trip_cost"}
    json.dumps(result, allow_nan=False)
