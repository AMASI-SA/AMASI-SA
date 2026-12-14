"""Synthetic-only provider gateway-fee monitoring review tests.

These fixtures never read real customer/statement data, touch a ledger,
approve a receipt, post a fee or activate the optional monitor worker.
"""
import asyncio
import copy
import json
import sys
import types
from hashlib import sha256

import pytest

from operational_monitor_saved_gateway_fees import (
    CATEGORY, FEE_KEYS, FIELDS, MAX_STATEMENTS, COLLECTION, SUMMARIES,
    prepared_saved_gateway_fee_reviews, collect_saved_gateway_fee_reviews,
)
from operational_monitor_partial_candidate_bridge import candidate_proof

OWNER = "owner-fixture"
STMT = "a" * 64


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                             separators=(",", ":"), default=str).encode()).hexdigest()


def metadata(sid=STMT, provider="tabby", **overrides):
    values = {
        "id": sid, "provider": provider, "row_count": 3,
        "native_currency": "SAR",
        "totals": {
            "fee_net": "12.00", "fee_vat": "1.80",
            "fee_total": "13.80", "payout_fee_total": "0.00",
        },
        "filename": "NEVER_PUBLISH_SOURCE_FILENAME",
        "statement_reference": "NEVER_PUBLISH_BANK_REFERENCE",
        "merchant_account": "NEVER_PUBLISH_MERCHANT_ACCOUNT",
    }
    values.update(overrides)
    return values


def doc(sid=STMT, **overrides):
    meta = metadata(sid, **overrides)
    return {
        "_id": sid, "id": sid, "owner_id": OWNER,
        "uploaded_at": "2026-12-13T10:00:00+00:00",
        "metadata": meta, "metadata_hash": digest(meta),
    }


def state(summaries=None):
    return {
        "_id": OWNER, "owner_id": OWNER, "status": "active",
        "started_at": "2026-10-31T21:30:00+00:00",
        "provider_statement_reconciliation": {
            "statement_summaries": summaries if summaries is not None else {},
        },
    }


def project(snapshot=None, docs=None):
    return prepared_saved_gateway_fee_reviews(
        state() if snapshot is None else snapshot,
        [doc()] if docs is None else docs, owner_id=OWNER,
    )


def test_unreviewed_fee_bearing_statement_is_review_only():
    out = project()
    assert out["category"] == CATEGORY
    assert out["coverage"] == "partial" and out["count"] is None
    assert out["observed_count"] == 1
    assert out["financial_posting_performed"] is False
    item = out["findings"][0]
    assert item["status"] == "needs_review"
    assert item["reason_code"] == "provider_statement_fee_review_pending"
    assert item["source_id"] == "gateway-fee-review:" + STMT
    assert "amount" not in item and "expected_effect" not in item


@pytest.mark.parametrize("counts", [
    {"matched": 1, "different": 2},
    {"matched": 2, "blocked": 1},
    {"matched": 2, "missing": 1},
])
def test_unresolved_fee_statement_requires_review_not_new_gl(counts):
    out = project(snapshot=state({STMT: {"counts": counts}}))
    assert out["observed_count"] == 1
    assert out["findings"][0]["status"] == "needs_review"
    assert "not_posted" not in str(out)


def test_valid_review_summary_does_not_certify_all_fees_posted():
    out = project(snapshot=state({STMT: {"counts": {"matched": 3}}}))
    assert out["findings"] == []
    assert out["observed_count"] == 0
    assert out["count"] is None and out["coverage"] == "partial"


def test_invalid_saved_review_summary_fails_closed():
    out = project(snapshot=state({STMT: {"counts": {"matched": 7}}}))
    assert out["observed_count"] == 1
    assert out["findings"][0]["status"] == "source_unavailable"
    assert out["findings"][0]["reason_code"] == "provider_statement_fee_review_invalid"


@pytest.mark.parametrize("broken", [
    {"native_currency": None},
    {"native_currency": "USD"},
    {"totals": None},
    {"totals": {"fee_total": "0.00"}},
    {"totals": {"fee_net": "12.00", "fee_vat": "1.80",
                "fee_total": "99.99", "payout_fee_total": "0.00"}},
    {"totals": {"fee_net": "NaN", "fee_vat": "1.80",
                "fee_total": "NaN", "payout_fee_total": "0.00"}},
])
def test_missing_currency_fee_arithmetic_or_components_is_unknown(broken):
    out = project(snapshot=state({STMT: {"counts": {"matched": 3}}}),
                  docs=[doc(**broken)])
    assert out["observed_count"] == 1
    assert out["findings"][0]["status"] == "source_unavailable"
    assert out["findings"][0]["reason_code"] == "provider_statement_fee_source_unverified"


def test_valid_explicit_zero_fee_statement_does_not_fabricate_gap():
    totals = {key: "0.00" for key in FEE_KEYS}
    out = project(docs=[doc(totals=totals)])
    assert out["observed_count"] == 0 and out["count"] is None


def test_distinct_payout_fee_detected_without_sale_fee():
    totals = {"fee_net": "0.00", "fee_vat": "0.00",
              "fee_total": "0.00", "payout_fee_total": "1.00"}
    out = project(docs=[doc(totals=totals)])
    assert out["findings"][0]["status"] == "needs_review"


def test_signed_refund_fee_credit_is_not_silently_discarded():
    totals = {"fee_net": "-4.00", "fee_vat": "-0.60",
              "fee_total": "-4.60", "payout_fee_total": "0.00"}
    out = project(docs=[doc(totals=totals)])
    assert out["observed_count"] == 1
    assert "amount" not in out["findings"][0]


def test_raw_file_statement_bank_and_original_sums_not_published():
    s = str(project())
    for secret in ("NEVER_PUBLISH_SOURCE_FILENAME",
                   "NEVER_PUBLISH_BANK_REFERENCE",
                   "NEVER_PUBLISH_MERCHANT_ACCOUNT",
                   "13.80", "12.00", "1.80"):
        assert secret not in s


def test_duplicate_or_tampered_provider_statement_is_rejected():
    with pytest.raises(ValueError):
        project(docs=[doc(), doc()])
    bad = doc()
    bad["metadata_hash"] = "b" * 64
    with pytest.raises(ValueError):
        project(docs=[bad])
    bad = doc()
    bad["owner_id"] = "foreign"
    with pytest.raises(ValueError):
        project(docs=[bad])


def test_wrong_owner_or_unbounded_inventory_rejected():
    with pytest.raises(ValueError):
        prepared_saved_gateway_fee_reviews(state(), [doc()], owner_id="foreign")
    with pytest.raises(ValueError):
        project(docs=[doc()] * (MAX_STATEMENTS + 1))


def test_partial_candidate_bridge_does_not_create_financial_effect():
    result = project()
    proof, rows = candidate_proof(
        OWNER, result, observed_at="2026-12-14T03:00:00+00:00"
    )
    assert proof["source_complete"] is False
    assert proof["effects_complete"] is False
    assert proof["category"] == CATEGORY
    assert len(rows) == 1 and "amount" not in rows[0]


class Cursor:
    def __init__(self, records):
        self.records, self.order, self.bound = records, None, None
    def sort(self, keys):
        self.order = keys
        return self
    def limit(self, n):
        self.bound = n
        return self
    async def to_list(self, n):
        assert n == MAX_STATEMENTS + 1
        return self.records[:n]


class Collection:
    def __init__(self, records):
        self.records = records
        self.args = None
        self.cursor = Cursor(records)
    def find(self, query, projection, *, max_time_ms):
        self.args = (query, projection, max_time_ms)
        return self.cursor


class ReadDb:
    def __init__(self, records):
        self.col = Collection(records)
        self.calls = []
    def __getitem__(self, key):
        assert key == COLLECTION
        self.calls.append(key)
        return self.col


def test_real_collector_has_only_owner_bound_bounded_reads(monkeypatch):
    calls = []
    async def fake_read_view(db, query, projection):
        calls.append(("read_view", query, projection))
        return state()
    module = types.ModuleType("operational_state_pages")
    module.read_view = fake_read_view
    monkeypatch.setitem(sys.modules, "operational_state_pages", module)
    db = ReadDb([doc()])
    out = asyncio.run(collect_saved_gateway_fee_reviews(db, OWNER))
    assert out["observed_count"] == 1
    assert db.calls == [COLLECTION]
    assert db.col.args == ({"owner_id": OWNER}, FIELDS, 1500)
    assert db.col.cursor.order == [("uploaded_at", -1), ("_id", 1)]
    assert db.col.cursor.bound == MAX_STATEMENTS + 1
    assert calls[0][1] == {"_id": OWNER, "owner_id": OWNER}
    assert calls[0][2]["provider_statement_reconciliation.statement_summaries"] == 1
    assert out["financial_posting_performed"] is False


def test_truncated_collection_returns_error_not_false_certified_zero(monkeypatch):
    async def fake_read_view(*_args):
        return state()
    module = types.ModuleType("operational_state_pages")
    module.read_view = fake_read_view
    monkeypatch.setitem(sys.modules, "operational_state_pages", module)
    db = ReadDb([doc()] * (MAX_STATEMENTS + 1))
    with pytest.raises(ValueError, match="truncated"):
        asyncio.run(collect_saved_gateway_fee_reviews(db, OWNER))
