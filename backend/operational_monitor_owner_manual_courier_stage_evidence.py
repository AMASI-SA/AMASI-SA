"""Offline, untrusted owner-stage evidence shape: manual courier ACK vs posted effect.

Metadata only. No Mongo/HTTP/identity/receipt/worker/finance invocation.
This cannot independently attest the truth of self-reported flags or digests,
cannot prove external bank settlement, and NEVER authorizes deployment.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from accounting_ledger_v2 import stage_evidence_fields

import operational_monitor_owner_effect_stage_evidence as base

SCHEMA = "mezan-monitor-owner-manual-courier-stage-evidence-v1"
MAX_BYTES = base.MAX_BYTES
PROTECTED = (
    "store_delivery_payment_reviews",
    "store_delivery_receipts",
    "operational_driver_review_events_v1",
    "store_delivery_collections",
    "store_delivery_assignments",
    "unified_orders",
    "operational_balance_states_v1",
    "operational_balance_receipts_v1",
    "operational_balance_operation_claims_v1",
    "operational_driver_bank_files_v1",
    "operational_driver_bank_movements_v1",
    "operational_driver_bank_imports_v1",
    "mz2_daily_movements",
    "mz2_daily_movement_files",
    "accounting_source_files",
    *stage_evidence_fields(include_audit=False),
    "general_ledger",
    "accounts",
    "operational_accounting_monitor_headers_v1",
    "operational_accounting_monitor_items_v1",
)
TOP_FIELDS = base.TOP
OWNER_FIELDS = base.OWNER_FIELDS | frozenset({
    "receipt_review_permission_checked", "revoked_receipt_permission_denied",
})
FLAGS_FIELDS = base.FLAG_FIELDS | frozenset({
    "monitor_worker_disabled", "original_worker_not_invoked_by_monitor",
    "receipt_approval_or_posting_not_requested",
})
PROBES = frozenset({"manual_ack_queued", "manual_posted_effect", "pending_accounting"})
ACK_FIELDS = frozenset({
    "scope", "status", "coverage", "count", "original_source_read",
    "one_original_acknowledgement_verified", "one_saved_operational_effect_verified",
    "signed_decision_identity_verified", "source_receipt_bank_reference_matches",
    "accounting_posting_status", "financial_source",
    "financial_posting_performed", "writes_performed",
})
POSTED_FIELDS = frozenset({
    "scope", "status", "coverage", "count", "original_source_read",
    "one_original_acknowledgement_verified", "one_saved_operational_effect_verified",
    "signed_decision_identity_verified", "source_receipt_bank_reference_matches",
    "posting_result_event_and_effect_match", "effect_kind",
    "one_native_v2_journal_verified", "external_bank_or_pos_settlement_verified",
    "original_receipt_bytes_verified", "original_source_full_inventory_verified",
    "committed_gl_full_inventory_verified", "financial_posting_performed",
    "writes_performed",
})
PENDING_FIELDS = frozenset({
    "scope", "status", "coverage", "count", "original_source_read",
    "one_original_acknowledgement_verified", "one_saved_operational_effect_verified",
    "signed_decision_identity_verified", "source_receipt_bank_reference_matches",
    "posting_result_same_event_no_effect", "accounting_posting_status",
    "financial_posting_performed", "writes_performed",
})
EFFECT_KINDS = frozenset({
    "saved_operational_bank_movement_unmatched_statement",
    "saved_operational_pos_receivable",
})


def _all_equal(proof, fields, expectations):
    return (type(proof) is dict and set(proof) == fields
            and all(type(proof.get(k)) is type(v) and proof[k] == v
                    for k, v in expectations.items()))


def _proofs(data, errors):
    if not base._closed(data, PROBES):
        errors.add("manual_courier_probes_missing_or_extra")
        return
    common = {
        "coverage": "partial", "count": None,
        "original_source_read": True,
        "one_original_acknowledgement_verified": True,
        "signed_decision_identity_verified": True,
        "source_receipt_bank_reference_matches": True,
        "financial_posting_performed": False, "writes_performed": False,
    }
    queued = data["manual_ack_queued"]
    if not _all_equal(queued, ACK_FIELDS, {
        **common,
        "scope": "one_durable_manual_courier_receipt_queued",
        "status": "awaiting_execution",
        "accounting_posting_status": "queued", "financial_source": "manual",
        "one_saved_operational_effect_verified": False,
    }):
        errors.add("manual_receipt_queued_ack_unverified")
    posted = data["manual_posted_effect"]
    if not _all_equal(posted, POSTED_FIELDS, {
        **common,
        "scope": "one_durable_manual_courier_receipt_posted",
        "status": "verified_partial",
        "one_saved_operational_effect_verified": True,
        "posting_result_event_and_effect_match": True,
        "one_native_v2_journal_verified": False,
        "external_bank_or_pos_settlement_verified": False,
        "original_receipt_bytes_verified": False,
        "original_source_full_inventory_verified": False,
        "committed_gl_full_inventory_verified": False,
    }) or (type(posted) is dict
            and posted.get("effect_kind") not in EFFECT_KINDS):
        errors.add("manual_receipt_posted_effect_unverified")
    pending = data["pending_accounting"]
    if pending is not None and not _all_equal(pending, PENDING_FIELDS, {
        **common,
        "scope": "one_durable_manual_courier_receipt_pending_accounting",
        "status": "needs_review",
        "accounting_posting_status": "pending_accounting",
        "one_saved_operational_effect_verified": False,
        "posting_result_same_event_no_effect": True,
    }):
        errors.add("manual_receipt_pending_case_unverified")


def _snapshots(record, errors):
    before = record.get("immutable_before")
    after = record.get("immutable_after")
    if (type(before) is not dict or type(after) is not dict
            or set(before) != set(PROTECTED) or set(after) != set(PROTECTED)):
        errors.add("manual_receipt_snapshot_inventory_incomplete")
        return
    for name in PROTECTED:
        b, a = before[name], after[name]
        for item in (b, a):
            if (not base._closed(item, base.SNAPSHOT_FIELDS)
                    or not base._sha(item.get("sha256"), base.HEX64)
                    or type(item.get("row_count")) is not int
                    or not 0 <= item["row_count"] <= base.MAX_ROWS_PER_COLLECTION):
                errors.add("invalid_manual_receipt_snapshot")
        if b != a:
            # Concurrent legitimate changes are inconclusive, not evidence
            # this read-only monitor changed any accounting balance.
            errors.add("manual_receipt_snapshot_changed_or_inconclusive")


def evaluate_owner_manual_courier_stage_evidence(
    record, *, expected_sha, expected_base_sha,
):
    """Pure shape checking, no independent validation of private stage facts."""
    if not base._sha(expected_sha, base.HEX40) or not base._sha(
        expected_base_sha, base.HEX40
    ):
        return ["invalid_expected_sha"]
    if type(record) is not dict:
        return ["invalid_evidence_schema"]
    errors = set()
    if not base._closed(record, TOP_FIELDS):
        errors.add("manual_receipt_unrecognized_or_missing_fields")
    if record.get("schema") != SCHEMA:
        errors.add("invalid_evidence_schema")
    if record.get("candidate_sha") != expected_sha:
        errors.add("candidate_sha_mismatch")
    if record.get("accounting_base_sha") != expected_base_sha:
        errors.add("accounting_base_sha_mismatch")
    if record.get("environment") != "isolated_stage":
        errors.add("not_isolated_stage")
    for key, expected in (
        ("synthetic_only", False),
        ("production_contacted", False),
        ("readonly_capture_attested", True),
        ("sanitization_attested", True),
    ):
        if not base._exact(record.get(key), expected):
            errors.add("invalid_" + key)

    owner = record.get("owner")
    if not base._closed(owner, OWNER_FIELDS):
        errors.add("owner_stage_authorization_fields_invalid")
    else:
        for key in OWNER_FIELDS - frozenset({"denials_disclosed_original_data"}):
            if not base._exact(owner.get(key), True):
                errors.add("owner_stage_authorization_unverified")
        if not base._exact(owner.get("denials_disclosed_original_data"), False):
            errors.add("owner_stage_denial_data_leak_unexcluded")

    flags = record.get("flags")
    if not base._closed(flags, FLAGS_FIELDS):
        errors.add("manual_receipt_flags_invalid")
    else:
        for key in FLAGS_FIELDS - frozenset({"posting_or_replay_requested"}):
            if not base._exact(flags.get(key), True):
                errors.add("manual_receipt_worker_or_writer_unsafe")
        if not base._exact(flags.get("posting_or_replay_requested"), False):
            errors.add("manual_receipt_unapproved_post_or_replay")
    _proofs(record.get("probes"), errors)
    _snapshots(record, errors)
    return sorted(errors)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Offline STRUCTURE ONLY owner manual courier receipt stage evidence"
    )
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--expected-sha", required=True)
    parser.add_argument("--expected-accounting-base-sha", required=True)
    args = parser.parse_args(argv)
    try:
        with args.evidence.open("rb") as handle:
            raw = handle.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError("over_bound")
        record = json.loads(
            raw, object_pairs_hook=base._reject_duplicate_keys,
            parse_constant=base._reject_nonfinite,
        )
    except (OSError, UnicodeError, ValueError):
        print(json.dumps({
            "status": "rejected", "reason_codes": ["unreadable_evidence"],
            "real_owner_stage_independently_verified": False,
            "deployment_authorized": False,
        }, sort_keys=True))
        return 2
    reasons = evaluate_owner_manual_courier_stage_evidence(
        record,
        expected_sha=args.expected_sha,
        expected_base_sha=args.expected_accounting_base_sha,
    )
    print(json.dumps({
        "status": "rejected" if reasons
                  else "structure_valid_manual_verification_required",
        "reason_codes": reasons,
        "pending_case_included": (
            type(record) is dict and type(record.get("probes")) is dict
            and record["probes"].get("pending_accounting") is not None
        ),
        "real_owner_stage_independently_verified": False,
        "deployment_authorized": False,
    }, sort_keys=True))
    return 1 if reasons else 0


if __name__ == "__main__":
    raise SystemExit(main())
