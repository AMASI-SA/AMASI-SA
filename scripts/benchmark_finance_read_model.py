"""Synthetic-only native copy benchmark; no database, providers or source writes.

Run with PYTHONPATH=backend. This is reproducible capacity evidence, not a
production latency claim. Runtime admission remains independently enforced.
"""
from hashlib import sha256
import json
import resource
import time

from bson import BSON

from operational_balance_store import initial
from operational_finance_read_model import build_snapshot


def main():
    owner, stamp = "synthetic-finance-benchmark", "2026-12-04T00:00:00+03:00"
    state = initial(owner)
    state.update(status="active", started_at=stamp, revision=1)
    state["engine"] = {"as_of": stamp, "facts": {}, "obligations": {}, "issues": [], "audit": []}
    for index in range(1000):
        identity = f"bank-{index}"
        state["openings"][identity] = {"id": identity, "party_id": identity, "party_type": "bank",
                                       "name": "synthetic", "currency": "SAR", "amount": "1000.00", "direction": "for_us"}
    for index in range(10000):
        state["movements"].append({"id": sha256(str(index).encode()).hexdigest(), "kind": "correction",
            "direction": "incoming", "amount": "1.00", "party_type": "bank", "party_id": f"bank-{index % 1000}",
            "currency": "SAR", "allocations": [], "occurred_at": stamp})
    encoded = BSON.encode(state)
    started, cpu = time.perf_counter(), time.process_time()
    before_peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    snapshot = build_snapshot(state, owner)
    elapsed, used_cpu = time.perf_counter() - started, time.process_time() - cpu
    after_peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    assert BSON.encode(state) == encoded, "native source changed"
    assert all(p["actual"] == "1010.00" for p in snapshot["parties"])
    print(json.dumps({"synthetic_only": True, "production_load_tested": False,
                      "parties": 1000, "movements": 10000, "source_bson_bytes": len(encoded),
                      "snapshot_bson_bytes": len(BSON.encode(snapshot)),
                      "wall_seconds": round(elapsed, 4), "process_cpu_seconds": round(used_cpu, 4),
                      "peak_rss_increase_bytes": max(0, after_peak - before_peak) * 1024,
                      "source_unchanged": True}, sort_keys=True))


if __name__ == "__main__":
    main()
