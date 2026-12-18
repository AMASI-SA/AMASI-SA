"""Read-only signed Salla inbox exceptions are never an inferred paid sale."""
import asyncio
import hashlib
import sys
import types
from copy import deepcopy
from datetime import datetime, timezone

import pytest

from operational_monitor_saved_order_inbox import (
    INBOX, FIELDS, MAX_EVENTS,
    prepared_saved_order_inbox, collect_saved_order_inbox_candidates,
)

KEY = hashlib.sha256(b"original-signed-salla-event").hexdigest()

def saved():
    return {"_id":"owner","owner_id":"owner","status":"active",
            "started_at":"2026-12-01T00:00:00+03:00"}

def event(**override):
    value={
        "_id":KEY,"user_id":"owner","merchant_id":"salla-merchant",
        "order_number":"1245","state":"pending",
        "created_at":datetime(2026,12,12,23,0,tzinfo=timezone.utc),
        "event":{"event":"order.payment.updated"},
        "operational_prospective_hold":{"reason":"prospective_native_capture_unverified"},
        "customer_phone":"DO-NOT-LEAK","signed_event":"SECRET-DATA",
        "amount":"1,400.00",
    }
    value.update(override)
    return value

def classify(events=None, *, snapshot=None):
    return prepared_saved_order_inbox(
        saved() if snapshot is None else snapshot,
        [event()] if events is None else events,owner_id="owner")

def test_held_signed_paid_order_update_is_review_not_missing_posted_money():
    result=classify()
    assert result["coverage"]=="partial" and result["count"] is None
    assert result["category"]=="orders" and result["observed_count"]==1
    assert result["findings"][0]["status"]=="needs_review"
    assert result["findings"][0]["reason_code"]=="pending_order_financial_source_hold"
    assert result["findings"][0]["reference"]=="1245"
    assert "amount" not in result["findings"][0]
    assert "DO-NOT-LEAK" not in repr(result)
    assert "SECRET-DATA" not in repr(result)
    assert result["financial_posting_performed"] is False

def test_normal_queued_order_is_not_false_missing_sales_entry():
    result=classify([event(operational_prospective_hold=None)])
    assert result["findings"]==[]
    assert result["count"] is None

def test_completed_unrelated_event_without_prospective_receipt_is_not_missing():
    result=classify([event(state="done",operational_prospective_hold=None)])
    assert result["findings"]==[] and result["coverage"]=="partial"

def test_completed_source_with_explicit_unresolved_hold_requires_review():
    result=classify([event(state="done")])
    assert result["findings"][0]["status"]=="needs_review"
    assert result["findings"][0]["reason_code"]=="completed_order_event_requires_financial_review"

def test_complete_prospective_marker_does_not_claim_new_entry():
    marker={"schema":1,"status":"posted","effect":"posted",
            "event_ref":KEY,"order_number":"1245"}
    result=classify([event(state="done",operational_prospective_payment=marker)])
    assert result["findings"]==[]
    assert result["count"] is None

def test_wrong_prospective_marker_needs_review_not_automatic_retry():
    marker={"schema":1,"status":"posted","effect":"posted",
            "event_ref":"wrong","order_number":"1245"}
    result=classify([event(state="done",operational_prospective_payment=marker)])
    assert result["findings"][0]["reason_code"]=="saved_paid_order_receipt_conflict"
    assert result["findings"][0]["status"]=="needs_review"

def test_signed_event_prior_to_opening_is_excluded_without_backfill():
    result=classify([event(created_at=datetime(2026,11,1,tzinfo=timezone.utc))])
    assert result["findings"]==[] and result["count"] is None


def test_future_signed_event_is_not_a_current_payment_hold():
    result=classify([event(created_at=datetime(2099,6,30,tzinfo=timezone.utc),
                           state="done", operational_prospective_payment={"status":"invalid"})])
    assert result["findings"]==[] and result["count"] is None


def test_signed_event_at_observation_is_inclusive_and_metadata_not_mutated():
    now=datetime(2026,12,12,23,0,tzinfo=timezone.utc)
    rows=[event(created_at=now)]
    before=deepcopy(rows)
    value=prepared_saved_order_inbox(saved(),rows,owner_id="owner",as_of=now)
    assert value["observed_count"]==1 and rows==before
    assert value["financial_posting_performed"] is False
    rows[0]["created_at"]=datetime(2026,12,12,23,0,0,1,tzinfo=timezone.utc)
    assert prepared_saved_order_inbox(saved(),rows,owner_id="owner",as_of=now)["findings"]==[]


@pytest.mark.parametrize("clock", [datetime(2026,12,18), "2026-12-18T00:00:00Z"])
def test_signed_inbox_observation_requires_timezone(clock):
    with pytest.raises(ValueError,match="observation"):
        prepared_saved_order_inbox(saved(),[],owner_id="owner",as_of=clock)


def test_missing_native_inbox_timestamp_keeps_source_unknown():
    with pytest.raises(ValueError,match="timestamp"):
        classify([event(created_at=None)])

def test_unknown_payment_event_and_invalid_owner_are_fenced():
    result=classify([event(event={"event":"some.other.event"})])
    assert result["findings"]==[]
    with pytest.raises(ValueError,match="tenant"):
        classify([event(user_id="foreign")])
    with pytest.raises(ValueError,match="identity"):
        classify([event(_id="invalid")])

def test_duplicate_signed_event_hash_fails_not_silently_counted_twice():
    with pytest.raises(ValueError,match="identity"):
        classify([event(),event()])

def test_source_overflow_and_bad_opening_cannot_certify_complete():
    with pytest.raises(ValueError,match="bounded"):
        classify([event() for i in range(MAX_EVENTS+1)])
    with pytest.raises(ValueError,match="opening"):
        classify(snapshot={**saved(),"started_at":"2026-12-01T00:00:00"})

class Cursor:
    def __init__(self,rows):
        self.rows=rows
    def sort(self,*args):
        return self
    def limit(self,n):
        self.rows=self.rows[:n]
        return self
    async def to_list(self,n):
        rows,self.rows=self.rows[:n],self.rows[n:]
        return rows

class Collection:
    def __init__(self,rows):
        self.rows=rows
        self.calls=[]
    def find(self,query,projection):
        self.calls.append((query,projection))
        return Cursor([r for r in self.rows if r.get("user_id")==query["user_id"]])
    def __getattr__(self,name):
        if name.startswith(("update","delete","insert","replace")):
            raise AssertionError("saved monitor must not post or mutate")
        raise AttributeError(name)

def test_saved_signed_inbox_reader_never_reads_payload_or_writes(monkeypatch):
    async def read_view(db,query,projection):
        assert query=={"_id":"owner","owner_id":"owner"}
        return saved()
    monkeypatch.setitem(sys.modules,"operational_state_pages",
                        types.SimpleNamespace(read_view=read_view))
    db={INBOX:Collection([event()])}
    result=asyncio.run(collect_saved_order_inbox_candidates(db,"owner"))
    assert result["observed_count"]==1
    assert db[INBOX].calls[0][0]["user_id"]=="owner"
    assert "event.data" not in FIELDS
    assert "signed_event" not in FIELDS
    assert "customer_phone" not in FIELDS
    assert result["financial_posting_performed"] is False


@pytest.mark.parametrize("patch", [
    {"started_at":"2099-01-01T00:00:00Z"},
    {"started_at":"invalid"},
    {"started_at":"2026-12-01T00:00:00"},
    {"started_at":None},
    {"_id":"foreign"},
    {"owner_id":"foreign"},
    {"status":"closed"},
])
def test_empty_signed_inbox_validates_active_period_before_source_cursor(monkeypatch,patch):
    async def read_view(*args):
        return {**saved(),**patch}
    monkeypatch.setitem(sys.modules,"operational_state_pages",types.SimpleNamespace(read_view=read_view))
    collection=Collection([])
    with pytest.raises(ValueError):
        asyncio.run(collect_saved_order_inbox_candidates({INBOX:collection},"owner"))
    assert collection.calls==[]


def test_empty_signed_inbox_without_start_cannot_publish_zero(monkeypatch):
    state=saved();state.pop("started_at")
    async def read_view(*args):return state
    monkeypatch.setitem(sys.modules,"operational_state_pages",types.SimpleNamespace(read_view=read_view))
    collection=Collection([])
    with pytest.raises(ValueError):
        asyncio.run(collect_saved_order_inbox_candidates({INBOX:collection},"owner"))
    assert collection.calls==[]


def test_valid_empty_signed_inbox_is_still_partial_without_certified_count(monkeypatch):
    async def read_view(*args):return saved()
    monkeypatch.setitem(sys.modules,"operational_state_pages",types.SimpleNamespace(read_view=read_view))
    collection=Collection([])
    result=asyncio.run(collect_saved_order_inbox_candidates({INBOX:collection},"owner"))
    assert result["observed_count"]==0 and result["coverage"]=="partial"
    assert result["count"] is None and result["financial_posting_performed"] is False
