"""Read-only proof gate for additional same-provider captures.

This is NOT an alternate payment ledger or a production writer. Multi-day
captures need separate effective dates and a reviewed fee/allocation model.
Keep source validation independent from financial mutation.
"""
from collections import defaultdict
from hashlib import sha256
from decimal import Decimal
from zoneinfo import ZoneInfo

from operational_payment_evidence import _amount, _identity, _instant, provider_for, resolve_provider
from operational_fee_methods import fee_rail
from operational_provider_capture_batches import FIELD, PENDING_FIELD, expand_batches
from operational_provider_transaction_evidence import VERSION
from salla_payment_collection import provider_order_page_current, provider_order_page_balance

RIYADH = ZoneInfo("Asia/Riyadh")
MAX_CAPTURES = 16
MAX_BATCHES = 16
REASON = "provider_installment_native_proof_required"


class InstallmentHold(ValueError):
    """No financial write is authorized when source proof conflicts."""


def require(condition, code=REASON):
    if not condition:
        raise InstallmentHold(code)


def _capture_id(value):
    require(isinstance(value, str) and value == _identity(value, REASON))
    return value


def _money(value):
    return _amount(value, "SAR")


def validate_installments(source, rows, *, owner, order_id, order_number, as_of):
    """Exact canonical tenders + complete independently authenticated batches.

    The caller must load these from the owner-scoped native acquisition stores.
    No timestamp or amount is obtained by subtracting an older paid total.
    At least one complete batch must cover ALL current tenders. Repeated older
    batches are accepted only when every retained financial identity agrees.
    """
    try:
        require(bool(owner) and bool(order_id) and bool(order_number))
        raw = (source.get("raw_by_source") or {}).get("salla_direct")
        require(isinstance(raw, dict) and PENDING_FIELD not in source
                and provider_order_page_current(source, raw, owner=owner,
                    order_number=order_number, provider_order_id=order_id))
        provider = resolve_provider(raw, require_known=True)
        require(provider in {"salla", "tabby", "tamara", "emkan", "paypal"})
        created_raw = raw.get("date") or raw.get("created_at") or raw.get("order_date")
        created, end = _instant(created_raw), _instant(as_of)
        updated = _instant(raw.get("updated_at") or raw.get("date_updated"))
        require(created <= updated <= end)
        total = (raw.get("amounts") or {}).get("total", raw.get("total"))
        gross = _money(total)
        balance = provider_order_page_balance(raw, "SAR", total)
        require(isinstance(balance, dict) and balance.get("remaining") is not None)
        paid, remaining = _money(balance["paid"]), _money(balance["remaining"])
        require(0 < paid <= gross and paid + remaining == gross)
        payment = raw.get("payment") or {}
        refund = (raw.get("payment_actions") or {}).get("refund_action") or {}
        require(not any(container.get(key) for container in (raw, payment, refund)
                        for key in ("refunds", "cancellations", "refunded_transactions", "cancelled_at", "refunded_at"))
                and not any(_money(container[key]) for container in (raw, payment, refund)
                            for key in ("pending_refund_amount", "cancelled", "refunded_amount", "refund_amount")
                            if container.get(key) is not None),
                "provider_installment_refund_or_cancellation_review_required")
        tenders = raw.get("payment_methods")
        require(isinstance(tenders, list) and 2 <= len(tenders) <= MAX_CAPTURES)
        expected = {}
        for tender in tenders:
            ref = _capture_id(tender["transaction_reference"])
            method = tender.get("payment_method")
            require(ref not in expected and provider_for(method) == provider
                    and tender.get("currency", "SAR") == "SAR")
            value = _money(tender["amount"])
            require(value > 0)
            plan = tender.get("plan_id")
            if plan is not None:
                plan = _identity(plan, REASON)
            expected[ref] = {"amount": format(value, ".2f"), "plan_id": plan,
                             "payment_method": fee_rail(method) if provider == "salla" else None}
        # A new fee calculation cannot guess whether an earlier card rail or
        # installment plan was the same as the new charge.
        plans = {leg["plan_id"] for leg in expected.values()}
        rails = {leg["payment_method"] for leg in expected.values()}
        require(len(plans) == len(rails) == 1 and (provider != "salla" or None not in rails),
                "provider_installment_fee_basis_review_required")
        if payment.get("plan_id") is not None:
            require(plans == {_identity(payment["plan_id"], REASON)})
        for ref in (payment.get("reference"), payment.get("transaction_reference")):
            if ref is not None:
                require(_identity(ref, REASON) in expected)
        require(sum((_money(leg["amount"]) for leg in expected.values()), Decimal(0)) == paid)
        require(isinstance(rows, list) and 0 < len(rows) <= MAX_BATCHES
                and all(isinstance(row, dict) and FIELD in row and
                        (row.get("user_id"), row.get("order_number"), row.get("provider_order_id"), row.get("source"))
                        == (owner, order_number, order_id, "salla_transactions") for row in rows))
        observations, transactions = {}, {}
        full_batch = False
        for batch in rows:
            refs = set()
            for row in expand_batches([batch], max_rows=MAX_CAPTURES):
                events = row.get("native_transaction_evidence")
                require(isinstance(events, list) and len(events) == 1)
                ev = events[0]
                ref = _capture_id(ev["reference"])
                transaction = _capture_id(ev["transaction_id"])
                require(ref in expected and ref not in refs
                        and ev.get("schema") == VERSION and "unbound_order" not in ev
                        and ev.get("provider_order_id") == order_id and ev.get("provider") == provider
                        and ev.get("currency") == "SAR" and ev.get("status") in {"paid", "captured"}
                        and transaction == row.get("transaction_id")
                        and _money(ev["amount"]) == _money(expected[ref]["amount"]))
                at = _instant(ev["paid_at"])
                require(created <= at <= updated <= end)
                candidate = {"id": ref, "native_transaction_id": transaction,
                    "amount": expected[ref]["amount"], "captured_at": at.isoformat(),
                    "business_date": at.astimezone(RIYADH).date().isoformat()}
                require(transactions.get(transaction, ref) == ref
                        and observations.get(ref, candidate) == candidate)
                transactions[transaction], observations[ref] = ref, candidate
                refs.add(ref)
            full_batch = full_batch or refs == set(expected)
        require(full_batch and set(observations) == set(expected))
        captures = sorted(observations.values(), key=lambda row: (row["captured_at"], row["id"]))
        return {"owner_id": owner, "order_id": order_id, "order_number": order_number,
                "provider": provider, "currency": "SAR", "gross": format(gross, ".2f"),
                "paid": format(paid, ".2f"), "remaining": format(remaining, ".2f"),
                "order_created_at": created.isoformat(), "source_updated_at": updated.isoformat(),
                "plan_id": next(iter(plans)), "payment_method": next(iter(rails)),
                "source_ref": "installment-batches:" + sha256(
                    "\n".join(sorted(row["fingerprint"] for row in rows)).encode()).hexdigest(),
                "captures": captures}
    except InstallmentHold:
        raise
    except (ValueError, KeyError, TypeError, ArithmeticError, AttributeError, OverflowError):
        raise InstallmentHold(REASON) from None


def plan_additional_captures(state, proof, *, cutoff, as_of):
    """Compare validated proof to the existing state without altering ANY money.

    Retain the first claim's date and enumerate only unposted native references.
    A subsequent writer must independently fence phase, source and allocations
    and implement fee handling and separate dated obligations before using it.
    """
    try:
        owner, oid, number, provider = (proof[k] for k in ("owner_id", "order_id", "order_number", "provider"))
        require(state["owner_id"] == owner and state["status"] == "active"
                and proof["currency"] == "SAR")
        start, boundary, end = (_instant(v) for v in (state["started_at"], cutoff, as_of))
        created = _instant(proof["order_created_at"])
        require(start < created <= end and start <= boundary <= end)
        engine = state["engine"]
        facts, rows, reports = (engine[k] for k in ("facts", "obligations", "provider_reports"))
        last = _instant(engine["as_of"])
        require(start <= last <= end and created <= _instant(proof["source_updated_at"]) <= end)
        key = "provider:" + oid
        row, report = rows[key], reports[key]
        require(row.get("id") == key and row.get("kind") == "provider" and row.get("party_type") == "provider"
                and row.get("party_id") == provider and row.get("currency") == "SAR"
                and row.get("direction") == "receivable" and not row.get("incomplete")
                and not row.get("superseded") and not row.get("derived_credit")
                and row.get("projection") == report and _money(report["gross"]) == _money(proof["gross"])
                and _money(report["confirmed_receivable"]) == _money(row["confirmed"])
                and not _money(report["refunded"]) and not _money(report["cancelled"]),
                "provider_installment_prior_claim_review_required")
        require(not any(k.startswith(key + ":") or k == "credit:" + key for k in rows)
                and "provider_split:" + oid not in facts and "provider_order_balance:" + oid not in facts
                and not any(k.startswith("refund:") and f.get("order_id") == oid for k, f in facts.items()),
                "provider_installment_prior_claim_review_required")
        from operational_statement_payment import statement_records
        from operational_split_payment import split_reference_owners
        require(not any(record.get("order_id") == oid for record in statement_records(state)),
                "provider_installment_settlement_review_required")
        owners = split_reference_owners(facts)
        captures = proof["captures"]
        require(isinstance(captures, list) and 2 <= len(captures) <= MAX_CAPTURES)
        refs = {cap["id"] for cap in captures}
        require(len(refs) == len(captures))
        for cap in captures:
            require(not owners.get(cap["id"], set()) - {oid},
                    "provider_installment_reference_reused")
        for collection in state.get("customer_collections", []):
            require(not (collection.get("status") == "confirmed"
                and (str(collection.get("order_id")) == oid or str(collection.get("order_number")) == number
                     or collection.get("reference") in refs)), "provider_installment_manual_collection_review_required")
        for group in ("customer_returns", "customer_exchanges"):
            require(not any(str(v.get("order_id")) == oid or str(v.get("order_number")) == number
                            for v in state.get(group, [])), "provider_installment_refund_or_cancellation_review_required")
        # Conservative first admission: any matching or ambiguous provider
        # opening/payout must remain in the reviewed allocation workflow.
        require(not any(o.get("party_type") == "provider" and o.get("party_id") in {None, "", provider}
                        and o.get("currency") in {None, "", "SAR"} for o in state.get("openings", {}).values()),
                "provider_installment_settlement_review_required")
        for movement in state.get("movements", []):
            require(not (str(movement.get("order_id")) == oid or str(movement.get("order_number")) == number
                        or movement.get("party_type") == "provider" and movement.get("party_id") in {None, "", provider}
                        or any(a.get("obligation_id") in {key, "credit:" + key} for a in movement.get("allocations", []))),
                    "provider_installment_settlement_review_required")
        old = {k.removeprefix("capture:"): f for k,f in facts.items()
               if k.startswith("capture:") and f.get("order_id") == oid}
        require(old and set(old) <= refs, "provider_installment_prior_claim_review_required")
        recognized, pending, days = Decimal(0), [], defaultdict(Decimal)
        inbox = state.get("payment_event_evidence_inbox", {})
        require(isinstance(inbox, dict))
        for cap in captures:
            ref, value, at = cap["id"], _money(cap["amount"]), _instant(cap["captured_at"])
            day = at.astimezone(RIYADH).date().isoformat()
            require(value > 0 and created <= at <= end and cap["business_date"] == day)
            if ref in old:
                saved = old[ref]
                require(saved.get("provider") == provider and _money(saved["amount"]) == value
                        and row["business_date"] == day, "provider_installment_prior_claim_review_required")
                matching = [ev for ev in inbox.values() if ev.get("native_ref") == ref and ev.get("provider") == provider]
                require(len(matching) == 1 and matching[0].get("order_id") == oid
                        and matching[0].get("kind") == "payment" and matching[0].get("currency") == "SAR"
                        and matching[0].get("status") == "already_recognized"
                        and _money(matching[0]["amount"]) == value and _instant(matching[0]["captured_at"]) == at,
                        "provider_installment_prior_date_proof_required")
                recognized += value
            else:
                require("capture:" + ref not in facts, "provider_installment_reference_reused")
                require(max(boundary, last) < at, "provider_installment_historical_review_required")
                pending.append(dict(cap))
                days[day] += value
        require(recognized == _money(row["confirmed"])
                and recognized + sum(days.values(), Decimal(0)) == _money(proof["paid"])
                and _money(proof["paid"]) + _money(proof["remaining"]) == _money(proof["gross"]),
                "provider_installment_prior_claim_review_required")
        return {"status": "candidate_only" if pending else "already_recognized",
                "order_id": oid, "provider": provider, "original_claim_date": row["business_date"],
                "prior_confirmed": format(recognized, ".2f"),
                "additional_amount": format(sum(days.values(), Decimal(0)), ".2f"),
                "additional_captures": pending,
                "amounts_by_business_date": {day: format(v, ".2f") for day,v in sorted(days.items())},
                "requires_separate_dated_claim": any(day != row["business_date"] for day in days),
                "financial_effect": "none"}
    except InstallmentHold:
        raise
    except (ValueError, KeyError, TypeError, ArithmeticError, AttributeError, OverflowError):
        raise InstallmentHold(REASON) from None
