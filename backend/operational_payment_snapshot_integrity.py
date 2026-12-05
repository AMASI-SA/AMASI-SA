"""Read-only integrity review of the *existing* operational balance snapshot.

This is NOT a fresh Salla/BNPL statement reconciliation, an automatic journal
writer, or a claim that an unobserved payment is unpaid. It reports confirmed
customer collection cases and canonical capture facts already in the owner's
operational aggregate. Never mutates the supplied snapshot.
"""
from __future__ import annotations

from collections import Counter
from hashlib import sha256
import json
from bson.json_util import default as bson_default, CANONICAL_JSON_OPTIONS
from decimal import Decimal, InvalidOperation

from operational_financial_activity_runtime import preparation_checkpoint
from operational_payment_integrity_groups import CaptureGroups


class IntegrityLimit(ValueError):
    """The entire financial section is unavailable; never imply zero receipts."""


def bounded(rows, kind, code):
    if not isinstance(rows, kind):
        raise ValueError(code)
    if len(rows) > MAX_CASES:
        raise IntegrityLimit(code.replace('_invalid', '_limit'))


def checked(rows):
    for index, row in enumerate(rows):
        if index % 128 == 0:
            preparation_checkpoint()
        yield row

MAX_CASES = 20000
MAX_ISSUES = 100


def preservation(state):
    """Hash both complete saved sections. A missing section is never a zero balance."""
    result = {}
    encoder = json.JSONEncoder(sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False,
                               default=lambda value: bson_default(value, json_options=CANONICAL_JSON_OPTIONS))
    for key, kind in (('openings', dict), ('movements', list)):
        rows = state.get(key)
        if rows is None:
            result[key] = None
            continue
        if not isinstance(rows, kind):
            raise ValueError('operational_' + key + '_scope_invalid')
        h = sha256()
        for block in checked(encoder.iterencode(rows)):
            h.update(block.encode('utf-8'))
        result[key] = {'count': len(rows), 'sha256': h.hexdigest()}
    return result


def bank_candidates(cases, movements):
    """Index only referenced movements; preserve exact existing monetary matching."""
    refs = {case['reference']: [] for case in checked(cases) if isinstance(case, dict)
            and case.get('status') == 'confirmed' and case.get('destination_type') == 'bank'
            and isinstance(case.get('reference'), str) and case['reference']}
    if not refs:
        return refs
    if not isinstance(movements, list):
        raise ValueError('operational_movements_scope_invalid')
    for movement in checked(movements):
        if not isinstance(movement, dict):
            raise ValueError('operational_movements_scope_invalid')
        first, second = movement.get('reference'), movement.get('bank_transaction_reference')
        for ref in ((first,) if first == second else (first, second)):
            if isinstance(ref, str) and ref in refs:
                refs[ref].append(movement)
            elif ref is not None and not isinstance(ref, (str, int, float, bool)):
                raise ValueError('operational_movements_scope_invalid')
    return refs


def _money(value):
    if not isinstance(value, (str, int, float, Decimal)) or isinstance(value, bool) or len(str(value)) > 32:
        return None
    try:
        result = Decimal(str(value))
        if not result.is_finite() or result <= 0 or result != result.quantize(Decimal("0.01")):
            return None
        return format(result, ".2f")
    except (ValueError, InvalidOperation, TypeError):
        return None


def audit_payment_snapshot(state: dict, *, max_issues: int = MAX_ISSUES) -> dict:
    """Summarize reference collisions, unlinked extra payments and capture conflicts.

    All evidence is from the passed immutable snapshot. Missing external
    payment events are unknown, not counted as unpaid. No bank balances,
    account balances, opening values or patient/customer data are included.
    """
    if not isinstance(state, dict) or not isinstance(state.get("engine", {}), dict):
        raise ValueError("operational_snapshot_invalid")
    if type(max_issues) is not int or not 0 <= max_issues <= MAX_ISSUES:
        raise ValueError("operational_issue_limit_invalid")
    cases = state.get("customer_collections", [])
    bounded(cases, list, "operational_collection_scope_invalid")
    facts = state.get("engine", {}).get("facts", {})
    if not isinstance(facts, dict):
        raise ValueError("operational_fact_scope_invalid")

    from operational_customer_collection_effects import collection_reference_match
    issues = []
    counts = Counter()
    keys = {}
    seen_ids = set()

    def record(code, case=None):
        counts[code] += 1
        if len(issues) < max_issues:
            entry = {"code": code}
            if isinstance(case, dict):
                # Financially scoped identifiers only, no notes/customer PII.
                entry.update({key: case[key] for key in ("id", "order_number")
                              if isinstance(case.get(key), str) and len(case[key]) <= 160})
            issues.append(entry)

    groups = CaptureGroups(state, record)
    indexed_banks = bank_candidates(cases, state.get("movements", []))
    for case in checked(cases):
        if not isinstance(case, dict):
            record("collection_case_invalid")
            continue
        if case.get("status") != "confirmed":
            counts["collection_not_confirmed"] += 1
            continue
        counts["collections_confirmed"] += 1
        identifier = case.get("id")
        if not isinstance(identifier, str) or not identifier or identifier in seen_ids:
            record("collection_identity_invalid", case)
            continue
        seen_ids.add(identifier)
        kind, provider, ref = (case.get("destination_type"), case.get("destination_id"), case.get("reference"))
        order, amount, currency = (case.get("order_id"), _money(case.get("amount")), case.get("currency"))
        if not isinstance(kind, str) or kind not in {"provider", "bank"} or not isinstance(provider, str) or not provider or not isinstance(ref, str) or not ref or amount is None or not order or currency != "SAR":
            record("collection_financial_fields_invalid", case)
            continue
        key = (kind, provider, ref)
        signature = (str(order), amount, currency)
        if key in keys:
            record("collection_reference_duplicate" if keys[key] == signature
                   else "collection_reference_conflict", case)
            continue
        keys[key] = signature
        try:
            source = {**state, "movements": indexed_banks[ref]} if kind == "bank" else state
            link = collection_reference_match(source, case)
        except (ValueError, KeyError, TypeError, ArithmeticError, AttributeError):
            record("collection_source_conflict", case)
            continue
        if link:
            counts["collections_source_matched"] += 1
        else:
            record("collection_source_unmatched", case)

    inbox = state.get("payment_event_evidence_inbox", {})
    bounded(inbox, dict, "operational_payment_inbox_scope_invalid")
    for key, evidence in checked(inbox.items()):
        if isinstance(evidence, dict):
            groups.evidence(key, evidence)
        if not isinstance(evidence, dict):
            record("payment_evidence_record_invalid")
        elif evidence.get("status") == "already_recognized":
            counts["payment_evidence_already_recognized"] += 1
        elif evidence.get("status") == "evidence_received":
            counts["payment_evidence_pending_projection"] += 1
        elif evidence.get("status") == "conflict":
            record("payment_evidence_conflict")
        else:
            record("payment_evidence_status_invalid")

    reviews = state.get("payment_evidence_review_inbox", {})
    bounded(reviews, dict, "operational_payment_review_scope_invalid")
    for pending in checked(reviews.values()):
        if not isinstance(pending, dict):
            record("payment_review_record_invalid")
        elif pending.get("status") == "pending_evidence":
            record("payment_review_needs_evidence",
                   {"order_number": pending.get("order_id")})
        else:
            counts["payment_review_not_pending"] += 1

    # Capture IDs are authoritative only within the existing projection.
    # Never invent a transaction from order status or a statement row alone.
    for key, fact in checked(facts.items()):
        if not isinstance(key, str) or not key.startswith("capture:"):
            continue
        counts["canonical_capture_facts"] += 1
        if counts["canonical_capture_facts"] > MAX_CASES:
            raise IntegrityLimit("operational_capture_scope_limit")
        groups.capture(key[len("capture:"):], fact)
    canonical = groups.result()
    return {
        "status": "complete", "canonical_receipts": canonical, "preservation": preservation(state),
        "scope": "saved_operational_snapshot_only", "enumeration_complete": True,
        "external_payment_completeness_verified": False,
        "snapshot_as_of": state.get("engine", {}).get("as_of"),
        "revision": state.get("revision"),
        "counts": dict(sorted(counts.items())),
        "issues": issues,
        "issues_truncated": sum(n for code, n in counts.items() if code not in
                                 {"collection_not_confirmed", "collections_confirmed",
                                  "collections_source_matched", "canonical_capture_facts",
                                  "payment_evidence_already_recognized", "payment_evidence_pending_projection",
                                  "payment_review_not_pending"}) > len(issues),
        "safe_for_automatic_posting": False,
    }
