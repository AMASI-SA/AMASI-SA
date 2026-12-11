"""Immutable order-page payment entries; cumulative balances are only an index.

References here identify local accounting entries, never gateway transactions.
An increase is booked on its current payment platform without moving earlier
money. Commissions belong to accepted collection statements, not this reducer.
"""
from collections import defaultdict
from decimal import Decimal
from zoneinfo import ZoneInfo

from operational_balance_store import digest
from operational_payment_evidence import _amount, _instant

REGISTRY = "provider_payment_registry:"
EVENT = "provider_payment:"
BASIS = "order_page_payment_events_v1"
PROVIDERS = ("salla", "tabby", "tamara", "emkan", "paypal")
ZERO = Decimal(0)


def money(value, currency):
    return format(_amount(value, currency), ".2f")


def registry(state, oid):
    facts = state.get("engine", {}).get("facts", {})
    saved = facts.get(REGISTRY + str(oid))
    if saved is None:
        return None
    if (not isinstance(saved, dict) or saved.get("schema") != BASIS
            or saved.get("owner_id") != state.get("owner_id") or saved.get("order_id") != str(oid)
            or not isinstance(saved.get("entries"), list) or len(saved["entries"]) > 1024
            or any(not isinstance(key, str) for key in saved["entries"])
            or len(set(saved["entries"])) != len(saved["entries"])
            or not isinstance(saved.get("obligation_ids"), dict)):
        raise ValueError("provider_payment_registry_invalid")
    for key in saved["entries"]:
        event = facts.get(key)
        if (not isinstance(key, str) or not key.startswith(EVENT) or not isinstance(event, dict)
                or event.get("schema") != BASIS or event.get("owner_id") != state["owner_id"]
                or event.get("order_id") != str(oid) or event.get("currency") != saved.get("currency")
                or event.get("order_number") != saved.get("order_number") or event.get("provider") not in PROVIDERS
                or _amount(event.get("amount"), saved["currency"]) <= 0):
            raise ValueError("provider_payment_registry_invalid")
    return saved


def entries(state, oid):
    saved = registry(state, oid)
    return [state["engine"]["facts"][key] for key in saved["entries"]] if saved else []


def grouped_receipts(facts):
    """Read native totals from a report's already owner-scoped immutable facts."""
    for key, saved in facts.items():
        if not key.startswith(REGISTRY):
            continue
        oid = key.removeprefix(REGISTRY)
        scoped = {"owner_id": saved.get("owner_id"), "engine": {"facts": facts}}
        registry(scoped, oid)
        totals = defaultdict(Decimal)
        for event in entries(scoped, oid):
            totals[event["provider"]] += _amount(event["amount"], saved["currency"])
        for provider, paid in totals.items():
            yield {"order_id": oid, "order_number": saved["order_number"], "provider": provider,
                   "currency": saved["currency"], "paid": money(paid, saved["currency"]),
                   "gross": money(paid, saved["currency"]), "remaining": "0.00"}


def apply_paid_page(state, order, now, put, *, fact_items=()):
    """Book only the increase; the caller owns the aggregate's atomic CAS/rollback."""
    payment = order.get("payment") or {}
    page = payment.get("order_page_balance") or {}
    if page.get("recognition_basis") not in {"order_page_paid_v1", "order_page_increment_v1"}:
        return False
    if payment.get("refund_allocation_unresolved") or payment.get("refunds") or payment.get("cancellations"):
        raise ValueError("provider_refund_execution_evidence_required")
    oid, currency, owner = str(order["id"]), order["currency"], state["owner_id"]
    if ((page.get("owner_id"), page.get("order_id"), page.get("order_number"), page.get("currency"))
            != (owner, oid, order.get("order_number"), currency) or page.get("provider") not in PROVIDERS):
        raise ValueError("provider_order_page_identity_conflict")
    paid = _amount(page["paid"], currency)
    gross = _amount(page["gross"], currency)
    remaining = _amount(page["remaining"], currency)
    if paid + remaining != gross or _amount(payment["gross"], currency) != gross:
        raise ValueError("provider_payment_amount_conflict")
    if paid <= 0:
        return False
    engine = state["engine"]
    facts, obligations = engine["facts"], engine["obligations"]
    saved = registry(state, oid)
    if saved and (saved["currency"] != currency or saved["order_number"] != order["order_number"]):
        raise ValueError("provider_order_page_identity_conflict")
    saved = ({**saved, "entries": list(saved["entries"]), "obligation_ids": dict(saved["obligation_ids"])}
             if saved else {"schema": BASIS, "owner_id": owner, "order_id": oid,
                 "order_number": order["order_number"], "currency": currency, "entries": [], "obligation_ids": {}})
    history = list(fact_items)
    refunded = defaultdict(Decimal)
    for key, item in history:
        if key.startswith("refund:") and item.get("order_id") == oid:
            refunded[key.split(":", 2)[1]] += _amount(item["amount"], currency)

    def record(party, amount, identity, day, basis, *, legacy=None):
        if len(saved["entries"]) >= 1024:
            raise ValueError("provider_payment_entry_scope_too_large")
        key = EVENT + digest([owner, oid, currency, party, identity])
        event = {"id": key, "schema": BASIS, "owner_id": owner, "order_id": oid,
            "order_number": order["order_number"], "provider": party, "currency": currency,
            "amount": money(amount, currency), "business_date": str(day), "business_date_basis": basis,
            "order_created_at": order["created_at"], "recorded_at": now.isoformat(),
            "payment_method": payment.get("payment_method"), "commission_registration": "collection_statement"}
        if legacy:
            event.update(legacy_obligation_id=legacy, ledger_id=legacy)
        else:
            event["ledger_id"] = key
        if page.get("payment_at"):
            event["payment_at"] = page["payment_at"]
        if key in facts and facts[key] != event:
            raise ValueError("provider_payment_entry_conflict")
        facts[key] = event
        saved["entries"].append(key)

    # Existing claims retain their exact financial/allocation identities.
    if not saved["entries"]:
        parent = "provider:" + oid
        for key in (parent, *(parent + ":" + party for party in PROVIDERS)):
            claim = obligations.get(key)
            if not claim or claim.get("superseded") or claim.get("derived_credit"):
                continue
            party = claim.get("party_id")
            if (party not in PROVIDERS or claim.get("kind") != "provider" or claim.get("currency") != currency
                    or claim.get("party_type") != "provider" or claim.get("direction") != "receivable"):
                raise ValueError("provider_capture_identity_conflict")
            amount = _amount(claim.get("confirmed", 0), currency) + refunded[party]
            if amount or party == page["provider"]:
                if party in saved["obligation_ids"]:
                    raise ValueError("provider_capture_identity_conflict")
                saved["obligation_ids"][party] = key
            if amount > 0:
                record(party, amount, ["legacy", key], claim["business_date"],
                       claim.get("business_date_basis", "retained_financial_date"), legacy=key)
    totals = defaultdict(Decimal)
    for key in saved["entries"]:
        event = facts[key]
        totals[event["provider"]] += _amount(event["amount"], currency)
    known = sum(totals.values(), ZERO)
    if remaining and not known:
        return False
    if paid < known:
        raise ValueError("provider_payment_total_regressed")
    increase = paid - known
    if increase:
        targets = page.get("provider_paid_totals") or {}
        statement = payment.get("statement_basis") or {}
        # An already matched, complete collection split can route the FIRST
        # receipt. A later statement never moves any previously posted money.
        if (not known and not statement.get("review_code") and statement.get("owner_id") == owner
                and statement.get("order_id") == oid and statement.get("order_number") == order["order_number"]
                and statement.get("currency") == currency and statement.get("wallet_amount") == "0.00"):
            shares = statement.get("shares") or []
            if shares and sum((_amount(row["principal_amount"], currency) for row in shares), ZERO) == paid:
                targets = {row["provider"]: row["principal_amount"] for row in shares}
        complete = (isinstance(targets, dict) and targets and set(targets) <= set(PROVIDERS)
            and sum((_amount(value, currency) for value in targets.values()), ZERO) == paid
            and all(_amount(targets.get(party, 0), currency) >= amount for party, amount in totals.items()))
        increments = ({party: _amount(value, currency)-totals[party] for party, value in targets.items()}
                      if complete else {page["provider"]: increase})
        effective_at = _instant(page.get("payment_at") or order["created_at"])
        if not _instant(order["created_at"]) <= effective_at <= now:
            raise ValueError("provider_capture_timestamp_invalid")
        effective = effective_at.astimezone(ZoneInfo("Asia/Riyadh")).date()
        for party in sorted(increments):
            amount = increments[party]
            if amount > 0:
                record(party, amount, [money(known, currency), money(known+amount, currency)], effective,
                       page.get("business_date_basis", "order_creation_date"))
                known += amount
                totals[party] += amount
    facts[REGISTRY + oid] = saved
    # Retain the original display proof for older evidence consumers. New
    # receipts are separate immutable facts, never changes to this first one.
    if "provider_order_balance:" + oid not in facts:
        facts["provider_order_balance:" + oid] = {**page, "observed_at": now.isoformat()}
    for party, gross in totals.items():
        identity = saved["obligation_ids"].get(party)
        if not identity:
            parent = "provider:" + oid
            identity = parent if len(totals) == 1 and parent not in obligations and not saved["obligation_ids"] else parent + ":" + party
            saved["obligation_ids"][party] = identity
        previous = obligations.get(identity) or {}
        party_entries = [facts[key] for key in saved["entries"] if facts[key]["provider"] == party]
        first = party_entries[0]
        confirmed = gross - refunded[party]
        if confirmed < 0:
            raise ValueError("provider_capture_amount_conflict")
        put(identity, "provider", party, "provider", currency, confirmed=confirmed, direction="receivable",
            business_date=previous.get("business_date") or first["business_date"], order_id=oid,
            order_number=order["order_number"], recognition_basis=BASIS,
            business_date_basis=previous.get("business_date_basis") or first["business_date_basis"],
            order_created_at=order["created_at"], commission_registration="collection_statement",
            payment_entry_ids=[row["id"] for row in party_entries], fee_estimate_complete=False)
        if first.get("payment_at") or previous.get("payment_at"):
            obligations[identity] = {**obligations[identity], "payment_at": previous.get("payment_at") or first["payment_at"]}
        engine.setdefault("provider_reports", {}).pop(identity, None)
    return True


def verified_claim(state, order, identity, claim, as_of):
    saved = registry(state, order["id"])
    if not saved or saved["obligation_ids"].get(claim.get("party_id")) != identity:
        return False
    party_entries = [row for row in entries(state, order["id"]) if row["provider"] == claim["party_id"]]
    page = (order.get("payment") or {}).get("order_page_balance") or {}
    if (not party_entries or claim.get("payment_entry_ids") != [row["id"] for row in party_entries]
            or claim.get("recognition_basis") != BASIS
            or claim.get("order_number") != saved["order_number"]
            or saved["currency"] != order["currency"]
            or saved["order_number"] != order.get("order_number")
            or claim.get("business_date") != party_entries[0]["business_date"]
            or page.get("recognition_basis") not in {"order_page_paid_v1", "order_page_increment_v1"}
            or (page.get("owner_id"), page.get("order_id"), page.get("order_number"), page.get("currency"))
                != (state["owner_id"], str(order["id"]), saved["order_number"], saved["currency"])
            or sum((_amount(row["amount"], saved["currency"]) for row in party_entries), ZERO)
                != _amount(claim.get("confirmed"), saved["currency"])):
        return False
    latest = _instant(as_of).astimezone(ZoneInfo("Asia/Riyadh")).date().isoformat()
    return all(row["business_date"] <= latest and row["order_created_at"] == order["created_at"]
               for row in party_entries)
