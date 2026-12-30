"""Mailbox behavior through synthetic requests and the real Mongo API seam."""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json

import pytest
import mongomock
from mongomock_motor import AsyncMongoMockClient

from competitor_observatory import preview, preview_queue as module
from competitor_observatory.config_store import (
    SETTINGS, _runtime_configuration, load_runtime_configuration, publish_runtime_configuration,
)
from competitor_observatory.preview import PreviewWorkerError
from competitor_observatory.preview_queue import PreviewQueue, REPLAYS, SLOTS, WORKERS
from competitor_observatory.service import ObservatoryService

URL = "https://catalog.example/products?sort=bestSell"
RESPONSE = {"supported": True, "sort_verified": True, "url": URL, "scope": "Synthetic list",
            "scope_kind": "all", "store_name": "Synthetic store", "profile_id": "synthetic",
            "sort": "best_selling", "suggested_sources": [], "evidence": {"sort_verified": True},
            "sample": [{"product_id": "one", "title": "Synthetic product", "rank": 1,
                        "image_url": "https://catalog.example/image.png"}]}


def private_config(*owners):
    return {"version": 1, "user_ids": list(owners or ("owner-a",)), "timezone": "Asia/Riyadh",
            "schedule_times": [], "profiles": [{"id": "synthetic", "host": "catalog.example",
                "store_name": "Synthetic store", "allowed_hosts": ["catalog.example"],
                "list_paths": ["/products"], "entry_paths": ["/"], "default_list_path": "/products"}]}


@pytest.fixture
def db():
    return AsyncMongoMockClient().db


@pytest.fixture(autouse=True)
def fast_poll(monkeypatch):
    monkeypatch.setattr(mongomock, "utcnow", lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    monkeypatch.setattr(module, "POLL_SECONDS", .002)
    monkeypatch.setattr(module, "MAX_POLL_SECONDS", .01)
    monkeypatch.setattr(module, "WORKER_POLL_SECONDS", .005)
    monkeypatch.setattr(module, "REQUEST_TIMEOUT_SECONDS", 2)


async def published(db, config=None, owner="owner-a"):
    config = config or private_config(owner)
    await publish_runtime_configuration(db, owner, config)
    return config, await load_runtime_configuration(db, owner)


async def queued(db, count=1, owner=None):
    query = {"state": "queued", **({"user_id": owner} if owner else {})}
    for _ in range(300):
        if await db[SLOTS].count_documents(query) == count:
            return
        await asyncio.sleep(.003)
    raise AssertionError("Synthetic requests were not enqueued")


@pytest.mark.asyncio
@pytest.mark.parametrize("url", [URL + "&utm_source=synthetic", "https://catalog.example/"])
async def test_response_parity_home_mapping_and_only_canonical_policy_reaches_child(db, monkeypatch, url):
    config = private_config()
    config["mongo_url"] = "synthetic-mongo-secret"
    config["profiles"][0].update({"_private_probe_dir": "/private/synthetic-probe", "token": "synthetic-token"})
    _, runtime = await published(db, config)
    calls = []

    async def child(request_url, child_config):
        calls.append((request_url, child_config))
        return deepcopy(RESPONSE)

    monkeypatch.setattr(preview, "preview_in_worker", child)
    task = asyncio.create_task(PreviewQueue(db).preview("owner-a", url, runtime))
    await queued(db)
    worker = await PreviewQueue(db).run_pending(["owner-a"], config)
    assert await task == RESPONSE
    assert worker == {"processed": 1, "previews": [{"status": "ready"}]}
    assert calls[0][0] == url.replace("&utm_source=synthetic", "")
    assert set(calls[0][1]) == {"version", "profiles", "timezone", "schedule_times"}
    assert not any(value in json.dumps(calls[0][1]) for value in ("synthetic-token", "synthetic-mongo-secret", "/private/", "user_ids"))
    assert await db[SLOTS].count_documents({"user_id": "owner-a", "state": "idle"}) == 2
    assert await db[WORKERS].count_documents({"state": "idle"}) == 2


@pytest.mark.asyncio
async def test_concurrent_same_owner_requests_have_exactly_two_fixed_slots(db, monkeypatch):
    config, runtime = await published(db)

    async def child(*args):
        return deepcopy(RESPONSE)

    monkeypatch.setattr(preview, "preview_in_worker", child)
    tasks = [asyncio.create_task(PreviewQueue(db).preview("owner-a", URL, runtime)) for _ in range(9)]
    await queued(db, 2)
    await PreviewQueue(db).run_pending(["owner-a"], config)
    results = await asyncio.gather(*tasks, return_exceptions=True)
    assert sum(r == RESPONSE for r in results if isinstance(r, dict)) == 2
    assert [r.code for r in results if isinstance(r, PreviewWorkerError)] == ["preview_worker_busy"] * 7
    assert await db[SLOTS].count_documents({"user_id": "owner-a"}) == 2


@pytest.mark.asyncio
async def test_different_owners_share_two_global_leases_without_cross_delivery(db, monkeypatch):
    config = private_config("owner-a", "owner-b")
    _, a = await published(db, config, "owner-a")
    _, b = await published(db, config, "owner-b")
    gate, started = asyncio.Event(), asyncio.Event()
    active = maximum = calls = 0

    async def child(url, child_config):
        nonlocal active, maximum, calls
        active += 1
        calls += 1
        maximum = max(maximum, active)
        if calls == 2:
            started.set()
        try:
            await gate.wait()
            return {**RESPONSE, "url": url}
        finally:
            active -= 1

    monkeypatch.setattr(preview, "preview_in_worker", child)
    requests = [asyncio.create_task(PreviewQueue(db).preview(owner, URL + "&ref=" + str(i), runtime))
                for i, (owner, runtime) in enumerate([("owner-a", a), ("owner-a", a), ("owner-b", b), ("owner-b", b)])]
    await queued(db, 4)
    workers = [asyncio.create_task(PreviewQueue(db).run_pending(["owner-a", "owner-b"], config, limit=20)) for _ in range(3)]
    await asyncio.wait_for(started.wait(), 1)
    assert await db[WORKERS].count_documents({"state": "running"}) == 2
    assert calls == 2
    gate.set()
    await asyncio.gather(*workers)
    for _ in range(100):
        if sum(t.done() for t in requests) == 2:
            break
        await asyncio.sleep(.003)
    await PreviewQueue(db).run_pending(["owner-a", "owner-b"], config)
    results = await asyncio.gather(*requests)
    assert [r["url"] for r in results] == [URL + "&ref=" + str(i) for i in range(4)]
    assert maximum == 2
    assert await db[SLOTS].count_documents({}) == 4
    assert await db[WORKERS].count_documents({}) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("url", ["https://elsewhere.example/products", "https://catalog.example/checkout",
    "https://catalog.example/products?sort=latest", "https://catalog.example/products?sort=bestSell&sort=bestSell"])
async def test_unsupported_sources_never_touch_storage_or_browser(monkeypatch, url):
    class NoDatabase:
        def __getitem__(self, key):
            raise AssertionError("unsupported source reached database")

    async def forbidden(*args):
        raise AssertionError("unsupported source reached browser")

    monkeypatch.setattr(preview, "preview_in_worker", forbidden)
    result = await PreviewQueue(NoDatabase()).preview("owner-a", url, private_config())
    assert result == module._unsupported()


@pytest.mark.asyncio
@pytest.mark.parametrize("url", ["http://catalog.example/products", "https://127.0.0.1/products",
    "https://user:password@catalog.example/products", "https://catalog.example:8443/products"])
async def test_nonpublic_source_syntax_is_rejected_before_queue_access(url):
    class NoDatabase:
        def __getitem__(self, key):
            raise AssertionError("invalid source reached database")

    with pytest.raises(ValueError, match="^observatory_url_invalid$"):
        await PreviewQueue(NoDatabase()).preview("owner-a", url, private_config())


@pytest.mark.asyncio
async def test_configuration_tampering_or_absence_cannot_enqueue(db):
    config, runtime = await published(db)
    runtime["profiles"][0]["store_name"] = "tampered policy"
    with pytest.raises(PreviewWorkerError, match="^preview_configuration_changed$"):
        await PreviewQueue(db).preview("owner-a", URL, runtime)
    with pytest.raises(PreviewWorkerError, match="^preview_configuration_changed$"):
        await PreviewQueue(db).preview("owner-b", URL, config)
    assert await db[SLOTS].count_documents({}) == 0
    await db[SETTINGS].update_one({"user_id": "owner-a"}, {"$set": {"configuration_sha256": "wrong"}})
    with pytest.raises(PreviewWorkerError, match="^preview_configuration_changed$"):
        await PreviewQueue(db).preview("owner-a", URL, config)


@pytest.mark.asyncio
async def test_queued_request_with_changed_published_policy_fails_for_safe_retry(db, monkeypatch):
    config, runtime = await published(db)
    task = asyncio.create_task(PreviewQueue(db).preview("owner-a", URL, runtime))
    await queued(db)
    changed = deepcopy(config)
    changed["profiles"][0]["list_paths"] = ["/different-list"]
    await publish_runtime_configuration(db, "owner-a", changed)

    async def forbidden(*args):
        raise AssertionError("changed policy reached browser")

    monkeypatch.setattr(preview, "preview_in_worker", forbidden)
    summary = await PreviewQueue(db).run_pending(["owner-a"], changed)
    assert summary["previews"][0]["error_code"] == "preview_configuration_changed"
    with pytest.raises(PreviewWorkerError, match="^preview_configuration_changed$"):
        await task


@pytest.mark.asyncio
async def test_rehashed_forged_runtime_policy_is_rejected_by_private_worker_allowlist(db, monkeypatch):
    config, _ = await published(db)
    forged = {k: v for k, v in deepcopy(config).items() if k != "user_ids"}
    forged["profiles"][0].update({"host": "secondary.example", "allowed_hosts": ["secondary.example"]})
    forged_runtime = _runtime_configuration(forged)
    await db[SETTINGS].update_one({"user_id": "owner-a"}, {"$set": {
        "config": forged, "configuration_sha256": forged_runtime["_runtime_config_sha256"],
        "web_policy_sha256": forged_runtime["_web_policy_sha256"],
        "worker_config_sha256": forged_runtime["_worker_config_sha256"]}})
    runtime = await load_runtime_configuration(db, "owner-a")
    request = asyncio.create_task(PreviewQueue(db).preview("owner-a", "https://secondary.example/products", runtime))
    await queued(db)

    async def forbidden(*args):
        raise AssertionError("forged runtime policy reached browser")

    monkeypatch.setattr(preview, "preview_in_worker", forbidden)
    summary = await PreviewQueue(db).run_pending(["owner-a"], config)
    assert summary["previews"][0]["error_code"] == "preview_configuration_changed"
    with pytest.raises(PreviewWorkerError, match="^preview_configuration_changed$"):
        await request


@pytest.mark.asyncio
async def test_policy_change_while_child_runs_does_not_publish_old_policy_response(db, monkeypatch):
    config, runtime = await published(db)
    entered, finish = asyncio.Event(), asyncio.Event()

    async def child(*args):
        entered.set()
        await finish.wait()
        return deepcopy(RESPONSE)

    monkeypatch.setattr(preview, "preview_in_worker", child)
    request = asyncio.create_task(PreviewQueue(db).preview("owner-a", URL, runtime))
    await queued(db)
    worker = asyncio.create_task(PreviewQueue(db).run_pending(["owner-a"], config))
    await asyncio.wait_for(entered.wait(), 1)
    changed = deepcopy(config)
    changed["profiles"][0]["store_name"] = "Updated synthetic policy"
    await publish_runtime_configuration(db, "owner-a", changed)
    finish.set()
    assert (await worker)["previews"][0]["error_code"] == "preview_configuration_changed"
    with pytest.raises(PreviewWorkerError, match="^preview_configuration_changed$"):
        await request
    assert await db[WORKERS].count_documents({"response_json": {"$exists": True}}) == 0


@pytest.mark.asyncio
async def test_timeout_fences_request_and_cleans_up_running_child(db, monkeypatch):
    monkeypatch.setattr(module, "REQUEST_TIMEOUT_SECONDS", 210)
    clock = [datetime.now(timezone.utc)]
    monkeypatch.setattr(module, "_now", lambda: clock[0])
    config, runtime = await published(db)
    entered, cleaned = asyncio.Event(), asyncio.Event()

    async def child(*args):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cleaned.set()

    monkeypatch.setattr(preview, "preview_in_worker", child)
    request = asyncio.create_task(PreviewQueue(db).preview("owner-a", URL, runtime))
    await queued(db)
    worker = asyncio.create_task(PreviewQueue(db).run_pending(["owner-a"], config))
    await asyncio.wait_for(entered.wait(), 1)
    slot = await db[SLOTS].find_one({"user_id": "owner-a", "state": "running"})
    assert (module._utc(slot["deadline"]) - module._utc(slot["created_at"])).total_seconds() == 210
    clock[0] = module._utc(slot["deadline"]) + timedelta(seconds=1)
    with pytest.raises(PreviewWorkerError, match="^preview_worker_timeout$"):
        await request
    await worker
    assert cleaned.is_set()
    assert await db[SLOTS].count_documents({"state": "idle", "user_id": "owner-a"}) == 2
    assert await db[WORKERS].count_documents({"state": "idle"}) == 2


@pytest.mark.asyncio
async def test_cancellation_and_reused_slot_do_not_receive_late_child_result(db, monkeypatch):
    config, runtime = await published(db)
    entered, canceled, finish_old = asyncio.Event(), asyncio.Event(), asyncio.Event()
    calls = 0

    async def child(*args):
        nonlocal calls
        calls += 1
        if calls == 1:
            entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                canceled.set()
                await finish_old.wait()
                return {**RESPONSE, "scope": "late old response"}
        return {**RESPONSE, "scope": "fresh response"}

    monkeypatch.setattr(preview, "preview_in_worker", child)
    request = asyncio.create_task(PreviewQueue(db).preview("owner-a", URL, runtime))
    await queued(db)
    worker = asyncio.create_task(PreviewQueue(db).run_pending(["owner-a"], config))
    await asyncio.wait_for(entered.wait(), 1)
    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await request
    await asyncio.wait_for(canceled.wait(), 1)
    fresh = asyncio.create_task(PreviewQueue(db).preview("owner-a", URL, runtime))
    await queued(db)
    await PreviewQueue(db).run_pending(["owner-a"], config)
    assert (await fresh)["scope"] == "fresh response"
    finish_old.set()
    assert (await worker)["previews"] == [{"status": "stale"}]
    assert await db[SLOTS].count_documents({"state": "idle", "user_id": "owner-a"}) == 2


@pytest.mark.asyncio
async def test_expired_worker_takeover_fences_stale_publication_and_retries_same_waiter(db, monkeypatch):
    config, runtime = await published(db)
    queue = PreviewQueue(db)
    request = asyncio.create_task(queue.preview("owner-a", URL, runtime))
    await queued(db)
    await queue._ensure_permits()
    old_row, old_permit = await queue._claim_pending(["owner-a"])
    past = module._now() - timedelta(seconds=1)
    await db[SLOTS].update_one({"_id": old_row["_id"], "user_id": "owner-a"}, {"$set": {"lease_until": past}})
    await db[WORKERS].update_one({"_id": old_permit["_id"]}, {"$set": {"lease_until": past}})

    async def child(*args):
        return {**RESPONSE, "scope": "recovered worker"}

    monkeypatch.setattr(preview, "preview_in_worker", child)
    await PreviewQueue(db).run_pending(["owner-a"], config)
    assert not await queue._publish(old_row, old_permit, result={**RESPONSE, "scope": "stale worker"})
    assert (await request)["scope"] == "recovered worker"


@pytest.mark.asyncio
async def test_global_permit_fences_old_result_even_when_old_slot_still_matches(db):
    config = private_config("owner-a", "owner-b")
    _, a = await published(db, config, "owner-a")
    _, b = await published(db, config, "owner-b")
    queue = PreviewQueue(db)
    first = asyncio.create_task(queue.preview("owner-a", URL, a))
    second = asyncio.create_task(queue.preview("owner-b", URL, b))
    await queued(db, 2)
    await queue._ensure_permits()
    old_row, old_permit = await queue._claim_pending(["owner-a"])
    await db[WORKERS].update_one({"_id": old_permit["_id"]}, {"$set": {
        "lease_until": module._now() - timedelta(seconds=1)}})
    new_row, new_permit = await queue._claim_pending(["owner-b"])
    assert old_permit["_id"] == new_permit["_id"]
    assert await db[SLOTS].find_one(queue._worker_query(old_row)) is not None
    assert not await queue._publish(old_row, old_permit, result=RESPONSE)
    assert await queue._publish(new_row, new_permit, result={**RESPONSE, "scope": "owner-b result"})
    assert (await second)["scope"] == "owner-b result"
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first


@pytest.mark.asyncio
async def test_finished_result_retains_slot_and_permit_until_original_consumer_reads(db, monkeypatch):
    config, runtime = await published(db)
    queue, read_entered, allow_read = PreviewQueue(db), asyncio.Event(), asyncio.Event()
    original, checks = queue._configuration_matches, 0

    async def gated_check(*args):
        nonlocal checks
        checks += 1
        if checks == 2:
            read_entered.set()
            await allow_read.wait()
        return await original(*args)

    async def child(*args):
        return deepcopy(RESPONSE)

    monkeypatch.setattr(queue, "_configuration_matches", gated_check)
    monkeypatch.setattr(preview, "preview_in_worker", child)
    request = asyncio.create_task(queue.preview("owner-a", URL, runtime))
    await queued(db)
    await PreviewQueue(db).run_pending(["owner-a"], config)
    await asyncio.wait_for(read_entered.wait(), 1)
    assert await db[SLOTS].count_documents({"user_id": "owner-a", "state": "ready"}) == 1
    assert await db[WORKERS].count_documents({"user_id": "owner-a", "state": "ready"}) == 1
    # A crash can lose only the slot bookkeeping after atomic permit publication.
    # An expired running slot must not recollect an already-finished request.
    await db[SLOTS].update_one({"user_id": "owner-a", "state": "ready"}, {"$set": {
        "state": "running", "lease_until": module._now() - timedelta(seconds=1)}})
    assert await PreviewQueue(db).run_pending(["owner-a"], config) == {"processed": 0, "previews": []}
    allow_read.set()
    assert await request == RESPONSE
    assert await db[WORKERS].count_documents({"state": "idle"}) == 2


@pytest.mark.asyncio
async def test_atomic_result_survives_failure_of_secondary_slot_bookkeeping(db, monkeypatch):
    config, runtime = await published(db)

    class Slots:
        def __getattr__(self, name):
            return getattr(db[SLOTS], name)

        async def update_one(self, query, mutation, **kwargs):
            if mutation.get("$set", {}).get("state") == "ready":
                raise OSError("synthetic lost bookkeeping acknowledgement")
            return await db[SLOTS].update_one(query, mutation, **kwargs)

    class WorkerDatabase:
        def __getitem__(self, name):
            return Slots() if name == SLOTS else db[name]

    async def child(*args):
        return deepcopy(RESPONSE)

    monkeypatch.setattr(preview, "preview_in_worker", child)
    request = asyncio.create_task(PreviewQueue(db).preview("owner-a", URL, runtime))
    await queued(db)
    result = await PreviewQueue(WorkerDatabase()).run_pending(["owner-a"], config)
    assert result == {"processed": 1, "previews": [{"status": "ready"}]}
    assert await request == RESPONSE


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal", ["ready", "failed"])
async def test_primary_publication_ack_loss_retains_committed_result_without_second_child(db, monkeypatch, terminal):
    config, runtime = await published(db)
    allow_consumer, poll_started = asyncio.Event(), asyncio.Event()
    lost_ack, child_calls = False, 0

    class ConsumerSlots:
        def __getattr__(self, name):
            return getattr(db[SLOTS], name)

        async def find_one(self, query, *args, **kwargs):
            if query.get("request_nonce"):
                poll_started.set()
                await allow_consumer.wait()
            return await db[SLOTS].find_one(query, *args, **kwargs)

    class ConsumerDatabase:
        def __getitem__(self, name):
            return ConsumerSlots() if name == SLOTS else db[name]

    class WorkerPermits:
        def __getattr__(self, name):
            return getattr(db[WORKERS], name)

        async def update_one(self, query, mutation, **kwargs):
            nonlocal lost_ack
            result = await db[WORKERS].update_one(query, mutation, **kwargs)
            if not lost_ack and mutation.get("$set", {}).get("state") == terminal and result.matched_count:
                lost_ack = True
                raise OSError("synthetic acknowledgement lost after atomic commit")
            return result

    class WorkerDatabase:
        def __getitem__(self, name):
            return WorkerPermits() if name == WORKERS else db[name]

    async def child(*args):
        nonlocal child_calls
        child_calls += 1
        if terminal == "failed":
            raise PreviewWorkerError("preview_worker_not_configured")
        return deepcopy(RESPONSE)

    monkeypatch.setattr(preview, "preview_in_worker", child)
    request = asyncio.create_task(PreviewQueue(ConsumerDatabase()).preview("owner-a", URL, runtime))
    try:
        await asyncio.wait_for(poll_started.wait(), 1)
        await PreviewQueue(WorkerDatabase()).run_pending(["owner-a"], config)
        assert lost_ack
        # Pause the consumer until uncertain worker cleanup has fully completed.
        # The committed permit must still contain the authoritative outcome.
        assert await db[WORKERS].count_documents({"user_id": "owner-a", "state": terminal}) == 1
        if terminal == "ready":
            stored = await db[WORKERS].find_one({"user_id": "owner-a", "state": "ready"})
            assert json.loads(stored["response_json"]) == RESPONSE
        allow_consumer.set()
        if terminal == "ready":
            assert await request == RESPONSE
        else:
            with pytest.raises(PreviewWorkerError, match="^preview_worker_not_configured$"):
                await request
        assert await PreviewQueue(db).run_pending(["owner-a"], config) == {"processed": 0, "previews": []}
        assert child_calls == 1
        assert await db[SLOTS].count_documents({"user_id": "owner-a", "state": "idle"}) == 2
        assert await db[WORKERS].count_documents({"state": "idle"}) == 2
    finally:
        allow_consumer.set()
        if not request.done():
            request.cancel()
        await asyncio.gather(request, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,expected", [("large", "preview_worker_response_too_large"),
    ("invalid", "preview_worker_invalid_response"), ("exception", "preview_worker_unavailable")])
async def test_bounded_responses_and_sanitized_errors(db, monkeypatch, mode, expected):
    config, runtime = await published(db)

    async def child(*args):
        if mode == "exception":
            raise OSError("mongodb://synthetic-secret@private.invalid/raw-exception")
        if mode == "invalid":
            return {"supported": "yes"}
        return {"supported": True, "sample": ["x" * 2_000_001]}

    monkeypatch.setattr(preview, "preview_in_worker", child)
    task = asyncio.create_task(PreviewQueue(db).preview("owner-a", URL, runtime))
    await queued(db)
    summary = await PreviewQueue(db).run_pending(["owner-a"], config)
    with pytest.raises(PreviewWorkerError, match="^" + expected + "$"):
        await task
    assert summary == {"processed": 1, "previews": [{"status": "failed", "error_code": expected}]}
    assert "synthetic-secret" not in json.dumps(await db[WORKERS].find({}).to_list(2), default=str)


@pytest.mark.asyncio
async def test_worker_rechecks_current_private_allowlist_and_initialization_starts_nothing(db):
    queue = PreviewQueue(db)
    await queue.initialize()
    assert await db[WORKERS].count_documents({}) == 0
    assert await db[SLOTS].count_documents({}) == 0
    with pytest.raises(PreviewWorkerError, match="^preview_account_not_allowed$"):
        await queue.run_pending(["owner-b"], private_config("owner-a"))
    assert await queue.run_pending([], private_config()) == {"processed": 0, "previews": []}
    assert await db[WORKERS].count_documents({}) == 0


@pytest.mark.asyncio
async def test_worker_rechecks_tampered_queued_url_before_launching_child(db, monkeypatch):
    config, runtime = await published(db)
    task = asyncio.create_task(PreviewQueue(db).preview("owner-a", URL, runtime))
    await queued(db)
    await db[SLOTS].update_one({"user_id": "owner-a", "state": "queued"}, {
        "$set": {"url": "https://catalog.example/checkout"}})

    async def forbidden(*args):
        raise AssertionError("unapproved queued URL reached browser")

    monkeypatch.setattr(preview, "preview_in_worker", forbidden)
    result = await PreviewQueue(db).run_pending(["owner-a"], config)
    assert result["previews"][0]["error_code"] == "preview_unsupported_source"
    with pytest.raises(PreviewWorkerError, match="^preview_unsupported_source$"):
        await task


@pytest.mark.asyncio
async def test_private_account_revoked_after_claim_is_checked_before_child_launch(db, monkeypatch):
    config, runtime = await published(db)
    queue = PreviewQueue(db)
    original = queue._claim_pending
    calls = []

    async def revoke_after_claim(*args):
        claim = await original(*args)
        config["user_ids"] = []
        return claim

    async def child(*args):
        calls.append(True)
        return deepcopy(RESPONSE)

    monkeypatch.setattr(queue, "_claim_pending", revoke_after_claim)
    monkeypatch.setattr(preview, "preview_in_worker", child)
    request = asyncio.create_task(PreviewQueue(db).preview("owner-a", URL, runtime))
    await queued(db)
    result = await queue.run_pending(["owner-a"], config)
    assert calls == []
    assert result["previews"][0]["error_code"] == "preview_account_not_allowed"
    with pytest.raises(PreviewWorkerError, match="^preview_account_not_allowed$"):
        await request


@pytest.mark.asyncio
async def test_cancelled_worker_batch_awaits_child_cleanup_before_returning(db, monkeypatch):
    config, runtime = await published(db)
    entered, cleaned = asyncio.Event(), asyncio.Event()

    async def child(*args):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cleaned.set()

    monkeypatch.setattr(preview, "preview_in_worker", child)
    request = asyncio.create_task(PreviewQueue(db).preview("owner-a", URL, runtime))
    await queued(db)
    worker = asyncio.create_task(PreviewQueue(db).run_pending(["owner-a"], config))
    await asyncio.wait_for(entered.wait(), 1)
    worker.cancel()
    with pytest.raises(asyncio.CancelledError):
        await worker
    assert cleaned.is_set()
    assert await db[WORKERS].count_documents({"state": "idle"}) == 2
    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await request


@pytest.mark.asyncio
async def test_request_release_is_scoped_to_owner_and_nonce(db):
    config, runtime = await published(db)
    queue = PreviewQueue(db)
    task = asyncio.create_task(queue.preview("owner-a", URL, runtime))
    await queued(db)
    row = await db[SLOTS].find_one({"user_id": "owner-a", "state": "queued"})
    await queue._release_request("owner-b", row["_id"], row["request_nonce"])
    await queue._release_request("owner-a", row["_id"], "different-request")
    assert await db[SLOTS].count_documents({"user_id": "owner-a", "state": "queued"}) == 1
    assert (module._utc(row["deadline"]) - module._utc(row["created_at"])).total_seconds() <= 210
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_service_uses_queue_only_for_explicit_transport_and_no_injected_collector(db, monkeypatch):
    config, runtime = await published(db)
    calls = []

    async def child(*args):
        calls.append("local")
        return deepcopy(RESPONSE)

    monkeypatch.setattr(preview, "preview_in_worker", child)
    request = asyncio.create_task(ObservatoryService(db, config=runtime).preview("owner-a", URL))
    await queued(db)
    await PreviewQueue(db).run_pending(["owner-a"], config)
    assert await request == RESPONSE
    assert calls == ["local"]
    assert await ObservatoryService(db, config=config).preview("owner-a", URL) == RESPONSE

    class Injected:
        async def preview_source(self, url, policy):
            return {"supported": True, "injected": True}

    assert await ObservatoryService(db, collector=Injected(), config=runtime).preview("owner-a", URL) == {
        "supported": True, "injected": True}
    assert await ObservatoryService(db, collector=object(), config=runtime).preview("owner-a", URL) == RESPONSE
    assert calls == ["local", "local", "local"]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [False, True])
async def test_keyed_concurrent_and_completed_replay_have_one_exact_outcome_and_one_child(db, monkeypatch, failure):
    config, runtime = await published(db)
    calls = 0

    async def child(*args):
        nonlocal calls
        calls += 1
        if failure:
            raise PreviewWorkerError("preview_worker_not_configured")
        return deepcopy(RESPONSE)

    monkeypatch.setattr(preview, "preview_in_worker", child)
    tasks = [asyncio.create_task(PreviewQueue(db).preview("owner-a", URL, runtime, request_key="same-intent")) for _ in range(12)]
    await queued(db)
    await PreviewQueue(db).run_pending(["owner-a"], config)
    results = await asyncio.gather(*tasks, return_exceptions=True)
    if failure:
        assert all(isinstance(r, PreviewWorkerError) and r.code == "preview_worker_not_configured" for r in results)
        with pytest.raises(PreviewWorkerError, match="^preview_worker_not_configured$"):
            await PreviewQueue(db).preview("owner-a", URL, runtime, request_key="same-intent")
    else:
        assert results == [RESPONSE] * 12
        assert await PreviewQueue(db).preview("owner-a", URL, runtime, request_key="same-intent") == RESPONSE
    assert calls == 1
    assert await PreviewQueue(db).run_pending(["owner-a"], config) == {"processed": 0, "previews": []}
    assert await db[REPLAYS].count_documents({"user_id": "owner-a"}) == 1
    assert await db[SLOTS].count_documents({"user_id": "owner-a", "state": "idle"}) == 2


@pytest.mark.asyncio
async def test_keyed_http_cancellation_detaches_waiter_and_retry_keeps_original_deadline(db, monkeypatch):
    config, runtime = await published(db)
    entered, finish = asyncio.Event(), asyncio.Event()
    calls = 0

    async def child(*args):
        nonlocal calls
        calls += 1
        entered.set()
        await finish.wait()
        return deepcopy(RESPONSE)

    monkeypatch.setattr(preview, "preview_in_worker", child)
    task = asyncio.create_task(PreviewQueue(db).preview("owner-a", URL, runtime, request_key="transport-retry"))
    await queued(db)
    original = await db[REPLAYS].find_one({"user_id": "owner-a"})
    worker = asyncio.create_task(PreviewQueue(db).run_pending(["owner-a"], config))
    await asyncio.wait_for(entered.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    retry = asyncio.create_task(PreviewQueue(db).preview("owner-a", URL, runtime, request_key="transport-retry"))
    await asyncio.sleep(0)
    current = await db[REPLAYS].find_one({"user_id": "owner-a"})
    assert current["deadline"] == original["deadline"] and current["request_nonce"] == original["request_nonce"]
    finish.set()
    await worker
    assert await retry == RESPONSE
    assert calls == 1


@pytest.mark.asyncio
async def test_same_key_with_changed_payload_conflicts_and_changed_revision_fails_closed(db, monkeypatch):
    config, runtime = await published(db)

    async def child(*args):
        return deepcopy(RESPONSE)

    monkeypatch.setattr(preview, "preview_in_worker", child)
    task = asyncio.create_task(PreviewQueue(db).preview("owner-a", URL, runtime, request_key="fixed-key"))
    await queued(db)
    with pytest.raises(PreviewWorkerError) as conflict:
        await PreviewQueue(db).preview("owner-a", URL + "&filter=changed", runtime, request_key="fixed-key")
    assert conflict.value.code == "preview_request_key_conflict" and conflict.value.status_code == 409
    await PreviewQueue(db).run_pending(["owner-a"], config)
    assert await task == RESPONSE
    changed = deepcopy(config)
    changed["profiles"][0]["selectors"] = {"card": ".new-private-selector"}
    await publish_runtime_configuration(db, "owner-a", changed)
    new_runtime = await load_runtime_configuration(db, "owner-a")
    with pytest.raises(PreviewWorkerError, match="^preview_configuration_changed$"):
        await PreviewQueue(db).preview("owner-a", URL, new_runtime, request_key="fixed-key")


@pytest.mark.asyncio
async def test_replay_capacity_is_fixed_and_completed_records_expire_without_worker(db, monkeypatch):
    _, runtime = await published(db)
    queue = PreviewQueue(db)
    unsupported = "https://catalog.example/unsupported"
    for index in range(module.REPLAY_CAPACITY):
        assert await queue.preview("owner-a", unsupported, runtime, request_key="key-" + str(index)) == module._unsupported()
    assert await db[REPLAYS].count_documents({"user_id": "owner-a"}) == module.REPLAY_CAPACITY
    with pytest.raises(PreviewWorkerError, match="^preview_worker_busy$"):
        await queue.preview("owner-a", unsupported, runtime, request_key="overflow")
    assert await queue.preview("owner-a", unsupported, runtime, request_key="key-0") == module._unsupported()
    assert await db[SLOTS].count_documents({"state": "queued"}) == 0
    assert await db[WORKERS].count_documents({}) == 0
    index = await db[REPLAYS].index_information()
    assert any(v.get("expireAfterSeconds") == 0 and v.get("key") == [("expires_at", 1)] for v in index.values())
    latest = max(module._utc(r["expires_at"]) for r in await db[REPLAYS].find({"user_id": "owner-a"}).to_list(16))
    future = latest + timedelta(seconds=1)
    monkeypatch.setattr(mongomock, "utcnow", lambda: future.replace(tzinfo=None))
    monkeypatch.setattr(module, "_now", lambda: future)
    assert await db[REPLAYS].count_documents({"user_id": "owner-a"}) == 0
    assert await queue.preview("owner-a", unsupported, runtime, request_key="overflow") == module._unsupported()


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["", "has space", "x" * 161, "line\nbreak"])
async def test_invalid_request_keys_fail_before_queue_creation(db, key):
    _, runtime = await published(db)
    with pytest.raises(PreviewWorkerError) as error:
        await PreviewQueue(db).preview("owner-a", URL, runtime, request_key=key)
    assert error.value.code == "invalid_preview_request_key" and error.value.status_code == 422
    assert await db[REPLAYS].count_documents({}) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [False, True])
async def test_keyed_primary_ack_loss_recovers_without_any_original_http_consumer(db, monkeypatch, failure):
    config, runtime = await published(db)
    calls, lost_ack = 0, False

    class Permits:
        def __getattr__(self, name):
            return getattr(db[WORKERS], name)

        async def update_one(self, query, mutation, **kwargs):
            nonlocal lost_ack
            result = await db[WORKERS].update_one(query, mutation, **kwargs)
            if not lost_ack and mutation.get("$set", {}).get("state") in {"ready", "failed"} and result.matched_count:
                lost_ack = True
                raise OSError("synthetic committed result with lost acknowledgement")
            return result

    class WorkerDatabase:
        def __getitem__(self, name):
            return Permits() if name == WORKERS else db[name]

    async def child(*args):
        nonlocal calls
        calls += 1
        if failure:
            raise PreviewWorkerError("preview_worker_not_configured")
        return deepcopy(RESPONSE)

    monkeypatch.setattr(preview, "preview_in_worker", child)
    original = asyncio.create_task(PreviewQueue(db).preview("owner-a", URL, runtime, request_key="durable-key"))
    await queued(db)
    original.cancel()
    with pytest.raises(asyncio.CancelledError):
        await original
    await PreviewQueue(WorkerDatabase()).run_pending(["owner-a"], config)
    assert lost_ack
    if failure:
        with pytest.raises(PreviewWorkerError, match="^preview_worker_not_configured$"):
            await PreviewQueue(db).preview("owner-a", URL, runtime, request_key="durable-key")
    else:
        assert await PreviewQueue(db).preview("owner-a", URL, runtime, request_key="durable-key") == RESPONSE
    assert calls == 1
    assert await PreviewQueue(db).run_pending(["owner-a"], config) == {"processed": 0, "previews": []}


@pytest.mark.asyncio
async def test_expired_replay_gets_a_fresh_nonce_and_never_receives_old_worker_publication(db, monkeypatch):
    config, runtime = await published(db)
    clock = [datetime.now(timezone.utc)]
    monkeypatch.setattr(module, "_now", lambda: clock[0])
    monkeypatch.setattr(mongomock, "utcnow", lambda: clock[0].replace(tzinfo=None))
    calls, old_claim = 0, []

    async def child(*args):
        nonlocal calls
        calls += 1
        if calls == 1:
            old_claim.extend([await db[SLOTS].find_one({"user_id": "owner-a", "state": "running"}),
                              await db[WORKERS].find_one({"user_id": "owner-a", "state": "running"})])
        return {**RESPONSE, "scope": "observation-" + str(calls)}

    monkeypatch.setattr(preview, "preview_in_worker", child)
    first = asyncio.create_task(PreviewQueue(db).preview("owner-a", URL, runtime, request_key="reusable-key"))
    await queued(db)
    await PreviewQueue(db).run_pending(["owner-a"], config)
    assert (await first)["scope"] == "observation-1"
    replay = await db[REPLAYS].find_one({"user_id": "owner-a"})
    clock[0] = module._utc(replay["expires_at"]) + timedelta(seconds=1)
    assert await db[REPLAYS].count_documents({"user_id": "owner-a"}) == 0
    fresh = asyncio.create_task(PreviewQueue(db).preview("owner-a", URL, runtime, request_key="reusable-key"))
    await queued(db)
    new_replay = await db[REPLAYS].find_one({"user_id": "owner-a"})
    assert new_replay["request_nonce"] != replay["request_nonce"]
    assert not await PreviewQueue(db)._publish(*old_claim, result={**RESPONSE, "scope": "stale"})
    await PreviewQueue(db).run_pending(["owner-a"], config)
    assert (await fresh)["scope"] == "observation-2" and calls == 2


@pytest.mark.asyncio
async def test_keyed_deadline_is_not_extended_by_http_cancellation_or_later_retry(db, monkeypatch):
    _, runtime = await published(db)
    clock = [datetime.now(timezone.utc)]
    monkeypatch.setattr(module, "REQUEST_TIMEOUT_SECONDS", 210)
    monkeypatch.setattr(module, "_now", lambda: clock[0])
    monkeypatch.setattr(mongomock, "utcnow", lambda: clock[0].replace(tzinfo=None))
    first = asyncio.create_task(PreviewQueue(db).preview("owner-a", URL, runtime, request_key="never-extend"))
    await queued(db)
    original = await db[REPLAYS].find_one({"user_id": "owner-a"})
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    clock[0] = module._utc(original["deadline"]) + timedelta(seconds=1)
    for seconds in (1, 20):
        clock[0] = module._utc(original["deadline"]) + timedelta(seconds=seconds)
        with pytest.raises(PreviewWorkerError, match="^preview_worker_timeout$"):
            await PreviewQueue(db).preview("owner-a", URL, runtime, request_key="never-extend")
        current = await db[REPLAYS].find_one({"user_id": "owner-a"})
        assert current["deadline"] == original["deadline"]
        assert module._utc(current["expires_at"]) == module._utc(original["deadline"]) + timedelta(seconds=60)
    assert await db[WORKERS].count_documents({}) == 0


@pytest.mark.asyncio
async def test_same_request_key_is_isolated_per_owner_and_tracking_is_only_canonicalization(db, monkeypatch):
    config = private_config("owner-a", "owner-b")
    _, a = await published(db, config, "owner-a")
    _, b = await published(db, config, "owner-b")
    calls = []

    async def child(url, policy):
        calls.append(url)
        return {**RESPONSE, "url": url}

    monkeypatch.setattr(preview, "preview_in_worker", child)
    first = asyncio.create_task(PreviewQueue(db).preview("owner-a", URL + "&utm_source=a", a, request_key="private-key"))
    second = asyncio.create_task(PreviewQueue(db).preview("owner-b", URL + "&ref=b", b, request_key="private-key"))
    await queued(db, 2)
    await PreviewQueue(db).run_pending(["owner-a", "owner-b"], config)
    assert (await first)["url"] == URL
    assert (await second)["url"] == URL + "&ref=b"
    assert await PreviewQueue(db).preview("owner-a", URL + "&utm_source=retry", a, request_key="private-key") == {**RESPONSE, "url": URL}
    assert len(calls) == 2 and await db[REPLAYS].count_documents({}) == 2
    assert "private-key" not in json.dumps(await db[REPLAYS].find({}).to_list(16), default=str)


@pytest.mark.asyncio
async def test_worker_recomputes_private_execution_revision_even_if_metadata_claims_the_old_one(db, monkeypatch):
    config = private_config()
    config["profiles"][0]["selectors"] = {"card": ".approved-private-selector"}
    _, runtime = await published(db, config)
    wrong = deepcopy(config)
    wrong["profiles"][0]["selectors"]["card"] = ".unpublished-private-change"
    wrong.update({k: v for k, v in runtime.items() if k.startswith("_")})

    async def forbidden(*args):
        raise AssertionError("unpublished execution settings reached browser")

    monkeypatch.setattr(preview, "preview_in_worker", forbidden)
    request = asyncio.create_task(PreviewQueue(db).preview("owner-a", URL, runtime, request_key="execution-binding"))
    await queued(db)
    summary = await PreviewQueue(db).run_pending(["owner-a"], wrong)
    assert summary["previews"][0]["error_code"] == "preview_configuration_changed"
    with pytest.raises(PreviewWorkerError, match="^preview_configuration_changed$"):
        await request


@pytest.mark.asyncio
async def test_keyed_job_payload_cannot_differ_from_its_authoritative_replay_request(db, monkeypatch):
    config, runtime = await published(db)

    async def forbidden(*args):
        raise AssertionError("altered logical request reached browser")

    monkeypatch.setattr(preview, "preview_in_worker", forbidden)
    request = asyncio.create_task(PreviewQueue(db).preview("owner-a", URL, runtime, request_key="bound-payload"))
    await queued(db)
    await db[SLOTS].update_one({"user_id": "owner-a", "state": "queued"}, {"$set": {"url": URL + "&ref=tampered"}})
    await PreviewQueue(db).run_pending(["owner-a"], config)
    with pytest.raises(PreviewWorkerError, match="^preview_configuration_changed$"):
        await request


@pytest.mark.asyncio
@pytest.mark.parametrize("key", [None, "redacted-result"])
async def test_queue_public_response_retains_observations_without_private_execution_settings(db, monkeypatch, key):
    config, runtime = await published(db)
    observed = {"sort_verified": True, "raw_card_count": 17, "max_live_dom_cards": 12}
    private = {"dom_retention_limit": 40, "selectors": {"card": ".private-selector"},
               "browser_channel": "chrome", "max_requests": 100, "_private_probe_dir": "/private/evidence"}

    async def child(*args):
        return {**RESPONSE, "evidence": {**observed, **private}}

    monkeypatch.setattr(preview, "preview_in_worker", child)
    request = asyncio.create_task(PreviewQueue(db).preview("owner-a", URL, runtime, request_key=key))
    await queued(db)
    await PreviewQueue(db).run_pending(["owner-a"], config)
    expected = {**RESPONSE, "evidence": observed}
    assert await request == expected
    if key is not None:
        assert await PreviewQueue(db).preview("owner-a", URL, runtime, request_key=key) == expected
    assert ".private-selector" not in json.dumps(await db[REPLAYS].find({}).to_list(16), default=str)
