"""Ready copy invariants using real MongoDB and the unchanged native report."""
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import json
import time
from types import SimpleNamespace

from fastapi import HTTPException
import pytest
import pytest_asyncio

from tests.test_mezan_mcp_finance_read import h, OWNER, payload, error, records
from tests.test_google_ads_management import mongo_uri
from mezan_mcp import finance_read as reads
from mezan_mcp.finance_projection import alias
from operational_balance_store import initial, mutate
import operational_finance_read_model as model

STAMP = "2026-12-03T12:00:00+03:00"
MOVEMENT = {"id": "a" * 64, "kind": "correction", "direction": "incoming", "amount": "50.00",
            "party_type": "bank", "party_id": "bank-one", "currency": "SAR", "allocations": [],
            "reference": "private@example.test", "occurred_at": STAMP, "actor_id": OWNER}


@pytest_asyncio.fixture
async def ready(h, monkeypatch):
    monkeypatch.setenv("MEZAN_FINANCE_READ_MODEL_ENABLED", "true")
    monkeypatch.setattr(model, "resource_sample", lambda: 10000000)
    state = initial(OWNER)
    state.update(revision=7, status="active", started_at=STAMP)
    state["engine"] = {"as_of": STAMP, "facts": {}, "obligations": {}, "issues": [], "audit": []}
    state["openings"] = {"bank-one": {"id": "bank-one", "party_id": "bank-one", "party_type": "bank",
                                    "name": "private bank name", "currency": "SAR", "amount": "1000.00", "direction": "for_us"}}
    await h.db[reads.STATES].replace_one({"_id": OWNER}, state)
    h.state = state
    return h


async def next_window(db):
    # Advance only the test copy's retry window, never a production lease.
    await db[model.COLLECTION].update_one({"_id": OWNER}, {"$set": {
        "retry_after": datetime(2000, 1, 1, tzinfo=timezone.utc),
        "lease_until": datetime(2000, 1, 1, tzinfo=timezone.utc)}})


@pytest.mark.asyncio
async def test_saved_copy_after_successful_commit_without_source_mutation(ready):
    h = ready
    before = await records(h.db)
    assert await model.build_once(h.db) == "updated"
    after = await records(h.db)
    assert {k: v for k, v in after.items() if k != model.COLLECTION} == before
    status = payload(await h.call("balances"))
    assert status["current_for_revision"] and status["source_revision"] == status["snapshot_revision"] == 7
    assert status["updated_at"] and status["update_state"] == "ready"
    data = payload(await h.call("balances", section="parties", expected_revision=7))
    assert data["records"][0]["actual"] == "1000.00" and "private" not in json.dumps(data)
    async def committed(state):
        state["movements"].append(deepcopy(MOVEMENT))
    await mutate(h.db, OWNER, committed)
    committed_state = await h.db[reads.STATES].find_one({"_id": OWNER})
    assert committed_state["revision"] == 8
    stale = payload(await h.call("balances"))
    assert not stale["current_for_revision"] and stale["source_revision"] == 8 and stale["snapshot_revision"] == 7
    assert error(await h.call("balances", section="parties", expected_revision=8)) == "finance_mcp_snapshot_not_current"
    assert await model.build_once(h.db) == "busy"  # coalescing window, not financial blocking
    await next_window(h.db)
    assert await model.build_once(h.db) == "updated"
    data = payload(await h.call("balances", section="parties", expected_revision=8))
    assert data["records"][0]["actual"] == "1050.00"
    assert await h.db[reads.STATES].find_one({"_id": OWNER}) == committed_state
    assert await model.build_once(h.db) == "current"
    assert await h.db[model.COLLECTION].count_documents({}) == 1


@pytest.mark.asyncio
async def test_uncommitted_or_failed_financial_operation_never_enters_copy(ready):
    h = ready
    entered, release = asyncio.Event(), asyncio.Event()
    async def failing(state):
        state["movements"].append(deepcopy(MOVEMENT))
        entered.set()
        await release.wait()
        raise ValueError("synthetic failed source transaction")
    writer = asyncio.create_task(mutate(h.db, OWNER, failing))
    await entered.wait()
    try:
        assert await model.build_once(h.db) == "updated"
        data = payload(await h.call("balances", section="parties", expected_revision=7))
        assert data["records"][0]["actual"] == "1000.00"
    finally:
        release.set()
    with pytest.raises(ValueError):
        await writer
    assert (await h.db[reads.STATES].find_one({"_id": OWNER}))["movements"] == []
    assert await model.build_once(h.db) == "current"


@pytest.mark.asyncio
async def test_mcp_never_builds_or_writes_even_when_copy_missing(ready, monkeypatch):
    h = ready
    before = await records(h.db)
    async def forbidden(*args, **kwargs):
        pytest.fail("MCP attempted derived write/build")
    monkeypatch.setattr(model, "build_once", forbidden)
    monkeypatch.setattr(model, "claim", forbidden)
    assert payload(await h.call("balances"))["update_state"] == "pending"
    assert error(await h.call("balances", section="parties", expected_revision=7)) == "finance_mcp_snapshot_not_current"
    assert await records(h.db) == before


@pytest.mark.asyncio
async def test_concurrent_replicas_build_only_one_copy(ready, monkeypatch):
    count = []
    original = model.build_snapshot
    def observed(*args):
        count.append(1)
        return original(*args)
    monkeypatch.setattr(model, "build_snapshot", observed)
    outcomes = await asyncio.gather(model.build_once(ready.db), model.build_once(ready.db))
    assert outcomes.count("updated") == 1 and set(outcomes) <= {"updated", "busy", "current"}
    assert len(count) == 1


@pytest.mark.asyncio
async def test_copy_failure_does_not_fail_or_freeze_source_writer(ready, monkeypatch):
    h = ready
    assert await model.build_once(h.db) == "updated"
    async def committed(state):
        state["movements"].append(deepcopy(MOVEMENT))
    await mutate(h.db, OWNER, committed)
    native = await h.db[reads.STATES].find_one({"_id": OWNER})
    def broken(*args):
        raise RuntimeError("private-secret must not enter status")
    monkeypatch.setattr(model, "build_snapshot", broken)
    await next_window(h.db)
    assert await model.build_once(h.db) == "failed"
    status = payload(await h.call("balances"))
    assert status["update_state"] == "failed" and not status["current_for_revision"]
    assert status["snapshot_revision"] == 7 and status["source_revision"] == 8
    assert status["last_error_code"] == "finance_mcp_snapshot_build_failed"
    assert "private" not in json.dumps(status) and status["updated_at"] and status["failed_at"]
    assert await h.db[reads.STATES].find_one({"_id": OWNER}) == native and native["status"] == "active"


@pytest.mark.asyncio
async def test_source_changes_during_build_discard_derived_result(ready, monkeypatch):
    original = reads.read_mcp_report_state
    async def changing(*args):
        state = await original(*args)
        async def committed(source):
            source["movements"].append(deepcopy(MOVEMENT))
        await mutate(ready.db, OWNER, committed)
        return state
    monkeypatch.setattr(reads, "read_mcp_report_state", changing)
    assert await model.build_once(ready.db) == "failed"
    status = payload(await ready.call("balances"))
    assert status["last_error_code"] == "finance_mcp_revision_changed" and status["snapshot_revision"] is None
    assert (await ready.db[reads.STATES].find_one({"_id": OWNER}))["revision"] == 8


@pytest.mark.asyncio
async def test_expired_copy_claim_cannot_publish_over_new_claim(ready):
    db = ready.db
    assert await model.claim(db, OWNER, 7, "old")
    await next_window(db)
    assert await model.claim(db, OWNER, 8, "new")
    result = await db[model.COLLECTION].update_one(model.live_claim(OWNER, "old"), {"$set": {"ready_revision": 7}})
    assert result.matched_count == 0
    assert (await db[model.COLLECTION].find_one({"_id": OWNER}))["build_token"] == "new"


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["resource_pressure", "resource_budget_unavailable", "cpu_budget_exceeded"])
async def test_resource_limits_defer_copy_without_hydrating_source(ready, monkeypatch, reason):
    def pressure():
        reads.fail(reason, 503)
    async def forbidden(*args):
        pytest.fail("hydration ran under resource pressure")
    import operational_balance_store
    monkeypatch.setattr(model, "resource_sample", pressure)
    monkeypatch.setattr(operational_balance_store, "logical_state", forbidden)
    before = await ready.db[reads.STATES].find_one({"_id": OWNER})
    assert await model.build_once(ready.db) == "deferred"
    status = payload(await ready.call("balances"))
    assert status["update_state"] == "deferred" and status["last_error_code"] == "finance_mcp_" + reason
    assert await ready.db[reads.STATES].find_one({"_id": OWNER}) == before


@pytest.mark.asyncio
async def test_cancelled_build_is_joined_before_budget_is_released(monkeypatch):
    entered, stopped = asyncio.Event(), asyncio.Event()
    calls = []
    def pressure():
        calls.append(1)
        return 0 if len(calls) == 1 else model.MAX_RSS_GROWTH_BYTES + 1
    async def work():
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()
    monkeypatch.setattr(model, "resource_sample", pressure)
    with pytest.raises(HTTPException, match="resource_pressure"):
        await model.limited_build(work)
    assert entered.is_set() and stopped.is_set()


@pytest.mark.asyncio
async def test_delayed_status_and_no_foreground_retry(ready):
    assert await model.claim(ready.db, OWNER, 7, "crashed-worker")
    await next_window(ready.db)
    before = await records(ready.db)
    assert payload(await ready.call("balances"))["update_state"] == "delayed"
    assert await records(ready.db) == before
    assert await model.build_once(ready.db) == "updated"


@pytest.mark.asyncio
async def test_movement_ids_and_erp_keys_stay_stable_across_revisions(ready):
    async def committed(state):
        state["movements"].append(deepcopy(MOVEMENT))
    await mutate(ready.db, OWNER, committed)
    first = payload(await ready.call("records", section="movements", expected_revision=8))["records"][0]
    assert first["source_movement_id"] == MOVEMENT["id"]
    assert first["source_reference_ref"] == alias(OWNER, MOVEMENT["reference"])
    assert "private" not in json.dumps(first)
    async def unrelated(state):
        state["audit"].append({"id": "later-audit", "action": "change"})
    await mutate(ready.db, OWNER, unrelated)
    second = payload(await ready.call("records", section="movements", expected_revision=9))["records"][0]
    assert second["erpnext_source_key"] == first["erpnext_source_key"]
    assert second["source_record_sha256"] == first["source_record_sha256"]


@pytest.mark.asyncio
async def test_corrupt_copy_cannot_expose_personal_data(ready):
    assert await model.build_once(ready.db) == "updated"
    await ready.db[model.COLLECTION].update_one({"_id": OWNER}, {"$set": {"snapshot.parties.0.email": "private@example.test"}})
    result = await ready.call("balances", section="parties", expected_revision=7)
    assert error(result) == "finance_mcp_snapshot_invalid" and "private@example" not in json.dumps(result)


def test_worker_is_opt_in_and_never_starts_inside_web(monkeypatch):
    monkeypatch.setenv("MEZAN_FINANCE_READ_MODEL_ENABLED", "true")
    monkeypatch.delenv("MEZAN_BACKGROUND_WORKER_PROCESS", raising=False)
    assert model.start(object()) is None
    monkeypatch.setenv("MEZAN_BACKGROUND_WORKER_PROCESS", "1")
    monkeypatch.setenv("MEZAN_FINANCE_READ_MODEL_ENABLED", "false")
    assert model.start(object()) is None


@pytest.mark.asyncio
async def test_ready_balance_pages_never_decode_or_recalculate_in_mcp(ready, monkeypatch):
    for i in range(61):
        ready.state["openings"][f"bank-{i}"] = {
            **ready.state["openings"]["bank-one"], "id": f"bank-{i}", "party_id": f"bank-{i}"}
    await ready.db[reads.STATES].replace_one({"_id": OWNER}, ready.state)
    assert await model.build_once(ready.db) == "updated"
    import operational_balance_store
    import operational_balance_service
    def forbidden(*args, **kwargs):
        pytest.fail("ready MCP read reached the decoder/report")
    monkeypatch.setattr(operational_balance_store, "logical_state", forbidden)
    monkeypatch.setattr(operational_balance_service, "report", forbidden)
    before = await records(ready.db)
    first = payload(await ready.call("balances", section="parties", expected_revision=7, limit=50))
    last = payload(await ready.call("balances", section="parties", expected_revision=7, limit=50, offset=50))
    assert len(first["records"]) == 50 and first["next_offset"] == 50
    assert len(last["records"]) == 12 and last["next_offset"] is None
    assert await records(ready.db) == before


@pytest.mark.parametrize("decision,available", [("warning", 512), ("blocked", 512), ("normal", 128), ("normal", None)])
def test_real_resource_admission_policy_defers_optional_copy(monkeypatch, decision, available):
    from resource_governor import governor
    sample = SimpleNamespace(max_bytes=1024 * 1024 * 1024 if available is not None else None,
                             current_bytes=(1024 - (available or 0)) * 1024 * 1024,
                             process_rss_bytes=1000)
    monkeypatch.setattr(governor, "peek", lambda: (decision, sample))
    with pytest.raises(HTTPException, match="resource_"):
        model.resource_sample()


@pytest.mark.asyncio
async def test_cpu_budget_cancels_only_derived_work(monkeypatch):
    stopped = asyncio.Event()
    async def work():
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()
    monkeypatch.setattr(model, "resource_sample", lambda: 1000)
    monkeypatch.setattr(model, "MAX_BUILD_CPU_SECONDS", -1)
    with pytest.raises(HTTPException, match="cpu_budget_exceeded"):
        await model.limited_build(work)
    assert stopped.is_set()


@pytest.mark.asyncio
async def test_report_copy_does_not_read_unneeded_audit_pages(ready, monkeypatch):
    import operational_balance_archive as archive
    state = deepcopy(ready.state)
    state["engine"]["audit"] = [{"id": str(i), "note": "x" * 2000} for i in range(24)]
    monkeypatch.setattr(archive, "PAGE_TARGET", 4096)
    stored, pages = archive.prepare(OWNER, initial(OWNER), initial(OWNER), state, 8000)
    assert archive.MARKER in stored and len(pages) > 1
    await ready.db[reads.STATES].replace_one({"_id": OWNER}, stored)
    await ready.db[reads.PAGES].insert_many(pages)
    monkeypatch.setattr(reads, "MAX_PAGES", 1)
    assert error(await ready.call()) == "finance_mcp_capacity_exceeded"
    assert await model.build_once(ready.db) == "updated"
    status = payload(await ready.call("balances"))
    assert status["snapshot_complete"] and status["revision_lag"] == 0
    assert payload(await ready.call("balances", section="parties", expected_revision=7))["records"][0]["actual"] == "1000.00"


@pytest.mark.asyncio
async def test_capacity_diagnostic_is_numeric_and_specific(ready, monkeypatch):
    monkeypatch.setattr(reads, "MAX_BYTES", 1)
    assert await model.build_once(ready.db) == "failed"
    status = payload(await ready.call("balances"))
    assert status["last_error_code"] == "finance_mcp_capacity_exceeded"
    diagnostic = status["capacity_failure"]
    assert diagnostic["reason"] == "stored_bson_bytes" and diagnostic["actual"] > diagnostic["limit"] == 1
    assert not status["snapshot_complete"]


@pytest.mark.asyncio
async def test_capacity_diagnosis_exact_current_revision_without_source_writes(ready, monkeypatch):
    before = await records(ready.db)
    monkeypatch.setattr(reads, "MAX_BYTES", 1)
    assert await model.build_once(ready.db) == "failed"
    after = await records(ready.db)
    assert {k: v for k, v in after.items() if k != model.COLLECTION} == before
    data = payload(await ready.call("balances"))
    assert data["last_error_code"] == "finance_mcp_capacity_exceeded"
    assert data["capacity_failure"]["reason"] == "stored_bson_bytes"
    assert data["capacity_failure"]["actual"] > data["capacity_failure"]["limit"] == 1
    assert data["capacity_report_roots"] == {"paged_root_bytes": 0, "paged_leaf_count": 0,
                                              "excluded_history_bytes": 0, "excluded_history_leaves": 0}
    assert await records(ready.db) == after
    await ready.db[reads.STATES].update_one({"_id": OWNER}, {"$inc": {"revision": 1}})
    stale = payload(await ready.call("balances"))
    assert stale["capacity_failure"] is None and stale["capacity_report_roots"] is None


@pytest.mark.asyncio
async def test_capacity_diagnostic_reports_excluded_history_sizes(ready, monkeypatch):
    from operational_state_pages import prepare, PAGED
    state = deepcopy(ready.state)
    state["engine"]["audit"] = [{"id": str(i), "note": "synthetic-" + "x"*3000} for i in range(30)]
    stored, pages = prepare(OWNER, initial(OWNER), initial(OWNER), state, 8000)
    root = stored[PAGED]["fields"]["engine.audit"]
    await ready.db[reads.STATES].replace_one({"_id": OWNER}, stored)
    await ready.db[reads.PAGES].insert_many(pages)
    monkeypatch.setattr(reads, "MAX_BYTES", root["size"]-1)
    with pytest.raises(HTTPException) as exc:
        async with reads.consistent_state(ready.db, ready.identity, 7):
            pytest.fail("original full read exceeded its capacity")
    assert reads.safe_capacity(exc.value.detail)["reason"] == "paged_root_bytes"
    assert reads.safe_report_roots(exc.value.detail)["excluded_history_bytes"] == root["size"]
    assert reads.safe_report_roots(exc.value.detail)["paged_root_bytes"] == 0
    assert "synthetic-" not in json.dumps(exc.value.detail)
    assert await model.build_once(ready.db) == "updated"


@pytest.mark.asyncio
async def test_corrupted_diagnostic_is_not_exported(ready, monkeypatch):
    monkeypatch.setattr(reads, "MAX_BYTES", 1)
    assert await model.build_once(ready.db) == "failed"
    await ready.db[model.COLLECTION].update_one({"_id": OWNER}, {"$set": {
        "last_capacity.reason": "private@example.test",
        "last_capacity_report_roots.private": "private-data"}})
    data = payload(await ready.call("balances"))
    assert data["capacity_failure"] is None and data["capacity_report_roots"] is None
    assert "private@" not in json.dumps(data)


@pytest.mark.asyncio
async def test_report_copy_excludes_only_native_discarded_health_roots(ready, monkeypatch):
    from operational_state_pages import prepare, PAGED
    import operational_state_pages as pages_module
    state = deepcopy(ready.state)
    state["engine"]["automatic_source_coverage"] = {"proof": "synthetic-health" * 20000}
    state["engine"]["recovery_proof_v1"] = {"proof": "synthetic-recovery" * 20000}
    expected = model.build_snapshot(state, OWNER)
    stored, pages = prepare(OWNER, initial(OWNER), initial(OWNER), state, 8000)
    fields = stored[PAGED]["fields"]
    skipped = {k for k in fields if k in reads.REPORT_UNUSED_ROOTS}
    assert skipped == reads.REPORT_UNUSED_ROOTS
    total = sum(fields[k]["size"] for k in skipped)
    await ready.db[reads.STATES].replace_one({"_id": OWNER}, stored)
    await ready.db[reads.PAGES].insert_many(pages)
    before = await records(ready.db)
    original = pages_module._read_value
    async def checked(db, owner, path, root):
        assert path not in skipped
        return await original(db, owner, path, root)
    monkeypatch.setattr(pages_module, "_read_value", checked)
    monkeypatch.setattr(reads, "MAX_BYTES", total-1)
    assert error(await ready.call()) == "finance_mcp_capacity_exceeded"
    assert await model.build_once(ready.db) == "updated"
    saved = await ready.db[model.COLLECTION].find_one({"_id": OWNER})
    assert saved["snapshot"] == expected
    after = await records(ready.db)
    assert {k:v for k,v in after.items() if k != model.COLLECTION} == before


@pytest.mark.asyncio
async def test_report_copy_never_ignores_large_required_obligations(ready, monkeypatch):
    from operational_state_pages import prepare, PAGED
    state = deepcopy(ready.state)
    state["engine"]["obligations"] = {
        "claim-"+str(i): {"id": "claim-"+str(i), "party_type": "supplier",
                         "party_id": "supplier-one", "kind": "supplier",
                         "direction": "payable", "currency": "SAR",
                         "confirmed": "1.00", "expected": "0.00",
                         "name": "synthetic-"+"x"*3000}
        for i in range(30)}
    stored, pages = prepare(OWNER, initial(OWNER), initial(OWNER), state, 8000)
    root = stored[PAGED]["fields"]["engine.obligations"]
    await ready.db[reads.STATES].replace_one({"_id": OWNER}, stored)
    await ready.db[reads.PAGES].insert_many(pages)
    monkeypatch.setattr(reads, "MAX_BYTES", root["size"]-1)
    assert await model.build_once(ready.db) == "failed"
    result = payload(await ready.call("balances"))
    assert result["capacity_failure"]["reason"] == "paged_root_bytes"
    assert result["capacity_copy_roots"]["paged_root_bytes"] == root["size"]
    assert result["capacity_copy_roots"]["obligations_bytes"] == root["size"]
    assert not result["snapshot_complete"] and result["snapshot_revision"] is None


@pytest.mark.asyncio
async def test_ready_balances_consume_matching_movement_checkpoint(ready, monkeypatch):
    from mezan_mcp import finance_evidence_model as evidence
    import operational_balance_service as service

    monkeypatch.setenv("MEZAN_FINANCE_EVIDENCE_READ_MODEL_ENABLED", "true")
    monkeypatch.setattr(evidence, "INTERVAL", 0)
    state = ready.state
    state["engine"]["obligations"]["supplier-claim"] = {
        "id": "supplier-claim", "kind": "supplier", "party_type": "supplier",
        "party_id": "supplier-one", "currency": "SAR", "direction": "payable",
        "confirmed": "20.00", "expected": "0.00", "business_date": "2026-12-03",
    }
    state["movements"] = [
        {**MOVEMENT, "id": f"{i:064x}", "party_type": "supplier", "party_id": "supplier-one",
         "bank_id": "bank-one", "bank_kind": "bank", "direction": "outgoing", "kind": "payment",
         "amount": "1.00", "allocations": [{"obligation_id": "supplier-claim", "amount": "1.00"}]}
        for i in range(26)]
    await ready.db[reads.STATES].replace_one({"_id": OWNER}, state)
    expected = model.build_snapshot(state, OWNER)
    # Opening and first movement page alone cannot supply a full checkpoint.
    assert await evidence.build_once(ready.db, max_slices=2) == "progress"
    release = reads.release_identity()["release_id"]
    assert await evidence.ready_report_inputs(ready.db, OWNER, 7, release, 26, time.monotonic()+5) is None
    assert await evidence.build_once(ready.db) == "progress"
    staged = await ready.db[evidence.COLLECTION].find_one({"_id": OWNER})
    assert "ready" not in staged and staged["movement_checkpoint"]["count"] == 26
    def forbidden(*args):
        pytest.fail("repeated allocation scan after matching evidence generation")
    monkeypatch.setattr(service, "_movement_report_inputs", forbidden)
    assert await model.build_once(ready.db) == "updated"
    saved = await ready.db[model.COLLECTION].find_one({"_id": OWNER})
    assert saved["snapshot"] == expected
    release = reads.release_identity()["release_id"]
    assert await evidence.ready_report_inputs(ready.db, OWNER, 8, release, 26, time.monotonic()+5) is None
    assert await evidence.ready_report_inputs(ready.db, OWNER, 7, "rg5-"+"0"*64, 26, time.monotonic()+5) is None


@pytest.mark.asyncio
async def test_capacity_group_sizes_only_on_matching_failure(ready, monkeypatch):
    from operational_state_pages import prepare, PAGED
    state = deepcopy(ready.state)
    state["engine"]["facts"] = {"fixture": "x" * 24000}
    state["engine"]["synthetic_private_source"] = ["y" * 12000]
    stored, pages = prepare(OWNER, initial(OWNER), initial(OWNER), state, 8000)
    roots = stored[PAGED]["fields"]
    await ready.db[reads.STATES].replace_one({"_id": OWNER}, stored)
    await ready.db[reads.PAGES].insert_many(pages)
    monkeypatch.setattr(reads, "MAX_BYTES", 16000)
    assert await model.build_once(ready.db) == "failed"
    status = payload(await ready.call("balances"))
    groups = status["report_paged_bytes_by_group"]
    assert groups["facts"] == roots["engine.facts"]["size"]
    assert groups["other_report_inputs"] == roots["engine.synthetic_private_source"]["size"]
    assert sum(groups.values()) == status["capacity_report_roots"]["paged_root_bytes"]
    assert "synthetic_private_source" not in json.dumps(status)
    assert reads.safe_grouped_sizes({**groups, "owner": 0}, status["capacity_report_roots"]) is None
    assert reads.safe_grouped_sizes({**groups, "facts": True}, status["capacity_report_roots"]) is None
    await ready.db[reads.STATES].update_one({"_id": OWNER}, {"$inc": {"revision": 1}})
    assert payload(await ready.call("balances"))["report_paged_bytes_by_group"] is None
