"""Independent exact native-batch corroboration for a first partial capture.

This is a read-only, internal source check, not a source acquisition worker.
Require complete, sealed authenticated Salla transaction batches and the
current canonical order. A cumulative paid total alone is insufficient.
"""
from decimal import Decimal

from operational_payment_direct_provider import InitialCaptureHold, _cash, _instant
from operational_provider_capture_batches import FIELD, PENDING_FIELD, expand_batches
from operational_provider_transaction_evidence import COLLECTION, VERSION, normalize_transaction_payment
from salla_payment_collection import provider_order_page_current

REASON = "partial_native_transaction_proof_required"


def require(condition):
    if not condition:
        raise InitialCaptureHold(REASON)


def validate_native_partial(source, rows, *, owner, order_id, order_number, normalized, as_of):
    try:
        raw = (source.get("raw_by_source") or {}).get("salla_direct")
        require(isinstance(raw, dict) and not source.get(PENDING_FIELD)
                and provider_order_page_current(source, raw, owner=owner,
                    order_number=order_number, provider_order_id=order_id))
        require(isinstance(rows, list) and 0 < len(rows) <= 16
                and all(isinstance(row, dict) and FIELD in row
                        and row.get("user_id") == owner
                        and row.get("source") == "salla_transactions"
                        and row.get("order_number") == order_number
                        and row.get("provider_order_id") == order_id for row in rows))
        captures = normalized["captures"]
        require(len(captures) == 1)
        capture = captures[0]
        gross, paid = _cash(normalized["gross"]), _cash(capture["amount"])
        require(0 < paid < gross and normalized["currency"] == "SAR")
        expanded = expand_batches(rows, max_rows=300)
        require(bool(expanded))
        transactions = set()
        for row in expanded:
            items = row.get("native_transaction_evidence")
            require(isinstance(items, list) and len(items) == 1)
            ev = items[0]
            require(isinstance(ev, dict) and ev.get("schema") == VERSION
                    and ev.get("provider_order_id") == order_id and not ev.get("unbound_order")
                    and ev.get("provider") == normalized["provider"]
                    and ev.get("currency") == "SAR" and ev.get("status") in {"paid", "captured"}
                    and ev.get("reference") == capture["id"]
                    and _cash(ev.get("amount")) == paid
                    and _instant(ev.get("paid_at")) == _instant(capture["captured_at"])
                    and ev.get("transaction_id") == row.get("transaction_id")
                    and bool(ev.get("transaction_id")))
            transactions.add(ev["transaction_id"])
        require(len(transactions) == 1)
        total = (raw.get("amounts") or {}).get("total", raw.get("total"))
        actual, issues = normalize_transaction_payment(
            raw, "SAR", total, normalized["order_created_at"], as_of,
            owner=owner, order_number=order_number, provider_order_id=order_id, rows=rows)
        require(not issues and isinstance(actual, dict)
                and actual.get("provider") == normalized["provider"]
                and _cash(actual["gross"]) == gross
                and not actual.get("refunds") and not actual.get("cancellations")
                and actual.get("cancelled") in (None, "0", "0.00")
                and len(actual.get("captures", [])) == 1)
        current = actual["captures"][0]
        require(current["id"] == capture["id"] and _cash(current["amount"]) == paid
                and _instant(current["captured_at"]) == _instant(capture["captured_at"])
                and all(actual.get(key) == normalized.get(key) for key in ("plan_id", "payment_method")))
        # Bind the creation timestamp to the actual canonical order as well.
        created = raw.get("date") or raw.get("created_at") or raw.get("order_date")
        from operational_balance_sources import instant
        require(instant(created) == _instant(normalized["order_created_at"]))
        return True
    except (ValueError, TypeError, KeyError, ArithmeticError, AttributeError, OverflowError):
        raise InitialCaptureHold(REASON) from None


async def require_native_partial_proof(db, owner, order_id, order_number, normalized, *, as_of):
    from operational_completed_shipping_sources import _values
    query = {"user_id": owner, "raw_by_source.salla_direct.id": {"$in": _values(order_id)},
             "order_number": {"$in": _values(order_number)}}
    sources = await db["unified_orders"].find(query, {"_id": 0}).limit(2).to_list(2)
    require(len(sources) == 1)
    rows = await db[COLLECTION].find({"user_id": owner, "source": "salla_transactions",
        "order_number": order_number, "provider_order_id": order_id}, {"_id": 0}).limit(17).to_list(17)
    return validate_native_partial(sources[0], rows, owner=owner, order_id=order_id,
                                   order_number=order_number, normalized=normalized, as_of=as_of)
