"""Pure bridge verifies cached observations cannot certify missing money totals."""
import pytest
from operational_monitor_partial_candidate_bridge import candidate_proof


def candidate(category="refund_sources", **patch):
    row={
        "source_id":"salla:123","reference":"123","status":"awaiting_account_source",
        "reason_code":"refund_payout_account_missing",
        "reason_label":"حساب الصرف غير محدد","amount":"80.00","currency":"SAR",
        "source_type":"salla_customer_refund",
    }
    output={
        "category":category,"coverage":"partial","count":None,
        "observed_count":1,"findings":[row],
        "source_reads_performed":True,
        "financial_posting_performed":False,
        "provenance":"saved_salla_refund_hints_not_original_source",
    }
    output.update(patch)
    return output


def test_partial_refund_bridges_to_monitor_without_claiming_full_accounting_coverage():
    proof,rows=candidate_proof(
        "owner",candidate(),observed_at="2026-12-13T03:00:00+03:00")
    assert proof["category"]=="refund_sources"
    assert proof["source_complete"] is False
    assert proof["effects_complete"] is False
    assert proof["source_available"] is True
    assert proof["observed_at"]=="2026-12-13T00:00:00+00:00"
    assert len(proof["source_digest"])==64
    assert rows[0]["status"]=="awaiting_account_source"
    assert rows[0]["owner_id"]=="owner"


def test_driver_receipt_candidate_keeps_awaiting_approval_without_posting():
    x=candidate("driver_receipts")
    x["findings"][0].update(status="awaiting_approval",
        reason_code="driver_receipt_approval_pending")
    proof,rows=candidate_proof(
        "owner",x,observed_at="2026-12-13T00:00:00Z")
    assert proof["category"]=="driver_receipts"
    assert rows[0]["status"]=="awaiting_approval"
    assert proof["effects_complete"] is False


@pytest.mark.parametrize("change",[
    {"coverage":"complete","count":1},
    {"count":0},
    {"source_reads_performed":False},
    {"financial_posting_performed":True},
    {"observed_count":2},
    {"findings":None},
])
def test_bridge_rejects_fake_complete_or_mismatched_saved_source_proof(change):
    with pytest.raises(ValueError):
        candidate_proof("owner",candidate(**change),
            observed_at="2026-12-13T00:00:00Z")


def test_bridge_refuses_unzoned_time_unknown_category_and_missing_owner():
    with pytest.raises(ValueError):
        candidate_proof("owner",candidate(),
            observed_at="2026-12-13T00:00:00")
    with pytest.raises(ValueError):
        candidate_proof("owner",candidate(category="not_a_monitor_category"),
            observed_at="2026-12-13T00:00:00Z")
    with pytest.raises(ValueError):
        candidate_proof("",candidate(),
            observed_at="2026-12-13T00:00:00Z")


def test_repeated_identical_cached_refund_facts_keep_deterministic_generation():
    one=candidate_proof("owner",candidate(),observed_at="2026-12-13T00:00:00Z")[0]
    two=candidate_proof("owner",candidate(),observed_at="2026-12-13T01:00:00Z")[0]
    assert one["source_digest"]==two["source_digest"]
    assert one["effects_digest"]==two["effects_digest"]
    assert one["observed_at"]!=two["observed_at"]


def test_unknown_customer_fields_are_excluded_before_staging_and_digest():
    source=candidate()
    source["findings"][0].update(customer_phone="0551234567",
        customer_name="PRIVATE CUSTOMER", receipt_image_url="SECRET-URL")
    proof, rows=candidate_proof("owner",source,observed_at="2026-12-13T00:00:00Z")
    assert "PRIVATE CUSTOMER" not in repr(rows)
    assert "0551234567" not in repr(rows)
    assert "SECRET-URL" not in repr(rows)
    safe=candidate()
    other=candidate_proof("owner",safe,observed_at="2026-12-13T00:00:00Z")[0]
    assert proof["source_digest"]==other["source_digest"]


def test_supplier_receiving_candidates_remain_partial_not_a_global_zero():
    findings=[{
        "reference":"SI-20261213", "source_id":"receipt:SI-1:item-1:product",
        "source_type":"approved_supplier_receiving_invoice",
        "status":"not_posted", "reason_code":"supplier_receipt_component_missing",
        "reason_label":"مكون استلام معتمد لم يسجل","amount":"70.00","currency":"SAR",
    }]
    supplier={
        "category":"suppliers", "coverage":"partial", "count":None,
        "observed_count":1, "findings":findings,
        "source_reads_performed":True, "financial_posting_performed":False,
        "provenance":"verified_saved_receiving_comparison_not_live_source_completeness",
    }
    proof,rows=candidate_proof(
        "owner",supplier,observed_at="2026-12-13T01:30:00+03:00")
    assert proof["category"]=="suppliers"
    assert proof["source_complete"] is False
    assert proof["effects_complete"] is False
    assert rows[0]["source_id"]=="receipt:SI-1:item-1:product"


def test_saved_shipping_source_issues_never_certify_missing_carrier_fees():
    from operational_monitor_partial_candidate_bridge import candidate_proof
    sample={
        "category":"shipping", "coverage":"partial", "count":None,
        "observed_count":1, "findings":[{
            "source_id":"shipping_issue:order-1:shipping_identity_or_rate_incomplete",
            "reference":"1001", "source_type":"saved_shipping_source_exception",
            "status":"needs_review",
            "reason_code":"shipping_identity_or_rate_incomplete",
            "reason_label":"شحنة تحتاج مطابقة",
        }],
        "source_reads_performed":True, "financial_posting_performed":False,
        "provenance":"saved_shipping_issues_not_complete_source_inventory",
    }
    proof,rows=candidate_proof(
        "owner",sample,observed_at="2026-12-13T02:00:00+00:00")
    assert proof["category"]=="shipping"
    assert proof["source_complete"] is False
    assert proof["effects_complete"] is False
    assert rows[0]["status"]=="needs_review"


def test_unverified_electronic_payment_inbox_stays_partial_never_paid_or_posted():
    candidate={
        "category":"order_payments", "coverage":"partial", "count":None,
        "observed_count":1, "findings":[{
            "source_id":"a"*64, "reference":"salla:123",
            "source_type":"existing_salla_payment_evidence_review",
            "status":"needs_review",
            "reason_code":"payment_capture_evidence_pending",
            "reason_label":"دليل الدفع يحتاج مراجعة",
        }],
        "source_reads_performed":True, "financial_posting_performed":False,
        "provenance":"existing_salla_electronic_payment_review_not_paid_inventory",
    }
    proof, rows=candidate_proof(
        "owner", candidate, observed_at="2026-12-13T00:00:00+00:00")
    assert proof["category"]=="order_payments"
    assert proof["source_complete"] is False
    assert proof["effects_complete"] is False
    assert rows[0]["status"]=="needs_review"
    assert "amount" not in rows[0]


def test_signed_salla_order_hold_never_proves_due_sales_invoice():
    result = {
        "category": "orders", "coverage": "partial", "count": None,
        "observed_count": 1, "findings": [{
            "source_id": "a"*64, "reference": "order-77",
            "source_type": "signed_salla_order_inbox",
            "status": "needs_review",
            "reason_code": "pending_order_financial_source_hold",
            "reason_label": "حدث دفع موقّع يحتاج مراجعة",
        }],
        "source_reads_performed": True,
        "financial_posting_performed": False,
        "provenance": "saved_signed_order_event_inbox_without_complete_paid_inventory",
    }
    proof, items = candidate_proof(
        "owner", result, observed_at="2026-12-13T04:00:00+03:00")
    assert proof["category"] == "orders"
    assert proof["source_complete"] is False
    assert proof["effects_complete"] is False
    assert items[0]["status"] == "needs_review"
    assert "amount" not in items[0]


def test_cash_and_driver_held_jobs_are_review_only_and_partial():
    for category in ("cash_receipts","drivers"):
        data={
            "category":category,"coverage":"partial","count":None,
            "observed_count":1,"findings":[{
                "source_id":"delivery-event-1","reference":"123",
                "source_type":"saved_cash_delivery_job" if category=="cash_receipts" else "saved_noncash_driver_job",
                "status":"needs_review",
                "reason_code":"driver_delivery_post_held_for_review",
                "reason_label":"حركة توصيل تتطلب مراجعة",
            }],
            "source_reads_performed":True,"financial_posting_performed":False,
        }
        proof,rows=candidate_proof("owner",data,observed_at="2026-12-13T03:00:00Z")
        assert proof["category"]==category
        assert proof["source_complete"] is False
        assert proof["effects_complete"] is False
        assert rows[0]["status"]=="needs_review"


def test_provider_statement_review_candidate_keeps_undocumented_money_unposted():
    statement = {
        "category":"settlements","coverage":"partial","count":None,
        "observed_count":1,"findings":[{
            "source_id":"a"*64,"reference":"a"*16,
            "source_type":"saved_provider_statement_tamara",
            "status":"needs_review","reason_code":"provider_statement_unresolved_rows",
            "reason_label":"كشف منصة فيه عمليات غير مطابقة",
        }],
        "source_reads_performed":True,"financial_posting_performed":False,
        "provenance":"saved_provider_statement_metadata_not_full_provider_inventory",
    }
    proof, rows = candidate_proof(
        "owner", statement, observed_at="2026-12-13T03:00:00+03:00")
    assert proof["category"]=="settlements"
    assert proof["source_complete"] is False
    assert proof["effects_complete"] is False
    assert "amount" not in rows[0]


def test_item_returns_and_shipping_candidates_do_not_certify_refund_or_carrier_liability():
    for category in ("returns","return_shipping"):
        row={
            "source_id":"case-1","case_id":"case-1","reference":"123",
            "source_type":"saved_item_return",
            "status":"awaiting_execution",
            "reason_code":"item_return_pending_execution",
            "reason_label":"مرتجع قيد الإجراء",
        }
        source={"category":category,"coverage":"partial","count":None,
                "observed_count":1,"findings":[row],
                "source_reads_performed":True,
                "financial_posting_performed":False}
        proof, data=candidate_proof(
            "owner",source,observed_at="2026-12-13T04:00:00+03:00")
        assert proof["category"]==category
        assert proof["source_complete"] is False
        assert proof["effects_complete"] is False
        assert data[0]["status"]=="awaiting_execution"


def test_sealed_courier_bank_receipt_stays_review_not_certified_financial_transfer():
    source={
        "category":"bank_transfers","coverage":"partial","count":None,
        "observed_count":1,"findings":[{
            "source_id":"operational-bank-movement:"+"a"*64,
            "reference":"كشف بنكي 2026-12-12",
            "source_type":"saved_courier_bank_statement_incoming",
            "status":"needs_review",
            "reason_code":"incoming_bank_receipt_unclassified",
            "reason_label":"حركة واردة غير مصنفة",
            "business_date":"2026-12-12","amount":"100.00","currency":"SAR",
        }],
        "source_reads_performed":True,"financial_posting_performed":False,
        "provenance":"saved_operational_courier_bank_statement_unclassified_only",
    }
    proof,rows=candidate_proof(
        "owner",source,observed_at="2026-12-13T17:00:00Z")
    assert proof["category"]=="bank_transfers"
    assert proof["source_complete"] is False
    assert proof["effects_complete"] is False
    assert rows[0]["status"]=="needs_review"
    assert rows[0]["amount"]=="100.00"
    assert "reference" in rows[0]
