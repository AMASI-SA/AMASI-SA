"""Reserved noncash collection responsibility from proved post-opening deliveries.

A submitted bank/POS receipt is a driver's financial responsibility, not
physical cash. Only an exact accountant approval with its destination effect
can release it. The caller authenticates either a durable delivery event or
the ordinary source reconciliation, and commits through the owner transaction.
Pre-opening settled/carry-forward history is never replayed.
"""
from copy import deepcopy
from decimal import Decimal
from zoneinfo import ZoneInfo
from fastapi import HTTPException

from operational_balance_store import digest, fail
from operational_balance_sources import instant

KIND = "driver_review_responsibility"
PREFIX = "driver-review-responsibility:"
SCHEMA = "operational_driver_review_responsibility_v1"
ERROR = "operational_driver_responsibility_conflict"
METHODS = frozenset({"bank_transfer", "card_terminal"})


def require(ok):
    if not ok:
        fail(ERROR, "تعذر مطابقة عهدة التحصيل غير النقدي مع اعتماد الإيصال", 409)


def identity(value):
    require(isinstance(value, str) and value and value.strip() == value
            and len(value) <= 256 and ":" not in value)
    return value


def money(value):
    try:
        if value is None or isinstance(value, bool):
            raise ValueError()
        n = Decimal(str(value))
        if not n.is_finite() or not 0 <= n <= Decimal("999999999999.99") or n != n.quantize(Decimal(".01")):
            raise ValueError()
        return format(n, ".2f")
    except (ValueError, TypeError, ArithmeticError):
        fail(ERROR, "مبلغ عهدة التحصيل غير النقدي غير مطابق", 409)


def source_for(state, delivery, review, collection, event_id):
    owner = identity(state["owner_id"])
    aid, oid, driver = (identity(delivery[k]) for k in ("assignment_id", "order_id", "party_id"))
    number = identity(str(delivery["order_number"]))
    method, value = collection.get("payment_method"), money(collection["amount"])
    at = instant(delivery["delivered_at"])
    require(state["status"] == "active" and delivery.get("schema") == "operational_delivery_event_v1"
            and delivery.get("party_type") == "store_driver" and delivery.get("currency") == "SAR"
            and method in METHODS and Decimal(value) > 0
            and money(collection.get("cod_custody_amount")) == "0.00"
            and collection.get("amount_source") == "unified_orders.remaining_amount"
            and instant(state["started_at"]) <= instant(delivery["order_created_at"]) <= at
            and instant(collection["collected_at"]) == at
            and review.get("payment_method") == method and money(review.get("amount")) == value)
    for row in (review, collection):
        require(row.get("user_id") == owner and row.get("assignment_id") == aid
                and str(row.get("order_id")) == oid and str(row.get("order_number")) == number
                and row.get("driver_id") == driver and row.get("currency", "SAR") == "SAR")
    return {"schema": SCHEMA, "owner_id": owner, "assignment_id": aid,
            "order_id": oid, "order_number": number, "driver_id": driver,
            "collection_id": identity(collection["id"]), "review_id": identity(review["id"]),
            "delivery_event_id": identity(event_id), "payment_method": method, "amount": value,
            "currency": "SAR", "delivered_at": at.isoformat()}


def seal(row):
    # Refresh regenerates the catalogue label independently of the immutable
    # driver ID and financial source. It cannot invalidate their saved proof.
    return digest({k: v for k, v in row.items() if k not in {"responsibility_seal", "name"}})


def checked(row, owner):
    require(isinstance(row, dict))
    # Existing full-row seals remain valid as recorded. Original name-less
    # seals also survive a later display-name refresh, without rewriting them.
    require(row.get("responsibility_seal") == seal(row)
            or row.get("responsibility_seal") == digest({k: v for k, v in row.items()
                                                        if k != "responsibility_seal"}))
    s = row["responsibility_source"]
    require(isinstance(s, dict) and s.get("schema") == SCHEMA and s.get("owner_id") == owner
            and row.get("kind") == KIND and row.get("id") == PREFIX + identity(s["assignment_id"])
            and row.get("party_type") == "store_driver" and row.get("party_id") == identity(s["driver_id"])
            and row.get("currency") == s.get("currency") == "SAR" and row.get("direction") == "receivable"
            and row.get("expected") == "0.00" and row.get("allocation_mode") == "accountant_review_only"
            and row.get("order_id") == identity(s["order_id"]) and row.get("order_number") == identity(s["order_number"])
            and s.get("payment_method") in METHODS and Decimal(money(s["amount"])) > 0
            and row.get("original_amount") == money(s["amount"])
            and row.get("business_date") == instant(s["delivered_at"]).astimezone(ZoneInfo("Asia/Riyadh")).date().isoformat()
            and not row.get("superseded") and not row.get("derived_credit"))
    for field in ("collection_id", "review_id", "delivery_event_id"):
        identity(s[field])
    release = row.get("responsibility_release")
    if release is None:
        require(row.get("confirmed") == s["amount"] and row.get("responsibility_status") == "pending")
    else:
        require(isinstance(release, dict) and row.get("responsibility_status") == "released"
                and row.get("confirmed") == "0.00" and release.get("amount") == s["amount"]
                and release.get("source_seal") == digest(s) and identity(release["review_event_id"])
                and instant(release["approved_at"]) >= instant(s["delivered_at"]))
    return s


def no_allocations(state, key):
    require(not any(a.get("obligation_id") == key for m in state.get("movements", [])
                    for a in m.get("allocations", [])))


def register_pending(state, delivery, review, collection, *, event_id, cutoff, as_of):
    s = source_for(state, delivery, review, collection, event_id)
    require(instant(state["started_at"]) <= instant(cutoff) <= instant(s["delivered_at"]) <= instant(as_of))
    key = PREFIX + s["assignment_id"]
    rows = state.setdefault("engine", {}).setdefault("obligations", {})
    no_allocations(state, key)
    if key in rows:
        require(checked(rows[key], state["owner_id"]) == s)
        return key, "already_recorded"
    require(review.get("status") in {"pending", "rejected"} and collection.get("payment_confirmed") is not True)
    oid, number = s["order_id"], s["order_number"]
    require(money((rows.get("cod:" + oid) or {}).get("confirmed", "0")) == "0.00"
            and not any(f.get("order_id") == oid for f in state.get("driver_payment_review_facts", {}).values())
            and not any(f.get("status") == "confirmed" and
                        (str(f.get("order_id")) == oid or str(f.get("order_number")) == number)
                        for f in state.get("customer_collections", []))
            and not any(m.get("direction") == "incoming" and
                        (str(m.get("order_id")) == oid or str(m.get("order_number")) == number)
                        for m in state.get("movements", []))
            and not any(r.get("kind") == KIND and r.get("order_id") == oid for r in rows.values()))
    row = {"id": key, "kind": KIND, "party_type": "store_driver", "party_id": s["driver_id"],
           "direction": "receivable", "currency": "SAR", "expected": "0.00", "confirmed": s["amount"],
           "original_amount": s["amount"], "order_id": oid, "order_number": number,
           "business_date": instant(s["delivered_at"]).astimezone(ZoneInfo("Asia/Riyadh")).date().isoformat(),
           "allocation_mode": "accountant_review_only", "responsibility_status": "pending",
           "responsibility_source": s}
    row["responsibility_seal"] = seal(row)
    rows[key] = row
    return key, "recorded"


def pending_for_review(state, delivery, review, collection):
    key = PREFIX + str(delivery.get("assignment_id"))
    row = state.get("engine", {}).get("obligations", {}).get(key)
    if row is None:
        return None
    s = checked(row, state["owner_id"])
    require(s == source_for(state, delivery, review, collection, s["delivery_event_id"])
            and row["responsibility_status"] == "pending")
    no_allocations(state, key)
    return key


def matches_approval(s, fact):
    source_fact = fact
    if fact.get('approval_policy') == 'operational_driver_payment_correction_v1':
        source_fact = {**fact, 'payment_method': fact.get('original_payment_method'), 'amount': fact.get('original_amount')}
    return (all(source_fact.get(k) == s[k] for k in ("assignment_id", "order_id", "order_number", "driver_id",
                                               "review_id", "payment_method", "amount", "currency"))
            and fact.get("source_collection_id") == s["collection_id"]
            and instant(fact["delivered_at"]) == instant(s["delivered_at"])
            and instant(fact["approved_at"]) >= instant(s["delivered_at"]))


def release_for_approval(state, key, fact):
    """Only inside the existing destination-credit transaction."""
    if key is None:
        return
    row = state["engine"]["obligations"][key]
    s = checked(row, state["owner_id"])
    require(row["responsibility_status"] == "pending" and matches_approval(s, fact))
    no_allocations(state, key)
    fact.update(responsibility_id=key, responsibility_source_seal=digest(s))
    updated = deepcopy(row)
    updated.update(confirmed="0.00", responsibility_status="released",
        responsibility_release={"review_event_id": fact["id"], "amount": s["amount"],
                                "approved_at": fact["approved_at"], "source_seal": digest(s)})
    updated["responsibility_seal"] = seal(updated)
    state["engine"]["obligations"][key] = updated


def approval_release_valid(state, fact):
    if fact.get('approval_policy') == 'employee_manual_receipt_approval_v1':
        from operational_manual_receipt_review import release_valid
        return release_valid(state, fact)
    key = fact.get("responsibility_id")
    if key is None:
        return PREFIX + str(fact.get("assignment_id")) not in state.get("engine", {}).get("obligations", {})
    try:
        row = state["engine"]["obligations"][key]
        s = checked(row, state["owner_id"])
        release = row["responsibility_release"]
        no_allocations(state, key)
        return (key == PREFIX + s["assignment_id"] and matches_approval(s, fact)
                and fact.get("responsibility_source_seal") == digest(s)
                and release["review_event_id"] == fact["id"]
                and release["approved_at"] == fact["approved_at"])
    except (HTTPException, ValueError, KeyError, TypeError, ArithmeticError):
        return False


def report_rows(state, rows, allocated):
    """Project after ordinary cash settlement; reserved receipts cannot net."""
    from operational_driver_review_report import validated_review_facts
    if not rows:
        return [], []
    approved_ids = {f["id"] for f in validated_review_facts(state)[0]}
    projected, issues = [], []
    for row in rows:
        if row.get('manual_review_release'):
            release = row['manual_review_release']
            fact = (state.get('driver_payment_review_facts') or {}).get(release.get('event_id')) or {}
            if release.get('event_id') in approved_ids and approval_release_valid(state, fact):
                outstanding = max(Decimal(row['confirmed']) - allocated.get(row['id'], Decimal(0)), Decimal(0))
                projected.append({**row, 'settled': format(allocated.get(row['id'], Decimal(0)), '.2f'),
                    'outstanding': format(outstanding, '.2f'), 'available_to_pay': '0.00',
                    'pending_confirmation': outstanding > 0, 'incomplete': False, 'read_only': True})
                continue
        try:
            s = checked(row, state["owner_id"])
            require(not allocated.get(row["id"], Decimal(0)))
            release = row.get("responsibility_release")
            incomplete = release is not None and release["review_event_id"] not in approved_ids
            value = s["amount"] if incomplete else row["confirmed"]
            projected.append({**row, "confirmed": value, "settled": "0.00", "outstanding": value,
                "available_to_pay": "0.00", "pending_confirmation": release is None or incomplete,
                "incomplete": incomplete, "read_only": True})
            if not incomplete:
                continue
        except (HTTPException, ValueError, KeyError, TypeError, ArithmeticError):
            pass
        issues.append({"code": ERROR, "source_id": row.get("id"), "party_type": "store_driver",
            "party_id": row.get("party_id"), "currency": "SAR",
            "message": "عهدة تحصيل غير نقدي تحتاج مطابقة الإيصال؛ لا تُسوّى كسداد نقدي."})
    return projected, issues
