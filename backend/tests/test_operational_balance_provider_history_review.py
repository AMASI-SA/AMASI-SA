from copy import deepcopy
from decimal import Decimal
from hashlib import sha256

import httpx
import pytest
from fastapi import FastAPI, Header

from operational_balance_engine import reconcile
from operational_balance_routes import make_operational_balance_router
from operational_balance_store import STATES, RECEIPTS, digest, initial, read
from operational_provider_history import BLOCKS, HISTORICAL, REVIEWS, approved_context, preview_row, proof_hash
from operational_provider_history_service import _candidates
from operational_provider_transaction_evidence import normalize_operational_payment
from test_operational_balance_integration import run
from test_operational_balance_order_page_recognition import BORN, START, T1, T2, raw_document, normalize

OID = "1001"
KEY = "provider:" + OID


def history(*, captures=False):
    # Legacy partial-payment reviews retain these overlap/permission guards.
    # Fully paid page admission deliberately bypasses this review path.
    raw = raw_document("100", "50")
    raw['total'] = {'amount': '150.00', 'currency': 'SAR'}
    if captures:
        raw["payment"] = {"method":"tamara","status":"captured","paid_at":BORN,"reference":"tx-1","paid_amount":"100"}
    p, issues = normalize_operational_payment({**raw, "updated_at":T1}, 'SAR', '150.00', BORN, T2,
        owner='owner', order_number='123', provider_order_id=OID, rows=[], source={'user_id':'owner','order_number':'123'})
    assert p and not issues
    p["order_page_balance"]["owner_id"] = "owner"
    s = {**initial("owner"),"status":"active","started_at":START,"revision":1,
         "openings":{"opening-id":{"id":"opening-id","party_id":"tamara","party_type":"provider","currency":"SAR","direction":"for_us","amount":"400.00"}},
         "engine":{"as_of":"2026-10-05T12:00:00+00:00","facts":{},"obligations":{}}}
    order = {"id":OID,"order_number":"123","currency":"SAR","created_at":BORN,"updated_at":T1,"payment":p}
    # Persisted pre-upgrade review snapshot, before the late-evidence rule changed.
    s["engine"]["issues"] = [{"code": HISTORICAL, "source_id": KEY,
        "history_proof_hash": proof_hash(order, {**p, "currency": "SAR", "refunds": []}), "history_created_at": BORN,
        "order_page_balance_review": {k: p["order_page_balance"][k] for k in
            ("order_id", "order_number", "provider", "currency", "gross", "paid", "remaining")}}]
    return s,order


def authorize(state):
    row, code = _candidates(state)[OID]
    item = preview_row(state,row,code)
    assert not item["blocks"]
    state[REVIEWS] = {digest(OID):{"owner_id":"owner","confirmed_by":"owner","proof_hash":row["proof_hash"],
                                   "preview_hash":item["preview_hash"],"evidence_id":"saved-fixture"}}


@pytest.mark.parametrize("captures",[False, True])
def test_post_start_payment_requires_original_capture_before_leaving_historical_review(captures):
    state,order = history(captures=captures)
    before = deepcopy(state)
    assert KEY not in state["engine"]["obligations"]
    result = reconcile(state,{"orders":[order]},T2)
    if captures:
        assert result["engine"]["obligations"][KEY]["confirmed"] == "100.00"
        assert result["engine"]["obligations"][KEY]["fee_estimate_complete"] is False
        assert result["engine"]["obligations"][KEY]["business_date"] == "2026-10-05"
    else:
        assert KEY not in result["engine"]["obligations"]
        assert any(i["code"] == "provider_original_capture_date_unproven" for i in result["engine"]["issues"])
    assert (not _candidates(result) and result["openings"] == before["openings"] and result["movements"] == [])
    assert reconcile(result,{"orders":[order]},T2) == result


@pytest.mark.parametrize("kind",["pooled","target","credit","unknown","partial","refund","bank","cod","source","before_start"])
@pytest.mark.parametrize("prior_review", [True, False])
def test_late_payment_never_overrides_changed_source_return_or_pooled_and_opening_payout(kind, prior_review):
    state,order=history()
    if prior_review:
        authorize(state)
    movement={"party_type":"provider","party_id":"tamara","currency":"SAR","kind":"settlement","direction":"incoming",
              "amount":"10.00","actual_fee_amount":"0","allocations":[]}
    if kind in {"pooled","opening","target","credit","unknown","partial"}:
        key={"opening":"opening-id","target":KEY,"credit":"credit:"+KEY,"unknown":"provider:other","partial":"provider:other"}.get(kind)
        if key:
            movement["allocations"]=[{"obligation_id":key,"amount":"9.00" if kind=="partial" else "10.00"}]
        state["movements"]=[movement]
        row,code=_candidates(state)[OID]
        block = {"pooled":"pooled","opening":"opening_settlement","partial":"pooled","target":"target","credit":"target"}.get(kind,"movement")
        assert BLOCKS[block] in preview_row(state,row,code)["blocks"]
    elif kind=="refund":
        state["customer_returns"]=[{"id":"r1","order_id":OID,"status":"refunded","shipping":{"kind":"none"}}]
    elif kind=="bank":
        state["movements"]=[{"party_type":"bank","party_id":"bank","currency":"SAR","direction":"incoming","order_number":"123","allocations":[]}]
    elif kind=="cod":
        state["engine"]["facts"]["cod_collection:"+OID]={"amount":"100.00","id":"f1","party_type":"courier","evidence_complete":True}
    elif kind=="source":
        order["updated_at"] = T2
    else:
        order["created_at"]=START
    assert not approved_context(state,order,order["payment"])
    result=reconcile(state,{"orders":[order]},T2)
    assert result["engine"]["obligations"].get(KEY,{}).get("confirmed","0.00") == "0.00"
    assert result["movements"] == state["movements"] and result["openings"] == state["openings"]


@pytest.mark.parametrize("captures", [False, True])
@pytest.mark.parametrize("kind", ["settlement", "collection"])
@pytest.mark.parametrize("currency", ["SAR", "KWD"])
def test_post_start_payment_can_follow_an_explicitly_settled_prestart_opening(captures, kind, currency):
    state, order = history(captures=captures)
    order["currency"] = order["payment"]["currency"] = currency
    order["payment"]["order_page_balance"]["currency"] = currency
    if currency != "SAR":
        order["customer_payment_sar"] = {"currency": currency, "basis": "salla_list_paid",
            "native": {"tamara": "100.00"}, "shares": {"tamara": "1250.00"}, "paid": "1250.00"}
    fee = "10.00" if kind == "settlement" else "0.00"
    state["movements"] = [
        {"id": "opening-payout-one", "party_type": "provider", "party_id": "tamara", "currency": "SAR", "kind": kind,
         "direction": "incoming", "amount": str(Decimal("100") - Decimal(fee)), "actual_fee_amount": fee,
         "occurred_at": T1, "allocations": [{"obligation_id": "opening-id", "amount": "100.00"}]},
        {"id": "opening-payout-two", "party_type": "provider", "party_id": "tamara", "currency": "SAR", "kind": kind,
         "direction": "incoming", "amount": "75.00", "actual_fee_amount": "0.00", "occurred_at": T1,
         "allocations": [{"obligation_id": "opening-id", "amount": "75.00"}]},
    ]
    before = deepcopy(state)
    result = reconcile(state, {"orders": [order]}, T2)
    if captures:
        assert result["engine"]["obligations"][KEY]["confirmed"] == "100.00"
        assert result["engine"]["obligations"][KEY]["business_date"] == "2026-10-05"
    else:
        assert KEY not in result["engine"]["obligations"]
        assert any(i["code"] == "provider_original_capture_date_unproven" for i in result["engine"]["issues"])
    assert result["openings"] == before["openings"] and result["movements"] == before["movements"]
    assert reconcile(result, {"orders": [order]}, T2) == result


@pytest.mark.parametrize("currency", ["SAR", "KWD"])
@pytest.mark.parametrize("change", ["pooled", "partial", "target", "credit", "fee", "payment", "refund", "correction"])
def test_collection_exception_preserves_pooled_target_and_movement_kind_guards(currency, change):
    state, order = history()
    order["currency"] = order["payment"]["currency"] = currency
    order["payment"]["order_page_balance"]["currency"] = currency
    if currency != "SAR":
        order["customer_payment_sar"] = {"currency": currency, "basis": "salla_list_paid",
            "native": {"tamara": "100.00"}, "shares": {"tamara": "1250.00"}, "paid": "1250.00"}
    payout = {"party_type": "provider", "party_id": "tamara", "currency": "SAR", "kind": "collection",
        "direction": "incoming", "amount": "100.00", "actual_fee_amount": "0.00", "occurred_at": T1,
        "allocations": [{"obligation_id": "opening-id", "amount": "100.00"}]}
    if change == "pooled":
        payout["allocations"] = []
    elif change == "partial":
        payout["allocations"][0]["amount"] = "99.00"
    elif change == "target":
        payout["order_number"] = order["order_number"]
    elif change == "credit":
        payout["allocations"][0]["obligation_id"] = "credit:" + KEY
    elif change == "fee":
        payout.update(amount="99.00", actual_fee_amount="1.00")
    else:
        payout["kind"] = change
    state["movements"] = [payout]
    before = deepcopy(state)
    result = reconcile(state, {"orders": [order]}, T2)
    assert KEY not in result["engine"]["obligations"]
    assert result["movements"] == before["movements"] and result["openings"] == before["openings"]


@pytest.mark.parametrize("allocation", ["99.00", "500.00"])
def test_post_start_payment_stays_held_for_partial_or_excess_opening_allocation(allocation):
    state, order = history()
    state["movements"] = [{"party_type": "provider", "party_id": "tamara", "currency": "SAR", "kind": "settlement",
        "direction": "incoming", "amount": "100.00" if allocation == "99.00" else "500.00", "actual_fee_amount": "0.00",
        "allocations": [{"obligation_id": "opening-id", "amount": allocation}]}]
    result = reconcile(state, {"orders": [order]}, T2)
    assert KEY not in result["engine"]["obligations"]


def test_pending_legacy_approval_does_not_supply_a_missing_original_capture_date():
    state, order = history()
    authorize(state)
    order["payment"]["order_page_balance"]["transaction_reference"] = "newly-preserved-reference"
    result = reconcile(state, {"orders": [order]}, T2)
    assert KEY not in result["engine"]["obligations"]
    assert "provider_order_balance:" + OID not in result["engine"]["facts"]
    assert result[REVIEWS] == state[REVIEWS]
    assert any(i["code"] == "provider_original_capture_date_unproven" for i in result["engine"]["issues"])


def test_foreign_pending_approval_cannot_release_late_payment():
    state, order = history()
    authorize(state)
    state[REVIEWS][digest(OID)]["confirmed_by"] = "other"
    result = reconcile(state, {"orders": [order]}, T2)
    assert KEY not in result["engine"]["obligations"]
    assert _candidates(result)[OID][1] == HISTORICAL


def test_prepaid_delivery_zero_custody_marker_is_not_a_cash_collection():
    state, order = history(captures=True)
    state["engine"]["facts"]["cod_collection:" + OID] = {"amount": "0.00", "evidence": {}}
    result = reconcile(state, {"orders": [order]}, T2)
    assert result["engine"]["obligations"][KEY]["confirmed"] == "100.00"


def test_http_review_requires_owner_scoped_evidence_and_only_writes_idempotent_metadata():
    async def scenario(db):
        s,order=history(captures=True)
        await db[STATES].insert_one(s)
        app=FastAPI()
        async def user(x_test_user: str=Header(default="owner")):
            return {"id":x_test_user}
        app.include_router(make_operational_balance_router(db,user),prefix="/api")
        url="/api/operational-balances/provider-history-reviews"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://local") as c:
            assert (await c.get(url,headers={"x-test-user":"staff"})).status_code == 403
            view=(await c.get(url)).json()
            assert await read(db,"owner") == s and len(view["items"]) == 1
            item=view["items"][0]
            doc=sha256(b"provider statement fixture").hexdigest(); evidence=digest(["owner",doc])
            payload={"request_id":"one-review","expected_session_scope":view["session_scope"],"expected_preview_hash":item["preview_hash"],
                     "order_id":OID,"statement_reference":"statement 123 row 1","evidence_id":evidence,"confirmed_outstanding":True}
            assert (await c.post(url+"/approve",json=payload)).status_code == 422
            await db[RECEIPTS].insert_one({"_id":evidence,"owner_id":"owner","sha256":doc})
            assert (await c.post(url+"/approve",json={**payload,"expected_preview_hash":"f"*64})).status_code == 409
            assert (await c.post(url+"/approve",json={**payload,"confirmed_outstanding":False})).status_code == 422
            a=await c.post(url+"/approve",json=payload); assert a.status_code==200,a.text
            again=await c.post(url+"/approve",json=payload); assert again.json()==a.json()
            assert (await c.post(url+"/approve",json={**payload,"request_id":"different-request"})).status_code == 409
            updated=await read(db,"owner")
            assert updated["openings"]==s["openings"] and updated["movements"]==s["movements"] and updated["engine"]==s["engine"]
            assert len(updated["audit"])==1
            assert (await c.get(url)).json()["items"][0]["awaiting_refresh"]
            # Approval remains bound to the reviewed original capture evidence.
            # Removing that evidence cannot reuse the approval for another source.
            _, undated = history()
            held = reconcile(updated,{"orders":[undated]},T2)
            assert KEY not in held["engine"]["obligations"]
            assert any(i["code"] == HISTORICAL for i in held["engine"]["issues"])
            confirmed = reconcile(updated,{"orders":[order]},T2)
            assert confirmed["engine"]["obligations"][KEY]["confirmed"] == "100.00"
            assert confirmed["engine"]["obligations"][KEY]["business_date"] == "2026-10-05"
    run(scenario)
