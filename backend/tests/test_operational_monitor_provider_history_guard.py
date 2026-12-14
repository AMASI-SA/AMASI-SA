"""Conservative alternative provider statement and settlement history review."""
from copy import deepcopy
import sys
import types

import pytest

from operational_monitor_provider_history_guard import (
    review_for_prior_provider_effect,
)

ORDER="123"
NUMBER="451"
PROVIDER="tamara"
CREATED="2026-12-10T08:00:00+03:00"
AT="2026-12-13T11:00:00+03:00"


def state():
    return {
        "owner_id":"owner", "started_at":"2026-12-01T00:00:00+03:00",
        "engine":{"facts":{},"obligations":{},"provider_reports":{}},
        "movements":[],"openings":{},
        "customer_returns":[],"customer_exchanges":[],
        "provider_history_reviews":{},
    }


def normalized():
    return {
        "provider":PROVIDER, "currency":"SAR", "gross":"300.00",
        "captures":[{"id":"CAPTURE-1","amount":"300.00",
                     "captured_at":"2026-12-10T10:00:00+03:00"}],
        "cancelled":"0", "refunds":[],
    }


def screen(state_=None, norm=None):
    return review_for_prior_provider_effect(
        state() if state_ is None else state_,
        order_id=ORDER, order_number=NUMBER, provider=PROVIDER,
        created_at=CREATED, observed_at=AT,
        normalized=normalized() if norm is None else norm,
    )


def test_new_clean_order_without_prior_money_is_not_blocked_by_history_review():
    data=state()
    before=deepcopy(data)
    assert screen(data)==(False,None)
    assert data==before


def test_approved_statement_payment_by_order_identity_requires_review_even_when_no_capture_fact():
    data=state()
    data["engine"]["facts"]["provider_statement_payment:"+ORDER+":tamara"]={
        "owner_id":"owner","order_id":ORDER,"provider":"tamara",
        "amount":"300.00",
    }
    blocked,reason=screen(data)
    assert blocked is True
    assert reason=="provider_statement_payment_already_recorded_or_conflicted"


def test_statement_saved_under_different_key_but_same_order_is_still_reviewed():
    data=state()
    data["engine"]["facts"]["provider_statement_payment:legacy:tamara"]={
        "order_id":ORDER,"provider":"tamara","amount":"300.00",
    }
    assert screen(data)[1]=="provider_statement_payment_already_recorded_or_conflicted"


@pytest.mark.parametrize("case_type",["customer_returns","customer_exchanges"])
def test_refund_or_exchange_of_same_order_prevents_fabricated_new_capture(case_type):
    data=state()
    data[case_type]=[{"order_id":ORDER,"order_number":NUMBER,"status":"pending"}]
    assert screen(data)[1]=="customer_return_or_exchange_overlap"


def test_unrelated_return_does_not_block_clean_order():
    data=state()
    data["customer_returns"]=[{"order_id":"different","order_number":"999"}]
    assert screen(data)==(False,None)


def test_pooled_provider_settlement_routes_through_exact_existing_history_guard(monkeypatch):
    data=state()
    data["movements"]=[{
        "party_type":"provider","party_id":"tamara","currency":"SAR",
        "kind":"settlement","direction":"incoming","amount":"300.00",
        "allocations":[],
    }]
    touched=[]
    def late(state_,order,payment,*,obligation_key,through):
        touched.append((state_,order,payment,obligation_key,through))
        return True
    monkeypatch.setitem(sys.modules,"operational_provider_history",
        types.SimpleNamespace(late_payment_blocks=late))
    assert screen(data)==(True,"canonical_provider_payout_overlap_requires_review")
    assert len(touched)==1
    assert touched[0][0] is data
    assert touched[0][1]["id"]==ORDER
    assert touched[0][3]=="provider:"+ORDER
    assert touched[0][4]==AT
    assert data["movements"][0]["allocations"]==[]


def test_validated_other_provider_settlement_is_only_allowed_if_existing_guard_clears_it(monkeypatch):
    data=state()
    data["movements"]=[{
        "party_type":"provider","party_id":"tamara","currency":"SAR",
        "kind":"settlement","direction":"incoming","amount":"100.00",
        "allocations":[{"obligation_id":"provider:999","amount":"100.00"}],
    }]
    monkeypatch.setitem(sys.modules,"operational_provider_history",
        types.SimpleNamespace(late_payment_blocks=lambda *a,**kw: False))
    assert screen(data)==(False,None)


def test_existing_canonical_history_import_unavailable_means_review_not_new_post(monkeypatch):
    data=state()
    data["openings"]={"opening:tamara":{
        "party_type":"provider","party_id":"tamara",
        "currency":"SAR","amount":"300.00","direction":"for_us",
    }}
    monkeypatch.setitem(sys.modules,"operational_provider_history",
        types.SimpleNamespace())
    assert screen(data)[1]=="canonical_provider_history_verification_unavailable"


def test_incomplete_openings_and_financial_metadata_fail_closed_before_canonical_call():
    data=state()
    data["openings"]=None
    assert screen(data)==(True,"provider_history_inventory_unverified")
    data=state()
    data["movements"]="invalid"
    assert screen(data)==(True,"provider_history_inventory_unverified")
    data=state()
    data["provider_history_reviews"]="invalid"
    assert screen(data)==(True,"provider_history_inventory_unverified")


def test_wrong_order_or_provider_identity_fails_without_posting():
    assert review_for_prior_provider_effect(
        state(),order_id="",order_number=NUMBER,provider=PROVIDER,
        created_at=CREATED,observed_at=AT,normalized=normalized()
    )==(True,"provider_history_scope_unverified")
    assert review_for_prior_provider_effect(
        state(),order_id=ORDER,order_number=NUMBER,provider="unknown",
        created_at=CREATED,observed_at=AT,normalized=normalized()
    )==(True,"provider_history_scope_unverified")


def test_prior_cod_collection_cannot_be_classified_as_new_missing_gateway_capture():
    data=state()
    data["engine"]["facts"]["cod_collection:"+ORDER]={
        "amount":"300.00","party_type":"store_driver","order_id":ORDER,
    }
    assert screen(data)==(True,"cod_collection_or_receivable_overlap")


def test_saved_cod_receivable_without_bank_movement_is_also_reviewable():
    data=state()
    data["engine"]["obligations"]["cod:"+ORDER]={
        "id":"cod:"+ORDER,"kind":"cod","confirmed":"300.00",
        "currency":"SAR","direction":"receivable",
    }
    assert screen(data)==(True,"cod_collection_or_receivable_overlap")


def test_pending_manual_cash_receipt_requires_review_before_definite_missing_provider():
    data=state()
    data["customer_collections"]=[{
        "order_id":ORDER,"order_number":NUMBER,"status":"pending",
        "amount":"300.00","destination_type":"bank",
    }]
    assert screen(data)==(True,"customer_collection_pending_or_existing")


def test_manual_collection_of_other_order_does_not_block_this_provider_capture():
    data=state()
    data["customer_collections"]=[{
        "order_id":"another","order_number":"999","status":"pending",
        "amount":"300.00","destination_type":"bank",
    }]
    assert screen(data)==(False,None)


def test_missing_obligation_inventory_is_not_certified_because_fact_scan_empty():
    data=state()
    data["engine"].pop("obligations")
    assert screen(data)==(True,"provider_history_inventory_unverified")


@pytest.mark.parametrize("field,value",[
    ("openings",{"bad":None}),
    ("movements",[None]),
    ("customer_returns",[None]),
    ("customer_exchanges",["corrupt"]),
    ("customer_collections",[False]),
])
def test_corrupted_saved_alternative_financial_rows_never_look_like_empty_inventory(field,value):
    data=state()
    data[field]=value
    assert screen(data)==(True,"provider_history_inventory_unverified")
