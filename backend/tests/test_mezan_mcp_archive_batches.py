"""Native immutable archive slices; real Mongo and a synthetic >32 MiB root."""
from copy import deepcopy
import json
import time
import pytest

from mezan_mcp import finance_read as reads, finance_archive_batches as batch
from operational_state_pages import _encode
from operational_balance_archive import ArchiveError
from tests.test_mezan_mcp_finance_read import h, OWNER
from tests.test_google_ads_management import mongo_uri


@pytest.mark.asyncio
async def test_large_paged_root_resumes_without_full_hydration(h):
    # A synthetic archive deliberately exceeds the old aggregate byte limit.
    # Customer-like text is omitted by projection and never persisted here.
    value = [{"id": "movement-" + str(i), "amount": "12.01",
              "notes": "private-example-" + "x" * 250000} for i in range(140)]
    root, pages = _encode(OWNER, "movements", value, 12 * 1024 * 1024)
    assert root["size"] > reads.MAX_BYTES
    await h.db[reads.PAGES].insert_many(pages)
    del value, pages
    offset, cursor, result, metrics = 0, None, [], []
    while True:
        started, cpu = time.monotonic(), time.process_time()
        part = await batch.read_paged_batch(h.db, OWNER, "movements", root, "movements",
                       deadline=time.monotonic() + 15, offset=offset, cursor=cursor)
        result.extend(part["records"])
        metrics.append({**part["metrics"], "wall_ms": round((time.monotonic()-started)*1000),
                        "cpu_ms": round((time.process_time()-cpu)*1000)})
        assert part["metrics"]["native_decoded_bytes"] <= batch.MAX_BATCH_BYTES
        assert part["metrics"]["native_pages_read"] <= batch.MAX_BATCH_PAGES
        offset, cursor = part["next_offset"], part["cursor"]
        if part["done"]:
            break
    assert offset == len(result) == 140
    assert len({row["erpnext_source_key"] for row in result}) == 140
    assert all(row["value"]["amount"] == "12.01" for row in result)
    assert "private-example" not in json.dumps(result)
    print("MCP_ARCHIVE_SYNTHETIC_METRICS", json.dumps({"root_bytes": root["size"], "slices": metrics}))


@pytest.mark.asyncio
async def test_native_page_corruption_fails_closed(h):
    root, pages = _encode(OWNER, "movements", [{"id": "m1", "amount": "1"}], 5000)
    damaged = deepcopy(pages)
    damaged[0]["data"] = b"invalid"
    await h.db[reads.PAGES].insert_many(damaged)
    with pytest.raises(ArchiveError):
        await batch.read_paged_batch(h.db, OWNER, "movements", root, "movements",
                                      deadline=time.monotonic() + 5)


@pytest.mark.asyncio
async def test_native_map_and_nested_section_preserve_exact_values(h):
    value = {"report": {"bank": {"amount": "12.01"}, "cash": {"amount": "4.99"}},
             "unrelated": "private text"}
    root, pages = _encode(OWNER, "snapshot", value, 5000)
    await h.db[reads.PAGES].insert_many(pages)
    first = await batch.read_paged_batch(h.db, OWNER, "snapshot", root, "saved_balance_report",
                deadline=time.monotonic()+5, nested=("report",), limit=1)
    assert not first["done"] and first["records"][0]["value"]["amount"] == "12.01"
    last = await batch.read_paged_batch(h.db, OWNER, "snapshot", root, "saved_balance_report",
                deadline=time.monotonic()+5, nested=("report",), limit=1,
                offset=first["next_offset"], cursor=first["cursor"])
    assert last["done"] and last["records"][0]["value"]["amount"] == "4.99"
