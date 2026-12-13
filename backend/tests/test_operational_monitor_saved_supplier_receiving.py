"""Synthetic supplier receiving monitoring over the existing read-only comparator."""
import asyncio
from copy import deepcopy

import pytest

from operational_monitor_saved_supplier_receiving import (
    prepared_receiving_candidates, collect_saved_receiving_candidates,
)

BASE = {
    "schema": "receiving_component_coverage_v1",
    "read_only": True, "posting_allowed": False,
    "snapshot_consistent": True, "state_revision": 15,
    "started_at": "2026-12-01T00:00:00+03:00",
    "saved_balance_as_of": "2026-12-13T02:00:00+03:00",
    "invoice_count": 1, "after_snapshot_count": 0,
    "rows": [{
        "invoice_id": "SI-1", "invoice_number": "SI-20261213",
        "approved_at": "2026-12-13T01:00:00+03:00",
        "supplier_id": "s-1",
        "invoice_gross_sar": "70.00", "matched_components": 0,
        "component_count": 1, "extra_saved_count": 0, "source_issue": None,
        "differences": [{
            "piece_id": "item-1", "component": "product",
            "status": "missing", "source_amount_sar": "70.00",
        }],
    }],
}


def preview():
    return deepcopy(BASE)


def scan(value=None):
    return prepared_receiving_candidates(value or preview(), owner_id="owner")


def test_approved_invoice_with_missing_exact_receipt_effect_is_listed_without_posting():
    result=scan()
    assert result["category"]=="suppliers"
    assert result["coverage"]=="partial" and result["count"] is None
    assert result["observed_count"] == 1
    row=result["findings"][0]
    assert row["status"]=="not_posted"
    assert row["source_id"] == "receipt:SI-1:item-1:product"
    assert row["amount"]=="70.00"
    assert row["reference"]=="SI-20261213"
    assert result["financial_posting_performed"] is False


def test_exact_posted_component_is_excluded_without_certifying_global_zero():
    input_=preview()
    input_["rows"][0].update(
        matched_components=1, differences=[],
    )
    result=scan(input_)
    assert result["findings"] == []
    assert result["coverage"]=="partial"
    assert result["count"] is None
    assert result["observed_count"] == 0


def test_conflicting_saved_fact_is_review_not_an_extra_posting_instruction():
    input_=preview()
    input_["rows"][0]["differences"][0]["status"]="conflicting_evidence"
    result=scan(input_)
    assert result["findings"][0]["status"] == "needs_review"
    assert result["findings"][0]["reason_code"] == "supplier_receipt_component_evidence_conflict"


def test_source_invalid_has_no_fake_zero_or_accounting_amount():
    input_=preview()
    input_["rows"][0].update(source_issue="supplier_review_invoice_source_invalid",
                              matched_components=0, component_count=None,
                              differences=[])
    result=scan(input_)
    assert result["findings"][0]["status"] == "needs_review"
    assert "amount" not in result["findings"][0]
    assert result["count"] is None


def test_partial_invoice_multiple_components_and_unknown_extra_saved_are_distinct():
    input_=preview()
    input_["rows"][0]["component_count"]=2
    input_["rows"][0]["extra_saved_count"]=1
    input_["rows"][0]["differences"].append({
        "piece_id":"item-2", "component":"service:printing", "status":"fact_only",
        "source_amount_sar":"15.00",
    })
    result=scan(input_)
    assert result["observed_count"] == 3
    assert len({x["source_id"] for x in result["findings"]})==3
    assert any(x["status"]=="needs_review" for x in result["findings"])
    assert any(x["status"]=="not_posted" for x in result["findings"])


def test_after_snapshot_approval_remains_partial_not_an_eligible_current_gap():
    input_=preview()
    input_["after_snapshot_count"]=3
    result=scan(input_)
    assert result["after_snapshot_count"]==3
    assert result["count"] is None


@pytest.mark.parametrize("change",[
    {"snapshot_consistent": False}, {"posting_allowed": True},
    {"schema": "other"}, {"invoice_count": 2}, {"state_revision": None},
    {"after_snapshot_count": -1},
])
def test_unverified_source_manifest_never_published_as_a_complete_scan(change):
    input_=preview()
    input_.update(change)
    with pytest.raises(ValueError, match="scope or evidence"):
        scan(input_)


def test_duplicate_invoice_or_component_ids_fail_closed():
    input_=preview()
    input_["rows"].append(deepcopy(input_["rows"][0]))
    input_["invoice_count"]=2
    with pytest.raises(ValueError, match="ambiguous"):
        scan(input_)
    input_=preview()
    input_["rows"][0]["component_count"]=2
    input_["rows"][0]["differences"].append(
        deepcopy(input_["rows"][0]["differences"][0]))
    with pytest.raises(ValueError, match="duplicate"):
        scan(input_)


def test_existing_owner_scoped_preview_used_only_from_independent_worker(monkeypatch):
    async def fake_reader(db, owner, *, receiving_only=False):
        assert owner == "owner" and receiving_only is True
        return preview()
    import sys
    import types
    # Keep the focused monitor suite independent of FastAPI and real Mongo:
    # an authenticated worker alone imports the existing source reader.
    monkeypatch.setitem(sys.modules, "operational_supplier_invoice_preview",
                        types.SimpleNamespace(supplier_invoice_preview=fake_reader))
    result=asyncio.run(collect_saved_receiving_candidates(
        object(), "owner",
    ))
    assert result["source_reads_performed"] is True
    assert result["financial_posting_performed"] is False
    assert result["count"] is None


def test_zero_value_missing_component_never_claims_a_missing_money_entry():
    input_=preview()
    input_["rows"][0]["differences"][0]["source_amount_sar"]="0.00"
    result=scan(input_)
    assert result["findings"][0]["status"] == "needs_review"
    assert result["count"] is None
