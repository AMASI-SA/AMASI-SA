"""Offline structural review of owner-stage receipt-preview evidence.

This module does not fetch data, authenticate a user, query a database, post a
journal, enable feature flags, or certify that an attestation is genuine.
It only refuses incomplete/inconsistent *sanitized* evidence supplied by an
independent, separately authorized stage reviewer. A structural PASS is NOT
owner acceptance, source completeness, or release permission.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

SCHEMA = "mezan-monitor-owner-stage-evidence-v1"
HEX40 = re.compile(r"[0-9a-f]{40}\Z")
HEX64 = re.compile(r"[0-9a-f]{64}\Z")
COLLECTIONS = (
    "bank_receipts",
    "daily_movements",
    "settlement_drafts",
    "journal_groups",
    "journal_entries",
    "operational_balances",
    "monitor_headers",
    "monitor_items",
)
MAX_PAGES = 21
MAX_RECEIPTS = 512
PAGE_SIZE = 25

# Closed schemas: the stage handoff is metadata-only, not a channel for raw
# bank messages, customer details, credentials, source rows or screenshots.
# Reject even harmless-looking unexpected fields instead of silently ignoring
# potentially sensitive payloads.
TOP_LEVEL_FIELDS = frozenset({
    "schema", "candidate_sha", "environment", "synthetic_only",
    "production_contacted", "financial_posting_performed",
    "independent_readonly_capture_attested", "sanitized_output_attested",
    "owner_session", "access_tests", "interaction",
    "immutable_before", "immutable_after", "pages",
})
OWNER_FIELDS = frozenset({"stage_owner_authenticated", "journal_view_permission"})
ACCESS_FIELDS = frozenset({
    "staff_status", "foreign_owner_status", "revoked_status",
    "non_get_status", "denials_contain_source_data",
})
INTERACTION_FIELDS = frozenset({
    "preview_gets_before_click", "mutating_http_requests",
    "explicit_owner_click", "previous_alerts_preserved",
    "switches_off_before", "switches_off_after", "source_logs_redacted",
    "manifest_change_rejected", "overlarge_manifest_rejected",
})
PAGE_FIELDS = frozenset({
    "coverage", "count", "page_offset", "manifest_digest",
    "inspected_receipts", "next_offset", "financial_posting_performed",
    "source_full_inventory_verified", "source_reads_performed",
})


def _closed_schema(payload, allowed):
    return type(payload) is dict and set(payload) == allowed


def _exact_bool(value, expected):
    return type(value) is bool and value is expected


def _nonnegative_int(value):
    return type(value) is int and value >= 0


def _sha(value, pattern):
    return type(value) is str and bool(pattern.fullmatch(value))


def evaluate_sanitized_evidence(evidence, *, expected_sha):
    """Return machine-readable reason codes; never echo sensitive evidence.

    The caller MUST independently authenticate stage provenance, owner identity,
    source-fingerprint collection, and the original receipts. Input booleans
    are unverified assertions, not proof of their own authenticity.
    """
    errors = set()
    if not _sha(expected_sha, HEX40):
        return ["invalid_expected_sha"]
    if type(evidence) is not dict:
        return ["invalid_schema"]
    if not _closed_schema(evidence, TOP_LEVEL_FIELDS):
        errors.add("unrecognized_or_missing_evidence_fields")

    if evidence.get("schema") != SCHEMA:
        errors.add("invalid_schema")
    if evidence.get("candidate_sha") != expected_sha:
        errors.add("candidate_sha_mismatch")
    if evidence.get("environment") != "isolated_stage":
        errors.add("not_isolated_stage")
    for key, expected in (
        ("synthetic_only", False),
        ("production_contacted", False),
        ("financial_posting_performed", False),
        ("independent_readonly_capture_attested", True),
        ("sanitized_output_attested", True),
    ):
        if not _exact_bool(evidence.get(key), expected):
            errors.add("invalid_" + key)

    owner = evidence.get("owner_session")
    if not _closed_schema(owner, OWNER_FIELDS):
        errors.add("invalid_owner_field_schema")
    if type(owner) is not dict or any(
        not _exact_bool(owner.get(key), True)
        for key in ("stage_owner_authenticated", "journal_view_permission")
    ):
        errors.add("unverified_owner_session")

    access = evidence.get("access_tests")
    if type(access) is not dict:
        errors.add("missing_access_tests")
    else:
        if not _closed_schema(access, ACCESS_FIELDS):
            errors.add("invalid_access_field_schema")
        for key in ("staff_status", "foreign_owner_status", "revoked_status"):
            if access.get(key) != 403 or type(access.get(key)) is not int:
                errors.add("access_denial_unverified")
        if type(access.get("non_get_status")) is not int or access["non_get_status"] not in (404, 405):
            errors.add("non_get_not_rejected")
        if not _exact_bool(access.get("denials_contain_source_data"), False):
            errors.add("permission_leak_not_excluded")

    interaction = evidence.get("interaction")
    if type(interaction) is not dict:
        errors.add("missing_interaction")
    else:
        if not _closed_schema(interaction, INTERACTION_FIELDS):
            errors.add("invalid_interaction_field_schema")
        for key in ("preview_gets_before_click", "mutating_http_requests"):
            if type(interaction.get(key)) is not int or interaction[key] != 0:
                errors.add("unexpected_request_activity")
        for key in (
            "explicit_owner_click", "previous_alerts_preserved",
            "switches_off_before", "switches_off_after",
            "source_logs_redacted", "manifest_change_rejected",
            "overlarge_manifest_rejected",
        ):
            if not _exact_bool(interaction.get(key), True):
                errors.add("missing_" + key)

    before, after = evidence.get("immutable_before"), evidence.get("immutable_after")
    if type(before) is not dict or type(after) is not dict or (
        set(before) != set(COLLECTIONS) or set(after) != set(COLLECTIONS)
    ):
        errors.add("incomplete_immutable_inventory")
    else:
        for collection in COLLECTIONS:
            left, right = before[collection], after[collection]
            if type(left) is not dict or type(right) is not dict:
                errors.add("invalid_immutable_inventory")
                continue
            if any(
                not _sha(entry.get("sha256"), HEX64)
                or not _nonnegative_int(entry.get("row_count"))
                or set(entry) != {"sha256", "row_count"}
                for entry in (left, right)
            ):
                errors.add("invalid_immutable_inventory")
            if left != right:
                errors.add("immutable_inventory_changed")

    pages = evidence.get("pages")
    if type(pages) is not list or not 1 <= len(pages) <= MAX_PAGES:
        errors.add("invalid_pages")
    else:
        expected_offset, digest, inspected_total = 0, None, 0
        for i, page in enumerate(pages):
            if type(page) is not dict:
                errors.add("invalid_page")
                continue
            if not _closed_schema(page, PAGE_FIELDS):
                errors.add("invalid_page_field_schema")
            required = (
                page.get("coverage") == "partial"
                and "count" in page and page["count"] is None
                and _exact_bool(page.get("financial_posting_performed"), False)
                and _exact_bool(page.get("source_full_inventory_verified"), False)
                and _exact_bool(page.get("source_reads_performed"), True)
            )
            if not required:
                errors.add("invalid_partial_page")
            if not _sha(page.get("manifest_digest"), HEX64):
                errors.add("invalid_manifest_digest")
            elif digest is not None and page["manifest_digest"] != digest:
                errors.add("changed_source_manifest")
            else:
                digest = page["manifest_digest"]
            offset = page.get("page_offset")
            inspected = page.get("inspected_receipts")
            if (type(offset) is not int or offset != expected_offset
                    or not _nonnegative_int(inspected)
                    or inspected > PAGE_SIZE):
                errors.add("invalid_page_bounds")
                continue
            inspected_total += inspected
            continuation = page.get("next_offset")
            if i + 1 == len(pages):
                if continuation is not None:
                    errors.add("unfinished_page_sequence")
            elif (type(continuation) is not int
                    or continuation != offset + PAGE_SIZE
                    or continuation > MAX_RECEIPTS):
                errors.add("invalid_continuation")
            else:
                expected_offset = continuation
        if inspected_total > MAX_RECEIPTS:
            errors.add("manifest_too_large")

    return sorted(errors)


def _reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result


def _reject_nonfinite_number(_value):
    raise ValueError("nonfinite_json_number")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Offline stage evidence STRUCTURE check only")
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--expected-sha", required=True)
    args = parser.parse_args(argv)
    try:
        # Bound input to 1 MiB; never reproduce the payload or source details.
        with args.evidence.open("rb") as handle:
            raw = handle.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise ValueError("evidence_too_large")
        data = json.loads(
            raw, object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_nonfinite_number,
        )
    except (OSError, ValueError, UnicodeError):
        print(json.dumps({"status": "rejected", "reason_codes": ["unreadable_evidence"],
                          "deployment_authorized": False}, sort_keys=True))
        return 2
    errors = evaluate_sanitized_evidence(data, expected_sha=args.expected_sha)
    print(json.dumps({
        "status": "rejected" if errors else "structure_valid_manual_verification_required",
        "reason_codes": errors,
        "real_owner_stage_independently_verified": False,
        "deployment_authorized": False,
    }, sort_keys=True))
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
