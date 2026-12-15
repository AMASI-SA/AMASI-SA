"""Default-off native Salla paid proof reader cannot turn GET into a journal."""
import asyncio
from copy import deepcopy
import sys
import types

import pytest

from operational_monitor_native_paid_probe import (
    FLAG, read_one_native_paid_effect,
)
OWNER="owner"
OID="123"
NUMBER="451"
REF="CAPTURE-1"


def original():
    return {
        "id":OID,"reference_id":NUMBER,"order_number":NUMBER,
        "created_at":"2026-12-10T08:00:00+03:00",
        "status":{"slug":"under_review"},
        "payment_method":"tamara",
        "amounts":{"total":{"amount":"300.00","currency":"SAR"}},
        "payment":{"method":"tamara","status":"paid",
                   "paid_amount":{"amount":"300.00","currency":"SAR"},
                   "reference":REF,"paid_at":"2026-12-10T10:00:00+03:00"},
        "payment_methods":[{"payment_method":"tamara","amount":"300.00",
            "currency":"SAR","transaction_reference":REF}],
        "customer_name":"PRIVATE CUSTOMER",
    }


def transaction():
    return {
        "id":"transaction-1","references":{"order_id":OID,"transaction":REF},
        "payment_method":{"slug":"tamara"},"status":{"slug":"paid"},
        "total":{"amount":"300.00","currency":"SAR"},
        "paid_at":"2026-12-10T10:00:00+03:00",
        "card_number":"SECRET-DO-NOT-LEAK",
    }


def saved():
    return {
        "owner_id":OWNER,"status":"active",
        "started_at":"2026-12-01T00:00:00+03:00",
        "engine":{"as_of":"2026-12-13T10:00:00+03:00",
                  "facts":{},"obligations":{},"provider_reports":{}},
        "movements":[],"customer_collections":[],
        "customer_returns":[],"customer_exchanges":[],
    }


def fact():
    return {"order_id":OID,"provider":"tamara","amount":"300.00"}


def obligation():
    return {"id":"provider:"+OID,"kind":"provider","party_type":"provider",
            "party_id":"tamara","currency":"SAR",
            "direction":"receivable","confirmed":"300.00"}


class Cursor:
    def __init__(self,rows):
        self.rows=rows
    def limit(self,n):
        self.rows=self.rows[:n]
        return self
    async def to_list(self,n):
        return self.rows[:n]


class BindingCollection:
    def __init__(self,records):
        self.records=records
        self.queries=[]
    def find(self,query,projection,**kwargs):
        self.queries.append((query,projection))
        if "user_id" in query:
            rows=[r for r in self.records if r.get("user_id")==query["user_id"]]
        else:
            rows=[r for r in self.records if r.get("store_id") in query["store_id"]["$in"]]
        return Cursor(rows)


class DB(dict):
    def __init__(self,records):
        super().__init__({"salla_integrations":BindingCollection(records)})
    def __getitem__(self,key):
        assert key == "salla_integrations"
        return super().__getitem__(key)


def install(monkeypatch, *, raw=None, txns=None, financial=None,
            after_read=None, saved_owner=OWNER, stored="connected"):
    calls=[]
    owner_record={"_id":"binding-1","user_id":saved_owner,
                  "store_id":"123456","status":stored}
    db=DB([owner_record])
    source=deepcopy(original() if raw is None else raw)
    transactions=deepcopy([transaction()] if txns is None else txns)
    snapshot=deepcopy(saved() if financial is None else financial)

    async def binding(db,rows,owner):
        calls.append(("merchant_binding",owner))
        matches=[r for r in rows if r["user_id"]==owner and r["status"]=="connected"]
        return matches[0] if len(matches)==1 else None
    async def call(db,owner,method,path,**kwargs):
        calls.append(("Salla",owner,method,path))
        assert method=="GET"
        assert path=="/orders/"+OID
        return {"success":True,"data":deepcopy(source)}
    async def page(db,owner,path,params,*,max_pages):
        calls.append(("transaction_pages",owner,path,max_pages))
        assert path=="/transactions" and max_pages==3
        assert params=={"order_id":OID}
        if after_read:
            after_read(db)
        return deepcopy(transactions)
    async def read(db,owner):
        calls.append(("financial_snapshot",owner))
        assert owner==OWNER
        return deepcopy(snapshot)
    async def checked(db,owner,value):
        calls.append(("financial_revision",owner))
        assert owner==OWNER and value==snapshot
    async def authorize():
        calls.append(("owner_authorized",OWNER))
        return OWNER

    monkeypatch.setitem(sys.modules,"salla_binding_authority",types.SimpleNamespace(
        BINDING_FIELDS={"_id":1,"user_id":1,"store_id":1,"status":1},
        select_merchant_binding=binding,
    ))
    parent=types.ModuleType("salla_integration")
    parent.__path__=[]
    monkeypatch.setitem(sys.modules,"salla_integration",parent)
    monkeypatch.setitem(sys.modules,"salla_integration.service",
        types.SimpleNamespace(call_salla=call, _PAUSED_COLLECTION_READS=frozenset()))
    monkeypatch.setitem(sys.modules,"salla_integration.courier_delivery_sync",
        types.SimpleNamespace(_complete_pages=page))
    monkeypatch.setitem(sys.modules,"operational_financial_position_state",
        types.SimpleNamespace(read_financial_position_state=read,
                              require_current_snapshot=checked))
    return db,calls,authorize


def probe(monkeypatch,*,owner=OWNER,raw=None,txns=None,financial=None,
          changed=None,binding_owner=OWNER,binding_status="connected"):
    db,calls,auth=install(monkeypatch,raw=raw,txns=txns,financial=financial,
                          after_read=changed,saved_owner=binding_owner,
                          stored=binding_status)
    result=asyncio.run(read_one_native_paid_effect(
        db,owner_id=OWNER,bound_owner_id=owner,
        authorize_owner=auth,order_id=OID,order_number=NUMBER))
    return result,calls,db


def test_worker_defaults_disabled_without_any_salla_db_or_financial_access(monkeypatch):
    monkeypatch.delenv(FLAG,raising=False)
    result,calls,db=probe(monkeypatch)
    assert result["enabled"] is False
    assert result["financial_posting_performed"] is False
    assert calls==[]
    assert db["salla_integrations"].queries==[]


def test_verified_original_capture_with_absent_saved_fact_never_auto_certifies_missing(monkeypatch):
    monkeypatch.setenv(FLAG,"1")
    result,calls,db=probe(monkeypatch)
    assert result["enabled"] is True
    assert result["category"]=="order_payments"
    assert result["coverage"]=="partial" and result["count"] is None
    assert result["observed_count"]==1
    assert result["findings"][0]["status"]=="needs_review"
    assert result["findings"][0]["reason_code"]=="paid_capture_due_or_recorded_coverage_unverified"
    assert result["committed_effect_inventory_certified"] is False
    assert result["writer_eligibility_certified"] is False
    assert result["financial_posting_performed"] is False
    assert ("Salla",OWNER,"GET","/orders/"+OID) in calls
    assert ("transaction_pages",OWNER,"/transactions",3) in calls
    assert calls.count(("financial_snapshot",OWNER))==1
    assert calls.count(("transaction_pages",OWNER,"/transactions",3)) == 2
    assert calls.count(("financial_revision",OWNER)) == 2
    assert calls[-1] == ("financial_revision",OWNER)
    assert calls.count(("owner_authorized",OWNER))==2
    assert len(db["salla_integrations"].queries)==4
    assert "PRIVATE CUSTOMER" not in repr(result)
    assert "SECRET-DO-NOT-LEAK" not in repr(result)


def test_existing_saved_capture_fact_and_provider_obligation_are_recognized_without_new_post(monkeypatch):
    monkeypatch.setenv(FLAG,"1")
    state=saved()
    state["engine"]["facts"]["capture:"+REF]=fact()
    state["engine"]["obligations"]["provider:"+OID]=obligation()
    result,calls,db=probe(monkeypatch,financial=state)
    assert result["findings"]==[]
    assert result["observed_count"]==0
    assert result["count"] is None
    assert result["financial_posting_performed"] is False


def test_original_source_order_id_different_from_requested_one_fails_before_transaction_read(monkeypatch):
    monkeypatch.setenv(FLAG,"1")
    raw=original()
    raw["id"]="some-other-order"
    with pytest.raises(ValueError,match="source identity changed"):
        probe(monkeypatch,raw=raw)


def test_wrong_owner_or_unconnected_store_never_uses_salla_token(monkeypatch):
    monkeypatch.setenv(FLAG,"1")
    with pytest.raises(ValueError,match="scope"):
        probe(monkeypatch,owner="foreign")
    with pytest.raises(ValueError,match="unique owner merchant"):
        probe(monkeypatch,binding_owner="foreign")
    with pytest.raises(ValueError,match="unique owner merchant"):
        probe(monkeypatch,binding_status="needs_reauth")


def test_store_binding_change_during_source_read_rejects_results_even_if_paid(monkeypatch):
    monkeypatch.setenv(FLAG,"1")
    def change(db):
        db["salla_integrations"].records[0]["store_id"]="999999"
    with pytest.raises(ValueError,match="merchant changed"):
        probe(monkeypatch,changed=change)


def test_unverified_native_capture_does_not_get_a_missing_financial_effect_label(monkeypatch):
    monkeypatch.setenv(FLAG,"1")
    tx=transaction()
    tx["references"].pop("order_id")
    result,_,_=probe(monkeypatch,txns=[tx])
    assert result["findings"][0]["status"]=="source_unavailable"
    assert result["financial_posting_performed"] is False


def test_multiple_salla_transactions_are_not_single_proved_capture(monkeypatch):
    monkeypatch.setenv(FLAG,"1")
    result,_,_=probe(monkeypatch,txns=[transaction(),transaction()])
    assert result["findings"][0]["status"]=="source_unavailable"
    assert result["count"] is None


@pytest.mark.parametrize("change",[
    lambda raw: raw["payment"]["paid_amount"].update(amount="250.00"),
    lambda raw: raw.update(status={"slug":"cancelled"}),
    lambda raw: raw.update(payment_method="bank_transfer"),
    lambda raw: raw.update(pending_refund_amount="1.00"),
    lambda raw: raw.update(refunded_amount="1.00"),
    lambda raw: raw.update(remaining_amount="1.00"),
    lambda raw: raw.update(paid_amount="299.00"),
    lambda raw: raw.update(total_amount="299.00"),
    lambda raw: raw.update(paid_at="2026-12-10T10:10:00+03:00"),
    lambda raw: raw.update(payment_actions={
        "refund_action":{"refunded_transactions":[{"id":"refund-1"}]}}),
])
def test_salla_financial_basis_changed_during_transaction_read_fails_closed(
        monkeypatch,change):
    monkeypatch.setenv(FLAG,"1")
    db,calls,auth=install(monkeypatch)
    attempts=[]
    async def drift(db_,owner,method,path,**kwargs):
        attempts.append(path)
        body=deepcopy(original())
        if len(attempts)==2:
            change(body)
        return {"success":True,"data":body}
    sys.modules["salla_integration.service"].call_salla=drift
    with pytest.raises(ValueError,match="source changed during evidence read"):
        asyncio.run(read_one_native_paid_effect(
            db,owner_id=OWNER,bound_owner_id=OWNER,
            authorize_owner=auth,order_id=OID,order_number=NUMBER))
    assert attempts==["/orders/"+OID,"/orders/"+OID]
    assert ("financial_revision",OWNER) in calls
    assert not any(isinstance(item, tuple) and
                   item[0].startswith(("financial_post","refund_post"))
                   for item in calls)


def test_unrelated_customer_display_changes_do_not_invalidate_same_financial_basis(monkeypatch):
    monkeypatch.setenv(FLAG,"1")
    db,calls,auth=install(monkeypatch)
    attempts=[]
    async def display(db_,owner,method,path,**kwargs):
        attempts.append(path)
        body=deepcopy(original())
        if len(attempts)==2:
            body["customer_name"]="DIFFERENT CUSTOMER DISPLAY - DO NOT EXPORT"
        return {"success":True,"data":body}
    sys.modules["salla_integration.service"].call_salla=display
    result=asyncio.run(read_one_native_paid_effect(
        db,owner_id=OWNER,bound_owner_id=OWNER,
        authorize_owner=auth,order_id=OID,order_number=NUMBER))
    assert result["enabled"] is True
    assert result["count"] is None
    assert result["findings"][0]["status"]=="needs_review"
    assert "DIFFERENT CUSTOMER DISPLAY" not in repr(result)
    assert attempts==["/orders/"+OID,"/orders/"+OID]


def test_paused_transaction_collection_skips_order_oauth_and_ledger(monkeypatch):
    monkeypatch.setenv(FLAG, "1")
    db, calls, auth = install(monkeypatch)
    sys.modules["salla_integration.service"]._PAUSED_COLLECTION_READS = frozenset({"/transactions"})
    result = asyncio.run(read_one_native_paid_effect(
        db, owner_id=OWNER, bound_owner_id=OWNER, authorize_owner=auth,
        order_id=OID, order_number=NUMBER))
    assert calls == [("owner_authorized", OWNER)]
    assert db["salla_integrations"].queries == []
    assert result["status"] == "source_unavailable"
    assert result["coverage"] == "unavailable" and result["count"] is None
    assert result["reason_code"] == "salla_transaction_collection_paused"
    assert result["source_reads_performed"] is False
    assert result["financial_posting_performed"] is False
    assert result["posting_eligibility_certified"] is False
    assert result["findings"] == []


@pytest.mark.parametrize("change", [
    lambda rows: rows[0].update(id="replacement"),
    lambda rows: rows[0]["status"].update(slug="refunded"),
    lambda rows: rows[0]["total"].update(amount="299.00"),
    lambda rows: rows[0]["references"].update(transaction="different"),
    lambda rows: rows[0].update(pending_refund_amount="5.00"),
    lambda rows: rows.append({**transaction(), "id": "another"}),
    lambda rows: rows.clear(),
])
def test_transaction_drift_alone_invalidates_a_matched_order(monkeypatch, change):
    monkeypatch.setenv(FLAG, "1")
    data = saved()
    data["engine"]["facts"]["capture:" + REF] = fact()
    data["engine"]["obligations"]["provider:" + OID] = obligation()
    db, calls, auth = install(monkeypatch, financial=data)
    pages = sys.modules["salla_integration.courier_delivery_sync"]
    fetch = pages._complete_pages

    async def read(*args, **kwargs):
        rows = await fetch(*args, **kwargs)
        if ("financial_snapshot", OWNER) in calls:
            change(rows)
        return rows

    pages._complete_pages = read
    with pytest.raises(ValueError, match="transactions changed"):
        asyncio.run(read_one_native_paid_effect(
            db, owner_id=OWNER, bound_owner_id=OWNER, authorize_owner=auth,
            order_id=OID, order_number=NUMBER))


def test_last_source_read_cannot_race_the_financial_revision_check(monkeypatch):
    monkeypatch.setenv(FLAG, "1")
    db, calls, auth = install(monkeypatch)
    finance = sys.modules["operational_financial_position_state"]
    check = finance.require_current_snapshot

    async def revision(*args):
        await check(*args)
        if calls.count(("Salla", OWNER, "GET", "/orders/" + OID)) == 2:
            raise ValueError("changed ledger revision")

    finance.require_current_snapshot = revision
    with pytest.raises(ValueError, match="changed ledger revision"):
        asyncio.run(read_one_native_paid_effect(
            db, owner_id=OWNER, bound_owner_id=OWNER, authorize_owner=auth,
            order_id=OID, order_number=NUMBER))


def test_transaction_display_changes_are_ignored_and_not_returned(monkeypatch):
    monkeypatch.setenv(FLAG, "1")
    db, calls, auth = install(monkeypatch)
    pages = sys.modules["salla_integration.courier_delivery_sync"]
    fetch = pages._complete_pages

    async def read(*args, **kwargs):
        rows = await fetch(*args, **kwargs)
        if ("financial_snapshot", OWNER) in calls:
            rows[0]["card_number"] = "PRIVATE OTHER MASK"
        return rows

    pages._complete_pages = read
    result = asyncio.run(read_one_native_paid_effect(
        db, owner_id=OWNER, bound_owner_id=OWNER, authorize_owner=auth,
        order_id=OID, order_number=NUMBER))
    assert calls.count(("transaction_pages", OWNER, "/transactions", 3)) == 2
    assert "PRIVATE" not in repr(result)
    assert result["posting_eligibility_certified"] is False


def test_valid_paginated_list_over_single_capture_limit_never_uses_a_prefix(monkeypatch):
    monkeypatch.setenv(FLAG, "1")
    txns = [{**transaction(), "id": str(i)} for i in range(11)]
    result, calls, _ = probe(monkeypatch, txns=txns)
    assert result["findings"][0]["status"] == "source_unavailable"
    assert result["count"] is None
    assert calls.count(("transaction_pages", OWNER, "/transactions", 3)) == 1
