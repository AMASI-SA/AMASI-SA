"""Pure generation-safe merge of Codex-repaired effects into monitor snapshots.

An individual recovery readback is NOT allowed to overwrite a full monitoring
category: unrelated missing orders, refunds, fees and driver receipts must
remain visible. The separately authenticated collector MUST fetch every row
of one immutable monitor generation before invoking this function.
No source fetch, journal write, snapshot publication, or case mutation here.
"""
from __future__ import annotations

import re

MAX_ROWS = 1500
HEX = re.compile(r"[0-9a-f]{64}\Z")
PUBLIC_FIELDS = frozenset((
    "source_id", "reference", "source_type", "reason_code", "reason_label",
    "status", "expected_effect", "recorded_effect_id", "business_date",
    "amount", "currency", "case_id", "refund_reference", "refund_scope",
    "refund_source_type", "refund_source_id", "refund_source_label",
))
OPEN = frozenset((
    "not_posted", "posting_failed", "partial_posting", "awaiting_approval",
    "source_unavailable", "needs_review", "unmatched_receipt",
    "awaiting_account_source", "awaiting_execution", "pending_settlement",
))


def _id(value):
    return isinstance(value, str) and 0 < len(value.strip()) <= 180


def merge_verified_post_repair_readbacks(
    prior_rows, repairs, *, owner_id, category, expected_generation,
    read_generation, expected_row_count,
):
    """Update only exact prior missing effect identities; preserve all others.

    Each repair is {"source_id", "expected_effect", "reference", "readback"}.
    A readback is produced from the CURRENT independently verified saved state.
    A resolved entry disappears from the OPEN projection, but its resolved
    identity is returned separately for a future audit trail. The caller may
    stage the merged result with the existing CAS snapshot publisher only after
    independent current-row, owner and completeness checks.
    """
    if (not _id(owner_id) or not _id(category)
            or not isinstance(expected_generation, str)
            or not HEX.fullmatch(expected_generation)
            or read_generation != expected_generation
            or type(expected_row_count) is not int
            or expected_row_count < 0 or expected_row_count > MAX_ROWS
            or not isinstance(prior_rows, (list, tuple))
            or len(prior_rows) != expected_row_count
            or not isinstance(repairs, (list, tuple))
            or len(repairs) > MAX_ROWS):
        raise ValueError("immutable monitoring generation incomplete")

    prior, order = {}, []
    for row in prior_rows:
        if not isinstance(row, dict) or row.get("owner_id") != owner_id:
            raise ValueError("prior monitored item owner invalid")
        if row.get("status") not in OPEN:
            raise ValueError("unknown previous monitor status")
        if not _id(row.get("source_id")) or not _id(row.get("reference")):
            raise ValueError("previous monitor item identity invalid")
        # Source identity, expected financial effect and business reference
        # distinguish distinct financial operations within one order.
        ident = (row["source_id"], row.get("expected_effect") or "",
                 row["reference"])
        if ident in prior:
            # Multiple exception reasons on one effect must be manually
            # reconciled, not silently discarded by a single payment match.
            raise ValueError("ambiguous prior source and financial effect")
        prior[ident] = {k: row[k] for k in PUBLIC_FIELDS if k in row}
        order.append(ident)

    resolved, reviewed, applied = [], {}, set()
    for task in repairs:
        if not isinstance(task, dict) or not isinstance(task.get("readback"), dict):
            raise ValueError("reconciliation task invalid")
        ident = (task.get("source_id"), task.get("expected_effect"),
                 task.get("reference"))
        if not all(_id(v) for v in ident) or ident not in prior or ident in applied:
            raise ValueError("repaired monitoring identity unavailable/duplicate")
        applied.add(ident)
        # A single provider obligation can refer to more than one native
        # payment over time. Never apply another transaction's readback.
        is_native = ident[0].startswith("salla-native-payment:")
        original_case = prior[ident].get("case_id") if is_native else None
        outcome = task["readback"]
        is_resolved = outcome.get("status") == "resolved"
        complete = outcome.get("resolved_findings")
        still_open = outcome.get("open_findings")
        if not isinstance(complete, list) or not isinstance(still_open, list):
            raise ValueError("recheck evidence shape invalid")
        if is_resolved:
            if len(complete) != 1 or still_open:
                raise ValueError("resolution requires unique matching current money")
            verified = complete[0]
            if (not isinstance(verified, dict)
                    or verified.get("source_id") != ident[0]
                    or verified.get("expected_effect") != ident[1]
                    or verified.get("reference") != ident[2]
                    or (is_native and ident[1].startswith("provider:") and not original_case)
                    or (original_case is not None and (
                        not isinstance(original_case, str) or not HEX.fullmatch(original_case)
                        or verified.get("case_id") != original_case))
                    or verified.get("status") != "resolved"):
                raise ValueError("resolved money does not match prior exception")
            resolved.append({
                "source_id": ident[0], "expected_effect": ident[1],
                "reference": ident[2], "prior_status": prior[ident]["status"],
                **({"case_id": original_case} if original_case else {}),
                "reason_code": "committed_effect_found_after_repair",
            })
            continue
        if complete or len(still_open) != 1:
            raise ValueError("current open evidence ambiguous")
        current = still_open[0]
        if (not isinstance(current, dict)
                or current.get("source_id") != ident[0]
                or current.get("reference") != ident[2]
                or (original_case is not None and current.get("case_id", original_case) != original_case)
                or current.get("status") not in OPEN):
            raise ValueError("unverified changed source exception")
        revised = {**prior[ident], **{
            k: current[k] for k in PUBLIC_FIELDS if k in current
        }}
        # A current recheck may expose a different missing component:
        # if the original capture was posted but its provider claim was not,
        # preserve the original source while showing the current due effect.
        if not _id(revised.get("reason_code")):
            revised["reason_code"] = outcome.get("reason_code") or "post_repair_review_required"
        if not _id(revised.get("expected_effect")):
            revised["expected_effect"] = ident[1]
        if outcome["status"] == "needs_review" and revised["status"] != "needs_review":
            revised["status"] = "needs_review"
            revised["reason_code"] = outcome.get("reason_code") or "post_repair_review_required"
        reviewed[ident] = revised

    merged = [
        reviewed[key] if key in reviewed else prior[key]
        for key in order if key not in applied or key in reviewed
    ]
    return {
        "category": category,
        "coverage": "partial",
        "count": None,
        "observed_count": len(merged),
        "findings": merged,
        "resolved_count": len(resolved),
        "resolved_evidence": resolved,
        "read_generation": expected_generation,
        "source_reads_performed": False,
        "financial_posting_performed": False,
    }
