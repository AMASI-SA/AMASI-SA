"""Pure, generation-bound merge of a bounded receipt sample into settlement findings.

The existing monitoring center contains unrelated settlement exceptions.
A provider receipt sample must never replace the whole category or certify
merchant-wide coverage. This module prepares a candidate ONLY: it does not
read sources, publish a saved monitor generation, modify a voucher or journal,
or create an alternate financial posting path.
"""
from __future__ import annotations

import re

from operational_monitor_post_repair_merge import PUBLIC_FIELDS
from operational_monitor_provider_receipt_batch import (
    MAX_RECEIPTS, project_receipt_sample,
)
from operational_monitor_provider_receipt_findings import (
    _id, project_one_provider_receipt,
)
from operational_monitor_snapshot_publisher import (
    MAX_FIELD, MAX_FINDINGS, VALID_STATUSES,
)

GENERATION = re.compile(r"[0-9a-f]{64}\Z")
RECEIPT_TYPE = "accountant_provider_bank_receipt"
RECEIPT_PREFIX = "provider-bank-receipt:"


def _field_id(value):
    # The existing publisher allows public source references up to 180 chars.
    # The receipt ID itself has a tighter bound in the source adapter.
    return (isinstance(value, str) and 0 < len(value) <= MAX_FIELD
            and value.strip() == value
            and all(ord(char) >= 32 for char in value))


def _public(row, owner):
    if (not isinstance(row, dict) or row.get("owner_id") != owner
            or row.get("status") not in VALID_STATUSES):
        raise ValueError("settlement prior finding owner or state invalid")
    public = {}
    for key in PUBLIC_FIELDS:
        value = row.get(key)
        if value is None:
            continue
        if type(value) not in (str, int, float) or len(str(value)) > MAX_FIELD:
            raise ValueError("settlement prior field invalid")
        public[key] = str(value)
    if not all(_field_id(public.get(k)) for k in ("source_id", "reference", "reason_code")):
        raise ValueError("settlement prior source identity invalid")
    if public.get("source_type") == RECEIPT_TYPE:
        expected = project_one_provider_receipt(
            owner_id=owner, receipt_id=public["reference"],
            readback={"enabled": True, "status": "needs_review"},
        )["findings"][0]["source_id"]
        if public["source_id"] != expected:
            raise ValueError("settlement prior receipt identity conflict")
    return public


def merge_receipt_sample_candidate(
    prior_rows, readings, *, owner_id, expected_generation,
    read_generation, expected_row_count,
):
    """Prepare a non-publishing settlement candidate from one verified sample.

    A single original voucher may update its own stored exception. Only a
    fully proven original posting (receipt+original statement+unreversed
    journal) may resolve its exact prior exception. A sampled waiting receipt
    or generic 'recorded on account' status NEVER clears an earlier issue.
    Rows from all other settlement sources are preserved byte-for-byte within
    the public allowlist. A separate authorized collector must verify the
    exact immutable generation and recheck source proof before publication.
    """
    if (not _id(owner_id) or not isinstance(expected_generation, str)
            or not GENERATION.fullmatch(expected_generation)
            or read_generation != expected_generation
            or type(expected_row_count) is not int
            or expected_row_count < 0 or expected_row_count > MAX_FINDINGS
            or not isinstance(prior_rows, (tuple, list))
            or len(prior_rows) != expected_row_count
            or not isinstance(readings, (tuple, list))
            or len(readings) > MAX_RECEIPTS):
        raise ValueError("settlement immutable generation or source batch incomplete")
    sample = project_receipt_sample(owner_id=owner_id, readings=readings)
    # The source sample is partial even when it happens to include every
    # currently known receipt. Never turn that observation into 'complete'.
    if (sample["coverage"] != "partial"
            or sample["count"] is not None
            or sample["eligible_for_independent_category_publication"] is not False):
        raise ValueError("settlement sample not safe for combined preview")

    old, old_receipts, existing_source_ids, identities = [], {}, set(), set()
    for raw in prior_rows:
        row = _public(raw, owner_id)
        # A single order can have multiple unrelated missing financial effects.
        # Keep their distinct source/effect/reason identities, just as the
        # existing immutable monitor publisher does.
        key = tuple(row.get(field) for field in (
            "source_id", "case_id", "refund_reference", "expected_effect",
            "reason_code", "status",
        ))
        if key in identities:
            raise ValueError("settlement prior duplicated finding")
        identities.add(key)
        old.append(row)
        source = row["source_id"]
        existing_source_ids.add(source)
        if row.get("source_type") == RECEIPT_TYPE:
            if source in old_receipts:
                raise ValueError("settlement prior duplicate voucher source")
            old_receipts[source] = len(old) - 1

    replacements, new_findings, cleared, seen = {}, [], [], set()
    for current in readings:
        ident, readback = current["receipt_id"], current["readback"]
        if ident in seen:
            raise ValueError("settlement sample duplicate receipt")
        seen.add(ident)
        projected = project_one_provider_receipt(
            owner_id=owner_id, receipt_id=ident, readback=readback,
        )
        source = project_one_provider_receipt(
            owner_id=owner_id, receipt_id=ident,
            readback={"enabled": True, "status": "needs_review"},
        )["findings"][0]["source_id"]
        prior_index = old_receipts.get(source)
        if source in existing_source_ids and prior_index is None:
            raise ValueError("settlement sample collides with another source")
        original = old[prior_index] if prior_index is not None else None
        if original is not None and original["reference"] != ident:
            raise ValueError("settlement sample previous source identity changed")
        if not projected["findings"]:
            if original is None:
                continue
            verified = (readback.get("status") == "posted"
                        and readback.get("receipt_recorded") is True
                        and readback.get("statement_verified") is True
                        and readback.get("journal_verified") is True
                        and readback.get("financial_posting_performed") is False)
            if verified:
                replacements[prior_index] = None
                cleared.append({
                    "source_id": source, "reference": ident,
                    "prior_status": original["status"],
                    "reason_code": "verified_original_receipt_journal_reconciled",
                })
            # A waiting statement or unallocated on-account amount cannot
            # prove a previously flagged missing/reversed posting resolved.
            continue
        finding = projected["findings"][0]
        if finding["source_id"] != source:
            raise ValueError("settlement sample receipt source changed")
        if prior_index is not None:
            replacements[prior_index] = finding
        else:
            new_findings.append(finding)

    merged = [replacements.get(i, row) for i, row in enumerate(old)
              if replacements.get(i, row) is not None] + new_findings
    if len(merged) > MAX_FINDINGS:
        raise ValueError("settlement candidate output exceeds projection bounds")
    return {
        "category": "settlements", "coverage": "partial", "count": None,
        "observed_count": len(merged), "findings": merged,
        "resolved_count": len(cleared), "resolved_evidence": cleared,
        "read_generation": expected_generation,
        "inspected_receipts": len(readings),
        "source_reads_performed": False,
        "financial_posting_performed": False,
        "eligible_for_independent_category_publication": False,
        "source_full_inventory_verified": False,
    }


def compose_verified_saved_settlement_preview(saved, receipt_readings, *, owner_id):
    """Combine only an independently verified *whole* saved generation.

    The returned rows are a read-only, partial-coverage preview. This is NOT
    publication authorization, even if its source generation said complete.
    """
    if (not isinstance(saved, dict)
            or saved.get("enabled") is not True
            or saved.get("status") != "verified_saved_generation"
            or saved.get("category") != "settlements"
            or saved.get("coverage") != "partial"
            or saved.get("count") is not None
            or saved.get("monitor_projection_reads_performed") is not True
            or saved.get("source_reads_performed") is not False
            or saved.get("financial_posting_performed") is not False
            or saved.get("eligible_for_independent_category_publication") is not False
            or not isinstance(saved.get("rows"), (list, tuple))
            or type(saved.get("recorded_prior_rows")) is not int
            or saved["recorded_prior_rows"] != len(saved["rows"])
            or type(saved.get("observed_count")) is not int
            or saved["observed_count"] != len(saved["rows"])):
        raise ValueError("saved settlement generation is not verified for a preview")
    generation = saved.get("generation")
    return merge_receipt_sample_candidate(
        saved["rows"], receipt_readings,
        owner_id=owner_id, expected_generation=generation,
        read_generation=generation,
        expected_row_count=saved["recorded_prior_rows"],
    )


def compose_saved_settlements_with_receipt_pages(saved, pages, *, owner_id):
    """Add page-observed receipt alerts without ever closing old findings.

    A series of page reads cannot provide an atomic cross-system snapshot.
    Therefore even a clean-looking voucher in the pages is NOT proof that an
    old exception is now fixed. Only the separate exact native/journal
    recheck of the already-tested single-receipt workflow may resolve it.
    """
    from operational_monitor_provider_receipt_paging import assemble_verified_receipt_pages

    if (not _id(owner_id) or not isinstance(saved, dict)
            or saved.get("enabled") is not True
            or saved.get("status") != "verified_saved_generation"
            or saved.get("category") != "settlements"
            or saved.get("coverage") != "partial"
            or saved.get("count") is not None
            or saved.get("monitor_projection_reads_performed") is not True
            or saved.get("source_reads_performed") is not False
            or saved.get("financial_posting_performed") is not False
            or saved.get("eligible_for_independent_category_publication") is not False
            or not isinstance(saved.get("generation"), str)
            or not GENERATION.fullmatch(saved["generation"])
            or not isinstance(saved.get("rows"), (tuple, list))
            or type(saved.get("recorded_prior_rows")) is not int
            or saved["recorded_prior_rows"] != len(saved["rows"])
            or type(saved.get("observed_count")) is not int
            or saved["observed_count"] != len(saved["rows"])
            or len(saved["rows"]) > MAX_FINDINGS):
        raise ValueError("paged settlements require a fully verified saved generation")

    assembled = assemble_verified_receipt_pages(pages, owner_id=owner_id)
    prior, source_types, identities = [], {}, set()
    for raw in saved["rows"]:
        row = _public(raw, owner_id)
        key = tuple(row.get(field) for field in (
            "source_id", "case_id", "refund_reference", "expected_effect",
            "reason_code", "status",
        ))
        if key in identities:
            raise ValueError("paged settlement duplicate prior exception")
        identities.add(key)
        prior.append(row)
        source = row["source_id"]
        if source in source_types and (
            source_types[source] == RECEIPT_TYPE
            or row.get("source_type") == RECEIPT_TYPE
        ):
            raise ValueError("paged settlement ambiguous receipt source")
        source_types[source] = row.get("source_type")

    append, seen, held = [], set(), 0
    for finding in assembled["findings"]:
        source = finding["source_id"]
        if source in seen:
            raise ValueError("paged settlement duplicate receipt evidence")
        seen.add(source)
        if source in source_types:
            if source_types[source] != RECEIPT_TYPE:
                raise ValueError("paged settlement receipt identity collision")
            # Preserve the old alert, including its original status, even if
            # its latest source happens to be absent from a partial page.
            held += 1
            continue
        append.append(finding)
    if len(prior) + len(append) > MAX_FINDINGS:
        raise ValueError("paged settlement projection bounds exceeded")
    return {
        "category": "settlements", "status": "preview_only",
        "coverage": "partial", "count": None,
        "observed_count": len(prior) + len(append),
        "newly_observed_count": len(append), "held_prior_receipt_count": held,
        "inspected_receipts": assembled["inspected_receipts"],
        "findings": prior + append,
        "resolved_count": 0, "resolved_evidence": [],
        "read_generation": saved["generation"],
        "manifest_digest": assembled["manifest_digest"],
        "source_reads_performed": False,
        "financial_posting_performed": False,
        "source_full_inventory_verified": False,
        "eligible_for_independent_category_publication": False,
    }
