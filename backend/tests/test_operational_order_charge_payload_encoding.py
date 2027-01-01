"""Synthetic payload-work regression; no jobs, DB, configured identity or provider.

The runtime checkpoint is an explicit test seam. No whole-report throughput or
production diagnosis is inferred from the count of canonical encodings.
"""
from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import asyncio
import json
import sys
from types import SimpleNamespace

from bson import BSON
import pytest
import operational_order_charge_export as export


@pytest.fixture(autouse=True)
def isolated_preparation_checkpoint(monkeypatch):
    monkeypatch.setitem(sys.modules, "operational_financial_activity_runtime",
                        SimpleNamespace(preparation_checkpoint=lambda: None))


def capture(count=17):
    owner, start, as_of = "synthetic-charge-owner", "2026-11-01T00:00:00+00:00", "2027-01-01T12:00:00+00:00"
    instant = datetime(2027, 1, 1, 11, tzinfo=timezone.utc)
    engine = {"as_of": as_of, "facts": {}, "obligations": {}, "issues": [],
              "order_versions": {}, "provider_fee_inputs": {"orders": {}}}
    for i in range(count):
        oid, number = f"synthetic-{i:03}", f"number-{i:03}"
        engine["provider_fee_inputs"]["orders"][oid] = {
            "order_number": number, "created_at": instant, "updated_at": instant}
        engine["order_versions"][oid] = "synthetic-v1"
        engine["facts"]["shipping:" + oid] = {
            "id": "shipping:" + oid, "cost": "3.50", "fee_currency": "SAR",
            "component_mode": False, "delivered_at": instant}
        engine["facts"]["delivery_event:" + oid] = {
            "schema": 1, "order_id": oid, "order_number": number,
            "order_created_at": instant, "delivered_at": instant,
            "party_id": "synthetic-courier", "party_type": "courier"}
        engine["issues"].append({"code": "synthetic_évidence_أ", "order_id": oid})
    state = {"_id": owner, "owner_id": owner, "status": "active", "revision": 1,
             "started_at": start, "engine": engine}
    source = {"revision": 1, "status": "active", "started_at": start, "as_of": as_of}
    value = export.capture_source(
        state, {"status": "active", "started_at": start, "as_of": as_of},
        owner=owner, source=source,
        release={"source_git_sha": "2" * 40, "release_id": "rg5-" + "1" * 64},
        generation="3" * 32, started_at=instant, job_id="4" * 64)
    assert value is not None
    return value


def canonical(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode()


def check_proofs(built):
    assert built.manifest["page_count"] == len(built.pages)
    assert built.manifest["total_bytes"] == sum(len(BSON.encode(p)) for p in built.pages)
    for page in built.pages:
        payload = page["payload"]
        assert page["content_sha256"] == sha256(canonical(payload)).hexdigest()
        leaf = sha256(canonical([page["_id"], page["content_sha256"]])).digest()
        index = page["leaf_index"]
        for sibling in page["proof"]:
            leaf = sha256(sibling + leaf if index & 1 else leaf + sibling).digest()
            index //= 2
        assert leaf.hex() == built.manifest["root_sha256"]
        assert len(BSON.encode(page)) <= 16 * 1024


def test_one_canonical_encoding_per_payload_keeps_values_proofs_and_idempotency(monkeypatch):
    value = capture()
    before = deepcopy(value.state)
    counts = Counter()
    def observed(item, **kwargs):
        if isinstance(item, dict) and "shipping_facts" in item:
            counts[item["order_id"]] += 1
        return json.dumps(item, **kwargs)
    monkeypatch.setattr(export, "json", SimpleNamespace(dumps=observed))
    first = export.build_capture(value)
    assert counts == {f"synthetic-{i:03}": 1 for i in range(17)}
    check_proofs(first)
    assert not first.manifest["unavailable_rows"]
    for page in first.pages:
        row = page["payload"]
        assert row["shipping_facts"]["shipping:" + row["order_id"]]["cost"] == "3.50"
        assert row["shipping_facts"]["shipping:" + row["order_id"]]["component_mode"] is False
        assert row["native_order"]["created_at"] == "2027-01-01T11:00:00+00:00"
        assert row["issues"] == [{"code": "synthetic_évidence_أ", "order_id": row["order_id"]}]
        assert row["payment_entry"] is None  # no fee proof is never converted to zero
    counts.clear()
    assert export.build_capture(value) == first
    assert counts == {f"synthetic-{i:03}": 1 for i in range(17)}
    assert value.state == before


def test_oversized_payload_stays_explicitly_unavailable_without_partial_proof():
    value = capture(1)
    value.state["engine"]["issues"][0]["code"] = "x" * (14 * 1024 + 1)
    before = deepcopy(value.state)
    built = export.build_capture(value)
    assert built.pages[0]["payload"] == {
        "order_id": "synthetic-000", "order_number": "number-000",
        "unavailable": "native_charge_export_order_capacity"}
    assert built.manifest["unavailable_rows"] == {"native_charge_export_order_capacity": 1}
    check_proofs(built)
    assert value.state == before


def test_duplicate_order_number_keeps_original_identity_denial():
    value = capture(2)
    for row in value.state["engine"]["provider_fee_inputs"]["orders"].values():
        row["order_number"] = "ambiguous"
    for key, row in value.state["engine"]["facts"].items():
        if key.startswith("delivery_event:"):
            row["order_number"] = "ambiguous"
    built = export.build_capture(value)
    assert built.manifest["unavailable_rows"] == {"native_charge_export_order_identity_ambiguous": 2}
    assert all(set(p["payload"]) == {"order_id", "order_number", "unavailable"} for p in built.pages)
    check_proofs(built)


@pytest.mark.parametrize("invalid", [float("nan"), object()])
def test_nonfinite_and_unsupported_projected_values_remain_denied(invalid):
    value = capture(1)
    value.state["engine"]["facts"]["shipping:synthetic-000"]["cost"] = invalid
    with pytest.raises(export.ExportUnavailable, match="^native_charge_export_value_invalid$"):
        export.build_capture(value)


def test_original_cpu_ceiling_still_refuses_without_reset_or_increase(monkeypatch):
    assert export.MAX_CPU_SECONDS == 1.5
    times = iter([0.0, 2.0])
    monkeypatch.setattr(export, "time", SimpleNamespace(thread_time=lambda: next(times)))
    with pytest.raises(export.ExportUnavailable, match="^native_charge_export_cpu_capacity$"):
        export.build_capture(capture(1))


def test_original_cooperative_cancellation_still_propagates(monkeypatch):
    def cancelled():
        raise asyncio.CancelledError()
    monkeypatch.setitem(sys.modules, "operational_financial_activity_runtime",
                        SimpleNamespace(preparation_checkpoint=cancelled))
    with pytest.raises(asyncio.CancelledError):
        export.build_capture(capture(1))


def test_source_revision_race_during_encoding_remains_denied(monkeypatch):
    value = capture(1)
    def raced(item, **kwargs):
        if isinstance(item, dict) and "shipping_facts" in item:
            value.state["revision"] += 1
        return json.dumps(item, **kwargs)
    monkeypatch.setattr(export, "json", SimpleNamespace(dumps=raced))
    with pytest.raises(export.ExportUnavailable, match="^native_charge_export_source_changed$"):
        export.build_capture(value)
