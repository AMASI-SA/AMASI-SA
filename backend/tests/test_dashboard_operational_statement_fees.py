"""Accepted order fees replace dashboard estimates without changing balances."""
from copy import deepcopy
from decimal import Decimal

import pytest

from dashboard_operational_statement_fees import build_operational_statement_fee_index
from operational_balance_store import digest, initial
from operational_provider_statement_fees import freeze_statement_fee_events

OWNER = "synthetic-owner"
NOW = "2026-11-04T12:00:00+03:00"
SNAPSHOT = "2026-11-01T12:00:00+03:00"


def paid_state(provider="tabby", *, refunded="0.00"):
    state = initial(OWNER)
    state.update(status="active", started_at="2026-11-01T00:00:00+03:00")
    order = {"order_number": "order-one", "currency": "SAR", "created_at": SNAPSHOT, "updated_at": SNAPSHOT,
        "payment": {"provider": provider, "gross": "100.00", "currency": "SAR",
                    "captures": [{"id": "receipt", "amount": "100.00", "captured_at": SNAPSHOT}]}}
    state["engine"] = {"as_of": SNAPSHOT, "issues": [],
        "facts": {"capture:receipt": {"order_id": "one", "provider": provider, "amount": "100.00"}},
        "obligations": {"provider:one": {"id": "provider:one", "kind": "provider", "party_type": "provider",
            "party_id": provider, "direction": "receivable", "currency": "SAR",
            "confirmed": format(Decimal("100.00") - Decimal(refunded), ".2f"), "expected": "0.00"}},
        "provider_fee_inputs": {"orders": {"one": order}, "average_profiles": [], "statement_events": []}}
    if Decimal(refunded):
        state["engine"]["facts"]["refund:" + provider + ":refund"] = {"order_id": "one", "amount": refunded}
    return state, order


def tabby_state():
    return paid_state("tabby")


def accepted_event(state, *, key="sale", kind="capture", cover="capture:receipt",
                   principal="100.00", fee="7.00", vat="1.05", total="8.05"):
    return {"event_key": key, "provider": "tabby", "order_id": "one", "native_currency": "SAR",
        "kind": kind, "principal_amount": principal, "fee_net": fee, "fee_vat": vat, "fee_total": total,
        "event_date": "2026-11-01", "date_precision": "day",
        "covered_event": {"kind": "fact", "id": cover, "fingerprint": digest(state["engine"]["facts"][cover]),
                          "amount": principal, "financial_effect": "fee_only"},
        "source": {"file_hash": "a" * 64, "row_fingerprint": "b" * 64, "statement_ref": "synthetic-week"},
        "confirmation": "exact_match", "accepted_at": "2026-11-02T12:00:00+03:00"}


def split_captures(state):
    facts = state["engine"]["facts"]
    facts.pop("capture:receipt")
    captures = []
    for identity, amount in (("first", "60.00"), ("second", "40.00")):
        facts["capture:" + identity] = {"order_id": "one", "provider": "tabby", "amount": amount}
        captures.append({"id": identity, "amount": amount, "captured_at": SNAPSHOT})
    state["engine"]["provider_fee_inputs"]["orders"]["one"]["payment"]["captures"] = captures


def accept(state, *events):
    state["engine"]["provider_fee_inputs"]["orders"]["one"]["order_number"] = "order-one"
    state.setdefault("provider_statement_reconciliation", {})["events"] = {
        event["event_key"]: deepcopy(event) for event in events}
    freeze_statement_fee_events(state)


def project(state, *, as_of=NOW, numbers=("order-one",), owner=OWNER):
    return build_operational_statement_fee_index(owner, state, numbers, accepted_as_of=as_of)


def test_full_actual_fee_and_plan_are_projected_without_changing_saved_state():
    state, _ = tabby_state()
    event = accepted_event(state)
    event["source"]["plan_id"] = "Installments3Months"
    accept(state, event)
    before = deepcopy(state)
    row = project(state)["order-one"]
    assert row["available"] is True
    assert (row["fee_net"], row["fee_vat"], row["fee_total"]) == ("7.00", "1.05", "8.05")
    assert (row["principal_amount"], row["refunded_amount"]) == ("100.00", "0.00")
    assert row["plan_id"] == "Installments3Months"
    assert row["source_event_count"] == 1 and row["source_event_keys"] == ["sale"]
    assert row["capture_references"] == ["receipt"] and row["refund_references"] == []
    assert state == before


def test_late_acceptance_restates_the_order_but_future_acceptance_is_excluded():
    state, _ = tabby_state()
    accept(state, accepted_event(state))
    assert project(state, as_of="2026-11-02T11:59:59+03:00") == {}
    assert project(state, as_of="2026-11-02T12:00:00+03:00")["order-one"]["fee_total"] == "8.05"
    # The fee-only upload does not move the saved snapshot date.
    assert state["engine"]["as_of"] == "2026-11-01T12:00:00+03:00"


def test_partial_actual_does_not_become_a_full_fee_but_preserves_accepted_plan():
    state, _ = tabby_state()
    split_captures(state)
    event = accepted_event(state, cover="capture:first", principal="60.00", fee="4.00", vat=".60", total="4.60")
    event["source"]["plan_id"] = "Installments3Months"
    accept(state, event)
    row = project(state)["order-one"]
    assert row["available"] is False and row["reason_code"] == "provider_statement_fee_coverage_incomplete"
    assert row["plan_id"] == "Installments3Months"
    assert row["principal_amount"] == "100.00" and row["covered_principal_amount"] == "60.00"
    assert "fee_net" not in row and "fee_total" not in row


def test_disjoint_full_capture_coverage_sums_fees_once():
    state, _ = tabby_state()
    split_captures(state)
    first = accepted_event(state, cover="capture:first", principal="60.00", fee="4.00", vat=".60", total="4.60")
    second = accepted_event(state, key="second", cover="capture:second", principal="40.00", fee="3.00", vat=".45", total="3.45")
    accept(state, first, second)
    row = project(state)["order-one"]
    assert row["available"] is True and row["fee_total"] == "8.05"
    assert row["source_event_count"] == 2
    assert row["capture_references"] == ["first", "second"]


def test_signed_refund_rebate_is_included_only_with_full_refund_coverage():
    state, _ = paid_state("tabby", refunded="40.00")
    capture = accepted_event(state)
    refund = accepted_event(state, key="refund", kind="refund", cover="refund:tabby:refund", principal="40.00",
        fee="-2.00", vat="-.30", total="-2.30")
    accept(state, capture, refund)
    row = project(state)["order-one"]
    assert row["available"] is True and row["refunded_amount"] == "40.00"
    assert (row["fee_net"], row["fee_vat"], row["fee_total"]) == ("5.00", "0.75", "5.75")
    assert row["capture_references"] == ["receipt"] and row["refund_references"] == ["refund"]
    accept(state, capture)
    row = project(state)["order-one"]
    assert row["available"] is False and "fee_total" not in row


def test_reexport_deduplicates_economic_cover_and_refuses_conflicting_actuals():
    state, _ = tabby_state()
    first = accepted_event(state)
    second = deepcopy(first)
    second.update(event_key="reexport", accepted_at="2026-11-03T12:00:00+03:00")
    second["source"]["file_hash"] = "c" * 64
    accept(state, first, second)
    row = project(state)["order-one"]
    assert row["available"] is True and row["fee_total"] == "8.05" and row["source_event_count"] == 1
    second.update(fee_net="8.00", fee_vat="1.20", fee_total="9.20")
    accept(state, first, second)
    assert project(state)["order-one"]["available"] is False


def test_conflicting_plan_proofs_do_not_invalidate_a_complete_explicit_fee():
    state, _ = tabby_state()
    first = accepted_event(state)
    first["source"]["plan_id"] = "Installments3Months"
    second = deepcopy(first)
    second["event_key"] = "reexport"
    second["source"]["plan_id"] = "Installments5Months"
    accept(state, first, second)
    row = project(state)["order-one"]
    assert row["available"] is True and row["fee_total"] == "8.05"
    assert row["plan_id"] is None and row["plan_issue"] == "provider_statement_plan_ambiguous"


@pytest.mark.parametrize("change", ["covered_fact", "canonical", "frozen_missing", "canonical_missing", "wrong_owner", "currency"])
def test_changed_or_unaccepted_evidence_never_supplies_actual_or_plan(change):
    state, _ = tabby_state()
    event = accepted_event(state)
    event["source"]["plan_id"] = "Installments3Months"
    accept(state, event)
    if change == "covered_fact":
        state["engine"]["facts"]["capture:receipt"]["revision"] = "changed"
    elif change == "canonical":
        state["provider_statement_reconciliation"]["events"]["sale"]["fee_total"] = "9.20"
    elif change == "frozen_missing":
        state["engine"]["provider_fee_inputs"]["statement_events"] = []
    elif change == "canonical_missing":
        state["provider_statement_reconciliation"]["events"] = {}
    elif change == "wrong_owner":
        state["owner_id"] = "different-owner"
    else:
        event["native_currency"] = "USD"
        accept(state, event)
    row = project(state)["order-one"]
    assert row["available"] is False and row["plan_id"] is None and "fee_total" not in row


def test_same_order_number_for_multiple_frozen_orders_is_ambiguous():
    state, _ = tabby_state()
    accept(state, accepted_event(state))
    inputs = state["engine"]["provider_fee_inputs"]
    inputs["orders"]["two"] = deepcopy(inputs["orders"]["one"])
    row = project(state)["order-one"]
    assert row["reason_code"] == "provider_statement_fee_order_ambiguous"


def test_unrelated_order_proofs_are_not_added_to_the_dashboard_cohort():
    state, _ = tabby_state()
    accept(state, accepted_event(state))
    assert project(state, numbers=("different-number",)) == {}


def test_settled_fee_is_projected_once_instead_of_added_to_the_actual_again():
    state, _ = tabby_state()
    state["movements"].append({"id": "payout", "kind": "settlement", "party_type": "provider", "party_id": "tabby",
        "currency": "SAR", "amount": "91.95", "actual_fee_amount": "8.05", "direction": "incoming",
        "allocations": [{"obligation_id": "provider:one", "amount": "100.00"}]})
    event = accepted_event(state)
    accept(state, event)
    assert project(state)["order-one"]["fee_total"] == "8.05"
    event["covered_event"] = {"kind": "movement", "id": "payout", "fingerprint": digest(state["movements"][0]),
        "amount": "100.00", "financial_effect": "operational_fee"}
    accept(state, event)
    assert project(state)["order-one"]["fee_total"] == "8.05"
    state["movements"][0]["actual_fee_amount"] = "9.05"
    assert project(state)["order-one"]["available"] is False


def test_unresolved_refund_alias_keeps_the_order_under_review():
    state, _ = tabby_state()
    accept(state, accepted_event(state))
    state["engine"]["issues"] = [{"source_id": "provider:one", "order_id": "one", "provider": "tabby",
                                  "code": "provider_statement_refund_alias_review"}]
    assert project(state)["order-one"]["reason_code"] == "provider_statement_refund_alias_review"


def test_future_snapshot_is_not_an_available_source_at_an_earlier_knowledge_time():
    state, _ = tabby_state()
    accept(state, accepted_event(state))
    assert project(state, as_of="2026-11-01T11:59:59+03:00")["order-one"]["reason_code"] == "provider_statement_fee_source_future"


@pytest.mark.parametrize("reference", [None, "native-page-payment"])
def test_page_only_proof_exposes_only_its_explicit_transaction_reference(reference):
    state, order = tabby_state()
    order["payment"]["captures"] = []
    state["engine"]["facts"] = {"provider_order_balance:one": {
        "order_id": "one", "provider": "tabby", "currency": "SAR", "paid": "100.00"}}
    if reference is not None:
        state["engine"]["facts"]["provider_order_balance:one"]["transaction_reference"] = reference
    event = accepted_event(state, cover="provider_order_balance:one")
    event.update(event_date=None, date_precision="snapshot_interval")
    accept(state, event)
    row = project(state)["order-one"]
    assert row["available"] is True
    assert row["capture_references"] == ([reference] if reference else [])
    assert row["refund_references"] == []


def test_statement_generated_refund_key_is_not_a_native_refund_reference():
    state, _ = paid_state("tabby", refunded="40.00")
    synthetic_key = "refund:tabby:statement:" + "f" * 64
    state["engine"]["facts"][synthetic_key] = state["engine"]["facts"].pop("refund:tabby:refund")
    refund = accepted_event(state, key="refund", kind="refund", cover=synthetic_key, principal="40.00",
        fee="-2.00", vat="-.30", total="-2.30")
    accept(state, accepted_event(state), refund)
    row = project(state)["order-one"]
    assert row["available"] is True and row["refunded_amount"] == "40.00"
    assert row["refund_references"] == []


def test_a_partial_known_refund_reference_set_is_not_presented_as_complete():
    state, _ = paid_state("tabby", refunded="40.00")
    facts = state["engine"]["facts"]
    facts.pop("refund:tabby:refund")
    native_key, generated_key = "refund:tabby:native-refund", "refund:tabby:statement:" + "f" * 64
    facts[native_key] = {"order_id": "one", "amount": "20.00"}
    facts[generated_key] = {"order_id": "one", "amount": "20.00"}
    native = accepted_event(state, key="native", kind="refund", cover=native_key, principal="20.00",
        fee="-1.00", vat="-.15", total="-1.15")
    generated = accepted_event(state, key="generated", kind="refund", cover=generated_key, principal="20.00",
        fee="-1.00", vat="-.15", total="-1.15")
    accept(state, accepted_event(state), native, generated)
    row = project(state)["order-one"]
    assert row["available"] is True and row["fee_total"] == "5.75"
    assert row["refund_references"] == []


def test_same_principal_on_a_replaced_capture_keeps_distinct_native_references():
    state, order = tabby_state()
    accept(state, accepted_event(state))
    first = project(state)["order-one"]
    state["engine"]["facts"]["capture:replacement"] = state["engine"]["facts"].pop("capture:receipt")
    order["payment"]["captures"][0]["id"] = "replacement"
    accept(state, accepted_event(state, cover="capture:replacement"))
    second = project(state)["order-one"]
    assert first["principal_amount"] == second["principal_amount"] == "100.00"
    assert first["fee_total"] == second["fee_total"] == "8.05"
    assert first["capture_references"] == ["receipt"]
    assert second["capture_references"] == ["replacement"]



def wallet_split_statement_state():
    state, order = paid_state("tabby")
    source = state["engine"]
    proof = {"owner_id": OWNER, "order_id": "one", "order_number": "order-one",
        "currency": "SAR", "gross": "100.00", "tenders": [
            {"reference": "receipt", "method": "tabby_installment",
             "provider": "tabby", "amount": "60.00"},
            {"reference": "wallet-reference", "method": "customer_wallet",
             "provider": None, "amount": "40.00"},
        ]}
    order["payment"]["split"] = proof
    order["payment"]["captures"][0]["amount"] = "60.00"
    source["facts"]["capture:receipt"]["amount"] = "60.00"
    source["facts"]["provider_split:one"] = {
        "evidence": deepcopy(proof), "booked_providers": ["tabby"],
        "observed_at": SNAPSHOT}
    claim = source["obligations"].pop("provider:one")
    claim.update(id="provider:one:tabby", confirmed="60.00")
    source["obligations"]["provider:one:tabby"] = claim
    accept(state, accepted_event(state, principal="60.00",
        fee="4.00", vat=".60", total="4.60"))
    return state


def test_native_wallet_split_statement_fee_requires_frozen_external_principal_and_refs():
    state = wallet_split_statement_state()
    before = deepcopy(state)
    result = project(state)["order-one"]
    assert result["available"] is True, result
    assert result["tender_scope"] == "single_provider_wallet_split"
    assert result["principal_amount"] == "60.00"
    assert result["wallet_principal_amount"] == "40.00"
    assert result["fee_total"] == "4.60"
    assert result["capture_references"] == ["receipt"]
    assert state == before


@pytest.mark.parametrize("invalid", [
    "missing_split_fact", "altered_frozen_split", "foreign_owner", "wallet_provider",
    "claim_amount", "capture_amount", "duplicate_reference", "another_provider",
    "missing_capture", "unbooked_provider", "unresolved_refund",
    "wallet_as_provider_capture",
])
def test_wallet_split_statement_rejects_unbound_or_mismatched_principal(invalid):
    state = wallet_split_statement_state()
    engine = state["engine"]
    split = engine["provider_fee_inputs"]["orders"]["one"]["payment"]["split"]
    if invalid == "missing_split_fact":
        engine["facts"].pop("provider_split:one")
    elif invalid == "altered_frozen_split":
        engine["facts"]["provider_split:one"]["evidence"]["tenders"][1]["amount"] = "39.00"
    elif invalid == "foreign_owner":
        split["owner_id"] = "another-merchant"
    elif invalid == "wallet_provider":
        split["tenders"][1]["provider"] = "tabby"
    elif invalid == "claim_amount":
        engine["obligations"]["provider:one:tabby"]["confirmed"] = "100.00"
    elif invalid == "capture_amount":
        engine["facts"]["capture:receipt"]["amount"] = "100.00"
    elif invalid == "duplicate_reference":
        split["tenders"][1]["reference"] = "receipt"
    elif invalid == "another_provider":
        split["tenders"][1].update(provider="tamara", method="tamara_installment")
    elif invalid == "missing_capture":
        engine["facts"].pop("capture:receipt")
    elif invalid == "unbooked_provider":
        engine["facts"]["provider_split:one"]["booked_providers"] = []
    elif invalid == "wallet_as_provider_capture":
        engine["facts"]["capture:wallet-reference"] = {
            "order_id": "one", "provider": "tabby", "amount": "40.00"}
    else:
        engine["provider_fee_inputs"]["orders"]["one"]["payment"]["refund_allocation_unresolved"] = True
    assert project(state)["order-one"]["available"] is False


def booked_native_wallet_split():
    """Exercise the actual split booking reducer: no synthetic capture fact."""
    from datetime import datetime
    from operational_split_payment import apply_split_payment

    state, order = paid_state("tabby")
    state["engine"].update(facts={}, obligations={}, provider_reports={}, as_of=NOW)
    split = {"owner_id": OWNER, "order_id": "one", "order_number": "order-one",
        "currency": "SAR", "gross": "100.00", "tenders": [
            {"reference": "receipt", "method": "tabby_installment",
             "provider": "tabby", "amount": "60.00"},
            {"reference": "wallet-reference", "method": "customer_wallet",
             "provider": None, "amount": "40.00"}]}
    order["payment"] = {"provider": "tabby", "gross": "100.00", "currency": "SAR",
        "split": split, "split_captures": [{
            "id": "receipt", "provider": "tabby", "currency": "SAR",
            "amount": "60.00", "captured_at": SNAPSHOT}]}
    order["id"] = "one"
    state["engine"]["provider_fee_inputs"]["orders"]["one"] = order
    issues = []

    def put(identity, kind, party, party_type, currency, *, confirmed, direction, **metadata):
        state["engine"]["obligations"][identity] = {
            "id": identity, "kind": kind, "party_id": party,
            "party_type": party_type, "currency": currency,
            "confirmed": format(confirmed, ".2f"), "expected": "0.00",
            "direction": direction, **metadata}

    now = datetime.fromisoformat(NOW)
    applied = apply_split_payment(state, order, now, put,
        lambda code, key, **details: issues.append((code, key)),
        [], {})
    assert applied is True
    # A missing policy estimate does not invalidate a real booked principal:
    # the accepted statement supplies its independently proven actual fee.
    assert all(code == "provider_fee_estimate_unavailable" for code, _ in issues), issues
    assert "provider_split:one" in state["engine"]["facts"]
    assert not any(key.startswith("capture:") for key in state["engine"]["facts"])
    assert state["engine"]["obligations"]["provider:one:tabby"]["confirmed"] == "60.00"
    return state


def split_fee_event(state, *, reference="receipt", event_day="2026-11-01"):
    from operational_provider_statement_reconciliation import _event, _frozen_candidates
    _orders, _numbers, candidates = _frozen_candidates(state)
    rows = candidates.get(("one", "tabby", "capture"), [])
    assert len(rows) == 1, rows
    assert rows[0]["id"] == "provider_split:one"
    document = {"uploaded_at": "2026-11-02T12:00:00+03:00", "statement": {
        "file_hash": "a" * 64, "statement_reference": "synthetic-fee-statement"}}
    line = {"provider": "tabby", "native_currency": "SAR", "event_type": "sale",
        "principal_amount": "60.00", "fee_net": "4.00", "fee_vat": "0.60",
        "fee_total": "4.60", "event_date": event_day, "row_fingerprint": "b" * 64,
        "event_reference": reference}
    return _event(state, document, line, rows[0], "one", "owner_approved")


def test_real_native_split_booking_can_bind_actual_statement_fee_without_capture_fact():
    from operational_provider_statement_fees import statement_event_issue
    state = booked_native_wallet_split()
    original = deepcopy(state)
    event = split_fee_event(state)
    assert statement_event_issue(state, event) is None
    accept(state, event)
    evidence = project(state)["order-one"]
    assert evidence["available"] is True, evidence
    assert evidence["principal_amount"] == "60.00"
    assert evidence["wallet_principal_amount"] == "40.00"
    assert evidence["capture_references"] == ["receipt"]
    assert evidence["fee_total"] == "4.60"
    assert not any(key.startswith("capture:") for key in state["engine"]["facts"])
    assert state["engine"]["facts"] == original["engine"]["facts"]
    assert state["engine"]["obligations"] == original["engine"]["obligations"]


@pytest.mark.parametrize("defect", [
    "missing_reference", "wrong_reference", "no_statement_day", "wrong_claim",
    "split_mutated", "wrong_owner", "wallet_as_capture", "wrong_provider",
    "wallet_ref_duplicate", "unbooked_provider", "refund_unresolved",
    "overlapping_other_capture",
])
def test_native_split_fee_only_statement_rejects_unproven_principal_or_identity(defect):
    from operational_provider_statement_fees import statement_event_issue
    state = booked_native_wallet_split()
    event = split_fee_event(state)
    if defect == "missing_reference":
        event["source"]["transaction_reference"] = None
    elif defect == "wrong_reference":
        event["source"]["transaction_reference"] = "some-other-payment"
    elif defect == "no_statement_day":
        event["event_date"] = None
        event["date_precision"] = "snapshot_interval"
    elif defect == "wrong_claim":
        state["engine"]["obligations"]["provider:one:tabby"]["confirmed"] = "100.00"
    elif defect == "split_mutated":
        state["engine"]["provider_fee_inputs"]["orders"]["one"]["payment"]["split"]["tenders"][1]["amount"] = "39.00"
    elif defect == "wrong_owner":
        state["engine"]["facts"]["provider_split:one"]["evidence"]["owner_id"] = "foreign-owner"
    elif defect == "wallet_as_capture":
        state["engine"]["facts"]["capture:wallet-reference"] = {
            "order_id": "one", "provider": "tabby", "amount": "40.00"}
    elif defect == "wrong_provider":
        state["engine"]["facts"]["provider_split:one"]["evidence"]["tenders"][0]["provider"] = "tamara"
    elif defect == "wallet_ref_duplicate":
        state["engine"]["facts"]["provider_split:one"]["evidence"]["tenders"][1]["reference"] = "receipt"
    elif defect == "overlapping_other_capture":
        state["engine"]["facts"]["capture:unrelated-ref"] = {
            "order_id": "one", "provider": "tabby", "amount": "1.00"}
    elif defect == "unbooked_provider":
        state["engine"]["facts"]["provider_split:one"]["booked_providers"] = []
    else:
        state["engine"]["provider_fee_inputs"]["orders"]["one"]["payment"]["refund_allocation_unresolved"] = True
    assert statement_event_issue(state, event) is not None
    accept(state, event)
    assert project(state)["order-one"]["available"] is False


def test_native_split_statement_reexport_cannot_double_count_fees_or_modify_principal():
    state = booked_native_wallet_split()
    first = split_fee_event(state)
    duplicate = deepcopy(first)
    duplicate["event_key"] = "same-cover-different-file"
    duplicate["accepted_at"] = "2026-11-03T12:00:00+03:00"
    duplicate["source"]["file_hash"] = "c" * 64
    accept(state, first, duplicate)
    result = project(state)["order-one"]
    assert result["available"] is True, result
    assert result["fee_total"] == "4.60"
    assert len([key for key in state["engine"]["facts"] if key.startswith("capture:")]) == 0



def test_cross_order_reused_native_split_reference_cannot_accept_statement_fee():
    from operational_provider_statement_fees import statement_event_issue
    state = booked_native_wallet_split()
    event = split_fee_event(state)
    first = deepcopy(state["engine"]["facts"]["provider_split:one"])
    first["evidence"] = deepcopy(first["evidence"])
    first["evidence"]["order_id"] = "another-order"
    first["evidence"]["order_number"] = "another-number"
    state["engine"]["facts"]["provider_split:another-order"] = first
    assert statement_event_issue(state, event) is not None
    accept(state, event)
    assert project(state)["order-one"]["available"] is False


def test_wallet_split_statement_rejects_reexport_with_conflicting_actual_fee():
    state = booked_native_wallet_split()
    one = split_fee_event(state)
    other = deepcopy(one)
    other.update(event_key="conflicting-statement", accepted_at="2026-11-03T12:00:00+03:00",
        fee_net="5.00", fee_vat="0.75", fee_total="5.75")
    other["source"]["file_hash"] = "d" * 64
    accept(state, one, other)
    assert project(state)["order-one"]["available"] is False
    assert not any(key.startswith("capture:") for key in state["engine"]["facts"])



def native_split_statement_document(*, reference="receipt", date="2026-11-01"):
    row = {"id": "synthetic-row-one", "order_number": "order-one",
        "provider": "tabby", "native_currency": "SAR", "event_type": "sale",
        "principal_amount": "60.00", "fee_net": "4.00", "fee_vat": "0.60",
        "fee_total": "4.60", "event_date": date,
        "row_fingerprint": "b" * 64, "event_reference": reference, "blockers": []}
    statement = {"provider": "tabby", "file_hash": "a" * 64,
        "statement_reference": "synthetic-actual-unique", "rows": [row]}
    return {"_id": "synthetic-document", "id": "synthetic-document",
        "owner_id": OWNER, "filename": "synthetic-statement.xlsx",
        "uploaded_at": "2026-11-02T12:00:00+03:00",
        "statement": statement, "content_hash": digest(statement)}


def test_native_split_real_statement_preview_matches_without_creating_capture():
    from operational_provider_statement_reconciliation import _review
    state = booked_native_wallet_split()
    before = deepcopy(state)
    result, proposals = _review(state, native_split_statement_document(), OWNER)
    row = result["rows"][0]
    assert row["status"] == "matched", row
    assert row["can_confirm"] is True
    assert row["allowed_actions"] == ["accept_statement"]
    assert len(proposals["synthetic-row-one"]) == 1
    event = next(iter(proposals["synthetic-row-one"].values()))
    assert event["covered_event"]["id"] == "provider_split:one"
    assert event["source"]["transaction_reference"] == "receipt"
    assert state == before
    accept(state, event)
    assert project(state)["order-one"]["fee_total"] == "4.60"
    assert not any(key.startswith("capture:") for key in state["engine"]["facts"])


@pytest.mark.parametrize("reference,date", [
    (None, "2026-11-01"), ("incorrect", "2026-11-01"), ("receipt", None),
])
def test_native_split_statement_review_requires_reference_and_actual_source_day(reference, date):
    from operational_provider_statement_reconciliation import _review
    state = booked_native_wallet_split()
    result, proposals = _review(state, native_split_statement_document(
        reference=reference, date=date), OWNER)
    assert result["rows"][0]["can_confirm"] is False
    assert proposals == {}



def test_newer_customer_return_blocks_unallocated_native_wallet_fee():
    from operational_provider_statement_fees import statement_event_issue
    state = booked_native_wallet_split()
    event = split_fee_event(state)
    state["customer_returns"] = [{
        "id": "return-case", "order_id": "one", "case_type": "financial_refund",
        "status": "submitted", "amount": "10.00", "currency": "SAR"}]
    assert statement_event_issue(state, event) is not None
    accept(state, event)
    assert project(state)["order-one"]["available"] is False


def combined_native_wallet_and_statement_principal():
    """One old native fee acceptance plus the newly approved principal proof."""
    from tests.test_operational_statement_payment import calculate, sources, state, statement

    snapshot = calculate(state(), sources([statement("tabby", "60.00", "2.00")], wallet="40.00"))
    engine = snapshot["engine"]
    order = engine["provider_fee_inputs"]["orders"]["order-one"]
    split = {"owner_id": "owner", "order_id": "order-one", "order_number": "1001",
        "currency": "SAR", "gross": "100.00", "tenders": [
            {"reference": "native-tabby", "method": "tabby_installment", "provider": "tabby", "amount": "60.00"},
            {"reference": "native-wallet", "method": "customer_wallet", "provider": None, "amount": "40.00"}]}
    order["payment"].update(provider="tabby", split=deepcopy(split))
    engine["facts"]["provider_split:order-one"] = {
        "order_id": "order-one", "currency": "SAR", "evidence": deepcopy(split),
        "booked_providers": ["tabby"]}
    accepted = {"event_key": "earlier-native-wallet-fee", "provider": "tabby", "order_id": "order-one",
        "native_currency": "SAR", "kind": "capture", "principal_amount": "60.00",
        "fee_net": "4.00", "fee_vat": "0.60", "fee_total": "4.60",
        "event_date": "2026-11-03", "date_precision": "day",
        "covered_event": {"kind": "fact", "id": "provider_split:order-one",
            "fingerprint": digest(engine["facts"]["provider_split:order-one"]),
            "amount": "60.00", "financial_effect": "fee_only"},
        "source": {"file_hash": "a" * 64, "row_fingerprint": "b" * 64,
            "statement_ref": "earlier-native-wallet-statement", "transaction_reference": "native-tabby"},
        "confirmation": "owner_approved", "accepted_at": "2026-11-04T12:00:00+00:00"}
    snapshot.setdefault("provider_statement_reconciliation", {})["events"] = {accepted["event_key"]: accepted}
    freeze_statement_fee_events(snapshot)
    return snapshot


def combined_statement_projection(snapshot):
    return build_operational_statement_fee_index("owner", snapshot, ["1001"],
        accepted_as_of="2026-11-12T12:00:00+00:00")["1001"]


def test_approved_statement_principal_supersedes_native_wallet_fee_once_without_mutating_audit():
    from operational_provider_statement_fees import prepare_statement_fee_context, statement_event_issue
    snapshot = combined_native_wallet_and_statement_principal()
    before = deepcopy(snapshot)
    context = prepare_statement_fee_context(snapshot)
    pair = "order-one", "tabby"
    assert pair in context["statement_payments"]
    assert pair not in context["split_shares"]
    event = next(iter(snapshot["engine"]["provider_fee_inputs"]["statement_payment_events"].values()))
    assert statement_event_issue(snapshot, event) is None
    result = combined_statement_projection(snapshot)
    assert result["available"] is True, result
    assert result["recognition_basis"] == "statement_order_created_at"
    assert result["principal_amount"] == "60.00" and result["wallet_amount"] == "40.00"
    assert result["fee_total"] == "2.00" and result["source_event_count"] == 1
    assert result["capture_references"] == []
    assert "tender_scope" not in result
    assert snapshot["provider_statement_reconciliation"]["events"]["earlier-native-wallet-fee"]["fee_total"] == "4.60"
    assert not any(key.startswith("capture:") for key in snapshot["engine"]["facts"])
    assert snapshot == before


@pytest.mark.parametrize("fault", ["missing_frozen", "frozen_fee", "foreign_approval", "missing_claim"])
def test_invalid_new_statement_authority_cannot_fall_back_to_old_native_wallet_acceptance(fault):
    from operational_statement_payment import PREFIX, proof_hash
    snapshot = combined_native_wallet_and_statement_principal()
    engine = snapshot["engine"]
    inputs = engine["provider_fee_inputs"]
    proof = engine["facts"][PREFIX + "order-one:tabby"]
    event = next(iter(inputs["statement_payment_events"].values()))
    if fault == "missing_frozen":
        inputs["statement_events"] = []
    elif fault == "frozen_fee":
        inputs["statement_events"][0]["fee_total"] = "9.00"
    elif fault == "missing_claim":
        engine["obligations"].pop(proof["obligation_id"])
    else:
        proof["sources"][0]["principal_authorized_by"] = "another-actor"
        proof["proof_hash"] = proof_hash(proof)
        event["source"]["statement_payment_proof"] = proof["proof_hash"]
        event["covered_event"]["fingerprint"] = digest(proof)
        freeze_statement_fee_events(snapshot)
    before = deepcopy(snapshot)
    result = combined_statement_projection(snapshot)
    assert result["available"] is False
    assert "fee_total" not in result
    assert snapshot == before



@pytest.mark.parametrize("issues,reason", [
    ([], None),
    ([{"code": "inventory_cost_unknown", "order_id": "one"}], None),
    ([{"code": "provider_statement_refund_alias_review", "provider": "other", "order_id": "one"}], None),
    ([{"code": "provider_statement_refund_alias_review", "provider": "tabby", "source_id": "provider:one"}], "provider_statement_refund_alias_review"),
    ([{"code": "provider_statement_refund_alias_review", "provider": "tabby", "source_id": "provider:provider:one"}], None),
    ([{"code": "provider_statement_refund_alias_review", "provider": "tabby", "order_id": "other", "source_id": "provider:one"}], None),
    ([{"code": "provider_statement_refund_alias_review", "provider": "tabby", "order_id": 0, "source_id": "provider:one"}], "provider_statement_refund_alias_review"),
    ([{"code": "provider_statement_refund_alias_review", "provider": ["tabby"], "order_id": "one"}], None),
    ([7, {"code": "provider_statement_refund_alias_review", "provider": "tabby", "order_id": "one"}], "provider_statement_fee_source_invalid"),
    ([{"code": "provider_statement_refund_alias_review", "provider": "tabby", "order_id": "one"}, 7], "provider_statement_refund_alias_review"),
    (None, "provider_statement_fee_review_required"),
    ({}, None),
])
def test_bounded_issue_index_or_legacy_fallback_matches_full_reducer_result(issues, reason):
    state, _ = tabby_state()
    accept(state, accepted_event(state))
    state["engine"]["issues"] = deepcopy(issues)
    before = deepcopy(state)
    legacy = project(state)
    bounded = build_operational_statement_fee_index(OWNER, state, ["order-one"], accepted_as_of=NOW, issue_work_limit=1000)
    assert bounded == legacy and state == before
    if reason:
        assert bounded["order-one"]["available"] is False and bounded["order-one"]["reason_code"] == reason
    else:
        assert bounded["order-one"]["available"] is True and bounded["order-one"]["fee_total"] == "8.05"


def test_issue_index_is_invocation_local_and_cannot_be_supplied_empty_by_caller():
    state, _ = tabby_state()
    accept(state, accepted_event(state))
    first = build_operational_statement_fee_index(OWNER, state, ["order-one"], accepted_as_of=NOW, issue_work_limit=100)
    assert first["order-one"]["available"] is True
    state["engine"]["issues"].append({"code": "provider_statement_refund_alias_review", "provider": "tabby", "order_id": "one"})
    state["_issue_review_work"] = set()  # Untrusted extra state cannot inject an empty proof.
    again = build_operational_statement_fee_index(OWNER, state, ["order-one"], accepted_as_of=NOW, issue_work_limit=100)
    assert again["order-one"]["reason_code"] == "provider_statement_refund_alias_review"
    with pytest.raises(TypeError):
        build_operational_statement_fee_index(OWNER, state, ["order-one"], accepted_as_of=NOW, issue_review_index=set())


def test_structural_index_and_lookup_work_are_both_charged_without_reset():
    import dashboard_operational_statement_fees as fees
    state, _ = tabby_state()
    accept(state, accepted_event(state))
    state["engine"]["issues"] = [{"code": "unrelated"}, {"code": "unrelated"}]
    with pytest.raises(fees._IssueWorkCapacity):
        build_operational_statement_fee_index(OWNER, state, ["order-one"], accepted_as_of=NOW, issue_work_limit=2)
    assert build_operational_statement_fee_index(OWNER, state, ["order-one"], accepted_as_of=NOW, issue_work_limit=3) == project(state)
    state["engine"]["issues"] = [{"code": "unrelated"}, 7]
    with pytest.raises(fees._IssueWorkCapacity):
        build_operational_statement_fee_index(OWNER, state, ["order-one"], accepted_as_of=NOW, issue_work_limit=4)
    assert build_operational_statement_fee_index(OWNER, state, ["order-one"], accepted_as_of=NOW, issue_work_limit=100) == project(state)


def test_unproved_structure_keeps_the_old_product_guard_before_context(monkeypatch):
    import dashboard_operational_statement_fees as fees
    state, _ = tabby_state()
    accept(state, accepted_event(state))
    state["engine"]["issues"] = [7, {"code": "unrelated"}, {"code": "unrelated"}]
    def forbidden(*args, **kwargs):
        pytest.fail("Old product guard must refuse this unproved shape before preparing context")
    monkeypatch.setattr(fees, "prepare_statement_fee_context", forbidden)
    with pytest.raises(fees._IssueWorkCapacity):
        build_operational_statement_fee_index(OWNER, state, ["order-one", "other-2", "other-3"], accepted_as_of=NOW, issue_work_limit=8)


def test_index_scan_uses_the_supplied_original_checkpoint_without_swallowing_valueerror():
    state, _ = tabby_state()
    accept(state, accepted_event(state))
    state["engine"]["issues"] = [{"code": "unrelated"} for _ in range(129)]
    seen = []
    error = ValueError("original-checkpoint-refusal")
    def stop():
        seen.append(True)
        raise error
    with pytest.raises(ValueError) as failure:
        build_operational_statement_fee_index(OWNER, state, ["order-one"], accepted_as_of=NOW, issue_work_limit=1000, issue_checkpoint=stop)
    assert failure.value is error and seen == [True]
