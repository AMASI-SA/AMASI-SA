"""Owner-only saved recorded-scope preview ASGI acceptance (no posting)."""
from copy import deepcopy

from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
import pytest

from operational_recorded_scope_routes import (
    attach_recorded_scope_preview, FLAG,
)
import operational_visible_report_read
import operational_financial_position_state
import operational_balance_service
import operational_financial_activity_runtime


def sample():
    return {
        "status": "active",
        "as_of": "2026-12-13T12:00:00+03:00",
        "issues": [{"code": "operational_source_read_timeout"}],
        "parties": [
            {"party_type":"bank","party_id":"main","currency":"SAR",
             "actual":"1000.00"},
            {"party_type":"supplier","party_id":"s-1","currency":"SAR",
             "outstanding_receivable":"0.00",
             "outstanding_payable":"80.00"},
        ],
    }


def app(monkeypatch, *, data=None, status="active"):
    calls=[]
    values={"user":"owner","role":"owner","source":"mezan2","owner":"owner"}
    saved=sample() if data is None else data
    source_state={"_id":"owner","owner_id":"owner","status":status,
                  "revision":5,"started_at":"2026-12-01T00:00:00+03:00",
                  "engine":{"as_of":saved.get("as_of")}}

    async def current_user():
        return {"id":values["user"],"role":values["role"]}
    async def scope(db,user,permission):
        calls.append(("scope",permission))
        assert permission=="reports"
        return {"id":values["user"],"role":values["role"]},values["owner"],values["source"]
    async def saved_read(db,merchant):
        calls.append(("saved_read",merchant))
        return dict(source_state)
    async def current(db,merchant,value):
        calls.append(("snapshot_checked",merchant))
        assert merchant=="owner"
        assert value["revision"]==5
    async def inactive(db,merchant):
        calls.append(("accounting_inactive",merchant))
    async def compute(call, *args, **kwargs):
        calls.append(("report_cpu",None))
        return call(*args,**kwargs)
    def report(stored, **kwargs):
        calls.append(("existing_saved_report",stored["revision"]))
        assert kwargs["provider_balances_sar"] is True
        return deepcopy(saved)
    async def visible(request,call):
        return await call()

    monkeypatch.setattr(operational_visible_report_read,
                        "run_visible_report_read",visible)
    monkeypatch.setattr(operational_financial_position_state,
                        "read_financial_position_state",saved_read)
    monkeypatch.setattr(operational_financial_position_state,
                        "require_current_snapshot",current)
    monkeypatch.setattr(operational_balance_service,
                        "accounting_inactive",inactive)
    monkeypatch.setattr(operational_balance_service,
                        "report",report)
    monkeypatch.setattr(operational_financial_activity_runtime,
                        "prepare_in_thread",compute)

    application=FastAPI()
    router=APIRouter(prefix="/api/operational-balances")
    attach_recorded_scope_preview(router,{},current_user,scope)
    application.include_router(router)
    return TestClient(application,raise_server_exceptions=False),values,calls


PATH="/api/operational-balances/financial-position/recorded-scope-preview"


def test_preview_feature_off_returns_404_before_any_auth_or_saved_read(monkeypatch):
    monkeypatch.delenv(FLAG,raising=False)
    api,actor,calls=app(monkeypatch)
    response=api.get(PATH)
    assert response.status_code==404
    assert response.headers.get("cache-control")=="no-store"
    assert calls==[]


def test_owner_only_preview_uses_saved_report_and_never_checks_external_sources(monkeypatch):
    monkeypatch.setenv(FLAG,"1")
    api,actor,calls=app(monkeypatch)
    response=api.get(PATH)
    assert response.status_code==200, response.text
    assert response.headers["cache-control"]=="no-store"
    body=response.json()
    assert body["scope"]=="recorded_entries_received_only"
    assert body["preview_only"] is True
    assert body["recorded_scope_complete"] is True
    assert body["external_source_inventory_checked"] is False
    assert body["source_discovery_complete"] is None
    assert body["financial_posting_performed"] is False
    assert body["posting_eligibility_checked"] is False
    assert body["currencies"]["SAR"]["recorded_monetary_position"]=="920.00"
    assert calls.count(("saved_read","owner"))==1
    assert calls.count(("snapshot_checked","owner"))==1
    assert calls.count(("existing_saved_report",5))==1
    assert not any("salla" in key or "monitor" in key
                   for key,_ in calls)


@pytest.mark.parametrize("user,role,source",[
    ("staff","accountant","mezan2"),
    ("owner","owner","employee_app"),
    ("owner","viewer","mezan2"),
])
def test_staff_or_mobile_may_not_read_saved_money_even_if_flag_enabled(
        monkeypatch,user,role,source):
    monkeypatch.setenv(FLAG,"1")
    api,actor,calls=app(monkeypatch)
    actor.update(user=user,role=role,source=source)
    response=api.get(PATH)
    assert response.status_code==403
    assert not any(event=="saved_read" for event,_ in calls)


def test_corrupt_accounting_packet_is_not_masked_by_recorded_scope_100_percent(monkeypatch):
    monkeypatch.setenv(FLAG,"1")
    bad=sample()
    bad["issues"].append({"code":"operational_financial_snapshot_invalid"})
    api,actor,calls=app(monkeypatch,data=bad)
    response=api.get(PATH)
    assert response.status_code>=400
    assert "recorded_scope_complete" not in response.text


def test_inactive_ledger_never_advertises_valid_recorded_scope(monkeypatch):
    monkeypatch.setenv(FLAG,"1")
    api,actor,calls=app(monkeypatch,status="draft")
    response=api.get(PATH)
    assert response.status_code==409
    assert not any(event=="report_cpu" for event,_ in calls)
