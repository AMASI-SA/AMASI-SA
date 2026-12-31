"""Synthetic historical/timeout alert recovery through the actual service/report."""
import asyncio
from copy import deepcopy
import socket

import pytest
import pytest_asyncio
from mongomock_motor import AsyncMongoMockClient

from competitor_observatory.remote_jobs import RemoteJobs
from competitor_observatory.service import ALERTS, RUNS, SNAPSHOTS, SOURCES, ObservatoryService


OWNER = "synthetic-owner"
SOURCE_ID = "synthetic-source"
DEFINITION_A = "a" * 64
DEFINITION_B = "b" * 64
CAPTURED_A = "2020-01-02T12:00:00+00:00"
FINISHED_A = "2020-01-02T12:01:00+00:00"
QUEUED_METADATA = {
    "id": SOURCE_ID, "url": "https://shop.example/all", "profile_id": "fixture",
    "scope": "Queued scope A", "store_name": "Synthetic original store", "sort": "best_selling",
    "definition_key": DEFINITION_A, "scope_kind": "global", "source_values": [],
}
CONFIG = {"version": 1, "timezone": "Asia/Riyadh", "schedule_times": [], "profiles": [{
    "id": "fixture", "host": "shop.example", "allowed_hosts": ["shop.example"],
    "list_paths": ["/all", "/edited"],
}]}


@pytest_asyncio.fixture
async def alert_case(monkeypatch):
    def no_network(*args, **kwargs):
        raise AssertionError("alert regressions must remain in-memory and synthetic")
    monkeypatch.setattr(socket, "create_connection", no_network)
    monkeypatch.setattr(socket, "getaddrinfo", no_network)
    client = AsyncMongoMockClient(tz_aware=True)
    db = client.remote_alert_regressions
    current_source = {**QUEUED_METADATA, "_id": SOURCE_ID, "user_id": OWNER, "active": True, "revision": 2,
        "url": "https://shop.example/edited", "scope": "Edited scope B", "store_name": "Synthetic edited store",
        "definition_key": DEFINITION_B, "definition_started_at": "2020-01-03T00:00:00+00:00",
        "accepted_snapshots": {"run-one": "snapshot-one", "run-two": "snapshot-two", "run-three": "snapshot-three"}}
    await db[SOURCES].insert_one(current_source)
    service = ObservatoryService(db, config=deepcopy(CONFIG))
    try:
        yield db, service
    finally:
        client.close()


def pending_run(*, receipt=True, timeout=False, status="failed", run_id="run-two"):
    run = {"_id": run_id, "id": run_id, "user_id": OWNER, "source_id": SOURCE_ID,
        "definition_key": DEFINITION_A, "status": status, "error_code": "collection_timeout" if timeout else "collection_failed",
        "created_at": "2020-01-01T12:00:00+00:00", "finished_at": FINISHED_A,
        "remote_source_metadata": deepcopy(QUEUED_METADATA), "remote_alert_needed": True,
        "alert_generation_pending": True}
    if receipt:
        run["remote_receipt"] = {"status": "accepted" if status == "succeeded" else "failed",
                                 "receipt_id": "synthetic-receipt", "result_sha256": "c" * 64}
    if timeout:
        run["remote_timeout"] = True
    return run


async def history(db, *, archived_scope=True):
    records = []
    for number, price, definition, captured in (
        (1, 99, DEFINITION_A, "2020-01-01T12:00:00+00:00"),
        (2, 109, DEFINITION_A, CAPTURED_A),
        (3, 999, DEFINITION_B, "2020-01-04T12:00:00+00:00"),
    ):
        name = ["snapshot-one", "snapshot-two", "snapshot-three"][number - 1]
        product = {"product_id": "synthetic-product", "title": "Synthetic product", "rank": 1,
            "url": "https://shop.example/product/1", "image_url": None, "price": price, "currency": "SAR",
            "availability": "available", "rating": None, "rating_count": None}
        snapshot = {"_id": name, "id": name, "source_id": SOURCE_ID, "user_id": OWNER,
            "definition_key": definition, "sort": "best_selling", "captured_at": captured,
            "qualified": True, "complete": True, "sort_verified": True, "products": [product],
            "source_url": "https://shop.example/all" if definition == DEFINITION_A else "https://shop.example/edited"}
        if archived_scope:
            snapshot["scope"] = "Archived scope A" if definition == DEFINITION_A else "Edited scope B"
        records.append(snapshot)
    await db[SNAPSHOTS].insert_many(records)


@pytest.mark.asyncio
@pytest.mark.parametrize("archived_scope", [True, False], ids=["snapshot-metadata-wins", "queue-metadata-fallback"])
async def test_historical_repair_uses_run_capture_count_definition_scope_and_time(alert_case, archived_scope):
    db, service = alert_case
    await history(db, archived_scope=archived_scope)
    run = pending_run(status="succeeded")
    run.update(snapshot_id="snapshot-two", error_code=None)
    await db[RUNS].insert_one(run)
    # Definition B has a newer capture but no baseline. The alert belongs to A.
    current = await service.report(OWNER, source_id=SOURCE_ID)
    historical = await service.report(OWNER, source_id=SOURCE_ID, current_at=CAPTURED_A)
    assert current["summary"]["price_changes"] == 0
    assert historical["summary"]["price_changes"] == 1
    await RemoteJobs(db)._repair_pending(service, OWNER)
    alerts = await db[ALERTS].find({"user_id": OWNER}).to_list(10)
    assert len(alerts) == 1
    alert = alerts[0]
    assert alert["type"] == "price_changes" and alert["count"] == 1
    assert alert["scope"] == ("Archived scope A" if archived_scope else QUEUED_METADATA["scope"])
    assert alert["definition_key"] == DEFINITION_A and alert["created_at"] == CAPTURED_A
    assert alert["run_id"] == "run-two" and alert["source_id"] == SOURCE_ID
    assert (await db[RUNS].find_one({"_id": "run-two"}))["alert_generation_pending"] is False


@pytest.mark.asyncio
async def test_failed_worker_result_without_snapshot_uses_frozen_queue_metadata_and_finish_time(alert_case):
    db, service = alert_case
    await db[RUNS].insert_one(pending_run())
    await RemoteJobs(db)._repair_pending(service, OWNER)
    alerts = await db[ALERTS].find({"user_id": OWNER}).to_list(10)
    assert len(alerts) == 1
    alert = alerts[0]
    assert alert["type"] == "collection_failure" and alert["error_code"] == "collection_failed"
    assert alert["scope"] == QUEUED_METADATA["scope"] and alert["definition_key"] == DEFINITION_A
    assert alert["created_at"] == FINISHED_A
    assert await db[SNAPSHOTS].count_documents({}) == 0


@pytest.mark.asyncio
async def test_server_timeout_without_worker_receipt_is_repaired_and_deduplicated_after_restart(alert_case):
    db, service = alert_case
    await db[RUNS].insert_one(pending_run(receipt=False, timeout=True))
    await RemoteJobs(db)._repair_pending(service, OWNER)
    first = await db[ALERTS].find({"user_id": OWNER}).to_list(10)
    assert len(first) == 1
    assert first[0]["type"] == "collection_failure" and first[0]["error_code"] == "collection_timeout"
    assert first[0]["scope"] == QUEUED_METADATA["scope"]
    assert first[0]["definition_key"] == DEFINITION_A and first[0]["created_at"] == FINISHED_A
    completed = await db[RUNS].find_one({"_id": "run-two"})
    assert completed["alert_generation_pending"] is False and "remote_receipt" not in completed
    # Model a lost completion-marker ACK after the alert itself was persisted.
    await db[RUNS].update_one({"_id": "run-two"}, {"$set": {"alert_generation_pending": True}})
    await asyncio.gather(RemoteJobs(db)._repair_pending(service, OWNER), RemoteJobs(db)._repair_pending(service, OWNER))
    assert await db[ALERTS].find({"user_id": OWNER}).to_list(10) == first
    assert (await db[RUNS].find_one({"_id": "run-two"}))["alert_generation_pending"] is False
    assert await db[SNAPSHOTS].count_documents({}) == 0


@pytest.mark.asyncio
async def test_timeout_repair_disjunction_never_selects_another_owner(alert_case):
    db, service = alert_case
    own = pending_run(receipt=False, timeout=True)
    other = {**pending_run(receipt=False, timeout=True, run_id="other-run"), "user_id": "other-owner"}
    await db[RUNS].insert_many([own, other])
    await RemoteJobs(db)._repair_pending(service, OWNER)
    assert await db[ALERTS].count_documents({"user_id": OWNER}) == 1
    assert await db[ALERTS].count_documents({"user_id": "other-owner"}) == 0
    assert (await db[RUNS].find_one({"_id": "other-run"}))["alert_generation_pending"] is True


@pytest.mark.asyncio
async def test_queue_run_freezes_bounded_source_metadata_before_later_source_edits(alert_case):
    db, service = alert_case
    original = {**QUEUED_METADATA, "revision": 1, "active": True, "definition_key": DEFINITION_A,
        "remote_config_epoch": 1, "remote_configuration_sha256": "f" * 64,
        "operator_secret": "synthetic-do-not-copy", "lock": {"token": "synthetic-do-not-copy"},
        "accepted_snapshots": {"old": "synthetic-do-not-copy"}}
    await db[SOURCES].update_one({"_id": SOURCE_ID}, {"$set": original})
    queued = await service.queue_run(OWNER, SOURCE_ID, idempotency_key="synthetic-queue-once")
    raw = await db[RUNS].find_one({"_id": queued["id"]})
    metadata = raw["remote_source_metadata"]
    assert not any(key.startswith("remote_") for key in queued)
    assert metadata["scope"] == QUEUED_METADATA["scope"]
    assert metadata["url"] == QUEUED_METADATA["url"] and metadata["store_name"] == QUEUED_METADATA["store_name"]
    assert set(metadata) <= {"id", "url", "store_name", "profile_id", "scope", "sort", "definition_key", "scope_kind", "source_values", "revision"}
    assert "synthetic-do-not-copy" not in repr(metadata)
    await db[RUNS].update_one({"_id": queued["id"]}, {"$set": {"status": "succeeded",
        "lease_token": "synthetic-private-execution-token", "remote_lease_token": "synthetic-private-execution-token",
        "remote_receipt": {"status": "accepted", "result_sha256": "c" * 64}}})
    repeated = await service.queue_run(OWNER, SOURCE_ID, idempotency_key="synthetic-queue-once")
    assert repeated["id"] == queued["id"] and repeated["status"] == "succeeded"
    assert not any(key.startswith("remote_") for key in repeated)
    assert "lease_token" not in repeated and "synthetic-private-execution-token" not in repr(repeated)
    await db[SOURCES].update_one({"_id": SOURCE_ID}, {"$set": {
        "scope": "Edited scope B", "definition_key": DEFINITION_B, "url": "https://shop.example/edited"}})
    stored = await db[RUNS].find_one({"_id": queued["id"]})
    assert stored["remote_source_metadata"] == metadata and stored["definition_key"] == DEFINITION_A
