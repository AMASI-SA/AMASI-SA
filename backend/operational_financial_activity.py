"""Read-only daily activity from the selected financial authority.

The audit hook records small, immutable after-balance evidence in the same
owner CAS/transaction as the existing effect. It does not post another movement,
change a claim, or recompute old counterparties from their present obligations.
Amounts are decimal strings. Counterparty debt is receivable minus payable:
positive is owed to the merchant; negative is owed by the merchant.
"""
from operational_state_pages import read_view
from copy import deepcopy
from collections import OrderedDict
import asyncio
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from itertools import chain
import json
from time import monotonic
from threading import Event
from zoneinfo import ZoneInfo
from fastapi import HTTPException

from operational_financial_activity_runtime import (checked_rows, join_task, preparation_checkpoint,
    preparation_scope, prepare_in_thread, wait_for_cleanup)

from operational_balance_store import STATES, digest, fail, now

TIMEZONE = "Asia/Riyadh"
RIYADH = ZoneInfo(TIMEZONE)
SNAPSHOT_SCHEMA = "operational-financial-activity-v1"
ALLOCATION_LINEAGE_SCHEMA = "inventory-payment-allocation-lineage-v1"
ALLOCATION_LINEAGE_FIELD = "financial_activity_allocation_lineage"
ALLOCATION_ACTION = "inventory_payment_allocated"
FINANCIAL_ACTIONS = frozenset({
    "movement_saved", "order_bank_credited", "prepaid_shipping_paid",
    "driver_payment_review_approved", "customer_return_saved",
    "salla_customer_compensation_source_confirmed", "customer_exchange_saved",
    "customer_collection_recorded", "financial_refund_bank_confirmed", "financial_refund_execution_recorded",
})
SYSTEM_ACTORS = frozenset({"operational_order_worker"})
NON_DEBT_PARTIES = frozenset({"operating_expense", "owner_withdrawal", "bank", "cash"})
# Only prepared, permission-scoped report pages are retained. A normal request
# never warms this cache in the background or updates the financial authority.
CACHE_TTL = 120
CACHE_BYTES = 32 * 1024 * 1024
CACHE_ENTRIES = 8
_PAGE_CACHE = OrderedDict()
_BUILDING = {}

# This reader needs the immutable financial audit, not the reconciliation audit
# archive or idempotency request payloads. Keep the expensive general state
# unpacker out of a read-only movement page.
from operational_balance_archive import ArchiveError, SNAPSHOT, unpack_financial_snapshot

ACTIVITY_FIELDS = {"_id": 0, "owner_id": 1, "revision": 1, "status": 1, "started_at": 1,
                   "movements": 1, "audit": 1, "customer_returns": 1, "customer_collections": 1,
                   "driver_payment_review_facts": 1, "engine.obligations": 1, SNAPSHOT: 1}


def _instant(value):
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return stamp.astimezone(timezone.utc) if stamp.tzinfo is not None else None
    except (TypeError, ValueError):
        return None


def _timestamp(value):
    parsed = _instant(value)
    return parsed.isoformat() if parsed is not None else None


def _amount(value):
    try:
        number = Decimal(str(value))
        if not number.is_finite() or number != number.quantize(Decimal(".01")):
            raise ValueError()
        return format(number, ".2f")
    except (ValueError, TypeError, InvalidOperation):
        fail("financial_movements_source_invalid", "تعذر التحقق من مبالغ سجل الحركات", 503)


def date_range(from_date, to_date):
    try:
        start, end = date.fromisoformat(from_date), date.fromisoformat(to_date)
        if start.isoformat() != from_date or end.isoformat() != to_date:
            raise ValueError()
        if end < start:
            raise ValueError()
        lower = datetime.combine(start, datetime.min.time(), RIYADH)
        upper = datetime.combine(end + timedelta(days=1), datetime.min.time(), RIYADH)
    except (ValueError, TypeError, OverflowError):
        fail("financial_movements_range_invalid", "اختر تاريخ بداية ونهاية صحيحين وبالترتيب", 422)
    return lower, upper


def _base(identity, raw, *, account_type, account_id, account_name,
          amount, currency, direction, party_type=None, party_id=None, party_name=None):
    amount = _amount(amount)
    if Decimal(amount) <= 0:
        fail("financial_movements_source_invalid", "تعذر التحقق من مبلغ الحركة المالية", 503)
    return {
        "id": identity, "occurred_at": _timestamp(raw.get("occurred_at")),
        "recorded_at": None, "activity_at": None, "time_basis": "unavailable",
        "employee_id": raw.get("actor_id") or None,
        "employee_name": None, "employee_source": "unavailable",
        "account_id": account_id or None, "account_name": account_name or None,
        "account_type": account_type or None, "amount": amount,
        "currency": currency, "direction": direction,
        "counterparty_id": party_id or None, "counterparty_name": party_name or None,
        "counterparty_type": party_type or None,
        "account_balance_after": None, "account_balance_status": "unavailable",
        "account_balance_currency": currency,
        "counterparty_balance_after": None,
        "counterparty_balance_status": "not_applicable" if party_type in NON_DEBT_PARTIES else "unavailable",
        "counterparty_balance_basis": None,
        "counterparty_balance_currency": raw.get("currency") or currency,
        "balance_as_of": None, "kind": raw.get("kind") or "movement",
        "reference": raw.get("reference") or None,
        "order_number": str(raw.get("order_number") or raw.get("original_order_number") or "") or None,
        "notes": [raw["note"]] if isinstance(raw.get("note"), str) and raw["note"].strip() else [],
    }


def _seal_basis(row):
    return {key: row.get(key) for key in (
        "id", "occurred_at", "employee_id", "account_id", "account_type", "amount", "currency", "direction",
        "counterparty_id", "counterparty_type", "counterparty_balance_currency", "kind", "reference", "order_number",
    )}


def _movement_rows(movement, facts, allowed=None):
    preparation_checkpoint()
    if allowed is not None:
        source = (movement.get("bank_kind"), movement.get("bank_id"))
        if not source[1] and movement.get("party_type") in {"bank", "cash", "employee_custody"}:
            source = (movement.get("party_type"), movement.get("party_id"))
        destination = (movement.get("party_type"), movement.get("party_id"))
        if source not in allowed and not (movement.get("kind") == "transfer" and destination in allowed):
            return []
    identity = "movement:" + str(movement["id"])
    kind, account_id = movement.get("bank_kind"), movement.get("bank_id")
    party_type, party_id, party_name = movement.get("party_type"), movement.get("party_id"), movement.get("name")
    fact = facts.get(movement.get("driver_review_event_id"))
    if fact and fact.get("movement_id") == movement["id"]:
        party_type, party_id, party_name = "store_driver", fact["driver_id"], None
    elif (party_type, party_id) == (kind, account_id):
        # A direct receipt records its bank as both technical legs. The bank is
        # not the customer/driver; do not invent their identity or a zero debt.
        party_type = "customer" if movement.get("order_id") or movement.get("exchange_id") else None
        party_id = party_name = None
    if not account_id and movement.get("party_type") in {"bank", "cash", "employee_custody"}:
        kind, account_id = movement["party_type"], movement["party_id"]
        account_name = movement.get("name")
        party_type = party_id = party_name = None
    else:
        account_name = movement.get("bank_name")
    rows = []
    if allowed is None or (kind, account_id) in allowed:
        rows.append(_base(identity, movement, account_type=kind, account_id=account_id,
                    account_name=account_name, amount=movement.get("bank_amount") or movement["amount"],
                    currency=movement.get("bank_currency") or movement["currency"], direction=movement["direction"],
                    party_type=party_type, party_id=party_id, party_name=party_name))
    if movement.get("kind") == "transfer" and (allowed is None or (movement.get("party_type"), movement.get("party_id")) in allowed):
        rows.append(_base(identity + ":destination", movement,
            account_type=movement["party_type"], account_id=movement["party_id"], account_name=movement.get("name"),
            amount=movement["amount"], currency=movement["currency"],
            direction="outgoing" if movement["direction"] == "incoming" else "incoming",
            party_type=kind, party_id=account_id, party_name=movement.get("bank_name")))
    for item in rows:
        # Pin allocation and source-currency effects too: an unchanged SAR
        # debit must not reuse a USD counterparty balance after a source edit.
        financial_fields = {key: movement.get(key) for key in (
            "amount", "currency", "bank_amount", "bank_currency", "bank_fee_amount", "actual_fee_amount",
            "allocations", "external_operation", "funding_mode", "driver_review_event_id", "exchange_id",
            "party_type", "party_id", "bank_kind", "bank_id", "direction", "kind",
        )}
        if movement.get("settlement_scope"):
            financial_fields["settlement_scope"] = movement["settlement_scope"]
        item["_basis"] = digest([_seal_basis(item), financial_fields])
        item["_movement_id"] = movement["id"]
        item["_actor_recorded_name"] = movement.get("actor_name") or None
    return rows


def _allocation_change(event, owner):
    """Verify the narrow attribution-only transition before trusting its seal.

    This does not project a historical balance. The actual allocation writer
    independently proves the full financial report has zero delta before audit.
    """
    before, after = event["before"]["movement"], event["after"]["movement"]
    result = event["after"]["allocation"]
    invoice = result["invoice"]
    if (event["action"] != ALLOCATION_ACTION or event["actor_id"] != owner
            or event["source"] != "inventory_purchase"
            or {k: v for k, v in before.items() if k != "allocations"}
            != {k: v for k, v in after.items() if k != "allocations"}
            or before.get("party_type") != "supplier" or before.get("currency") != "SAR"
            or before.get("direction") != "outgoing" or before.get("kind") not in {"payment", "settlement"}
            or before.get("bank_kind") not in {"bank", "cash", "employee_custody"} or not before.get("bank_id")
            or before.get("settlement_scope") not in {None, "account"}
            or before.get("native_payment_operation_id") or before.get("source") == "native_purchase_link"
            or before.get("exchange_id") or before.get("order_number") or before.get("external_operation")
            or any(value for key, value in before.items() if key.startswith("automatic_"))
            or before.get("status") in {"reversed", "void", "voided", "cancelled", "canceled"}
            or before.get("reversed_at") or before.get("reversal_id") or before.get("voided_at")
            or result.get("movement_id") != before["id"] or result.get("invoice_id") != invoice.get("id")
            or invoice.get("supplier_id") != before.get("party_id") or invoice.get("currency") != "SAR"
            or result.get("financial_effect") != "allocation_only"
            or result.get("cash_effect") != "0.00" or result.get("supplier_balance_effect") != "0.00"):
        raise ValueError("invalid allocation lineage scope")
    amount = Decimal(_amount(before["amount"]))
    if (amount <= 0 or before.get("bank_currency") not in {None, "SAR"}
            or Decimal(_amount(before.get("bank_amount") or before["amount"])) != amount
            or any(Decimal(_amount(before.get(key) or "0")) for key in ("actual_fee_amount", "bank_fee_amount"))):
        raise ValueError("invalid allocation principal")

    def allocations(movement):
        values = {}
        for row in movement.get("allocations", []):
            if (set(row) != {"obligation_id", "amount"} or not isinstance(row["obligation_id"], str)
                    or not row["obligation_id"] or row["obligation_id"] in values):
                raise ValueError("invalid allocation identity")
            value = Decimal(_amount(row["amount"]))
            if value <= 0:
                raise ValueError("invalid allocation amount")
            values[row["obligation_id"]] = value
        return values

    old, new = allocations(before), allocations(after)
    target, added = invoice["obligation_id"], Decimal(_amount(result["allocated_amount"]))
    expected = {**old, target: old.get(target, Decimal(0)) + added}
    if (added <= 0 or not target or new != expected or sum(new.values()) > amount
            or Decimal(_amount(result["available"])) != amount - sum(new.values())):
        raise ValueError("invalid allocation-only delta")
    previous, current = _movement_rows(before, {}), _movement_rows(after, {})
    if len(previous) != 1 or len(current) != 1 or _seal_basis(previous[0]) != _seal_basis(current[0]):
        raise ValueError("allocation changed a cash activity")
    return before, after, previous[0], current[0]


def _allocation_lineage_heads(state, pending=None):
    """Resolve ordered, sealed allocation ancestry to an original cash seal.

    A missing/invalid link poisons that chain. Nothing here repairs old evidence,
    edits a cash snapshot, or substitutes today's balance for a past balance.
    ``pending`` is the new audit event, before its existing atomic append.
    """
    heads, touched = {}, set()
    for event in chain(checked_rows(state.get("audit", [])), [pending] if pending is not None else []):
        if event.get("action") == "movement_saved":
            movement = event.get("after") or {}
            identity = movement.get("id") if isinstance(movement, dict) else None
            if not isinstance(identity, str) or not identity:
                continue
            if identity in heads:
                heads[identity] = None
                continue
            try:
                rows = _movement_rows(movement, {})
                snapshots = [snap for snap in event.get("financial_activity_snapshots", [])
                    if isinstance(snap, dict) and snap.get("schema") == SNAPSHOT_SCHEMA
                    and snap.get("owner_id") == state["owner_id"] and snap.get("audit_id") == event["id"]
                    and len(rows) == 1 and snap.get("activity_id") == rows[0]["id"] and snap.get("basis") == rows[0]["_basis"]
                    and snap.get("seal") == digest({k: v for k, v in snap.items() if k != "seal"})]
                heads[identity] = ({"snapshot": snapshots[0], "basis": rows[0]["_basis"],
                    "movement_hash": digest(movement), "event_id": event["id"], "seal": snapshots[0]["seal"]}
                    if len(snapshots) == 1 else None)
            except (AttributeError, KeyError, TypeError, ValueError, ArithmeticError, HTTPException):
                heads[identity] = None
            continue
        if event.get("action") != ALLOCATION_ACTION and ALLOCATION_LINEAGE_FIELD not in event:
            continue
        # Even a malformed link must not permit fallback to an older endpoint.
        ids = set()
        before = event.get("before") if isinstance(event.get("before"), dict) else {}
        after = event.get("after") if isinstance(event.get("after"), dict) else {}
        for value in (before.get("movement"), after.get("movement"), after.get("allocation"), event.get(ALLOCATION_LINEAGE_FIELD)):
            if isinstance(value, dict):
                identity = value.get("movement_id") or value.get("id")
                if isinstance(identity, str) and identity:
                    ids.add(identity)
        touched.update(ids)
        previous = heads.get(next(iter(ids))) if len(ids) == 1 else None
        for identity in ids:
            heads[identity] = None
        if previous is None:
            continue
        try:
            before, after, old_row, new_row = _allocation_change(event, state["owner_id"])
            if digest(before) != previous["movement_hash"] or old_row["_basis"] != previous["basis"]:
                continue
            proof = {"schema": ALLOCATION_LINEAGE_SCHEMA, "owner_id": state["owner_id"], "audit_id": event["id"],
                "movement_id": before["id"], "activity_id": new_row["id"],
                "before_basis": old_row["_basis"], "after_basis": new_row["_basis"],
                "before_movement_hash": digest(before), "after_movement_hash": digest(after),
                "previous_audit_id": previous["event_id"], "previous_seal": previous["seal"],
                "origin_audit_id": previous["snapshot"]["audit_id"], "origin_snapshot_seal": previous["snapshot"]["seal"],
                "event_hash": digest({key: event[key] for key in ("id", "actor_id", "at", "action", "before", "after", "source", "reason")})}
            proof["seal"] = digest(proof)
            if event is pending:
                event[ALLOCATION_LINEAGE_FIELD] = proof
            elif event.get(ALLOCATION_LINEAGE_FIELD) != proof:
                continue
            heads[before["id"]] = {"snapshot": previous["snapshot"], "basis": new_row["_basis"],
                "movement_hash": digest(after), "event_id": event["id"], "seal": proof["seal"]}
        except (AttributeError, KeyError, TypeError, ValueError, ArithmeticError, HTTPException):
            continue
    return {identity: heads.get(identity) for identity in touched}


def _refund_row(case):
    preparation_checkpoint()
    if case.get("status") not in {"refunded", "salla_refund_confirmed"}:
        return None
    if case.get("refund_source_type") not in {"bank", "provider"} or not case.get("refund_source_id"):
        return None
    raw = {"occurred_at": case.get("refunded_at"), "actor_id": case.get("confirmed_by") or (
               case.get("created_by") if case.get("status") == "salla_refund_confirmed" else None),
           "currency": case["currency"], "kind": "customer_refund", "reference": case.get("refund_reference"),
           "order_number": case.get("order_number"), "note": case.get("note")}
    row = _base("refund:" + str(case["id"]), raw, account_type=case["refund_source_type"],
                account_id=case["refund_source_id"], account_name=case.get("refund_source_name"),
                amount=case["amount"], currency=case["currency"], direction="outgoing",
                party_type="customer", party_id=case.get("customer_id"), party_name=case.get("customer_name"))
    row["_basis"] = digest(_seal_basis(row))
    return row


def _collection_row(case):
    if case.get("status") != "confirmed" or case.get("destination_type") not in {"bank", "provider"}:
        return None
    raw = {"occurred_at": case["executed_at"], "actor_id": case["created_by"],
           "currency": case["currency"], "kind": "customer_collection", "reference": case["reference"],
           "order_number": case["order_number"], "note": case["reason"]}
    row = _base("customer_collection:" + case["id"], raw, account_type=case["destination_type"],
                account_id=case["destination_id"], account_name=case["destination_name"], amount=case["amount"],
                currency=case["currency"], direction="incoming", party_type="customer")
    row["_basis"] = digest([_seal_basis(row), case.get("fee_amount"), case.get("fee_status")])
    row["_actor_recorded_name"] = case.get("created_by_snapshot", {}).get("name")
    return row


def _pos_row(fact):
    preparation_checkpoint()
    raw = {"occurred_at": fact["approved_at"], "actor_id": fact["approved_by"], "currency": fact["currency"],
           "kind": "pos_collection_approved", "reference": fact.get("transaction_reference"),
           "order_number": fact.get("order_number")}
    row = _base("pos:" + fact["id"], raw, account_type="pos_receivable", account_id=fact["destination_id"],
                account_name=fact.get("destination_name"), amount=fact["amount"], currency=fact["currency"],
                direction="noncash", party_type="store_driver", party_id=fact["driver_id"])
    row["notes"] = ["اعتماد ذمة شبكة؛ لا يمثل إيداعًا في البنك."]
    row["_basis"] = digest(_seal_basis(row))
    return row


def operational_rows(state, allowed=None):
    preparation_checkpoint()
    from operational_driver_review_report import validated_review_facts
    facts, issues = validated_review_facts(state)
    preparation_checkpoint()
    by_id = {row["id"]: row for row in checked_rows(facts)}
    rows = [item for movement in checked_rows(state.get("movements", [])) for item in _movement_rows(movement, by_id, allowed)]
    from operational_workspace_refunds import recorded_bank_refund_match
    rows.extend(row for case in checked_rows(state.get("customer_returns", []))
                if (allowed is None or (case.get("refund_source_type"), case.get("refund_source_id")) in allowed)
                and not recorded_bank_refund_match(state, case)
                and (row := _refund_row(case)) is not None)
    from operational_customer_collection_effects import collection_match
    for case in checked_rows(state.get("customer_collections", [])):
        if allowed is not None and (case.get("destination_type"), case.get("destination_id")) not in allowed:
            continue
        if case.get("destination_type") == "bank" and collection_match(state, case):
            continue  # Its canonical bank movement already appears above.
        row = _collection_row(case)
        if row is not None:
            rows.append(row)
    rows.extend(_pos_row(fact) for fact in checked_rows(facts) if fact["payment_method"] == "card_terminal"
                and (allowed is None or ("pos_receivable", fact["destination_id"]) in allowed))
    identities = [row["id"] for row in checked_rows(rows)]
    if len(identities) != len(set(identities)):
        fail("financial_movements_source_invalid", "يوجد تعارض في هوية الحركات المالية", 503)
    return rows, issues


def _affected(state, event):
    after, before = event.get("after") or {}, event.get("before") or {}
    action = event["action"]
    if action in {"movement_saved", "order_bank_credited", "prepaid_shipping_paid"}:
        return {"movement:" + str(after["id"]), "movement:" + str(after["id"]) + ":destination"}
    if action == "driver_payment_review_approved":
        return {"movement:" + str(after["movement_id"])} if after.get("movement_id") else {"pos:" + str(after["id"])}
    if action in {"customer_return_saved", "salla_customer_compensation_source_confirmed", "financial_refund_bank_confirmed", "financial_refund_execution_recorded"}:
        return {"refund:" + str(after["id"])} if _refund_row(after) and not _refund_row(before) else set()
    if action == "customer_collection_recorded":
        return {"customer_collection:" + str(after["id"])} if _collection_row(after) else set()
    if action == "customer_exchange_saved":
        previous = {row["movement_id"] for row in before.get("contributions", [])}
        return {"movement:" + row["movement_id"] for row in after.get("contributions", [])
                if row["movement_id"] not in previous and not row.get("linked_existing")}
    return set()


def _cash_only_projection(state, selected):
    """Project cash legs without unrelated debt/fee/report work.

    This deliberately has no cross-event cache: every capture sees the current
    transaction state, including edited openings and newly executed refunds.
    Only bank/cash events without a debt counterparty qualify. Other events
    retain the authoritative full report, including its credit reconciliation.
    The cash arithmetic is parity-tested against that report for every prefix.
    """
    if any(row["account_type"] not in {"bank", "cash"}
           or (row["counterparty_id"] and row["counterparty_type"] not in NON_DEBT_PARTIES)
           for row in selected):
        return None
    keys = {(r["account_type"], r["account_id"], r["currency"]) for r in selected}
    # Preserve names for non-debt transfer counterparts as the full report does.
    keys.update((r["counterparty_type"], r["counterparty_id"], r["counterparty_balance_currency"])
                for r in selected if r["counterparty_type"] in {"bank", "cash"})
    return {"parties": list(cash_positions(state, keys).values()), "obligations": []}


def cash_positions(state, keys):
    """Actual bank, cash or custody balances from cash legs, independent of open obligations."""
    parties = {}

    def add(key, value, name=None):
        if key not in keys:
            return
        if key not in parties:
            parties[key] = {"party_type": key[0], "party_id": key[1], "currency": key[2],
                            "name": name or key[1], "actual": Decimal(0)}
        parties[key]["actual"] += value

    for opening in state.get("openings", {}).values():
        key = (opening["party_type"], opening["party_id"], opening["currency"])
        if key in keys:
            amount = Decimal(_amount(opening["amount"]))
            add(key, amount if opening["direction"] == "for_us" else -amount, opening.get("name"))
    for movement in state.get("movements", []):
        party_key = (movement["party_type"], movement["party_id"], movement["currency"])
        bank_key = (movement.get("bank_kind"), movement.get("bank_id"),
                    movement.get("bank_currency") or movement["currency"])
        if party_key not in keys and bank_key not in keys:
            continue
        amount = Decimal(_amount(movement["amount"]))
        signed = amount if movement["direction"] == "incoming" else -amount
        if movement.get("bank_id") and bank_key in keys:
            bank_amount = Decimal(_amount(movement.get("bank_amount") or movement["amount"]))
            add(bank_key, bank_amount if signed > 0 else -bank_amount, movement.get("bank_name"))
        if party_key in keys:
            # A direct bank receipt has both technical legs on the same bank;
            # only its bank leg changes cash. Transfers have a second real leg.
            value = -signed if movement["kind"] == "transfer" else (
                signed if movement["kind"] == "correction" and not movement.get("bank_id") else Decimal(0))
            if party_key[0] == "employee_custody" and movement["kind"] != "correction":
                value = -signed
            add(party_key, value, movement.get("name"))
    for case in state.get("customer_returns", []):
        key = (case.get("refund_source_type"), case.get("refund_source_id"), case.get("currency"))
        if (key in keys and key[0] == "bank"
                and case.get("status") in {"refunded", "salla_refund_confirmed"}):
            from operational_workspace_refunds import recorded_bank_refund_match
            if recorded_bank_refund_match(state, case):
                continue
            add(key, -Decimal(_amount(case["amount"])), case.get("refund_source_name"))
    from operational_customer_collection_effects import collection_match
    for case in state.get("customer_collections", []):
        key = (case.get("destination_type"), case.get("destination_id"), case.get("currency"))
        if key in keys and key[0] == "bank" and case.get("status") == "confirmed" and collection_match(state, case) is None:
            add(key, Decimal(_amount(case["amount"])), case.get("destination_name"))
    return parties


def _driver_review_projection(state, selected):
    from operational_driver_responsibility import KIND as DRIVER_REVIEW_RESPONSIBILITY
    drivers = {r["counterparty_id"] for r in selected if r["counterparty_type"] == "store_driver"}
    if any(r.get("kind") == DRIVER_REVIEW_RESPONSIBILITY and r.get("party_id") in drivers
           for r in state.get("engine", {}).get("obligations", {}).values()):
        return None  # Use canonical report with exact destination/release proof.
    return _ordinary_debt_projection(state, selected, counterparty_type="store_driver",
                                     account_types={"bank", "cash", "pos_receivable"})


def _prepaid_projection(state, selected):
    return _ordinary_debt_projection(state, selected, counterparty_type="courier",
                                     account_types={"bank", "cash"})


def _ordinary_debt_projection(state, selected, *, counterparty_type, account_types):
    """Exact selected cash/POS and ordinary confirmed debt in this transaction.

    No cross-event cache. Only the report's ordinary debt types qualify; special
    supplier/provider credit reconciliation and funding models keep the report
    fallback. Net debt preserves corrections, advances and overallocations.
    """
    if any(r["account_type"] not in account_types
           or r["counterparty_type"] != counterparty_type for r in selected):
        return None
    keys = {(r["counterparty_type"], r["counterparty_id"], r["counterparty_balance_currency"]) for r in selected}
    keys.update((r["account_type"], r["account_id"], r["currency"])
                for r in selected if r["account_type"] == "pos_receivable")
    obligations = [r for r in state.get("engine", {}).get("obligations", {}).values()
                   if (r["party_type"], r["party_id"], r["currency"]) in keys and not r.get("superseded")]
    if any(r.get("kind") in {"supplier", "provider"} or r.get("funding_type")
           or r.get("derived_credit") for r in obligations):
        return None
    parties = {}

    def get(row):
        key = row["party_type"], row["party_id"], row["currency"]
        if key not in parties:
            parties[key] = {"party_type": key[0], "party_id": key[1], "currency": key[2],
                "name": row.get("name") or key[1], "outstanding_receivable": Decimal(0),
                "outstanding_payable": Decimal(0)}
        return parties[key]

    # Opening debt has its own allocation identity; it is not an extra movement.
    for row in state.get("openings", {}).values():
        if (row["party_type"], row["party_id"], row["currency"]) in keys:
            get(row)
            obligations.append({**row, "confirmed": row["amount"],
                "direction": "receivable" if row["direction"] == "for_us" else "payable"})
    ids = {r["id"] for r in obligations}
    allocated = {}
    for movement in state.get("movements", []):
        for allocation in movement.get("allocations", []):
            identity = allocation["obligation_id"]
            if identity in ids:
                allocated[identity] = allocated.get(identity, Decimal(0)) + Decimal(_amount(allocation["amount"]))
    for row in obligations:
        party = get(row)
        remaining = Decimal(_amount(row.get("confirmed", "0"))) - allocated.get(row["id"], Decimal(0))
        # The full report suppresses a negative original claim when an explicit
        # credit claim exists. Keep the same rule even for unusual old state.
        if remaining < 0 and "credit:" + row["id"] in state.get("engine", {}).get("obligations", {}):
            continue
        field = "outstanding_" + row["direction"]
        party[field] += remaining
    for movement in state.get("movements", []):
        if (movement["party_type"], movement["party_id"], movement["currency"]) not in keys:
            continue
        party = get(movement)
        amount = Decimal(_amount(movement["amount"]))
        if movement["kind"] == "correction":
            party["outstanding_receivable"] += amount if movement["direction"] == "incoming" else -amount
        elif movement["kind"] != "transfer":
            unused = amount - sum((Decimal(_amount(a["amount"])) for a in movement.get("allocations", [])), Decimal(0))
            if movement.get("settlement_scope") == "account":
                unused += Decimal(_amount(movement.get("actual_fee_amount", "0")))
            if unused > 0:
                party["outstanding_receivable"] += unused if movement["direction"] == "outgoing" else -unused
    cash_rows = [{**r, "counterparty_id": None, "counterparty_type": None} for r in selected
                 if r["account_type"] in {"bank", "cash"}]
    cash = _cash_only_projection(state, cash_rows) if cash_rows else {"parties": []}
    return {"parties": [*cash["parties"], *parties.values()], "obligations": obligations}


def capture_after_balances(state, event):
    """Called after each real effect, before its existing atomic audit append.

    Deliberately no database access and no modification of monetary records.
    Each worker append is audited separately, so a batch cannot stamp its final
    balance onto every preceding movement. Historic entries are never backfilled.
    """
    if event["action"] == ALLOCATION_ACTION:
        _allocation_lineage_heads(state, pending=event)
        return
    if event["action"] not in FINANCIAL_ACTIONS:
        return
    affected = _affected(state, event)
    if not affected:
        return
    # Normalize only this event. An unrelated malformed historical display row
    # must not turn an otherwise valid new monetary write into a feed failure.
    action, after = event["action"], event.get("after") or {}
    if action in {"movement_saved", "order_bank_credited", "prepaid_shipping_paid"}:
        selected = _movement_rows(after, {})
    elif action == "driver_payment_review_approved":
        from operational_driver_review_report import validated_review_facts
        facts, _ = validated_review_facts({**state, "driver_payment_review_facts": {after["id"]: after}})
        if not facts:
            return
        fact = facts[0]
        selected = ([_pos_row(fact)] if fact["payment_method"] == "card_terminal" else [
            row for movement in state.get("movements", []) if movement.get("id") == fact["movement_id"]
            for row in _movement_rows(movement, {fact["id"]: fact})])
    elif action in {"customer_return_saved", "salla_customer_compensation_source_confirmed", "financial_refund_bank_confirmed", "financial_refund_execution_recorded"}:
        selected = [_refund_row(after)]
    elif action == "customer_collection_recorded":
        selected = [_collection_row(after)]
    else:
        selected = [row for movement in state.get("movements", []) if "movement:" + str(movement.get("id")) in affected
                    for row in _movement_rows(movement, {})]
    if not selected:
        return
    from operational_balance_service import report
    # Financial projections do not consume audit/request history. Avoid copying
    # the growing sealed log for every automatic movement in a worker batch.
    try:
        projection = _cash_only_projection(state, selected)
        if projection is None and action == "movement_saved" and after.get("settlement_scope") == "account":
            from operational_party_projection_state import party_projection_state
            kind, identity = after["party_type"], after["party_id"]
            scoped = party_projection_state(state, kind, identity)
            projection = report(scoped)
            cash_keys = {(r["account_type"], r["account_id"], r["currency"]) for r in selected
                         if r["account_type"] in {"bank", "cash"}}
            projection["parties"].extend(cash_positions(state, cash_keys).values())
        if projection is None and action == "driver_payment_review_approved":
            projection = _driver_review_projection(state, selected)
        if projection is None and action == "prepaid_shipping_paid":
            projection = _prepaid_projection(state, selected)
        if projection is None:
            projection = report({**state, "audit": [], "requests": {},
                                 "engine": {**state.get("engine", {}), "audit": []}})
    except (ValueError, KeyError, TypeError, ArithmeticError, HTTPException):
        # This hook only adds evidence. The existing writer still owns all of
        # its validations. An unprojectable historical balance is unavailable,
        # and never blocks or changes that writer's already valid amount.
        projection = {"parties": [], "obligations": []}
    parties = {(r["party_type"], r["party_id"], r["currency"]): r for r in projection["parties"]}
    incomplete = {(r["party_type"], r["party_id"], r["currency"])
                  for r in projection["obligations"] if r.get("incomplete")}
    captured = now()
    snapshots = []
    for row in selected:
        account_key = (row["account_type"], row["account_id"], row["currency"])
        party_key = (row["counterparty_type"], row["counterparty_id"], row["counterparty_balance_currency"])
        account, party = parties.get(account_key), parties.get(party_key)
        entry = {"schema": SNAPSHOT_SCHEMA, "owner_id": state["owner_id"], "audit_id": event["id"],
                 "activity_id": row["id"], "basis": row["_basis"], "captured_at": captured,
                 "account_balance_after": None, "account_balance_status": "unavailable",
                 "counterparty_balance_after": None, "counterparty_balance_status": row["counterparty_balance_status"],
                 "counterparty_balance_basis": None}
        has_opening = any((r["party_type"], r["party_id"], r["currency"]) == account_key
                          for r in state.get("openings", {}).values())
        if account and account_key[0] in {"bank", "cash"} and has_opening:
            entry.update(account_balance_after=_amount(account["actual"]), account_balance_status="available")
        elif account and account_key[0] == "pos_receivable" and account_key not in incomplete:
            entry.update(account_balance_after=_amount(Decimal(account["outstanding_receivable"]) - Decimal(account["outstanding_payable"])),
                         account_balance_status="available")
        if party and party_key not in incomplete and row["counterparty_balance_status"] != "not_applicable":
            entry.update(counterparty_balance_after=_amount(Decimal(party["outstanding_receivable"]) - Decimal(party["outstanding_payable"])),
                         counterparty_balance_status="available", counterparty_balance_basis="confirmed_obligations")
        # Names are frozen only if already present in the authoritative state.
        entry["counterparty_name"] = (party or {}).get("name") or row["counterparty_name"]
        entry["account_name"] = (account or {}).get("name") or row["account_name"]
        entry["seal"] = digest(entry)
        snapshots.append(entry)
    event["financial_activity_snapshots"] = snapshots


def attach_snapshots(state, rows):
    if not rows:
        return
    activity_ids = {row["id"] for row in checked_rows(rows)}
    indexed = {}
    recorded = {}
    has_allocations = False
    for event in checked_rows(state.get("audit", [])):
        has_allocations = has_allocations or event.get("action") == ALLOCATION_ACTION or ALLOCATION_LINEAGE_FIELD in event
        if event.get("action") not in FINANCIAL_ACTIONS:
            continue
        try:
            affected = _affected(state, event)
        except (KeyError, TypeError, ValueError):
            # A malformed old provenance record cannot grant a historical
            # balance or make an inaccessible account observable via an error.
            continue
        for identity in affected:
            # Old audit time is useful provenance for manual operations only;
            # worker audit stamps can be historical order completion times.
            if identity in activity_ids and event.get("actor_id") not in SYSTEM_ACTORS:
                recorded.setdefault(identity, _timestamp(event.get("at")))
        for snap in checked_rows(event.get("financial_activity_snapshots", [])):
            if (snap.get("activity_id") in activity_ids
                    and snap.get("schema") == SNAPSHOT_SCHEMA and snap.get("owner_id") == state["owner_id"]
                    and snap.get("audit_id") == event["id"]
                    and snap.get("seal") == digest({k: v for k, v in snap.items() if k != "seal"})):
                indexed.setdefault(snap.get("activity_id"), []).append(snap)
    lineage = _allocation_lineage_heads(state) if has_allocations else {}
    movements = {movement.get("id"): movement for movement in checked_rows(state.get("movements", []))} if lineage else {}
    for row in checked_rows(rows):
        row["recorded_at"] = recorded.get(row["id"])
        matches = [s for s in indexed.get(row["id"], []) if s["basis"] == row["_basis"]]
        identity = row.get("_movement_id")
        if identity in lineage:
            head = lineage[identity]
            matches = ([head["snapshot"]] if head and head["basis"] == row["_basis"]
                and digest(movements.get(identity)) == head["movement_hash"] else [])
        if len(matches) != 1:
            continue
        snap = matches[0]
        for field in ("account_balance_after", "account_balance_status", "counterparty_balance_after", "counterparty_balance_status"):
            row[field] = snap[field]
        row["counterparty_balance_basis"] = "confirmed_obligations" if row["counterparty_balance_status"] == "available" else None
        row["balance_as_of"] = row["recorded_at"] = _timestamp(snap["captured_at"])
        row["counterparty_name"] = snap.get("counterparty_name") or row["counterparty_name"]
        row["account_name"] = snap.get("account_name") or row["account_name"]
    for row in checked_rows(rows):
        row["activity_at"] = row["recorded_at"] or row["occurred_at"]
        row["time_basis"] = "recorded" if row["recorded_at"] else "occurred" if row["occurred_at"] else "unavailable"


def apply_account_scope(rows, allowed):
    """None means verified owner; empty set means no assigned accounts."""
    if allowed is None:
        return [deepcopy(row) for row in checked_rows(rows)]
    visible = []
    for original in checked_rows(rows):
        if (original["account_type"], original["account_id"]) not in allowed:
            continue
        row = deepcopy(original)
        if row["counterparty_type"] in {"bank", "cash"} and (
                row["counterparty_type"], row["counterparty_id"]) not in allowed:
            # Transfer source access never grants the other account's identity,
            # after balance, reference or free text that could name that account.
            row.update(counterparty_type=None, counterparty_id=None, counterparty_name=None,
                       counterparty_balance_after=None, counterparty_balance_status="unavailable",
                       counterparty_balance_basis=None, counterparty_balance_currency=None, reference=None, order_number=None,
                       notes=["تفاصيل الحساب المقابل خارج صلاحية العرض."])
        visible.append(row)
    return visible


def scoped_legacy_movements(state, allowed):
    """Keep the old feed from bypassing the same account ACL as the daily page.

    Staff receive only safe display fields for authorized cash legs. Inbound
    transfer legs remain visible even when the source account is inaccessible;
    the other account's identity, free text and financial metadata are redacted.
    Owners retain the existing full movement contract.
    """
    preparation_checkpoint()
    if allowed is None:
        result = deepcopy(state.get("movements", []))
        preparation_checkpoint()
        return result
    visible = []
    for movement in checked_rows(state.get("movements", [])):
        for row in checked_rows(apply_account_scope(_movement_rows(movement, {}, allowed), allowed)):
            visible.append({
                "id": row["id"].removeprefix("movement:"), "occurred_at": row["occurred_at"],
                "direction": row["direction"], "name": row["counterparty_name"],
                "bank_name": row["account_name"], "amount": row["amount"], "currency": row["currency"],
                "bank_id": row["account_id"], "bank_kind": row["account_type"],
                "party_id": row["counterparty_id"], "party_type": row["counterparty_type"],
                "kind": row["kind"], "source": movement.get("source"),
                "reference": row["reference"], "order_number": row["order_number"],
                "note": " · ".join(row["notes"]), "receipt_id": None,
            })
    preparation_checkpoint()
    return visible


async def _actor_names(db, owner, rows):
    identities = {row["employee_id"] for row in rows if row["employee_id"] and row["employee_id"] not in SYSTEM_ACTORS}
    users = await db.users.find({"$or": [{"id": owner, "role": "owner"}, {"created_by": owner}],
                                "id": {"$in": sorted(identities)}}, {"_id": 0, "id": 1, "name": 1}).to_list(len(identities) + 1) if identities else []
    names = {user["id"]: user.get("name") for user in users}
    for row in rows:
        if row["employee_id"] in SYSTEM_ACTORS:
            row.update(employee_name="النظام", employee_source="system")
        elif names.get(row["employee_id"]):
            frozen = row.get("_actor_recorded_name")
            row.update(employee_name=frozen or names[row["employee_id"]], employee_source="recorded" if frozen else "current_profile")
        else:
            # A foreign/deleted profile is not resolved through the owner's name.
            row.update(employee_id=None, employee_name=None, employee_source="unavailable")


async def _driver_names(db, owner, rows):
    identities = {row["counterparty_id"] for row in rows if row["counterparty_type"] == "store_driver"
                  and row["counterparty_id"] and row["counterparty_name"] in {None, row["counterparty_id"]}}
    if not identities:
        return
    drivers = await db.store_drivers.find({"user_id": owner, "id": {"$in": sorted(identities)}},
                                         {"_id": 0, "id": 1, "name": 1}).to_list(len(identities) + 1)
    names = {row["id"]: row.get("name") for row in drivers}
    for row in rows:
        if row["counterparty_type"] == "store_driver" and row["counterparty_id"] in identities:
            row["counterparty_name"] = names.get(row["counterparty_id"]) or row["counterparty_name"]


async def account_scope(db, owner, actor):
    if actor.get("role") == "owner" and actor.get("id") == owner:
        return None
    from operational_app_banks import assigned_read_accounts
    assigned = await assigned_read_accounts(db, owner, actor)
    return {("bank", identity) for identity in assigned["bank_ids"]} | {("cash", identity) for identity in assigned["cash_ids"]}


async def financial_control(db, owner):
    marker = await db.mz2_atomic_owners.find_one({"_id": owner}, {"ledger_backend_state": 1}) or {}
    settings = await db.settings.find_one({"user_id": owner}, {"mezan2_financial_cutover": 1}) or {}
    cutover = settings.get("mezan2_financial_cutover") or {}
    return {"ledger_backend_state": marker.get("ledger_backend_state"), "cutover": cutover}


def require_browser_activity_permission(actor, permission):
    """Use explicit accounting page/action grants, never native app grants."""
    from accounting_module_contract import require_accounting_permission
    if actor.get("role") == "store_driver" or permission in (actor.get("denied_permissions") or []):
        fail("accounting_permission_required", "لا تملك الصلاحية المحاسبية المطلوبة", 403)
    require_accounting_permission(actor, permission)


def scoped_currency_totals(rows):
    """Sum the full authorized date range, never pages or account balances."""
    totals = {}
    for row in checked_rows(rows):
        currency = row["currency"]
        direction = row["direction"]
        if not isinstance(currency, str) or not currency or direction not in {"incoming", "outgoing", "noncash"}:
            fail("financial_movements_source_invalid", "تعذر التحقق من عملة الحركة أو اتجاهها", 503)
        values = totals.setdefault(currency, {"currency": currency, "count": 0,
            "incoming": Decimal(0), "outgoing": Decimal(0), "noncash": Decimal(0)})
        values["count"] += 1
        values[direction] += Decimal(_amount(row["amount"]))
    return [{"currency": currency, "count": values["count"],
             **{key: _amount(values[key]) for key in ("incoming", "outgoing", "noncash")},
             "net_cash": _amount(values["incoming"] - values["outgoing"])}
            for currency, values in sorted(totals.items())]


def clear_page_cache():
    """Test/worker teardown only; invalidation normally follows state revision."""
    _PAGE_CACHE.clear()


def _cached_page(key):
    stamp = monotonic()
    for expired in [k for k, value in _PAGE_CACHE.items() if value["expires"] <= stamp]:
        del _PAGE_CACHE[expired]
    value = _PAGE_CACHE.get(key)
    if value is not None:
        _PAGE_CACHE.move_to_end(key)
        return value["result"]
    return None


def _page_size(result):
    preparation_checkpoint()
    size = len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode())
    preparation_checkpoint()
    return size


def _remember_page(key, db, result, *, size=None):
    size = _page_size(result) if size is None else size
    if size > CACHE_BYTES:
        fail("financial_movements_range_too_large", "الفترة كبيرة جدًا؛ اختر فترة أقصر لعرض الحركات كاملة", 422)
    _PAGE_CACHE.pop(key, None)
    while _PAGE_CACHE and (len(_PAGE_CACHE) >= CACHE_ENTRIES
                          or sum(value["bytes"] for value in _PAGE_CACHE.values()) + size > CACHE_BYTES):
        _PAGE_CACHE.popitem(last=False)
    # Keeping the database object alive prevents reuse of its id across tenants
    # or disposable test databases while an entry still exists.
    _PAGE_CACHE[key] = {"db": db, "result": result, "bytes": size, "expires": monotonic() + CACHE_TTL}


async def _state_header(db, owner):
    return await read_view(db, {"_id": owner, "owner_id": owner},
        {"_id": 0, "owner_id": 1, "revision": 1, "status": 1}) or {
            "owner_id": owner, "revision": 0, "status": "draft"}


async def _activity_state(db, owner, header):
    if not header["revision"]:
        return {"owner_id": owner, "status": header["status"], "revision": 0}
    state = await read_view(db, {"_id": owner, "owner_id": owner, "revision": header["revision"]}, ACTIVITY_FIELDS)
    if state is None:
        fail("financial_movements_cursor_changed", "تغيرت الحركات؛ أعد تحميل الصفحة الأولى", 409)
    try:
        return await prepare_in_thread(unpack_financial_snapshot, state, selected={'obligations'})
    except ArchiveError:
        fail('financial_movements_snapshot_invalid', 'تعذر التحقق من لقطة الحركات المحفوظة؛ أعد المحاولة', 503)


def _prepare_rows(state, allowed, lower, upper, account):
    preparation_checkpoint()
    rows, issues = operational_rows(state, allowed)
    if account is not None:
        rows = [row for row in checked_rows(rows) if (row["account_type"], row["account_id"]) == account]
    attach_snapshots(state, rows)
    undated = sum(row["activity_at"] is None for row in checked_rows(rows)
                  if allowed is None or (row["account_type"], row["account_id"]) in allowed)
    rows = [row for row in checked_rows(rows) if row["activity_at"] is not None
            and lower <= _instant(row["activity_at"]) < upper]
    rows = apply_account_scope(rows, allowed)
    rows.sort(key=lambda row: (row["activity_at"], row["id"]), reverse=True)
    preparation_checkpoint()
    return rows, issues, undated


async def _account_options(db, owner, allowed):
    from operational_app_banks import bank_choices
    result = []
    for kind in ("bank", "cash"):
        for row in await bank_choices(db, owner, kind):
            if allowed is None or (kind, row["id"]) in allowed:
                result.append({"account_type": kind, "account_id": row["id"],
                               "account_name": row.get("name") or None, "currency": row.get("currency")})
    return result


async def _build_page(db, *, owner, actor, allowed, control, header, from_date, to_date,
                      lower, upper, page_size, account):
    notes, issues, rows, undated = [], [], [], 0
    financial_source = "unavailable"
    native = control["ledger_backend_state"] == "v2_active" or control["cutover"].get("status") == "active"
    if native or control["ledger_backend_state"] == "transition_blocked":
        notes.append("المصدر المالي الحالي هو المحاسبة؛ عرض حركاته غير متاح في هذه الصفحة حتى اكتمال التحقق من سجله.")
    elif header["status"] in {"active", "frozen"}:
        financial_source = "operational"
        # An empty authorization scope needs no financial history read at all.
        if allowed != set():
            state = await _activity_state(db, owner, header)
            rows, issues, undated = await prepare_in_thread(_prepare_rows, state, allowed, lower, upper, account)
        notes.append("الحركات المؤكدة من السجل التشغيلي، والاستردادات المؤكدة، واعتمادات ذمم الشبكة. الأرصدة الافتتاحية والتقديرات والمراجعات المعلقة ليست حركات تحصيل.")
    else:
        notes.append("السجل التشغيلي غير مفعّل؛ لا توجد حركات معتمدة متاحة من هذا المصدر.")
    await _actor_names(db, owner, rows)
    await _driver_names(db, owner, rows)
    accounts = await _account_options(db, owner, allowed)
    return await prepare_in_thread(_page_data, owner=owner, actor=actor, allowed=allowed, control=control,
        header=header, from_date=from_date, to_date=to_date, page_size=page_size, account=account,
        notes=notes, issues=issues, rows=rows, undated=undated, financial_source=financial_source, accounts=accounts)


def _page_data(*, owner, actor, allowed, control, header, from_date, to_date, page_size, account,
               notes, issues, rows, undated, financial_source, accounts):
    preparation_checkpoint()
    missing_actor = sum(row["employee_source"] == "unavailable" for row in checked_rows(rows))
    missing_balance = sum(row["account_balance_status"] == "unavailable"
                          or row["counterparty_balance_status"] == "unavailable" for row in checked_rows(rows))
    if allowed == set():
        notes.append("لا توجد بنوك أو صناديق مسندة لهذا الموظف. يحدد المالك الحسابات المسموح بعرضها.")
    if undated:
        notes.append("توجد حركات بلا توقيت موثق؛ لم تُنسب إلى يوم تخميني.")
    if missing_actor:
        notes.append("اسم مسجل بعض الحركات غير متاح في سجل الموظفين التابع لهذا المالك.")
    if missing_balance:
        notes.append("غير متاح يعني أن الرصيد بعد الحركة لم يُحفظ بدليل كافٍ؛ لا يُستبدل بالرصيد الحالي أو بالصفر.")
    if any(row["balance_as_of"] for row in checked_rows(rows)):
        notes.append("الرصيد محفوظ عند تسجيل الحركة. تاريخ حدوث الحركة مستقل عن وقت تسجيلها؛ الرصيد الموجب للجهة لنا والسالب علينا.")
    if any(row["counterparty_balance_basis"] == "confirmed_obligations" for row in checked_rows(rows)):
        notes.append("رصيد الجهة هو المستحق المؤكد لنا ناقص المستحق المؤكد علينا بعد التخصيصات المعتمدة. لا يشمل التقديرات أو عمولات المنصات المعلقة غير المثبتة.")
    if any(row["time_basis"] == "occurred" for row in checked_rows(rows)):
        notes.append("بعض الحركات القديمة تظهر بتاريخ الحدث الأصلي لأن وقت تسجيلها غير موثق.")
    if issues and allowed is None:
        notes.append("توجد اعتمادات تحصيل تعذر مطابقتها بأثرها المالي؛ لم تضف إلى الحركات المؤكدة.")
    public_rows = [{key: value for key, value in row.items() if not key.startswith("_")} for row in checked_rows(rows)]
    # Only authorized rows enter counts, totals and the public cursor. Hidden
    # account edits cannot change an employee's cursor or disclose their count.
    totals = scoped_currency_totals(public_rows)
    token = digest({"schema": SNAPSHOT_SCHEMA, "owner": owner, "actor": actor["id"],
                    "allowed": None if allowed is None else sorted(allowed), "account": account,
                    "control": control, "revision": header["revision"] if allowed is None else None,
                    "range": [from_date, to_date], "page_size": page_size, "rows": public_rows})
    preparation_checkpoint()
    return {"from_date": from_date, "to_date": to_date, "timezone": TIMEZONE,
            "financial_source": financial_source, "page_size": page_size,
            "account_type": account[0] if account else None, "account_id": account[1] if account else None,
            "accounts": accounts,
            "total": len(public_rows), "snapshot": token, "captured_at": now(), "_rows": public_rows,
            "totals_by_currency": totals, "totals_basis": "recorded_scoped_movements",
            "totals_complete": financial_source != "unavailable" and not undated and not (issues and allowed is None),
            "coverage": {"complete": financial_source != "unavailable" and not undated
                                     and not missing_actor and not missing_balance and not (issues and allowed is None),
                         "undated_count": undated, "missing_actor_count": missing_actor,
                         "missing_balance_count": missing_balance, "notes": notes}}


async def _shared_page(key, db, **kwargs):
    entry = _BUILDING.get(key)
    while entry is not None and entry['stop'].is_set():
        # A new reader may arrive while the last prior reader joins its worker.
        # Do not start a second history scan until that worker has actually left.
        await wait_for_cleanup(entry['task'])
        if _BUILDING.get(key) is entry:
            _BUILDING.pop(key, None)
        entry = _BUILDING.get(key)
    if entry is None:
        if len(_BUILDING) >= CACHE_ENTRIES:
            fail('financial_movements_read_busy', 'توجد قراءات جارية؛ أعد تحميل الحركات بعد اكتمالها', 503)
        entry = {'waiters': 0, 'stop': Event()}

        async def build():
            with preparation_scope(entry['stop']):
                result = await _build_page(db, **kwargs)
                size = await prepare_in_thread(_page_size, result)
                preparation_checkpoint()
                # A completed prepared page survives a later disconnect; no
                # cache is written for partially read or cancelled preparation.
                _remember_page(key, db, result, size=size)
                return result

        entry['task'] = asyncio.create_task(build())
        _BUILDING[key] = entry
    entry['waiters'] += 1
    try:
        return await asyncio.shield(entry['task'])
    finally:
        entry['waiters'] -= 1
        if entry['waiters'] == 0:
            if not entry['task'].done():
                entry['stop'].set()
                entry['task'].cancel()
            try:
                await join_task(entry['task'])
            except (asyncio.CancelledError, Exception):
                pass  # Propagate the waiter's original result/error after cleanup.
            finally:
                if _BUILDING.get(key) is entry:
                    _BUILDING.pop(key, None)


async def daily_financial_movements(db, *, owner, actor, from_date, to_date,
                                    page=1, page_size=10, snapshot=None,
                                    account_type=None, account_id=None):
    lower, upper = date_range(from_date, to_date)
    if (isinstance(page, bool) or not isinstance(page, int) or page < 1
            or isinstance(page_size, bool) or not isinstance(page_size, int) or page_size != 10):
        fail("financial_movements_page_invalid", "تعرض الصفحة 10 حركات؛ اختر رقم صفحة صحيحًا", 422)
    if page > 1 and not snapshot:
        fail("financial_movements_snapshot_required", "أعد قراءة الصفحة الأولى قبل المتابعة", 422)
    if bool(account_type) != bool(account_id) or (account_type and account_type not in {"bank", "cash"}):
        fail("financial_movements_account_invalid", "اختر بنكًا أو صندوقًا صحيحًا", 422)
    allowed = await account_scope(db, owner, actor)
    account = (account_type, account_id) if account_type else None
    if account is not None and allowed is not None and account not in allowed:
        fail("financial_movements_account_forbidden", "لا توجد صلاحية لعرض هذا الحساب", 403)
    control = await financial_control(db, owner)
    header = await _state_header(db, owner)
    key = (id(db), owner, actor["id"], digest({
        "allowed": None if allowed is None else sorted(allowed), "control": control,
        "revision": header["revision"], "status": header["status"],
        "range": [from_date, to_date], "account": account, "page_size": page_size}))
    # A manual first-page refresh rebuilds once; subsequent page reads reuse that
    # exact revision instead of scanning and projecting the whole history again.
    result = _cached_page(key) if snapshot is not None else None
    if result is None:
        result = await _shared_page(key, db, owner=owner, actor=actor, allowed=allowed,
            control=control, header=header, from_date=from_date, to_date=to_date,
            lower=lower, upper=upper, page_size=page_size, account=account)
    if snapshot is not None and snapshot != result["snapshot"]:
        fail("financial_movements_cursor_changed", "تغيرت الحركات أو الصلاحيات؛ أعد تحميل الصفحة الأولى", 409)
    # Permission and cutover checks always hit the current authority, including
    # on cache hits. A cached row is never an authorization decision.
    if allowed != await account_scope(db, owner, actor):
        fail("financial_movements_scope_changed", "تغيرت صلاحيات الحسابات؛ أعد تحميل الصفحة", 403)
    if control != await financial_control(db, owner):
        fail("financial_movements_cursor_changed", "تغير المصدر المالي؛ أعد تحميل الصفحة الأولى", 409)
    if header != await _state_header(db, owner):
        fail("financial_movements_cursor_changed", "تغيرت الحركات أثناء القراءة؛ أعد تحميل الصفحة الأولى", 409)
    total = result["total"]
    pages = (total + page_size - 1) // page_size
    if page > max(pages, 1):
        fail("financial_movements_page_invalid", "الصفحة المطلوبة غير موجودة؛ أعد تحميل الصفحة الأولى", 422)
    response = {key: value for key, value in result.items() if key != "_rows"}
    response.update(page=page, total_pages=pages, has_previous=page > 1, has_next=page < pages,
                    has_more=page < pages, items=result["_rows"][(page - 1) * page_size:page * page_size])
    return deepcopy(response)
