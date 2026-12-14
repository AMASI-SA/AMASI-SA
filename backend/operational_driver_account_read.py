"""Read the same saved driver account used by operational balances and statements.

This reader has no posting, refresh, audit-history or bank-detail capability.
Native delivery counters and pending driver confirmations remain separate.
"""
import asyncio
from decimal import Decimal

from pymongo import timeout

from operational_balance_archive import ArchiveError, SNAPSHOT, unpack_financial_snapshot
from operational_balance_store import STATES, fail
from operational_financial_activity_runtime import prepare_in_thread
from operational_state_pages import format_projection, hydrate_view, storage_fields
from operational_driver_settlement_bridge import LINKS, admissible, normalize
from operational_delivery_evidence import _instant

ROOTS = ("openings", "movements", "driver_payment_review_facts", "engine.obligations", "engine.delivery_register", LINKS)
PROJECTION = {"_id": 1, "owner_id": 1, "revision": 1, "status": 1, "started_at": 1,
              "engine.as_of": 1, SNAPSHOT: 1, **dict.fromkeys(ROOTS, 1)}
MAX_BYTES = 64 * 1024 * 1024
MAX_LEAVES = 512
ZERO = Decimal(0)


def _money(value):
    n = Decimal(str(value))
    if not n.is_finite() or n < 0 or n != n.quantize(Decimal(".01")):
        raise ValueError("invalid driver account amount")
    return n


def _cash_totals(movements):
    """Count a canonical cash leg once, including allocated cash and reversals."""
    result, originals = {}, {}
    for row in movements:
        if not isinstance(row, dict):
            raise ValueError("invalid driver movement")
        if row.get("party_type") != "store_driver" or row.get("currency") != "SAR":
            continue
        if not row.get("id") or row["id"] in originals:
            raise ValueError("ambiguous driver movement identity")
        originals[row["id"]] = row
    reversed_ids = set()
    for row in originals.values():
        driver = row["party_id"]
        paid, remitted = result.setdefault(driver, [ZERO, ZERO])
        kind, direction, sign = row["kind"], row["direction"], 1
        original_id = row.get("reverse_of")
        if original_id:
            original = originals.get(original_id)
            if (not original or original_id in reversed_ids or original.get("reverse_of")
                    or any(original.get(k) != row.get(k) for k in ("party_id", "currency", "amount"))
                    or original.get("direction") == direction):
                raise ValueError("invalid driver movement reversal")
            reversed_ids.add(original_id)
            kind, direction, sign = original["kind"], original["direction"], -1
        value = _money(row["amount"]) * sign
        if kind in {"payment", "settlement"} and direction == "outgoing":
            paid += value
        elif kind in {"collection", "settlement"} and direction == "incoming":
            remitted += value
        elif kind == "refund":
            if direction == "incoming":
                paid -= value
            else:
                remitted -= value
        result[driver] = [paid, remitted]
    return result


def project_accounts(state):
    from operational_balance_service import report
    from operational_party_projection_state import party_projection_state

    # Use the canonical projection, including its opening, advances,
    # corrections and sealed noncash responsibilities. Never reimplement netting.
    links = state.get(LINKS, {})
    if not isinstance(links, dict) or any(proof != normalize(proof, state["owner_id"], state["started_at"], state["engine"]["as_of"])
            or not admissible(state, proof, saved=True) for proof in links.values()):
        raise ValueError("invalid canonical native settlement link")
    computed = report(party_projection_state(state, "store_driver", None))
    cash = _cash_totals(state["movements"])
    claims = {}
    for row in computed["obligations"]:
        if (row.get("party_type") != "store_driver" or row.get("currency") != "SAR"
                or row.get("derived_credit") or row.get("superseded")):
            continue
        fee, cod = claims.setdefault(row["party_id"], [ZERO, ZERO])
        if row.get("kind") == "shipping" and row.get("direction") == "payable":
            fee += _money(row["confirmed"])
        elif row.get("kind") == "cod" and row.get("direction") == "receivable":
            cod += _money(row["confirmed"])
        claims[row["party_id"]] = [fee, cod]
    from operational_delivery_register import POLICY, PREFIX
    register = state.get("engine", {}).get("delivery_register", {})
    deliveries = {}
    if POLICY in register:
        for key, row in register.items():
            if key.startswith(PREFIX) and row.get("party_type") == "store_driver" and row.get("party_id"):
                deliveries.setdefault(str(row["party_id"]), set()).add(row["order_id"])
    drivers = {}
    for party in computed["parties"]:
        if party["party_type"] != "store_driver" or party["currency"] != "SAR":
            continue
        driver = party["party_id"]
        fee, cod = claims.get(driver, [ZERO, ZERO])
        paid, remitted = cash.get(driver, [ZERO, ZERO])
        receivable, payable = (_money(party[k]) for k in ("outstanding_receivable", "outstanding_payable"))
        drivers[driver] = {k: float(v) for k, v in {
            "delivery_earnings_total": fee, "delivery_earnings_paid": paid,
            "delivery_earnings_due": max(fee - paid, ZERO), "cod_cash_collected": cod,
            "cod_cash_remitted": remitted, "cod_cash_custody": max(cod - remitted, ZERO),
            "net_due_from_driver": max(receivable - payable, ZERO),
            "net_due_to_driver": max(payable - receivable, ZERO),
            "account_receivable": receivable, "account_payable": payable,
            "pending_noncash_responsibility": _money(party.get("pending_noncash_receivable", "0")),
        }.items()}
        drivers[driver].update(balance_source="operational_balances_canonical",
            operational_revision=state["revision"], operational_as_of=state["engine"]["as_of"],
            operational_started_at=state["started_at"])
        if POLICY in register:
            drivers[driver]["operational_delivered_count"] = len(deliveries.get(driver, ()))
    return {"active": True, "drivers": drivers, "revision": state["revision"], "as_of": state["engine"]["as_of"],
            "started_at": state["started_at"], "settlement_links": links,
            "delivery_counts": {driver: len(orders) for driver, orders in deliveries.items()}}


async def read_accounts(db, owner):
    """One owner/revision; hydrate only financial inputs, never full histories."""
    try:
        async with asyncio.timeout(20):
            with timeout(15):
                raw = await db[STATES].find_one({"_id": owner, "owner_id": owner}, format_projection(PROJECTION))
                if raw is None:
                    return {"active": False}
                if raw.get("_id") != owner or raw.get("owner_id") != owner:
                    raise ArchiveError("driver account owner mismatch")
                fields = storage_fields(owner, raw)
                selected = [ref for path, ref in fields.items() if path in ROOTS]
                if sum(r["size"] for r in selected) > MAX_BYTES or sum(r["leaves"] for r in selected) > MAX_LEAVES:
                    raise ArchiveError("driver account read capacity")
                state = await hydrate_view(db, owner, raw, projection=PROJECTION)
                if SNAPSHOT in state:
                    state = await prepare_in_thread(lambda: unpack_financial_snapshot(state, selected={"obligations", "delivery_register"}))
                if state.get("status") not in {"active", "frozen"}:
                    if state.get("started_at"):
                        raise ArchiveError("driver account status unavailable")
                    return {"active": False}
                if (type(state.get("revision")) is not int or state["revision"] < 1
                        or not state.get("engine", {}).get("as_of") or not state.get("started_at")
                        or not isinstance(state.get("openings"), dict) or not isinstance(state.get("movements"), list)
                        or not isinstance(state.get("engine", {}).get("obligations"), dict)):
                    raise ArchiveError("driver account snapshot unavailable")
                if _instant(state["started_at"]) > _instant(state["engine"]["as_of"]):
                    raise ArchiveError("driver account snapshot chronology")
                result = await prepare_in_thread(project_accounts, state)
                current = await db[STATES].find_one({"_id": owner, "owner_id": owner}, {"revision": 1})
                if current is None or current.get("revision") != state["revision"]:
                    fail("operational_concurrent_change", "تغيرت الأرصدة؛ أعد قراءة الحساب", 409)
                return result
    except (ArchiveError, ValueError, ArithmeticError, KeyError, TypeError, TimeoutError):
        fail("operational_driver_account_unavailable", "تعذر التحقق من حساب الموصل التشغيلي؛ أعد قراءة الأرصدة", 503)
