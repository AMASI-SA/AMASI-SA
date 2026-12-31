"""Synthetic Mongo seam tests: no remote store, production database, or writes."""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest
from mongomock_motor import AsyncMongoMockClient

from competitor_observatory import service as module
from competitor_observatory.service import ALERTS, RUNS, SNAPSHOTS, SOURCES, ObservatoryError, ObservatoryService

NOW = datetime(2026, 12, 30, 20, 30, tzinfo=timezone.utc)
CONFIG = {"profiles": [], "timezone": "Asia/Riyadh", "schedule_times": ["15:00", "23:00"]}


def products(count=3, prefix="p"):
    return [{"product_id": f"{prefix}{i}", "title": f"منتج اصطناعي {i}",
             "url": f"https://shop.test/product/{prefix}{i}", "image_url": None, "rank": i + 1,
             "price": 100, "currency": "SAR", "availability": None, "rating": None, "rating_count": None}
            for i in range(count)]


def complete(items=None, **extra):
    return {"products": items if items is not None else products(), "complete": True, "sort_verified": True,
            "evidence": {"exhausted": True, "loader_disappeared": True}, **extra}


class SyntheticCollector:
    def __init__(self, results=None):
        self.results = list(results or [complete()])
        self.calls = 0

    async def preview_source(self, url, config):
        from competitor_observatory.safety import canonicalize_url
        normalized = canonicalize_url(url)
        return {"supported": True, "url": normalized, "store_name": "متجر اصطناعي",
                "scope": normalized.split("/category/")[-1], "sort": "best_selling", "sort_verified": True,
                "profile_id": "synthetic", "sample": products(1), "suggested_sources": []}

    async def collect_source(self, source, config):
        self.calls += 1
        result = self.results.pop(0)
        if isinstance(result, BaseException):
            raise result
        return deepcopy(result)


@pytest.fixture
def db():
    return AsyncMongoMockClient().db


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch):
    monkeypatch.setattr(module, "_now", lambda: NOW)


async def setup(db, results=None):
    collector = SyntheticCollector(results)
    service = ObservatoryService(db, collector=collector, config=CONFIG)
    source = await service.save_source("owner-one", {"url": "https://shop.test/category/one?sort=bestSell"})
    return service, collector, source


async def capture(service, source, *, day=30, hour=12, key=None, slot=None):
    stamp = NOW.replace(day=day, hour=hour)
    run = await service.queue_run("owner-one", source["id"], key, slot=slot, now=stamp)
    return await service.process_run("owner-one", run["id"], now=stamp)


@pytest.mark.asyncio
async def test_historical_report_keeps_observed_store_name_after_source_edit(db):
    service, collector, source = await setup(db, [complete(), complete()])
    await capture(service, source, day=28, key="old-store")
    original = collector.preview_source

    async def renamed(url, config):
        result = await original(url, config)
        return {**result, "store_name": "متجر اصطناعي آخر"}

    collector.preview_source = renamed
    await service.save_source("owner-one", {"url": "https://shop.test/category/two?sort=bestSell"}, source["id"])
    await capture(service, source, day=29, key="new-store")
    historical = await service.report("owner-one", source_id=source["id"], current_at=NOW.replace(day=28, hour=20).isoformat())
    latest = await service.report("owner-one", source_id=source["id"])
    assert historical["products"][0]["store_name"] == "متجر اصطناعي"
    assert latest["products"][0]["store_name"] == "متجر اصطناعي آخر"


@pytest.mark.asyncio
async def test_redirected_list_cannot_replace_the_original_scope_baseline(db):
    service, _, source = await setup(db, [complete(), complete(url="https://shop.test/category/two?sort=bestSell")])
    await capture(service, source, day=28, key="original-scope")
    first = await service.report("owner-one", source_id=source["id"])
    changed = await capture(service, source, day=29, key="redirected-scope")
    assert changed["status"] == "quarantined"
    assert changed["error_code"] == "source_scope_changed"
    after = await service.report("owner-one", source_id=source["id"])
    assert after["comparison"]["current_at"] == first["comparison"]["current_at"]
    assert all(row["delta_rank"] is None for row in after["products"])
    alerts = (await service.list_alerts("owner-one"))["alerts"]
    assert {row["type"] for row in alerts if row["run_id"] == changed["id"]} == {"collection_failure"}


def test_destination_gate_removes_tracking_but_preserves_scope_parameters(db):
    service = ObservatoryService(db, config={})
    source = {"url": "https://shop.test/category/one?sort=bestSell"}
    assert service._quality_problem(complete(url=source["url"] + "&utm_source=synthetic"), source) is None
    assert service._quality_problem(complete(url="https://shop.test/category/one?sort=bestSell&filter=new"), source) == "source_scope_changed"


@pytest.mark.asyncio
async def test_source_tracking_dedup_preserves_sort_and_owner_isolation(db):
    service, _, source = await setup(db)
    same = await service.save_source("owner-one", {"url": source["url"] + "&utm_source=fixture"})
    other_sort = await service.save_source("owner-one", {"url": "https://shop.test/category/one?sort=bestSell&page=2"})
    other_owner = await service.save_source("owner-two", {"url": source["url"]})
    assert same["id"] == source["id"]
    assert other_sort["id"] != source["id"] and other_owner["id"] != source["id"]
    assert "sort=bestSell" in same["url"]
    assert len((await service.list_sources("owner-one"))["sources"]) == 2
    with pytest.raises(ObservatoryError, match="source_not_found"):
        await service.queue_run("owner-two", source["id"])


@pytest.mark.asyncio
async def test_pause_resume_works_offline_and_keeps_definition(db):
    service, collector, source = await setup(db)
    async def unavailable(*args):
        raise OSError("network unavailable")
    collector.preview_source = unavailable
    paused = await service.save_source("owner-one", {"enabled": False}, source["id"])
    assert paused["active"] is False and paused["enabled"] is False
    assert paused["definition_key"] == source["definition_key"]
    assert (await service.enqueue_due("owner-one", now=NOW))["runs"] == []
    resumed = await service.save_source("owner-one", {"enabled": True}, source["id"])
    assert resumed["active"] is True


@pytest.mark.asyncio
async def test_first_complete_capture_baseline_and_durable_idempotency(db):
    service, collector, source = await setup(db)
    first = await capture(service, source, key="same-click")
    again = await service.queue_run("owner-one", source["id"], "same-click")
    assert first["id"] == again["id"] and again["status"] == "succeeded"
    assert await service.process_run("owner-one", first["id"], now=NOW) is None
    assert collector.calls == 1
    report = await service.report("owner-one", source["id"])
    assert report["comparison"]["baseline_only"] is True
    assert all(row["status"] == "baseline" and row["delta_rank"] is None for row in report["products"])
    assert report["total"] == 3
    assert (await service.list_alerts("owner-one"))["alerts"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("bad,reason", [
    (complete(complete=False), "incomplete_collection"),
    (complete(sort_verified=False), "sort_not_verified"),
    (complete(evidence={"exhausted": False}), "missing_exhaustion_proof"),
    (complete(items=[]), "invalid_product_count"),
])
async def test_incomplete_sort_or_exhaustion_failure_keeps_last_success(db, bad, reason):
    service, _, source = await setup(db, [complete(), bad])
    good = await capture(service, source, day=29)
    failed = await capture(service, source)
    assert failed["status"] == "quarantined" and failed["error_code"] == reason
    stored = await db[SOURCES].find_one({"id": source["id"]})
    assert stored["last_success_snapshot_id"] == good["snapshot_id"]
    assert stored["last_success_at"].startswith("2026-12-29")
    assert (await service.report("owner-one", source["id"]))["comparison"]["current_at"].startswith("2026-12-29")
    assert (await service.list_alerts("owner-one"))["alerts"][0]["type"] == "collection_failure"


@pytest.mark.asyncio
async def test_network_failure_is_sanitized_and_does_not_create_snapshot(db):
    service, _, source = await setup(db, [OSError("secret header or private URL")])
    result = await capture(service, source)
    assert result["status"] == "failed" and result["error_code"] == "collection_failed"
    assert "secret" not in str(result)
    assert await db[SNAPSHOTS].count_documents({}) == 0


@pytest.mark.asyncio
async def test_suspicious_large_drop_is_quarantined(db):
    service, _, source = await setup(db, [complete(products(500)), complete(products(100))])
    await capture(service, source, day=29)
    result = await capture(service, source)
    assert result["status"] == "quarantined" and result["error_code"] == "suspicious_product_count_drop"
    assert (await service.report("owner-one", source["id"]))["total"] == 500


@pytest.mark.asyncio
async def test_two_lists_same_product_have_independent_rank_and_flags(db):
    first = products(3)
    second = [first[2], first[0], first[1]]
    second = [dict(row, rank=i + 1) for i, row in enumerate(second)]
    already_in_second = {**products(1, prefix="later")[0], "rank": 4}
    second.append(already_in_second)
    service, collector, one = await setup(db, [complete(first), complete(second)])
    two = await service.save_source("owner-one", {"url": "https://shop.test/category/two?sort=bestSell"})
    await capture(service, one)
    await capture(service, two)
    await service.set_flags("owner-one", one["id"], "p2", {"favorite": True})
    report = await service.report("owner-one")
    shared = [row for row in report["products"] if row["product_id"] == "p2"]
    assert sorted((row["rank"], row["favorite"]) for row in shared) == [(1, False), (3, True)]
    assert report["comparison"]["independent_lists"] is True
    assert collector.calls == 2
    collector.results.append(complete(first + [already_in_second]))
    await capture(service, one, hour=20)
    later = await service.report("owner-one")
    occurrences = [row for row in later["products"] if row["product_id"] == already_in_second["product_id"]]
    added = next(row for row in occurrences if row["source_id"] == one["id"])
    baseline = next(row for row in occurrences if row["source_id"] == two["id"])
    assert added["status"] == "new" and added["first_observed_in_list"] is True
    assert baseline["status"] == "baseline" and baseline["first_observed_in_list"] is False
    assert all(row["previous_rank"] is None and row["delta_rank"] is None for row in occurrences)
    assert later["comparison"]["independent_lists"] is True and later["summary"]["new"] == 1
    assert collector.calls == 3


@pytest.mark.asyncio
async def test_exact_799_movement_and_changed_product_link_through_report(db):
    first = products(863)
    target = first.pop()
    second = list(first)
    target = dict(target, url="https://shop.test/renamed/stable-product")
    second.insert(63, target)
    first.append(dict(target, url="https://shop.test/product/p862"))
    second = [dict(row, rank=i + 1) for i, row in enumerate(second)]
    service, _, source = await setup(db, [complete(first), complete(second)])
    await capture(service, source, day=29)
    await capture(service, source)
    report = await service.report("owner-one", source["id"], filter="strong_risers")
    row = next(row for row in report["products"] if row["product_id"] == "p862")
    assert (row["previous_rank"], row["rank"], row["delta_rank"]) == (863, 64, 799)
    assert row["url"] == "https://shop.test/renamed/stable-product"
    assert row["first_seen_at"].startswith("2026-12-29")
    assert any(alert["type"] == "strong_risers" for alert in (await service.list_alerts("owner-one"))["alerts"])


@pytest.mark.asyncio
async def test_previous_valid_same_definition_and_custom_dates(db):
    service, _, source = await setup(db, [complete(), complete(sort_verified=False), complete()])
    await capture(service, source, day=28)
    await capture(service, source, day=29)
    await capture(service, source)
    report = await service.report("owner-one", source["id"])
    assert report["comparison"]["baseline_at"].startswith("2026-12-28")
    assert report["comparison"]["gap_hours"] == 48
    custom = await service.report("owner-one", source["id"], comparison="custom",
        baseline_at="2026-12-28T23:00:00+03:00", current_at="2026-12-30T23:00:00+03:00")
    assert custom["comparison"]["baseline_at"].startswith("2026-12-28")
    changed = await service.save_source("owner-one", {"url": "https://shop.test/category/replacement?sort=bestSell"}, source["id"])
    assert changed["definition_key"] != source["definition_key"]
    assert (await service.report("owner-one", source["id"]))["products"] == []


@pytest.mark.asyncio
async def test_yesterday_matches_exact_scheduled_slot_and_exposes_missing_gap(db):
    service, _, source = await setup(db, [complete(), complete(), complete()])
    await capture(service, source, day=29, hour=12, slot="2026-12-29T15:00:00+03:00")
    await capture(service, source, day=30, hour=12, slot="2026-12-30T15:00:00+03:00")
    report = await service.report("owner-one", source["id"], comparison="yesterday_slot")
    assert report["comparison"]["baseline_slot"] == "2026-12-29T12:00:00+00:00"
    await capture(service, source, day=30, hour=20, slot="2026-12-30T23:00:00+03:00")
    missing = await service.report("owner-one", source["id"], comparison="yesterday_slot")
    assert missing["comparison"]["missing_reason"] == "yesterday_slot_missing"
    assert missing["comparison"]["comparison_available"] is False
    assert missing["comparison"]["baseline_only"] is False
    assert all(row["status"] == "uncompared" and row["delta_rank"] is None for row in missing["products"])


@pytest.mark.asyncio
async def test_scheduled_round_restart_is_idempotent_and_paused_sources_excluded(db):
    service, _, source = await setup(db)
    first = await service.enqueue_due("owner-one", now=NOW)
    restarted = ObservatoryService(db, collector=SyntheticCollector(), config=CONFIG)
    again = await restarted.enqueue_due("owner-one", now=NOW + timedelta(minutes=5))
    assert first["runs"][0]["id"] == again["runs"][0]["id"]
    assert await db[RUNS].count_documents({}) == 1
    assert (await restarted.run_pending("owner-one", now=NOW))["processed"] == 1
    assert (await restarted.run_pending("owner-one", now=NOW))["processed"] == 0
    assert len((await db[SOURCES].find_one({"id": source["id"]}))["accepted_snapshots"]) == 1


@pytest.mark.asyncio
async def test_running_list_has_no_overlap_even_for_different_jobs(db):
    entered, release = asyncio.Event(), asyncio.Event()
    class Blocking(SyntheticCollector):
        async def collect_source(self, source, config):
            self.calls += 1
            if self.calls == 1:
                entered.set()
                await release.wait()
            return complete()
    collector = Blocking()
    service = ObservatoryService(db, collector=collector, config=CONFIG)
    source = await service.save_source("owner-one", {"url": "https://shop.test/category/one"})
    one = await service.queue_run("owner-one", source["id"], "one", now=NOW)
    two = await service.queue_run("owner-one", source["id"], "two", now=NOW)
    task = asyncio.create_task(service.process_run("owner-one", one["id"], now=NOW))
    await entered.wait()
    assert await service.process_run("owner-one", two["id"], now=NOW) is None
    assert (await db[RUNS].find_one({"id": two["id"]}))["status"] == "queued"
    release.set()
    assert (await task)["status"] == "succeeded"
    assert (await service.process_run("owner-one", two["id"], now=NOW))["status"] == "succeeded"
    assert collector.calls == 2


@pytest.mark.asyncio
async def test_expired_same_run_takeover_fences_old_worker(db):
    entered, release = asyncio.Event(), asyncio.Event()
    class Blocking(SyntheticCollector):
        async def collect_source(self, source, config):
            self.calls += 1
            if self.calls == 1:
                entered.set()
                await release.wait()
                return complete(products(3, "stale"))
            return complete(products(3, "fresh"))
    collector = Blocking()
    service = ObservatoryService(db, collector=collector, config=CONFIG)
    source = await service.save_source("owner-one", {"url": "https://shop.test/category/one"})
    run = await service.queue_run("owner-one", source["id"], "same-run", now=NOW)
    task = asyncio.create_task(service.process_run("owner-one", run["id"], now=NOW))
    await entered.wait()
    later = NOW + timedelta(seconds=module.LEASE_SECONDS + 1)
    recovered = await service.process_run("owner-one", run["id"], now=later)
    assert recovered["status"] == "succeeded"
    release.set()
    assert (await task)["status"] == "lease_lost"
    stored = await db[SOURCES].find_one({"id": source["id"]})
    assert len(stored["accepted_snapshots"]) == 1
    accepted = await db[SNAPSHOTS].find_one({"_id": stored["last_success_snapshot_id"]})
    assert accepted["products"][0]["product_id"] == "fresh0"
    # Two attempts may be retained as evidence; exactly one snapshot is authoritative.
    assert await db[SNAPSHOTS].count_documents({}) == 2


@pytest.mark.asyncio
async def test_source_commit_reconciles_worker_crash_before_run_status(db):
    service, collector, source = await setup(db)
    result = await capture(service, source)
    await db[RUNS].update_one({"id": result["id"]}, {"$set": {"status": "running", "lease_token": "lost",
        "lease_until": "2026-12-29T00:00:00+00:00"}})
    resumed = await service.process_run("owner-one", result["id"], now=NOW)
    assert resumed["status"] == "succeeded" and resumed["snapshot_id"] == result["snapshot_id"]
    assert collector.calls == 1 and await db[SNAPSHOTS].count_documents({}) == 1


@pytest.mark.asyncio
async def test_long_absence_return_and_history_unknown_not_out_of_stock(db):
    service, _, source = await setup(db, [complete(products(1, "old")), complete(products(1, "other")),
        complete(products(1, "other")), complete(products(1, "old"))])
    for day in (27, 28, 29, 30):
        await capture(service, source, day=day)
    report = await service.report("owner-one", source["id"])
    assert report["products"][0]["status"] == "returning"
    assert report["products"][0]["first_seen_at"].startswith("2026-12-27")
    history = await service.product_history("owner-one", source["id"], "old0")
    assert [point["present"] for point in history["points"]] == [True, False, False, True]
    assert all(point["availability"] is None for point in history["points"])


@pytest.mark.asyncio
async def test_tenant_queries_flags_alerts_and_collections_are_isolated(db):
    service, _, source = await setup(db, [complete(sort_verified=False)])
    await capture(service, source)
    alert = (await service.list_alerts("owner-one"))["alerts"][0]
    assert (await service.list_runs("owner-two"))["runs"] == []
    assert (await service.list_alerts("owner-two"))["alerts"] == []
    assert (await service.report("owner-two"))["products"] == []
    with pytest.raises(ObservatoryError, match="source_not_found"):
        await service.set_flags("owner-two", source["id"], "p0", {"favorite": True})
    with pytest.raises(ObservatoryError, match="alert_not_found"):
        await service.acknowledge_alert("owner-two", alert["id"])
    assert (await service.acknowledge_alert("owner-one", alert["id"]))["acknowledged"] is True
    assert all(name.startswith("competitor_observatory_") for name in await db.list_collection_names())


@pytest.mark.asyncio
async def test_stale_definition_queued_run_is_superseded_without_collection(db):
    service, collector, source = await setup(db)
    run = await service.queue_run("owner-one", source["id"], "queued-before-edit")
    await service.save_source("owner-one", {"url": "https://shop.test/category/changed"}, source["id"])
    assert await service.process_run("owner-one", run["id"], now=NOW) is None
    assert (await db[RUNS].find_one({"id": run["id"]}))["status"] == "superseded"
    assert collector.calls == 0


@pytest.mark.asyncio
async def test_report_pagination_and_explicit_unknown_filter(db):
    service, _, source = await setup(db)
    await capture(service, source)
    first = await service.report("owner-one", source["id"], limit=2)
    second = await service.report("owner-one", source["id"], limit=2, offset=2)
    assert first["has_more"] is True and second["has_more"] is False
    assert [row["product_id"] for row in first["products"] + second["products"]] == ["p0", "p1", "p2"]
    with pytest.raises(ObservatoryError, match="unsupported_report_filter"):
        await service.report("owner-one", filter="invented")


@pytest.mark.asyncio
async def test_private_disabled_schedule_never_creates_jobs(db):
    service, _, _ = await setup(db)
    service.config = {"profiles": [], "schedule_times": []}
    assert (await service.enqueue_due("owner-one", now=NOW))["runs"] == []
    assert await db[RUNS].count_documents({}) == 0


@pytest.mark.asyncio
async def test_pause_cancels_already_queued_scheduled_capture(db):
    service, collector, source = await setup(db)
    due = await service.enqueue_due("owner-one", now=NOW)
    await service.save_source("owner-one", {"enabled": False}, source["id"])
    result = await service.process_run("owner-one", due["runs"][0]["id"], now=NOW)
    assert result["status"] == "skipped_paused" and collector.calls == 0
    assert await db[SNAPSHOTS].count_documents({}) == 0


@pytest.mark.asyncio
async def test_complete_partial_complete_never_alerts_or_compares_from_partial(db):
    initial = products(3)
    partial = products(1, "partial-only")
    final = [dict(initial[2], rank=1, price=80), dict(initial[0], rank=2), dict(initial[1], rank=3)]
    service, _, source = await setup(db, [complete(initial), complete(partial, complete=False), complete(final)])
    first = await capture(service, source, day=28)
    await capture(service, source, day=29)
    alerts_after_partial = (await service.list_alerts("owner-one"))["alerts"]
    assert len(alerts_after_partial) == 1 and alerts_after_partial[0]["type"] == "collection_failure"
    second = await capture(service, source)
    report = await service.report("owner-one", source["id"])
    moved = next(row for row in report["products"] if row["product_id"] == "p2")
    assert moved["previous_rank"] == 3 and moved["rank"] == 1 and moved["delta_rank"] == 2
    assert moved["price_delta"] == -20
    assert report["comparison"]["baseline_at"].startswith("2026-12-28")
    assert "partial-only0" not in str(report)
    source_doc = await db[SOURCES].find_one({"id": source["id"]})
    assert len(source_doc["accepted_snapshots"]) == 2
    assert source_doc["last_success_snapshot_id"] == second["snapshot_id"] != first["snapshot_id"]


@pytest.mark.asyncio
async def test_changed_scope_starts_new_series_and_history_keeps_both_without_joining(db):
    service, _, source = await setup(db, [complete(), complete()])
    await capture(service, source, day=28)
    original_definition = source["definition_key"]
    changed = await service.save_source("owner-one", {"url": "https://shop.test/category/new-scope?sort=bestSell"}, source["id"])
    await capture(service, changed)
    report = await service.report("owner-one", source["id"])
    assert report["comparison"]["baseline_only"] is True
    assert report["comparison"]["definition_key"] == changed["definition_key"] != original_definition
    assert all(row["delta_rank"] is None for row in report["products"])
    history = await service.product_history("owner-one", source["id"], "p0")
    assert len(history["series"]) == 2
    assert [point["current_series"] for point in history["points"]] == [False, True]
    assert history["points"][0]["definition_key"] != history["points"][1]["definition_key"]
    historical = await service.report("owner-one", source["id"], current_at="2026-12-28T23:00:00+03:00")
    assert historical["total"] == 3
    assert historical["comparison"]["definition_key"] == original_definition
    assert historical["comparison"]["current_series"] is False
    assert all(row["definition_key"] == original_definition and row["current_series"] is False
               for row in historical["products"])


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [OSError("operator-private-path"), ValueError("private-json-value"), TypeError("bad-config")])
async def test_private_configuration_failure_keeps_constructor_safe_and_scope_unavailable(db, monkeypatch, failure):
    from competitor_observatory import private_config
    def unavailable():
        raise failure
    monkeypatch.setattr(private_config, "load_private_config", unavailable)
    service = ObservatoryService(db)
    assert service.configuration_error == "observatory_configuration_unavailable"
    assert service.config["profiles"] == [] and service.config["schedule_times"] == []
    actions = [
        lambda: service.initialize(), lambda: service.list_sources("owner-one"),
        lambda: service.preview("owner-one", "https://shop.test/category/one"),
        lambda: service.save_source("owner-one", {"url": "https://shop.test/category/one"}),
        lambda: service.queue_run("owner-one", "source"), lambda: service.enqueue_due("owner-one"),
        lambda: service.list_runs("owner-one"), lambda: service.run_pending(),
        lambda: service.report("owner-one"), lambda: service.product_history("owner-one", "source", "p0"),
        lambda: service.set_flags("owner-one", "source", "p0", {"favorite": True}),
        lambda: service.list_alerts("owner-one"), lambda: service.acknowledge_alert("owner-one", "alert"),
        lambda: service.preview_archive("owner-one", {}),
        lambda: service.import_archive("owner-one", {}, "token"),
    ]
    for action in actions:
        with pytest.raises(ObservatoryError) as error:
            await action()
        assert error.value.status_code == 503
        assert error.value.code == "observatory_configuration_unavailable"
        assert "private" not in str(error.value)
    assert await db.list_collection_names() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("contents", [None, "{malformed-json", '[]', '{"version":0,"profiles":[]}'])
async def test_missing_or_malformed_external_config_never_raises_during_service_construction(db, monkeypatch, tmp_path, contents):
    path = tmp_path / "operator-owned-observatory.json"
    if contents is not None:
        path.write_text(contents, encoding="utf-8")
    monkeypatch.setenv("COMPETITOR_OBSERVATORY_CONFIG", str(path))
    service = ObservatoryService(db)
    assert service.configuration_error == "observatory_configuration_unavailable"
    with pytest.raises(ObservatoryError) as error:
        await service.list_sources("owner-one")
    assert error.value.status_code == 503


@pytest.mark.asyncio
async def test_absent_private_setting_remains_disabled_without_configuration_error(db, monkeypatch):
    monkeypatch.delenv("COMPETITOR_OBSERVATORY_CONFIG", raising=False)
    service = ObservatoryService(db)
    result = await service.list_sources("owner-one")
    assert service.configuration_error is None and result["configuration_error"] is None
    assert result["schedule"]["enabled"] is False


@pytest.mark.asyncio
async def test_new_definition_clears_current_success_while_preserving_old_history(db):
    service, _, source = await setup(db)
    await capture(service, source, day=28)
    before = (await service.list_sources("owner-one"))["sources"][0]
    assert before["last_success_count"] == 3 and before["last_run_status"] == "succeeded"
    changed = await service.save_source("owner-one", {"url": "https://shop.test/category/new-scope"}, source["id"])
    for field in ("last_success_at", "last_success_count", "last_success_snapshot_id", "last_success_definition_key",
                  "last_run_at", "last_run_status", "last_error"):
        assert changed.get(field) is None
    history = await service.product_history("owner-one", source["id"], "p0")
    assert len(history["points"]) == 1 and history["points"][0]["current_series"] is False
    assert history["series"][0]["definition_key"] == source["definition_key"]
    assert (await service.report("owner-one", source["id"]))["products"] == []
    assert (await service.list_runs("owner-one"))["runs"][0]["status"] == "succeeded"


@pytest.mark.asyncio
async def test_returning_to_previous_source_definition_starts_another_fresh_series(db):
    service, _, source = await setup(db, [complete(), complete(), complete()])
    await capture(service, source, day=28)
    second = await service.save_source("owner-one", {"url": "https://shop.test/category/second-scope"}, source["id"])
    await capture(service, second, day=29)
    third = await service.save_source("owner-one", {"url": source["url"]}, source["id"])
    await capture(service, third)
    assert third["definition_signature"] == source["definition_signature"]
    assert len({source["definition_key"], second["definition_key"], third["definition_key"]}) == 3
    report = await service.report("owner-one", source["id"])
    assert report["comparison"]["baseline_only"] is True
    assert all(row["delta_rank"] is None and row["status"] == "baseline" for row in report["products"])
    assert len((await service.product_history("owner-one", source["id"], "p0"))["series"]) == 3


@pytest.mark.asyncio
async def test_slow_source_edit_does_not_overwrite_pause_while_preview_is_running(db):
    service, collector, source = await setup(db)
    original = collector.preview_source
    entered, release = asyncio.Event(), asyncio.Event()
    async def slow(url, config):
        entered.set()
        await release.wait()
        return await original(url, config)
    collector.preview_source = slow
    task = asyncio.create_task(service.save_source("owner-one", {"url": "https://shop.test/category/changed"}, source["id"]))
    await asyncio.wait_for(entered.wait(), timeout=5)
    await service.save_source("owner-one", {"enabled": False}, source["id"])
    release.set()
    with pytest.raises(ObservatoryError, match="source_changed_refresh_required"):
        await task
    stored = (await service.list_sources("owner-one"))["sources"][0]
    assert stored["enabled"] is False and stored["url"] == source["url"]


@pytest.mark.asyncio
async def test_default_preview_delegates_to_isolated_worker_seam(db, monkeypatch):
    import sys
    from types import ModuleType
    module = ModuleType("competitor_observatory.preview")
    calls = []
    async def worker(url, config):
        calls.append((url, config))
        return {"supported": False, "error_code": "synthetic_worker_result"}
    module.preview_in_worker = worker
    monkeypatch.setitem(sys.modules, "competitor_observatory.preview", module)
    service = ObservatoryService(db, config=CONFIG)
    result = await service.preview("owner-one", "https://shop.test/category/one")
    assert result["error_code"] == "synthetic_worker_result"
    assert calls == [("https://shop.test/category/one", CONFIG)]


@pytest.mark.asyncio
async def test_old_inflight_failure_never_overwrites_new_definition_status(db):
    service, collector, source = await setup(db)
    entered, release = asyncio.Event(), asyncio.Event()
    async def fails_after_edit(current_source, config):
        entered.set()
        await release.wait()
        raise OSError("synthetic old-series failure")
    collector.collect_source = fails_after_edit
    task = asyncio.create_task(capture(service, source))
    await asyncio.wait_for(entered.wait(), timeout=5)
    changed = await service.save_source("owner-one", {"url": "https://shop.test/category/another-scope"}, source["id"])
    release.set()
    result = await task
    assert result["status"] == "failed"
    current = (await service.list_sources("owner-one"))["sources"][0]
    assert current["definition_key"] == changed["definition_key"]
    assert current.get("last_run_status") is None and current.get("last_error") is None
    alert = (await service.list_alerts("owner-one"))["alerts"][0]
    assert alert["definition_key"] == source["definition_key"] != current["definition_key"]
