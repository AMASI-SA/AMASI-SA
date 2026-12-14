"""Monitor snapshots must preserve every other exception after Codex repair."""
from copy import deepcopy

import pytest

from operational_monitor_post_repair_merge import merge_verified_post_repair_readbacks

GEN = "a" * 64


def previous(source="salla-native-payment:123", effect="capture:CAP-1",
             reference="451", status="not_posted"):
    return {
        "owner_id": "amasi", "source_id": source,
        "expected_effect": effect, "reference": reference, "status": status,
        "reason_code": "verified_native_provider_capture_effect_missing",
        "reason_label": "مستحق لم يسجل", "amount": "300.00", "currency": "SAR",
        "customer_phone": "PRIVATE_NOT_FOR_MONITOR",
    }


def resolved():
    return {
        "status": "resolved", "open_findings": [],
        "resolved_findings": [{
            "source_id": "salla-native-payment:123", "reference": "451",
            "expected_effect": "capture:CAP-1", "status": "resolved",
        }],
    }


def case(outcome=None):
    return {
        "source_id": "salla-native-payment:123",
        "expected_effect": "capture:CAP-1", "reference": "451",
        "readback": resolved() if outcome is None else outcome,
    }


def merge(rows=None, repairs=None, **extra):
    old = [previous(), previous("shipping:other", "shipping_fee", "999")]
    if rows is not None:
        old = rows
    kw = {
        "owner_id": "amasi", "category": "order_payments",
        "expected_generation": GEN, "read_generation": GEN,
        "expected_row_count": len(old),
    }
    kw.update(extra)
    return merge_verified_post_repair_readbacks(
        old, [case()] if repairs is None else repairs, **kw)


def test_resolved_old_capture_disappears_but_unrelated_missing_shipping_remains():
    result = merge()
    assert result["observed_count"] == 1
    assert result["findings"][0]["source_id"] == "shipping:other"
    assert result["resolved_count"] == 1
    assert result["coverage"] == "partial"
    assert result["count"] is None
    assert result["financial_posting_performed"] is False


def test_original_old_monitor_rows_are_never_mutated():
    rows = [previous(), previous("shipping:other", "shipping_fee", "999")]
    old = deepcopy(rows)
    merge(rows=rows)
    assert rows == old


def test_no_resolved_entries_never_removes_other_monitor_findings():
    result = merge(repairs=[])
    assert result["observed_count"] == 2
    assert result["resolved_count"] == 0


def test_post_repair_pending_verification_stays_visible():
    readback = {
        "status": "needs_review", "resolved_findings": [],
        "open_findings": [{
            "source_id": "salla-native-payment:123", "reference": "451",
            "status": "needs_review", "reason_code": "post_repair_effect_inventory_partial",
        }],
    }
    result = merge(repairs=[case(readback)])
    assert result["observed_count"] == 2
    assert result["findings"][0]["status"] == "needs_review"


def test_partial_capture_does_not_hide_missing_provider_obligation():
    readback = {
        "status": "partial_posting", "resolved_findings": [],
        "open_findings": [{
            "source_id": "salla-native-payment:123", "reference": "451",
            "status": "partial_posting", "expected_effect": "provider:123",
            "reason_code": "verified_native_provider_capture_effect_missing",
        }],
    }
    result = merge(repairs=[case(readback)])
    assert result["findings"][0]["status"] == "partial_posting"
    assert result["findings"][0]["expected_effect"] == "provider:123"


def test_stale_partial_readback_for_old_missing_cannot_stay_not_posted():
    readback = {
        "status": "needs_review", "reason_code": "post_repair_financial_snapshot_stale",
        "resolved_findings": [],
        "open_findings": [{
            "source_id": "salla-native-payment:123", "reference": "451",
            "status": "not_posted",
        }],
    }
    result = merge(repairs=[case(readback)])
    assert result["findings"][0]["status"] == "needs_review"


@pytest.mark.parametrize("override", [
    {"expected_row_count": 3},
    {"read_generation": "b" * 64},
    {"expected_generation": "bad"},
])
def test_incomplete_or_changing_generation_cannot_erase_existing_cases(override):
    with pytest.raises(ValueError):
        merge(**override)


def test_bad_owner_row_rejected():
    row = previous()
    row["owner_id"] = "other"
    with pytest.raises(ValueError):
        merge(rows=[row])


def test_duplicate_original_effect_rows_rejected():
    with pytest.raises(ValueError):
        merge(rows=[previous(), previous()])


def test_recovery_without_corresponding_existing_case_cannot_delete_anything():
    with pytest.raises(ValueError):
        merge(repairs=[{**case(), "reference": "another"}])


def test_recovery_with_wrong_financial_reference_must_be_reviewed():
    wrong = resolved()
    wrong["resolved_findings"][0]["reference"] = "another"
    with pytest.raises(ValueError):
        merge(repairs=[case(wrong)])


def test_resolved_and_open_at_same_time_rejected():
    wrong = resolved()
    wrong["open_findings"] = [{
        "source_id": "salla-native-payment:123", "reference": "451",
        "status": "needs_review",
    }]
    with pytest.raises(ValueError):
        merge(repairs=[case(wrong)])


def test_duplicate_repair_tasks_rejected():
    with pytest.raises(ValueError):
        merge(repairs=[case(), case()])


def test_private_customer_info_never_exposed_in_merged_monitor_snapshot():
    result = merge()
    assert "PRIVATE_NOT_FOR_MONITOR" not in repr(result)


@pytest.mark.parametrize("case_id", [None, "b" * 64])
def test_same_order_and_effect_cannot_clear_a_different_native_payment_case(case_id):
    prior = {**previous(), "case_id": "a" * 64}
    outcome = resolved()
    if case_id is not None:
        outcome["resolved_findings"][0]["case_id"] = case_id
    with pytest.raises(ValueError, match="match prior exception"):
        merge(rows=[prior], repairs=[case(outcome)])


def test_unbound_provider_only_repair_cannot_clear_a_legacy_case():
    task = case()
    task["expected_effect"] = "provider:123"
    task["readback"]["resolved_findings"][0]["expected_effect"] = "provider:123"
    with pytest.raises(ValueError, match="match prior exception"):
        merge(rows=[previous(effect="provider:123")], repairs=[task])
