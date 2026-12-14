"""Read-only paginated receipt coverage does not create financial certainty."""
import asyncio
from copy import deepcopy

import pytest

from operational_monitor_provider_receipt_paging import (
    FLAG, HEX, MAX_MANIFEST, PAGE_SIZE, _digest,
    assemble_verified_receipt_pages, inspect_provider_receipt_page,
)
from operational_monitor_provider_receipt_batch import project_receipt_sample

OWNER = "owner"


def reading(i):
    return dict(receipt_id=f"voucher-{i:04d}", readback={
        "enabled": True, "coverage": "partial", "count": None,
        "financial_posting_performed": False,
        "status": "needs_review", "reason_code": "receipt_duplicate",
        "receipt_recorded": True, "provider": "tamara",
        "amount": "9500.00", "currency": "SAR",
    })


def page(all_readings, offset):
    ids = [x["receipt_id"] for x in all_readings]
    selected = deepcopy(all_readings[offset:offset + PAGE_SIZE])
    evidence = project_receipt_sample(owner_id=OWNER, readings=selected)
    next_offset = offset + len(selected) if offset + len(selected) < len(ids) else None
    return {
        **evidence,
        "status": "page_inspected", "source_reads_performed": True,
        "manifest_digest": _digest(OWNER, ids),
        "page_offset": offset, "next_offset": next_offset,
        "has_more": next_offset is not None,
        "_verified_readings": selected,
    }


def test_two_complete_pages_preserve_all_40_receipts_without_claiming_full_coverage():
    records = [reading(i) for i in range(40)]
    result = assemble_verified_receipt_pages(
        [page(records, 0), page(records, 25)], owner_id=OWNER,
    )
    assert result["inspected_receipts"] == result["observed_count"] == 40
    assert len({x["source_id"] for x in result["findings"]}) == 40
    assert result["coverage"] == "partial" and result["count"] is None
    assert result["eligible_for_independent_category_publication"] is False
    assert result["source_full_inventory_verified"] is False
    assert result["financial_posting_performed"] is False
    assert "_verified_readings" not in result


def test_page_exactly_25_and_empty_manifest_remain_partial():
    exact = [reading(i) for i in range(25)]
    assert assemble_verified_receipt_pages([page(exact, 0)], owner_id=OWNER)["inspected_receipts"] == 25
    empty = assemble_verified_receipt_pages([page([], 0)], owner_id=OWNER)
    assert empty["inspected_receipts"] == 0 and empty["observed_count"] == 0
    assert empty["count"] is None and not empty["source_full_inventory_verified"]


@pytest.mark.parametrize("fault", [
    "missing_page", "duplicate_page", "wrong_page_offset",
    "source_changed", "changed_readback", "untrusted_complete",
    "untrusted_count", "missing_termination", "wrong_owner",
])
def test_missing_or_changed_page_cannot_be_misreported_as_complete(fault):
    readings = [reading(i) for i in range(40)]
    original, last = page(readings, 0), page(readings, 25)
    if fault == "missing_page":
        pieces = [original]
    elif fault == "duplicate_page":
        pieces = [original, original]
    else:
        pieces = [original, last]
        if fault == "wrong_page_offset":
            last["page_offset"] = 24
        elif fault == "source_changed":
            last["manifest_digest"] = "b" * 64
        elif fault == "changed_readback":
            last["_verified_readings"][0]["readback"]["amount"] = "9400.00"
        elif fault == "untrusted_complete":
            last["source_full_inventory_verified"] = True
        elif fault == "untrusted_count":
            last["count"] = 40
        elif fault == "missing_termination":
            last["has_more"] = True
    with pytest.raises(ValueError):
        assemble_verified_receipt_pages(pieces, owner_id="foreign" if fault == "wrong_owner" else OWNER)


def test_22_page_manifest_is_rejected_without_dropping_tail():
    # The 512-record cap permits at most 21 pages of 25 receipts.
    readings = [reading(i) for i in range(526)]
    pages = [page(readings, offset) for offset in range(0, len(readings), PAGE_SIZE)]
    with pytest.raises(ValueError, match="bounds invalid"):
        assemble_verified_receipt_pages(pages, owner_id=OWNER)


@pytest.mark.parametrize("offset,signature", [
    (True, None), (-1, None), (1, None),
    (0, "not-a-digest"), (1, "bad"),
])
def test_invalid_continuation_rejected_before_any_source_read(monkeypatch, offset, signature):
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setenv("MEZAN_MONITOR_PROVIDER_RECEIPT_READ_ENABLED", "1")
    async def auth():
        return OWNER
    with pytest.raises(ValueError, match="continuation invalid"):
        asyncio.run(inspect_provider_receipt_page(
            None, owner_id=OWNER, bound_owner_id=OWNER, authorize_owner=auth,
            offset=offset, expected_manifest_digest=signature,
        ))


def test_disabled_paging_does_not_open_database_or_announce_zero(monkeypatch):
    monkeypatch.delenv(FLAG, raising=False)
    result = asyncio.run(inspect_provider_receipt_page(
        None, owner_id=OWNER, bound_owner_id=OWNER, authorize_owner=None,
    ))
    assert result["status"] == "source_unavailable"
    assert result["count"] is None and result["observed_count"] is None
    assert result["source_reads_performed"] is False
    assert result["next_offset"] is None
    assert result["eligible_for_independent_category_publication"] is False
    assert "_verified_readings" not in result
