"""The complete settlement preview is read-only and strictly partial."""
import asyncio
from copy import deepcopy

import pytest

from operational_monitor_settlements_preview import (
    FLAG, preview_owner_settlement_receipt_findings,
)

OWNER = "owner"
GEN = "a" * 64
FLAGS = (
    FLAG,
    "MEZAN_MONITOR_SETTLEMENT_GENERATION_PREVIEW_ENABLED",
    "MEZAN_MONITOR_PROVIDER_RECEIPT_BATCH_ENABLED",
    "MEZAN_MONITOR_PROVIDER_RECEIPT_READ_ENABLED",
)


def prior_rows():
    return [
        {"owner_id": OWNER, "source_id": "shipping:other",
         "reference": "order-99", "source_type": "shipping",
         "expected_effect": "shipping_fee", "status": "not_posted",
         "reason_code": "shipping_not_recorded", "reason_label": "Shipping"},
    ]


def saved():
    return {
        "enabled": True, "status": "verified_saved_generation",
        "category": "settlements", "coverage": "partial", "count": None,
        "previous_coverage": "partial", "observed_count": 1,
        "recorded_prior_rows": 1, "generation": GEN,
        "rows": prior_rows(), "source_reads_performed": False,
        "monitor_projection_reads_performed": True,
        "financial_posting_performed": False,
        "eligible_for_independent_category_publication": False,
    }


def sample(*, problem=None):
    readings = [{
        "receipt_id": "voucher-1",
        "readback": {
            "enabled": True, "status": "needs_review",
            "reason_code": "posted_receipt_journal_evidence_absent",
            "receipt_recorded": True, "provider": "tamara", "amount": "9500.00",
            "currency": "SAR", "coverage": "partial", "count": None,
            "financial_posting_performed": False,
        },
    }]
    result = {
        "enabled": True, "status": "sampled",
        "category": "settlements", "coverage": "partial", "count": None,
        "observed_count": 1, "inspected_receipts": 1, "findings": [],
        "source_reads_performed": True,
        "source_full_inventory_verified": False,
        "financial_posting_performed": False,
        "eligible_for_independent_category_publication": False,
        "sample_identity_digest": "b" * 64, "_verified_readings": readings,
    }
    if problem is not None:
        result.update(problem)
    return result


def enable(monkeypatch):
    for name in FLAGS:
        monkeypatch.setenv(name, "1")


def run():
    async def auth():
        return OWNER
    return asyncio.run(preview_owner_settlement_receipt_findings(
        None, owner_id=OWNER, bound_owner_id=OWNER,
        expected_generation=GEN, authorize_owner=auth,
    ))


@pytest.mark.parametrize("missing", FLAGS)
def test_each_disabled_gate_does_not_access_any_db(monkeypatch, missing):
    enable(monkeypatch)
    monkeypatch.delenv(missing)
    result = run()
    assert result["enabled"] is False
    assert result["coverage"] == "unavailable"
    assert result["count"] is None and result["observed_count"] is None
    assert result["source_reads_performed"] is False


@pytest.mark.parametrize("owner,bound,generation", [
    ("owner", "another", GEN), ("", "", GEN),
    ("owner", "owner", "invalid"),
])
def test_invalid_request_rejected_before_any_external_read(monkeypatch, owner, bound, generation):
    enable(monkeypatch)
    with pytest.raises(ValueError, match="scope invalid"):
        asyncio.run(preview_owner_settlement_receipt_findings(
            None, owner_id=owner, bound_owner_id=bound,
            expected_generation=generation, authorize_owner=lambda: OWNER,
        ))


def test_verified_double_read_preserves_unrelated_saved_alerts(monkeypatch):
    import operational_monitor_settlements_preview as preview
    enable(monkeypatch)
    saved_source, receipt_source = saved(), sample()
    original = deepcopy((saved_source, receipt_source))
    calls = {"old": 0, "receipts": 0}

    async def read_saved(db, **kwargs):
        calls["old"] += 1
        return deepcopy(saved_source)

    async def read_receipts(db, **kwargs):
        calls["receipts"] += 1
        return deepcopy(receipt_source)

    monkeypatch.setattr(preview, "read_exact_saved_settlement_generation", read_saved)
    monkeypatch.setattr(preview, "_inspect_owner_receipt_readbacks", read_receipts)
    outcome = run()
    assert calls == {"old": 2, "receipts": 2}
    assert original == (saved_source, receipt_source)
    assert outcome["status"] == "preview_only"
    assert outcome["coverage"] == "partial" and outcome["count"] is None
    assert outcome["observed_count"] == 2
    assert outcome["findings"][0]["source_id"] == "shipping:other"
    assert outcome["findings"][1]["amount"] == "9500.00"
    assert outcome["source_reads_performed"] is True
    assert outcome["monitor_projection_reads_performed"] is True
    assert outcome["eligible_for_independent_category_publication"] is False
    assert outcome["financial_posting_performed"] is False
    assert "_verified_readings" not in outcome
    assert "bank_message" not in repr(outcome)


@pytest.mark.parametrize("variant,expected_reason", [
    ("generation_changed", "settlement_prior_generation_changed"),
    ("receipt_changed", "settlement_receipt_sample_changed_during_read"),
    ("prior_unavailable", "settlement_prior_generation_unavailable"),
    ("receipt_unavailable", "settlement_receipt_sample_unavailable"),
])
def test_unstable_sources_never_create_a_new_monitor_header(monkeypatch, variant, expected_reason):
    import operational_monitor_settlements_preview as preview
    enable(monkeypatch)
    counts = {"old": 0, "sample": 0}

    async def read_saved(db, **kwargs):
        counts["old"] += 1
        value = deepcopy(saved())
        if variant == "prior_unavailable":
            value["status"] = "source_unavailable"
        if variant == "generation_changed" and counts["old"] == 2:
            value["rows"][0]["reason_code"] = "changed"
        return value

    async def read_receipts(db, **kwargs):
        counts["sample"] += 1
        value = deepcopy(sample())
        if variant == "receipt_unavailable":
            value["status"] = "source_unavailable"
        if variant == "receipt_changed" and counts["sample"] == 2:
            value["_verified_readings"][0]["readback"]["amount"] = "9501.00"
        return value

    monkeypatch.setattr(preview, "read_exact_saved_settlement_generation", read_saved)
    monkeypatch.setattr(preview, "_inspect_owner_receipt_readbacks", read_receipts)
    outcome = run()
    assert outcome["status"] == "source_unavailable"
    assert outcome["reason_code"] == expected_reason
    assert outcome["count"] is None and outcome["observed_count"] is None
    assert outcome["findings"] == [] and not outcome["financial_posting_performed"]


def test_owner_revocation_after_source_reads_prevents_preview(monkeypatch):
    import operational_monitor_settlements_preview as preview
    enable(monkeypatch)
    async def read_saved(db, **kwargs):
        return deepcopy(saved())
    async def read_receipts(db, **kwargs):
        return deepcopy(sample())
    monkeypatch.setattr(preview, "read_exact_saved_settlement_generation", read_saved)
    monkeypatch.setattr(preview, "_inspect_owner_receipt_readbacks", read_receipts)
    calls = []
    async def auth():
        calls.append(True)
        return OWNER if len(calls) == 1 else "revoked"
    with pytest.raises(PermissionError):
        asyncio.run(preview_owner_settlement_receipt_findings(
            None, owner_id=OWNER, bound_owner_id=OWNER,
            expected_generation=GEN, authorize_owner=auth,
        ))
