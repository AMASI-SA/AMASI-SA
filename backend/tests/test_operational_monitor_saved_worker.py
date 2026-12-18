"""Read-only, explicitly gated saved-monitor worker tests."""
import asyncio
from copy import deepcopy

import pytest

import operational_monitor_saved_worker as worker


@pytest.fixture(autouse=True)
def saved_incident_inventory(monkeypatch):
    async def read(_db,_owner):
        return {category:{"category":category,"coverage":"partial","count":None,
            "observed_count":0,"findings":[],"source_reads_performed":True,
            "financial_posting_performed":False} for category in worker.CATEGORIES}
    monkeypatch.setattr(worker,"collect_saved_source_issues",read)


def candidate(category):
    return {
        "category":category, "coverage":"partial", "count":None,
        "observed_count":1, "findings":[{
            "source_id":"source-1", "reference":"123",
            "source_type":"candidate",
            "status":"awaiting_account_source" if category=="refund_sources"
                    else "awaiting_approval" if category=="driver_receipts"
                    else "not_posted",
            "reason_code":"synthetic_unposted",
            "reason_label":"مصدر محفوظ للمراقبة",
        }],
        "source_reads_performed":True,"financial_posting_performed":False,
    }


class Header:
    def __init__(self, value=None):
        self.value=value
        self.queries=[]
    async def find_one(self, query, projection):
        self.queries.append(query)
        if self.value is None:
            return None
        return deepcopy(self.value)


async def run(monkeypatch, db=None, categories=("refund_sources","driver_receipts","suppliers"),
              saved=None):
    db=db or {worker.HEADERS:Header(saved)}
    calls=[]
    async def read_category(_db, _owner, category):
        calls.append(category)
        return candidate(category)
    async def publish(_db, owner, item, *, observed_at, expected_generation):
        assert owner=="owner"
        assert item["coverage"]=="partial" and item["count"] is None
        return {"published":True}
    monkeypatch.setattr(worker, "_read_category", read_category)
    import operational_monitor_partial_candidate_bridge as bridge
    monkeypatch.setattr(bridge, "publish_partial_candidates", publish)
    result=await worker.run_saved_monitor_cycle(
        db, owner_id="owner", bound_owner_id="owner",
        categories=categories, observed_at="2026-12-13T02:00:00Z",
    )
    return result,calls,db


def test_disabled_without_feature_flag_does_not_read_or_write(monkeypatch):
    monkeypatch.delenv(worker.ENABLED, raising=False)
    result,calls,db=asyncio.run(run(monkeypatch))
    assert result["enabled"] is False
    assert result["categories"] == []
    assert calls == [] and db[worker.HEADERS].queries == []


def test_owner_binding_rejected_before_any_scan(monkeypatch):
    monkeypatch.setenv(worker.ENABLED,"true")
    with pytest.raises(ValueError, match="binding"):
        asyncio.run(worker.run_saved_monitor_cycle(
            {},owner_id="owner",bound_owner_id="another-owner",
        ))
    with pytest.raises(ValueError, match="category"):
        asyncio.run(worker.run_saved_monitor_cycle(
            {},owner_id="owner",bound_owner_id="owner",categories=["unregistered_financial_category"],
        ))


def test_three_categories_publish_only_partial_saved_findings(monkeypatch):
    monkeypatch.setenv(worker.ENABLED,"true")
    result,calls,db=asyncio.run(run(monkeypatch))
    assert result["enabled"] is True
    assert calls == ["refund_sources","driver_receipts","suppliers"]
    assert all(r["status"] == "published_partial" for r in result["categories"])
    assert all(r["certified_count"] is None for r in result["categories"])
    assert result["financial_posting_performed"] is False
    assert all(q["owner_id"]=="owner" for q in db[worker.HEADERS].queries)


def test_verified_complete_header_cannot_be_overwritten_by_weaker_cached_scan(monkeypatch):
    monkeypatch.setenv(worker.ENABLED,"true")
    saved={"coverage":"complete","generation":"a"*64,
           "scanned_at":"2026-12-13T01:00:00Z"}
    result,calls,db=asyncio.run(run(
        monkeypatch,categories=("suppliers",), saved=saved))
    assert calls==["suppliers"]
    assert result["categories"][0]["status"]=="verified_generation_preserved"


def test_newer_scan_never_replaced_by_older_observation(monkeypatch):
    monkeypatch.setenv(worker.ENABLED,"true")
    saved={"coverage":"partial","generation":"b"*64,
           "scanned_at":"2026-12-13T03:00:00Z"}
    result,_,_=asyncio.run(run(
        monkeypatch,categories=("driver_receipts",), saved=saved))
    assert result["categories"][0]["status"]=="newer_generation_preserved"


def test_failed_source_isolation_does_not_drop_other_categories(monkeypatch):
    monkeypatch.setenv(worker.ENABLED,"true")
    calls=[]
    async def source(db, owner, category):
        calls.append(category)
        if category == "refund_sources":
            raise ValueError("PRIVATE CUSTOMER 0559999999")
        return candidate(category)
    async def publish(db, owner, result, *, observed_at, expected_generation):
        return {"published":True}
    monkeypatch.setattr(worker,"_read_category",source)
    import operational_monitor_partial_candidate_bridge as bridge
    monkeypatch.setattr(bridge,"publish_partial_candidates",publish)
    db={worker.HEADERS:Header()}
    result=asyncio.run(worker.run_saved_monitor_cycle(
        db,owner_id="owner",bound_owner_id="owner",
        categories=("refund_sources","driver_receipts"),
        observed_at="2026-12-13T02:00:00Z",
    ))
    assert calls==["refund_sources","driver_receipts"]
    assert result["categories"][0]["status"]=="source_unavailable"
    assert result["categories"][1]["status"]=="published_partial"
    assert "PRIVATE CUSTOMER" not in repr(result)
    assert "0559999999" not in repr(result)


def test_invalid_prior_header_timestamp_preserves_old_generation(monkeypatch):
    monkeypatch.setenv(worker.ENABLED,"true")
    saved={"coverage":"partial","generation":"b"*64,
           "scanned_at":"invalid"}
    result,_,_=asyncio.run(run(monkeypatch,saved=saved,
                                categories=("suppliers",)))
    assert result["categories"][0]["status"]=="source_unavailable"
    assert result["categories"][0]["certified_count"] is None


def test_saved_incident_source_outage_preserves_previous_queue_and_suppresses_private_error(monkeypatch):
    monkeypatch.setenv(worker.ENABLED,"true")
    async def unavailable(*args):raise RuntimeError("PRIVATE SOURCE DETAILS")
    monkeypatch.setattr(worker,"collect_saved_source_issues",unavailable)
    result,calls,db=asyncio.run(run(monkeypatch,saved={"coverage":"partial","generation":"a"*64}))
    assert not calls
    assert all(r["status"]=="source_unavailable" for r in result["categories"])
    assert "PRIVATE" not in repr(result)
    assert db[worker.HEADERS].value["generation"]=="a"*64


def test_saved_shipping_candidates_are_the_fourth_independent_partial_source(monkeypatch):
    monkeypatch.setenv(worker.ENABLED,"true")
    result,calls,_=asyncio.run(run(
        monkeypatch,categories=("shipping",)))
    assert calls==["shipping"]
    assert result["categories"][0]["category"]=="shipping"
    assert result["categories"][0]["status"]=="published_partial"
    assert result["categories"][0]["certified_count"] is None
    assert result["financial_posting_performed"] is False


def test_existing_salla_payment_review_is_fifth_partial_source(monkeypatch):
    monkeypatch.setenv(worker.ENABLED, "true")
    result,calls,_=asyncio.run(run(
        monkeypatch,categories=("order_payments",)))
    assert calls == ["order_payments"]
    assert result["categories"][0]["category"] == "order_payments"
    assert result["categories"][0]["status"] == "published_partial"
    assert result["categories"][0]["certified_count"] is None
    assert result["financial_posting_performed"] is False


def test_signed_salla_inbox_review_is_sixth_partial_monitor_source(monkeypatch):
    monkeypatch.setenv(worker.ENABLED,"true")
    result,calls,_=asyncio.run(run(monkeypatch,categories=("orders",)))
    assert calls==["orders"]
    assert result["categories"][0]["category"]=="orders"
    assert result["categories"][0]["status"]=="published_partial"
    assert result["categories"][0]["certified_count"] is None
    assert result["financial_posting_performed"] is False


def test_cash_receipts_and_drivers_are_new_independent_review_only_candidates(monkeypatch):
    monkeypatch.setenv(worker.ENABLED,"true")
    result,calls,_=asyncio.run(run(
        monkeypatch,categories=("cash_receipts","drivers")))
    assert calls==["cash_receipts","drivers"]
    assert len(result["categories"])==2
    assert all(c["status"]=="published_partial" and c["certified_count"] is None
               for c in result["categories"])
    assert result["financial_posting_performed"] is False


def test_provider_statement_review_joins_ninth_partial_source_without_bank_writes(monkeypatch):
    monkeypatch.setenv(worker.ENABLED, "true")
    result, calls, _ = asyncio.run(run(
        monkeypatch, categories=("settlements",)))
    assert calls == ["settlements"]
    assert result["categories"][0]["status"] == "published_partial"
    assert result["categories"][0]["certified_count"] is None
    assert result["financial_posting_performed"] is False


def test_item_returns_and_return_shipping_preserve_distinct_review_only_categories(monkeypatch):
    monkeypatch.setenv(worker.ENABLED,"true")
    result,calls,_=asyncio.run(run(monkeypatch,categories=("returns","return_shipping")))
    assert calls==["returns","return_shipping"]
    assert [r["category"] for r in result["categories"]]==["returns","return_shipping"]
    assert all(row["certified_count"] is None for row in result["categories"])
    assert result["financial_posting_performed"] is False


def test_bank_transfer_category_remains_review_only_with_uncertified_total(monkeypatch):
    monkeypatch.setenv(worker.ENABLED,"true")
    result,calls,_=asyncio.run(run(
        monkeypatch,categories=("bank_transfers",)))
    assert calls==["bank_transfers"]
    assert result["categories"][0]["category"]=="bank_transfers"
    assert result["categories"][0]["status"]=="published_partial"
    assert result["categories"][0]["certified_count"] is None
    assert result["financial_posting_performed"] is False
