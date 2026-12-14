"""Exact native approval -> one canonical driver-account settlement, no bank/GL leg."""
from collections import Counter
from copy import deepcopy
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from operational_balance_store import digest
from operational_delivery_evidence import _instant

LINKS = "driver_native_settlement_links"
SOURCE = "store_delivery_operational"
HANDOFF = "pending_mz2_driver_balance_link"


def _amount(value):
    if isinstance(value, bool) or value is None:
        raise ValueError("invalid settlement amount")
    n = Decimal(str(value))
    if not n.is_finite() or n < 0 or n != n.quantize(Decimal(".01")):
        raise ValueError("invalid settlement amount")
    return n


def _time(value):
    return _instant(value.isoformat() if isinstance(value, datetime) else value)


def normalize(row, owner, start, as_of):
    """Only the native writer's complete, driver-approved post-start contract."""
    if not isinstance(row, dict):
        return None
    try:
        if (row.get("user_id") != owner or not all(isinstance(row.get(k), str) and row[k].strip() == row[k]
                and row[k] for k in ("id", "driver_id")) or row.get("status") != "posted"
                or row.get("posting_scope") != "operational_balance" or row.get("financial_source") != SOURCE
                or row.get("accounting_status") != "operational_only"
                or row.get("financial_handoff_status") != HANDOFF or row.get("currency", "SAR") != "SAR"
                or row.get("ledger_txn_group_id") or row.get("accounting_operation_id")
                or row.get("driver_decision") != "approved" or row.get("driver_decision_by") != row["driver_id"]):
            return None
        created, posted, decision = (_instant(row[k]) for k in ("created_at", "posted_at", "driver_decision_at"))
        if not created <= posted == decision or not _time(start) <= posted <= _time(as_of):
            return None
        cash, cod, fee, offset = (_amount(row[k]) for k in
            ("amount", "cod_settled_amount", "delivery_fee_settled_amount", "earning_offset"))
        kind = row.get("settlement_type")
        if not ((kind == "earning_payment" and cash == fee > 0 and cod == offset == 0)
                or (kind == "cod_remittance" and cash == cod > 0 and fee == offset == 0)
                or (kind == "net_settlement" and fee == offset > 0 and cod == cash + offset)):
            return None
        proof = {k: row[k] for k in ("id", "user_id", "driver_id", "settlement_type", "status", "posting_scope",
            "financial_source", "accounting_status", "financial_handoff_status", "driver_decision", "driver_decision_by")}
        proof.update(currency="SAR", created_at=created.isoformat(), posted_at=posted.isoformat(),
                     driver_decision_at=decision.isoformat(), amount=format(cash, ".2f"),
                     cod_settled_amount=format(cod, ".2f"), delivery_fee_settled_amount=format(fee, ".2f"),
                     earning_offset=format(offset, ".2f"))
        return proof
    except (ValueError, KeyError, TypeError, ArithmeticError):
        return None


def pending(row, owner, start, as_of):
    """A complete unposted reservation cannot pay or suppress a delivery fee."""
    if not isinstance(row, dict):
        return False
    try:
        if (row.get("user_id") != owner or not row.get("id") or not row.get("driver_id")
                or row.get("status") != "pending_driver_confirmation"
                or row.get("posting_scope") != "operational_balance" or row.get("financial_source") != SOURCE
                or row.get("accounting_status") != "operational_only" or row.get("financial_handoff_status") != HANDOFF
                or row.get("currency", "SAR") != "SAR" or any(row.get(k) for k in
                    ("posted_at", "rejected_at", "driver_decision", "driver_decision_at", "driver_decision_by",
                     "ledger_txn_group_id", "accounting_operation_id"))
                or not _time(start) <= _instant(row["created_at"]) <= _time(as_of)):
            return False
        cash, cod, fee, offset = (_amount(row[k]) for k in
            ("amount", "cod_settled_amount", "delivery_fee_settled_amount", "earning_offset"))
        kind = row.get("settlement_type")
        return ((kind == "earning_payment" and cash == fee > 0 and cod == offset == 0)
                or (kind == "cod_remittance" and cash == cod > 0 and fee == offset == 0)
                or (kind == "net_settlement" and fee == offset > 0 and cod == cash + offset))
    except (ValueError, KeyError, TypeError, ArithmeticError):
        return False


def before_start(row, owner, start, as_of):
    """Complete pre-opening history belongs to the approved opening, not a new cash leg."""
    proof = normalize(row, owner, row.get("created_at") if isinstance(row, dict) else None, as_of)
    return proof is not None and _instant(proof["posted_at"]) < _time(start)


def movements(proof):
    prefix = "driver-native-settlement:" + digest([proof["user_id"], proof["id"]])
    result = []
    for suffix, direction, kind, value in (
            ("cod", "incoming", "collection", proof["cod_settled_amount"]),
            ("fee", "outgoing", "payment", proof["delivery_fee_settled_amount"])):
        if _amount(value) == 0:
            continue
        identity = prefix + ":" + suffix
        result.append({"id": identity, "request_id": identity, "party_type": "store_driver",
            "party_id": proof["driver_id"], "name": proof["driver_id"], "currency": "SAR", "amount": value,
            "kind": kind, "direction": direction, "settlement_scope": "account", "allocations": [],
            "actual_fee_amount": "0.00", "source": SOURCE, "actor_id": "operational_worker",
            "occurred_at": proof["posted_at"],
            "business_date": _instant(proof["posted_at"]).astimezone(ZoneInfo("Asia/Riyadh")).date().isoformat(),
            "native_driver_settlement_id": proof["id"], "native_settlement_type": proof["settlement_type"],
            "native_settlement_seal": digest(proof), "native_cash_amount": proof["amount"],
            "automatic_driver_settlement": True,
            "accounting_status": "operational_only"})
    return result


def admissible(state, proof, *, saved=False):
    """No amount/reference/date matching; identity and exact immutable legs only."""
    if state.get("owner_id") != proof["user_id"]:
        return False
    links = state.get(LINKS, {})
    if not isinstance(links, dict):
        return False
    legs = movements(proof)
    ids = {m["id"] for m in legs}
    recorded = [m for m in state.get("movements", []) if m.get("id") in ids
                or m.get("native_driver_settlement_id") == proof["id"]]
    if proof["id"] not in links:
        return not saved and not recorded
    return (links[proof["id"]] == proof and len(recorded) == len(legs)
            and all(sum(m == leg for m in recorded) == 1 for leg in legs))


def candidates(data, owner, state, start, as_of):
    rows = data["store_delivery_driver_settlements"]
    ids = Counter(r.get("id") for r in rows)
    return [proof for row in rows if row.get("id") and ids[row["id"]] == 1
            if (proof := normalize(row, owner, start, as_of)) is not None and admissible(state, proof)]


def apply(state, records, start, as_of, issue):
    seen = Counter(row.get("id") for row in records)
    for row in records:
        proof = normalize(row, state["owner_id"], start, as_of)
        if proof is None or seen[row.get("id")] != 1 or not admissible(state, proof):
            issue("operational_driver_settlement_conflict", row.get("id", "unknown"),
                  party_type="store_driver", party_id=row.get("driver_id"), component="driver_account")
            continue
        if proof["id"] in state.get(LINKS, {}):
            continue
        state["movements"].extend(movements(proof))
        state.setdefault(LINKS, {})[proof["id"]] = deepcopy(proof)
        state["engine"].setdefault("audit", []).append({"id": digest(["native-driver-settlement", proof]),
            "action": "native_driver_settlement_recognized", "source_id": proof["id"],
            "actor_id": "operational_worker", "source": SOURCE, "at": proof["posted_at"]})
