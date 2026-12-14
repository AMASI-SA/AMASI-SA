"""Explicit duplicate/alternative effects for one native provider capture.

This pure review-only helper inspects actual saved Mezan financial identities,
not a webhook job marker, paid-looking order status or Salla list receipt.
It vetoes clean, missing and partially posted results if another route may cover
the same original money. It NEVER authorizes a journal, changes balances,
or treats a missing optional collection as an empty original inventory.
"""
from __future__ import annotations

MAX_SAVED_ROWS = 40000
MAX_SAVED_FACTS = 75000
MAX_NESTED_ROWS = 75000
UNVERIFIED = "explicit_provider_alternative_inventory_unverified"
ALTERNATE = "alternate_recorded_payment_or_settlement_requires_matching"
REUSED = "capture_reference_reused_by_another_order"


def _linked_claim(key, parent):
    return key == parent or key.startswith(parent + ":")


def _linked_effect(key, parent):
    return _linked_claim(key, parent) or _linked_claim(key, "credit:" + parent)


def _fact_overlap(facts, oid, number, reference, page_keys):
    """Inspect the same page, split tender and statement identities as the ledger."""
    budget = MAX_NESTED_ROWS
    for key, row in facts.items():
        if not isinstance(key, str):
            return UNVERIFIED
        if page_keys is not None and key in page_keys:
            continue  # Already reconciled by the cumulative paid-page reader.
        if not key.startswith(("capture:", "refund:", "provider_order_balance:",
                               "provider_payment_registry:", "provider_payment:",
                               "provider_split:", "provider_statement_payment:")):
            continue
        if not isinstance(row, dict):
            return UNVERIFIED
        # Current paid pages create immutable receipts and a registry. The
        # retained first-page summary can be absent even when money exists.
        if key.startswith(("provider_payment_registry:", "provider_payment:")):
            if key == "provider_payment_registry:" + oid or _same_order(row, oid, number):
                return ALTERNATE
            if not row.get("order_id") or not row.get("order_number"):
                return UNVERIFIED
            if key.startswith("provider_payment_registry:"):
                links = row.get("obligation_ids")
                if (key != "provider_payment_registry:" + str(row["order_id"])
                        or not isinstance(links, dict) or len(links) > 5):
                    return UNVERIFIED
                if page_keys is not None:
                    linked = row.get("entries")
                    if (not isinstance(linked, list) or len(linked) > min(1024, budget)
                            or any(not isinstance(k, str) or k in page_keys for k in linked)):
                        return UNVERIFIED
                    budget -= len(linked)
                identities = links.values()
            else:
                if row.get("id") != key:
                    return UNVERIFIED
                identities = [row[k] for k in ("ledger_id", "legacy_obligation_id") if k in row]
            for identity in identities:
                if not isinstance(identity, str) or not identity:
                    return UNVERIFIED
                if _linked_effect(identity, "provider:" + oid):
                    return ALTERNATE
            continue
        if key.startswith("provider_statement_payment:"):
            if (_linked_claim(key, "provider_statement_payment:" + oid)
                    or _same_order(row, oid, number)):
                return "provider_statement_payment_already_recorded_or_conflicted"
            rows, field = row.get("sources"), "event_reference"
        elif key.startswith("provider_split:"):
            evidence = row.get("evidence")
            if key == "provider_split:" + oid or _same_order(evidence, oid, number):
                return ALTERNATE
            if not isinstance(evidence, dict):
                return UNVERIFIED
            rows, field = evidence.get("tenders"), "reference"
        else:
            if page_keys is not None and reference and key == "capture:" + reference:
                return REUSED
            if (page_keys is not None or key != "capture:" + reference) and (
                    _same_order(row, oid, number) or key == "provider_order_balance:" + oid):
                return ALTERNATE
            if reference and key.startswith("provider_order_balance:") and row.get("transaction_reference") == reference:
                return REUSED
            if not row.get("order_id"):
                return UNVERIFIED
            continue
        if not isinstance(rows, list) or not rows or len(rows) > budget:
            return UNVERIFIED
        budget -= len(rows)
        for item in rows:
            if not isinstance(item, dict):
                return UNVERIFIED
            value = item.get(field)
            if reference and value == reference:
                return REUSED
            # A statement may have no provider reference. A split leg must have one.
            if (field == "reference" or value is not None) and (
                    not isinstance(value, str) or not value.strip()):
                return UNVERIFIED
    return None


def _same_order(row, oid, number):
    return isinstance(row, dict) and (
        row.get("order_id") is not None and str(row.get("order_id")) == oid
        or row.get("order_number") is not None and str(row.get("order_number")) == number
    )


def explicit_order_effect_overlap(
    state, *, order_id, order_number, provider, capture_reference,
):
    """Return (overlap_needs_review, stable_code); NO authorizations.

    This checks *explicitly linked* alternative financial records. A statement
    or manual receipt for another order remains unrelated; a pooled payout
    needs the separate canonical historical settlement check before a missing
    classification. This function also runs for otherwise fully MATCHED
    capture+provider-obligation pairs.
    """
    if not isinstance(state, dict) or not all(
        isinstance(x, str) and 0 < len(x) <= 180
        for x in (order_id, order_number, provider, capture_reference)
    ):
        return True, "explicit_provider_overlap_identity_invalid"
    return _overlap(state, order_id, order_number, capture_reference, page_keys=None)


def paid_page_overlap(state, order_id, order_number, reference, checked_keys):
    """A page may legitimately have no gateway reference. Never skip a capture."""
    if not isinstance(checked_keys, set) or (reference is not None and (
            not isinstance(reference, str) or not 0 < len(reference) <= 180)):
        return True, UNVERIFIED
    return _overlap(state, order_id, order_number, reference, page_keys=checked_keys)


def _overlap(state, order_id, order_number, capture_reference, *, page_keys):
    engine = state.get("engine")
    facts = engine.get("facts") if isinstance(engine, dict) else None
    obligations = engine.get("obligations") if isinstance(engine, dict) else None
    movements = state.get("movements")
    collections = state.get("customer_collections")
    returns = state.get("customer_returns")
    exchanges = state.get("customer_exchanges")
    if (not isinstance(facts, dict) or len(facts) > MAX_SAVED_FACTS
            or not isinstance(obligations, dict) or len(obligations) > MAX_SAVED_FACTS
            or not all(isinstance(rows, list) and len(rows) <= MAX_SAVED_ROWS
                       for rows in (movements, collections, returns, exchanges))):
        return True, "explicit_provider_alternative_inventory_unverified"
    if any(not isinstance(row, dict) for rows in (
        movements, collections, returns, exchanges
    ) for row in rows):
        return True, "explicit_provider_alternative_inventory_unverified"
    reason = _fact_overlap(facts, order_id, order_number, capture_reference, page_keys)
    if reason:
        return True, reason

    parent = "provider:" + order_id
    for key, obligation in obligations.items():
        if not isinstance(key, str):
            return True, UNVERIFIED
        if key != parent and (_linked_effect(key, parent) or (
                key.startswith(("provider:", "credit:provider:", "cod:"))
                and _same_order(obligation, order_id, order_number))):
            return True, ALTERNATE

    if ("cod_collection:" + order_id in facts
            or "cod:" + order_id in obligations):
        return True, "cod_collection_or_receivable_overlap"

    if any(_same_order(row, order_id, order_number) for row in returns + exchanges):
        return True, "customer_return_or_exchange_overlap"

    # A manual collection can be pending and subsequently approved; do not
    # treat only approved entries as a second source of truth.
    for row in collections:
        if (_same_order(row, order_id, order_number)
                or capture_reference and row.get("reference") == capture_reference):
            if row.get("status") == "confirmed" and _same_order(row, order_id, order_number):
                return True, ALTERNATE
            return True, "customer_collection_pending_or_existing"

    budget = MAX_NESTED_ROWS
    for row in movements:
        if row.get("party_type") == "provider" and (
                _same_order(row, order_id, order_number)
                or str(row.get("original_order_number")) == order_number):
            return True, ALTERNATE
        if (row.get("request_id") == "order-bank:" + order_id
                or row.get("party_type") in ("bank", "cash") and (
                    _same_order(row, order_id, order_number)
                    or str(row.get("original_order_number")) == order_number
                    or capture_reference and row.get("reference") == capture_reference
                    or capture_reference and row.get("transaction_reference") == capture_reference)):
            return True, "bank_or_cash_order_receipt_overlap"
        allocations = row.get("allocations", [])
        if not isinstance(allocations, list) or len(allocations) > budget:
            return True, UNVERIFIED
        budget -= len(allocations)
        for item in allocations:
            key = item.get("obligation_id") if isinstance(item, dict) else None
            if not isinstance(key, str) or not key.strip():
                return True, UNVERIFIED
            if _linked_effect(key, parent):
                return True, ALTERNATE

    return False, None
