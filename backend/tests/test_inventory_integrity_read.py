"""Integrity evidence is read-only, revision-fenced and never a stock correction."""
from copy import deepcopy
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import asyncio
import json

import pytest
from fastapi import HTTPException

from inventory_integrity_read import project_integrity, _cursor, _next_cursor
import inventory_integrity_read as reader

NOW = datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc)
VERSION = "2027-01-01T11:59:00+00:00"


@pytest.fixture
def memory_reader(monkeypatch):
    """Query/projection regression only; real Mongo proves snapshot semantics."""
    from mongomock_motor import AsyncMongoMockClient
    from test_inventory_integrity_mongo import seed

    class Session:
        @asynccontextmanager
        async def context(self):
            yield self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        def start_transaction(self, **kwargs):
            return self.context()

    db = AsyncMongoMockClient(tz_aware=True).integrity_regression

    async def start_session():
        return Session()

    snapshot = reader._ReadSnapshot
    monkeypatch.setattr(db.client, "start_session", start_session)
    monkeypatch.setattr(reader, "_ReadSnapshot", lambda db, session: snapshot(db, None))
    asyncio.run(seed(db))
    return db


async def old_terminal(db, number, status="delivered", *, owner="owner", dated=True):
    row = {"user_id": owner, "order_number": number, "order_status_slug": status}
    if dated:
        row["order_date"] = "2020-01-01T00:00:00+00:00"
    await db.unified_orders.insert_one(row)


@pytest.mark.parametrize("status", ["delivered", "completed", "cancelled"])
def test_default_audit_includes_old_terminal_orders_with_active_partial_direct_holds(memory_reader, status):
    async def scenario():
        await old_terminal(memory_reader, "old-direct", status)
        await memory_reader.mezan_inventory_reservations_v2.insert_one({"user_id": "owner", "id": "old-hold",
            "order_number": "old-direct", "status": "active", "requested_quantity": 3,
            "reserved_quantity": 1, "issued_quantity": 2, "allocations": []})
        result = await reader.read_integrity(memory_reader, "owner", clock=NOW)
        row = next(row for row in result["orders"] if row["order_number"] == "old-direct")
        assert row["status"] == status and row["holds"][0]["id"] == "old-hold"
        assert row["holds"][0]["reserved_quantity"] == 1 and row["holds"][0]["issued_quantity"] == 2
        assert result["window_complete"] and result["stock_write_performed"] is False
    asyncio.run(scenario())


def test_default_audit_includes_old_reserved_component_without_consuming_it(memory_reader):
    async def scenario():
        await old_terminal(memory_reader, "old-component", "completed")
        await memory_reader.mezan_component_consumption_units_v1.insert_one({"user_id": "owner", "id": "old-unit",
            "order_id": "old-component", "order_line_id": "kit", "state": "reserved", "allocations": []})
        result = await reader.read_integrity(memory_reader, "owner", clock=NOW)
        row = next(row for row in result["orders"] if row["order_number"] == "old-component")
        assert row["holds"][0]["id"] == "old-unit" and row["holds"][0]["state"] == "reserved"
        assert await memory_reader.mezan_component_consumption_units_v1.count_documents({"state": "reserved"}) == 1
    asyncio.run(scenario())


def test_inactive_and_foreign_commitments_do_not_expand_default_order_scope(memory_reader, monkeypatch):
    monkeypatch.setattr(reader, "ACTIVE_COMMITMENT_LIMIT", 1)

    async def scenario():
        for number in ("foreign-hold", "foreign-unit", "released-hold", "consumed-hold", "released-unit", "consumed-unit"):
            await old_terminal(memory_reader, number)
        await old_terminal(memory_reader, "other-owner", owner="other")
        await memory_reader.mezan_inventory_reservations_v2.insert_many([
            {"user_id": "other", "order_number": "foreign-hold", "status": "active"},
            {"user_id": "other", "order_number": "other-owner", "status": "active"},
            {"user_id": "owner", "order_number": "released-hold", "status": "released"},
            {"user_id": "owner", "order_number": "consumed-hold", "status": "consumed"}])
        await memory_reader.mezan_component_consumption_units_v1.insert_many([
            {"user_id": "other", "order_id": "foreign-unit", "state": "reserved"},
            {"user_id": "owner", "order_id": "released-unit", "state": "released"},
            {"user_id": "owner", "order_id": "consumed-unit", "state": "consumed"}])
        result = await reader.read_integrity(memory_reader, "owner", clock=NOW)
        assert [row["order_number"] for row in result["orders"]] == ["100"]
        assert result["window_complete"]
    asyncio.run(scenario())


def test_active_commitment_references_deduplicate_across_sources_and_paginate_once(memory_reader, monkeypatch):
    monkeypatch.setattr(reader, "PAGE_SIZE", 2)

    async def scenario():
        for number in ("old-a", "old-b", "old-c"):
            await old_terminal(memory_reader, number)
            await memory_reader.mezan_inventory_reservations_v2.insert_many([
                {"user_id": "owner", "id": number + suffix, "order_number": number, "status": "active"}
                for suffix in ("-1", "-2")])
            await memory_reader.mezan_component_consumption_units_v1.insert_one({"user_id": "owner",
                "id": number + "-unit", "order_id": number, "state": "reserved"})
        first = await reader.read_integrity(memory_reader, "owner", clock=NOW)
        assert not first["window_complete"] and first["next_cursor"]
        second = await reader.read_integrity(memory_reader, "owner", clock=NOW, cursor=first["next_cursor"])
        assert second["window_complete"] and second["next_cursor"] is None
        assert [row["order_number"] for row in first["orders"] + second["orders"]] == ["100", "old-c", "old-b", "old-a"]
        assert all(len(row["holds"]) == 3 for row in first["orders"] + second["orders"] if row["order_number"] != "100")
    asyncio.run(scenario())


@pytest.mark.parametrize("reference", ["missing-order", None, {"invalid": "reference"}])
def test_unresolved_active_commitment_never_certifies_default_coverage_but_exact_inspection_still_works(memory_reader, reference):
    async def scenario():
        await memory_reader.mezan_inventory_reservations_v2.insert_one({"user_id": "owner", "status": "active",
            "order_number": reference})
        with pytest.raises(HTTPException) as error:
            await reader.read_integrity(memory_reader, "owner", clock=NOW)
        assert error.value.status_code == 503
        assert error.value.detail == {"code": "inventory_integrity_active_commitments_incomplete"}
        exact = await reader.read_integrity(memory_reader, "owner", order_number="100", clock=NOW)
        assert [row["order_number"] for row in exact["orders"]] == ["100"] and exact["window_complete"]
    asyncio.run(scenario())


@pytest.mark.parametrize("budget,value", [("ACTIVE_COMMITMENT_LIMIT", 1), ("ACTIVE_REFERENCE_BYTES", 1)])
def test_active_commitment_coverage_budget_overflow_fails_closed(memory_reader, monkeypatch, budget, value):
    monkeypatch.setattr(reader, budget, value, raising=False)

    async def scenario():
        await old_terminal(memory_reader, "old-active")
        await memory_reader.mezan_component_consumption_units_v1.insert_one({"user_id": "owner",
            "order_id": "old-active", "state": "reserved"})
        with pytest.raises(HTTPException) as error:
            await reader.read_integrity(memory_reader, "owner", clock=NOW)
        assert error.value.status_code == 503
        assert error.value.detail == {"code": "inventory_integrity_active_commitments_incomplete"}
        exact = await reader.read_integrity(memory_reader, "owner", order_number="100", clock=NOW)
        assert [row["order_number"] for row in exact["orders"]] == ["100"]
    asyncio.run(scenario())


def test_active_commitment_cannot_resolve_order_from_another_owner(memory_reader):
    async def scenario():
        await old_terminal(memory_reader, "foreign-only", owner="other")
        await memory_reader.mezan_component_consumption_units_v1.insert_one({"user_id": "owner",
            "order_id": "foreign-only", "state": "reserved"})
        with pytest.raises(HTTPException) as error:
            await reader.read_integrity(memory_reader, "owner", clock=NOW)
        assert error.value.detail == {"code": "inventory_integrity_active_commitments_incomplete"}
    asyncio.run(scenario())


def test_active_commitments_without_order_dates_are_not_lost_between_pages(memory_reader, monkeypatch):
    monkeypatch.setattr(reader, "PAGE_SIZE", 2)

    async def scenario():
        for number in ("undated-a", "undated-b", "undated-c"):
            await old_terminal(memory_reader, number, dated=False)
            await memory_reader.mezan_inventory_reservations_v2.insert_one({"user_id": "owner",
                "order_number": number, "status": "active"})
        first = await reader.read_integrity(memory_reader, "owner", clock=NOW)
        assert not first["window_complete"]
        second = await reader.read_integrity(memory_reader, "owner", clock=NOW, cursor=first["next_cursor"])
        assert second["window_complete"]
        assert [row["order_number"] for row in first["orders"] + second["orders"]] == [
            "100", "undated-c", "undated-b", "undated-a"]
    asyncio.run(scenario())


def scenario(**kwargs):
    values = dict(stock={"items": [{"id": "stock", "physical": 100, "reserved": 2, "held": 0, "available": 98,
        "unit": "piece", "unit_cost": "private-cost", "specifications": {"name": "private-customization"}}], "warnings": []},
        orders=[{"order_number": "100", "order_status_slug": "under_review",
            "g47_salla_snapshot": {"revision": 4, "source_updated_at": VERSION},
            "inventory_order_intake": {"state": "done", "source_revision": 4, "reservation_latency_ms": 2800,
                "received_at": VERSION, "receipt_basis": "webhook_ingress", "claim_token": "private-token"}}],
        decisions=[{"order_number": "100", "inventory_source_fence": {"source_revision": 4,
            "source_updated_at": VERSION, "status": "active", "updated_at": NOW.isoformat()}}],
        reservations=[], units=[], events=[], revision=10, observed_at=NOW)
    values.update(kwargs)
    return project_integrity(**values)


def test_balances_preserve_physical_reserved_held_available_without_cost_or_personalization():
    result = scenario()
    assert {k: result["balances"][0][k] for k in ("physical", "reserved", "held", "available")} == {
        "physical": 100, "reserved": 2, "held": 0, "available": 98}
    assert result["read_only"] and result["stock_write_performed"] is False
    assert result["financial_posting_performed"] is False and result["provider_calls_made"] is False
    assert result["orders"][0]["source_current"] is True
    assert result["correction_preview"] == []
    wire = json.dumps(result)
    assert "private-cost" not in wire and "private-customization" not in wire and "private-token" not in wire


def test_latency_uses_persisted_first_reservation_measurement_not_later_reconciliation_time():
    result = scenario()
    assert result["orders"][0]["receipt_to_reserve_seconds"] == 2.8
    assert result["slo"] == {"target_seconds": 10, "reconciliation_interval_seconds": 300,
        "measured_orders": 1, "over_target_orders": 0, "unmeasured_orders": 0, "canonical_commit_measured_orders": 0}


def test_old_revision_latency_is_unmeasured_and_never_proves_current_reservation():
    orders = [{"order_number": "100", "g47_salla_snapshot": {"revision": 5, "source_updated_at": VERSION},
        "inventory_order_intake": {"state": "retry", "source_revision": 4, "reservation_latency_ms": 500,
            "last_error_code": "inventory_intake_source_changed", "claim_token": "private-token"}}]
    result = scenario(orders=orders)
    row = result["orders"][0]
    assert not row["source_current"] and row["receipt_to_reserve_seconds"] is None
    assert "inventory_source_revision_unverified" in row["findings"]
    assert row["queue"]["error_code"] == "inventory_intake_source_changed"
    assert result["correction_preview"][0]["blocked"] is True
    assert result["slo"]["measured_orders"] == 0


def test_partial_shortage_preserves_original_holds_and_requires_movement_audit():
    decisions = [{"order_number": "100", "inventory_source_fence": {"source_revision": 4,
        "source_updated_at": VERSION, "status": "partial", "shortages": [
            {"line_key": "line", "requested_quantity": 4, "reserved_quantity": 2, "issued_quantity": 1, "missing_quantity": 1}],
        "exceptions": [{"line_key": "other", "code": "inventory_identity_ambiguous"}]}}]
    holds = [{"id": "hold", "order_number": "100", "line_key": "line", "status": "active", "issued_quantity": 1,
        "allocations": [{"inventory_row_key": "receipt:lot", "location_id": "loc", "quantity": 2}]}]
    before = deepcopy(holds)
    result = scenario(decisions=decisions, reservations=holds)
    row, preview = result["orders"][0], result["correction_preview"][0]
    assert holds == before
    assert row["shortages"][0]["missing_quantity"] == 1
    assert "inventory_identity_ambiguous" in row["findings"]
    assert preview["existing_reservation_ids"] == ["hold"]
    assert preview["action"] == "review_original_issue_history" and preview["blocked"]
    assert preview["movement_audit_required"] and preview["requires_separate_approval"]
    assert preview["stock_write_performed"] is False and len(preview["evidence_hash"]) == 64


def test_cancelled_order_finds_active_product_and_component_holds_without_releasing_them():
    orders = [{"order_number": "100", "order_status_slug": "cancelled"}]
    reservations = [{"id": "hold", "order_number": "100", "status": "active"}]
    units = [{"id": "component", "order_id": "100", "order_line_id": "kit", "state": "reserved",
        "allocations": [{"id": "leaf", "resource_id": "necklace", "location_id": "loc", "lot_id": "lot", "quantity": 2}]}]
    result = scenario(orders=orders, reservations=reservations, units=units)
    row = result["orders"][0]
    assert "cancelled_order_active_reservation" in row["findings"]
    assert {hold["state"] for hold in row["holds"]} == {"active", "reserved"}
    assert result["correction_preview"][0]["action"] == "review_cancellation_release"


def test_missing_evaluation_is_unknown_not_proof_of_missing_stock():
    result = scenario(decisions=[])
    assert result["orders"][0]["state"] == "unverified"
    assert result["orders"][0]["shortages"] == []
    assert result["correction_preview"][0]["blocked"]
    assert result["correction_preview"][0]["action"] == "evaluate_current_source_and_reservations"


def test_incomplete_history_disables_correction_and_reports_exact_coverage():
    result = scenario(history_complete=False, orders_complete=False, next_cursor="next")
    assert not result["history_window_complete"] and not result["window_complete"]
    assert result["next_cursor"] == "next"
    assert result["correction_preview"][0]["blocked"]
    assert "inventory_history_window_incomplete" in result["orders"][0]["findings"]


def test_untrusted_free_text_never_becomes_an_error_or_movement_message():
    result = scenario(events=[{"id": "event", "event_type": "customer secret text", "order_number": "100",
        "occurred_at": NOW.isoformat(), "note": "private-customer-note", "recorded_by": "private-user"}],
        orders=[{"order_number": "100", "inventory_order_intake": {"last_error_code": "private error customer@example.test"}}])
    wire = json.dumps(result)
    assert "private" not in wire and "customer secret" not in wire
    assert result["movements"][0]["event_type"] is None


def test_cursor_round_trip_and_invalid_cursors_rejected():
    row = {"order_date": VERSION, "order_number": "1234"}
    assert _cursor(_next_cursor(row)) == [VERSION, "1234"]
    for value in ("bad", "A" * 601, "e30", "WzEsMl0"):
        with pytest.raises(HTTPException) as error:
            _cursor(value)
        assert error.value.status_code == 422


def test_native_delta_and_issue_events_show_quantity_and_exact_line_without_double_counting_balance():
    result = scenario(events=[
        {"id": "reserve", "event_type": "inventory_reserved", "order_number": "100", "order_item_id": "line",
         "quantity_before": 0, "quantity_after": 2, "physical_quantity_delta": 0,
         "allocations": [{"location_id": "loc", "quantity": 2}]},
        {"id": "issue", "event_type": "inventory_issue", "order_number": "100", "order_item_id": "line",
         "quantity_before": 2, "quantity_after": 2, "physical_quantity_delta": -2,
         "allocations": [{"location_id": "loc", "quantity": 2}]}])
    assert [row["quantity"] for row in result["movements"]] == [2, 2]
    assert result["movements"][1]["physical_quantity_delta"] == -2
    assert result["movements"][1]["line_key"] == "line"
    assert result["movements"][1]["location_id"] == "loc"
    assert result["balances"][0]["physical"] == 100  # history is never replayed into stock


def test_component_shortages_keep_line_leaf_and_unit_identity_without_invented_totals():
    result = scenario(decisions=[{"order_number": "100", "inventory_source_fence": {
        "source_revision": 4, "source_updated_at": VERSION, "status": "partial",
        "shortages": [{"order_line_id": "kit", "component_id": "necklace", "unit_index": 1, "missing_quantity": "2"}],
        "exceptions": [{"order_line_id": "other-line", "code": "component_recipe_missing"}]}}])
    shortage = result["orders"][0]["shortages"][0]
    assert shortage["line_key"] == "kit" and shortage["component_id"] == "necklace" and shortage["unit_index"] == 1
    assert shortage["missing_quantity"] == 2 and shortage["requested_quantity"] is None
    assert result["orders"][0]["line_exceptions"] == [{"line_key": "other-line", "code": "component_recipe_missing"}]


def test_combined_component_summary_is_used_only_for_matching_source_revision():
    decision = {"order_number": "100", "inventory_source_fence": {
        "source_revision": 4, "source_updated_at": VERSION, "status": "active"},
        "inventory_commitment_summary": {"source_revision": 4, "state": "partially_reserved",
            "shortages": [{"order_line_id": "kit", "component_id": "bracelet", "missing_quantity": 1}],
            "exceptions": [{"order_line_id": "kit", "code": "component_recipe_missing"}]}}
    current = scenario(decisions=[decision])
    assert current["orders"][0]["state"] == "partially_reserved" and current["orders"][0]["component_summary_current"]
    assert current["orders"][0]["shortages"][0]["component_id"] == "bracelet"
    decision["inventory_commitment_summary"]["source_revision"] = 3
    stale = scenario(decisions=[decision])
    assert not stale["orders"][0]["source_current"]
    assert stale["orders"][0]["shortages"] == []
    assert "inventory_commitment_summary_stale" in stale["orders"][0]["findings"]
    assert stale["correction_preview"][0]["blocked"]


def test_canonical_commit_latency_does_not_claim_arrival_sla():
    result = scenario(orders=[{"order_number": "100", "g47_salla_snapshot": {"revision": 4, "source_updated_at": VERSION},
        "inventory_order_intake": {"state": "done", "source_revision": 4, "reservation_latency_ms": 250,
            "receipt_basis": "canonical_commit"}}])
    assert result["orders"][0]["receipt_to_reserve_seconds"] is None
    assert result["orders"][0]["canonical_commit_to_reserve_seconds"] == 0.25
    assert result["slo"]["canonical_commit_measured_orders"] == 1
    assert result["slo"]["measured_orders"] == 0 and result["slo"]["unmeasured_orders"] == 1


def test_observer_report_is_read_only_sanitized_and_invalidated_by_changed_inventory():
    report = {"kind": "inventory_integrity_observation", "read_only": True, "executable": False,
        "status": "differences", "source_current": True, "source_revision": 10, "mapping_revision": 2,
        "completed_at": NOW.isoformat(), "scope_complete": True, "difference_rows": 1,
        "access_token": "private-token", "comparisons": [{"salla_product_id": "11", "native_available": 8,
            "salla_quantity": 10, "difference": 2, "private_note": "private-customer"}]}
    current = scenario(observer_report=report, mapping_revision=2)["salla_observation"]
    assert current["current_at_read"] and current["comparisons"][0]["difference"] == 2
    assert "private" not in json.dumps(current)
    stale = scenario(observer_report=report, mapping_revision=3)["salla_observation"]
    assert not stale["current_at_read"]
    report["executable"] = True
    assert scenario(observer_report=report, mapping_revision=2)["salla_observation"] is None
