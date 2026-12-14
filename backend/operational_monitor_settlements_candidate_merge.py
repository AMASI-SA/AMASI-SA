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
