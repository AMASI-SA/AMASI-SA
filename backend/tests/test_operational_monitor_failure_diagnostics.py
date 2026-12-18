"""Failure evidence must survive without retaining exception text or source data."""
import asyncio
from types import SimpleNamespace

import pytest

import operational_monitor_saved_worker as worker
import operational_monitor_worker_service as service
from operational_monitor_failure_diagnostics import (
    DIAGNOSTIC_SCHEMA, failure_diagnostic, sanitized_diagnostic,
)


@pytest.mark.parametrize("error,kind", [
    (ValueError("CUSTOMER secret://credential"), "source_contract_rejected"),
    (AttributeError("private collection or customer"), "reader_interface_mismatch"),
    (PermissionError("private owner"), "access_rejected"),
    (TimeoutError("private host"), "read_timeout"),
    (RuntimeError("private payload"), "source_exception"),
])
def test_failure_diagnostic_has_fixed_vocabulary_and_no_private_text(error, kind):
    result = failure_diagnostic(error, "read_source")
    assert result == {
        "schema": DIAGNOSTIC_SCHEMA, "stage": "read_source",
        "kind": kind, "locations": [],
    }
    assert "private" not in repr(result).lower()
    assert "credential" not in repr(result)


def test_only_known_application_locations_survive_traceback():
    namespace = {}
    exec(compile("def fail():\n raise ValueError('PRIVATE EXCEPTION')\n",
                 "/private/customer-root/ads_manager/service.py", "exec"), namespace)
    try:
        namespace["fail"]()
    except ValueError as error:
        result = failure_diagnostic(error, "read_source")
    assert result["locations"] == [{"source": "ads_manager/service.py", "line": 2}]
    assert "/private/" not in repr(result)
    assert "PRIVATE" not in repr(result)


def test_persistence_rejects_forged_or_unbounded_diagnostic_fields():
    good = failure_diagnostic(ValueError("SECRET"), "publish_partial")
    assert sanitized_diagnostic(good) == good
    for changes in (
        {"message": "SECRET"}, {"kind": "SECRET"}, {"stage": "$private"},
        {"kind": {}}, {"stage": []},
        {"locations": [{"source": "private.py", "line": 2}]},
        {"locations": [{"source": [], "line": 2}]},
        {"locations": [{"source": "ads_manager/service.py", "line": True}]},
        {"locations": [{"source": "ads_manager/service.py", "line": 2}] * 7},
    ):
        assert sanitized_diagnostic({**good, **changes}) is None


@pytest.mark.parametrize("failure_stage", [
    "saved_incidents", "read_source", "combine_sources", "read_previous", "publish_partial",
])
def test_failed_category_retains_cause_and_prior_queue_without_publishing(monkeypatch, failure_stage):
    monkeypatch.setenv(worker.ENABLED, "true")
    publications = []
    previous = {"generation": "a" * 64, "coverage": "partial",
                "scanned_at": "2026-12-18T00:00:00Z"}
    class Header:
        async def find_one(self, *args):
            if failure_stage == "read_previous":
                raise ValueError("PRIVATE HEADER")
            return dict(previous)
    async def incidents(*args):
        if failure_stage == "saved_incidents":
            raise ValueError("PRIVATE INCIDENT")
        return {"advertising": {} if failure_stage == "combine_sources" else candidate()}
    async def read(*args):
        if failure_stage == "read_source":
            raise AttributeError("PRIVATE ATTRIBUTE")
        return candidate()
    async def publish(*args, **kwargs):
        publications.append("attempt")
        raise ValueError("PRIVATE PUBLICATION")
    monkeypatch.setattr(worker, "collect_saved_source_issues", incidents)
    monkeypatch.setattr(worker, "_read_category", read)
    import operational_monitor_partial_candidate_bridge as bridge
    monkeypatch.setattr(bridge, "publish_partial_candidates", publish)
    result = asyncio.run(worker.run_saved_monitor_cycle(
        {worker.HEADERS: Header()}, owner_id="fixture-owner", bound_owner_id="fixture-owner",
        categories=("advertising",), observed_at="2026-12-18T01:00:00Z"))
    row = result["categories"][0]
    assert row["status"] == "source_unavailable"
    assert row["certified_count"] is None
    assert row["diagnostic"]["stage"] == failure_stage
    assert row["diagnostic"]["schema"] == DIAGNOSTIC_SCHEMA
    assert "PRIVATE" not in repr(result)
    assert previous["generation"] == "a" * 64
    assert publications == (["attempt"] if failure_stage == "publish_partial" else [])
    assert result["financial_posting_performed"] is False


def candidate():
    return {"category": "advertising", "coverage": "partial", "count": None,
            "observed_count": 0, "findings": [], "source_reads_performed": True,
            "financial_posting_performed": False}


def test_worker_control_persists_only_validated_failure_diagnostic():
    updates = []
    class Control:
        async def update_one(self, query, update):
            updates.append(update)
            return SimpleNamespace(matched_count=1)
    diagnostic = failure_diagnostic(AttributeError("PRIVATE"), "read_source")
    outcome = {"status": "cycle_completed", "source_reads_performed": True,
               "categories": [
                   {"category": "advertising", "status": "source_unavailable",
                    "diagnostic": diagnostic, "private_payload": "SECRET"},
                   {"category": "orders", "status": "published_partial",
                    "diagnostic": {"message": "SECRET"}},
               ]}
    assert asyncio.run(service._finish({service.STATE: Control()}, "fixture-owner", "token", outcome))
    stored = updates[0][0]["$set"]
    assert stored["diagnostic_schema"] == DIAGNOSTIC_SCHEMA
    assert stored["categories"] == [
        {"category": "advertising", "status": "source_unavailable", "diagnostic": diagnostic},
        {"category": "orders", "status": "published_partial"},
    ]
    assert "PRIVATE" not in repr(updates) and "SECRET" not in repr(updates)
