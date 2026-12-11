"""Immutable order-page payment entries; cumulative balances are only an index.

References here identify local accounting entries, never gateway transactions.
An increase is booked on its current payment platform without moving earlier
money. Commissions belong to accepted collection statements, not this reducer.
"""
from collections import defaultdict
from datetime import date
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
            or not isinstance(saved.get("owner_id"), str) or not saved["owner_id"]
            or not isinstance(saved.get("order_number"), str) or not saved["order_number"]
            or not isinstance(saved.get("currency"), str) or len(saved["currency"]) != 3
            or not saved["currency"].isascii() or not saved["currency"].isalpha() or not saved["currency"].isupper()
            or saved.get("owner_id") != state.get("owner_id") or saved.get("order_id") != str(oid)
            or not isinstance(saved.get("entries"), list) or len(saved["entries"]) > 1024
            or any(not isinstance(key, str) for key in saved["entries"])
            or len(set(saved["entries"])) != len(saved["entries"])
            or not isinstance(saved.get("obligation_ids"), dict)
            or any(party not in PROVIDERS or identity not in {"provider:" + str(oid), "provider:" + str(oid) + ":" + party}
                   for party, identity in saved["obligation_ids"].items())):
        raise ValueError("provider_payment_registry_invalid")
    for key in saved["entries"]:
        event = facts.get(key)
        if (not isinstance(key, str) or not key.startswith(EVENT) or not isinstance(event, dict)
                or event.get("schema") != BASIS or event.get("owner_id") != state["owner_id"]
                or event.get("id") != key
                or event.get("order_id") != str(oid) or event.get("currency") != saved.get("currency")
                or event.get("order_number") != saved.get("order_number") or event.get("provider") not in PROVIDERS
                or _amount(event.get("amount"), saved["currency"]) <= 0):
            raise ValueError("provider_payment_registry_invalid")
        date.fromisoformat(event["business_date"])
        _instant(event["order_created_at"])
        _instant(event["recorded_at"])
    return saved


def entries(state, oid):
    saved = registry(state, oid)
    return [state["engine"]["facts"][key] for key in saved["entries"]] if saved else []


def grouped_receipts(facts):
    """Read native totals from a report's already owner-scoped immutable facts."""
    from operational_financial_activity_runtime import checked_rows
    for key, saved in checked_rows(facts.items()):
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
    if payment.get("refund_allocation_unresolved") or payment.get("cancellations"):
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
        original = obligations.get(legacy, {}) if legacy else {}
        method = original.get("payment_method") if legacy else payment.get("payment_method")
        payment_at = original.get("payment_at") if legacy else page.get("payment_at")
        event = {"id": key, "schema": BASIS, "owner_id": owner, "order_id": oid,
            "order_number": order["order_number"], "provider": party, "currency": currency,
            "amount": money(amount, currency), "business_date": str(day), "business_date_basis": basis,
            "order_created_at": order["created_at"], "recorded_at": now.isoformat(),
            "payment_method": method, "commission_registration": "collection_statement"}
        if legacy:
            event.update(legacy_obligation_id=legacy, ledger_id=legacy)
        else:
            event["ledger_id"] = key
        if payment_at:
            event["payment_at"] = payment_at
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
    if payment.get("refunds"):
        apply_retained_payment(state, order, now, put, fact_items=history, refunds_only=True)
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


def apply_retained_payment(state, order, now, put, *, fact_items=(), refunds_only=False):
    """A net/terminal re-observation cannot replace immutable receipt entries.

    Only already normalized executed refunds can reduce the aggregate claim;
    they retain separate refund identities. Commercial edits change no money.
    """
    payment = order.get("payment") or {}
    page = payment.get("order_page_balance") or {}
    if not payment or not refunds_only and page.get("recognition_basis") in {"order_page_paid_v1", "order_page_increment_v1"}:
        return False
    oid, currency = str(order["id"]), order["currency"]
    saved = registry(state, oid)
    if not saved:
        return False
    if saved["currency"] != currency or saved["order_number"] != order["order_number"]:
        raise ValueError("provider_order_page_identity_conflict")
    if payment.get("refund_allocation_unresolved"):
        raise ValueError("provider_refund_execution_evidence_required")
    facts, obligations = state["engine"]["facts"], state["engine"]["obligations"]
    totals, refunded = defaultdict(Decimal), defaultdict(Decimal)
    for receipt in entries(state, oid):
        totals[receipt["provider"]] += _amount(receipt["amount"], currency)
    for key, item in fact_items:
        if key.startswith("refund:") and item.get("order_id") == oid:
            refunded[key.split(":", 2)[1]] += _amount(item["amount"], currency)
    updates = {}
    for refund in payment.get("refunds", []):
        if refund.get("status") not in {"executed", "settled", "Refund Executed", "Settled"}:
            continue
        party = refund.get("provider") or payment.get("provider")
        if party not in saved["obligation_ids"] or len(totals) > 1 and not refund.get("provider"):
            raise ValueError("provider_refund_execution_evidence_required")
        from operational_payment_evidence import _identity
        key = "refund:" + party + ":" + _identity(refund.get("id"), "provider_refund_execution_evidence_required")
        fact = {"order_id": oid, "amount": money(refund["amount"], currency)}
        previous_fact = facts.get(key) or updates.get(key)
        if previous_fact is not None:
            if previous_fact != fact:
                raise ValueError("provider_capture_amount_conflict")
            continue
        if _amount(fact["amount"], currency) <= 0:
            raise ValueError("provider_capture_amount_conflict")
        claim_id = saved["obligation_ids"][party]
        if any(line.get("obligation_id") == claim_id and _amount(line["amount"], currency) > 0
               for movement in state.get("movements", []) for line in movement.get("allocations", [])):
            raise ValueError("provider_postsettlement_refund_review_required")
        refunded[party] += _amount(fact["amount"], currency)
        if refunded[party] > totals[party]:
            raise ValueError("provider_capture_amount_conflict")
        updates[key] = fact
    for key, fact in updates.items():
        facts[key] = fact
    for party, gross in totals.items():
        claim_id = saved["obligation_ids"][party]
        previous = obligations[claim_id]
        confirmed = money(gross - refunded[party], currency)
        if previous["confirmed"] != confirmed:
            obligations[claim_id] = {**previous, "confirmed": confirmed}
    return True


def refund_entries(state):
    """Refund facts reduce paid-page money separately from immutable receipts."""
    from operational_financial_activity_runtime import checked_rows
    facts = state.get("engine", {}).get("facts", {})
    payments = {key.removeprefix(REGISTRY): registry(state, key.removeprefix(REGISTRY))
                for key in checked_rows(facts) if key.startswith(REGISTRY)}
    if not payments:
        return []
    represented = {"refund:" + str(case.get("refund_source_id")) + ":" + str(case.get("refund_reference"))
        for case in state.get("customer_returns", []) if case.get("refund_source_type") == "provider"
        and case.get("status") in {"refunded", "salla_refund_confirmed"}}
    result = []
    orders = state.get("engine", {}).get("provider_fee_inputs", {}).get("orders", {})
    for key, fact in checked_rows(facts.items()):
        if not key.startswith("refund:") or key in represented or not isinstance(fact, dict):
            continue
        oid = str(fact.get("order_id") or "")
        saved = payments.get(oid)
        if not saved:
            continue
        _, party, reference = key.split(":", 2)
        if party not in saved["obligation_ids"]:
            continue
        source = next((row for row in (orders.get(oid, {}).get("payment") or {}).get("refunds", [])
                       if str(row.get("id")) == reference), {})
        stamp = source.get("refunded_at") or source.get("executed_at")
        try:
            day = _instant(stamp).astimezone(ZoneInfo("Asia/Riyadh")).date().isoformat() if stamp else ""
        except ValueError:
            stamp, day = None, ""
        result.append({"id": key, "kind": "provider_refund", "party_type": "provider", "party_id": party,
            "currency": saved["currency"], "amount": fact["amount"], "order_id": oid,
            "obligation_id": saved["obligation_ids"][party], "side": "for_party",
            "order_number": saved["order_number"], "business_date": day, "occurred_at": stamp,
            "actor_id": "operational_worker"})
    return result
