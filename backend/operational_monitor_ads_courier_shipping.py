"""Read-only source-to-ledger coverage for ad platforms, couriers and carriers.

Input is supplied by separately authenticated and fully scoped collectors.
No network, storage, posting or mutation. Absence never proves missing unless
the source, committed ledger and alternative financial paths are all complete.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

KINDS = {
    "advertising": {"ad_spend", "ad_topup", "ad_refund", "ad_adjustment"},
    "courier": {"cod_receivable", "cash_receipt", "pos_receipt", "bank_remittance", "cod_settlement"},
    "shipping": {"shipping_charge", "shipping_invoice", "shipping_credit", "carrier_settlement"},
}
MAX_ROWS = 4000


def _money(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() and number >= 0 and number.as_tuple().exponent >= -2 else None


def _identity(value):
    return isinstance(value, str) and 0 < len(value.strip()) <= 180


def reconcile_external_effects(
    external, committed, alternatives, *,
    owner_id, source_complete=False, ledger_complete=False,
    alternatives_complete=False,
):
    """Detect recorded, missing, duplicate, disputed and awaiting-approval effects.

    The caller must prove source authenticity and window coverage, *all*
    recorded journals and alternate postings including prior/opening amounts.
    No status is inferred from another platform's webhook or from order status.
    """
    if not _identity(owner_id) or any(type(x) is not bool for x in (
        source_complete, ledger_complete, alternatives_complete,
    )):
        raise ValueError("explicit owner and boolean evidence coverage required")
    if any(not isinstance(x, (list, tuple)) or len(x) > MAX_ROWS for x in (
        external, committed, alternatives,
    )):
        raise ValueError("bounded materialized collections required")

    def validate(row):
        if not isinstance(row, dict) or row.get("owner_id") != owner_id:
            raise ValueError("financial owner scope invalid")
        if row.get("category") not in KINDS or row.get("effect") not in KINDS[row["category"]]:
            raise ValueError("unsupported accounting effect")
        if not all(_identity(row.get(k)) for k in ("source_id", "reference", "currency")):
            raise ValueError("missing stable financial identity")
        money = _money(row.get("amount"))
        if money is None or row["currency"] != "SAR":
            raise ValueError("unverified monetary amount or currency")
        return (row["category"], row["source_id"], row["effect"]), money

    entries = {}
    for row in committed:
        key, amount = validate(row)
        if row.get("state") == "committed":
            entries.setdefault(key, []).append((row, amount))

    other = {}
    for row in alternatives:
        key, amount = validate(row)
        other.setdefault(key, []).append((row, amount))

    findings, seen = [], set()
    full = (source_complete and ledger_complete and alternatives_complete
            and all(isinstance(e, dict) and e.get("proof_complete") is True
                    and e.get("eligibility") != "unknown" for e in external))
    for row in external:
        key, amount = validate(row)
        if key in seen:
            raise ValueError("duplicated original external effect")
        seen.add(key)
        status = row.get("eligibility")
        if status not in {"eligible", "pending_approval", "not_due", "unknown"}:
            raise ValueError("unknown source eligibility")
        observation = {
            "category": row["category"], "source_id": row["source_id"],
            "reference": row["reference"], "effect": row["effect"],
        }
        if status == "not_due":
            continue
        if row.get("proof_complete") is not True or status == "unknown":
            findings.append({**observation, "status": "source_unavailable", "reason": "eligibility_unverified"})
            full = False
            continue
        if status == "pending_approval":
            findings.append({**observation, "status": "awaiting_approval", "reason": "existing_approval_pending"})
            continue
        matches = entries.get(key, [])
        alternatives_found = other.get(key, [])
        if len(matches) > 1 or len(alternatives_found) > 1:
            findings.append({**observation, "status": "needs_review", "reason": "possible_duplicate_financial_effect"})
        elif matches and alternatives_found:
            findings.append({**observation, "status": "needs_review", "reason": "overlapping_financial_paths"})
        elif matches:
            actual, captured_amount = matches[0]
            if actual["reference"] != row["reference"] or captured_amount != amount:
                findings.append({**observation, "status": "needs_review", "reason": "committed_amount_or_reference_conflict"})
        elif alternatives_found:
            actual, captured_amount = alternatives_found[0]
            if actual["reference"] != row["reference"] or captured_amount != amount:
                findings.append({**observation, "status": "needs_review", "reason": "alternative_amount_or_reference_conflict"})
        else:
            findings.append({
                **observation, "status": "not_posted" if full else "needs_review",
                "reason": "verified_effect_missing" if full else "financial_inventory_incomplete",
            })

    return {
        "coverage": "complete" if full else "partial",
        "count": len(findings) if full else None,
        "observed_count": len(findings),
        "findings": findings,
        "source_reads_performed": False,
        "financial_posting_performed": False,
    }
