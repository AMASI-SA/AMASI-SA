"""Read-only performance evidence for exact candidate A, with disposable Mongo.

No production connection, financial synchronization or provider calls.
Fixture construction is excluded from the measured operation.
"""
import asyncio
from copy import deepcopy
import gc
import json
import os
import statistics
import time

import pytest

from mezan_mcp import finance_read as reads, finance_archive_batches as batch
from mezan_mcp import inventory_read as inventory
import operational_finance_read_model as model
from operational_balance_store import initial
from operational_state_pages import PAGED, prepare, _encode
from tests.test_google_ads_management import mongo_uri
from tests.test_mezan_mcp_finance_read import h, OWNER, payload, error
from tests.test_mezan_mcp_finance_snapshot import ready
from tests.test_mezan_mcp_inventory_snapshot import stock, native_row


def rss_bytes():
    with open("/proc/self/statm", encoding="ascii") as stream:
        return int(stream.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")


async def foreground_probe(db):
    start = time.monotonic()
    row = await db[reads.STATES].find_one({"_id": OWNER}, {"revision": 1})
    assert row is not None
    return (time.monotonic() - start) * 1000


async def measure(db, operation):
    gc.collect()
    baseline_rss = rss_bytes()
    baseline = [await foreground_probe(db) for _ in range(20)]
    start, cpu = time.monotonic(), time.process_time()
    peak, observed = baseline_rss, []
    task = asyncio.create_task(operation())
    try:
        while not task.done():
            peak = max(peak, rss_bytes())
            observed.append(await foreground_probe(db))
            await asyncio.wait({task}, timeout=.01)
        result = task.result()
        peak = max(peak, rss_bytes())
        metrics = {
            "wall_ms": round((time.monotonic() - start) * 1000, 2),
            "process_cpu_ms": round((time.process_time() - cpu) * 1000, 2),
            "sampled_peak_rss_growth_bytes": max(0, peak - baseline_rss),
            "baseline_foreground_median_ms": round(statistics.median(baseline), 3),
            "concurrent_foreground_median_ms": round(statistics.median(observed), 3) if observed else None,
            "concurrent_foreground_max_ms": round(max(observed), 3) if observed else None,
            "concurrent_foreground_samples": len(observed),
        }
        return result, metrics
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_report_copy_skips_real_above_limit_history(ready, monkeypatch):
    state = deepcopy(ready.state)
    # Ten thousand plausible-sized historical records; no private data.
    state["engine"]["audit"] = [
        {"id": str(i), "before": {"amount": "1.00"}, "after": {"amount": "2.00"},
         "note": ("synthetic archive fixture " * 144)}
        for i in range(10000)
    ]
    stored, pages = prepare(OWNER, initial(OWNER), initial(OWNER), state, 12 * 1024 * 1024)
    assert PAGED in stored
    root = stored[PAGED]["fields"]["engine.audit"]
    assert root["size"] > reads.MAX_BYTES
    await ready.db[reads.STATES].replace_one({"_id": OWNER}, stored)
    await ready.db[reads.PAGES].insert_many(pages)
    del state, pages
    assert error(await ready.call()) == "finance_mcp_capacity_exceeded"
    monkeypatch.setattr(model, "resource_sample", rss_bytes)
    before = await ready.db[reads.PAGES].count_documents({"owner_id": OWNER})
    result, metrics = await measure(ready.db, lambda: model.build_once(ready.db))
    assert result == "updated"
    t = time.monotonic()
    status = payload(await ready.call("balances"))
    amounts = payload(await ready.call("balances", section="parties", expected_revision=7))
    metrics["mcp_status_and_page_ms"] = round((time.monotonic()-t)*1000, 2)
    assert status["snapshot_complete"] and status["snapshot_revision"] == 7
    assert amounts["records"][0]["actual"] == "1000.00"
    assert await ready.db[reads.STATES].find_one({"_id": OWNER}) == stored
    assert await ready.db[reads.PAGES].count_documents({"owner_id": OWNER}) == before
    print("MCP_BENCHMARK", json.dumps({"scenario": "report_only_10000_audit_rows",
        "archive_root_bytes": root["size"], "archive_leaf_count": root["leaves"],
        "metrics": metrics}, sort_keys=True))


@pytest.mark.asyncio
async def test_bounded_archive_resume_rss(h):
    root, pages = _encode(OWNER, "movements", [
        {"id": "movement-" + str(i), "amount": "12.01", "notes": "synthetic-" + "x" * 250000}
        for i in range(140)
    ], 12 * 1024 * 1024)
    assert root["size"] > reads.MAX_BYTES
    await h.db[reads.PAGES].insert_many(pages)
    del pages
    async def scan():
        offset, cursor = 0, None
        counts = []
        keys = set()
        while True:
            part = await batch.read_paged_batch(h.db, OWNER, "movements", root, "movements",
                          deadline=time.monotonic()+15, offset=offset, cursor=cursor)
            counts.append(part["metrics"])
            for row in part["records"]:
                assert row["value"]["amount"] == "12.01"
                keys.add(row["erpnext_source_key"])
            offset, cursor = part["next_offset"], part["cursor"]
            if part["done"]:
                break
        assert offset == len(keys) == 140
        return counts
    counts, metrics = await measure(h.db, scan)
    assert max(c["native_decoded_bytes"] for c in counts) <= batch.MAX_BATCH_BYTES
    assert max(c["native_pages_read"] for c in counts) <= batch.MAX_BATCH_PAGES
    print("MCP_BENCHMARK", json.dumps({"scenario":"archive_resume_140_large_rows",
        "archive_root_bytes":root["size"], "slices":len(counts),
        "max_decoded_bytes_per_slice":max(c["native_decoded_bytes"] for c in counts),
        "max_native_pages_per_slice":max(c["native_pages_read"] for c in counts),
        "metrics":metrics},sort_keys=True))


@pytest.mark.asyncio
async def test_independent_inventory_copy_1000_rows(stock, monkeypatch):
    stock.stock_source["items"] = [native_row(i) for i in range(1000)]
    # Native source projection is mocked by the existing stock fixture.
    # The derived producer, Mongo writes and MCP paging are real.
    monkeypatch.setattr(model, "resource_sample", rss_bytes)
    result, metrics = await measure(stock.db, lambda: inventory.build_once(stock.db))
    assert result == "updated"
    t = time.monotonic()
    status = payload(await stock.stock_call())
    page = payload(await stock.stock_call(section="items", expected_generation=status["snapshot_generation"], offset=950, limit=50))
    metrics["mcp_status_and_page_ms"] = round((time.monotonic()-t)*1000,2)
    assert status["snapshot_complete"] and status["total_records"] == 1000
    assert len(page["records"]) == 50
    assert await stock.db[inventory.PAGES].count_documents({"owner_id":OWNER}) == 20
    print("MCP_BENCHMARK", json.dumps({"scenario":"inventory_derived_copy_1000_rows",
          "source_projection":"synthetic_fixture", "derived_pages":20, "metrics":metrics},sort_keys=True))
