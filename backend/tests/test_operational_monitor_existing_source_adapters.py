"""Supplier invoice and driver receipt monitor classification, synthetic only."""
from copy import deepcopy

import pytest

from operational_monitor_existing_source_adapters import (
    supplier_invoice_findings, driver_receipt_findings,
)

BASE = {
    "schema": "supplier_invoice_readonly_comparison_v1",
    "owner_id": "owner", "posting_allowed": False,
    "arithmetic_complete": True, "opening_coverage_verified": False,
    "issues": [],
    "rows": [{
        "invoice_id": "inv-1", "invoice_number": "SI-70",
        "reason": "missing_invoice", "difference": "70.00", "currency": "SAR",
        "approved_at": "2026-12-13T01:00:00Z", "issues": [],
    }],
}


def invoice(**changes):
    v = deepcopy(BASE)
    v.update(changes)
    return v


def test_unposted_supplier_candidate_requires_opening_coverage_before_definitive_status():
    r = supplier_invoice_findings(invoice(), owner_id="owner", source_complete=True)
    assert r["category"] == "suppliers"
    assert r["coverage"] == "partial"
    assert r["count"] is None
    assert r["observed_count"] == 1
    assert r["findings"][0]["status"] == "needs_review"
    assert r["findings"][0]["amount"] == "70.00"
    assert r["financial_posting_performed"] is False


def test_supplier_missing_and_partial_effect_with_proven_opening():
    first = supplier_invoice_findings(
        invoice(opening_coverage_verified=True), owner_id="owner", source_complete=True)
    assert first["coverage"] == "complete"
    assert first["findings"][0]["status"] == "not_posted"
    v = invoice(opening_coverage_verified=True)
    v["rows"][0]["reason"] = "partially_counted_invoice"
    second = supplier_invoice_findings(v, owner_id="owner", source_complete=True)
    assert second["findings"][0]["status"] == "partial_posting"


def test_supplier_complete_matching_no_missing():
    v = invoice(opening_coverage_verified=True)
    v["rows"][0]["reason"] = "already_matched"
    r = supplier_invoice_findings(v, owner_id="owner", source_complete=True)
    assert r["count"] == 0
    assert r["findings"] == []


def test_supplier_cross_owner_and_issues_are_not_silent_success():
    with pytest.raises(ValueError, match="scope"):
        supplier_invoice_findings(invoice(owner_id="other"), owner_id="owner", source_complete=True)
    v = invoice(opening_coverage_verified=True)
    v["rows"][0]["issues"] = ["supplier_review_component_conflict"]
    r = supplier_invoice_findings(v, owner_id="owner", source_complete=True)
    assert r["coverage"] == "partial"
    assert r["findings"][0]["status"] == "needs_review"


def review(*, id="rev1", status="pending", method="card_terminal", ref="POS-REF"):
    return {"user_id": "owner", "id": id, "order_number": "123",
            "status": status, "payment_method": method, "receipt_reference": ref}


def driver(rows, *, proof=True, effects=True, ids=None):
    return driver_receipt_findings(rows, owner_id="owner", source_complete=proof,
                                   effects_complete=effects, effect_ids=ids or set())


def test_pending_pos_receipt_is_awaiting_approval_not_missing_ledger_entry():
    r = driver([review()])
    assert r["category"] == "driver_receipts"
    assert r["coverage"] == "complete"
    assert r["count"] == 1
    assert r["findings"][0]["status"] == "awaiting_approval"
    assert r["findings"][0]["reason_code"] == "driver_receipt_approval_pending"
    assert r["financial_posting_performed"] is False


def test_missing_receipt_reference_requires_evidence_not_approval_success():
    r = driver([review(ref="")])
    assert r["findings"][0]["status"] == "needs_review"
    assert r["findings"][0]["reason_code"] == "driver_receipt_reference_missing"


def test_approved_driver_receipt_without_committed_effect_is_only_missing_if_inventory_complete():
    r = driver([review(status="approved")], effects=True)
    assert r["count"] == 1
    assert r["findings"][0]["status"] == "not_posted"
    uncertain = driver([review(status="approved")], effects=False)
    assert uncertain["count"] is None
    assert uncertain["findings"][0]["status"] == "source_unavailable"


def test_approved_and_verified_driver_receipt_does_not_reappear():
    r = driver([review(status="approved")], ids={"rev1"})
    assert r["count"] == 0
    assert r["coverage"] == "complete"
    assert r["findings"] == []


def test_receipts_rejected_or_outside_account_never_as_missing_posted():
    r = driver([review(status="rejected")])
    assert r["count"] == 0
    with pytest.raises(ValueError, match="owner"):
        driver([{**review(), "user_id": "other"}])
    with pytest.raises(ValueError, match="duplicate"):
        driver([review(), review()])


def test_partial_source_scope_is_unknown_even_when_one_pending_receipt_is_visible():
    r = driver([review()], proof=False)
    assert r["coverage"] == "partial"
    assert r["count"] is None
    assert r["observed_count"] == 1
