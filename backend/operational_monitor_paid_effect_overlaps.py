"""Explicit duplicate/alternative effects for one ALREADY recorded provider capture.

This pure review-only helper inspects actual saved Mezan financial identities,
not a webhook job marker, paid-looking order status or Salla list receipt.
It can veto a "matched clean" observation if a second route may have credited
the same original money. It NEVER authorizes a journal, changes balances,
or treats a missing optional collection as an empty original inventory.
"""
from __future__ import annotations

MAX_SAVED_ROWS = 40000
MAX_SAVED_FACTS = 75000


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
    if any(not isinstance(key, str) for key in facts):
        return True, "explicit_provider_alternative_inventory_unverified"

    # A stored provider statement principal for this order is separate from
    # the native "capture:<ref>" fact: never silently certify two paths as one.
    if any(
        key.startswith("provider_statement_payment:")
        and (key.startswith("provider_statement_payment:" + order_id + ":")
             or isinstance(value, dict) and str(value.get("order_id")) == order_id)
        for key, value in facts.items()
    ):
        return True, "provider_statement_payment_already_recorded_or_conflicted"

    if ("cod_collection:" + order_id in facts
            or "cod:" + order_id in obligations):
        return True, "cod_collection_or_receivable_overlap"

    if any(_same_order(row, order_id, order_number) for row in returns + exchanges):
        return True, "customer_return_or_exchange_overlap"

    # A manual collection can be pending and subsequently approved; do not
    # treat only approved entries as a second source of truth.
    if any(
        _same_order(row, order_id, order_number)
        or row.get("reference") == capture_reference
        for row in collections
    ):
        return True, "customer_collection_pending_or_existing"

    # An explicit bank receipt or transfer for the same order can be distinct
    # from an unrelated provider settlement allocated to its provider claim.
    if any(
        (row.get("party_type") in {"bank", "cash"}
         and (_same_order(row, order_id, order_number)
              or row.get("request_id") == "order-bank:" + order_id
              or row.get("reference") == capture_reference
              or row.get("transaction_reference") == capture_reference))
        for row in movements
    ):
        return True, "bank_or_cash_order_receipt_overlap"

    # Another order may already carry the same native payment reference under
    # its canonical cumulative provider-page fact (no capture:<ref> fact).
    if any(
        key.startswith("provider_order_balance:")
        and isinstance(row, dict)
        and row.get("transaction_reference") == capture_reference
        and str(row.get("order_id")) != order_id
        for key, row in facts.items()
    ):
        return True, "capture_reference_reused_by_another_order"

    return False, None
