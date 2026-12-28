"""Read the already-published immutable parts via public HTTPS without repushing."""
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
import datetime
import hashlib
import json
import time
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parent
PUBLISHED = ROOT / "transport/FINAL-RAW-01/PUBLISHED.json"
OUTPUT = ROOT / "transport/FINAL-RAW-READBACK-RECOVERY-01"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def save(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def main():
    OUTPUT.mkdir(parents=True, exist_ok=False)
    pub = json.loads(PUBLISHED.read_text(encoding="utf-8"))
    assert pub["commit"] == "d2b55d3a5021418e09c05287868b3d5271d57f1c"
    assert len(pub["files"]) == 24
    original = ROOT / "transport/FINAL-RAW-01"
    calls = json.loads((original / "CALLS.json").read_text(encoding="utf-8"))
    assert calls[-1]["exit"] == 1
    partial = (original / "readback-0.raw").read_bytes()
    error = (original / "readback-0.stderr").read_bytes()
    save(OUTPUT / "RECOVERY-START.json", {
        "recorded_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "published_commit": pub["commit"],
        "method": "Public raw.githubusercontent.com at the already-published immutable commit; four workers; no retry, authentication change, or repush",
        "original_failed_readback": {"exit": 1, "bytes": len(partial), "sha256": digest(partial), "stderr_sha256": digest(error), "stderr": error.decode("utf-8", errors="replace")},
        "no_Actions_GET_or_CI_source_production_action": True,
    })

    def read_one(index, row):
        url = "https://raw.githubusercontent.com/AMASI-SA/AMASI-SA/" + pub["commit"] + "/" + row["path"]
        receipt = {"index": index, "url": url, "expected_bytes": row["bytes"], "expected_sha256": row["sha256"], "started_utc": datetime.datetime.now(datetime.timezone.utc).isoformat()}
        start = time.monotonic()
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "AMASI-immutable-evidence-custody"})
            with urllib.request.urlopen(request, timeout=90) as response:
                receipt["status"] = response.status
                receipt["headers"] = dict(response.headers.items())
                data = response.read(row["bytes"] + 1)
            (OUTPUT / ("readback-" + str(index) + ".raw")).write_bytes(data)
            receipt.update({"bytes": len(data), "sha256": digest(data)})
            assert receipt["status"] == 200 and len(data) == row["bytes"] and digest(data) == row["sha256"]
            receipt["all_bytes_exact"] = True
            if index == 0:
                assert data[:len(partial)] == partial
                receipt["original_partial_is_exact_prefix"] = True
            receipt["exit"] = 0
        except Exception as exc:
            receipt["exit"] = 1
            receipt["error_type"] = type(exc).__name__
            receipt["error"] = str(exc)
        finally:
            receipt["elapsed_seconds"] = time.monotonic() - start
            save(OUTPUT / ("receipt-" + str(index) + ".json"), receipt)
        return receipt

    receipts = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(read_one, index, row) for index, row in enumerate(pub["files"])]
        for future in as_completed(futures):
            receipts.append(future.result())
    receipts.sort(key=lambda row: row["index"])
    save(OUTPUT / "RECEIPTS.json", receipts)
    assert len(receipts) == 24 and all(row["exit"] == 0 for row in receipts)
    save(OUTPUT / "REMOTE-VERIFIED.json", {"commit": pub["commit"], "files": pub["files"], "all_bytes_exact": True, "method": "Immutable public GitHub raw HTTPS; original Contents stream-CANCEL failure and exact partial prefix retained unchanged", "original_failed_readback": str(original / "readback-0.raw"), "original_failure_preserved": True})
    print(json.dumps({"commit": pub["commit"], "files": 24, "all_bytes_exact": True, "original_failure_preserved": True}, indent=2))


if __name__ == "__main__":
    main()
