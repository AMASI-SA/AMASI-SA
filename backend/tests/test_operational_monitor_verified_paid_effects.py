"""Exact original dated provider capture versus committed Mezan accounting effect."""
from copy import deepcopy

import pytest

from operational_monitor_verified_paid_effects import classify_verified_native_capture

OWNER="owner"
OID="123"
NUMBER="451"
CREATED="2026-12-10T08:00:00+03:00"
CAPTURED="2026-12-10T10:00:00+03:00"
AS_OF="2026-12-13T11:00:00+03:00"
REF="CAPTURE-1"


def original():
    return {
        "id":OID,"reference_id":NUMBER,"order_number":NUMBER,
        "created_at":CREATED,"status":{"slug":"under_review"},
        "payment_method":"tamara",
        "amounts":{"total":{"amount":"300.00","currency":"SAR"}},
        "payment":{"method":"tamara","status":"paid",
                   "paid_amount":{"amount":"300.00","currency":"SAR"},
                   "reference":REF,"paid_at":CAPTURED},
        "payment_methods":[{
            "payment_method":"tamara","amount":"300.00",
            "currency":"SAR","transaction_reference":REF,
        }],
        "customer_name":"PRIVATE CUSTOMER","customer_phone":"0599999999",
    }


def transaction():
    return {
        "id":"transaction-1","references":{"order_id":OID,"transaction":REF},
        "payment_method":{"slug":"tamara"},"status":{"slug":"paid"},
        "total":{"amount":"300.00","currency":"SAR"},
        "paid_at":CAPTURED,
        "card_number":"SECRET-DO-NOT-LEAK",
    }


def saved():
    return {
        "owner_id":OWNER,"status":"active",
        "started_at":"2026-12-01T00:00:00+03:00",
        "engine":{"as_of":"2026-12-13T10:00:00+03:00",
                  "facts":{},"obligations":{},"provider_reports":{}},
        "movements":[],"customer_collections":[],
        "customer_returns":[],"customer_exchanges":[],
        "customer_name":"PRIVATE CUSTOMER",
    }


def fact(**patch):
    row={"order_id":OID,"provider":"tamara","amount":"300.00"}
    row.update(patch)
    return row


def obligation(**patch):
    row={
        "id":"provider:"+OID,"kind":"provider","party_type":"provider",
        "party_id":"tamara","currency":"SAR","direction":"receivable",
        "confirmed":"300.00",
    }
    row.update(patch)
    return row


def classify(raw=None, native=None, state=None, **overrides):
    params={
        "owner_id":OWNER,"order_id":OID,"order_number":NUMBER,
        "native_order":original() if raw is None else raw,
        "native_transactions":[transaction()] if native is None else native,
        "recorded_state":saved() if state is None else state,
        "observed_at":AS_OF,
        "owner_source_verified":True,
        "native_transactions_complete":True,
        "finance_snapshot_verified":True,
        "committed_effects_complete":True,
        "alternative_paths_complete":True,
        "existing_writer_eligibility_verified":True,
    }
    params.update(overrides)
    return classify_verified_native_capture(**params)


def one(result):
    assert result["category"]=="order_payments"
    assert result["coverage"]=="partial"
    assert result["count"] is None
    assert result["source_full_inventory_verified"] is False
    assert result["financial_posting_performed"] is False
    assert result["observed_count"]==1
    assert "PRIVATE CUSTOMER" not in repr(result)
    assert "SECRET-DO-NOT-LEAK" not in repr(result)
    return result["findings"][0]


def test_original_dated_native_capture_and_independent_complete_missing_effect_is_not_posted():
    row=one(classify())
    assert row["status"]=="not_posted"
    assert row["reason_code"]=="verified_native_provider_capture_effect_missing"
    assert row["expected_effect"]=="capture:"+REF
    assert row["amount"]=="300.00"
    assert row["reference"]==NUMBER
    assert row["currency"]=="SAR"


def test_exact_posted_capture_and_matching_provider_obligation_is_not_a_missing_entry():
    state=saved()
    state["engine"]["facts"]["capture:"+REF]=fact()
    state["engine"]["obligations"]["provider:"+OID]=obligation()
    value=classify(state=state)
    assert value["findings"]==[]
    assert value["observed_count"]==0
    assert value["coverage"]=="partial" and value["count"] is None


def test_only_one_of_two_verified_committed_components_is_partial_posting():
    state=saved()
    state["engine"]["facts"]["capture:"+REF]=fact()
    result=one(classify(state=state))
    assert result["status"]=="partial_posting"
    assert result["expected_effect"]=="provider:"+OID
    state=saved()
    state["engine"]["obligations"]["provider:"+OID]=obligation()
    result=one(classify(state=state))
    assert result["status"]=="partial_posting"


def test_signed_event_done_or_provider_label_alone_never_proves_due_payment():
    raw=original()
    raw["payment"].pop("paid_at")
    result=one(classify(raw=raw,native=[],native_transactions_complete=False))
    assert result["status"]=="source_unavailable"
    assert result["reason_code"]=="native_transaction_inventory_unverified"
    result=one(classify(
        owner_source_verified=False))
    assert result["status"]=="source_unavailable"


def test_unbound_or_wrong_native_transaction_reference_is_not_a_payment_proof():
    data=transaction()
    data["references"].pop("order_id")
    result=one(classify(native=[data]))
    assert result["status"]=="source_unavailable"
    data=transaction()
    data["references"]["transaction"]="OTHER"
    result=one(classify(native=[data]))
    assert result["status"] in {"source_unavailable","needs_review"}


def test_gateway_capture_status_time_and_amount_must_match_original():
    for change in (
        {"status":{"slug":"pending"}},
        {"paid_at":None},
        {"total":{"amount":"299.00","currency":"SAR"}},
        {"paid_at":"2026-12-09T08:00:00+03:00"},
    ):
        data=transaction()
        data.update(change)
        assert one(classify(native=[data]))["status"] in {"source_unavailable","needs_review"}


def test_partial_native_capture_requires_existing_partial_writer_admission():
    raw=original()
    raw["amounts"]["total"]["amount"]="500.00"
    raw["payment"]["paid_amount"]["amount"]="300.00"
    row=one(classify(raw=raw))
    assert row["status"]=="needs_review"
    assert row["reason_code"]=="partial_native_payment_requires_existing_writer_review"
    # Admission alone cannot replace the existing writer's native remainder.
    row=one(classify(raw=raw,partial_payment_admission_verified=True))
    assert row["status"]=="needs_review"
    raw["payment_actions"]={"remaining_action":{
        "has_remaining_amount":True,"remaining_amount":{"amount":"200.00","currency":"SAR"},
    }}
    row=one(classify(raw=raw,partial_payment_admission_verified=True))
    assert row["status"]=="not_posted"
    assert row["amount"]=="300.00"


def test_bank_transfer_and_cod_cannot_be_inferred_provider_receipts():
    for method in ("bank_transfer","cash_on_delivery"):
        raw=original()
        raw["payment_method"]=method
        raw["payment"]["method"]=method
        result=one(classify(raw=raw))
        assert result["status"]=="needs_review"
        assert result["reason_code"]=="original_capture_or_refund_review_required"


def test_refunds_and_split_payments_reviewed_without_double_refund_or_provider_fee():
    raw=original()
    raw["payment_actions"]={"refund_action":{"refunded_transactions":[{"id":"refund-1"}]}}
    row=one(classify(raw=raw))
    assert row["status"]=="needs_review"
    raw=original()
    raw["payment_methods"].append({
        "payment_method":"tabby","amount":"300.00",
        "currency":"SAR","transaction_reference":"CAPTURE-2",
    })
    row=one(classify(raw=raw))
    assert row["status"]=="needs_review"


def test_foreign_currency_and_historical_order_not_a_new_sar_posting():
    raw=original()
    raw["amounts"]["total"]["currency"]="USD"
    row=one(classify(raw=raw))
    assert row["status"]=="needs_review"
    raw=original()
    raw["created_at"]="2026-11-24T08:00:00+03:00"
    row=one(classify(raw=raw))
    assert row["reason_code"]=="original_paid_order_outside_new_posting_period"


def test_new_capture_after_saved_ledger_snapshot_does_not_create_false_missing():
    state=saved()
    state["engine"]["as_of"]="2026-12-10T08:30:00+03:00"
    row=one(classify(state=state))
    assert row["status"]=="needs_review"
    assert row["reason_code"]=="saved_accounting_snapshot_precedes_capture"


def test_missing_independent_eligibility_or_ledger_coverage_never_not_posted():
    for field in ("committed_effects_complete","alternative_paths_complete",
                  "existing_writer_eligibility_verified"):
        row=one(classify(**{field:False}))
        assert row["status"]=="needs_review"
        assert row["reason_code"]=="paid_capture_due_or_recorded_coverage_unverified"


def test_existing_manual_receipt_or_bank_allocation_prevents_second_capture():
    state=saved()
    state["customer_collections"]=[{
        "status":"confirmed","order_id":OID,"reference":REF,
        "destination_type":"provider","destination_id":"tamara"}]
    row=one(classify(state=state))
    assert row["status"]=="needs_review"
    assert row["reason_code"]=="alternate_recorded_payment_or_settlement_requires_matching"
    state=saved()
    state["movements"]=[{"allocations":[{"obligation_id":"provider:"+OID,"amount":"300.00"}]}]
    row=one(classify(state=state))
    assert row["status"]=="needs_review"


def test_existing_order_page_balance_or_split_provider_path_is_not_duplicate_missing():
    for key, value in (
        ("provider_order_balance:"+OID,{"order_id":OID,"provider":"tamara"}),
        ("provider_split:"+OID,{"order_id":OID,"booked_providers":["tamara"]}),
    ):
        state=saved()
        state["engine"]["facts"][key]=value
        row=one(classify(state=state))
        assert row["status"]=="needs_review"
        assert row["reason_code"]=="alternate_recorded_payment_or_settlement_requires_matching"


def test_wrong_capture_reference_or_amount_in_recorded_finance_is_review_not_new_post():
    state=saved()
    state["engine"]["facts"]["capture:"+REF]=fact(order_id="other-order")
    row=one(classify(state=state))
    assert row["status"]=="needs_review"
    assert row["reason_code"]=="recorded_capture_or_obligation_identity_conflict"
    state=saved()
    state["engine"]["obligations"]["provider:"+OID]=obligation(confirmed="100.00")
    row=one(classify(state=state))
    assert row["status"]=="needs_review"


def test_wrong_financial_owner_and_unbounded_source_fail_closed():
    with pytest.raises(ValueError,match="financial owner"):
        classify(state={**saved(),"owner_id":"foreign"})
    with pytest.raises(ValueError,match="bounded"):
        classify(native=[transaction()]*100)
    with pytest.raises(ValueError,match="boolean"):
        classify(committed_effects_complete=1)


def test_posting_marker_alone_never_matches_actual_effect():
    state=saved()
    state["operational_prospective_payment"]={
        "status":"posted","effect":"already_posted"}
    assert one(classify(state=state))["status"]=="not_posted"


def test_input_source_and_stored_ledger_not_modified_by_monitor():
    raw=original()
    trans=[transaction()]
    state=saved()
    original_values=deepcopy((raw,trans,state))
    classify(raw=raw,native=trans,state=state)
    assert (raw,trans,state)==original_values


def test_exact_posted_capture_with_duplicate_manual_collection_requires_review_not_clean_match():
    state=saved()
    state["engine"]["facts"]["capture:"+REF]=fact()
    state["engine"]["obligations"]["provider:"+OID]=obligation()
    state["customer_collections"]=[{
        "status":"confirmed","order_id":OID,"reference":REF,
        "destination_type":"provider","destination_id":"tamara",
    }]
    row=one(classify(state=state))
    assert row["status"]=="needs_review"
    assert row["reason_code"]=="alternate_recorded_payment_or_settlement_requires_matching"


def test_posted_capture_and_order_page_provider_balance_must_not_be_silently_matched():
    state=saved()
    state["engine"]["facts"]["capture:"+REF]=fact()
    state["engine"]["facts"]["provider_order_balance:"+OID]={
        "order_id":OID,"provider":"tamara","paid":"300.00",
    }
    state["engine"]["obligations"]["provider:"+OID]=obligation()
    row=one(classify(state=state))
    assert row["status"]=="needs_review"


def test_exact_provider_balance_must_match_amount_not_only_exceed_capture():
    state=saved()
    state["engine"]["facts"]["capture:"+REF]=fact()
    state["engine"]["obligations"]["provider:"+OID]=obligation(confirmed="400.00")
    row=one(classify(state=state))
    assert row["status"]=="needs_review"
    assert row["reason_code"]=="recorded_capture_or_obligation_identity_conflict"


def test_posted_provider_obligation_without_party_type_cannot_be_called_matched():
    state=saved()
    state["engine"]["facts"]["capture:"+REF]=fact()
    record=obligation()
    record.pop("party_type")
    state["engine"]["obligations"]["provider:"+OID]=record
    row=one(classify(state=state))
    assert row["status"]=="needs_review"


def test_definitively_missing_capture_has_explicit_certified_eligibility_but_no_global_count():
    result=classify()
    assert result["findings"][0]["status"] == "not_posted"
    assert result["posting_eligibility_certified"] is True
    # A certified, no-alternative missing one-order proof still cannot certify
    # complete enumeration of other Salla orders.
    assert result["source_full_inventory_verified"] is False
    assert result["count"] is None


def test_normal_provider_report_companion_is_not_a_duplicate_capture():
    state=saved()
    report={"gross":"300.00","confirmed_receivable":"300.00",
            "expected_receivable":"300.00","cancelled":"0.00",
            "refunded":"0.00"}
    state["engine"]["facts"]["capture:"+REF]=fact()
    state["engine"]["obligations"]["provider:"+OID]=obligation(projection=report)
    state["engine"]["provider_reports"]["provider:"+OID]=report.copy()
    result=classify(state=state)
    assert result["findings"]==[]
    assert result["observed_count"]==0
    assert result["count"] is None


def test_mismatched_provider_report_is_not_silent_financial_success():
    state=saved()
    report={"gross":"300.00","confirmed_receivable":"300.00"}
    state["engine"]["facts"]["capture:"+REF]=fact()
    state["engine"]["obligations"]["provider:"+OID]=obligation(projection=report)
    state["engine"]["provider_reports"]["provider:"+OID]={
        "gross":"310.00","confirmed_receivable":"310.00",
    }
    row=one(classify(state=state))
    assert row["status"]=="needs_review"
    assert row["reason_code"]=="recorded_provider_report_projection_conflict"


def test_existing_provider_report_without_corresponding_capture_is_review_not_auto_post():
    state=saved()
    state["engine"]["obligations"]["provider:"+OID]=obligation()
    state["engine"]["provider_reports"]["provider:"+OID]={"gross":"300.00"}
    row=one(classify(state=state))
    assert row["status"]=="needs_review"
    assert row["reason_code"]=="recorded_provider_report_projection_conflict"


def test_native_reference_cannot_override_order_payment_reference_when_order_has_no_paid_timestamp():
    raw=original()
    raw["payment"].pop("paid_at")
    raw["payment"]["reference"]="CAPTURE-OTHER"
    raw["payment_methods"][0]["transaction_reference"]="CAPTURE-OTHER"
    row=one(classify(raw=raw))
    assert row["status"]=="needs_review"
    assert row["reason_code"]=="native_capture_reference_conflicts_with_order_detail"


def test_order_detail_and_native_capture_must_have_same_reference_even_when_capture_has_time():
    raw=original()
    raw["payment"]["reference"]="CAPTURE-OTHER"
    raw["payment_methods"][0]["transaction_reference"]="CAPTURE-OTHER"
    row=one(classify(raw=raw))
    assert row["status"]=="needs_review"


def test_provider_statement_paid_order_must_not_be_reposted_as_missing_capture():
    state=saved()
    state["engine"]["facts"]["provider_statement_payment:"+OID+":tamara"]={
        "order_id":OID,"provider":"tamara","amount":"300.00",
    }
    result=one(classify(state=state))
    assert result["status"]=="needs_review"
    assert result["reason_code"]=="provider_statement_payment_already_recorded_or_conflicted"
    assert result["amount"]=="300.00"


def test_pooled_payout_requires_existing_canonical_settlement_overlap_check(monkeypatch):
    import sys, types
    data=saved()
    data["movements"]=[{
        "party_type":"provider","party_id":"tamara","currency":"SAR",
        "kind":"settlement","direction":"incoming","amount":"300.00",
        "allocations":[],
    }]
    calls=[]
    def canonical(state,order,payment,*,obligation_key,through):
        calls.append((order["id"],obligation_key,through))
        return True
    monkeypatch.setitem(sys.modules,"operational_provider_history",
        types.SimpleNamespace(late_payment_blocks=canonical))
    result=one(classify(state=data))
    assert result["status"]=="needs_review"
    assert result["reason_code"]=="canonical_provider_payout_overlap_requires_review"
    # The canonical date is normalized to the same UTC instant.
    assert calls==[(OID,"provider:"+OID,"2026-12-13T08:00:00+00:00")]


def test_valid_unrelated_settlement_clearance_is_reused_from_existing_canonical_guard(monkeypatch):
    import sys, types
    data=saved()
    data["movements"]=[{
        "party_type":"provider","party_id":"tamara","currency":"SAR",
        "kind":"settlement","direction":"incoming","amount":"100.00",
        "allocations":[{"obligation_id":"provider:other","amount":"100.00"}],
    }]
    monkeypatch.setitem(sys.modules,"operational_provider_history",
        types.SimpleNamespace(late_payment_blocks=lambda *a,**kw: False))
    output=classify(state=data)
    result=one(output)
    assert result["status"]=="not_posted"
    assert output["posting_eligibility_certified"] is True
    assert output["count"] is None


def test_provider_opening_with_unavailable_history_verification_cannot_be_missing():
    import sys, types
    data=saved()
    data["openings"]={"provider-opening-1":{
        "party_type":"provider","party_id":"tamara","currency":"SAR",
        "direction":"for_us","amount":"100.00",
    }}
    old=sys.modules.get("operational_provider_history")
    sys.modules["operational_provider_history"]=types.SimpleNamespace()
    try:
        row=one(classify(state=data))
        assert row["status"]=="needs_review"
        assert row["reason_code"]=="canonical_provider_history_verification_unavailable"
    finally:
        if old is None:
            sys.modules.pop("operational_provider_history",None)
        else:
            sys.modules["operational_provider_history"]=old


def test_previously_recorded_cod_fact_vetoes_a_second_gateway_receipt():
    data=saved()
    data["engine"]["facts"]["cod_collection:"+OID]={
        "order_id":OID,"amount":"300.00","party_type":"store_driver",
    }
    row=one(classify(state=data))
    assert row["status"]=="needs_review"
    assert row["reason_code"]=="cod_collection_or_receivable_overlap"


def test_cod_obligation_still_needs_review_before_claiming_missing_platform_receivable():
    data=saved()
    data["engine"]["obligations"]["cod:"+OID]={
        "id":"cod:"+OID,"kind":"cod","currency":"SAR",
        "confirmed":"300.00","direction":"receivable",
    }
    row=one(classify(state=data))
    assert row["status"]=="needs_review"
    assert row["reason_code"]=="cod_collection_or_receivable_overlap"


def test_pending_manual_receipt_cannot_be_laundered_into_new_gateway_payment():
    data=saved()
    data["customer_collections"]=[{
        "status":"pending","order_id":OID,
        "order_number":NUMBER,"amount":"300.00",
        "destination_type":"bank",
    }]
    row=one(classify(state=data))
    assert row["status"]=="needs_review"
    assert row["reason_code"]=="customer_collection_pending_or_existing"


@pytest.mark.parametrize("kind",[
    "provider_statement", "cod", "pending_bank_receipt",
    "partial_return", "bank_movement", "foreign_ref",
])
def test_matching_capture_and_obligation_alone_do_not_hide_a_second_financial_path(kind):
    data=saved()
    data["engine"]["facts"]["capture:"+REF]=fact()
    data["engine"]["obligations"]["provider:"+OID]=obligation()
    if kind=="provider_statement":
        data["engine"]["facts"]["provider_statement_payment:"+OID+":tamara"]={
            "order_id":OID,"provider":"tamara","amount":"300.00",
        }
    elif kind=="cod":
        data["engine"]["obligations"]["cod:"+OID]={
            "id":"cod:"+OID,"confirmed":"300.00","kind":"cod",
        }
    elif kind=="pending_bank_receipt":
        data["customer_collections"]=[{
            "order_id":OID,"status":"pending","reference":REF,
        }]
    elif kind=="partial_return":
        data["customer_returns"]=[{"order_id":OID,"status":"pending"}]
    elif kind=="bank_movement":
        data["movements"]=[{
            "party_type":"bank","order_number":NUMBER,
            "request_id":"order-bank:"+OID,"amount":"300.00",
        }]
    elif kind=="foreign_ref":
        data["engine"]["facts"]["provider_order_balance:other"]={
            "order_id":"other","transaction_reference":REF,"paid":"300.00",
        }
    result=classify(state=data)
    row=one(result)
    assert row["status"]=="needs_review"
    assert result["posting_eligibility_certified"] is False
    assert result["count"] is None


def test_clean_matching_capture_requires_explicit_saved_return_and_manual_receipt_inventories():
    data=saved()
    data["engine"]["facts"]["capture:"+REF]=fact()
    data["engine"]["obligations"]["provider:"+OID]=obligation()
    data.pop("customer_returns")
    result=classify(state=data)
    row=one(result)
    assert row["status"]=="needs_review"
    assert row["reason_code"]=="explicit_provider_alternative_inventory_unverified"
    assert result["count"] is None


def test_future_native_capture_cannot_be_called_matched_by_an_older_financial_snapshot():
    data=saved()
    data["engine"]["as_of"]="2026-12-10T09:00:00+03:00"
    data["engine"]["facts"]["capture:"+REF]=fact()
    data["engine"]["obligations"]["provider:"+OID]=obligation()
    result=classify(state=data)
    row=one(result)
    assert row["status"]=="needs_review"
    assert row["reason_code"]=="saved_accounting_snapshot_precedes_capture"
    assert result["posting_eligibility_certified"] is False
    assert result["count"] is None


def test_no_financial_as_of_never_certifies_exact_capture_as_matched():
    data=saved()
    data["engine"]["as_of"]=None
    data["engine"]["facts"]["capture:"+REF]=fact()
    data["engine"]["obligations"]["provider:"+OID]=obligation()
    result=classify(state=data)
    assert one(result)["status"]=="needs_review"
    assert result["coverage"]=="partial"


def _with_effects(components):
    data = saved()
    if components in ("fact", "both"):
        data["engine"]["facts"]["capture:" + REF] = fact()
    if components in ("claim", "both"):
        data["engine"]["obligations"]["provider:" + OID] = obligation()
    return data


@pytest.mark.parametrize("components", ["neither", "fact", "claim", "both"])
@pytest.mark.parametrize("path", [
    "bank", "pending", "paid_page", "statement", "split", "credit_share",
])
def test_same_reference_or_obligation_vetoes_every_component_combination(components, path):
    data = _with_effects(components)
    facts = data["engine"]["facts"]
    if path == "bank":
        data["movements"] = [{"party_type": "bank", "transaction_reference": REF}]
    elif path == "pending":
        data["customer_collections"] = [{"order_id": "999", "reference": REF, "status": "pending"}]
    elif path == "paid_page":
        facts["provider_order_balance:999"] = {"order_id": "999", "transaction_reference": REF}
    elif path == "statement":
        facts["provider_statement_payment:999:tamara"] = {
            "order_id": "999", "sources": [{"event_reference": "unrelated"}, {"event_reference": REF}],
        }
    elif path == "split":
        facts["provider_split:999"] = {"evidence": {
            "order_id": "999", "tenders": [{"reference": "other"}, {"reference": REF}],
        }}
    elif path == "credit_share":
        data["movements"] = [{"allocations": [
            {"obligation_id": "credit:provider:" + OID + ":tamara", "amount": "300.00"},
        ]}]
    before = deepcopy(data)
    result = classify(state=data)
    assert one(result)["status"] == "needs_review"
    assert result["posting_eligibility_certified"] is False
    assert data == before


@pytest.mark.parametrize("missing", ["customer_returns", "customer_exchanges", "customer_collections"])
def test_missing_alternative_inventory_is_not_proof_of_absence(missing):
    data = saved()
    del data[missing]
    assert one(classify(state=data))["status"] == "needs_review"


@pytest.mark.parametrize("allocations", [None, {}, [None], [{}], [{"obligation_id": []}]])
def test_malformed_allocation_is_reviewed_without_crashing_or_ignoring_it(allocations):
    data = saved()
    data["movements"] = [{"allocations": allocations}]
    assert one(classify(state=data))["status"] == "needs_review"


@pytest.mark.parametrize("inventory, key, row", [
    ("facts", "capture:" + REF, None),
    ("obligations", "provider:" + OID, None),
    ("provider_reports", "provider:" + OID, None),
    ("facts", "provider_statement_payment:999:tamara", {"order_id": "999", "sources": [None]}),
    ("facts", "provider_split:999", {"evidence": {"order_id": "999", "tenders": [None]}}),
    ("facts", "refund:tamara:other", None),
])
def test_damaged_effects_are_not_absent(inventory, key, row):
    data = saved()
    data["engine"][inventory][key] = row
    assert one(classify(state=data))["status"] == "needs_review"


@pytest.mark.parametrize("field, value", [
    ("gross", "310.00"), ("confirmed_receivable", "299.99"),
    ("refunded", "30.00"), ("cancelled", "10.00"), ("cancelled", None),
])
def test_matching_copies_of_incorrect_provider_report_do_not_prove_principal(field, value):
    data = _with_effects("both")
    report = {"gross": "300.00", "confirmed_receivable": "300.00",
              "refunded": "0.00", "cancelled": "0.00", field: value}
    data["engine"]["obligations"]["provider:" + OID]["projection"] = report
    data["engine"]["provider_reports"]["provider:" + OID] = report.copy()
    row = one(classify(state=data))
    assert row["reason_code"] == "recorded_provider_report_projection_conflict"


def test_unrelated_evidence_and_similar_order_prefix_do_not_hide_true_absence():
    data = saved()
    data["engine"]["facts"] = {
        "provider_split:1234": {"evidence": {"order_id": "1234", "tenders": [{"reference": "other"}]}},
        "provider_statement_payment:999:tamara": {
            "order_id": "999", "sources": [{"event_reference": "different"}],
        },
    }
    data["movements"] = [{"allocations": [{"obligation_id": "provider:1234:tamara", "amount": "1.00"}]}]
    assert one(classify(state=data))["status"] == "not_posted"


@pytest.mark.parametrize("components", ["neither", "both"])
def test_future_saved_financial_basis_is_not_current(components):
    data = _with_effects(components)
    data["engine"]["as_of"] = "2026-12-13T11:00:01+03:00"
    assert one(classify(state=data))["status"] == "needs_review"


@pytest.mark.parametrize("change", [
    {"pending_refund_amount": "0.01"}, {"payment_status": "refunded"},
    {"payment_collection_status": "failed"}, {"order_number": "999"},
    {"currency": "USD"}, {"total_amount": "299.99"}, {"paid_amount": "250.00"},
    {"remaining_amount": "50.00"}, {"has_remaining_amount": True},
    {"paid_at": "2026-12-10T09:30:00+03:00"},
    {"payment_actions": {"refund_action": {"pending_refund_amount": "50.00"}}},
    {"amounts": ["bad"]},
])
@pytest.mark.parametrize("components", ["neither", "both"])
def test_competing_original_order_evidence_cannot_prove_a_gap_or_a_match(change, components):
    raw = {**original(), **change}
    row = one(classify(raw=raw, state=_with_effects(components)))
    assert row["status"] in {"needs_review", "source_unavailable"}


@pytest.mark.parametrize("change", [
    {"cancelled": "0.01"}, {"refunds": [{"id": "r1"}]}, {"cancellations": [{"id": "v1"}]},
    {"status": "pending"}, {"status": "failed"}, {"status": "refunded"},
    {"pending_refund_amount": {"amount": "1.00", "currency": "SAR"}},
])
def test_native_transaction_cannot_override_order_payment_conflicts(change):
    raw = original()
    raw["payment"].update(change)
    assert one(classify(raw=raw))["status"] == "needs_review"


@pytest.mark.parametrize("remaining", [
    {"remaining_amount": "200.00"},
    {"remaining_amount": "200.00", "has_remaining_amount": False},
    {"has_remaining_amount": True},
    {"remaining_amount": "200.01", "has_remaining_amount": True},
    {"remaining_amount": {"amount": "200.00", "currency": "USD"}, "has_remaining_amount": True},
])
def test_partial_admission_requires_exact_sar_remaining_action(remaining):
    raw = original()
    raw["amounts"]["total"]["amount"] = "500.00"
    raw["payment_actions"] = {"remaining_action": remaining}
    result = classify(raw=raw, partial_payment_admission_verified=True)
    assert one(result)["status"] == "needs_review"
    assert result["posting_eligibility_certified"] is False


@pytest.mark.parametrize("change", [
    {"refunded_amount": "100.00"}, {"pending_refund_amount": "50.00"},
    {"order_id": "999"}, {"refunds": [{"id": "r1"}]},
])
def test_single_transaction_cannot_disguise_a_reversal_or_conflicting_order(change):
    row = one(classify(native=[{**transaction(), **change}]))
    assert row["status"] in {"source_unavailable", "needs_review"}


def test_malformed_transaction_is_not_a_captured_payment():
    assert one(classify(native=[None]))["status"] == "source_unavailable"


def test_native_captured_at_supplements_order_without_payment_timestamp():
    raw = original()
    del raw["payment"]["paid_at"]
    raw["payment_actions"] = {"remaining_action": {
        "has_remaining_amount": False, "paid_amount": {"amount": "300.00", "currency": "SAR"},
    }}
    raw["pending_refund_amount"] = "0.00"
    assert one(classify(raw=raw))["status"] == "not_posted"


def test_long_reference_cannot_produce_an_unpublishable_finding():
    raw, txn = original(), transaction()
    ref = "x" * 173  # 'capture:' plus this value exceeds the saved field limit.
    raw["payment"]["reference"] = raw["payment_methods"][0]["transaction_reference"] = ref
    txn["references"]["transaction"] = ref
    item = one(classify(raw=raw, native=[txn]))
    assert item["status"] == "source_unavailable"
    assert ref not in repr(item)


def test_suffixed_provider_report_is_not_an_empty_order_inventory():
    data = saved()
    data["engine"]["provider_reports"]["provider:" + OID + ":tamara"] = {"gross": "300.00"}
    assert one(classify(state=data))["status"] == "needs_review"


@pytest.mark.parametrize("key, row", [
    ("provider_payment_registry:123", {"order_id": OID, "order_number": NUMBER, "entries": ["provider_payment:A"]}),
    ("provider_payment_registry:123", {"order_id": "456", "order_number": "457"}),
    ("provider_payment_registry:456", {"order_id": "456", "order_number": NUMBER}),
    ("provider_payment:A", {"order_id": OID, "order_number": NUMBER, "amount": "300.00"}),
    ("provider_payment:A", {"order_id": "456", "order_number": NUMBER}),
    ("provider_payment:A", {"order_id": "456", "order_number": "457", "legacy_obligation_id": "provider:123"}),
    ("provider_payment:A", None),
    ("provider_payment_registry:123", {}),
])
@pytest.mark.parametrize("committed", ["neither", "claim_only", "both"])
def test_immutable_order_page_receipts_cannot_be_ignored_when_summary_is_absent(key, row, committed):
    state = saved()
    state["engine"]["facts"][key] = row
    if committed in ("both", "claim_only"):
        state["engine"]["obligations"]["provider:" + OID] = obligation()
    if committed == "both":
        state["engine"]["facts"]["capture:" + REF] = fact()
    result = classify(state=state)
    assert one(result)["status"] == "needs_review"
    assert not result["posting_eligibility_certified"]


def test_unrelated_order_payment_registry_does_not_mask_a_confirmed_native_gap():
    state = saved()
    state["engine"]["facts"].update({
        "provider_payment_registry:456": {"order_id": "456", "order_number": "789",
            "entries": ["provider_payment:B"], "obligation_ids": {"tamara": "provider:456"}},
        "provider_payment:B": {"order_id": "456", "order_number": "789", "id": "provider_payment:B"},
    })
    assert one(classify(state=state))["status"] == "not_posted"


@pytest.mark.parametrize("metadata", [
    {"recognition_basis": "order_page_payment_events_v1"}, {"recognition_basis": "order_page_paid_v1"},
    {"payment_entry_ids": ["provider_payment:A"]}, {"incomplete": True}, {"superseded": True},
    {"order_number": "123999"}, {"order_id": "123999"},
])
def test_alternate_or_inconsistent_claim_without_its_original_fact_is_ambiguous(metadata):
    state = saved()
    state["engine"]["obligations"]["provider:" + OID] = obligation(**metadata)
    assert one(classify(state=state))["status"] == "needs_review"
