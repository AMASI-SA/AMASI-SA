"""Immutable owner-only native Salla source audits, never financial journals."""
import asyncio
from copy import deepcopy

import pytest

from operational_monitor_native_salla_audit_store import (
    COLLECTION, FLAG, MAX_ROWS, SOURCE,
    make_audit_document, stage_native_salla_source_audit,
)


def sample():
    return {
        "enabled": True, "category": "orders",
        "coverage": "partial", "count": None,
        "observed_count": 1, "source_reads_performed": True,
        "financial_posting_performed": False,
        "financial_effects_checked": False,
        "source_full_inventory_verified": False,
        "date_windows_checked": 1, "pages_checked": 1,
        "from_date": "2026-12-12", "to_date": "2026-12-12",
        "provenance": SOURCE,
        "findings": [{
            "source_id": "salla-source:123", "reference": "451",
            "source_type": "native_salla_order_list", "currency": None,
            "status": "needs_review",
            "reason_code": "salla_order_absent_from_mezan_source",
            "reason_label": "SECRET CUSTOMER FULL NAME",
        }],
    }


def make(value=None):
    return make_audit_document(
        sample() if value is None else value, owner_id="owner",
        observed_at="2026-12-13T16:00:00+03:00")


def test_only_fixed_source_identity_survives_and_private_message_never_stored():
    original=sample()
    before=deepcopy(original)
    saved=make(original)
    assert saved["owner_id"]=="owner"
    assert saved["coverage"]=="partial"
    assert saved["count"] is None
    assert saved["observed_count"]==1
    assert saved["source_full_inventory_verified"] is False
    assert saved["financial_effects_checked"] is False
    assert "SECRET CUSTOMER FULL NAME" not in repr(saved)
    assert saved["findings"][0]["reference"]=="451"
    assert "amount" not in repr(saved)
    assert original==before
    assert saved["observed_at"]=="2026-12-13T13:00:00+00:00"


def test_deterministic_immutable_generation_and_owner_scope():
    first=make()
    again=make()
    foreign=make_audit_document(
        sample(),owner_id="other",observed_at="2026-12-13T16:00:00+03:00")
    assert first["_id"]==again["_id"]
    assert first["fingerprint"]==again["fingerprint"]
    assert first["_id"]!=foreign["_id"]


def test_source_unknown_certified_total_and_paid_status_cannot_be_laundered():
    for mutation in (
        {"coverage":"complete","count":0},
        {"financial_effects_checked":True},
        {"source_full_inventory_verified":True},
        {"financial_posting_performed":True},
        {"source_reads_performed":False},
        {"provenance":"not_the_original_salla_list"},
    ):
        source={**sample(),**mutation}
        with pytest.raises(ValueError,match="authority"):
            make(source)


def test_unbounded_or_duplicate_source_id_fails_closed():
    source=sample()
    source["findings"] = source["findings"] * 2
    source["observed_count"]=2
    with pytest.raises(ValueError,match="repeated"):
        make(source)
    source=sample()
    source["findings"] = [source["findings"][0]] * (MAX_ROWS+1)
    source["observed_count"]=MAX_ROWS+1
    with pytest.raises(ValueError,match="list incomplete"):
        make(source)


def test_unknown_customer_payload_or_malformed_source_identity_refused():
    source=sample()
    source["findings"][0]["customer_phone"]="+966500000"
    with pytest.raises(ValueError,match="invalid or unsafe"):
        make(source)
    source=sample()
    source["findings"][0]["status"]="posted"
    with pytest.raises(ValueError,match="invalid or unsafe"):
        make(source)
    source=sample()
    source["findings"][0]["reference"]="private name"
    with pytest.raises(ValueError,match="invalid or unsafe"):
        make(source)


def test_date_windows_and_scan_time_must_be_consistent():
    source=sample()
    source["date_windows_checked"]=2
    with pytest.raises(ValueError,match="incomplete|inconsistent"):
        make(source)
    with pytest.raises(ValueError,match="observation time"):
        make_audit_document(sample(),owner_id="owner",
                            observed_at="2026-12-13T16:00:00")


class Collection:
    def __init__(self):
        self.documents={}
        self.calls=[]
    async def update_one(self,query,update,*,upsert=False):
        assert upsert is True
        assert set(update)=={"$setOnInsert"}
        self.calls.append((query,update))
        row=update["$setOnInsert"]
        if row["_id"] not in self.documents:
            self.documents[row["_id"]]=deepcopy(row)


class DB(dict):
    def __init__(self):
        super().__init__({COLLECTION:Collection()})
    def __getitem__(self,key):
        assert key==COLLECTION
        return super().__getitem__(key)


def test_staging_flag_off_never_opens_mongo_or_posts(monkeypatch):
    monkeypatch.delenv(FLAG,raising=False)
    db=DB()
    result=asyncio.run(stage_native_salla_source_audit(
        db,owner_id="owner",bound_owner_id="owner",
        source=sample(),observed_at="2026-12-13T16:00:00+03:00"))
    assert result["enabled"] is False
    assert len(db[COLLECTION].calls)==0
    assert result["financial_posting_performed"] is False


def test_duplicate_staging_is_idempotent_and_writes_only_monitor_collection(monkeypatch):
    monkeypatch.setenv(FLAG,"1")
    db=DB()
    params={"owner_id":"owner","bound_owner_id":"owner",
            "source":sample(),"observed_at":"2026-12-13T16:00:00+03:00"}
    first=asyncio.run(stage_native_salla_source_audit(db,**params))
    second=asyncio.run(stage_native_salla_source_audit(db,**params))
    assert first["generation"]==second["generation"]
    assert len(db[COLLECTION].documents)==1
    assert first["collections_written"]==[COLLECTION]
    assert first["financial_posting_performed"] is False
    assert all(q["owner_id"]=="owner" for q,_ in db[COLLECTION].calls)


def test_wrong_owner_cannot_stage_a_private_source_observation(monkeypatch):
    monkeypatch.setenv(FLAG,"1")
    db=DB()
    with pytest.raises(ValueError,match="owner binding"):
        asyncio.run(stage_native_salla_source_audit(
            db,owner_id="owner",bound_owner_id="foreign",
            source=sample(),observed_at="2026-12-13T16:00:00+03:00"))
    assert not db[COLLECTION].calls
