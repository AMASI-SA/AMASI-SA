"""Re-check old monitoring exceptions against newer, actually committed money.

This is a PURE, owner-scoped readback. It is deliberately not a recovery
worker, a new posting path, a source poller or a financial snapshot writer.

A completed Codex repair is only evidence when the CURRENT financial effect
matches the original event's identity, reference, amount, currency and type.
Old cached 'not_posted' findings are not trusted after the ledger revision
changes; a current confirmed effect resolves them from the OPEN queue.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

MAX_CASES = 2000
MAX_EFFECTS = 16000
OPEN_STATUSES = frozenset({"not_posted", "partial_posting", "posting_failed", "needs_review"})


def _id(value):
    return isinstance(value, str) and 0 < len(value.strip()) <= 180


def _money(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return amount if amount.is_finite() and amount >= 0 and amount == amount.quantize(Decimal("0.01")) else None


def _identity(row, owner_id):
    if not isinstance(row, dict) or row.get("owner_id") != owner_id:
        raise ValueError("post-repair monitor owner scope invalid")
    if not all(_id(row.get(field)) for field in (
        "source_id", "expected_effect", "reference", "currency",
    )):
        raise ValueError("post-repair monitor effect identity incomplete")
    amount = _money(row.get("amount"))
    if amount is None or amount <= 0:
        raise ValueError("post-repair monitor monetary evidence invalid")
    return (row["source_id"], row["expected_effect"]), amount


def recheck_after_writer_repair(
    old_findings, current_effects, *, owner_id,
    prior_finance_revision, current_finance_revision,
    original_eligibility_verified=False, source_complete=False,
    recorded_complete=False, alternative_paths_complete=False,
    current_snapshot_verified=False,
):
    """Return open and resolved cases; historical disappearances are audited.

    current_effects must come from a fresh independent authenticated reader
    of actual committed monetary effects, NOT webhook/job/recovery statuses.
    Old financial cases have an owner-scoped source identity; current effects
    carry the SAME source id and expected effect. A duplicate, mismatched,
    alternate/partial or uncertain effect is a REVIEW, not proof of resolution.
    """
    proof_flags = (original_eligibility_verified, source_complete,
                   recorded_complete, alternative_paths_complete,
                   current_snapshot_verified)
    if (not _id(owner_id) or any(type(f) is not bool for f in proof_flags)
            or type(prior_finance_revision) is not int
            or type(current_finance_revision) is not int
            or prior_finance_revision < 0 or current_finance_revision < 0
            or not isinstance(old_findings, (tuple, list))
            or not isinstance(current_effects, (tuple, list))
            or len(old_findings) > MAX_CASES or len(current_effects) > MAX_EFFECTS):
        raise ValueError("post-repair readback coverage or bounds invalid")

    indexed = {}
    for effect in current_effects:
        key, amount = _identity(effect, owner_id)
        if effect.get("state") not in {"committed", "pending", "reversed", "conflicted"}:
            raise ValueError("unknown writer effect state")
        indexed.setdefault(key, []).append((effect, amount))

    current = current_finance_revision > prior_finance_revision and current_snapshot_verified
    proof_complete = (current and original_eligibility_verified and source_complete
                      and recorded_complete and alternative_paths_complete)
    open_cases, resolved_cases = [], []
    seen = set()
    for old in old_findings:
        key, amount = _identity(old, owner_id)
        if key in seen:
            raise ValueError("duplicate prior monitoring case")
        seen.add(key)
        if old.get("status") not in OPEN_STATUSES:
            raise ValueError("only previously open monetary cases may be rechecked")
        # An expired snapshot must never retain a definitive missing assertion
        # after the financial writer has changed. Re-read or show 'needs_review'.
        output = {k: old[k] for k in (
            "source_id", "expected_effect", "reference", "amount", "currency",
        )}
        matches = indexed.get(key, [])
        committed = [(row, v) for row, v in matches if row["state"] == "committed"]
        uncertain = [(row, v) for row, v in matches if row["state"] != "committed"]
        if not current:
            open_cases.append({**output, "status": "needs_review",
                               "reason_code": "post_repair_financial_snapshot_stale"})
            continue
        if len(committed) > 1 or (committed and uncertain):
            open_cases.append({**output, "status": "needs_review",
                               "reason_code": "post_repair_duplicate_or_conflicted_effect"})
            continue
        if committed:
            effect, value = committed[0]
            if (value != amount or effect["reference"] != old["reference"]
                    or effect["currency"] != old["currency"]):
                open_cases.append({**output, "status": "needs_review",
                                   "reason_code": "post_repair_amount_reference_or_currency_conflict"})
                continue
            if effect.get("alternative_paths_clear") is not True:
                open_cases.append({**output, "status": "needs_review",
                                   "reason_code": "post_repair_alternative_paths_unverified"})
                continue
            if not recorded_complete or not alternative_paths_complete:
                open_cases.append({**output, "status": "needs_review",
                                   "reason_code": "post_repair_effect_inventory_partial"})
                continue
            resolved_cases.append({**output, "status": "resolved",
                                   "reason_code": "committed_effect_found_after_repair",
                                   "old_status": old["status"]})
            continue
        if matches:
            open_cases.append({**output, "status": "needs_review",
                               "reason_code": "post_repair_effect_pending_reversed_or_conflicted"})
            continue
        open_cases.append({**output,
                           "status": "not_posted" if proof_complete else "needs_review",
                           "reason_code": ("fresh_complete_effect_still_missing" if proof_complete
                                           else "post_repair_completeness_unverified")})
    return {
        "coverage": "complete" if proof_complete else "partial",
        "open_findings": open_cases,
        "resolved_findings": resolved_cases,
        "open_count": len(open_cases) if proof_complete else None,
        "observed_open_count": len(open_cases),
        "resolved_count": len(resolved_cases),
        "prior_finance_revision": prior_finance_revision,
        "current_finance_revision": current_finance_revision,
        "financial_posting_performed": False,
        "source_reads_performed": False,
    }


def current_native_capture_effect(
    state, *, owner_id, order_id, provider, capture_reference,
    source_id, expected_effect,
):
    """Read native provider facts+receivable saved by the EXISTING writer.

    The Codex prospective/recovery writer atomically persists
    engine.facts['capture:<ref>'] and engine.obligations['provider:<order>']
    in the same monetary state. A done inbox marker alone is NOT a posting.
    This returns an uncommitted/conflicted witness rather than silently
    granting credit when either side is missing or disagrees.
    """
    if (not isinstance(state, dict) or state.get("owner_id") != owner_id
            or state.get("status") != "active"
            or any(not _id(v) for v in (owner_id, order_id, provider,
                                         capture_reference, source_id, expected_effect))):
        raise ValueError("native financial snapshot scope invalid")
    engine = state.get("engine")
    if not isinstance(engine, dict):
        raise ValueError("native financial snapshot engine invalid")
    facts, obligations = engine.get("facts"), engine.get("obligations")
    if not isinstance(facts, dict) or not isinstance(obligations, dict):
        raise ValueError("native financial snapshot incomplete")
    fact = facts.get("capture:" + capture_reference)
    claim = obligations.get("provider:" + order_id)
    if fact is None and claim is None:
        return []
    if not isinstance(fact, dict) or not isinstance(claim, dict):
        return [{
            "owner_id": owner_id, "source_id": source_id,
            "expected_effect": expected_effect, "reference": capture_reference,
            "amount": "0.00", "currency": "SAR", "state": "conflicted",
        }]
    money = _money(fact.get("amount"))
    matched = (str(fact.get("order_id")) == order_id
               and fact.get("provider") == provider and money is not None and money > 0
               and claim.get("id") == "provider:" + order_id
               and claim.get("kind") == "provider"
               and claim.get("party_type") == "provider"
               and claim.get("party_id") == provider
               and claim.get("currency") == "SAR"
               and claim.get("direction") == "receivable"
               and _money(claim.get("confirmed")) == money)
    return [{
        "owner_id": owner_id, "source_id": source_id,
        "expected_effect": expected_effect, "reference": capture_reference,
        "amount": format(money if money is not None else Decimal(0), ".2f"),
        "currency": "SAR", "state": "committed" if matched else "conflicted",
        # The caller MUST run the existing overlap/provider-history checks.
        # This witness can never independently certify alternative paths.
        "alternative_paths_clear": False,
    }]
