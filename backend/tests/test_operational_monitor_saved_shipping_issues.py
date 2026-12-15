"""Candidate shipping monitor maps known saved exceptions, not inferred fees."""
import asyncio
import sys
import types

import pytest

from operational_monitor_saved_shipping_issues import (
    MAX_ISSUES, shipping_issue, prepared_saved_shipping_issues,
    collect_saved_shipping_issue_candidates,
)


def state(issues=None):
    return {
        "_id":"owner", "owner_id":"owner", "status":"active",
        "started_at":"2026-12-01T00:00:00+03:00",
        "engine":{"as_of":"2026-12-13T03:00:00+03:00",
                  "issues":[] if issues is None else issues},
    }


def error(code="shipping_identity_or_rate_incomplete", *, source="shipping:123"):
    return {
        "code":code, "source_id":source, "order_number":"123",
        "message":"DO-NOT-LEAK PRIVATE CUSTOMER", "customer_phone":"0559876543",
    }


def scan(issues=None, *, snapshot=None):
    return prepared_saved_shipping_issues(
        state(issues) if snapshot is None else snapshot, owner_id="owner")


def test_saved_shipping_issue_is_visible_as_review_not_missing_financial_posting():
    value=scan([error()])
    assert value["coverage"]=="partial" and value["count"] is None
    assert value["category"]=="shipping"
    assert value["observed_count"]==1
    row=value["findings"][0]
    assert row["status"]=="needs_review"
    assert row["reference"]=="123"
    assert row["reason_code"]=="shipping_identity_or_rate_incomplete"
    assert value["financial_posting_performed"] is False


def test_no_shipping_issues_does_not_certify_shipping_fully_booked():
    value=scan([])
    assert value["observed_count"]==0
    assert value["count"] is None
    assert value["coverage"]=="partial"


def test_nonshipping_source_and_global_capacity_incidents_are_not_hidden_here():
    value=scan([
        error("supplier_invoice_source_invalid"),
        error("operational_capacity_requires_archive"),
        error("operational_refresh_failed"),
    ])
    assert value["findings"]==[]
    assert value["coverage"]=="partial"


def test_shipment_delivery_sources_are_supported_without_order_pii():
    value=scan([
        error("operational_delivery_timestamp_missing"),
        error("courier_payment_review_required",source="courier:111"),
        {"code":"worker_issue", "source_id":"shipping:222", "component":"shipping_fee"},
    ])
    assert value["observed_count"]==3
    assert "DO-NOT-LEAK" not in repr(value)
    assert "0559876543" not in repr(value)


def test_duplicate_same_issue_is_deduplicated_and_orphan_id_not_guessed():
    value=scan([error(),error(),error(source="")])
    assert value["observed_count"]==1
    assert value["count"] is None


@pytest.mark.parametrize("invalid",[
    {"status":"draft"},
    {"owner_id":"other"},
    {"_id":"other"},
    {"engine":{"as_of":None,"issues":[]}},
    {"engine":{"as_of":"2026-12-13T03:00:00+03:00","issues":"invalid"}},
])
def test_untrusted_saved_snapshot_never_pretends_source_coverage(invalid):
    obj=state()
    obj.update(invalid)
    with pytest.raises(ValueError):
        scan(snapshot=obj)


def test_out_of_range_issue_count_and_colliding_identity_cannot_be_silently_truncated():
    with pytest.raises(ValueError,match="bounded"):
        scan([error() for _ in range(MAX_ISSUES+1)])
    with pytest.raises(ValueError,match="too long"):
        scan([error(code="shipping_" + "x"*71,source="shipping:" + "y"*117)])


def test_worker_only_saved_source_read_is_owner_scoped(monkeypatch):
    async def read_view(db,query,projection):
        assert query=={"_id":"owner","owner_id":"owner"}
        assert "engine.issues" in projection
        return state([error()])
    monkeypatch.setitem(sys.modules,"operational_state_pages",
                        types.SimpleNamespace(read_view=read_view))
    result=asyncio.run(collect_saved_shipping_issue_candidates(object(),"owner"))
    assert result["source_reads_performed"] is True
    assert result["financial_posting_performed"] is False
    assert result["observed_count"]==1
