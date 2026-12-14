"""Offline producer tests: immutable owner-scoped cached findings, never money posting."""
import asyncio
from copy import deepcopy

import pytest

from operational_monitor_snapshot_publisher import (
    HEADERS, ITEMS, ProjectionConflict, normalize, publish_verified_projection,
)

PROOF = {
    "owner_id": "owner1", "category": "refund_sources",
    "source_complete": True, "effects_complete": True,
    "source_available": True, "observed_at": "2026-12-13T01:00:00+00:00",
    "source_digest": "a" * 64, "effects_digest": "b" * 64,
}
ROW = {
    "owner_id": "owner1", "source_id": "order-123", "reference": "123",
    "case_id": "refund-80", "status": "awaiting_account_source",
    "reason_code": "refund_payout_account_missing", "reason_label": "لم يحدد حساب الصرف",
    "refund_scope": "partial", "amount": "80.00", "currency": "SAR",
    "customer_phone": "DO-NOT-LEAK", "customer_name": "DO-NOT-LEAK",
}


class FakeCollection:
    def __init__(self):
        self.rows = {}
        self.operations = []

    async def find_one(self, query, projection):
        self.operations.append(("find_one", dict(query)))
        row = next((v for v in self.rows.values()
                    if all(v.get(k) == value for k, value in query.items())), None)
        return deepcopy(row) if row else None

    async def insert_one(self, row):
        self.operations.append(("insert_one", row["_id"]))
        if row["_id"] in self.rows:
            raise ProjectionConflict("duplicate header")
        self.rows[row["_id"]] = deepcopy(row)

    async def update_one(self, query, update, *, upsert=False):
        self.operations.append(("update_one", dict(query)))
        row = self.rows.get(query["_id"])
        if row is None and upsert:
            self.rows[query["_id"]] = deepcopy(update["$setOnInsert"])

    async def replace_one(self, query, row):
        self.operations.append(("replace_one", dict(query)))
        old = self.rows.get(query["_id"])
        match = old is not None and all(old.get(k) == v for k, v in query.items())
        if match:
            self.rows[query["_id"]] = deepcopy(row)
        return type("Result", (), {"matched_count": int(match)})()


def fake_db():
    return {HEADERS: FakeCollection(), ITEMS: FakeCollection()}


def test_prepare_refund_source_exception_drops_customer_pii():
    data = normalize(PROOF, [ROW])
    assert data["header"]["coverage"] == "complete"
    assert data["header"]["count"] == 1
    assert data["rows"][0]["refund_scope"] == "partial"
    assert data["rows"][0]["amount"] == "80.00"
    assert "DO-NOT-LEAK" not in repr(data)
    assert data["rows"][0]["owner_id"] == "owner1"


def test_saved_row_content_seal_detects_changed_reason_without_changing_generation():
    from operational_monitor_snapshot_publisher import fingerprint
    prepared = normalize(PROOF, [ROW])
    public = [dict((k, v) for k, v in prepared["rows"][0].items()
                   if k in {"source_id", "reference", "source_type", "reason_code",
                            "reason_label", "status", "expected_effect",
                            "recorded_effect_id", "business_date", "amount",
                            "currency", "case_id", "refund_reference",
                            "refund_scope", "refund_source_type",
                            "refund_source_id", "refund_source_label"})]
    assert prepared["header"]["items_digest"] == fingerprint(["monitor-items-v1", public])
    altered = [{**public[0], "reason_code": "unverified_change"}]
    assert prepared["header"]["items_digest"] != fingerprint(["monitor-items-v1", altered])


def test_complete_source_and_effect_coverage_are_both_required_for_certified_zero():
    assert normalize(PROOF, [])["header"]["coverage"] == "complete"
    assert normalize({**PROOF, "effects_complete": False}, [])["header"]["coverage"] == "partial"
    assert normalize({**PROOF, "source_complete": False}, [])["header"]["coverage"] == "partial"


def test_publisher_only_writes_monitor_collections_and_publishes_header_last():
    db = fake_db()
    result = asyncio.run(publish_verified_projection(db, PROOF, [ROW]))
    assert result["published"] is True
    assert result["count"] == 1
    assert result["collections_written"] == [HEADERS, ITEMS]
    assert result["financial_posting_performed"] is False
    assert db[ITEMS].operations[0][0] == "update_one"
    assert db[HEADERS].operations[-1][0] == "insert_one"
    assert list(db[ITEMS].rows.values())[0]["generation"] == list(db[HEADERS].rows.values())[0]["generation"]


def test_unknown_source_skips_all_writes_and_keeps_old_verified_result():
    db = fake_db()
    first = asyncio.run(publish_verified_projection(db, PROOF, [ROW]))
    second = asyncio.run(publish_verified_projection(
        db, {**PROOF, "source_available": False, "source_complete": False}, []))
    assert second["published"] is False
    assert second["reason"] == "source_unavailable"
    assert list(db[HEADERS].rows.values())[0]["generation"] == first["generation"]
    assert len(db[ITEMS].rows) == 1


def test_same_generation_is_idempotent_and_no_new_ledger_entry_written():
    db = fake_db()
    first = asyncio.run(publish_verified_projection(db, PROOF, [ROW]))
    same = asyncio.run(publish_verified_projection(
        db, PROOF, [ROW], expected_generation=first["generation"]))
    assert same["published"] is False
    assert same["reason"] == "already_published"
    assert len(db[ITEMS].rows) == 1


def test_cas_rejects_stale_generation_instead_of_overwriting():
    db = fake_db()
    first = asyncio.run(publish_verified_projection(db, PROOF, [ROW]))
    with pytest.raises(ProjectionConflict, match="generation changed"):
        asyncio.run(publish_verified_projection(
            db, {**PROOF, "source_digest": "c" * 64}, [],
            expected_generation="wrong"))
    assert list(db[HEADERS].rows.values())[0]["generation"] == first["generation"]


def test_foreign_owner_and_duplicate_effect_ids_are_rejected():
    with pytest.raises(ValueError, match="tenant mismatch"):
        normalize(PROOF, [{**ROW, "owner_id": "another-owner"}])
    with pytest.raises(ValueError, match="duplicated"):
        normalize(PROOF, [ROW, ROW])


def test_unproven_evidence_fails_closed_and_does_not_certify_zero():
    with pytest.raises(ValueError, match="proof incomplete"):
        normalize({**PROOF, "source_digest": ""}, [])
    with pytest.raises(ValueError, match="proof incomplete"):
        normalize({**PROOF, "source_complete": None}, [])
    with pytest.raises(ValueError, match="proof incomplete"):
        normalize({**PROOF, "category": "unknown"}, [])


def test_pagination_sort_order_has_unique_keys_for_two_missing_effects_of_one_order():
    findings = [ROW, {**ROW, "case_id": "r-2", "reason_code": "another_missing",
                      "status": "not_posted", "expected_effect": "refund_debit"}]
    prepared = normalize(PROOF, findings)
    assert len(prepared["rows"]) == 2
    assert len({row["sort_key"] for row in prepared["rows"]}) == 2
    assert len({row["_id"] for row in prepared["rows"]}) == 2
