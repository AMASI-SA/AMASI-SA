"""Native Salla source membership finds orders absent from Mezan even with no inbox."""
import asyncio
from datetime import datetime, timezone
import os
import sys
import types

import pytest

from operational_monitor_native_salla_gaps import (
    FLAG, LOCAL_FIELDS, PAGE_SIZE, MAX_SOURCE_ROWS,
    validated_list_page, classify_native_salla_gaps, compare_native_order_batch,
    collect_authenticated_native_salla_order_gaps,
    collect_native_salla_day_windows,
)

OWNER = "owner"
START = "2026-12-01T00:00:00+03:00"


def order(identity="123", number="451", created="2026-12-12T02:00:00+03:00"):
    return {"id": identity, "reference_id": number, "order_number": number,
            "created_at": created, "status": {"slug": "under_review"},
            "customer_name": "DO-NOT-LEAK", "total": {"amount": 9000}}


def local_order(identity="123", number="451", *, owner=OWNER, stale=False):
    return {"_id": "local-"+str(identity), "user_id": owner,
            "order_number": number,
            "raw_by_source": {"salla_direct": {
                "id": identity, "reference_id": number, "order_number": number}},
            "g47_salla_snapshot": {"requires_authoritative_refresh": stale},
            "customer_phone": "DO-NOT-LEAK"}


def payload(rows, *, page=1, total=None, pages=1):
    return {"success": True, "data": rows,
            "pagination": {"count": len(rows), "perPage": PAGE_SIZE,
                           "total": len(rows) if total is None else total,
                           "totalPages": pages, "currentPage": page}}


def classify(rows, saved=()):
    return classify_native_salla_gaps(
        rows, saved, owner_id=OWNER, started_at=START)


def test_original_salla_order_never_in_mezan_or_payment_inbox_is_discovered():
    result=classify([order()])
    assert result["category"]=="orders"
    assert result["coverage"]=="partial"
    assert result["count"] is None
    assert result["observed_count"]==1
    gap=result["findings"][0]
    assert gap["status"]=="needs_review"
    assert gap["reason_code"]=="salla_order_absent_from_mezan_source"
    assert gap["reference"]=="451"
    assert "amount" not in gap
    assert "DO-NOT-LEAK" not in repr(result)
    assert result["financial_effects_checked"] is False
    assert result["financial_posting_performed"] is False


def test_canonical_local_saved_order_is_not_falsely_reported_missing():
    result=classify([order()], [local_order()])
    assert result["findings"]==[]
    assert result["count"] is None
    assert result["coverage"]=="partial"
    assert result["financial_effects_checked"] is False


def test_local_order_identity_or_freshness_mismatch_stays_review_not_missing_journal():
    cases=[
        [local_order("123", "wrong")],
        [local_order("123", "451", stale=True)],
        [local_order("123", "451"),local_order("123", "451")],
        [{"_id":"root-only","user_id":OWNER,"order_number":"451"}],
    ]
    for saved in cases:
        x=classify([order()],saved)
        assert x["findings"][0]["status"]=="needs_review"
        assert x["findings"][0]["reason_code"]=="salla_order_local_identity_or_freshness_conflict"


def test_original_order_before_opening_does_not_trigger_historic_backfill():
    x=classify([order(created="2026-11-02T00:00:00+03:00")])
    assert x["findings"]==[]
    assert x["count"] is None


def test_unverifiable_original_order_creation_stays_visible_unknown():
    x=classify([order(created="2026-12-12T02:00:00")])
    assert x["findings"][0]["status"]=="source_unavailable"
    assert x["findings"][0]["reason_code"]=="salla_order_created_at_unverified"


def test_source_native_date_with_explicit_timezone_supported():
    x=classify([order(created={"date":"2026-12-12T11:15:00",
                               "timezone":"Asia/Riyadh"})])
    assert x["findings"][0]["status"]=="needs_review"


def test_cross_owner_or_duplicated_original_order_source_fails_closed():
    with pytest.raises(ValueError,match="owner"):
        classify([order()],[local_order(owner="another-owner")])
    with pytest.raises(ValueError,match="duplicated"):
        classify([order(),order()])
    with pytest.raises(ValueError,match="identity incomplete"):
        classify([order(identity=None)])
    with pytest.raises(ValueError,match="identity incomplete"):
        classify([order(number="451"),{**order("124","452"),"reference_id":"451"}])


@pytest.mark.parametrize("bad", [
    {"success":True,"data":[]},
    {"success":True,"data":[],"pagination":{"total":1,"totalPages":1,"currentPage":1}},
    {"success":False,"data":[order()],"pagination":{"total":1,"totalPages":1,"currentPage":1}},
    payload([order()],page=2,total=1,pages=1),
    payload([order()],page=1,total=51,pages=2),
    payload([order()],page=1,total=2,pages=1),
])
def test_malformed_or_truncated_salla_page_is_not_source_coverage(bad):
    with pytest.raises(ValueError):
        validated_list_page(bad,page=1)


class Cursor:
    def __init__(self,rows):
        self.rows=rows
    def limit(self,n):
        self.rows=self.rows[:n]
        return self
    async def to_list(self,n):
        return self.rows[:n]


class Collection:
    def __init__(self,rows):
        self.rows=rows
        self.reads=[]
    def find(self,query,projection):
        self.reads.append((query,projection))
        return Cursor(self.rows)
    def __getattr__(self,name):
        if name.startswith(("update","insert","delete","replace")):
            raise AssertionError("audit may not write")
        raise AttributeError(name)


def run_scan(monkeypatch, source, local=(), *, binding="owner", enabled=True,
             from_date="2026-12-12", to_date="2026-12-13"):
    if enabled:
        monkeypatch.setenv(FLAG,"1")
    else:
        monkeypatch.delenv(FLAG, raising=False)
    calls=[]
    async def reader(owner,page,per_page):
        calls.append((owner,page,per_page))
        return source[page]
    db={"unified_orders":Collection(list(local))}
    result=asyncio.run(compare_native_order_batch(
        db, OWNER,binding,read_page=reader,
        from_date=from_date,to_date=to_date,opening_at=START))
    return result,calls,db


def test_worker_disabled_does_not_call_native_salla_or_local_order_db(monkeypatch):
    result,calls,db=run_scan(monkeypatch,{1:payload([order()])},enabled=False)
    assert result["enabled"] is False
    assert result["source_reads_performed"] is False
    assert calls == []
    assert not db["unified_orders"].reads


def test_owner_binding_mismatch_refuses_network_and_all_source_scans(monkeypatch):
    result,calls,db=run_scan(monkeypatch,{1:payload([order()])},binding="other")
    assert result["enabled"] is False
    assert calls==[] and not db["unified_orders"].reads


def test_one_original_salla_page_detects_never_imported_order_without_ledger_write(monkeypatch):
    result,calls,db=run_scan(monkeypatch,{1:payload([order()])})
    assert result["enabled"] is True
    assert result["list_total_observed"] == 1
    assert result["source_full_inventory_verified"] is False
    assert result["observed_count"] == 1
    assert result["next_page"] is None
    assert calls == [("owner",1,PAGE_SIZE)]
    assert db["unified_orders"].reads[0][0]["user_id"]=="owner"
    assert "customer_phone" not in LOCAL_FIELDS


def test_local_salla_page_not_equivalent_to_proven_posted_ledger(monkeypatch):
    result,calls,db=run_scan(
        monkeypatch,{1:payload([order()])},[local_order()])
    assert result["observed_count"]==0
    assert result["financial_effects_checked"] is False
    assert result["count"] is None


def test_sequential_three_pages_complete_bounded_window_but_not_global_ledger(monkeypatch):
    first=[order(str(i+100),"5"+str(i+100)) for i in range(PAGE_SIZE)]
    second=[order(str(i+200),"5"+str(i+200)) for i in range(PAGE_SIZE)]
    last=[order(str(i+300),"5"+str(i+300)) for i in range(10)]
    source={
        1:payload(first,page=1,total=70,pages=3),
        2:payload(second,page=2,total=70,pages=3),
        3:payload(last,page=3,total=70,pages=3),
    }
    x,calls,_=run_scan(monkeypatch,source)
    assert [entry[1] for entry in calls]==[1,2,3]
    assert x["next_page"] is None
    assert x["page_start"]==1 and x["page_last"]==3
    assert x["window_list_pages_complete"] is True
    assert x["window_requires_narrower_range"] is False
    assert x["observed_count"]==70 and x["count"] is None
    assert x["source_full_inventory_verified"] is False


def test_oversized_day_needs_narrower_window_without_skipping_first_pages(monkeypatch):
    source={}
    for page in range(1,8):
        size=PAGE_SIZE if page<=6 else 5
        rows=[order(str(10000 + page*100 + i),str(90000+page*100+i))
              for i in range(size)]
        source[page]=payload(rows,page=page,total=185,pages=7)
    x,calls,_=run_scan(monkeypatch,source)
    assert [row[1] for row in calls] == [1,2,3,4,5,6]
    assert x["observed_count"]==PAGE_SIZE*6
    assert x["window_list_pages_complete"] is False
    assert x["window_requires_narrower_range"] is True
    assert x["next_page"] is None
    assert x["count"] is None


def test_pagination_revision_change_fails_without_false_zero(monkeypatch):
    first=[order(str(i+100),"5"+str(i+100)) for i in range(PAGE_SIZE)]
    second=[order(str(i+200),"5"+str(i+200)) for i in range(PAGE_SIZE)]
    source={
        1:payload(first,page=1,total=70,pages=3),
        2:payload(second,page=2,total=71,pages=3),
    }
    with pytest.raises(ValueError,match="pagination changed"):
        run_scan(monkeypatch,source)


def test_foreign_merchant_order_lookup_cannot_be_laundered_as_owner_data(monkeypatch):
    with pytest.raises(ValueError,match="owner"):
        run_scan(monkeypatch,{1:payload([order()])},
                 [local_order(owner="foreign")])


class IntegrationCollection:
    def __init__(self,rows):
        self.rows=list(rows)
        self.calls=[]
    def find(self,q,fields,**kwargs):
        self.calls.append((q,fields))
        if "user_id" in q:
            subset=[r for r in self.rows if r["user_id"]==q["user_id"]]
        else:
            values=q["store_id"]["$in"]
            subset=[r for r in self.rows if r["store_id"] in values]
        return Cursor(subset)


def install_native_reader_stubs(monkeypatch, calls):
    async def select(db,rows,owner):
        calls.append("binding")
        valid=[r for r in rows if r["user_id"]==owner and r["status"]=="connected"]
        return valid[0] if len(valid)==1 else None
    async def call(db,owner,method,path,*,params):
        calls.append(("salla",owner,method,path,params))
        return payload([order()])
    monkeypatch.setitem(sys.modules, "salla_binding_authority",
        types.SimpleNamespace(BINDING_FIELDS={"_id":1,"user_id":1,"store_id":1,"status":1},
                              select_merchant_binding=select))
    package=types.ModuleType("salla_integration")
    package.__path__=[]
    monkeypatch.setitem(sys.modules,"salla_integration",package)
    monkeypatch.setitem(sys.modules, "salla_integration.service",
        types.SimpleNamespace(call_salla=call))


def run_authenticated(monkeypatch, *, status="connected", owner=OWNER,
                      session_owner=OWNER, stored=None):
    calls=[]
    install_native_reader_stubs(monkeypatch,calls)
    integration={"_id":"binding-1","user_id":owner,"store_id":"123456",
                 "status":status}
    db={"salla_integrations":IntegrationCollection(
            [integration] if stored is None else stored),
        "unified_orders":Collection([])}
    async def authorize():
        calls.append("authorize")
        return session_owner
    result=asyncio.run(collect_authenticated_native_salla_order_gaps(
        db, owner_id=OWNER, bound_owner_id=owner,
        authorize_owner=authorize, opening_at=START,
        from_date="2026-12-12", to_date="2026-12-13"))
    return result,calls,db


def test_authenticated_salla_reader_is_default_off_before_any_token_or_query(monkeypatch):
    monkeypatch.delenv(FLAG,raising=False)
    result,calls,db=run_authenticated(monkeypatch)
    assert result["enabled"] is False
    assert not calls and not db["salla_integrations"].calls
    assert not db["unified_orders"].reads


def test_existing_owner_salla_get_discovers_never_imported_order(monkeypatch):
    monkeypatch.setenv(FLAG,"1")
    result,calls,db=run_authenticated(monkeypatch)
    assert result["observed_count"]==1
    assert result["merchant_binding_verified"] is True
    assert result["source_full_inventory_verified"] is False
    assert result["findings"][0]["reason_code"]=="salla_order_absent_from_mezan_source"
    assert calls.count("authorize")==2
    assert ("salla",OWNER,"GET","/orders",{"page":1,"per_page":PAGE_SIZE,
        "from_date":"2026-12-12", "to_date":"2026-12-13"}) in calls
    assert len(db["unified_orders"].reads)==1
    assert all(query.get("user_id")==OWNER for query,fields in db["salla_integrations"].calls
               if "user_id" in query)
    assert result["financial_posting_performed"] is False


def test_owner_or_connected_store_conflict_fails_before_native_salla_get(monkeypatch):
    monkeypatch.setenv(FLAG,"1")
    with pytest.raises(ValueError,match="authorization"):
        run_authenticated(monkeypatch,owner="foreign")
    with pytest.raises(ValueError,match="connected"):
        run_authenticated(monkeypatch,status="needs_reauth")
    with pytest.raises(ValueError,match="connected"):
        run_authenticated(monkeypatch,stored=[
            {"_id":"one","user_id":OWNER,"store_id":"123456","status":"connected"},
            {"_id":"two","user_id":OWNER,"store_id":"123457","status":"connected"},
        ])


def test_caller_must_provide_authenticated_owner_not_a_local_client_hint(monkeypatch):
    monkeypatch.setenv(FLAG,"1")
    with pytest.raises(ValueError,match="authorization changed"):
        run_authenticated(monkeypatch,session_owner="other")


def test_merchant_binding_cannot_change_during_source_read(monkeypatch):
    monkeypatch.setenv(FLAG,"1")
    calls=[]
    install_native_reader_stubs(monkeypatch,calls)
    integration={"_id":"binding-1","user_id":OWNER,"store_id":"123456",
                 "status":"connected"}
    db={"salla_integrations":IntegrationCollection([integration]),
        "unified_orders":Collection([])}
    async def authorize():
        return OWNER
    async def changed(db_,owner,method,path,*,params):
        integration["store_id"]="other-store"
        return payload([order()])
    sys.modules["salla_integration.service"].call_salla=changed
    with pytest.raises(ValueError,match="store changed"):
        asyncio.run(collect_authenticated_native_salla_order_gaps(
            db,owner_id=OWNER,bound_owner_id=OWNER,
            authorize_owner=authorize,opening_at=START,
            from_date="2026-12-12",to_date="2026-12-13"))


def test_native_scans_require_explicit_bounded_date_window_after_opening(monkeypatch):
    with pytest.raises(ValueError,match="outside live scope"):
        run_scan(monkeypatch,{1:payload([order()])},
                 from_date="2026-11-01",to_date="2026-12-13")
    with pytest.raises(ValueError,match="outside live scope"):
        run_scan(monkeypatch,{1:payload([order()])},
                 from_date="2026-12-01",to_date="2027-01-02")
    with pytest.raises(ValueError,match="outside live scope"):
        run_scan(monkeypatch,{1:payload([order()])},
                 from_date="2026-12-13",to_date="2026-12-12")


def test_daily_salla_scan_sequentially_combines_three_windows_without_claiming_full_ledger(monkeypatch):
    monkeypatch.setenv(FLAG,"1")
    import operational_monitor_native_salla_gaps as module
    days=[]
    async def fake(db,*,owner_id,bound_owner_id,authorize_owner,opening_at,
                   from_date,to_date):
        assert owner_id==bound_owner_id==OWNER
        assert from_date==to_date
        days.append(from_date)
        return {
            "enabled":True,"category":"orders","coverage":"partial",
            "count":None,"observed_count":1,
            "findings":[{
                "source_id":"salla-source:"+from_date,
                "reference":from_date,
                "source_type":"native_salla_order_list","status":"needs_review",
                "reason_code":"salla_order_absent_from_mezan_source",
                "reason_label":"طلب سلة غير موجود بميزان",
            }],
            "source_full_inventory_verified":False,
            "window_list_pages_complete":True,"page_last":1,
            "financial_posting_performed":False,
        }
    monkeypatch.setattr(module,"collect_authenticated_native_salla_order_gaps",fake)
    value=asyncio.run(collect_native_salla_day_windows(
        None,owner_id=OWNER,bound_owner_id=OWNER,authorize_owner=lambda: OWNER,
        opening_at=START,from_date="2026-12-11",to_date="2026-12-13"))
    assert days==["2026-12-11","2026-12-12","2026-12-13"]
    assert value["date_windows_checked"]==3
    assert value["pages_checked"]==3
    assert value["observed_count"]==3
    assert value["count"] is None
    assert value["financial_effects_checked"] is False
    assert value["source_full_inventory_verified"] is False
    assert value["financial_posting_performed"] is False


def test_overflow_day_never_overwrites_any_monitor_projection(monkeypatch):
    monkeypatch.setenv(FLAG,"1")
    import operational_monitor_native_salla_gaps as module
    async def insufficient(db,**kwargs):
        return {"enabled":True,"category":"orders","coverage":"partial",
                "count":None,"findings":[],"window_list_pages_complete":False,
                "source_full_inventory_verified":False,
                "financial_posting_performed":False}
    monkeypatch.setattr(module,"collect_authenticated_native_salla_order_gaps",insufficient)
    with pytest.raises(ValueError,match="do not publish"):
        asyncio.run(collect_native_salla_day_windows(
            None,owner_id=OWNER,bound_owner_id=OWNER,
            authorize_owner=lambda: OWNER,opening_at=START,
            from_date="2026-12-13",to_date="2026-12-13"))


def test_repeat_source_id_across_days_is_an_error_not_a_new_missing_order(monkeypatch):
    monkeypatch.setenv(FLAG,"1")
    import operational_monitor_native_salla_gaps as module
    async def reused(db,**kwargs):
        return {"enabled":True,"category":"orders","coverage":"partial",
                "count":None,"findings":[{"source_id":"repeated","status":"needs_review"}],
                "window_list_pages_complete":True,"page_last":1,
                "source_full_inventory_verified":False,
                "financial_posting_performed":False}
    monkeypatch.setattr(module,"collect_authenticated_native_salla_order_gaps",reused)
    with pytest.raises(ValueError,match="repeated"):
        asyncio.run(collect_native_salla_day_windows(
            None,owner_id=OWNER,bound_owner_id=OWNER,
            authorize_owner=lambda: OWNER,opening_at=START,
            from_date="2026-12-12",to_date="2026-12-13"))


def test_too_long_day_windows_rejected_before_native_network(monkeypatch):
    monkeypatch.setenv(FLAG,"1")
    with pytest.raises(ValueError,match="limit"):
        asyncio.run(collect_native_salla_day_windows(
            None,owner_id=OWNER,bound_owner_id=OWNER,
            authorize_owner=lambda: OWNER,opening_at=START,
            from_date="2026-12-01",to_date="2026-12-08"))


def test_daily_salla_audit_disabled_never_uses_salla_or_mezan(monkeypatch):
    monkeypatch.delenv(FLAG,raising=False)
    result=asyncio.run(collect_native_salla_day_windows(
        None,owner_id=OWNER,bound_owner_id=OWNER,
        authorize_owner=lambda: OWNER,opening_at=START,
        from_date="2026-12-12",to_date="2026-12-13"))
    assert result["enabled"] is False
    assert result["source_reads_performed"] is False


def test_salla_order_created_outside_requested_riyadh_dates_never_becomes_gap(monkeypatch):
    wrong=order(created={"date":"2026-12-11 23:59:00",
                         "timezone":"Asia/Riyadh"})
    with pytest.raises(ValueError,match="outside requested date window"):
        run_scan(monkeypatch,{1:payload([wrong])},
                 from_date="2026-12-12",to_date="2026-12-13")


def test_start_window_before_riyadh_accounting_opening_does_not_slip_in_via_utc(monkeypatch):
    with pytest.raises(ValueError,match="outside live scope"):
        run_scan(monkeypatch,{1:payload([order()])},
                 from_date="2026-11-30",to_date="2026-12-01")
