"""Saved unclassified courier bank-statement fact is REVIEW, not a journal."""
import asyncio
import sys
import types
from copy import deepcopy
from datetime import datetime, timezone

import pytest

from operational_monitor_saved_bank_receipts import (
    COLLECTION, SOURCE, MAX_ROWS, FIELDS, EXCLUDE_SEAL, _digest,
    prepared_saved_bank_receipt_reviews, collect_saved_bank_receipt_reviews,
)


def state():
    return {"_id":"owner","owner_id":"owner","status":"active",
            "started_at":"2026-12-01T00:00:00+03:00"}


def movement(**patch):
    row={
        "_id":"operational-bank-movement:"+"a"*64,
        "id":"operational-bank-movement:"+"a"*64,
        "user_id":"owner",
        "source":SOURCE, "financial_source":"operational",
        "bank_account_id":"bank-1",
        "bank_identity_source":"mz2_financial_accounts",
        "bank_identity_version":2,
        "started_at":"2026-12-01T00:00:00+03:00",
        "file_id":"operational-bank-file:"+"b"*64,
        "file_hash":"c"*64,"row_no":1,"row_hash":"d"*64,
        "movement_date":"2026-12-12","amount":"100.00",
        "currency":"SAR","direction":"in",
        "reference":"private bank reference","description":"PRIVATE CUSTOMER ADDRESS",
        "explicit_provider":None,"suggested_provider":None,
        "status":"unclassified",
    }
    row.update(patch)
    row["seal"]=_digest({k:v for k,v in row.items() if k not in EXCLUDE_SEAL})
    return row


def classify(rows=None, saved=None):
    return prepared_saved_bank_receipt_reviews(
        state() if saved is None else saved,
        [movement()] if rows is None else rows,
        owner_id="owner",
    )


def test_sealed_incoming_unclassified_receipt_is_visible_but_not_posted_money():
    value=classify()
    assert value["category"]=="bank_transfers"
    assert value["coverage"]=="partial" and value["count"] is None
    assert value["observed_count"]==1
    item=value["findings"][0]
    assert item["status"]=="needs_review"
    assert item["reason_code"]=="incoming_bank_receipt_unclassified"
    assert item["amount"]=="100.00" and item["currency"]=="SAR"
    assert value["financial_posting_performed"] is False
    assert "PRIVATE CUSTOMER" not in repr(value)
    assert "private bank reference" not in repr(value)
    assert "bank-1" not in repr(value)
    assert "file_id" not in repr(value)


def test_empty_incoming_bank_statement_sample_does_not_certify_zero_transfers():
    value=classify([])
    assert value["count"] is None
    assert value["observed_count"]==0
    assert value["coverage"]=="partial"


def test_source_prior_to_opening_is_not_a_new_payment():
    value=classify([movement(movement_date="2026-11-29")])
    assert value["findings"]==[]
    assert value["count"] is None


def test_future_bank_business_day_is_not_a_current_unclassified_receipt():
    value=classify([movement(movement_date="2099-06-30",amount="NaN")])
    assert value["findings"]==[] and value["count"] is None


def test_bank_upper_day_uses_riyadh_not_utc_and_keeps_native_seal_immutable():
    now=datetime(2026,12,12,21,30,tzinfo=timezone.utc)
    rows=[movement(movement_date="2026-12-13")]
    before=deepcopy(rows)
    value=prepared_saved_bank_receipt_reviews(state(),rows,owner_id="owner",as_of=now)
    assert value["observed_count"]==1 and rows==before
    assert value["financial_posting_performed"] is False
    out=prepared_saved_bank_receipt_reviews(state(),[movement(movement_date="2026-12-14")],
        owner_id="owner",as_of=now)
    assert out["findings"]==[] and out["count"] is None


@pytest.mark.parametrize("clock", [datetime(2026,12,18), "2026-12-18T00:00:00Z"])
def test_bank_observation_requires_aware_clock(clock):
    with pytest.raises(ValueError,match="observation"):
        prepared_saved_bank_receipt_reviews(state(),[],owner_id="owner",as_of=clock)


def test_wrong_owner_or_unapproved_status_cannot_be_laundered_as_a_bank_issue():
    with pytest.raises(ValueError, match="scope"):
        classify([movement(user_id="foreign")])
    with pytest.raises(ValueError, match="scope"):
        classify([movement(status="consumed")])
    with pytest.raises(ValueError, match="scope"):
        classify([movement(explicit_provider="tamara")])


def test_tampered_amount_cannot_pass_original_immutable_seal():
    row=movement()
    row["amount"]="900.00"
    with pytest.raises(ValueError, match="seal"):
        classify([row])


def test_consumed_bank_receipt_is_never_a_second_unclassified_payment():
    with pytest.raises(ValueError, match="scope"):
        classify([movement(operational_event_id="posted-1")])


def test_identical_saved_bank_movement_identity_in_one_scan_fails_closed():
    with pytest.raises(ValueError, match="identity"):
        classify([movement(),movement()])


def test_more_than_bounded_bank_statement_rows_is_source_unavailable_not_zero():
    with pytest.raises(ValueError, match="incomplete"):
        classify([movement() for _ in range(MAX_ROWS+1)])


def test_sar_amount_cannot_be_float_nan_or_subhalala_guess():
    for amount in ("NaN","-10.00","0.00","5.001",100.0):
        row=movement(amount=amount)
        with pytest.raises(ValueError, match="amount|monetary"):
            classify([row])


def test_corrupt_start_or_bad_date_causes_unknown_source_not_certified_no_gaps():
    with pytest.raises(ValueError, match="opening"):
        classify(saved={**state(),"started_at":"2026-12-01T00:00:00"})
    with pytest.raises(ValueError, match="date"):
        classify([movement(movement_date="invalid")])


class Cursor:
    def __init__(self,rows):
        self.rows=rows
    def sort(self,*args):
        return self
    def limit(self,size):
        return Cursor(self.rows[:size])
    async def to_list(self,size):
        return deepcopy(self.rows[:size])


class Collection:
    def __init__(self,rows):
        self.rows=rows;self.calls=[]
    def find(self,query,projection,**kwargs):
        self.calls.append((query,projection,kwargs))
        assert query["user_id"]=="owner"
        assert query["status"]=="unclassified"
        return Cursor(self.rows)
    def __getattr__(self,name):
        if name.startswith(("insert","replace","update","delete")):
            raise AssertionError("monitor may not write bank or finance")
        raise AttributeError(name)


def test_saved_bank_cursor_reads_only_metadata_under_owner_and_short_timeout(monkeypatch):
    async def read_view(db,scope,projection):
        assert scope=={"_id":"owner","owner_id":"owner"}
        return state()
    monkeypatch.setitem(sys.modules, "operational_state_pages",
                        types.SimpleNamespace(read_view=read_view))
    bank=Collection([movement()])
    result=asyncio.run(collect_saved_bank_receipt_reviews(
        {COLLECTION:bank}, "owner",
    ))
    assert result["observed_count"]==1
    assert result["financial_posting_performed"] is False
    assert bank.calls[0][2]["max_time_ms"]==1500
    assert "content" not in FIELDS
    assert "receipt_url" not in FIELDS
