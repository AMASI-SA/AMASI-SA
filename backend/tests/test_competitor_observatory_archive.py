from copy import deepcopy
import asyncio

import pytest
from mongomock_motor import AsyncMongoMockClient

from competitor_observatory.archive import fingerprint, preview_compatibility
from competitor_observatory.service import RUNS, SNAPSHOTS, SOURCES, ObservatoryError
from tests.test_competitor_observatory_service import NOW, capture, complete, products, setup


def archive(source):
    return {"schema_version": 1, "snapshots": [{
        "source_id": source["id"], "definition_key": source["definition_key"], "sort": "best_selling",
        "captured_at": "2026-12-28T15:00:00+03:00", "slot": "2026-12-28T15:00:00+03:00",
        "products": products(), "complete": True, "sort_verified": True, "evidence": {"exhausted": True},
    }]}


@pytest.mark.asyncio
async def test_compatibility_preview_precedes_import_and_never_writes_snapshots():
    db = AsyncMongoMockClient().db
    service, _, source = await setup(db)
    payload = archive(source)
    with pytest.raises(ObservatoryError, match="matching_archive_preview_required"):
        await service.import_archive("owner-one", payload, confirmed_preview_id="never-previewed")
    result = await service.preview_archive("owner-one", payload)
    assert result["compatible"] is True and result["snapshot_count"] == 1
    assert result["preview_token"] == result["preview_id"]
    assert "snapshots" not in result
    assert await db[SNAPSHOTS].count_documents({}) == 0 and await db[RUNS].count_documents({}) == 0


@pytest.mark.asyncio
async def test_confirmed_server_side_preview_import_and_duplicate_replay():
    db = AsyncMongoMockClient().db
    service, _, source = await setup(db)
    payload = archive(source)
    preview = await service.preview_archive("owner-one", payload)
    result = await service.import_archive("owner-one", {"preview_token": preview["preview_token"]}, preview["preview_token"])
    assert result["imported_count"] == 1
    repeated = await service.import_archive("owner-one", {"preview_token": preview["preview_token"]}, preview["preview_token"])
    assert repeated["imported_count"] == 0 and repeated["duplicate_count"] == 1
    assert await db[SNAPSHOTS].count_documents({}) == 1 and await db[RUNS].count_documents({}) == 1
    assert len((await db[SOURCES].find_one({"id": source["id"]}))["accepted_snapshots"]) == 1
    assert (await service.report("owner-one", source["id"]))["total"] == 3


@pytest.mark.asyncio
async def test_tamper_tenant_and_definition_rechecks_fail_closed():
    db = AsyncMongoMockClient().db
    service, _, source = await setup(db)
    payload = archive(source)
    preview = await service.preview_archive("owner-one", payload)
    tampered = deepcopy(payload)
    tampered["snapshots"][0]["products"][0]["rank"] = 100
    with pytest.raises(ObservatoryError, match="matching_archive_preview_required"):
        await service.import_archive("owner-one", tampered, preview["preview_id"])
    with pytest.raises(ObservatoryError, match="matching_archive_preview_required"):
        await service.import_archive("owner-two", {"preview_token": preview["preview_id"]}, preview["preview_id"])
    await service.save_source("owner-one", {"url": "https://shop.test/category/replaced"}, source["id"])
    with pytest.raises(ObservatoryError, match="archive_no_longer_compatible"):
        await service.import_archive("owner-one", payload, preview["preview_id"])
    assert await db[SNAPSHOTS].count_documents({}) == 0


@pytest.mark.parametrize("mutation,code", [
    (lambda p: p.update(schema_version=0), "unsupported_archive_schema"),
    (lambda p: p["snapshots"][0].update(sort="price"), "archive_sort_mismatch"),
    (lambda p: p["snapshots"][0].update(definition_key="other"), "archive_source_definition_mismatch"),
    (lambda p: p["snapshots"][0].update(source_id="other-owner-source"), "source_not_in_account"),
    (lambda p: p["snapshots"][0].update(complete=False), "archive_unqualified_snapshot"),
    (lambda p: p["snapshots"][0].update(evidence={}), "archive_missing_exhaustion_proof"),
    (lambda p: p["snapshots"][0].update(captured_at="2026-12-30T15:00:00"), "archive_invalid_timestamp"),
])
def test_incompatible_old_archive_explicitly_explains_why(mutation, code):
    source = {"id": "synthetic", "definition_key": "definition", "sort": "best_selling"}
    payload = archive(source)
    mutation(payload)
    result = preview_compatibility(payload, {source["id"]: source})
    assert result["compatible"] is False
    assert code in str(result["issues"])


def test_duplicate_archive_entries_do_not_create_duplicate_observations():
    source = {"id": "synthetic", "definition_key": "definition", "sort": "best_selling"}
    payload = archive(source)
    payload["snapshots"].append(deepcopy(payload["snapshots"][0]))
    result = preview_compatibility(payload, {source["id"]: source})
    assert result["compatible"] is True and result["snapshot_count"] == 1 and result["duplicate_count"] == 1


@pytest.mark.asyncio
async def test_orphaned_import_snapshot_can_resume_after_process_death():
    db = AsyncMongoMockClient().db
    service, _, source = await setup(db)
    payload = archive(source)
    preview = await service.preview_archive("owner-one", payload)
    result = await service.import_archive("owner-one", payload, preview["preview_id"])
    assert result["imported_count"] == 1
    stored = await db[SOURCES].find_one({"id": source["id"]})
    run_id = next(iter(stored["accepted_snapshots"]))
    content_key = next(iter(stored["accepted_contents"]))
    await db[SOURCES].update_one({"id": source["id"]}, {"$unset": {
        "accepted_snapshots." + run_id: "", "accepted_contents." + content_key: ""}})
    await db[RUNS].delete_one({"id": run_id})
    resumed = await service.import_archive("owner-one", payload, preview["preview_id"])
    assert resumed["imported_count"] == 1 and await db[SNAPSHOTS].count_documents({}) == 1


def test_fingerprint_rejects_nonfinite_or_oversized_payload():
    with pytest.raises(ValueError):
        fingerprint({"value": float("nan")})
    with pytest.raises(ValueError, match="archive_too_large"):
        fingerprint({"value": "x" * (13 * 1024 * 1024)})


@pytest.mark.asyncio
async def test_import_deduplicates_against_existing_live_snapshot():
    db = AsyncMongoMockClient().db
    service, _, source = await setup(db)
    run = await capture(service, source, day=28)
    stored = await db[SNAPSHOTS].find_one({"_id": run["snapshot_id"]})
    normalized = {key: stored.get(key) for key in (
        "source_id", "definition_key", "sort", "captured_at", "slot", "products", "complete", "sort_verified", "evidence")}
    payload = {"schema_version": 1, "snapshots": [normalized]}
    preview = await service.preview_archive("owner-one", payload)
    assert preview["compatible"] is True and preview["snapshot_count"] == 0 and preview["duplicate_count"] == 1
    result = await service.import_archive("owner-one", payload, preview["preview_id"])
    assert result["imported_count"] == 0 and await db[SNAPSHOTS].count_documents({}) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value,code", [
    ("url", "https://127.0.0.1/private", "archive_product_destination_mismatch"),
    ("url", "https://user:password@shop.test/product/one", "archive_product_destination_mismatch"),
    ("url", "https://shop.test:invalid/product/one", "archive_product_destination_mismatch"),
    ("image_url", "https://127.0.0.1/private-image", "archive_image_destination_mismatch"),
])
async def test_archive_links_stay_within_trusted_source_and_asset_hosts(field, value, code):
    db = AsyncMongoMockClient().db
    service, _, source = await setup(db)
    payload = archive(source)
    payload["snapshots"][0]["products"][0][field] = value
    preview = await service.preview_archive("owner-one", payload)
    assert preview["compatible"] is False and code in str(preview["issues"])


@pytest.mark.asyncio
@pytest.mark.parametrize("winner", ["live", "archive"])
async def test_concurrent_archive_and_live_accept_exactly_one_observation(winner):
    db = AsyncMongoMockClient().db
    service, _, source = await setup(db)
    payload = archive(source)
    payload["snapshots"][0]["captured_at"] = NOW.replace(day=28, hour=12).isoformat()
    payload["snapshots"][0]["products"] = complete()["products"]
    preview = await service.preview_archive("owner-one", payload)
    assert preview["snapshot_count"] == 1
    original = service._accept_content
    entered, release = asyncio.Event(), asyncio.Event()
    async def blocked(query, run_id, snapshot, updates=None):
        role = "live" if "lock.token" in query else "archive"
        if role != winner:
            entered.set()
            await release.wait()
        return await original(query, run_id, snapshot, updates)
    service._accept_content = blocked
    async def import_it():
        return await service.import_archive("owner-one", payload, preview["preview_id"])
    if winner == "live":
        loser = asyncio.create_task(import_it())
        await asyncio.wait_for(entered.wait(), timeout=5)
        live = await capture(service, source, day=28)
        release.set()
        imported = await loser
        assert live["duplicate_observation"] is False
        assert imported["imported_count"] == 0 and imported["duplicate_count"] == 1
    else:
        loser = asyncio.create_task(capture(service, source, day=28))
        await asyncio.wait_for(entered.wait(), timeout=5)
        imported = await import_it()
        release.set()
        live = await loser
        assert imported["imported_count"] == 1 and live["duplicate_observation"] is True
    state = await db[SOURCES].find_one({"id": source["id"]})
    assert len(state["accepted_contents"]) == 1
    assert len(set(state["accepted_snapshots"].values())) == 1
    assert len((await service.product_history("owner-one", source["id"], "p0"))["points"]) == 1
    assert (await service.report("owner-one", source["id"]))["comparison"]["baseline_only"] is True
