"""Owner-scoped cached Salla gap read: never a ledger journal or source scan."""
import asyncio
from copy import deepcopy

import pytest

from operational_monitor_native_salla_audit_store import (
    COLLECTION, LABELS, SOURCE, make_audit_document,
)
from operational_monitor_native_salla_audit_read import (
    saved_native_salla_gaps, unknown, MAX_AUDITS, MAX_ITEMS,
)


def audit(owner="owner", *, oid="123", number="451", day="2026-12-12",
          scanned="2026-12-13T16:00:00+03:00"):
    record={
        "enabled":True,"category":"orders","coverage":"partial","count":None,
        "observed_count":1,"source_reads_performed":True,
        "financial_posting_performed":False,"financial_effects_checked":False,
        "source_full_inventory_verified":False,
        "date_windows_checked":1,"pages_checked":1,"from_date":day,
        "to_date":day,"provenance":SOURCE,"findings":[{
            "source_id":"salla-source:"+oid,"reference":number,
            "source_type":"native_salla_order_list","currency":None,
            "status":"needs_review",
            "reason_code":"salla_order_absent_from_mezan_source",
            "reason_label":"UNTRUSTED CUSTOMER TEXT",
        }],
    }
    return make_audit_document(record,owner_id=owner,observed_at=scanned)


class Cursor:
    def __init__(self,rows):
        self.rows=rows
    def sort(self,pairs):
        self.rows=sorted(self.rows,key=lambda r:(r["observed_at"],r["_id"]),reverse=True)
        return self
    def limit(self,n):
        self.rows=self.rows[:n]
        return self
    async def to_list(self,n):
        return deepcopy(self.rows[:n])


class Collection:
    def __init__(self,rows):
        self.rows=rows
        self.queries=[]
    def find(self,query,fields,**kwargs):
        self.queries.append((query,fields,kwargs))
        return Cursor([row for row in self.rows if row.get("owner_id")==query.get("owner_id")
            and row.get("schema")==query.get("schema")])
    def __getattr__(self,name):
        if name.startswith(("insert","update","delete","replace","create")):
            raise AssertionError("cached monitor source view is read-only")
        raise AttributeError(name)


class DB(dict):
    def __init__(self,rows):
        super().__init__({COLLECTION:Collection(rows)})
    def __getitem__(self,key):
        assert key==COLLECTION, "must not consult operational balances or Salla"
        return super().__getitem__(key)


def fetch(db,owner="owner",**kwargs):
    return asyncio.run(saved_native_salla_gaps(db,owner,**kwargs))


def test_original_salla_missing_order_visible_without_electronic_payment_amount():
    db=DB([audit()])
    view=fetch(db)
    assert view["origin"]=="original_salla_source"
    assert view["coverage"]=="partial" and view["count"] is None
    assert view["observed_count"]==1
    assert view["items"][0]["source_id"]=="salla-source:123"
    assert view["items"][0]["reference"]=="451"
    assert view["items"][0]["status"]=="needs_review"
    assert view["items"][0]["reason_label"]==LABELS["salla_order_absent_from_mezan_source"]
    assert view["financial_effects_checked"] is False
    assert view["financial_posting_performed"] is False
    assert "UNTRUSTED CUSTOMER TEXT" not in repr(view)
    assert "amount" not in repr(view)


def test_empty_saved_source_is_unknown_not_a_verified_zero():
    db=DB([])
    view=fetch(db)
    assert view["coverage"]=="not_connected"
    assert view["count"] is None and view["observed_count"] is None
    assert view["items"]==[]


def test_cross_tenant_source_is_never_read_even_when_document_exists():
    db=DB([audit(owner="other")])
    view=fetch(db)
    assert view["coverage"]=="not_connected"
    assert all(q["owner_id"]=="owner" for q,p,k in db[COLLECTION].queries)


@pytest.mark.parametrize("field,value", [
    ("coverage","complete"), ("count",0),
    ("source_full_inventory_verified",True),
    ("financial_effects_checked",True),
    ("fingerprint","f"*64),
    ("observed_count",100),
    ("pages_checked",0),
])
def test_corrupted_or_fabricated_generation_never_pretends_missing_count(field,value):
    old=audit()
    old[field]=value
    view=fetch(DB([old]))
    assert view["coverage"]=="invalid_projection"
    assert view["count"] is None
    assert view["items"]==[]


def test_duplicate_audits_for_overlapping_day_show_one_source_identity():
    first=audit(scanned="2026-12-13T16:01:00+03:00")
    second=audit(scanned="2026-12-13T16:00:00+03:00")
    view=fetch(DB([first,second]))
    assert view["observed_count"]==1
    assert len(view["items"])==1
    assert len(view["date_windows"])==2
    assert view["count"] is None


def test_partial_pagination_never_certifies_source_complete():
    docs=[
        audit(oid=str(500+i),number=str(900+i),
              scanned=f"2026-12-13T16:0{i}:00+03:00")
        for i in range(6)
    ]
    view=fetch(DB(docs),limit=3)
    assert view["observed_count"]==MAX_AUDITS
    assert view["more_items"] is True
    assert view["more_audits"] is True
    assert len(view["items"])==3
    assert view["source_full_inventory_verified"] is False
    assert view["count"] is None


def test_bad_owner_and_limit_fail_without_db_access():
    db=DB([])
    with pytest.raises(ValueError,match="owner"):
        fetch(db,owner="")
    with pytest.raises(ValueError,match="limit"):
        fetch(db,limit=MAX_ITEMS+1)
    assert not db[COLLECTION].queries
