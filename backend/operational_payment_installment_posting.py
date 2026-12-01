"""Prospective, fee-invariant additional captures on the ORIGINAL business day.

A multi-day order cannot use one aggregate dated claim. This opt-in handles
only the narrower, representable case, using the existing canonical capture
facts and provider obligation. No source fetch, bank movement, refund,
settlement, opening, GL/Qoyod posting or date rewrite occurs in this module.
The authoritative source collector and normal aggregate CAS own admission.
"""
from copy import deepcopy
from datetime import date
from decimal import Decimal
from zoneinfo import ZoneInfo
import os

from operational_payment_installment_proof import (
    InstallmentHold, plan_additional_captures, validate_installments, require,
)
from operational_payment_evidence import _amount, _instant, provider_for, resolve_provider
from operational_provider_fees import provider_projection
from operational_payment_capture_adapter import payment_events_from_normalized
from operational_payment_evidence_inbox import event_record, queue_evidence_in_state

FLAG = "OPERATIONAL_PAYMENT_SAME_DAY_INSTALLMENTS_ENABLED"
CUTOFF = "OPERATIONAL_PAYMENT_SAME_DAY_INSTALLMENTS_FROM"
PROOF = "verified_installment_proof"
REVIEW = "provider_installment_fee_basis_review_required"
DATE_REVIEW = "provider_installment_separate_dated_claim_required"


def enabled():
    return os.environ.get(FLAG) == "1"


def cutoff():
    value = os.environ.get(CUTOFF)
    try:
        _instant(value)
    except (ValueError, TypeError):
        raise InstallmentHold("provider_installment_activation_invalid") from None
    return value


def cash(value):
    return _amount(value, "SAR")


def fmt(value):
    return format(value, ".2f")


def _terms(proof, gross):
    terms = {"provider": proof["provider"], "currency": "SAR",
             "gross": fmt(gross), "refunds": []}
    for key in ("plan_id", "payment_method"):
        if proof.get(key) is not None:
            terms[key] = proof[key]
    return terms


def normalized_payment(proof):
    return {**_terms(proof, cash(proof["gross"])), "cancelled": "0",
            "captures": [{k: cap[k] for k in ("id", "amount", "captured_at")}
                         for cap in proof["captures"]],
            "paid_observation": {"amount": proof["paid"], "source": "canonical_salla_order",
                                 "is_capture": False},
            "order_created_at": proof["order_created_at"], PROOF: deepcopy(proof)}


def _fee_vector(quote):
    # Unknown tax treatment is not a zero. Compare individual components too
    # when the saved fee model has component-level fee/refund terms.
    result = {key: cash(quote[key]) for key in ("estimated_fees", "estimated_fee_net", "estimated_fee_tax")}
    for part in quote.get("fee_components", []):
        for field in ("charged_fee_net", "charged_fee_tax", "remaining_fee_net", "remaining_fee_tax"):
            result["component:" + part["id"] + ":" + field] = cash(part[field])
    return result


def _sum_vectors(quotes):
    result = {}
    for quote in quotes:
        current = _fee_vector(quote)
        if result:
            require(set(current) == set(result), REVIEW)
        for key, value in current.items():
            result[key] = result.get(key, Decimal(0)) + value
    return result


def prepare_patch(state, proof, *, activation, as_of):
    """Return a complete checked patch; the input state is never mutated."""
    plan = plan_additional_captures(state, proof, cutoff=activation, as_of=as_of)
    if plan["status"] == "already_recognized":
        return {"status": "already_posted", "order_id": proof["order_id"]}
    require(not plan["requires_separate_dated_claim"], DATE_REVIEW)
    try:
        oid = proof["order_id"]
        key = "provider:" + oid
        engine = state["engine"]
        old_row, old_report = engine["obligations"][key], engine["provider_reports"][key]
        day = date.fromisoformat(plan["original_claim_date"])
        gross, paid, remaining = (cash(proof[k]) for k in ("gross", "paid", "remaining"))
        require(all(cap["business_date"] == day.isoformat() for cap in proof["captures"]), DATE_REVIEW)
        policies = engine["provider_fee_inputs"]["policies"]
        require(isinstance(policies, list) and policies, REVIEW)
        at_day = _instant(as_of).astimezone(ZoneInfo("Asia/Riyadh")).date()
        quote = provider_projection(_terms(proof, gross), policies, day,
                                    earliest_date=day, as_of_date=at_day)
        # Preserve the original estimate exactly. If its policy, qualifiers,
        # fee components or tax changed, require explicit financial review.
        require(quote == {k: v for k, v in old_report.items() if k != "confirmed_receivable"}, REVIEW)
        projected = cash(quote["expected_receivable"])
        prior = cash(plan["prior_confirmed"])
        require(cash(old_row["expected"]) == max(projected - prior, Decimal(0)), REVIEW)
        # No assumption about one fixed charge per order vs per transaction.
        # Admit only if both decompositions give EXACTLY the same fee/tax
        # cents. An unpaid residual is still an estimate, not a receipt.
        parts = [cash(cap["amount"]) for cap in proof["captures"]]
        if remaining:
            parts.append(remaining)
        require(sum(parts, Decimal(0)) == gross, REVIEW)
        quotes = [provider_projection(_terms(proof, value), policies, day,
                   earliest_date=day, as_of_date=at_day) for value in parts]
        require(all(part.get("policy_id") == quote.get("policy_id")
                    and part.get("fee_model_version", 1) == quote.get("fee_model_version", 1)
                    for part in quotes), REVIEW)
        require(_sum_vectors(quotes) == _fee_vector(quote), REVIEW)
        require(prior + cash(plan["additional_amount"]) == paid, REVIEW)
        facts = {"capture:" + cap["id"]: {"order_id": oid, "provider": proof["provider"],
                  "amount": cap["amount"]} for cap in plan["additional_captures"]}
        report = {**deepcopy(old_report), "confirmed_receivable": fmt(paid)}
        row = {**deepcopy(old_row), "confirmed": fmt(paid),
               "expected": fmt(max(projected - paid, Decimal(0))), "projection": deepcopy(report)}
        # Prepare exact evidence provenance off to the side. Never convert
        # unrelated inbox observations or clear a pre-existing conflict.
        normalized = normalized_payment(proof)
        pending = {cap["id"] for cap in plan["additional_captures"]}
        inbox = deepcopy(state.get("payment_event_evidence_inbox", {}))
        mini = {"status": "active", "engine": {"facts": facts},
                "payment_event_evidence_inbox": inbox}
        for ev in payment_events_from_normalized(oid, normalized):
            if ev.transaction_id not in pending:
                continue
            record = event_record(ev, owner=proof["owner_id"],
                source="salla_native_transactions", source_ref=proof["source_ref"])
            queue_evidence_in_state(mini, record, as_of)
            saved = inbox[record["key"]]
            require(saved.get("status") in {"evidence_received", "already_recognized"},
                    "provider_installment_evidence_conflict")
            saved["status"] = "already_recognized"
        return {"status": "posted", "order_id": oid, "obligation_id": key,
                "reference_ids": sorted(pending), "additional_amount": plan["additional_amount"],
                "facts": facts, "row": row, "report": report, "inbox": inbox}
    except InstallmentHold:
        raise
    except (ValueError, TypeError, KeyError, ArithmeticError, AttributeError, OverflowError):
        raise InstallmentHold(REVIEW) from None


def apply_patch(state, proof, *, activation, as_of):
    """Apply only the checked maps to the caller's CAS candidate."""
    patch = prepare_patch(state, proof, activation=activation, as_of=as_of)
    if patch["status"] != "posted":
        return patch
    engine = state["engine"]
    key = patch["obligation_id"]
    engine["facts"].update(patch["facts"])
    engine["obligations"][key] = patch["row"]
    engine["provider_reports"][key] = patch["report"]
    state["payment_event_evidence_inbox"] = patch["inbox"]
    return {k: patch[k] for k in ("status", "order_id", "obligation_id",
                                  "reference_ids", "additional_amount")}


def candidate_payment(state, source, raw, rows, *, owner, order_id, order_number, as_of):
    """Called only from the owner-scoped canonical source collection.

    None means unrelated to this opt-in; otherwise use its payment/diagnostic
    result instead of a second split/page interpretation of the same order.
    """
    if not enabled() or not isinstance(state, dict):
        return None
    claim = (state.get("engine", {}).get("obligations") or {}).get("provider:" + order_id)
    methods = raw.get("payment_methods")
    if not isinstance(claim, dict) or not isinstance(methods, list) or not 2 <= len(methods) <= 16:
        return None
    provider = claim.get("party_id")
    if not all(isinstance(t, dict) and provider_for(t.get("payment_method")) == provider for t in methods):
        return None
    try:
        if cash(claim.get("confirmed", "0")) <= 0:
            return None
        if resolve_provider(raw, require_known=True) != provider:
            raise InstallmentHold("provider_payment_method_conflict")
        proof = validate_installments(source, rows, owner=owner, order_id=order_id,
                                      order_number=order_number, as_of=as_of)
        prepare_patch(state, proof, activation=cutoff(), as_of=as_of)
        return normalized_payment(proof), []
    except (InstallmentHold, ValueError, KeyError, TypeError, ArithmeticError) as error:
        code = str(error) if isinstance(error, InstallmentHold) else "provider_installment_native_proof_required"
        return None, [{"code": code, "provider": provider}]
