"""Read-only regression checks for monitoring after Codex repair posts money."""
from copy import deepcopy

import pytest

from operational_monitor_post_repair_readback import (
    recheck_after_writer_repair, recheck_native_payment_after_repair,
)

OWNER = "amasi"
OID = "123"
NUMBER = "451"
REF = "CAPTURE-1"
AS_OF = "2026-12-13T11:00:00+03:00"


def old(**change):
    item = {
        "owner_id": OWNER, "source_id": "salla-native-payment:" + OID,
        "expected_effect": "capture:" + REF, "reference": NUMBER,
        "amount": "300.00", "currency": "SAR", "status": "not_posted",
    }
    item.update(change)
    return item


def fresh(**change):
    effect = {
        **old(), "state": "committed", "alternative_paths_clear": True,
    }
    effect.update(change)
    return effect


def generic(previous=None, current=None, **kwargs):
    options = dict(
        owner_id=OWNER, prior_finance_revision=7, current_finance_revision=8,
        original_eligibility_verified=True, source_complete=True,
        recorded_complete=True, alternative_paths_complete=True,
        current_snapshot_verified=True,
    )
    options.update(kwargs)
    return recheck_after_writer_repair(
        [old()] if previous is None else previous,
        [fresh()] if current is None else current,
        **options
    )


def test_old_missing_payment_is_resolved_when_new_real_committed_effect_matches():
    result = generic()
    assert result["resolved_count"] == 1
    assert result["open_findings"] == []
    assert result["resolved_findings"][0]["reason_code"] == "committed_effect_found_after_repair"
    assert result["financial_posting_performed"] is False


def test_generic_readback_does_not_mutate_original_evidence():
    previous, current = old(), fresh()
    before = deepcopy((previous, current))
    generic([previous], [current])
    assert (previous, current) == before


@pytest.mark.parametrize("change", [
    {"amount": "299.00"}, {"currency": "USD"}, {"reference": "OTHER"},
])
def test_mismatched_post_repair_amount_currency_or_reference_is_review_not_resolved(change):
    assert generic(current=[fresh(**change)])["open_findings"][0]["status"] == "needs_review"


def test_duplicate_committed_entries_never_resolve_or_hide_old_missing():
    result = generic(current=[fresh(), fresh()])
    assert result["open_findings"][0]["reason_code"] == "post_repair_duplicate_or_conflicted_effect"


def test_marker_alone_is_not_real_money_effect():
    assert generic(current=[])["open_findings"][0]["status"] == "not_posted"


def test_posting_recovery_pending_or_reversed_is_not_a_committed_effect():
    for state in ("pending", "reversed", "conflicted"):
        result = generic(current=[fresh(state=state)])
        assert result["open_findings"][0]["reason_code"] == "post_repair_effect_pending_reversed_or_conflicted"


@pytest.mark.parametrize("flag", [
    "source_complete", "recorded_complete", "alternative_paths_complete",
    "original_eligibility_verified",
])
def test_stale_or_uncertified_financial_inventory_never_claims_definitive_missing(flag):
    assert generic(current=[], **{flag: False})["open_findings"][0]["status"] == "needs_review"


def test_old_snapshot_revision_cannot_certify_recovery():
    result = generic(current_finance_revision=7)
    assert result["open_findings"][0]["reason_code"] == "post_repair_financial_snapshot_stale"


def test_duplicate_alternative_path_requires_review():
    result = generic(current=[fresh(alternative_paths_clear=False)])
    assert result["open_findings"][0]["reason_code"] == "post_repair_alternative_paths_unverified"


def test_unverified_recorded_inventory_does_not_resolve_only_one_found_effect():
    result = generic(recorded_complete=False)
    assert result["open_findings"][0]["reason_code"] == "post_repair_effect_inventory_partial"


def test_untrusted_tenant_mismatch_rejected():
    with pytest.raises(ValueError):
        generic(current=[fresh(owner_id="other")])
    with pytest.raises(ValueError):
        generic(previous=[old(owner_id="other")])


def test_duplicate_prior_findings_rejected():
    with pytest.raises(ValueError):
        generic(previous=[old(), old()])


def test_zero_amount_conflicted_effect_is_review_instead_of_crash():
    result = generic(current=[fresh(amount="0.00", state="conflicted")])
    assert result["open_findings"][0]["status"] == "needs_review"


def native_order():
    return {
        "id": OID, "reference_id": NUMBER, "order_number": NUMBER,
        "created_at": "2026-12-10T08:00:00+03:00",
        "status": {"slug": "under_review"},
        "payment_method": "tamara",
        "amounts": {"total": {"amount": "300.00", "currency": "SAR"}},
        "payment": {
            "method": "tamara", "status": "paid",
            "paid_amount": {"amount": "300.00", "currency": "SAR"},
            "reference": REF, "paid_at": "2026-12-10T10:00:00+03:00",
        },
        "payment_methods": [{
            "payment_method": "tamara", "amount": "300.00",
            "currency": "SAR", "transaction_reference": REF,
        }],
    }


def transaction():
    return {
        "id": "transaction-1",
        "references": {"order_id": OID, "transaction": REF},
        "payment_method": {"slug": "tamara"},
        "status": {"slug": "paid"},
        "total": {"amount": "300.00", "currency": "SAR"},
        "paid_at": "2026-12-10T10:00:00+03:00",
    }


def state():
    return {
        "owner_id": OWNER, "status": "active", "revision": 8,
        "started_at": "2026-12-01T00:00:00+03:00",
        "engine": {"as_of": "2026-12-13T10:00:00+03:00",
                   "facts": {}, "obligations": {}, "provider_reports": {}},
        "movements": [], "customer_collections": [],
        "customer_returns": [], "customer_exchanges": [],
    }


def posted():
    data = state()
    data["engine"]["facts"]["capture:" + REF] = {
        "order_id": OID, "provider": "tamara", "amount": "300.00"}
    data["engine"]["obligations"]["provider:" + OID] = {
        "id": "provider:" + OID, "kind": "provider",
        "party_type": "provider", "party_id": "tamara", "currency": "SAR",
        "direction": "receivable", "confirmed": "300.00"}
    return data


def native(current=None, previous=None, **change):
    params = {
        "owner_id": OWNER, "order_id": OID, "order_number": NUMBER,
        "native_order": native_order(), "native_transactions": [transaction()],
        "current_state": posted() if current is None else current,
        "observed_at": AS_OF, "previous_finance_revision": 7,
        "owner_source_verified": True,
        "native_transactions_complete": True,
        "finance_snapshot_verified": True,
        "committed_effects_complete": True,
        "alternative_paths_complete": True,
        "existing_writer_eligibility_verified": True,
    }
    params.update(change)
    return recheck_native_payment_after_repair(
        old() if previous is None else previous, **params)


def test_real_native_codex_writer_facts_and_provider_obligation_resolve_old_missing():
    result = native()
    assert result["status"] == "resolved"
    assert result["open_findings"] == []
    assert result["resolved_findings"][0]["reason_code"] == "original_capture_committed_after_codex_repair"


def test_native_inbox_done_without_actual_capture_and_obligation_does_not_resolve():
    current = state()
    current["completed_webhook"] = {"state": "done", "effect": "posted"}
    assert native(current=current)["status"] == "not_posted"


def test_native_partial_payment_effect_needs_review():
    current = state()
    current["engine"]["facts"]["capture:" + REF] = {
        "order_id": OID, "provider": "tamara", "amount": "300.00"}
    assert native(current=current)["status"] == "partial_posting"


def test_native_new_manual_receipt_vetoes_fake_clean_capture():
    current = posted()
    current["customer_collections"] = [{
        "order_id": OID, "status": "pending", "reference": "MANUAL-1"}]
    result = native(current=current)
    assert result["status"] == "needs_review"
    assert result["resolved_findings"] == []


def test_native_current_snapshot_must_advance_after_prior_missing():
    assert native(previous_finance_revision=8)["status"] == "needs_review"


def test_native_original_capture_changed_requires_review():
    previous = old(amount="301.00")
    assert native(previous=previous)["reason_code"] == "post_repair_original_effect_identity_changed"


def test_native_posted_without_complete_alternative_paths_never_resolves():
    assert native(alternative_paths_complete=False)["status"] == "needs_review"


def test_native_readback_never_changes_posted_state():
    current = posted()
    before = deepcopy(current)
    native(current=current)
    assert current == before


@pytest.mark.parametrize("bad_owner", ["other", None])
def test_previous_native_finding_requires_the_same_saved_owner(bad_owner):
    with pytest.raises(ValueError, match="owner"):
        native(previous=old(owner_id=bad_owner))


def test_unbound_prior_provider_gap_cannot_be_closed_by_an_equal_payment():
    prior = old(status="partial_posting", expected_effect="provider:" + OID)
    result = native(previous=prior)
    assert result["status"] == "needs_review"
    assert result["resolved_findings"] == []


def _original_provider_gap():
    # Simulate the owner-scoped stored result of the initial classifier.
    data = posted()
    data["engine"]["obligations"] = {}
    finding = native(current=data)["open_findings"][0]
    assert finding["expected_effect"] == "provider:" + OID
    return {**finding, "owner_id": OWNER}


@pytest.mark.parametrize("changed", ["reference", "transaction_id", "paid_at", "provider"])
def test_equal_amount_replacement_does_not_close_the_original_provider_gap(changed):
    previous = _original_provider_gap()
    order, txn, current = native_order(), transaction(), posted()
    facts = current["engine"]["facts"]
    if changed == "reference":
        order["payment"]["reference"] = "replacement"
        order["payment_methods"][0]["transaction_reference"] = "replacement"
        txn["references"]["transaction"] = "replacement"
        facts["capture:replacement"] = facts.pop("capture:" + REF)
    elif changed == "transaction_id":
        txn["id"] = "replacement"
    elif changed == "paid_at":
        order["payment"]["paid_at"] = txn["paid_at"] = "2026-12-10T10:01:00+03:00"
    elif changed == "provider":
        order["payment_method"] = order["payment"]["method"] = "tabby"
        order["payment_methods"][0]["payment_method"] = "tabby"
        txn["payment_method"]["slug"] = "tabby"
        facts["capture:" + REF]["provider"] = "tabby"
        current["engine"]["obligations"]["provider:" + OID]["party_id"] = "tabby"
    current["revision"] = 9
    result = native(previous=previous, current=current, previous_finance_revision=8,
                    native_order=order, native_transactions=[txn])
    assert result["status"] == "needs_review"
    assert result["resolved_findings"] == []
    assert result["open_findings"][0]["expected_effect"] == "provider:" + OID


def test_original_provider_gap_resolves_only_against_the_same_transaction():
    previous = _original_provider_gap()
    current = posted()
    current["revision"] = 9
    txn = transaction()
    txn["paid_at"] = "2026-12-10T07:00:00Z"  # Same instant.
    result = native(previous=previous, current=current, previous_finance_revision=8,
                    native_transactions=[txn])
    assert result["status"] == "resolved"
    assert result["resolved_findings"][0]["case_id"] == previous["case_id"]
    assert "transaction-1" not in repr(result)


def test_malformed_transaction_never_closes_an_open_repair():
    result = native(native_transactions=[None])
    assert result["status"] == "needs_review" and not result["resolved_findings"]


def test_invalid_historical_amount_does_not_abort_payment_recheck():
    result = native(previous=old(amount="1e1000"))
    assert result["status"] == "needs_review" and not result["resolved_findings"]
