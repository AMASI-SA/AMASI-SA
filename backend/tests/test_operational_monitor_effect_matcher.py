"""Synthetic tests: this comparator cannot create or block any accounting entry."""
import pytest

from operational_monitor_effect_matcher import match_verified_events

OWNER = "ownerA"
def event(id, effects, *, eligibility="eligible", proof_complete=True):
    return {"owner_id": OWNER, "source_id": id, "reference": id,
            "source_type": "verified-order", "eligibility": eligibility,
            "proof_complete": proof_complete, "expected_effects": effects}

def posted(id, effect, *, state="committed", owner_id=OWNER):
    return {"owner_id": owner_id, "source_id": id, "effect": effect, "state": state}


def test_missing_never_attempted_event_is_discovered():
    result = match_verified_events([event("o-1", ["sale"])], [], owner_id=OWNER, source_complete=True, recorded_complete=True)
    assert result["count"] == 1
    assert result["findings"][0]["status"] == "not_posted"
    assert result["financial_posting_performed"] is False


def test_existing_posted_entry_is_not_reported_as_missing():
    result = match_verified_events([event("o-1", ["sale"])],
        [posted("o-1", "sale")], owner_id=OWNER, source_complete=True, recorded_complete=True)
    assert result["coverage"] == "complete"
    assert result["count"] == 0
    assert result["findings"] == []


def test_partial_multi_effect_event_reports_only_missing_effect():
    result = match_verified_events([event("o-1", ["sale", "commission"])],
        [posted("o-1", "sale")], owner_id=OWNER, source_complete=True, recorded_complete=True)
    assert result["count"] == 1
    assert result["findings"][0]["expected_effect"] == "commission"
    assert result["findings"][0]["status"] == "partial_posting"


def test_driver_receipt_waiting_approval_is_not_failed_posting():
    result = match_verified_events([event("r-1", [], eligibility="pending_approval")],
        [], owner_id=OWNER, source_complete=True, recorded_complete=True)
    assert result["count"] == 1
    assert result["findings"][0]["status"] == "awaiting_approval"
    assert result["findings"][0]["reason_code"] == "receipt_requires_approval"


def test_unknown_source_never_produces_zero_missing_items():
    result = match_verified_events([event("o-2", ["sale"], eligibility="unknown")],
        [], owner_id=OWNER, source_complete=True, recorded_complete=True)
    assert result["coverage"] == "partial"
    assert result["count"] is None
    assert result["findings"][0]["status"] == "source_unavailable"


def test_explicit_incomplete_inventory_stays_partial_even_if_no_missing():
    result = match_verified_events([event("o-1", ["sale"])],
        [posted("o-1", "sale")], owner_id=OWNER, source_complete=False, recorded_complete=True)
    assert result["count"] is None
    assert result["observed_count"] == 0


def test_non_eligible_event_never_claimed_due():
    result = match_verified_events([event("o-1", ["sale"], eligibility="not_due")],
        [], owner_id=OWNER, source_complete=True, recorded_complete=True)
    assert result["count"] == 0


def test_duplicate_posted_effect_is_flagged_for_review_not_success():
    result = match_verified_events([event("o-1", ["sale"])],
        [posted("o-1", "sale"), posted("o-1", "sale")],
        owner_id=OWNER, source_complete=True, recorded_complete=True)
    assert result["count"] == 1
    assert result["findings"][0]["status"] == "needs_review"


def test_merchant_mismatch_and_ambiguous_original_ids_fail_closed():
    with pytest.raises(ValueError, match="scope"):
        match_verified_events([event("o-1", ["sale"])],
            [posted("o-1", "sale", owner_id="foreign")],
            owner_id=OWNER, source_complete=True, recorded_complete=True)
    with pytest.raises(ValueError, match="duplicate"):
        match_verified_events([event("o-1", ["sale"]), event("o-1", ["sale"])],
            [], owner_id=OWNER, source_complete=True, recorded_complete=True)


def test_a_failed_attempt_is_not_equivalent_to_committed_entry():
    result = match_verified_events([event("o-1", ["sale"])],
        [posted("o-1", "sale", state="failed")],
        owner_id=OWNER, source_complete=True, recorded_complete=True)
    assert result["count"] == 1
    assert result["findings"][0]["status"] == "not_posted"


def test_missing_original_order_without_full_saved_effect_inventory_is_only_review():
    result=match_verified_events(
        [event("o-1",["sale"])],[],owner_id=OWNER,source_complete=True)
    assert result["coverage"]=="partial"
    assert result["count"] is None
    assert result["recorded_inventory_complete"] is False
    assert result["findings"][0]["status"]=="needs_review"
    assert result["findings"][0]["reason_code"]=="recorded_effect_inventory_unverified"
    assert result["financial_posting_performed"] is False


def test_incomplete_ledger_cannot_label_partial_posting_just_because_sale_exists():
    result=match_verified_events(
        [event("o-1",["sale","commission"])],
        [posted("o-1","sale")],owner_id=OWNER,source_complete=True)
    assert result["coverage"]=="partial"
    assert result["findings"][0]["status"]=="needs_review"
    assert result["findings"][0]["expected_effect"]=="commission"


def test_complete_saved_effect_inventory_can_flag_never_attempted_source_even_with_partial_global_source_scan():
    result=match_verified_events(
        [event("o-1",["sale"])],[],owner_id=OWNER,
        source_complete=False,recorded_complete=True)
    assert result["coverage"]=="partial"
    assert result["count"] is None
    assert result["findings"][0]["status"]=="not_posted"
    assert result["source_full_inventory_verified"] is False


def test_only_real_boolean_coverage_attestation_is_accepted():
    with pytest.raises(ValueError,match="booleans"):
        match_verified_events([],[],owner_id=OWNER,
                              source_complete=True,recorded_complete=1)
