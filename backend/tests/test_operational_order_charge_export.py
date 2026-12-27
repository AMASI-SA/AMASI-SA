"""Real native demand publication, immutable charge pages and bounded reads."""
from copy import deepcopy
from datetime import datetime, timezone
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
    yield value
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
async def test_current_finance_missing_charge_recovers_through_fresh_native_job(h, monkeypatch):
    from operational_workspace_read_builders import make_native_summary_spec, build_projection, authorize_spec
    import sys
    if sys.platform == "win32":
        # Windows has no native cgroup sample. Supply that input only; the
        # original resource_sample refusal/threshold code remains in use.
        from resource_governor import governor, MemorySnapshot
        sample = MemorySnapshot(256 * 1024**2, 1024**3, 256 * 1024**2, {},
                                50 * 1024**2, 50 * 1024**2, 50 * 1024**2, .25)
        monkeypatch.setattr(governor, "peek", lambda: ("normal", sample))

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
