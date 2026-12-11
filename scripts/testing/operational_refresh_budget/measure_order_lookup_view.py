"""Offline synthetic comparison; never connects to a provider or real database."""
import argparse
import asyncio
from collections import Counter
from contextlib import contextmanager
from copy import deepcopy
import json
import os
from pathlib import Path
import time
from unittest.mock import patch

import operational_balance_sources as sources
import operational_order_read_pages as pages
from operational_balance_store import digest
from test_operational_balance_sources import HardBoundaryDB, NOW, START


async def measure(count):
    if not hasattr(os, "pread"):
        def pread(fd, length, offset):
            os.lseek(fd, offset, os.SEEK_SET)
            return os.read(fd, length)
        os.pread = pread  # Single-reader Windows benchmark adapter only.
    items = [{"id": str(item), "product_id": str(item), "quantity": 1,
              "options": [{"id": str(option), "value": "synthetic option " * 10}
                          for option in range(4)],
              "description": "synthetic unrelated description " * 20} for item in range(4)]
    documents = [{"user_id": "owner", "order_number": str(index),
                  "salla_shipping_current": {"shipment_id": str(index), "tracking_number": str(index)},
                  "raw_by_source": {"salla_direct": {"id": str(index), "reference_id": str(index),
                      "created_at": "2020-01-01T00:00:00Z", "status": "cancelled",
                      "payment_method": "cod", "items": items}}} for index in range(count)]
    # An old, cancelled order remains a conflict witness for another order.
    documents[-1]["salla_shipping_current"]["tracking_number"] = "0"
    results = []
    original_reader, original_page, original_init = sources.refresh_source_rows, pages.OrderPages._page, pages.RawOrders.__init__
    original_stage = sources.refresh_stage
    for enabled in (False, True, True, False):
        spool = pages.OrderPages("owner")
        for document in documents:
            await spool.append(document)
        spool.finish()
        database, reads, timings, current = HardBoundaryDB({}), Counter(), Counter(), [None]
        async def reader(db, owner, name):
            return spool if name == "unified_orders" else await original_reader(db, owner, name)
        def counted(self, index):
            if self is spool:
                reads[current[0]] += 1
            return original_page(self, index)
        def constructor(self, source, *, prepare_lookups=False):
            return original_init(self, source, prepare_lookups=enabled and prepare_lookups)
        @contextmanager
        def stage(name):
            previous, current[0], started = current[0], name, time.perf_counter()
            try:
                with original_stage(name):
                    yield
            finally:
                timings[name] += (time.perf_counter() - started) * 1000
                current[0] = previous
        started = time.perf_counter()
        try:
            with patch.object(sources, "refresh_source_rows", reader), patch.object(pages.RawOrders, "__init__", constructor), \
                    patch.object(pages.OrderPages, "_page", counted), patch.object(sources, "refresh_stage", stage):
                result = await sources.collect_sources(database, "owner", START, NOW)
            results.append({"lookup_view": enabled, "elapsed_ms": round((time.perf_counter()-started)*1000, 3),
                "full_result_sha256": digest(result), "parent_bson_bytes": spool.raw_size,
                "parent_page_reads": dict(reads), "stage_ms": {key: round(value, 3) for key, value in timings.items()},
                "lookup_bson_bytes": sum(view.raw_size for view in spool.derived_pages)})
        finally:
            spool.close()
        print(json.dumps(results[-1]), flush=True)
    assert len({row["full_result_sha256"] for row in results}) == 1
    return {"synthetic": True, "production_verified": False, "rows": count, "runs": results,
            "all_financial_results_equal": True}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--rows", type=int, default=20958)
    parser.add_argument("--output", type=Path, required=True)
    arguments = parser.parse_args()
    arguments.output.write_text(json.dumps(asyncio.run(measure(arguments.rows)), indent=2), encoding="utf-8")
