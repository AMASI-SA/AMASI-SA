"""Verify already-published public Git bytes, without authentication or repush."""
from concurrent.futures import ThreadPoolExecutor, as_completed
import datetime
import hashlib
import json
import time
import urllib.request


def verify(output, publication, save):
    def one(index, row):
        url = "https://raw.githubusercontent.com/AMASI-SA/AMASI-SA/" + publication["commit"] + "/" + row["path"]
        receipt = {"url": url, "index": index, "expected_bytes": row["bytes"], "expected_sha256": row["sha256"], "started_utc": datetime.datetime.now(datetime.timezone.utc).isoformat()}
        tick = time.monotonic()
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "AMASI-immutable-evidence-custody"})
            with urllib.request.urlopen(request, timeout=90) as response:
                receipt["status"] = response.status
                receipt["headers"] = dict(response.headers.items())
                body = response.read(row["bytes"] + 1)
            (output / ("readback-" + str(index) + ".raw")).write_bytes(body)
            receipt.update({"bytes": len(body), "sha256": hashlib.sha256(body).hexdigest()})
            assert receipt["status"] == 200 and len(body) == row["bytes"] and receipt["sha256"] == row["sha256"]
            receipt.update({"exit": 0, "all_bytes_exact": True})
        except Exception as exc:
            receipt.update({"exit": 1, "error_type": type(exc).__name__, "error": str(exc)})
        receipt["elapsed_seconds"] = time.monotonic() - tick
        save(output / ("readback-" + str(index) + ".json"), receipt)
        return receipt

    rows = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(one, index, row) for index, row in enumerate(publication["files"])]
        for future in as_completed(futures):
            rows.append(future.result())
    rows.sort(key=lambda row: row["index"])
    save(output / "PUBLIC-READBACK-RECEIPTS.json", rows)
    assert len(rows) == len(publication["files"]) and all(row["exit"] == 0 for row in rows)
    save(output / "REMOTE-VERIFIED.json", {"commit": publication["commit"], "files": publication["files"], "all_bytes_exact": True, "method": "Fresh public immutable raw.githubusercontent.com HTTP200 responses, four workers; no token, repush, source change, or Actions GET."})
