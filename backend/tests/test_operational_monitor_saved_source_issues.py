"""Existing incidents stay visible in Monitoring with honest source status."""
from copy import deepcopy
import pytest
from operational_monitor_saved_source_issues import prepared_saved_source_issues, issue_category, HOLD_LABELS
from operational_monitor_saved_order_inbox import prepared_saved_order_inbox


def snapshot(issues):
    return {"_id":"owner","owner_id":"owner","status":"active",
            "engine":{"as_of":"2026-12-18T00:00:00+00:00","issues":issues}}


@pytest.mark.parametrize("code,category",[
    ("canonical_salla_source_missing","orders"),("mz2_product_cost_incomplete","inventory"),
    ("supplier_receipt_order_evidence_incomplete","suppliers"),
    ("provider_capture_original_basis_required","order_payments"),
    ("provider_fee_policy_incomplete_or_ambiguous","gateway_fees"),
    ("provider_statement_overlap_ambiguous","settlements"),
    ("provider_refund_execution_evidence_required","refund_sources"),
    ("employee_salary_contract_incomplete","payroll"),
    ("ad_daily_source_incomplete","advertising"),("ad_fx_snapshot_incomplete","fx"),
    ("unrecognized_saved_incident","other"),
])
def test_every_saved_incident_has_a_separate_monitor_destination(code,category):
    issue={"code":code,"source_id":"source:1","order_number":"12345",
           "customer_name":"DO-NOT-LEAK","message":"PRIVATE"}
    before=deepcopy(issue)
    result=prepared_saved_source_issues(snapshot([issue]),owner_id="owner")
    assert result[category]["observed_count"]==1
    assert sum(r["observed_count"] for r in result.values())==1
    row=result[category]["findings"][0]
    assert row["reference"]=="12345" and row["reason_code"]==code
    assert row["status"]=="needs_review"
    assert result[category]["count"] is None and result[category]["financial_posting_performed"] is False
    assert "DO-NOT-LEAK" not in repr(result) and "PRIVATE" not in repr(result)
    assert issue==before


def test_identified_shipping_uses_existing_reader_but_anonymous_incident_is_not_lost():
    issues=[{"code":"shipping_identity_or_rate_incomplete","source_id":"s:1"},
            {"code":"shipping_identity_or_rate_incomplete"}]
    result=prepared_saved_source_issues(snapshot(issues),owner_id="owner")
    assert result["shipping"]["observed_count"]==1
    assert result["shipping"]["findings"][0]["status"]=="source_unavailable"


def test_no_source_or_ledger_completeness_is_inferred_from_empty_incidents():
    result=prepared_saved_source_issues(snapshot([]),owner_id="owner")
    assert len(result)==25
    assert all(r["coverage"]=="partial" and r["count"] is None for r in result.values())


@pytest.mark.parametrize("bad",[
    {"owner_id":"foreign"},{"status":"draft"},{"engine":{"as_of":"2026-12-18T00:00:00","issues":[]}},
    {"engine":{"as_of":"2026-12-18T00:00:00Z","issues":[{"code":"PRIVATE PHONE"}]}},
])
def test_invalid_or_foreign_inventory_cannot_replace_saved_cases(bad):
    with pytest.raises(ValueError):prepared_saved_source_issues({**snapshot([]),**bad},owner_id="owner")


@pytest.mark.parametrize("reason",list(HOLD_LABELS))
def test_inbox_explains_specific_known_hold_without_disclosing_raw_provider_error(reason):
    from datetime import datetime,timezone
    state={**snapshot([]),"started_at":"2026-12-01T00:00:00+00:00"}
    event={"_id":"a"*64,"user_id":"owner","merchant_id":"store","order_number":"12345",
           "created_at":datetime(2026,12,17,tzinfo=timezone.utc),"event":{"event":"order.payment.updated"},
           "state":"pending","operational_prospective_hold":{"reason":reason,"error":"PRIVATE"}}
    result=prepared_saved_order_inbox(state,[event],owner_id="owner")
    assert result["findings"][0]["reason_code"]==reason
    assert result["findings"][0]["reason_label"]==HOLD_LABELS[reason]
    assert "PRIVATE" not in repr(result)
