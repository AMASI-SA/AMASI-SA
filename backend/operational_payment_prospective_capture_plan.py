"""Prospective single capture: independent source and monetary-effect plan.

Internal, read-only development contract. The caller must acquire the complete
native transaction batch from authenticated Salla for the exact signed event,
verify the owner/merchant, and read the canonical order and current fee-policy
documents under the eventual commit fence. A plan is NOT permission to write:
there is deliberately no HTTP route, worker wiring, flag, database write, or
replacement of the existing refresh health gate in this module.

The existing canonical first-capture reducer remains the only source of the
proposed monetary effect. Never mark the global source snapshot current.
"""
from copy import deepcopy
from datetime import timedelta
import json

from operational_payment_direct_provider import (
    InitialCaptureHold, _cash, _instant as utc_stamp, apply_first_provider_capture,
)
from operational_payment_evidence import _instant as source_stamp, _amount
from operational_provider_capture_batches import FIELD, PENDING_FIELD, expand_batches
from operational_provider_transaction_evidence import VERSION, normalize_transaction_payment
from salla_payment_collection import provider_order_page_current

MAX_PROOF_AGE = timedelta(minutes=2)
MAX_POLICY_ROWS = 2000


def require(condition, reason):
    if not condition:
        raise InitialCaptureHold(reason)


def confirmed_principal(raw, normalized, *, allow_native_partial=False):
    """Require a positive explicit paid total, and an exact remaining balance.

    An initial partial payment is not authorization for multiple captures,
    split tenders or a refund. No fulfillment status substitutes for money.
    The native proof and canonical reducer still run after this precheck.
    """
    gross = _cash(normalized["gross"])
    observed = normalized.get("paid_observation") or {}
    paid = _cash(observed.get("amount"))
    require(paid <= gross, "prospective_paid_amount_conflict")
    if paid < gross:
        require(allow_native_partial is True, "initial_capture_partial_requires_review")
        actions = raw.get("payment_actions") or {}
        remaining = actions.get("remaining_action") or {}
        require(isinstance(remaining, dict)
                and remaining.get("has_remaining_amount") is True
                and _amount(remaining.get("remaining_amount"), "SAR") == gross - paid,
                "partial_native_transaction_proof_required")
    return paid


def _policy_rows(documents, *, owner, provider):
    require(type(documents) is list and 0 < len(documents) <= 16,
            "prospective_fee_authority_unavailable")
    result = []
    for document in documents:
        require(type(document) is dict and document.get("user_id") == owner,
                "prospective_fee_authority_scope_invalid")
        require(type(document.get("policies")) is list, "prospective_fee_authority_unavailable")
        for row in document["policies"]:
            require(type(row) is dict, "prospective_fee_authority_unavailable")
            require(row.get("user_id") in (None, owner), "prospective_fee_authority_scope_invalid")
            result.append({k: v for k, v in row.items() if k not in ("_id", "user_id")})
            require(len(result) <= MAX_POLICY_ROWS, "prospective_fee_authority_unavailable")
    return _policy_fingerprints(result, provider)


def _policy_fingerprints(policies, provider):
    require(type(policies) is list and 0 < len(policies) <= MAX_POLICY_ROWS
            and all(type(row) is dict for row in policies),
            "prospective_fee_authority_unavailable")
    relevant = [row for row in policies
                if row.get("provider") == provider and row.get("currency") == "SAR"]
    require(bool(relevant), "prospective_fee_authority_unavailable")
    # Exact comparison, not an estimated fee or a policy ID alone.
    try:
        return sorted(json.dumps(row, sort_keys=True, separators=(",", ":"),
                                 ensure_ascii=False, allow_nan=False) for row in relevant)
    except (TypeError, ValueError, OverflowError):
        raise InitialCaptureHold("prospective_fee_authority_unavailable") from None


def plan_prospective_full_capture(state, *, owner, order_id, order_number,
                                  source, transaction_batch, fee_documents,
                                  cutoff, as_of, expected_capture=None,
                                  allow_native_partial=False, allow_zero_forecast=False):
    """Return an isolated candidate plus a NO-WRITE result for one new payment.

    A genuine fresh acquisition receipt is required, not a fabricated cache
    timestamp. The eventual caller must obtain and fence the native receipt,
    source version, and fee authority, then commit using owner-atomic/CAS.
    The internal atomic writer must consume the candidate under its own fences.
    """
    try:
        require(all(type(x) is str and bool(x.strip()) for x in
                    (owner, order_id, order_number, cutoff, as_of)),
                "prospective_identity_invalid")
        require(state.get("owner_id") == owner and state.get("status") == "active",
                "prospective_owner_or_phase_invalid")
        engine = state["engine"]
        now, boundary = utc_stamp(as_of), utc_stamp(cutoff)
        saved_at = utc_stamp(engine["as_of"])
        require(utc_stamp(state["started_at"]) <= boundary <= now and saved_at <= now,
                "prospective_boundary_invalid")
        require(type(source) is dict and source.get("user_id") == owner
                and str(source.get("order_number")) == order_number
                and not source.get(PENDING_FIELD),
                "prospective_order_scope_invalid")
        raw = (source.get("raw_by_source") or {}).get("salla_direct")
        require(type(raw) is dict and str(raw.get("id")) == order_id
                and str(raw.get("reference_id") or raw.get("order_number")) == order_number
                and provider_order_page_current(source, raw, owner=owner,
                    order_number=order_number, provider_order_id=order_id),
                "prospective_order_version_invalid")
        water = source.get("g47_salla_snapshot") or {}
        version = source_stamp(raw.get("updated_at") or raw.get("date_updated"))
        require(type(water.get("revision")) is int and water["revision"] > 0
                and not water.get("cancelled") and not water.get("requires_authoritative_refresh")
                and version == source_stamp(water["source_updated_at"]) and version <= now
                and (not source.get("last_salla_direct_status_source_updated_at")
                     or version >= source_stamp(source["last_salla_direct_status_source_updated_at"])),
                "prospective_order_version_invalid")
        status = raw.get("status")
        slug = status.get("slug") if isinstance(status, dict) else status
        terminal = {"cancelled", "canceled", "cancel", "refunded", "restored", "ملغي", "ملغى", "مسترجع"}
        require(str(slug or "").casefold() not in terminal
                and str(source.get("order_status_slug") or "").casefold() not in terminal,
                "prospective_order_cancelled")
        created = source_stamp(raw.get("created_at") or raw.get("date") or raw.get("order_date"))
        require(boundary <= created <= version, "prospective_order_before_activation")
        require(type(transaction_batch) is dict and FIELD in transaction_batch
                and transaction_batch.get("user_id") == owner
                and transaction_batch.get("source") == "salla_transactions"
                and transaction_batch.get("order_number") == order_number
                and transaction_batch.get("provider_order_id") == order_id,
                "prospective_native_batch_scope_invalid")
        observed = utc_stamp(transaction_batch["last_seen_at"])
        require(timedelta(0) <= now - observed <= MAX_PROOF_AGE,
                "prospective_native_receipt_stale")
        rows = expand_batches([transaction_batch], max_rows=32)
        require(len(rows) == 1, "prospective_native_single_capture_required")
        row = rows[0]
        evidence = row.get("native_transaction_evidence")
        require(type(evidence) is list and len(evidence) == 1 and type(evidence[0]) is dict,
                "prospective_native_batch_invalid")
        native = evidence[0]
        require(native.get("schema") == VERSION and native.get("provider_order_id") == order_id
                and not native.get("unbound_order") and native.get("status") in {"paid", "captured"}
                and native.get("currency") == "SAR"
                and type(native.get("transaction_id")) is str and bool(native["transaction_id"])
                and native["transaction_id"] == row.get("transaction_id"),
                "prospective_native_capture_invalid")
        captured = utc_stamp(native["paid_at"])
        require(created <= captured <= observed, "prospective_native_capture_clock_invalid")
        total = (raw.get("amounts") or {}).get("total", raw.get("total"))
        require(type(total) is dict and total.get("currency") == "SAR",
                "prospective_currency_unsupported")
        normalized, issues = normalize_transaction_payment(
            raw, "SAR", total, created.isoformat(), as_of, owner=owner,
            order_number=order_number, provider_order_id=order_id, rows=[transaction_batch])
        require(not issues and type(normalized) is dict, "prospective_native_payment_unverified")
        captures = normalized.get("captures")
        require(type(captures) is list and len(captures) == 1
                and not any(normalized.get(key) for key in
                            ("split", "split_captures", "refunds", "cancellations", "refund_allocation_unresolved"))
                and normalized.get("cancelled") in (None, "0", "0.00"),
                "prospective_native_single_capture_required")
        capture = captures[0]
        # Full and partial principal must match the independently observed
        # paid amount, not merely the order gross or current status.
        paid = confirmed_principal(raw, normalized, allow_native_partial=allow_native_partial)
        require(normalized.get("currency") == "SAR" and normalized.get("provider") == native.get("provider")
                and capture.get("id") == native.get("reference")
                and _cash(capture["amount"]) == _cash(native["amount"]) == paid
                and utc_stamp(capture["captured_at"]) == captured,
                "prospective_native_amount_or_reference_conflict")
        if expected_capture is not None:
            require(type(expected_capture) is dict
                    and expected_capture.get("provider") == normalized["provider"]
                    and expected_capture.get("currency") == "SAR"
                    and len(expected_capture.get("captures") or []) == 1
                    and not any(expected_capture.get(k) for k in ("split", "split_captures", "refunds", "cancellations"))
                    and expected_capture.get("cancelled") in (None, "0", "0.00")
                    and expected_capture["captures"][0]["id"] == capture["id"]
                    and _cash(expected_capture["gross"]) == _cash(normalized["gross"])
                    and _cash(expected_capture["captures"][0]["amount"]) == _cash(capture["amount"])
                    and utc_stamp(expected_capture["captures"][0]["captured_at"]) == captured
                    and utc_stamp(expected_capture["order_created_at"]) == created
                    and all(expected_capture.get(k) == normalized.get(k) for k in ("plan_id", "payment_method")),
                    "prospective_signed_capture_conflict")
        provider = normalized["provider"]
        try:
            current_fees = _policy_rows(fee_documents, owner=owner, provider=provider)
            cached_inputs = engine.get("provider_fee_inputs")
            cached_fees = _policy_fingerprints(
                cached_inputs.get("policies") if isinstance(cached_inputs, dict) else None, provider)
            fee_authority_matches = len(fee_documents) == 1 and current_fees == cached_fees
        except InitialCaptureHold as exc:
            if str(exc) != "prospective_fee_authority_unavailable":
                raise  # In particular, never borrow another owner's policy.
            fee_authority_matches = False
        if not fee_authority_matches:
            normalized = {**normalized, "fee_basis_unavailable": True}
        normalized = {**normalized, "order_created_at": created.isoformat()}
        # Do not change the shared source-health timestamp to admit a payment.
        # The existing reducer checks old effects, pooled settlements, openings,
        # exact transaction identities, dates and canonical fee calculation.
        candidate = deepcopy(state)
        effect = apply_first_provider_capture(candidate, order_id=order_id,
            order_number=order_number, normalized=normalized, as_of=as_of,
            allow_native_partial=allow_native_partial,
            allow_zero_forecast=allow_zero_forecast)
        require(candidate["engine"]["as_of"] == engine["as_of"]
                and candidate.get("movements") == state.get("movements")
                and candidate.get("openings") == state.get("openings"),
                "prospective_effect_scope_invalid")
        return candidate, {"status": "candidate_ready", "posting_permitted": False,
                           "effect": effect, "global_source_health_changed": False}
    except InitialCaptureHold:
        raise
    except (KeyError, ValueError, TypeError, AttributeError, ArithmeticError, OverflowError):
        raise InitialCaptureHold("prospective_evidence_invalid") from None
