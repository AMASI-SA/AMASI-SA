"""Read-only review of SAVED, owner-approved provider commission events.

Source: operational state provider_statement_reconciliation.events, filled
by the existing provider statement review. This is a PARTIAL review of
accepted fee arithmetic and immutable source identity; it does NOT attest
that a commission has (or has not) been recognized in the financial GL.

No external provider calls, source normalization, approval, retry or write.
"""
from __future__ import annotations
from operational_monitor_party_identity import identity_fields

from decimal import Decimal, InvalidOperation
from hashlib import sha256
import re

CATEGORY = "commissions"
SOURCE_PATH = "provider_statement_reconciliation.events"
MAX_EVENTS = 350
HEX = re.compile(r"[0-9a-f]{64}\Z")
CCY = re.compile(r"[A-Z]{3}\Z")
PROVIDERS = frozenset({"salla", "tabby", "tamara", "emkan", "paypal"})
KINDS = frozenset({"capture", "refund", "payout_fee"})
CENT = Decimal(".01")
MAX_MONEY = Decimal("999999999999.99")


def _id(value):
    return type(value) is str and 0 < len(value) <= 256 and value.strip() == value


def _amount(value):
    if type(value) is not str:
        return None
    try:
        amount = Decimal(value)
        if amount.is_finite() and abs(amount) <= MAX_MONEY and (
            amount == amount.quantize(CENT)
        ):
            return amount
    except (InvalidOperation, ValueError, ArithmeticError):
        pass
    return None


def prepared_saved_commission_review(snapshot, *, owner_id):
    """Identify inconsistent previously accepted fee facts, not missing GL.

    Never publish event/order/employee ID, original statement reference,
    bank account or actual commission amounts. Event/source IDs used solely
    to derive an opaque, deterministic finding identity.
    """
    if not _id(owner_id):
        raise ValueError("commission monitor owner invalid")
    if (type(snapshot) is not dict
            or snapshot.get("_id") != owner_id
            or snapshot.get("owner_id") != owner_id
            or snapshot.get("status") != "active"
            or not _id(snapshot.get("started_at"))):
        raise ValueError("commission saved owner snapshot unavailable")
    state = snapshot.get("provider_statement_reconciliation")
    events = state.get("events") if type(state) is dict else None
    if type(events) is not dict or len(events) > MAX_EVENTS:
        raise ValueError("commission source missing or over limit")
    findings = []
    for key, event in sorted(events.items()):
        if type(key) is not str or not HEX.fullmatch(key) or type(event) is not dict:
            raise ValueError("commission event identity invalid")
        provider, kind, ccy = (
            event.get("provider"), event.get("kind"), event.get("native_currency")
        )
        origin = event.get("source")
        covered = event.get("covered_event")
        is_verified_identity = bool(
            event.get("event_key") == key and provider in PROVIDERS
            and kind in KINDS and type(ccy) is str
            and CCY.fullmatch(ccy) and _id(event.get("accepted_at"))
            and type(origin) is dict and type(covered) is dict
            and type(origin.get("file_hash")) is str
            and HEX.fullmatch(origin["file_hash"])
            and type(origin.get("row_fingerprint")) is str
            and HEX.fullmatch(origin["row_fingerprint"])
            and _id(covered.get("id"))
            and covered.get("financial_effect") in {"fee_only", "operational_fee"}
        )
        net, vat, total = (
            _amount(event.get("fee_net")), _amount(event.get("fee_vat")),
            _amount(event.get("fee_total"))
        )
        if not is_verified_identity or any(v is None for v in (net, vat, total)):
            status, reason, label = (
                "source_unavailable", "approved_commission_source_unverified",
                "دليل العمولة المعتمد أو مكوناته غير قابل للتحقق؛ راجع مصدر الكشف دون تسجيل قيد",
            )
        elif net + vat != total:
            status, reason, label = (
                "needs_review", "approved_commission_fee_arithmetic_conflict",
                "مجموع العمولة والضريبة لا يساوي إجمالي العمولة المحفوظة؛ يلزم فحص الكشف",
            )
        else:
            # A properly saved fee event is NOT financial GL evidence.
            # Do not create a second fee or report missing posting based
            # only on the accepted source marker.
            continue
        opaque = sha256(("\0".join(("provider-accepted-fee-review-v1", owner_id, key))).encode()).hexdigest()
        findings.append({
            **identity_fields(owner_id, "event", key,
                              *(("provider", provider) if is_verified_identity else ())),
            "source_id": "provider-fee:" + opaque,
            "reference": "عمولة كشف " + opaque[:12],
            "source_type": "saved_approved_provider_fee_event",
            "status": status,
            "reason_code": reason,
            "reason_label": label,
        })
    return {
        "category": CATEGORY, "coverage": "partial", "count": None,
        "observed_count": len(findings), "findings": findings,
        "source_reads_performed": True, "financial_posting_performed": False,
        "provenance": "saved_approved_fee_event_consistency_not_ledger_effect_inventory",
    }


async def collect_saved_commission_review(db, owner_id):
    """Explicit saved-monitor worker only: read owner state, never mutate."""
    if not _id(owner_id):
        raise ValueError("commission monitor owner invalid")
    from operational_state_pages import read_view
    snapshot = await read_view(
        db, {"_id": owner_id, "owner_id": owner_id},
        {"_id": 1, "owner_id": 1, "status": 1,
         "started_at": 1, SOURCE_PATH: 1},
    )
    state = snapshot.get("provider_statement_reconciliation") if isinstance(snapshot, dict) else None
    events = state.get("events") if isinstance(state, dict) else None
    if not isinstance(events, dict):
        raise ValueError("commission source missing")
    from operational_monitor_source_batches import combine_candidates
    keys, pages = sorted(events), []
    for offset in range(0, max(1, len(keys)), MAX_EVENTS):
        view = {**snapshot, "provider_statement_reconciliation": {
            **state, "events": {key: events[key] for key in keys[offset:offset + MAX_EVENTS]}}}
        pages.append(prepared_saved_commission_review(view, owner_id=owner_id))
    return combine_candidates(CATEGORY, pages, "paged_saved_approved_fee_consistency_not_ledger_effect_inventory")
