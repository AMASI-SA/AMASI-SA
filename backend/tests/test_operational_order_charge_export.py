"""Real native demand publication, immutable charge pages and bounded reads."""
from copy import deepcopy
from datetime import datetime, timezone
import asyncio
import json
import time
import uuid

from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorCollection
import pytest
import pytest_asyncio

from tests.test_google_ads_management import mongo_uri
from tests.test_mezan_mcp_ads_order_cost_evidence import native_state, current_order
from tests.test_dashboard_operational_statement_fees import OWNER
import demand_read_jobs as jobs
import demand_read_store as store
import operational_finance_native_export as finance_export
import operational_finance_read_model as finance_model
import operational_order_charge_export as export
from operational_financial_position import build_financial_position
from operational_financial_position_state import read_financial_position_state
from operational_financial_activity_runtime import prepare_in_thread
from mezan_mcp import ads_order_cost_evidence as evidence, finance_read
from mezan_mcp.ads_decision_sources import DecisionDatabase

RELEASE = {"release_id": "rg5-" + "a" * 64, "source_git_sha": "b" * 40}


def spec(state):
    return {"schema": 1, "family": "operational_report", "owner_id": OWNER, "actor_id": OWNER,
        "client_kind": "web", "permission_fingerprint": "synthetic-native-owner", "projection_version": "workspace-v2", "cache_seconds": 300,
        "source_revision": {"revision": state["revision"], "status": "active", "started_at": state["started_at"], "as_of": state["engine"]["as_of"]},
        "request": {"path": "/api/operational-balances/workspace/report", "method": "GET", "query": {"view": "summary"}},
        "filters": {"view": "summary"}, "currency": None, "resource": None, "period": {"date_from": None, "date_to": None}}


def pure_capture(state=None):
    state = native_state() if state is None else state
    value = {**spec(state), "owner_id": state["owner_id"], "actor_id": state["owner_id"]}
    source = value["source_revision"]
    return export.capture_source(state, {"status": "active", "as_of": source["as_of"], "started_at": source["started_at"]},
        owner=state["owner_id"], source=source, release=RELEASE, generation="c" * 32,
        started_at=datetime(2026, 12, 26, tzinfo=timezone.utc), job_id=store.projection_key(value))


class CacheBudget(evidence._Budget):
    """Native budget test seam for the three explicitly proposed cache reads.

Root owns adding this identical namespace admission to the production adapter;
all bytes, preflights, sessions and current-parent bounds stay native here.
"""
    def guard(self, collection, query):
        if collection in {export.MODELS, export.PAGES, finance_model.COLLECTION}:
            if (not isinstance(query, dict) or query.get("owner_id") != self.owner
                    or collection != export.PAGES and query.get("_id") != self.owner):
                raise evidence.EvidenceGap("native_cost_tenant_scope_denied")
            self.reads += 1
            if self.reads > evidence.MAX_READS:
                raise evidence.EvidenceGap("native_cost_read_capacity")
        else:
            super().guard(collection, query)


class Harness(tuple):
    pass


async def execute_bootstrap(db, *, builder, authorize, monkeypatch, mode="isolated", failure_calls=None):
    if mode == "automatic":
        return await jobs.execute_once(db, builder=builder, authorize=authorize)
    async def optional_publisher(data, capture, *, principal):
        if mode == "automatic_failure":
            failure_calls.append(True)
            job = await data[store.JOBS].find_one({"_id": capture.job_id})
            ready = await data[finance_model.COLLECTION].find_one({"_id": capture.owner})
            assert job["status"] == "ready" and ready["native_report_generation"] == capture.generation
            raise RuntimeError("synthetic optional charge export failure")
        return "isolated_charge_publisher_suppressed"
    # Isolate publisher/race tests from the newly automatic bridge. Native job
    # publication and canonical finance export remain completely real.
    with monkeypatch.context() as bootstrap:
        bootstrap.setattr(export, "publish_capture", optional_publisher)
        return await jobs.execute_once(db, builder=builder, authorize=authorize)


@pytest_asyncio.fixture
async def h(mongo_uri, monkeypatch, request):
    mode = getattr(request, "param", "isolated")
    monkeypatch.setenv("MEZAN_MCP_FINANCE_READ_ENABLED", "true")
    monkeypatch.setenv("MEZAN_FINANCE_READ_MODEL_ENABLED", "true")
    monkeypatch.setenv("MEZAN_MCP_OAUTH_ISSUER", "https://charge-export.example.test/")
    monkeypatch.setenv("MEZAN_MCP_FINANCE_OWNER_BINDING", json.dumps({"schema_version": 1,
        "issuer": "https://charge-export.example.test/", "subject": "charge-subject", "tenant_id": OWNER, "actor_id": OWNER, "enabled": True}))
    monkeypatch.setattr(finance_read, "release_identity", lambda: dict(RELEASE))
    client = AsyncIOMotorClient(mongo_uri, serverSelectionTimeoutMS=1000)
    name = "order_charge_export_test_" + uuid.uuid4().hex
    db = client[name]
    state = native_state()
    await db.users.insert_one({"id": OWNER, "role": "owner"})
    await db[finance_read.STATES].insert_one(deepcopy(state))
    before_source = await db[finance_read.STATES].find_one({"_id": OWNER})
    captures = []
    failure_calls = []
    async def canonical_builder(data, value, checkpoint):
        await checkpoint()
        loaded = await read_financial_position_state(data, OWNER)
        report = await prepare_in_thread(build_financial_position, loaded, view="summary")
        native = finance_export._CAPTURE.get()
        charge_capture = (export.capture_source(loaded, report, owner=native.owner, source=native.source, release=native.release,
            generation=native.generation, started_at=native.started_at, job_id=store.projection_key(value))
            if mode == "isolated" else native.order_charges)
        captures.append((charge_capture, native.principal))
        return {"header": report, "rows": None}
    async def authorized(data, value):
        principal = finance_model.configured_identity()
        return await finance_read.authorize(data, principal, deadline=time.monotonic() + 3) == OWNER
    await store.demand(db, spec(state), "native_charge_consumer")
    assert await execute_bootstrap(db, builder=canonical_builder, authorize=authorized, monkeypatch=monkeypatch,
        mode=mode, failure_calls=failure_calls)
    capture, principal = captures[0]
    assert capture is not None
    ready = await db[finance_model.COLLECTION].find_one({"_id": OWNER})
    assert ready["native_report_generation"] == capture.generation
    value = Harness((db, capture, principal))
    value.before_source, value.failure_calls = before_source, failure_calls
    try:
        yield value
    finally:
        await client.drop_database(name)
        client.close()


async def publish(h):
    db, capture, principal = h
    return await export.publish_capture(db, capture, principal=principal)


async def read(h, ids=("one",), *, release=None, parent=None):
    db, capture, _ = h
    budget = CacheBudget(db, OWNER, None, time.monotonic() + 8, shared_budget=parent)
    result = await export.read_selected(budget, OWNER, list(ids), source=capture.source, release=release or RELEASE)
    return result, budget


def test_pure_export_reuses_native_full_payment_and_frozen_shipping_without_mutation():
    capture = pure_capture()
    before = deepcopy(capture.state)
    first = export.build_capture(capture)
    again = export.build_capture(capture)
    assert first == again and capture.state == before
    row = first.pages[0]["payload"]
    assert row["payment_entry"]["fee_net"] == "7.00" and row["payment_entry"]["fee_vat"] == "1.05"
    assert row["payment_entry"]["capture_references"] == ["receipt"]
    assert row["shipping_facts"]["shipping:one"]["component_mode"] is False
    assert first.manifest["total_bytes"] < export.MAX_PAGE_BYTES


def test_large_loaded_state_is_projected_without_encoding_or_copying_unrelated_archive():
    state = native_state()
    state["engine"]["facts"]["large-unrelated-audit"] = {"notes": "x" * (28 * 1024 * 1024)}
    original = state["engine"]["facts"]["large-unrelated-audit"]
    capture = pure_capture(state)
    result = export.build_capture(capture)
    assert result.manifest["page_count"] == 1 and result.manifest["total_bytes"] < 8000
    assert state["engine"]["facts"]["large-unrelated-audit"] is original
    assert "large-unrelated-audit" not in repr(result.pages)


def test_source_report_owner_and_post_build_revision_conflicts_are_unavailable(monkeypatch):
    capture = pure_capture()
    capture.state["owner_id"] = "other-owner"
    with pytest.raises(export.ExportUnavailable, match="source_changed"):
        export.build_capture(capture)
    capture = pure_capture()
    import dashboard_operational_statement_fees as fees
    native = fees.build_operational_statement_fee_index
    def changed(*args, **kwargs):
        result = native(*args, **kwargs)
        capture.state["revision"] += 1
        return result
    monkeypatch.setattr(fees, "build_operational_statement_fee_index", changed)
    with pytest.raises(export.ExportUnavailable, match="source_changed"):
        export.build_capture(capture)


def test_oversize_row_is_explicitly_unavailable_without_partial_reference_proof(monkeypatch):
    monkeypatch.setattr(export, "MAX_PAYLOAD_BYTES", 1)
    result = export.build_capture(pure_capture())
    payload = result.pages[0]["payload"]
    assert payload["unavailable"] == "native_charge_export_order_capacity" and "payment_entry" not in payload
    assert result.manifest["unavailable_rows"] == {"native_charge_export_order_capacity": 1}


def test_odd_merkle_paths_and_missing_or_false_shipping_component_flags_are_preserved():
    state = native_state()
    original = deepcopy(state["engine"]["provider_fee_inputs"]["orders"]["one"])
    for index in range(4):
        oid = f"extra-{index}"
        state["engine"]["provider_fee_inputs"]["orders"][oid] = {**original, "order_number": "number-" + str(index)}
    built = export.build_capture(pure_capture(state))
    assert len(built.pages) == 5
    for page in built.pages:
        assert export._verify_page(page, built.manifest, OWNER, page["order_id"]) == page["payload"]
    frozen = state["engine"]["facts"]["shipping:one"]
    frozen["component_mode"] = True
    state["engine"]["facts"]["shipping:one:base_shipping"] = {"cost": "12.00", "currency": "SAR"}
    state["engine"]["obligations"]["shipping:one:base_shipping"] = deepcopy(state["engine"]["obligations"]["shipping:one"])
    rebuilt = export.build_capture(pure_capture(state))
    payload = next(page["payload"] for page in rebuilt.pages if page["order_id"] == "one")
    fragment = export.mini_state(payload, OWNER, rebuilt.manifest["source"])
    shipping = evidence._frozen_shipping(fragment, current_order(), "one")
    assert shipping["amount_sar"] is None and shipping["known_subtotal_sar"] == "12.00" and shipping["complete"] is False


@pytest.mark.parametrize("shares,wallet,expected", [
    ([("salla", "100.00", "3.45")], None, "3.45"),
    ([("salla", "60.00", "2.00")], "40.00", "2.00"),
    ([("salla", "50.00", "2.00"), ("tabby", "30.00", "3.00")], "20.00", "5.00"),
])
def test_full_native_statement_and_wallet_proof_survives_cache_without_trimming(shares, wallet, expected):
    from tests.test_mezan_mcp_ads_order_cost_evidence import _native_statement_case
    source, order = _native_statement_case(shares, wallet)
    built = export.build_capture(pure_capture(source))
    oid = evidence._identity(order)
    payload = next(page["payload"] for page in built.pages if page["order_id"] == oid)
    entry = payload["payment_entry"]
    assert entry["payment_coverage_complete"] is True and len(entry["components"]) == len(shares)
    fragment = export.mini_state(payload, source["owner_id"], built.manifest["source"])
    payment = evidence._payment(order, entry, fragment, oid, owner=source["owner_id"], as_of=source["engine"]["as_of"])
    assert payment["complete"] is True and payment["amount_sar"] == expected


def test_real_partial_statement_keeps_false_coverage_and_unknown_full_order_fee():
    from tests.test_mezan_mcp_ads_order_cost_evidence import _native_statement_case
    source, order = _native_statement_case([("salla", "60.00", "2.00")])
    built = export.build_capture(pure_capture(source))
    payload = next(page["payload"] for page in built.pages if page["order_id"] == evidence._identity(order))
    entry = payload["payment_entry"]
    assert entry["available"] is True and entry["payment_coverage_complete"] is False
    fragment = export.mini_state(payload, source["owner_id"], built.manifest["source"])
    payment = evidence._payment(order, entry, fragment, payload["order_id"], owner=source["owner_id"], as_of=source["engine"]["as_of"])
    assert payment["amount_sar"] is None and payment["complete"] is False


@pytest.mark.asyncio
async def test_only_post_success_native_job_publishes_and_selected_native_helpers_rebind(h):
    db, capture, _ = h
    before_source = await db[finance_read.STATES].find_one({"_id": OWNER})
    assert await publish(h) == "updated"
    assert await publish(h) == "current"
    result, budget = await read(h)
    payload = result["rows"]["one"]
    state = export.mini_state(payload, OWNER, result["source_revision"])
    order = current_order()
    assert evidence._version_gap(state, order, "one") is None
    shipping = evidence._frozen_shipping(state, order, "one")
    payment = evidence._payment(order, payload["payment_entry"], state, "one", owner=OWNER, as_of=result["source_revision"]["as_of"])
    assert shipping["complete"] and shipping["amount_sar"] == "12.00"
    assert payment["complete"] and payment["amount_sar"] == "8.05"
    assert budget.bytes < evidence.MAX_BYTES and budget.rows < evidence.MAX_ROWS
    assert await db[finance_read.STATES].find_one({"_id": OWNER}) == before_source
    assert set(await db[export.PAGES].index_information()) == {"_id_"}


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["source", "finance_generation", "job", "owner", "release"])
async def test_guard_failures_before_publication_create_no_derived_rows(h, monkeypatch, mutation):
    db, capture, _ = h
    if mutation == "source":
        await db[finance_read.STATES].update_one({"_id": OWNER}, {"$inc": {"revision": 1}})
    elif mutation == "finance_generation":
        await db[finance_model.COLLECTION].update_one({"_id": OWNER}, {"$set": {"native_report_generation": "e" * 32}})
    elif mutation == "job":
        await db[store.JOBS].update_one({"_id": capture.job_id}, {"$set": {"status": "failed"}})
    elif mutation == "owner":
        await db.users.update_one({"id": OWNER}, {"$set": {"disabled": True}})
    else:
        monkeypatch.setattr(finance_read, "release_identity", lambda: {**RELEASE, "source_git_sha": "d" * 40})
    assert await publish(h) != "updated"
    assert await db[export.PAGES].count_documents({}) == await db[export.MODELS].count_documents({}) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["source", "job", "finance_generation", "owner", "release"])
async def test_race_after_page_write_aborts_pages_and_manifest_atomically(h, monkeypatch, mutation):
    db, capture, _ = h
    native = AsyncIOMotorCollection.bulk_write
    changed = []
    async def racing(collection, *args, **kwargs):
        result = await native(collection, *args, **kwargs)
        if collection.name == export.PAGES and not changed:
            changed.append(True)
            if mutation == "source":
                await db[finance_read.STATES].update_one({"_id": OWNER}, {"$inc": {"revision": 1}})
            elif mutation == "job":
                await db[store.JOBS].update_one({"_id": capture.job_id}, {"$set": {"status": "failed"}})
            elif mutation == "finance_generation":
                await db[finance_model.COLLECTION].update_one({"_id": OWNER}, {"$set": {"native_report_generation": "e" * 32}})
            elif mutation == "owner":
                await db.users.update_one({"id": OWNER}, {"$set": {"disabled": True}})
            else:
                monkeypatch.setattr(finance_read, "release_identity", lambda: {**RELEASE, "source_git_sha": "d" * 40})
        return result
    monkeypatch.setattr(AsyncIOMotorCollection, "bulk_write", racing)
    assert await publish(h) not in {"updated", "current"}
    assert await db[export.PAGES].count_documents({}) == await db[export.MODELS].count_documents({}) == 0
    assert (await db[store.JOBS].find_one({"_id": capture.job_id}))["status"] == ("failed" if mutation == "job" else "ready")


@pytest.mark.asyncio
async def test_tampered_payload_even_with_recomputed_self_hash_fails_merkle_inclusion(h):
    db, _, _ = h
    assert await publish(h) == "updated"
    page = await db[export.PAGES].find_one({"owner_id": OWNER})
    page["payload"]["shipping_facts"]["shipping_fee:one"]["cost"] = "0.00"
    await db[export.PAGES].update_one({"_id": page["_id"]}, {"$set": {"payload": page["payload"], "content_sha256": export._hash(page["payload"])}})
    with pytest.raises(export.ExportUnavailable, match="page_invalid"):
        await read(h)


@pytest.mark.asyncio
async def test_cache_miss_source_release_and_current_order_mismatches_remain_unknown(h):
    db, capture, _ = h
    with pytest.raises(export.ExportUnavailable, match="not_current"):
        await read(h)
    assert await publish(h) == "updated"
    result, _ = await read(h, ids=("missing",))
    assert result["rows"] == {} and result["missing_order_ids"] == ["missing"]
    with pytest.raises(export.ExportUnavailable, match="not_current"):
        await read(h, release={**RELEASE, "source_git_sha": "d" * 40})
    result, _ = await read(h)
    state = export.mini_state(result["rows"]["one"], OWNER, capture.source)
    order = current_order()
    order["raw_by_source"]["salla_direct"]["updated_at"] = "2026-11-02T12:00:00+03:00"
    assert evidence._version_gap(state, order, "one") == "native_order_version_changed"


@pytest.mark.asyncio
async def test_existing_parent_and_child_read_budgets_are_charged_not_reset(h):
    db, _, _ = h
    assert await publish(h) == "updated"
    parent = DecisionDatabase(db, OWNER)
    result, budget = await read(h, parent=parent)
    assert result["rows"] and parent.bytes >= budget.bytes > 0
    before = parent.bytes
    parent.bytes = 16 * 1024 * 1024
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as captured:
        await read(h, parent=parent)
    assert captured.value.detail["code"].endswith("source_capacity") and parent.bytes >= before


@pytest.mark.asyncio
async def test_optional_cpu_or_publication_failure_never_changes_ready_native_report(h, monkeypatch):
    db, capture, _ = h
    before = await db[store.JOBS].find_one({"_id": capture.job_id})
    monkeypatch.setattr(export, "MAX_CPU_SECONDS", -1)
    assert await publish(h) == "native_charge_export_cpu_capacity"
    assert await db[store.JOBS].find_one({"_id": capture.job_id}) == before
    assert await db[export.MODELS].count_documents({}) == 0


@pytest.mark.asyncio
async def test_next_genuine_report_replaces_only_prior_owner_generation_and_old_capture_cannot_win(h, monkeypatch):
    db, old_capture, _ = h
    assert await publish(h) == "updated"
    await db[finance_read.STATES].update_one({"_id": OWNER}, {"$inc": {"revision": 1}})
    current = await db[finance_read.STATES].find_one({"_id": OWNER})
    captures = []
    async def builder(data, value, checkpoint):
        await checkpoint()
        state = await read_financial_position_state(data, OWNER)
        report = await prepare_in_thread(build_financial_position, state, view="summary")
        native = finance_export._CAPTURE.get()
        captures.append((export.capture_source(state, report, owner=native.owner, source=native.source, release=native.release,
            generation=native.generation, started_at=native.started_at, job_id=store.projection_key(value)), native.principal))
        return {"header": report, "rows": None}
    async def authorized(_data, _value):
        return True
    await store.demand(db, spec(current), "next_charge_consumer")
    assert await execute_bootstrap(db, builder=builder, authorize=authorized, monkeypatch=monkeypatch)
    new_capture, principal = captures[0]
    newer = db, new_capture, principal
    assert await publish(newer) == "updated"
    assert await db[export.PAGES].count_documents({"owner_id": OWNER, "generation": old_capture.generation}) == 0
    assert await db[export.PAGES].count_documents({"owner_id": OWNER, "generation": new_capture.generation}) == 1
    assert await publish(h) == "native_charge_export_source_changed"
    result, _ = await read(newer)
    assert result["source_revision"]["revision"] == current["revision"] and result["rows"]["one"]["payment_entry"]["fee_net"] == "7.00"


@pytest.mark.asyncio
@pytest.mark.parametrize("h", ["automatic"], indirect=True)
async def test_real_automatic_post_ready_bridge_populates_charge_cache_without_manual_capture_or_publish(h):
    db, capture, _ = h
    job = await db[store.JOBS].find_one({"_id": capture.job_id})
    ready = await db[finance_model.COLLECTION].find_one({"_id": OWNER})
    model = await db[export.MODELS].find_one({"_id": OWNER})
    assert job["status"] == "ready"
    assert ready["native_report_generation"] == model["generation"] == capture.generation
    result, budget = await read(h)
    payload = result["rows"]["one"]
    fragment = export.mini_state(payload, OWNER, result["source_revision"])
    order = current_order()
    assert evidence._version_gap(fragment, order, "one") is None
    assert evidence._frozen_shipping(fragment, order, "one")["amount_sar"] == "12.00"
    payment = evidence._payment(order, payload["payment_entry"], fragment, "one", owner=OWNER, as_of=result["source_revision"]["as_of"])
    assert payment["complete"] is True and payment["amount_sar"] == "8.05"
    assert budget.bytes < evidence.MAX_BYTES
    assert await db[finance_read.STATES].find_one({"_id": OWNER}) == h.before_source


@pytest.mark.asyncio
@pytest.mark.parametrize("h", ["automatic_failure"], indirect=True)
async def test_automatic_optional_export_failure_leaves_real_native_job_and_report_ready(h):
    db, capture, _ = h
    assert h.failure_calls == [True]
    job = await db[store.JOBS].find_one({"_id": capture.job_id})
    ready = await db[finance_model.COLLECTION].find_one({"_id": OWNER})
    assert job["status"] == "ready" and job["header"]["status"] == "active"
    assert ready["native_report_generation"] == capture.generation
    assert await db[export.MODELS].count_documents({}) == await db[export.PAGES].count_documents({}) == 0
    assert await db[finance_read.STATES].find_one({"_id": OWNER}) == h.before_source


@pytest.mark.asyncio
@pytest.mark.parametrize("h", ["automatic_failure"], indirect=True)
async def test_optional_charge_failure_has_bound_safe_read_only_status(h, monkeypatch):
    db, capture, principal = h
    assert h.failure_calls == [True]
    assert await db[export.MODELS].count_documents({"owner_id": OWNER}) == 0

    async def no_demand(*args, **kwargs):
        pytest.fail("MCP ready status must not enqueue or renew native demand")

    monkeypatch.setattr(store, "demand", no_demand)
    status = await finance_model.read_ready(db, principal, {"section": "status"})
    assert status["read_only"] is True and status["current_for_revision"] is True
    observed = status.get("native_charge_export") or {}
    assert observed.get("status") == "failed"
    assert observed["outcome"] == "native_charge_export_unavailable"
    assert observed["generation"] == capture.generation
    assert observed["job_id"] == capture.job_id
    assert observed["source_revision"] == capture.source["revision"]
    assert observed["producer_source_sha"] == RELEASE["source_git_sha"]
    assert observed["producer_release_id"] == RELEASE["release_id"]
    assert "synthetic optional charge export failure" not in json.dumps(status)
    assert await db[finance_read.STATES].find_one({"_id": OWNER}) == h.before_source


@pytest.mark.asyncio
@pytest.mark.parametrize("h", ["automatic_failure"], indirect=True)
async def test_current_finance_missing_charge_recovers_through_fresh_native_job(h, charge_memory):
    from operational_workspace_read_builders import make_native_summary_spec, build_projection, authorize_spec

    db, old_capture, principal = h
    before = await db[finance_model.COLLECTION].find_one({"_id": OWNER})
    canonical = await make_native_summary_spec(db, principal, deadline=time.monotonic() + 5)
    key = store.projection_key(canonical)
    admitted = await finance_model.maintain_native_report_demand(db)
    assert admitted is not None and admitted["status"] == "preparing"
    assert admitted["key"] == key
    still_ready = await db[finance_model.COLLECTION].find_one({"_id": OWNER})
    assert still_ready["snapshot"] == before["snapshot"]
    assert still_ready["native_report_generation"] == old_capture.generation
    assert await jobs.execute_once(db, builder=build_projection, authorize=authorize_spec)
    ready = await db[finance_model.COLLECTION].find_one({"_id": OWNER})
    manifest = await db[export.MODELS].find_one({"_id": OWNER, "owner_id": OWNER})
    job = await db[store.JOBS].find_one({"_id": key})
    assert job["status"] == "ready"
    assert ready["native_report_generation"] != old_capture.generation
    assert manifest["generation"] == ready["native_report_generation"] == job["generation"]
    assert manifest["job_id"] == key
    assert ready["native_charge_recovery"]["attempts"] == 1
    status = await finance_model.read_ready(db, principal, {"section": "status"})
    assert status["native_charge_export"]["status"] == "ready"
    assert await finance_model.maintain_native_report_demand(db) is None
    assert await db[finance_read.STATES].find_one({"_id": OWNER}) == h.before_source


@pytest.fixture
def charge_memory(monkeypatch):
    from resource_governor import governor, MemorySnapshot
    sample = MemorySnapshot(256 * 1024**2, 1024**3, 256 * 1024**2, {},
                            50 * 1024**2, 50 * 1024**2, 50 * 1024**2, .25)
    # A declared admission input is required on both local and hosted runners:
    # neither platform guarantees a finite cgroup budget. The original policy
    # and separate unavailable/pressure refusal cases remain unchanged.
    monkeypatch.setattr(governor, "peek", lambda: ("normal", sample))
    return sample


async def recovery_spec(h):
    from operational_workspace_read_builders import make_native_summary_spec
    return await make_native_summary_spec(h[0], h[2], deadline=time.monotonic() + 5)


async def run_recovery_report(db):
    from operational_workspace_read_builders import build_projection, authorize_spec
    return await jobs.execute_once(db, builder=build_projection, authorize=authorize_spec)


async def expire_recovery_window(db, key, *, cooldown=True):
    past = datetime(2000, 1, 1, tzinfo=timezone.utc)
    await db[store.JOBS].update_one({"_id": key}, {"$set": {"ready_until": past}})
    if cooldown:
        await db[finance_model.COLLECTION].update_one({"_id": OWNER}, {"$set": {
            "native_charge_recovery.next_attempt_at": past, "native_charge_recovery.claim_until": past}})


@pytest.mark.asyncio
@pytest.mark.parametrize("h", ["automatic"], indirect=True)
async def test_published_charge_stops_maintenance_without_new_demand(h, monkeypatch):
    async def forbidden(*args, **kwargs):
        pytest.fail("Matching published charge must not request another native report")
    monkeypatch.setattr(store, "demand", forbidden)
    assert await finance_model.maintain_native_report_demand(h[0]) is None
    status = await finance_model.read_ready(h[0], h[2], {"section": "status"})
    assert status["native_charge_export"]["status"] == "ready"
    assert status["native_charge_export"]["recovery_attempts"] == 0
    assert status["financial_coverage_complete"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("h", ["automatic_failure"], indirect=True)
async def test_legacy_native_generation_without_outcome_can_recover(h, charge_memory):
    db = h[0]
    await db[finance_model.COLLECTION].update_one({"_id": OWNER}, {"$unset": {"native_charge_export": ""}})
    status = await finance_model.read_ready(db, h[2], {"section": "status"})
    assert status["native_charge_export"]["status"] == "unknown"
    assert (await finance_model.maintain_native_report_demand(db))["status"] == "preparing"
    assert await run_recovery_report(db)
    model = await db[export.MODELS].find_one({"_id": OWNER})
    ready = await db[finance_model.COLLECTION].find_one({"_id": OWNER})
    assert model["generation"] == ready["native_report_generation"]
    assert ready["native_charge_recovery"]["attempts"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("h", ["automatic_failure"], indirect=True)
async def test_recovery_replicas_share_one_admission_and_native_key(h, charge_memory):
    db = h[0]
    results = await asyncio.gather(*(finance_model.maintain_native_report_demand(db) for _ in range(3)))
    keys = {result["key"] for result in results if result is not None}
    assert keys == {store.projection_key(await recovery_spec(h))}
    ready = await db[finance_model.COLLECTION].find_one({"_id": OWNER})
    assert ready["native_charge_recovery"]["attempts"] == 1
    assert await db[store.JOBS].count_documents({"_id": next(iter(keys)), "status": "queued"}) == 1
    assert await run_recovery_report(db)
    assert await finance_model.maintain_native_report_demand(db) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("h", ["automatic_failure"], indirect=True)
async def test_recovery_cooldown_and_ceiling_survive_new_generations_and_restart(h, charge_memory, monkeypatch, mongo_uri):
    db = h[0]
    generations = {(await db[finance_model.COLLECTION].find_one({"_id": OWNER}))["native_report_generation"]}
    key = store.projection_key(await recovery_spec(h))
    async def unavailable(*args, **kwargs):
        return "native_charge_export_unavailable"
    for attempt in range(1, finance_model.CHARGE_RECOVERY_MAX_ADMISSIONS + 1):
        admitted = await finance_model.maintain_native_report_demand(db)
        assert admitted and admitted["key"] == key
        with monkeypatch.context() as failure:
            failure.setattr(export, "publish_capture", unavailable)
            assert await run_recovery_report(db)
        ready = await db[finance_model.COLLECTION].find_one({"_id": OWNER})
        assert ready["native_report_generation"] not in generations
        generations.add(ready["native_report_generation"])
        assert ready["native_charge_recovery"]["attempts"] == attempt
        assert ready["native_charge_export"]["job_id"] == key
        assert ready["native_charge_export"]["generation"] == ready["native_report_generation"]
        await expire_recovery_window(db, key, cooldown=False)
        restarted = AsyncIOMotorClient(mongo_uri, serverSelectionTimeoutMS=1000)
        try:
            assert await finance_model.maintain_native_report_demand(restarted[db.name]) is None
        finally:
            restarted.close()
        await expire_recovery_window(db, key)
    assert await finance_model.maintain_native_report_demand(db) is None
    status = await finance_model.read_ready(db, h[2], {"section": "status"})
    assert status["native_charge_export"]["recovery_attempts"] == 3
    assert status["native_charge_export"]["recovery_exhausted"] is True
    assert status["current_for_revision"] is True
    assert await db[finance_read.STATES].find_one({"_id": OWNER}) == h.before_source


@pytest.mark.asyncio
@pytest.mark.parametrize("h", ["automatic_failure"], indirect=True)
@pytest.mark.parametrize("code", ["not_captured", "native_charge_export_source_capacity",
                                  "native_charge_export_fee_work_capacity",
                                  "native_charge_export_cpu_capacity", "native_charge_export_generation_conflict"])
async def test_permanent_charge_denial_does_not_loop_or_consume_admission(h, code, monkeypatch):
    db = h[0]
    await db[finance_model.COLLECTION].update_one({"_id": OWNER}, {"$set": {"native_charge_export.outcome": code}})
    async def forbidden(*args, **kwargs):
        pytest.fail("Permanent proof/capacity denial must not rebuild repeatedly")
    monkeypatch.setattr(store, "demand", forbidden)
    assert await finance_model.maintain_native_report_demand(db) is None
    status = await finance_model.read_ready(db, h[2], {"section": "status"})
    assert status["native_charge_export"]["status"] == "blocked"
    assert status["native_charge_export"]["recovery_attempts"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("h", ["automatic_failure"], indirect=True)
@pytest.mark.parametrize("decision,available,code", [("warning", True, "resource_pressure"),
    ("normal", False, "resource_budget_unavailable")])
async def test_recovery_keeps_original_resource_refusal(h, monkeypatch, charge_memory, decision, available, code):
    from resource_governor import governor, MemorySnapshot
    from fastapi import HTTPException
    sample = charge_memory if available else MemorySnapshot(None, None, None, {}, None, None, None, None)
    monkeypatch.setattr(governor, "peek", lambda: (decision, sample))
    with pytest.raises(HTTPException) as error:
        await finance_model.maintain_native_report_demand(h[0])
    assert error.value.status_code == 503 and error.value.detail["code"] == "finance_mcp_" + code
    ready = await h[0][finance_model.COLLECTION].find_one({"_id": OWNER})
    assert "native_charge_recovery" not in ready


@pytest.mark.asyncio
@pytest.mark.parametrize("h", ["automatic_failure"], indirect=True)
@pytest.mark.parametrize("change", ["owner", "revision", "release", "flags", "job"])
async def test_recovery_rechecks_authority_source_and_job_after_admission(h, charge_memory, monkeypatch, change):
    from fastapi import HTTPException
    db = h[0]
    original = store.demand
    before = await db[finance_model.COLLECTION].find_one({"_id": OWNER})
    interleaving_reached = False
    async def interleaved(data, value, consumer, **kwargs):
        nonlocal interleaving_reached
        assert kwargs == {"refresh": False, "retry": False}
        result = await original(data, value, consumer, **kwargs)
        interleaving_reached = True
        if change == "owner":
            await db.users.update_one({"id": OWNER}, {"$set": {"disabled": True}})
        elif change == "revision":
            await db[finance_read.STATES].update_one({"_id": OWNER}, {"$inc": {"revision": 1}})
        elif change == "release":
            monkeypatch.setattr(finance_read, "release_identity", lambda: {**RELEASE, "release_id": "rg5-" + "d" * 64})
        elif change == "flags":
            monkeypatch.setenv("MEZAN_FINANCE_READ_MODEL_ENABLED", "false")
        else:
            await db[store.JOBS].update_one({"_id": result["key"]}, {"$set": {"spec.actor_id": "foreign-owner"}})
        return result
    monkeypatch.setattr(store, "demand", interleaved)
    with pytest.raises(HTTPException) as error:
        await finance_model.maintain_native_report_demand(db)
    assert interleaving_reached
    assert error.value.status_code == (403 if change == "owner" else 409)
    assert error.value.detail["code"] == ("finance_mcp_owner_inactive" if change == "owner" else "finance_mcp_revision_changed")
    after = await db[finance_model.COLLECTION].find_one({"_id": OWNER})
    assert after["snapshot"] == before["snapshot"]
    assert after["native_report_generation"] == before["native_report_generation"]
    assert after["native_charge_recovery"]["status"] == "claiming"
    assert await db[export.MODELS].count_documents({}) == 0


async def actual_outcome_context(h):
    db, capture, _ = h
    value = await finance_export.begin_capture(db, spec(h.before_source), generation=capture.generation,
                                               started_at=capture.started_at)
    assert value is not None and value.job_id == capture.job_id
    return value


@pytest.mark.asyncio
@pytest.mark.parametrize("h", ["automatic_failure"], indirect=True)
@pytest.mark.parametrize("change", ["owner", "revision", "release", "flags", "job", "job_start", "job_source"])
async def test_outcome_publication_retains_original_native_context_fences(h, monkeypatch, change):
    from fastapi import HTTPException
    from datetime import timedelta
    db = h[0]
    capture = await actual_outcome_context(h)
    await db[finance_model.COLLECTION].update_one({"_id": OWNER}, {"$unset": {"native_charge_export": ""}})
    if change == "owner":
        await db.users.update_one({"id": OWNER}, {"$set": {"role": "employee"}})
    elif change == "revision":
        await db[finance_read.STATES].update_one({"_id": OWNER}, {"$inc": {"revision": 1}})
    elif change == "release":
        monkeypatch.setattr(finance_read, "release_identity", lambda: {**RELEASE, "source_git_sha": "e" * 40})
    elif change == "flags":
        monkeypatch.setenv("MEZAN_MCP_FINANCE_READ_ENABLED", "false")
    elif change == "job":
        await db[store.JOBS].update_one({"_id": capture.job_id}, {"$set": {"status": "queued"}})
    elif change == "job_start":
        await db[store.JOBS].update_one({"_id": capture.job_id}, {"$set": {"started_at": capture.started_at + timedelta(seconds=1)}})
    else:
        await db[store.JOBS].update_one({"_id": capture.job_id}, {"$set": {"spec.source_revision.as_of": "2001-01-01T00:00:00+00:00"}})
    with pytest.raises((HTTPException, export.ExportUnavailable)):
        await finance_model._record_charge_outcome(db, capture, "running", deadline=time.monotonic() + 8)
    ready = await db[finance_model.COLLECTION].find_one({"_id": OWNER})
    assert "native_charge_export" not in ready
    assert ready["native_report_generation"] == capture.generation


@pytest.mark.asyncio
@pytest.mark.parametrize("h", ["automatic_failure"], indirect=True)
@pytest.mark.parametrize("change", ["finance_generation", "job_generation", "job_started_at"])
async def test_outcome_CAS_cannot_overwrite_a_new_financial_generation_or_job(h, monkeypatch, change):
    from datetime import timedelta
    db = h[0]
    capture = await actual_outcome_context(h)
    await db[finance_model.COLLECTION].update_one({"_id": OWNER}, {"$unset": {"native_charge_export": ""}})
    original = export.guard_completed_native_report
    raced = False
    async def guard(data, value, principal, *, session=None):
        nonlocal raced
        await original(data, value, principal, session=session)
        if session is not None and not raced:
            raced = True
            if change == "finance_generation":
                await db[finance_model.COLLECTION].update_one({"_id": OWNER}, {"$set": {"native_report_generation": "f" * 32}})
            else:
                field, replacement = (("generation", "f" * 32) if change == "job_generation" else
                    ("started_at", capture.started_at + timedelta(seconds=1)))
                await db[store.JOBS].update_one({"_id": capture.job_id}, {"$set": {field: replacement}})
    monkeypatch.setattr(export, "guard_completed_native_report", guard)
    with pytest.raises(export.ExportUnavailable):
        await finance_model._record_charge_outcome(db, capture, "running", deadline=time.monotonic() + 8)
    ready = await db[finance_model.COLLECTION].find_one({"_id": OWNER})
    assert raced and ready["native_report_generation"] == ("f" * 32 if change == "finance_generation" else capture.generation)
    assert "native_charge_export" not in ready


@pytest.mark.asyncio
@pytest.mark.parametrize("h", ["automatic"], indirect=True)
async def test_duplicate_outcome_start_cannot_downgrade_success(h):
    db = h[0]
    capture = await actual_outcome_context(h)
    before = await db[finance_model.COLLECTION].find_one({"_id": OWNER})
    assert await finance_model._record_charge_outcome(db, capture, "running", deadline=time.monotonic() + 8) is False
    after = await db[finance_model.COLLECTION].find_one({"_id": OWNER})
    assert after["native_charge_export"] == before["native_charge_export"]


@pytest.mark.asyncio
@pytest.mark.parametrize("h", ["automatic_failure"], indirect=True)
async def test_null_charge_capture_is_blocked_metadata_not_zero_cost(h):
    db = h[0]
    capture = await actual_outcome_context(h)
    assert capture.order_charges is None
    await db[finance_model.COLLECTION].update_one({"_id": OWNER}, {"$unset": {"native_charge_export": ""}})
    await finance_model.publish_native_charge_outcome(db, capture, deadline=time.monotonic() + 8)
    status = await finance_model.read_ready(db, h[2], {"section": "status"})
    assert status["current_for_revision"] is True
    assert status["native_charge_export"]["status"] == "blocked"
    assert status["native_charge_export"]["outcome"] == "not_captured"
    assert status["financial_coverage_complete"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("h", ["automatic_failure"], indirect=True)
@pytest.mark.parametrize("bad", [None, [], {"schema": "bad", "outcome": "secret@example.test"},
    {"schema": finance_model.CHARGE_OUTCOME_SCHEMA, "outcome": []}])
async def test_malformed_optional_metadata_does_not_break_read_only_balances(h, monkeypatch, bad):
    db = h[0]
    await db[finance_model.COLLECTION].update_one({"_id": OWNER}, {"$set": {
        "native_charge_export": bad, "native_charge_recovery": None}})
    async def forbidden(*args, **kwargs):
        pytest.fail("Malformed status metadata must never enqueue or renew")
    monkeypatch.setattr(store, "demand", forbidden)
    status = await finance_model.read_ready(db, h[2], {"section": "status"})
    assert status["current_for_revision"] and status["native_report_generation"] == h[1].generation
    assert status["native_charge_export"]["status"] == "unknown"
    assert status["native_charge_export"]["recovery_attempts"] is None
    assert "secret@example.test" not in json.dumps(status)


@pytest.mark.asyncio
@pytest.mark.parametrize("h", ["automatic_failure"], indirect=True)
async def test_null_recovery_control_cannot_reset_admission_budget(h, charge_memory, monkeypatch):
    await h[0][finance_model.COLLECTION].update_one({"_id": OWNER}, {"$set": {"native_charge_recovery": None}})
    async def forbidden(*args, **kwargs):
        pytest.fail("Corrupt/null recovery control must not be treated as a fresh budget")
    monkeypatch.setattr(store, "demand", forbidden)
    assert await finance_model.maintain_native_report_demand(h[0]) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("h", ["automatic_failure"], indirect=True)
async def test_original_terminal_native_failure_is_not_force_requeued(h, charge_memory, monkeypatch):
    db = h[0]
    admitted = await finance_model.maintain_native_report_demand(db)
    await db[store.JOBS].update_one({"_id": admitted["key"]}, {"$set": {"status": "failed", "error_code": "read_preparation_failed"}})
    async def forbidden(*args, **kwargs):
        pytest.fail("Native terminal retry ceiling must not be reset")
    monkeypatch.setattr(store, "demand", forbidden)
    assert await finance_model.maintain_native_report_demand(db) is None
    ready = await db[finance_model.COLLECTION].find_one({"_id": OWNER})
    assert ready["native_charge_recovery"]["attempts"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("h", ["automatic_failure"], indirect=True)
async def test_charge_timeout_retains_ready_finance_and_expiring_safe_outcome(h, charge_memory, monkeypatch):
    db = h[0]
    value = await recovery_spec(h)
    await store.demand(db, value, "native_timeout_consumer")
    entered, closed = asyncio.Event(), asyncio.Event()
    async def blocked(*args, **kwargs):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            closed.set()
    with monkeypatch.context() as timeout:
        timeout.setattr(export, "publish_capture", blocked)
        assert await run_recovery_report(db)
    assert entered.is_set() and closed.is_set()
    ready = await db[finance_model.COLLECTION].find_one({"_id": OWNER})
    job = await db[store.JOBS].find_one({"_id": store.projection_key(value)})
    assert job["status"] == "ready" and ready["native_charge_export"]["outcome"] == "running"
    await db[finance_model.COLLECTION].update_one({"_id": OWNER}, {"$set": {
        "native_charge_export.until": datetime(2000, 1, 1, tzinfo=timezone.utc)}})
    before_read = await db[finance_model.COLLECTION].find_one({"_id": OWNER})
    status = await finance_model.read_ready(db, h[2], {"section": "status"})
    assert status["current_for_revision"] and status["native_charge_export"]["outcome"] == "native_charge_export_timeout"
    assert await db[finance_model.COLLECTION].find_one({"_id": OWNER}) == before_read
    assert await db[finance_read.STATES].find_one({"_id": OWNER}) == h.before_source


@pytest.mark.asyncio
@pytest.mark.parametrize("h", ["automatic_failure"], indirect=True)
@pytest.mark.parametrize("until", [None, "2099-01-01T00:00:00+00:00", [], {}])
async def test_running_phase_requires_native_expiry_and_cannot_block_recovery(h, charge_memory, until):
    db = h[0]
    await db[finance_model.COLLECTION].update_one({"_id": OWNER}, {"$set": {
        "native_charge_export.outcome": "running", "native_charge_export.until": until}})
    before = await db[finance_model.COLLECTION].find_one({"_id": OWNER})
    status = await finance_model.read_ready(db, h[2], {"section": "status"})
    assert status["native_charge_export"]["status"] == "unknown"
    assert status["native_charge_export"]["outcome"] is None
    assert await db[finance_model.COLLECTION].find_one({"_id": OWNER}) == before
    assert (await finance_model.maintain_native_report_demand(db))["status"] == "preparing"


@pytest.mark.asyncio
@pytest.mark.parametrize("h", ["automatic_failure"], indirect=True)
@pytest.mark.parametrize("phase", ["running", "native_charge_export_unavailable"])
async def test_outcome_guard_time_cannot_add_a_post_deadline_write(h, monkeypatch, phase):
    db = h[0]
    capture = await actual_outcome_context(h)
    if phase == "running":
        await db[finance_model.COLLECTION].update_one({"_id": OWNER}, {"$unset": {"native_charge_export": ""}})
    else:
        await db[finance_model.COLLECTION].update_one({"_id": OWNER}, {"$set": {"native_charge_export.outcome": "running"}})
    before = await db[finance_model.COLLECTION].find_one({"_id": OWNER})
    original = export.guard_completed_native_report
    async def slow_guard(data, value, principal, *, session=None):
        await original(data, value, principal, session=session)
        await asyncio.sleep(.05)
    monkeypatch.setattr(export, "guard_completed_native_report", slow_guard)
    assert await finance_model._record_charge_outcome(db, capture, phase, deadline=time.monotonic() + .01) is False
    assert await db[finance_model.COLLECTION].find_one({"_id": OWNER}) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("h", ["automatic_failure"], indirect=True)
async def test_last_admitted_job_still_renews_without_replenishing_ceiling(h, charge_memory):
    db = h[0]
    first = await finance_model.maintain_native_report_demand(db)
    await db[finance_model.COLLECTION].update_one({"_id": OWNER}, {"$set": {
        "native_charge_recovery.attempts": finance_model.CHARGE_RECOVERY_MAX_ADMISSIONS}})
    before = await db[finance_model.COLLECTION].find_one({"_id": OWNER})
    renewed = await finance_model.maintain_native_report_demand(db)
    assert renewed["status"] == "preparing" and renewed["key"] == first["key"]
    after = await db[finance_model.COLLECTION].find_one({"_id": OWNER})
    assert after["native_charge_recovery"] == before["native_charge_recovery"]
    assert await run_recovery_report(db)
    ready = await db[finance_model.COLLECTION].find_one({"_id": OWNER})
    assert ready["native_charge_recovery"]["attempts"] == finance_model.CHARGE_RECOVERY_MAX_ADMISSIONS
    assert ready["native_charge_export"]["outcome"] == "updated"


@pytest.mark.asyncio
@pytest.mark.parametrize("h", ["automatic_failure"], indirect=True)
async def test_same_native_key_keeps_ready_cache_until_original_expiry_before_recovery(h, charge_memory, monkeypatch):
    db = h[0]
    value = await recovery_spec(h)
    key = store.projection_key(value)
    # An ordinary owner UI demand uses this exact key; it consumes no recovery
    # admission and keeps the canonical cache lifetime even if charge fails.
    await store.demand(db, value, "native_original_UI_consumer")
    async def unavailable(*args, **kwargs):
        return "native_charge_export_unavailable"
    with monkeypatch.context() as failed:
        failed.setattr(export, "publish_capture", unavailable)
        assert await run_recovery_report(db)
    before = await db[finance_model.COLLECTION].find_one({"_id": OWNER})
    assert before["native_charge_export"]["job_id"] == key
    with monkeypatch.context() as cached:
        async def forbidden(*args, **kwargs):
            pytest.fail("A ready canonical report must not be force-refreshed for charge recovery")
        cached.setattr(store, "demand", forbidden)
        assert await finance_model.maintain_native_report_demand(db) is None
    assert await db[finance_model.COLLECTION].find_one({"_id": OWNER}) == before
    await expire_recovery_window(db, key, cooldown=False)
    admitted = await finance_model.maintain_native_report_demand(db)
    assert admitted["key"] == key and admitted["status"] == "preparing"
    assert await run_recovery_report(db)
    ready = await db[finance_model.COLLECTION].find_one({"_id": OWNER})
    assert ready["native_report_generation"] != before["native_report_generation"]
    assert ready["native_charge_recovery"]["attempts"] == 1
    assert ready["native_charge_export"]["outcome"] == "updated"



def _three_paid_fee_order_state():
    from tests.test_dashboard_operational_statement_fees import paid_state, accepted_event
    from operational_provider_statement_fees import freeze_statement_fee_events
    state = native_state()
    engine = state["engine"]
    for index in (2, 3):
        oid, number, reference = f"extra-{index}", f"number-{index}", f"receipt-{index}"
        piece, order = paid_state()
        order["order_number"] = number
        order["payment"]["captures"][0]["id"] = reference
        engine["provider_fee_inputs"]["orders"][oid] = order
        fact = deepcopy(piece["engine"]["facts"]["capture:receipt"])
        fact["order_id"] = oid
        engine["facts"]["capture:" + reference] = fact
        claim = deepcopy(piece["engine"]["obligations"]["provider:one"])
        claim["id"] = "provider:" + oid
        engine["obligations"][claim["id"]] = claim
        engine["order_versions"][oid] = engine["order_versions"]["one"]
        event = accepted_event(state, key=f"sale-{index}", cover="capture:" + reference)
        event["order_id"] = oid
        event["source"]["row_fingerprint"] = f"{index:064x}"
        state["provider_statement_reconciliation"]["events"][event["event_key"]] = event
    freeze_statement_fee_events(state)
    return state


def test_native_export_replaces_product_proxy_with_bounded_index_and_preserves_all_fee_payloads(monkeypatch):
    from dashboard_operational_statement_fees import build_operational_statement_fee_index
    state = _three_paid_fee_order_state()
    assert state["engine"]["issues"] == []
    state["engine"]["issues"].extend({"code": "inventory_cost_unknown", "order_id": f"unrelated-{index}"} for index in range(4))
    before = deepcopy(state)
    capture = pure_capture(state)
    expected = build_operational_statement_fee_index(OWNER, state, ['order-one', 'number-2', 'number-3'], accepted_as_of=capture.started_at)
    assert len(expected) == 3 and all(item['available'] is True for item in expected.values())
    monkeypatch.setattr(export, "MAX_ISSUE_WORK", 10)  # Test-only lower cap: old3*4=12, actual4+3=7.
    built = export.build_capture(capture)
    assert len(built.pages) == 3
    for page in built.pages:
        payload = page['payload']
        assert payload['payment_entry'] == expected[payload['order_number']]
        assert payload['payment_entry']['fee_total'] == '8.05'
    assert state == before and not built.manifest['unavailable_rows']


@pytest.mark.parametrize('field,value', [('movements', {}), ('customer_returns', {}), ('movements', [None] * 100001), ('customer_returns', [None] * 100001)])
def test_fee_index_keeps_original_movement_return_shape_and_event_caps(field, value):
    state = native_state()
    state[field] = value
    with pytest.raises(export.ExportUnavailable, match='^native_charge_export_fee_work_capacity$'):
        export.build_capture(pure_capture(state))


def test_fee_index_checkpoint_preserves_original_export_cpu_refusal(monkeypatch):
    import dashboard_operational_statement_fees as fees
    state = native_state()
    state['engine']['issues'] = [{'code': 'unrelated'} for _ in range(129)]
    in_helper = [False]
    native = fees.build_operational_statement_fee_index
    def observed(*args, **kwargs):
        in_helper[0] = True
        try:
            return native(*args, **kwargs)
        finally:
            in_helper[0] = False
    monkeypatch.setattr(fees, 'build_operational_statement_fee_index', observed)
    monkeypatch.setattr(export.time, 'thread_time', lambda: 2.0 if in_helper[0] else 0.0)
    with pytest.raises(export.ExportUnavailable, match='^native_charge_export_cpu_capacity$'):
        export.build_capture(pure_capture(state))
