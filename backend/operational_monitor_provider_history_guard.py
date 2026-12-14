"""Conservative saved provider-history overlap veto for accounting monitoring.

Existing operational_provider_history.late_payment_blocks is the canonical
safety check for pooled settlements/provider opening allocations. This
read-only wrapper NEVER permits posting; it can only send a proposed missing
source/ledger effect back to accountant review. A missing runtime dependency
or malformed historical evidence must fail closed, not certify a gap.
"""
from __future__ import annotations

from datetime import datetime

MAX_MOVEMENTS = 40000
MAX_OPENINGS = 40000
MAX_RETURNS = 10000
MAX_REVIEWS = 15000


def _identity(value):
    if isinstance(value, str) and 0 < len(value) <= 180:
        return value
    return None


def _same_order(row, order_id, order_number):
    return isinstance(row, dict) and (
        row.get("order_id") is not None and str(row.get("order_id")) == order_id
        or row.get("order_number") is not None and str(row.get("order_number")) == order_number
    )


def review_for_prior_provider_effect(
    state, *, order_id, order_number, provider, created_at,
    observed_at, normalized,
):
    """Return (requires_review:bool, stable_reason:str|None); never mutate.

    A False return does NOT certify absence of all possible effects; only the
    separately verified inventory/eligibility attestations can do that.
    """
    if (not isinstance(state, dict) or not _identity(order_id)
            or not _identity(order_number)
            or provider not in {"salla", "tabby", "tamara", "emkan", "paypal"}
            or not isinstance(normalized, dict)):
        return True, "provider_history_scope_unverified"
    engine = state.get("engine")
    facts = engine.get("facts") if isinstance(engine, dict) else None
    obligations = engine.get("obligations") if isinstance(engine, dict) else None
    movements = state.get("movements")
    openings = state.get("openings", {})
    reviews = state.get("provider_history_reviews", {})
    customer_returns = state.get("customer_returns", [])
    customer_exchanges = state.get("customer_exchanges", [])
    collections = state.get("customer_collections", [])
    if (not isinstance(facts, dict) or not isinstance(obligations, dict)
            or not isinstance(movements, list)
            or len(movements) > MAX_MOVEMENTS
            or not isinstance(openings, dict) or len(openings) > MAX_OPENINGS
            or not isinstance(reviews, dict) or len(reviews) > MAX_REVIEWS
            or not isinstance(customer_returns, list)
            or len(customer_returns) > MAX_RETURNS
            or not isinstance(customer_exchanges, list)
            or len(customer_exchanges) > MAX_RETURNS
            or not isinstance(collections, list) or len(collections) > MAX_MOVEMENTS):
        return True, "provider_history_inventory_unverified"

    # The same order may already have a COD collection or receivable even
    # without a bank/provider movement. That proof belongs to the existing
    # delivery workflow, never to another automatic gateway capture.
    if (any(not isinstance(row, dict) for row in openings.values())
            or any(not isinstance(row, dict) for row in movements)
            or any(not isinstance(row, dict) for rows in (
                customer_returns, customer_exchanges, collections
            ) for row in rows)):
        return True, "provider_history_inventory_unverified"

    if ("cod_collection:" + order_id in facts
            or "cod:" + order_id in obligations):
        return True, "cod_collection_or_receivable_overlap"

    # A pending/manual bank receipt may not be committed yet, but it still
    # demands an accountant decision before declaring a second receipt due.
    if any(_same_order(row, order_id, order_number) for row in collections):
        return True, "customer_collection_pending_or_existing"

    # A principal already settled via an approved provider statement is not
    # another capture to post. Even a malformed stored statement key is a
    # reason for review, not for an additional financial writer instruction.
    statement_prefix = "provider_statement_payment:" + order_id + ":"
    if any(
        isinstance(key, str) and key.startswith(statement_prefix)
        or isinstance(key, str) and key.startswith("provider_statement_payment:")
           and isinstance(row, dict) and str(row.get("order_id")) == order_id
        for key, row in facts.items()
    ):
        return True, "provider_statement_payment_already_recorded_or_conflicted"

    if any(_same_order(row, order_id, order_number)
           for rows in (customer_returns, customer_exchanges) for row in rows):
        return True, "customer_return_or_exchange_overlap"

    provider_opening = any(
        isinstance(row, dict) and row.get("party_type") == "provider"
        and row.get("party_id") in (None, "", provider)
        for row in openings.values()
    )
    provider_movements = any(
        isinstance(row, dict) and (
            row.get("party_type") == "provider"
            and row.get("party_id") in (None, "", provider)
            or _same_order(row, order_id, order_number)
            or row.get("request_id") == "order-bank:" + order_id
        ) for row in movements
    )
    # Existing provider history reviews are owner decisions and cannot be
    # silently discarded. Canonical logic may later prove they were approved.
    relevant_history = bool(reviews)
    if not (provider_opening or provider_movements or relevant_history):
        return False, None
    try:
        from operational_provider_history import late_payment_blocks
        source_order = {
            "id": order_id, "order_number": order_number,
            "created_at": created_at, "currency": "SAR",
        }
        source_payment = {
            **normalized, "provider": provider, "currency": "SAR",
        }
        blocked = late_payment_blocks(
            state, source_order, source_payment,
            obligation_key="provider:" + order_id, through=observed_at,
        )
        if type(blocked) is not bool:
            return True, "canonical_provider_history_result_unverified"
        return (True, "canonical_provider_payout_overlap_requires_review") if blocked else (False, None)
    except (ImportError, ValueError, TypeError, KeyError, ArithmeticError,
            OverflowError, RuntimeError, AttributeError):
        return True, "canonical_provider_history_verification_unavailable"
