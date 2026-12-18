"""Existing delivery worker held jobs surface as review, never replay cash."""
import asyncio
import sys
import types
from copy import deepcopy
from datetime import datetime, timezone
import pytest

from operational_monitor_saved_delivery_jobs import (
    EVENTS, MAX_ROWS, FIELDS, prepared_delivery_job_cases,
    collect_saved_delivery_job_cases,
)


def snapshot():
    return {"_id":"owner","owner_id":"owner","status":"active",
            "started_at":"2026-12-01T00:00:00+03:00"}


def event(method="cash", **changes):
    row={
        "user_id":"owner","id":"delivery-event-1", "order_id":"salla:123",
        "order_number":"123","event_type":"store_delivery_delivered",
        "payment_method":method,
        "occurred_at":"2026-12-12T21:00:00Z",
        "operational_cash_job":{"status":"held","reason":"driver_direct_source_review_required"},
        "operational_noncash_job":{"status":"held","reason":"driver_noncash_review_required"},
        "customer_name":"DO-NOT-LEAK","customer_phone":"059999999",
    }
    row.update(changes)
    return row


def scan(category="cash_receipts", events=None, state=None):
    return prepared_delivery_job_cases(
        snapshot() if state is None else state,
        [event()] if events is None else events,
        owner_id="owner",category=category,
    )


def test_held_driver_cash_job_detected_as_review_without_double_booking():
    x=scan()
    assert x["category"]=="cash_receipts"
    assert x["count"] is None and x["coverage"]=="partial"
    assert x["findings"][0]["status"]=="needs_review"
    assert x["findings"][0]["reference"]=="123"
    assert x["financial_posting_performed"] is False
    assert "DO-NOT-LEAK" not in repr(x)


def test_noncash_driver_fee_job_held_is_different_review_section():
    x=scan("drivers",events=[event("card_terminal")])
    assert x["category"]=="drivers"
    assert x["observed_count"]==1
    assert x["findings"][0]["status"]=="needs_review"


def test_completed_job_with_matching_posted_marker_is_not_a_new_duplicate():
    x=scan(events=[event(operational_cash_job={"status":"done"},
                         operational_cash_posting={"status":"posted","order_id":"salla:123"})])
    assert x["findings"]==[] and x["count"] is None


def test_inconsistent_posted_marker_remains_a_review_not_a_direct_retry():
    x=scan(events=[event(operational_cash_job={"status":"done"},
                         operational_cash_posting={"status":"posted","order_id":"other"})])
    assert x["findings"][0]["reason_code"]=="driver_delivery_job_marker_inconsistent"


@pytest.mark.parametrize("status",["pending","processing","retry"])
def test_pending_or_retried_worker_is_not_falsely_missing_ledger(status):
    x=scan(events=[event(operational_cash_job={"status":status,"reason":"some"})])
    assert x["findings"]==[]
    assert x["count"] is None


def test_deliveries_outside_opening_not_enrolled_as_historical_ledger():
    x=scan(events=[event(occurred_at="2026-11-01T12:00:00+03:00")])
    assert x["findings"]==[]


@pytest.mark.parametrize("category,method", [("cash_receipts","cash"),("drivers","card_terminal")])
def test_future_delivery_event_is_not_current_held_cash_or_fee(category, method):
    value=scan(category,events=[event(method,occurred_at="2099-06-30T12:00:00Z")])
    assert value["findings"]==[] and value["count"] is None


@pytest.mark.parametrize("category,method", [("cash_receipts","cash"),("drivers","card_terminal")])
def test_delivery_at_current_observation_stays_eligible_and_source_is_immutable(category,method):
    now=datetime(2026,12,12,21,0,tzinfo=timezone.utc)
    rows=[event(method,occurred_at="2026-12-13T00:00:00+03:00")]
    before=deepcopy(rows)
    value=prepared_delivery_job_cases(snapshot(),rows,owner_id="owner",category=category,as_of=now)
    assert value["observed_count"]==1 and rows==before
    assert value["financial_posting_performed"] is False
    rows[0]["occurred_at"]="2026-12-13T00:00:00.000001+03:00"
    assert prepared_delivery_job_cases(snapshot(),rows,owner_id="owner",category=category,as_of=now)["findings"]==[]


@pytest.mark.parametrize("clock", [datetime(2026,12,18), "2026-12-18T00:00:00Z"])
def test_delivery_observation_requires_timezone(clock):
    with pytest.raises(ValueError,match="observation"):
        prepared_delivery_job_cases(snapshot(),[],owner_id="owner",category="cash_receipts",as_of=clock)


@pytest.mark.parametrize("occurred_at", [None,"2026-12-12T21:00:00"])
def test_delivery_without_zoned_event_time_does_not_become_false_zero(occurred_at):
    with pytest.raises(ValueError,match="time"):
        scan(events=[event(occurred_at=occurred_at)])


def test_ambiguous_merchant_or_delivery_event_id_fails_closed():
    with pytest.raises(ValueError,match="tenant"):
        scan(events=[event(user_id="someone")])
    with pytest.raises(ValueError,match="duplicated"):
        scan(events=[event(),event()])
    with pytest.raises(ValueError,match="owner"):
        scan(state={**snapshot(),"owner_id":"another"})


def test_nonmatching_payment_method_never_escapes_wrong_category():
    cash=scan(events=[event("card_terminal")])
    assert cash["findings"]==[]
    other=scan("drivers",events=[event("cash")])
    assert other["findings"]==[]


def test_source_inventory_capacity_exceeded_not_silently_completed():
    with pytest.raises(ValueError,match="cursor too large"):
        scan(events=[event(id=f"e-{i}") for i in range(MAX_ROWS+1)])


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
        self.rows=rows;self.calls=[]
    def find(self,q,fields):
        self.calls.append((q,fields))
        return Cursor([{**r,"_id":r.get("_id",f"mongo-{i}")} for i,r in enumerate(self.rows)
                       if r.get("user_id")==q["user_id"]])
    def __getattr__(self,name):
        if name.startswith(("insert","update","delete","replace")):
            raise AssertionError("monitor may not post")
        raise AttributeError(name)


def test_worker_reads_only_scoped_delivery_job_metadata(monkeypatch):
    async def read_view(db, q, projection):
        assert q=={"_id":"owner","owner_id":"owner"}
        return snapshot()
    monkeypatch.setitem(sys.modules,"operational_state_pages",
                        types.SimpleNamespace(read_view=read_view))
    db={EVENTS:Collection([event()])}
    x=asyncio.run(collect_saved_delivery_job_cases(
        db,"owner",category="cash_receipts"))
    assert x["observed_count"]==1
    assert x["financial_posting_performed"] is False
    assert "customer_name" not in FIELDS and "customer_phone" not in FIELDS
    assert db[EVENTS].calls[0][0]["user_id"]=="owner"


def test_native_delivery_order_id_is_a_reference_without_fabricated_order_number():
    row=event();row.pop("order_number")
    result=scan(events=[row])
    assert result["findings"][0]["reference"]=="معرف الطلب salla:123"
    assert result["count"] is None


def test_delivery_reader_reads_cases_beyond_first_source_batch(monkeypatch):
    async def read_view(*args):return snapshot()
    monkeypatch.setitem(sys.modules,"operational_state_pages",types.SimpleNamespace(read_view=read_view))
    db={EVENTS:Collection([event(id=f"delivery-{i}") for i in range(MAX_ROWS+7)])}
    result=asyncio.run(collect_saved_delivery_job_cases(db,"owner",category="cash_receipts"))
    assert result["observed_count"]==MAX_ROWS+7
    assert len({r["source_id"] for r in result["findings"]})==MAX_ROWS+7


@pytest.mark.parametrize("category", ["cash_receipts","drivers"])
@pytest.mark.parametrize("patch", [
    {"started_at":"2099-01-01T00:00:00Z"},
    {"started_at":"invalid"},
    {"started_at":"2026-12-01T00:00:00"},
    {"started_at":None},
    {"_id":"foreign"},
    {"owner_id":"foreign"},
    {"status":"closed"},
])
def test_empty_delivery_cursor_validates_active_period_before_read(monkeypatch,category,patch):
    async def read_view(*args):return {**snapshot(),**patch}
    monkeypatch.setitem(sys.modules,"operational_state_pages",types.SimpleNamespace(read_view=read_view))
    collection=Collection([])
    with pytest.raises(ValueError):
        asyncio.run(collect_saved_delivery_job_cases({EVENTS:collection},"owner",category=category))
    assert collection.calls==[]


@pytest.mark.parametrize("category", ["cash_receipts","drivers"])
def test_empty_delivery_cursor_without_start_cannot_publish_zero(monkeypatch,category):
    state=snapshot();state.pop("started_at")
    async def read_view(*args):return state
    monkeypatch.setitem(sys.modules,"operational_state_pages",types.SimpleNamespace(read_view=read_view))
    collection=Collection([])
    with pytest.raises(ValueError):
        asyncio.run(collect_saved_delivery_job_cases({EVENTS:collection},"owner",category=category))
    assert collection.calls==[]


@pytest.mark.parametrize("category", ["cash_receipts","drivers"])
def test_valid_empty_delivery_cursor_never_certifies_financial_zero(monkeypatch,category):
    async def read_view(*args):return snapshot()
    monkeypatch.setitem(sys.modules,"operational_state_pages",types.SimpleNamespace(read_view=read_view))
    result=asyncio.run(collect_saved_delivery_job_cases({EVENTS:Collection([])},"owner",category=category))
    assert result["observed_count"]==0 and result["coverage"]=="partial"
    assert result["count"] is None and result["financial_posting_performed"] is False
