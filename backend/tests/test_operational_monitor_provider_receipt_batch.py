"""A receipt sample cannot become a full merchant ledger or overwrite other alerts."""
from copy import deepcopy
import pytest

from operational_monitor_provider_receipt_batch import (
    MAX_RECEIPTS, project_receipt_sample, inspect_provider_receipt_sample,
)
from operational_monitor_snapshot_publisher import normalize

OWNER = "owner"


def readback(status, **changes):
    row = dict(enabled=True, status=status, count=None, coverage="partial",
               financial_posting_performed=False, receipt_recorded=True,
               provider="tamara", currency="SAR", amount="9500.00",
               statement_verified=status == "posted", journal_verified=status == "posted")
    row.update(changes)
    return row


def item(ident, row):
    return {"receipt_id": ident, "readback": row}


def test_one_partial_batch_preserves_other_sources_and_never_certifies_counts():
    data = [item("voucher-a", readback("posted")),
            item("voucher-b", readback("needs_review", reason_code="receipt_duplicate")),
            item("voucher-c", readback("linked", statement_verified=True, journal_verified=None)),
            item("voucher-d", readback("waiting_statement"))]
    snapshot = deepcopy(data)
    result = project_receipt_sample(owner_id=OWNER, readings=data)
    assert data == snapshot
    assert result["category"] == "settlements" and result["coverage"] == "partial"
    assert result["count"] is None and result["inspected_receipts"] == 4
    assert result["observed_count"] == 2
    assert [row["status"] for row in result["findings"]] == ["needs_review", "pending_settlement"]
    assert result["financial_posting_performed"] is False
    assert result["source_full_inventory_verified"] is False
    assert result["eligible_for_independent_category_publication"] is False
    # Compatible with the existing immutable projection schema, but MUST be
    # combined with unrelated findings by a separately reviewed collector.
    proof = dict(owner_id=OWNER, category="settlements",
                 observed_at="2026-12-14T09:00:00+03:00",
                 source_complete=False, effects_complete=False, source_available=True,
                 source_digest="a" * 64, effects_digest="b" * 64)
    normalized = normalize(proof, result["findings"])
    assert normalized["header"]["coverage"] == "partial"
    assert normalized["header"]["count"] == 2


def test_empty_sample_does_not_certify_zero_receipts_or_missing_journals():
    result = project_receipt_sample(owner_id=OWNER, readings=[])
    assert result["findings"] == [] and result["observed_count"] == 0
    assert result["count"] is None and not result["source_full_inventory_verified"]
    assert not result["eligible_for_independent_category_publication"]


@pytest.mark.parametrize("change", [
    {"enabled": False}, {"financial_posting_performed": True}, {"count": 0},
    {"count": 1}, {"coverage": "complete"}, {"coverage": "unavailable"},
])
def test_untrusted_or_disabled_individual_readbacks_are_not_reconciled(change):
    with pytest.raises(ValueError, match="unverified provider receipt readback"):
        project_receipt_sample(owner_id=OWNER,
            readings=[item("voucher", readback("posted", **change))])


def test_duplicate_sample_receipt_ids_do_not_replace_or_hide_either_source():
    with pytest.raises(ValueError, match="identity invalid"):
        project_receipt_sample(owner_id=OWNER,
            readings=[item("same", readback("posted")),
                      item("same", readback("needs_review", reason_code="receipt_duplicate"))])


@pytest.mark.parametrize("id_value", ["", " x ", "x" * 161, 7, None, "\nprivate"])
def test_invalid_source_reference_is_not_dropped_silently(id_value):
    with pytest.raises(ValueError, match="identity invalid"):
        project_receipt_sample(owner_id=OWNER,
            readings=[item(id_value, readback("needs_review"))])


def test_source_item_privacy_and_owner_scoping():
    sample = [item("receipt-1", readback("needs_review", reason_code="receipt_duplicate",
              message="SECRET-BANK-NOTE", telephone="SECRET-PHONE"))]
    a = project_receipt_sample(owner_id=OWNER, readings=sample)
    b = project_receipt_sample(owner_id="another-owner", readings=sample)
    assert "SECRET" not in repr(a)
    assert a["findings"][0]["source_id"] != b["findings"][0]["source_id"]


def test_bounded_sample_fails_closed_instead_of_truncating():
    cases = [item(f"receipt-{x}", readback("posted")) for x in range(MAX_RECEIPTS + 1)]
    with pytest.raises(ValueError, match="bounds invalid"):
        project_receipt_sample(owner_id=OWNER, readings=cases)


@pytest.mark.asyncio
async def test_batch_flags_disabled_never_open_any_source(monkeypatch):
    monkeypatch.delenv("MEZAN_MONITOR_PROVIDER_RECEIPT_BATCH_ENABLED", raising=False)
    monkeypatch.delenv("MEZAN_MONITOR_PROVIDER_RECEIPT_READ_ENABLED", raising=False)
    result = await inspect_provider_receipt_sample(
        None, owner_id="owner", bound_owner_id="owner", authorize_owner=None)
    assert result["coverage"] == "unavailable" and result["count"] is None
    assert result["source_reads_performed"] is False
    assert result["eligible_for_independent_category_publication"] is False
