"""Verify the single-platform immutable receipts written by Mezan's page reducer."""
from decimal import Decimal
from zoneinfo import ZoneInfo

from operational_balance_store import digest
from operational_order_payment_events import BASIS, EVENT, REGISTRY, registry
from operational_payment_evidence import _amount, _instant
from operational_provider_dates import verified_original_obligation


def verified_page_keys(state, oid, number, payment, created, sealed, reference):
    """Return the exact checked fact keys to exclude from the remaining overlap scan.

    Use the canonical verifier first, then check event amounts against the
    original cumulative identities. An equal total does not prove the same
    individual payments. A legacy carry-forward or a mixed platform needs
    separate matching and never qualifies here.
    """
    engine = state["engine"]
    page = payment["order_page_balance"]
    party = payment["provider"]
    parent = "provider:" + oid
    claim = engine["obligations"][parent]
    order = {"id": oid, "order_number": number, "created_at": created.isoformat(),
             "currency": "SAR", "payment": payment}
    saved = registry(state, oid)
    if (not saved or saved["obligation_ids"] != {party: parent}
            or claim.get("recognition_basis") != BASIS or claim.get("incomplete")
            or claim["party_id"] != party or claim["order_id"] != oid
            or _instant(claim["order_created_at"]) != created
            or _instant(engine["order_versions"][oid]) != _instant(page["source_updated_at"])
            or _amount(claim["confirmed"], "SAR") != _amount(page["paid"], "SAR")
            or not verified_original_obligation(state, order, parent, claim, sealed)):
        raise ValueError("paid page claim unverified")

    return saved_receipt_keys(state, oid, number, party, sealed, current=page, reference=reference)


def saved_receipt_keys(state, oid, number, party, sealed, *, current=None, reference=None):
    """Verify stored immutable receipts without inventing a live page for a co-payee."""
    engine = state["engine"]
    owner, facts = state["owner_id"], engine["facts"]
    parent, summary_key = "provider:" + oid, "provider_order_balance:" + oid
    claim, summary = engine["obligations"][parent], facts[summary_key]
    saved = registry(state, oid)
    created = _instant(claim["order_created_at"])
    version = _instant(engine["order_versions"][oid])
    if (not saved or not saved["entries"] or saved["obligation_ids"] != {party: parent}
            or saved["currency"] != "SAR" or saved["order_number"] != number
            or not _instant(state["started_at"]) < created <= version <= sealed
            or claim["recognition_basis"] != BASIS or claim["id"] != parent
            or claim["party_type"] != "provider" or claim["kind"] != "provider"
            or claim["party_id"] != party or claim["currency"] != "SAR"
            or claim["order_id"] != oid or claim["order_number"] != number
            or claim["direction"] != "receivable" or claim["payment_entry_ids"] != saved["entries"]
            or _amount(claim["expected"], "SAR") != 0
            or any(claim.get(k) for k in ("superseded", "derived_credit", "incomplete"))
            or claim.get("owner_id", owner) != owner):
        raise ValueError("saved payout claim unverified")

    total = Decimal(0)
    last = created
    dated_receipts = set()
    for key in saved["entries"]:
        item = facts[key]
        value = _amount(item["amount"], "SAR")
        recorded = _instant(item["recorded_at"])
        effective = _instant(item["payment_at"]) if "payment_at" in item else created
        basis = "native_payment_date" if "payment_at" in item else "order_creation_date"
        before_after = [format(total, ".2f"), format(total + value, ".2f")]
        if (_instant(item["order_created_at"]) != created or item["provider"] != party or item["ledger_id"] != key or "legacy_obligation_id" in item
                or key != EVENT + digest([owner, oid, "SAR", party, before_after])
                or not last <= recorded <= sealed or not created <= effective <= recorded
                or item["business_date_basis"] != basis
                or item["business_date"] != effective.astimezone(ZoneInfo("Asia/Riyadh")).date().isoformat()):
            raise ValueError("paid page receipt identity or date conflict")
        if "payment_at" in item:
            dated_receipts.add(effective)
        total += value
        last = recorded
    if total != _amount(claim["confirmed"], "SAR"):
        raise ValueError("paid page receipts do not cover the principal")

    # The order-page snapshot is deliberately the FIRST observation. Later
    # confirmed deltas are stored individually and do not rewrite that page.
    if (current and current.get("payment_at") and dated_receipts
            and _instant(current["payment_at"]) not in dated_receipts):
        raise ValueError("recorded payment dates conflict with customer payment")
    first = facts[saved["entries"][0]]
    if (summary["source"] != "canonical_salla_order_page" or summary["recognition_basis"] != "order_page_paid_v1"
            or summary["owner_id"] != owner or summary["provider"] != party or summary["currency"] != "SAR"
            or summary["order_id"] != oid or summary["order_number"] != number
            or _instant(summary["order_created_at"]) != created or claim["business_date"] != first["business_date"]
            or _instant(summary["source_updated_at"]) > version
            or summary["paid"] != first["amount"] or summary["gross"] != first["amount"]
            or summary["remaining"] != "0.00"
            or _instant(summary["observed_at"]) != _instant(first["recorded_at"])
            or not created <= _instant(summary["source_updated_at"]) <= _instant(summary["observed_at"])
            or any(summary.get(k) != first.get(k) or claim.get(k) != first.get(k)
                   for k in ("business_date_basis", "payment_at"))
            or (current and summary.get("transaction_reference") not in (None, reference))):
        raise ValueError("first paid page does not corroborate receipts")
    return {REGISTRY + oid, summary_key, *saved["entries"]}
