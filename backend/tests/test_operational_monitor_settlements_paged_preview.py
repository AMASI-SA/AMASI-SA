"""Owner-only paginated monitor preview retains prior settled and missing items."""
import asyncio
from copy import deepcopy

import pytest

from operational_monitor_provider_receipt_batch import project_receipt_sample
from operational_monitor_provider_receipt_paging import _digest, PAGE_SIZE
from operational_monitor_provider_receipt_findings import project_one_provider_receipt
from operational_monitor_settlements_paged_preview import (
    FLAG, preview_owner_paged_settlement_findings,
)

OWNER = "owner"
GEN = "a" * 64
FLAGS = (
    FLAG,
    "MEZAN_MONITOR_PROVIDER_RECEIPT_PAGING_ENABLED",
    "MEZAN_MONITOR_PROVIDER_RECEIPT_READ_ENABLED",
    "MEZAN_MONITOR_SETTLEMENT_GENERATION_PREVIEW_ENABLED",
)


def enable(monkeypatch):
    for key in FLAGS:
        monkeypatch.setenv(key, "1")


def sample(i):
    row = dict(enabled=True, status="needs_review", coverage="partial",
               count=None, financial_posting_performed=False,
               receipt_recorded=True, provider="tamara", amount="95.00",
               currency="SAR", reason_code="receipt_duplicate")
    if i == 1:
        row.update(status="posted", statement_verified=True, journal_verified=True)
    return dict(receipt_id=f"receipt-{i:03d}", readback=row)


READINGS = [sample(i) for i in range(40)]
DIGEST = _digest(OWNER, [row["receipt_id"] for row in READINGS])


def page(offset):
    selected = deepcopy(READINGS[offset:offset + PAGE_SIZE])
    sample_row = project_receipt_sample(owner_id=OWNER, readings=selected)
    next_offset = offset + len(selected) if offset + len(READINGS) < offset + PAGE_SIZE else None
    return dict(**sample_row, status="page_inspected",
                source_reads_performed=True, manifest_digest=DIGEST,
                page_offset=offset, next_offset=next_offset,
                has_more=next_offset is not None,
                _verified_readings=selected)


def saved():
    old_voucher = project_one_provider_receipt(
        owner_id=OWNER, receipt_id="receipt-001",
        readback=dict(enabled=True, status="needs_review",
                      reason_code="receipt_duplicate", receipt_recorded=True,
                      provider="tamara", amount="95.00", currency="SAR"),
    )["findings"][0]
    rows = [
        dict(owner_id=OWNER, source_id="shipping:due", source_type="shipping",
             reference="shipping-order-1", status="not_posted",
             expected_effect="shipping_cost", reason_code="shipping_not_recorded"),
        dict(owner_id=OWNER, **old_voucher),
    ]
    return dict(enabled=True, status="verified_saved_generation",
                category="settlements", coverage="partial",
                count=None, observed_count=2, recorded_prior_rows=2,
                generation=GEN, rows=rows, source_reads_performed=False,
                monitor_projection_reads_performed=True,
                financial_posting_performed=False,
                eligible_for_independent_category_publication=False)


def run(auth=None):
    if auth is None:
        async def auth():
            return OWNER
    return asyncio.run(preview_owner_paged_settlement_findings(
        None, owner_id=OWNER, bound_owner_id=OWNER,
        authorize_owner=auth, expected_generation=GEN,
    ))


@pytest.mark.parametrize("disabled", FLAGS)
def test_independent_disabled_switch_cannot_query_original_source(monkeypatch, disabled):
    enable(monkeypatch)
    monkeypatch.delenv(disabled)
    result = run()
    assert result["enabled"] is False and result["coverage"] == "unavailable"
    assert result["count"] is None and result["source_reads_performed"] is False


def test_40_receipts_assembled_into_review_only_preview_without_erasing_prior(monkeypatch):
    import operational_monitor_settlements_paged_preview as module
    enable(monkeypatch)
    old, pieces = saved(), [page(0), page(25)]
    pristine = deepcopy((old, pieces))
    observed = {"saved": 0, "pages": []}

    async def source(db, **kwargs):
        observed["saved"] += 1
        return deepcopy(old)

    async def receipts(db, **kwargs):
        observed["pages"].append(kwargs["offset"])
        return deepcopy(pieces[len(observed["pages"]) - 1])

    monkeypatch.setattr(module, "read_exact_saved_settlement_generation", source)
    monkeypatch.setattr(module, "_read_private_receipt_page", receipts)
    result = run()
    assert observed == {"saved": 2, "pages": [0, 25]}
    assert (old, pieces) == pristine
    assert result["status"] == "preview_only" and result["coverage"] == "partial"
    assert result["count"] is None and result["inspected_receipts"] == 40
    assert result["newly_observed_count"] == 39
    assert result["observed_count"] == 41
    assert result["resolved_count"] == 0 and not result["resolved_evidence"]
    assert any(x["source_id"] == "shipping:due" for x in result["findings"])
    assert any(x["reference"] == "receipt-001"
               and x["status"] == "needs_review" for x in result["findings"])
    assert not result["eligible_for_independent_category_publication"]
    assert not result["financial_posting_performed"]
    assert "_verified_readings" not in result


@pytest.mark.parametrize("fault,reason", [
    ("prior_unavailable", "paged_settlement_saved_generation_unavailable"),
    ("second_generation_changed", "paged_settlement_generation_changed"),
    ("first_page_unavailable", "paged_settlement_receipt_source_unavailable"),
    ("second_page_bad_digest", "paged_settlement_manifest_changed"),
    ("zero_progress", "paged_settlement_invalid_continuation"),
])
def test_missing_or_changing_sources_do_not_generate_monitor_rows(monkeypatch, fault, reason):
    import operational_monitor_settlements_paged_preview as module
    enable(monkeypatch)
    reads = {"old": 0, "page": 0}

    async def source(db, **kwargs):
        reads["old"] += 1
        result = deepcopy(saved())
        if fault == "prior_unavailable":
            result["status"] = "source_unavailable"
        if fault == "second_generation_changed" and reads["old"] == 2:
            result["rows"][0]["reason_code"] = "changed"
        return result

    async def receipts(db, **kwargs):
        reads["page"] += 1
        result = page(0 if reads["page"] == 1 else 25)
        if fault == "first_page_unavailable":
            result["status"] = "source_unavailable"
        if fault == "second_page_bad_digest" and reads["page"] == 2:
            result["manifest_digest"] = "b" * 64
        if fault == "zero_progress" and reads["page"] == 1:
            result["next_offset"] = 0
        return result

    monkeypatch.setattr(module, "read_exact_saved_settlement_generation", source)
    monkeypatch.setattr(module, "_read_private_receipt_page", receipts)
    out = run()
    assert out["coverage"] == "unavailable" and out["status"] == "source_unavailable"
    assert out["reason_code"] == reason
    assert out["count"] is None and out["findings"] == []
    assert not out["financial_posting_performed"]


def test_owner_revoked_after_reads_never_authorizes_preview(monkeypatch):
    import operational_monitor_settlements_paged_preview as module
    enable(monkeypatch)
    async def source(db, **kwargs):
        return saved()
    async def receipts(db, **kwargs):
        return page(kwargs["offset"])
    monkeypatch.setattr(module, "read_exact_saved_settlement_generation", source)
    monkeypatch.setattr(module, "_read_private_receipt_page", receipts)
    calls = []
    async def auth():
        calls.append(True)
        return OWNER if len(calls) == 1 else "revoked"
    with pytest.raises(PermissionError):
        run(auth)


@pytest.mark.parametrize("owner,bound,gen", [
    ("owner", "foreign", GEN), ("", "", GEN), ("owner", "owner", "invalid"),
])
def test_invalid_scope_refused_before_database_opened(monkeypatch, owner, bound, gen):
    enable(monkeypatch)
    async def auth():
        return OWNER
    with pytest.raises(ValueError):
        asyncio.run(preview_owner_paged_settlement_findings(
            None, owner_id=owner, bound_owner_id=bound,
            authorize_owner=auth, expected_generation=gen,
        ))
