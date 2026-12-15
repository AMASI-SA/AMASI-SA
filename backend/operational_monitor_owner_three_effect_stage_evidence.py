"""Offline metadata-only three-probe stage handoff. NO production/stage access.

Adds one exact successful supplier payment -> sealed V2 journal proof to the
existing VAT and legacy general expense stage evidence *structure* checks.
Never reads Mongo, logs private payloads, authenticates owner credentials,
runs a worker, inspects bank statements or approves any deployment.

The independent reviewer MUST attest all input booleans/fingerprints privately.
Structurally valid JSON is NOT genuine real-owner stage evidence.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import operational_monitor_owner_effect_stage_evidence as original

SCHEMA = "mezan-monitor-owner-three-effect-stage-evidence-v2"
ONE_NEW_COLLECTION = "mz2_supplier_payment_operations"
PROTECTED = (*original.PROTECTED, ONE_NEW_COLLECTION)
PROBES = frozenset({"native_input_vat", "legacy_general_expense", "native_supplier_payment"})
SUPPLIER_FIELDS = frozenset({
    "enabled", "scope", "status", "coverage", "count",
    "source_reads_performed", "original_source_full_inventory_verified",
    "committed_gl_full_inventory_verified", "one_sealed_journal_verified",
    "bank_statement_or_balance_verified", "financial_posting_performed",
    "writes_performed", "source_date_riyadh_utc_seal_compared",
})
MAX_BYTES = 256 * 1024
MAX_ROW_COUNT = original.MAX_ROWS_PER_COLLECTION


def _snapshot(value):
    return (
        type(value) is dict and set(value) == original.SNAPSHOT_FIELDS
        and original._sha(value.get("sha256"), original.HEX64)
        and type(value.get("row_count")) is int
        and 0 <= value["row_count"] <= MAX_ROW_COUNT
    )


def _supplier_proof(value):
    if type(value) is not dict or set(value) != SUPPLIER_FIELDS:
        return ["invalid_supplier_payment_proof_fields"]
    expected = (
        original._exact(value.get("enabled"), True)
        and value.get("scope") == "one_native_supplier_payment_v2"
        and value.get("status") == "verified"
        and value.get("coverage") == "partial"
        and "count" in value and value["count"] is None
        and original._exact(value.get("source_reads_performed"), True)
        and original._exact(value.get("one_sealed_journal_verified"), True)
        and original._exact(value.get("source_date_riyadh_utc_seal_compared"), True)
        and original._exact(value.get("original_source_full_inventory_verified"), False)
        and original._exact(value.get("committed_gl_full_inventory_verified"), False)
        and original._exact(value.get("bank_statement_or_balance_verified"), False)
        and original._exact(value.get("financial_posting_performed"), False)
        and original._exact(value.get("writes_performed"), False)
    )
    return [] if expected else ["supplier_payment_original_journal_or_date_unverified"]


def evaluate_owner_three_effect_stage_evidence(record, *, expected_sha, expected_base_sha):
    """Fail-closed structural review; never certifies source/fingerprint provenance."""
    if not original._sha(expected_sha, original.HEX40) or not original._sha(
        expected_base_sha, original.HEX40
    ):
        return ["invalid_expected_sha"]
    if type(record) is not dict:
        return ["invalid_evidence_schema"]
    errors = set()
    if not original._closed(record, original.TOP):
        errors.add("unrecognized_or_missing_evidence_fields")
    if record.get("schema") != SCHEMA:
        errors.add("invalid_evidence_schema")

    proofs = record.get("probes")
    if not original._closed(proofs, PROBES):
        errors.add("missing_or_extra_probes")
    else:
        errors.update(_supplier_proof(proofs["native_supplier_payment"]))

    before = record.get("immutable_before")
    after = record.get("immutable_after")
    inventory_valid = (
        type(before) is dict and type(after) is dict
        and set(before) == set(PROTECTED) and set(after) == set(PROTECTED)
    )
    if not inventory_valid:
        errors.add("three_effect_protected_inventory_incomplete")
    else:
        if not _snapshot(before[ONE_NEW_COLLECTION]) or not _snapshot(
            after[ONE_NEW_COLLECTION]
        ):
            errors.add("invalid_supplier_payment_snapshot")
        elif before[ONE_NEW_COLLECTION] != after[ONE_NEW_COLLECTION]:
            # A concurrent writer makes the experiment inconclusive, never a
            # finding that the monitor itself changed production money.
            errors.add("supplier_payment_snapshot_changed_or_inconclusive")

    # Reuse ALL existing first-version VAT/legacy/owner/flags guards without
    # weakening them or rewriting prior accepted schema. Remove only the new
    # isolated-scope collection/probe, never alter their original metadata.
    legacy = dict(record)
    legacy["schema"] = original.SCHEMA
    if type(proofs) is dict:
        legacy["probes"] = {
            k: v for k, v in proofs.items() if k != "native_supplier_payment"
        }
    for field in ("immutable_before", "immutable_after"):
        rows = record.get(field)
        if type(rows) is dict:
            legacy[field] = {k: v for k, v in rows.items() if k != ONE_NEW_COLLECTION}
    errors.update(original.evaluate_owner_effect_stage_evidence(
        legacy, expected_sha=expected_sha, expected_base_sha=expected_base_sha
    ))
    return sorted(errors)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Offline STRUCTURE ONLY check for three independent one-record stage probes"
    )
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--expected-sha", required=True)
    parser.add_argument("--expected-accounting-base-sha", required=True)
    args = parser.parse_args(argv)
    try:
        with args.evidence.open("rb") as handle:
            content = handle.read(MAX_BYTES + 1)
        if len(content) > MAX_BYTES:
            raise ValueError("evidence_outside_byte_bound")
        record = json.loads(
            content, object_pairs_hook=original._reject_duplicate_keys,
            parse_constant=original._reject_nonfinite,
        )
    except (OSError, ValueError, UnicodeError):
        print(json.dumps({
            "status": "rejected", "reason_codes": ["unreadable_evidence"],
            "real_owner_stage_independently_verified": False,
            "deployment_authorized": False,
        }, sort_keys=True))
        return 2
    reasons = evaluate_owner_three_effect_stage_evidence(
        record,
        expected_sha=args.expected_sha,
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
