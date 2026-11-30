"""Capacity rejection details survive safe owner diagnostics, never finance writes."""
import asyncio
from copy import deepcopy
from datetime import timedelta

from fastapi import HTTPException

import operational_balance_freshness as health
from operational_balance_store import STATES
from operational_refresh_failure_trace import safe_failure_trace
import operational_refresh_failure_trace as failure_trace
from test_operational_balance_freshness import DB, NOW, OWNER, compose


def capacity():
    return {"version": 1, "stage": "snapshot_head", "measured_bytes": 130000,
            "limit_bytes": 128000, "components": {"requests_bson_bytes": 90000,
                                                    "snapshot_compressed_bytes": 39000}}


def test_capacity_trace_survives_both_sanitization_boundaries_without_input_changes():
    detail = {"code": "operational_capacity_requires_archive", "capacity": capacity(),
              "exception": "private-exception-value", "owner_id": "private-owner-value"}
    detail["capacity"]["unexpected"] = "private-source-value"
    detail["capacity"]["components"]["order_number"] = "private-order-value"
    before = deepcopy(detail)
    result = safe_failure_trace(detail)
    assert result["capacity"] == capacity()
    assert result["stage_timings"] == result["primary_orders_reads"] == []
    assert safe_failure_trace(result) == result
    assert detail == before and "private-" not in repr(result)


def test_capacity_attempt_persists_to_owner_reader_without_changing_saved_finance():
    async def scenario():
        db = DB()
        financial = deepcopy(db.data[STATES])
        attempt = await health.begin_attempt(db, OWNER, now=NOW - timedelta(minutes=1))
        detail = {"code": "operational_capacity_requires_archive",
                  "message": "private-error-value", "capacity": capacity()}
        await health.finish_attempt(db, OWNER, attempt,
                                    error=HTTPException(409, detail=detail), now=NOW)
        saved = db.data[health.HEALTH][OWNER]
        assert saved["last_attempt"]["outcome"] == "failed"
        assert saved["last_failure_trace"]["capacity"] == capacity()
        output = compose(record=saved)
        assert output["last_attempt"]["diagnostics"]["capacity"] == capacity()
        assert output["last_attempt"]["error_code"] == "operational_capacity_requires_archive"
        assert output["freshness"]["state"] == "failed"
        assert db.data[STATES] == financial
        assert {name for name, *_ in db.writes} == {health.HEALTH}
        assert all(not upsert for _, query, _, upsert in db.writes if "attempt_token" in query)
        assert "private-" not in repr(saved) + repr(output)
    asyncio.run(scenario())


def test_owner_reader_rejects_invalid_persisted_capacity_without_erasing_failure():
    bad = capacity()
    bad["measured_bytes"] = True
    bad["owner_id"] = "private-owner-value"
    record = {"last_attempt": {"started_at": (NOW - timedelta(minutes=2)).isoformat(),
                              "finished_at": (NOW - timedelta(minutes=1)).isoformat(),
                              "outcome": "failed", "error_code": "operational_capacity_requires_archive"},
              "last_failure": {"code": "operational_capacity_requires_archive"},
              "last_failure_trace": {"capacity": bad}}
    before = deepcopy(record)
    output = compose(record=record)
    assert "capacity" not in output["last_attempt"]["diagnostics"]
    assert output["last_attempt"]["error_code"] == "operational_capacity_requires_archive"
    assert output["freshness"]["state"] == "failed"
    assert record == before and "private-" not in repr(output)


def test_late_capacity_completion_cannot_replace_a_newer_success():
    async def scenario():
        db = DB()
        first = await health.begin_attempt(db, OWNER, now=NOW - timedelta(minutes=3))
        second = await health.begin_attempt(db, OWNER, now=NOW - timedelta(minutes=2))
        await health.finish_attempt(db, OWNER, second,
                                    result={"status": "refreshed", "revision": 9,
                                            "as_of": (NOW - timedelta(minutes=1)).isoformat()}, now=NOW)
        success = deepcopy(db.data[health.HEALTH][OWNER])
        await health.finish_attempt(db, OWNER, first,
                                    error=HTTPException(409, detail={
                                        "code": "operational_capacity_requires_archive", "capacity": capacity()}), now=NOW)
        assert db.data[health.HEALTH][OWNER] == success
        assert success["last_failure_trace"] is None
        assert success["last_attempt"]["outcome"] == "success"
        assert {name for name, *_ in db.writes} == {health.HEALTH}
    asyncio.run(scenario())


def test_unavailable_optional_sanitizer_keeps_existing_trace(monkeypatch):
    def unavailable(_):
        raise RuntimeError("private-diagnostic-error")
    monkeypatch.setattr(failure_trace, "safe_capacity_diagnostic", unavailable)
    timing = {"stage": "snapshot_pack", "outcome": "failed", "duration_ms": 2.5}
    for optional in ({}, {"capacity": capacity()}):
        assert safe_failure_trace({"stage_timings": [timing], **optional}) == {
            "stage_timings": [timing], "primary_orders_reads": []}


def test_unavailable_optional_sanitizer_keeps_failed_attempt_and_owner_read(monkeypatch):
    def unavailable(_):
        raise RuntimeError("private-diagnostic-error")
    monkeypatch.setattr(failure_trace, "safe_capacity_diagnostic", unavailable)
    async def scenario():
        db = DB()
        financial = deepcopy(db.data[STATES])
        attempt = await health.begin_attempt(db, OWNER, now=NOW - timedelta(minutes=1))
        await health.finish_attempt(db, OWNER, attempt, error=HTTPException(409, detail={
            "code": "operational_capacity_requires_archive", "capacity": capacity()}), now=NOW)
        output = compose(record=db.data[health.HEALTH][OWNER])
        assert output["last_attempt"]["outcome"] == "failed"
        assert output["last_attempt"]["error_code"] == "operational_capacity_requires_archive"
        assert output["last_attempt"]["diagnostics"] == {
            "stage_timings": [], "primary_orders_reads": []}
        assert db.data[STATES] == financial
        assert "private-" not in repr(output)
    asyncio.run(scenario())
