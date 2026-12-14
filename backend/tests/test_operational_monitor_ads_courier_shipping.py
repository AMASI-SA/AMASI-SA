"""Synthetic regression checks: monitoring only; no financial writers."""
from copy import deepcopy

import pytest

from operational_monitor_ads_courier_shipping import reconcile_external_effects


def row(category="advertising", effect="ad_spend", source_id="meta:spend:1",
        reference="META-123", amount="100.00", **overrides):
    result = {
        "owner_id": "amasi", "category": category, "effect": effect,
        "source_id": source_id, "reference": reference, "amount": amount,
        "currency": "SAR", "proof_complete": True, "eligibility": "eligible",
    }
    result.update(overrides)
    return result


def check(events, booked=(), alternatives=(), *, coverage=True):
    return reconcile_external_effects(
        events, booked, alternatives, owner_id="amasi",
        source_complete=coverage, ledger_complete=coverage,
        alternatives_complete=coverage,
    )


@pytest.mark.parametrize("category,effect,source", [
    ("advertising", "ad_spend", "snap:daily:1"),
    ("advertising", "ad_topup", "tiktok:topup:1"),
    ("advertising", "ad_refund", "google:refund:1"),
    ("courier", "cod_receivable", "driver:assign:1"),
    ("courier", "cash_receipt", "driver:cash:1"),
    ("courier", "pos_receipt", "driver:pos:1"),
    ("courier", "bank_remittance", "driver:remit:1"),
    ("shipping", "shipping_invoice", "carrier:invoice:1"),
    ("shipping", "shipping_credit", "carrier:credit:1"),
    ("shipping", "carrier_settlement", "carrier:payout:1"),
])
def test_all_three_domains_have_effect_specific_missing_detection(category, effect, source):
    event = row(category, effect, source)
    assert check([event])["findings"][0]["status"] == "not_posted"


def test_exact_committed_entry_is_not_missing_and_input_not_mutated():
    event = row()
    booked = row(state="committed")
    original = deepcopy((event, booked))
    assert check([event], [booked])["findings"] == []
    assert (event, booked) == original


@pytest.mark.parametrize("field", ["source_complete", "ledger_complete", "alternatives_complete"])
def test_no_missing_claim_without_full_independent_coverage(field):
    options = {"source_complete": True, "ledger_complete": True, "alternatives_complete": True}
    options[field] = False
    result = reconcile_external_effects([row()], [], [], owner_id="amasi", **options)
    assert result["coverage"] == "partial"
    assert result["findings"][0]["status"] == "needs_review"


def test_manual_alternative_prevents_false_missing_and_duplicate_paths_need_review():
    event = row(category="shipping", effect="carrier_settlement")
    alternative = row(category="shipping", effect="carrier_settlement")
    assert check([event], alternatives=[alternative])["findings"] == []
    booked = row(category="shipping", effect="carrier_settlement", state="committed")
    assert check([event], booked=[booked], alternatives=[alternative])["findings"][0]["reason"] == "overlapping_financial_paths"


def test_pending_pos_receipt_is_approval_not_posting_failure():
    event = row("courier", "pos_receipt", eligibility="pending_approval")
    assert check([event])["findings"][0]["status"] == "awaiting_approval"


def test_unverified_ad_spend_is_not_posted_claim():
    assert check([row(proof_complete=False)])["findings"][0]["status"] == "source_unavailable"


def test_duplicate_journal_or_mismatched_amount_requires_review():
    event = row()
    booked = row(state="committed")
    assert check([event], [booked, booked])["findings"][0]["reason"] == "possible_duplicate_financial_effect"
    booked["amount"] = "101.00"
    assert check([event], [booked])["findings"][0]["reason"] == "committed_amount_or_reference_conflict"


def test_wrong_owner_is_rejected_even_for_alternative():
    with pytest.raises(ValueError):
        check([row()], alternatives=[row(owner_id="other")])


def test_duplicate_source_event_is_not_silently_double_counted():
    with pytest.raises(ValueError):
        check([row(), row()])


def test_partial_coverage_late_unknown_never_claims_an_earlier_missing_entry():
    result = check([row(), row(source_id="unknown", proof_complete=False)])
    assert result["coverage"] == "partial"
    assert result["findings"][0]["status"] != "not_posted"
