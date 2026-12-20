"""Offline, strictly metadata-only stage handoff check for TWO one-effect probes.

This NEVER connects to GitHub, Mongo, HTTP, financial services, or a customer.
The input is *untrusted*: a structurally valid handoff cannot authenticate
owner identity, prove provenance, verify snapshot hashes or approve a release.
It must be independently reviewed against original stage evidence, privately.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

from accounting_ledger_v2 import stage_evidence_fields

SCHEMA = "mezan-monitor-owner-effect-stage-evidence-v1"
HEX40 = re.compile(r"[a-f0-9]{40}\Z")
HEX64 = re.compile(r"[a-f0-9]{64}\Z")
MAX_BYTES = 256 * 1024
MAX_ROWS_PER_COLLECTION = 1_000_000_000

# Actual source collections; no full documents, IDs, amounts, receipts,
# banking references, credentials, or customer/supplier names in the handoff.
PROTECTED = (
    "mezan_supplier_invoices_v2",
    "mezan_supplier_receiving_sessions_v1",
    *stage_evidence_fields(include_audit=True),
    "financial_movements",
    "general_ledger",
    "account_transactions",
    "accounts",
    "operational_balance_states_v1",
    "operational_balance_receipts_v1",
    "operational_balance_operation_claims_v1",
    "operational_accounting_monitor_headers_v1",
    "operational_accounting_monitor_items_v1",
)
TOP = frozenset({
    "schema", "candidate_sha", "accounting_base_sha", "environment",
    "synthetic_only", "production_contacted", "readonly_capture_attested",
    "sanitization_attested", "owner", "flags", "probes",
    "immutable_before", "immutable_after",
})
OWNER_FIELDS = frozenset({
    "server_bound_owner_authenticated", "foreign_owner_binding_denied",
    "revoked_owner_denied", "journal_view_permission_checked",
    "no_new_http_route_exposed", "denials_disclosed_original_data",
})
FLAG_FIELDS = frozenset({
    "production_monitor_flags_off", "stage_flags_off_before",
    "stage_flags_off_after", "worker_not_started",
    "finance_writer_unchanged", "posting_or_replay_requested",
})
PROBES = frozenset({"native_input_vat", "legacy_general_expense"})
VAT_FIELDS = frozenset({
    "enabled", "scope", "status", "coverage", "count",
    "source_reads_performed", "original_source_full_inventory_verified",
    "committed_gl_full_inventory_verified", "one_journal_verified",
    "financial_posting_performed", "writes_performed",
})
EXPENSE_FIELDS = frozenset({
    "enabled", "scope", "status", "coverage", "count",
    "source_reads_performed", "original_source_full_inventory_verified",
    "committed_gl_full_inventory_verified", "sealed_journal_verified",
    "one_legacy_group_shape_matched", "one_bank_cash_mirror_checked",
    "one_bank_cash_mirror_matched", "bank_statement_or_balance_verified",
    "financial_posting_performed", "writes_performed", "bank_paid_expense",
})
SNAPSHOT_FIELDS = frozenset({"sha256", "row_count"})


def _closed(value, fields):
    return type(value) is dict and set(value) == fields


def _exact(value, expected):
    return type(value) is bool and value is expected


def _sha(value, pattern):
    return type(value) is str and bool(pattern.fullmatch(value))


def _snapshot_state(data, errors):
    if type(data) is not dict or set(data) != set(PROTECTED):
        errors.add("protected_inventory_incomplete")
        return False
    valid = True
    for name in PROTECTED:
        row = data[name]
        if (not _closed(row, SNAPSHOT_FIELDS)
                or not _sha(row.get("sha256"), HEX64)
                or type(row.get("row_count")) is not int
                or not 0 <= row["row_count"] <= MAX_ROWS_PER_COLLECTION):
            errors.add("invalid_protected_snapshot")
            valid = False
    return valid


def evaluate_owner_effect_stage_evidence(record, *, expected_sha, expected_base_sha):
    """Pure structural validation; no independent stage provenance is asserted."""
    if not _sha(expected_sha, HEX40) or not _sha(expected_base_sha, HEX40):
        return ["invalid_expected_sha"]
    if type(record) is not dict:
        return ["invalid_evidence_schema"]
    errors = set()
    if not _closed(record, TOP):
        errors.add("unrecognized_or_missing_evidence_fields")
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
        if not _exact(record.get(key), expected):
            errors.add("invalid_" + key)

    owner = record.get("owner")
    if not _closed(owner, OWNER_FIELDS):
        errors.add("invalid_owner_fields")
    else:
        for key in (
            "server_bound_owner_authenticated",
            "foreign_owner_binding_denied",
            "revoked_owner_denied",
            "journal_view_permission_checked",
            "no_new_http_route_exposed",
        ):
            if not _exact(owner.get(key), True):
                errors.add("owner_security_unverified")
        if not _exact(owner.get("denials_disclosed_original_data"), False):
            errors.add("owner_denial_leak_unexcluded")

    flags = record.get("flags")
    if not _closed(flags, FLAG_FIELDS):
        errors.add("invalid_flag_fields")
    else:
        for key in (
            "production_monitor_flags_off", "stage_flags_off_before",
            "stage_flags_off_after", "worker_not_started",
            "finance_writer_unchanged",
        ):
            if not _exact(flags.get(key), True):
                errors.add("unsafe_activation_or_writer_state")
        if not _exact(flags.get("posting_or_replay_requested"), False):
            errors.add("unsafe_post_or_replay_activity")

    proofs = record.get("probes")
    if not _closed(proofs, PROBES):
        errors.add("missing_or_extra_probes")
    else:
        vat = proofs["native_input_vat"]
        if not _closed(vat, VAT_FIELDS):
            errors.add("invalid_vat_proof_fields")
        else:
            if (not _exact(vat.get("enabled"), True)
                    or vat.get("scope") != "one_native_supplier_input_vat"
                    or vat.get("status") != "verified"
                    or vat.get("coverage") != "partial"
                    or vat.get("count") is not None
                    or not _exact(vat.get("source_reads_performed"), True)
                    or not _exact(vat.get("one_journal_verified"), True)
                    or not _exact(vat.get("original_source_full_inventory_verified"), False)
                    or not _exact(vat.get("committed_gl_full_inventory_verified"), False)
                    or not _exact(vat.get("financial_posting_performed"), False)
                    or not _exact(vat.get("writes_performed"), False)):
                errors.add("native_vat_one_journal_not_verified")

        expense = proofs["legacy_general_expense"]
        if not _closed(expense, EXPENSE_FIELDS):
            errors.add("invalid_expense_proof_fields")
        else:
            expected = (
                _exact(expense.get("enabled"), True)
                and expense.get("scope") == "one_legacy_general_expense_group"
                and expense.get("status") == "verified_partial"
                and expense.get("coverage") == "partial"
                and expense.get("count") is None
                and _exact(expense.get("source_reads_performed"), True)
                and _exact(expense.get("one_legacy_group_shape_matched"), True)
                and _exact(expense.get("sealed_journal_verified"), False)
                and _exact(expense.get("bank_statement_or_balance_verified"), False)
                and _exact(expense.get("original_source_full_inventory_verified"), False)
                and _exact(expense.get("committed_gl_full_inventory_verified"), False)
                and _exact(expense.get("financial_posting_performed"), False)
                and _exact(expense.get("writes_performed"), False)
            )
            if not expected:
                errors.add("legacy_expense_one_group_not_verified")
            paid = expense.get("bank_paid_expense")
            checked = expense.get("one_bank_cash_mirror_checked")
            matched = expense.get("one_bank_cash_mirror_matched")
            if type(paid) is not bool or (
                paid is True and (
                    not _exact(checked, True) or not _exact(matched, True)
                )
            ) or (
                paid is False and (
                    not _exact(checked, False) or not _exact(matched, False)
                )
            ):
                errors.add("bank_cash_mirror_state_unverified")

    before, after = record.get("immutable_before"), record.get("immutable_after")
    before_valid = _snapshot_state(before, errors)
    after_valid = _snapshot_state(after, errors)
    if before_valid and after_valid and before != after:
        # Could be a legitimate concurrent writer: caller must independently
        # resolve it, never interpret a changed digest as monitor-caused posting.
        errors.add("snapshot_changed_or_concurrent_writer_inconclusive")
    return sorted(errors)


def _reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result


def _reject_nonfinite(_value):
    raise ValueError("nonfinite_number")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Offline one-effect stage metadata structure check")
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
            raw, object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_nonfinite,
        )
    except (OSError, UnicodeError, ValueError):
        print(json.dumps({
            "status": "rejected", "reason_codes": ["unreadable_evidence"],
            "real_owner_stage_independently_verified": False,
            "deployment_authorized": False,
        }, sort_keys=True))
        return 2
    reasons = evaluate_owner_effect_stage_evidence(
        record, expected_sha=args.expected_sha,
        expected_base_sha=args.expected_accounting_base_sha,
    )
    print(json.dumps({
        "status": "rejected" if reasons else "structure_valid_manual_verification_required",
        "reason_codes": reasons,
        "real_owner_stage_independently_verified": False,
        "deployment_authorized": False,
    }, sort_keys=True))
    return 1 if reasons else 0


if __name__ == "__main__":
    raise SystemExit(main())
