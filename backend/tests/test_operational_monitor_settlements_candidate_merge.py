"""A partial receipt scan must not erase unrelated monitoring findings."""
from copy import deepcopy

import pytest

from operational_monitor_provider_receipt_findings import project_one_provider_receipt
from operational_monitor_settlements_candidate_merge import merge_receipt_sample_candidate
from operational_monitor_snapshot_publisher import normalize

OWNER = "owner"
GEN = "a" * 64


def saved(ident, reason="journal_not_recorded", status="needs_review"):
    row = project_one_provider_receipt(
        owner_id=OWNER, receipt_id=ident,
        readback=dict(enabled=True, status="needs_review", reason_code=reason,
                      receipt_recorded=True, provider="tamara",
                      amount="9500.00", currency="SAR"),
    )["findings"][0]
    return {"owner_id": OWNER, **row}


def other(source="shipping:123", effect="shipping_owed", *, reason="shipping_charge_not_posted"):
    return dict(owner_id=OWNER, source_id=source, reference="order-123",
                source_type="shipping", expected_effect=effect, status="not_posted",
                reason_code=reason, reason_label="قيد ناقص",
                amount="50.00", currency="SAR", customer_phone="PRIVATE-123")


def receipt(ident, status="needs_review", **changes):
    row = dict(enabled=True, status=status, coverage="partial", count=None,
               financial_posting_performed=False, receipt_recorded=True,
               provider="tamara", amount="9500.00", currency="SAR",
               statement_verified=True if status == "posted" else None,
               journal_verified=True if status == "posted" else None,
               reason_code="receipt_duplicate")
    row.update(changes)
    return {"receipt_id": ident, "readback": row}


def merge(previous=None, scans=None, **overrides):
    rows = [other(), saved("voucher-a"), other("returns:456", "refund_credit")]
    if previous is not None:
        rows = previous
    kwargs = dict(owner_id=OWNER, expected_generation=GEN,
                  read_generation=GEN, expected_row_count=len(rows))
    kwargs.update(overrides)
    return merge_receipt_sample_candidate(rows,
        [receipt("voucher-a")] if scans is None else scans, **kwargs)


def test_checked_receipt_is_replaced_but_other_financial_exceptions_survive():
    rows = [other(), saved("voucher-a"), other("returns:456", "refund_credit")]
    baseline = deepcopy(rows)
    result = merge(rows)
    assert rows == baseline
    assert result["category"] == "settlements" and result["coverage"] == "partial"
    assert result["count"] is None and result["observed_count"] == 3
    assert result["findings"][0]["source_id"] == "shipping:123"
    assert result["findings"][2]["source_id"] == "returns:456"
    assert result["findings"][1]["reason_code"] == "receipt_duplicate"
    assert result["financial_posting_performed"] is False
    assert result["source_full_inventory_verified"] is False
    assert result["eligible_for_independent_category_publication"] is False
    assert "PRIVATE" not in repr(result)
    # A later reviewed publisher may use these rows only after verified
    # independent multi-source proof, never with source_complete=True.
    proof = dict(owner_id=OWNER, category="settlements",
                 observed_at="2026-12-14T11:00:00+03:00",
                 source_complete=False, effects_complete=False, source_available=True,
                 source_digest="b" * 64, effects_digest="c" * 64)
    normalized = normalize(proof, result["findings"])
    assert normalized["header"]["coverage"] == "partial"
    assert normalized["header"]["count"] == 3


def test_different_errors_on_same_unrelated_order_are_both_preserved():
    rows = [other(), other("shipping:123", "shipping_vat", reason="vat_missing"),
            saved("voucher-a")]
    result = merge(rows, [])
    assert result["observed_count"] == 3
    assert [f["expected_effect"] for f in result["findings"][:2]] == [
        "shipping_owed", "shipping_vat",
    ]


def test_new_receipt_exception_is_added_without_erasing_other_sources():
    rows = [other(), other("returns:456", "refund_credit")]
    result = merge(rows, [receipt("new-receipt")])
    assert result["observed_count"] == 3
    assert result["findings"][:2] == [{k: v for k, v in x.items()
                                      if k not in ("owner_id", "customer_phone")}
                                     for x in rows]
    assert result["findings"][2]["reason_code"] == "receipt_duplicate"


def test_cleanly_reposted_exact_receipt_resolves_only_its_own_old_exception():
    rows = [other(), saved("voucher-a"), saved("voucher-b"),
            other("returns:456", "refund_credit")]
    result = merge(rows, [receipt("voucher-a", "posted")])
    assert result["observed_count"] == 3
    assert result["resolved_count"] == 1
    assert result["resolved_evidence"][0]["reference"] == "voucher-a"
    assert "voucher-a" not in [row["reference"] for row in result["findings"]]
    assert "voucher-b" in [row["reference"] for row in result["findings"]]
    assert result["count"] is None and result["coverage"] == "partial"


@pytest.mark.parametrize("scan", [
    receipt("voucher-a", "waiting_statement"),
    receipt("voucher-a", "recorded_on_account"),
    receipt("voucher-a", "posted", statement_verified=None),
    receipt("voucher-a", "posted", journal_verified=None),
])
def test_partial_or_unproven_receipt_never_erases_previous_exception(scan):
    old = saved("voucher-a")
    result = merge([old], [scan])
    assert result["observed_count"] == 1 and result["resolved_count"] == 0
    assert result["findings"][0]["source_id"] == old["source_id"]


def test_one_sample_can_resolve_one_receipt_and_create_another_issue():
    rows = [other(), saved("voucher-a"), saved("voucher-b")]
    result = merge(rows, [receipt("voucher-a", "posted"),
                          receipt("voucher-b", "needs_review",
                                  reason_code="posted_receipt_journal_evidence_absent"),
                          receipt("voucher-c", "needs_review",
                                  reason_code="receipt_duplicate")])
    assert result["observed_count"] == 3
    assert result["resolved_count"] == 1
    assert set(x["reference"] for x in result["findings"]) == {
        "order-123", "voucher-b", "voucher-c",
    }


@pytest.mark.parametrize("change", [
    {"read_generation": "b" * 64},
    {"expected_generation": "invalid"},
    {"expected_row_count": 1},
    {"owner_id": "another-owner"},
])
def test_wrong_owner_stale_generation_or_short_page_is_rejected(change):
    with pytest.raises(ValueError):
        merge(**change)


def test_unchecked_cross_owner_previous_exception_is_rejected():
    rows = [other(), saved("voucher-a", status="needs_review")]
    rows[1]["owner_id"] = "other"
    with pytest.raises(ValueError, match="owner"):
        merge(rows)


def test_saved_receipt_identity_is_proven_not_only_the_public_reference():
    row = saved("voucher-a")
    row["source_id"] = "provider-bank-receipt:" + "b" * 64
    with pytest.raises(ValueError, match="receipt identity conflict"):
        merge([row])


def test_same_receipt_cannot_hide_multiple_prior_exceptions():
    old = saved("voucher-a")
    other_reason = dict(old, reason_code="another_reason")
    with pytest.raises(ValueError, match="duplicate voucher source"):
        merge([old, other_reason])


def test_exact_duplicate_source_effect_reason_is_rejected():
    row = other()
    with pytest.raises(ValueError, match="duplicated finding"):
        merge([row, dict(row)])


def test_duplicate_receipt_in_new_sample_rejected():
    with pytest.raises(ValueError, match="identity invalid"):
        merge(scans=[receipt("voucher-a"), receipt("voucher-a")])


@pytest.mark.parametrize("bad", [
    {"financial_posting_performed": True}, {"coverage": "complete"},
    {"count": 0}, {"enabled": False},
])
def test_untrusted_single_receipt_readback_does_not_clear_previous_finding(bad):
    with pytest.raises(ValueError):
        merge(scans=[receipt("voucher-a", "posted", **bad)])


def test_large_existing_generation_is_not_silently_overwritten():
    rows = [other(f"shipping:{i}", f"effect:{i}") for i in range(2001)]
    with pytest.raises(ValueError, match="generation"):
        merge(rows, [])


def test_new_sample_is_not_a_cas_publisher_and_never_writes_money():
    result = merge()
    assert result["read_generation"] == GEN
    assert result["inspected_receipts"] == 1
    assert result["source_reads_performed"] is False
    assert result["eligible_for_independent_category_publication"] is False


def test_saved_generation_loader_disabled_never_touches_any_database(monkeypatch):
    import asyncio
    from operational_monitor_settlement_generation_read import (
        read_exact_saved_settlement_generation,
    )
    monkeypatch.delenv("MEZAN_MONITOR_SETTLEMENT_GENERATION_PREVIEW_ENABLED", raising=False)
    result = asyncio.run(read_exact_saved_settlement_generation(
        None, owner_id=OWNER, bound_owner_id=OWNER,
        expected_generation=GEN, authorize_owner=None,
    ))
    assert result["coverage"] == "unavailable" and result["count"] is None
    assert result["rows"] == [] and not result["source_reads_performed"]
    assert result["eligible_for_independent_category_publication"] is False


def test_saved_generation_loader_refuses_untrusted_owner_and_generation_before_read(monkeypatch):
    import asyncio
    from operational_monitor_settlement_generation_read import (
        read_exact_saved_settlement_generation,
    )
    monkeypatch.setenv("MEZAN_MONITOR_SETTLEMENT_GENERATION_PREVIEW_ENABLED", "1")
    with pytest.raises(ValueError, match="scope invalid"):
        asyncio.run(read_exact_saved_settlement_generation(
            None, owner_id=OWNER, bound_owner_id="other-owner",
            expected_generation=GEN, authorize_owner=lambda: OWNER,
        ))
    with pytest.raises(ValueError, match="scope invalid"):
        asyncio.run(read_exact_saved_settlement_generation(
            None, owner_id=OWNER, bound_owner_id=OWNER,
            expected_generation="not-a-generation", authorize_owner=lambda: OWNER,
        ))


def verified_saved_preview(previous=None):
    rows = [other(), saved("voucher-a"), other("returns:456", "refund_credit")]
    if previous is not None:
        rows = previous
    return {
        "enabled": True, "status": "verified_saved_generation",
        "category": "settlements", "coverage": "partial",
        "previous_coverage": "complete", "count": None,
        "observed_count": len(rows), "recorded_prior_rows": len(rows),
        "monitor_projection_reads_performed": True,
        "source_reads_performed": False, "financial_posting_performed": False,
        "eligible_for_independent_category_publication": False,
        "generation": GEN, "rows": rows,
    }


def test_verified_saved_generation_can_compose_without_financial_writer():
    from operational_monitor_settlements_candidate_merge import compose_verified_saved_settlement_preview
    original = verified_saved_preview()
    before = deepcopy(original)
    merged = compose_verified_saved_settlement_preview(
        original, [receipt("voucher-a", "posted")], owner_id=OWNER)
    assert before == original
    assert merged["resolved_count"] == 1
    assert merged["observed_count"] == 2
    assert all(row["reference"] != "voucher-a" for row in merged["findings"])
    assert merged["coverage"] == "partial" and merged["count"] is None
    assert merged["eligible_for_independent_category_publication"] is False


@pytest.mark.parametrize("change", [
    {"status": "source_unavailable"},
    {"enabled": False}, {"count": 0},
    {"coverage": "complete"},
    {"recorded_prior_rows": 1}, {"observed_count": 999},
    {"monitor_projection_reads_performed": False},
    {"source_reads_performed": True},
    {"financial_posting_performed": True},
    {"eligible_for_independent_category_publication": True},
])
def test_unverified_saved_generation_never_enters_merger(change):
    from operational_monitor_settlements_candidate_merge import compose_verified_saved_settlement_preview
    snapshot = {**verified_saved_preview(), **change}
    with pytest.raises(ValueError, match="not verified"):
        compose_verified_saved_settlement_preview(snapshot,
            [receipt("voucher-a", "posted")], owner_id=OWNER)


def test_wrong_owner_of_valid_stored_rows_is_rejected_during_compose():
    from operational_monitor_settlements_candidate_merge import compose_verified_saved_settlement_preview
    source = verified_saved_preview()
    with pytest.raises(ValueError, match="owner"):
        compose_verified_saved_settlement_preview(source,
            [receipt("voucher-a")], owner_id="foreign-owner")


def test_multi_page_receipt_observations_can_append_but_never_erase_old_money_alerts():
    from operational_monitor_provider_receipt_paging import (
        PAGE_SIZE, _digest, assemble_verified_receipt_pages,
    )
    from operational_monitor_provider_receipt_batch import project_receipt_sample
    from operational_monitor_settlements_candidate_merge import (
        compose_saved_settlements_with_receipt_pages,
    )

    items = [
        {"receipt_id": f"voucher-{i:03d}", "readback": {
            "enabled": True, "coverage": "partial", "count": None,
            "financial_posting_performed": False,
            "status": "needs_review", "reason_code": "receipt_duplicate",
            "receipt_recorded": True, "provider": "tamara",
            "amount": "9500.00", "currency": "SAR",
        }}
        for i in range(40)
    ]
    manifest = _digest(OWNER, [x["receipt_id"] for x in items])
    def part(offset):
        selected = deepcopy(items[offset:offset + PAGE_SIZE])
        projected = project_receipt_sample(owner_id=OWNER, readings=selected)
        next_offset = offset + len(selected) if offset + len(selected) < len(items) else None
        return {
            **projected, "status": "page_inspected", "page_offset": offset,
            "next_offset": next_offset, "has_more": next_offset is not None,
            "manifest_digest": manifest, "source_reads_performed": True,
            "_verified_readings": selected,
        }
    previous = [
        other(), other("shipping:123", "shipping_vat", reason="vat_missing"),
        saved("voucher-001"),
        other("returns:456", "refund_credit"),
    ]
    source = verified_saved_preview(previous)
    original = deepcopy(source)
    result = compose_saved_settlements_with_receipt_pages(
        source, [part(0), part(25)], owner_id=OWNER)
    assert source == original
    assert result["coverage"] == "partial" and result["count"] is None
    assert result["inspected_receipts"] == 40
    assert result["newly_observed_count"] == 39
    assert result["held_prior_receipt_count"] == 1
    assert result["observed_count"] == 43
    assert result["resolved_count"] == 0 and result["resolved_evidence"] == []
    assert result["findings"][:4] == [
        {k: v for k, v in x.items() if k != "owner_id" and k != "customer_phone"}
        for x in previous
    ]
    assert result["findings"][2]["reason_code"] == "journal_not_recorded"
    assert result["financial_posting_performed"] is False
    assert result["eligible_for_independent_category_publication"] is False
    assert "PRIVATE" not in repr(result)


def test_multi_page_previous_receipt_alert_not_closed_by_clean_page():
    from operational_monitor_provider_receipt_paging import _digest
    from operational_monitor_provider_receipt_batch import project_receipt_sample
    from operational_monitor_settlements_candidate_merge import (
        compose_saved_settlements_with_receipt_pages,
    )
    receipt_id = "voucher-a"
    readback = receipt(receipt_id, "posted")
    projected = project_receipt_sample(owner_id=OWNER, readings=[readback])
    part = {
        **projected, "status": "page_inspected",
        "page_offset": 0, "next_offset": None, "has_more": False,
        "source_reads_performed": True,
        "manifest_digest": _digest(OWNER, [receipt_id]),
        "_verified_readings": [readback],
    }
    result = compose_saved_settlements_with_receipt_pages(
        verified_saved_preview([saved(receipt_id), other()]),
        [part], owner_id=OWNER)
    assert result["observed_count"] == 2 and result["resolved_count"] == 0
    assert result["newly_observed_count"] == 0
    assert result["held_prior_receipt_count"] == 0
    assert result["findings"][0]["reference"] == receipt_id
    assert result["findings"][0]["status"] == "needs_review"


def test_multi_page_saved_generation_cannot_be_forged_complete():
    from operational_monitor_settlements_candidate_merge import (
        compose_saved_settlements_with_receipt_pages,
    )
    source = verified_saved_preview()
    source["source_reads_performed"] = True
    with pytest.raises(ValueError, match="fully verified"):
        compose_saved_settlements_with_receipt_pages(source, [], owner_id=OWNER)
