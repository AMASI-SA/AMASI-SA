"""Prospective direct driver cash posting, internal event transaction only.

A sealed local delivery source is a durable fact, independent of financial
posting. This writer never changes delivery status, driver responsibility,
bank/POS approvals or native accounting. The separately enabled durable inbox
passes a claim token; only the new event is eligible for this writer.
"""
from copy import deepcopy
from decimal import Decimal
import os

from fastapi import HTTPException
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern
from pymongo import ReadPreference

from operational_balance_archive import ArchiveError, CapacityError, prepare, stage_pages
from operational_balance_engine import reconcile, fingerprint
from operational_balance_sources import instant, _old_delivery_cod, _attach_delivery_sources
from operational_balance_store import STATES, MAX_STATE_BYTES, fail, initial, logical_state, now
from operational_completed_shipping_sources import _read, _values
from operational_delivery_evidence import resolve_delivery_event
from operational_financial_activity_runtime import prepare_in_thread
from operational_shipping_fee_review import DriverEarnings, amount, independent_driver_cash
from operational_supplier_invoice_preview import SnapshotReads

from store_delivery_cash_post_inbox import FLAG, CUTOFF, EVENTS, JOB, claim_filter
MARKER = "operational_cash_posting"


class Hold(ValueError):
    pass


def require(condition, code):
    if not condition:
        raise Hold(code)


def identity(value):
    require(isinstance(value, str) and value and value.strip() == value
            and ":" not in value and len(value) <= 256, "driver_direct_identity_invalid")
    return value


def _keys(oid):
    root = "shipping:" + oid
    return ({root, root + ":base_shipping", "shipping_fee:" + oid,
             "shipping_components:" + oid, "delivery_event:" + oid,
             "native_driver_earning:" + oid, "cod_collection:" + oid},
            {root, root + ":base_shipping", "cod:" + oid})


def project_cash(state, event, order, data, *, cutoff, as_of):
    """Use the established delivery rules and reducer on a ONE-order slice.

    Only exact driver fee, cash custody facts/obligations and their audit rows
    can leave the slice. The original aggregate's global clocks, projections,
    bank movements, prior issues, openings and unrelated facts stay unchanged.
    """
    from operational_courier_tariffs import with_tariffs
    from operational_payment_evidence import normalize_payment
    from store_delivery_cash_evidence import validate_evidence

    owner = identity(state["owner_id"])
    aid, oid, driver = (identity(event[k]) for k in ("assignment_id", "order_id", "driver_id"))
    at, end, start = instant(event["occurred_at"]), instant(as_of), instant(state["started_at"])
    require(state["status"] == "active" and start <= instant(cutoff) <= at <= end,
            "driver_direct_outside_prospective_period")
    require(event.get("user_id") == owner and event.get("event_type") == "store_delivery_delivered"
            and event.get("payment_method") == "cash",
            "driver_direct_event_invalid")
    raw = (order.get("raw_by_source") or {}).get("salla_direct") or {}
    num = identity(str(raw.get("reference_id") or raw.get("order_number") or ""))
    created = instant(raw.get("date") or raw.get("created_at") or raw.get("order_date"))
    require(order.get("user_id") == owner and str(raw.get("id")) == oid
            and str(order.get("order_number")) == num and start <= created <= at,
            "driver_direct_order_conflict")
    require(not (order.get("g47_salla_snapshot") or {}).get("cancelled"),
            "driver_direct_cancelled_order")
    assignments = data["store_delivery_assignments"]
    matches = [a for a in assignments if a.get("id") == aid]
    collections = data["store_delivery_collections"]
    earnings = data["store_delivery_driver_earnings"]
    require(len(matches) == len(collections) == len(earnings) == 1,
            "driver_direct_ambiguous_sources")
    assignment, collection, earning = matches[0], collections[0], earnings[0]
    for row in (assignment, collection, earning):
        require(row.get("user_id") == owner and row.get("driver_id") == driver
                and str(row.get("order_id")) == oid and str(row.get("order_number")) == num
                and row.get("financial_source") == "store_delivery_operational"
                and row.get("accounting_status") == "operational_only"
                and row.get("financial_handoff_status") == "pending_mz2_driver_balance_link"
                and not row.get("ledger_txn_group_id") and not row.get("accounting_operation_id"),
                "driver_direct_source_identity_conflict")
    require(collection.get("assignment_id") == earning.get("assignment_id") == aid
            and collection.get("id") == event.get("physical_cash_evidence_id")
            and assignment.get("status") == "delivered" and assignment.get("active") is True
            and assignment.get("collection_method") == collection.get("payment_method") == "cash"
            and instant(assignment["delivered_at"]) == instant(collection["collected_at"])
                == instant(earning["earned_at"]) == at,
            "driver_direct_delivery_conflict")
    cash, fee = amount(collection["amount"]), amount(earning["amount"])
    require(cash > 0 and fee > 0 and cash == amount(collection["cod_custody_amount"])
            == amount(event["collection_amount"]) == amount(assignment["collection_amount"])
            and fee == amount(event["earning_amount"]) == amount(assignment["delivery_fee_snapshot"]),
            "driver_direct_amount_conflict")
    evidence = validate_evidence(collection, owner, driver)
    require(evidence and instant(evidence["confirmed_at"]) == at
            and Decimal(evidence["variance"]) == 0
            and amount(evidence["physical_cash_amount"]) == cash,
            "driver_direct_physical_cash_review_required")
    payment = raw.get("payment") or {}
    methods = {str(v).strip().lower() for v in (raw.get("payment_method"), payment.get("method"))
               if v is not None}
    require(methods and methods <= {"cod", "cash_on_delivery", "cashondelivery",
            "cash on delivery", "الدفع عند الاستلام", "دفع عند الاستلام", "دفع عند الإستلام"},
            "driver_direct_non_cash_source")
    total, cod = _old_delivery_cod(raw)
    normalized, issues = normalize_payment(raw, "SAR", total, created, end)
    require(normalized is None and not issues and amount(cod["outstanding"]) == cash,
            "driver_direct_payment_evidence_conflict")
    setup_rows = data["mz2_shipping_setup_v2"]
    require(len(setup_rows) <= 1, "driver_direct_setup_ambiguous")
    setup, conflicts = with_tariffs(setup_rows[0] if setup_rows else {}, owner, state)
    require(driver not in conflicts, "driver_direct_tariff_conflict")
    delivery = resolve_delivery_event(raw, source=order, owner=owner, assignments=assignments,
        setup=setup, started_at=state["started_at"], as_of=as_of)
    require(delivery and delivery.get("schema") == "operational_delivery_event_v1"
            and delivery.get("assignment_id") == aid and delivery.get("party_id") == driver
            and delivery.get("party_type") == "store_driver" and delivery.get("currency") == "SAR"
            and instant(delivery["delivered_at"]) == at, "driver_direct_delivery_proof_invalid")
    fkeys, okeys = _keys(oid)
    engine = state.get("engine") or {}
    facts, obligations = engine.get("facts", {}), engine.get("obligations", {})
    existing = [key for key in facts if key in fkeys or key.startswith("shipping:" + oid + ":")
                or key in {"native_driver_earned:" + oid, "completed_shipping:" + oid,
                           "prepaid_shipping:" + oid, "cod_customer_confirmation:" + oid}]
    # Never overwrite a partially projected or settled financial history.
    # Exact replay of this writer is handled by its persisted source marker.
    require(not existing, "driver_direct_existing_fact_review_required")
    for key, row in obligations.items():
        if key in okeys or key.startswith("shipping:" + oid + ":"):
            require(key in okeys and row.get("party_id") == driver
                    and row.get("party_type") == "store_driver" and row.get("currency") == "SAR"
                    and row.get("kind") == ("cod" if key == "cod:" + oid else "shipping")
                    and row.get("direction") == ("receivable" if key == "cod:" + oid else "payable")
                    and amount(row.get("confirmed")) == 0,
                    "driver_direct_existing_obligation_review_required")
    for movement in state.get("movements", []):
        allocations = movement.get("allocations") or []
        require(not any(a.get("obligation_id") in okeys for a in allocations)
                and not (movement.get("party_type") == "store_driver" and movement.get("party_id") == driver
                         and movement.get("direction") == "incoming"
                         and not independent_driver_cash(movement)
                         and (not allocations or sum((amount(a["amount"]) for a in allocations), Decimal(0))
                              != amount(movement["amount"]))),
                "driver_direct_prior_settlement_review_required")
    data = {**data, "_fee_review_numbers": set(),
            "_driver_fee_review": DriverEarnings(data, owner, state, start, end)}
    source = {"id": oid, "order_number": num, "created_at": created.isoformat(),
              "updated_at": at.isoformat(), "status": "delivered", "currency": "SAR",
              "items": [], "items_complete": False, "delivered_at": delivery["delivered_at"],
              "delivery_event": delivery, "cod_required": True, "cod": cod,
              "cod_amount": cod["outstanding"]}
    out = {"issues": []}
    _attach_delivery_sources(data, setup, owner, raw, source, out, end, total, True,
                             delivery_event=delivery, started_at=state["started_at"])
    carrier = source.get("carrier") or {}
    components = carrier.get("fee_components") or []
    native = source.get("native_driver_earning") or {}
    require(not out["issues"] and carrier.get("id") == driver
            and carrier.get("kind") == "store_driver" and carrier.get("currency") == "SAR"
            and len(components) == 1 and components[0].get("id") == "base_shipping"
            and components[0].get("complete") is True and amount(components[0]["amount"]) == fee
            and native.get("earning_id") == earning["id"]
            and amount(source.get("cod_amount")) == cash
            and source["cod"].get("evidence_complete") is True,
            "driver_direct_delivery_calculation_held")
    slice_state = {**initial(owner), "status": "active", "started_at": state["started_at"],
                   "engine": {"facts": {}, "obligations": {k: deepcopy(v) for k, v in obligations.items()
                              if k in okeys}}}
    reduced = reconcile(slice_state, {"orders": [source], "delivery_register": {}}, end.isoformat())
    projected = reduced["engine"]
    new_facts, rows = projected["facts"], projected["obligations"]
    fee_key, cash_key = "shipping:" + oid + ":base_shipping", "cod:" + oid
    require(set(new_facts) <= fkeys and set(rows) <= okeys
            and new_facts.get("delivery_event:" + oid) == delivery
            and new_facts.get("native_driver_earning:" + oid, {}).get("earning_id") == earning["id"]
            and new_facts.get("cod_collection:" + oid, {}).get("amount") == format(cash, ".2f")
            and rows.get(fee_key, {}).get("confirmed") == format(fee, ".2f")
            and rows.get(cash_key, {}).get("confirmed") == format(cash, ".2f")
            and rows[fee_key].get("direction") == "payable"
            and rows[cash_key].get("direction") == "receivable"
            and reduced["movements"] == [],
            "driver_direct_reducer_parity_failed")
    after = deepcopy(state)
    dest = after.setdefault("engine", {})
    dest.setdefault("facts", {}).update(new_facts)
    dest.setdefault("obligations", {}).update(rows)
    reports = projected.get("cod_reports", {})
    require(set(reports) <= {cash_key}, "driver_direct_report_scope_invalid")
    dest.setdefault("cod_reports", {}).update(reports)
    history = dest.setdefault("audit", [])
    for key, row in rows.items():
        if obligations.get(key) != row:
            entry = {"action": "operational_reconciled", "obligation_id": key,
                     "actor_id": evidence["confirmation_actor"], "source": "store_delivery_cash_direct",
                     "reason": "تسجيل عهدة النقد وأجرة المندوب عند التسليم المؤكد",
                     "before": deepcopy(obligations.get(key)), "after": deepcopy(row), "at": at.isoformat()}
            entry["id"] = fingerprint({**entry, "sequence": len(history)})
            history.append(entry)
    return after, {"status": "posted", "fee_obligation_id": fee_key,
                   "cash_obligation_id": cash_key, "fee": format(fee, ".2f"),
                   "cash": format(cash, ".2f"), "collection_id": collection["id"],
                   "assignment_id": aid, "order_id": oid, "delivered_at": at.isoformat()}


async def post_cash_delivery_event(db, *, owner, event_id, clock=None, job_token=None):
    """Internal, exact event lookup; transaction with owner and aggregate fences.

    No query enumerates historic delivery events. Source marker and financial
    effects commit together, and a failed write never loses the delivery itself.
    """
    return await _post_delivery_event(db, owner=owner, event_id=event_id, clock=clock, job_token=job_token)


async def _post_delivery_event(db, *, owner, event_id, clock=None, job_token=None, noncash=False):
    flag, cutoff_var, marker_key, claim = FLAG, CUTOFF, MARKER, claim_filter
    if noncash:
        from store_delivery_noncash_post_inbox import FLAG as flag, CUTOFF as cutoff_var, claim_filter as claim
        from operational_new_driver_noncash_posting import MARKER as marker_key, project_noncash, verify_marker
    if os.environ.get(flag) != "1":
        return {"status": "disabled"}
    identity(owner)
    identity(event_id)
    try:
        cutoff = instant(os.environ[cutoff_var])
    except (ValueError, KeyError, TypeError, ArithmeticError):
        return {"status": "held", "reason": "driver_direct_activation_invalid"}
    stamp = clock or now()

    async def commit(session):
        from operational_balance_service import active_gate
        from operational_historical_shipping_fee import native_conflicts
        from inventory_write_gate import fence

        events = await db[EVENTS].find({"user_id": owner, "id": event_id},
                                     session=session).to_list(2)
        require(len(events) == 1, "driver_direct_event_missing")
        event = events[0]
        if noncash:
            require(job_token is not None and event.get("payment_method") in {None, "card_terminal", "bank_transfer"}
                    and event.get("event_type") == "store_delivery_delivered"
                    and isinstance(event.get("operational_noncash_source"), dict),
                    "driver_noncash_event_invalid")
        if job_token is not None:
            query = claim(event, job_token, instant(clock or now()))
            if not await db[EVENTS].find_one(query, {"_id": 1}, session=session):
                fail("driver_direct_job_claim_lost", status=503)
        if instant(event["occurred_at"]) < cutoff:
            return {"status": "outside_period"}
        scoped = SnapshotReads(db, owner, session)
        stored = await scoped[STATES].find_one({"_id": owner, "owner_id": owner})
        if not stored or stored.get("status") != "active":
            return {"status": "inactive"}
        await active_gate(scoped, owner, stored)
        before = await logical_state(scoped, owner, stored)
        previous = event.get(marker_key)
        if previous is not None:
            if noncash:
                verify_marker(before, event, previous)
                return {**previous, "status": "already_posted"}
            require(isinstance(previous, dict) and previous.get("status") == "posted"
                    and previous.get("event_id") == event_id, "driver_direct_marker_conflict")
            rows = before.get("engine", {}).get("obligations", {})
            facts = before.get("engine", {}).get("facts", {})
            require(rows.get(previous["fee_obligation_id"], {}).get("confirmed") == previous["fee"]
                    and rows.get(previous["cash_obligation_id"], {}).get("confirmed") == previous["cash"]
                    and facts.get("delivery_event:" + previous["order_id"], {}).get("assignment_id")
                        == previous["assignment_id"],
                    "driver_direct_marker_effect_conflict")
            return {**previous, "status": "already_posted"}

        aid, oid, driver = (identity(event[k]) for k in ("assignment_id", "order_id", "driver_id"))
        sources = await _read(scoped, owner, "unified_orders",
            {"raw_by_source.salla_direct.id": {"$in": _values(oid)}}, {"_id": 0}, 2)
        require(len(sources) == 1, "driver_direct_order_ambiguous")
        raw = (sources[0].get("raw_by_source") or {}).get("salla_direct") or {}
        num = identity(str(raw.get("reference_id") or raw.get("order_number") or ""))
        same_number = await _read(scoped, owner, "unified_orders",
            {"order_number": {"$in": _values(num)}}, {"user_id": 1}, 2)
        require(len(same_number) == 1, "driver_direct_order_ambiguous")
        related = {"$or": [{"order_id": {"$in": _values(oid)}},
                            {"order_number": {"$in": _values(num)}},
                            {"assignment_id": aid}]}
        data = {}
        names = ("store_delivery_assignments", "store_delivery_collections", "store_delivery_driver_earnings")
        if noncash:
            names += ("store_delivery_payment_reviews",)
        for name in names:
            query = deepcopy(related)
            if name == "store_delivery_assignments":
                query["$or"].append({"id": aid})
            if noncash:
                binding = event["operational_noncash_source"]
                if name != "store_delivery_assignments":
                    field = {"store_delivery_collections": "collection_id",
                             "store_delivery_driver_earnings": "earning_id",
                             "store_delivery_payment_reviews": "review_id"}[name]
                    if binding.get(field) is not None:
                        query["$or"].append({"id": identity(binding[field])})
            elif name == "store_delivery_collections":
                query["$or"].append({"id": event.get("physical_cash_evidence_id")})
            if noncash and name == "store_delivery_payment_reviews":
                # Do not broaden the unrelated supplier snapshot capability.
                records = await db[name].find({"user_id": owner, **query}, {"_id": 0},
                    session=session).limit(101).to_list(101)
                require(len(records) <= 100 and all(row.get("user_id") == owner for row in records),
                        "driver_noncash_review_scope_invalid")
                data[name] = records
            else:
                data[name] = await _read(scoped, owner, name, query, {"_id": 0}, 100)
        data["store_delivery_driver_settlements"] = await _read(scoped, owner,
            "store_delivery_driver_settlements", {"driver_id": driver}, {"_id": 0}, 2000)
        data["mz2_shipping_setup_v2"] = await _read(scoped, owner,
            "mz2_shipping_setup_v2", {}, {"_id": 0}, 2)
        native = await native_conflicts(scoped, owner, [{"order_number": num, "party_type": "store_driver",
                    "party_id": driver, "assignment_id": aid}], max_rows=2000)
        require(not native, "driver_direct_native_overlap")
        duplicate = await db["mz2_courier_delivery_evidence_v1"].find_one(
            {"user_id": owner, "assignment_id": aid, "txn_group_id": {"$exists": True, "$ne": None}},
            {"_id": 1}, session=session)
        require(not duplicate, "driver_direct_native_overlap")
        project = project_noncash if noncash else project_cash
        after, marker = await prepare_in_thread(lambda: project(
            before, event, sources[0], data, cutoff=cutoff, as_of=stamp))
        # Same serialization token used by native activation, driver review and
        # local delivery capture. Do not change any financial-control fields.
        await fence(db, owner, session)
        await db["mz2_atomic_owners"].update_one({"_id": owner},
            {"$inc": {"revision": 1}}, upsert=True, session=session)
        await active_gate(scoped, owner, stored)
        after["revision"] = before["revision"] + 1
        packed, pages = await prepare_in_thread(prepare, owner, stored, before, after, MAX_STATE_BYTES)
        await stage_pages(db, pages)
        changed = await db[STATES].replace_one({"_id": owner, "owner_id": owner,
            "revision": before["revision"]}, packed, session=session)
        if changed.matched_count != 1:
            fail("driver_direct_revision_changed", status=503)
        marker = {**marker, "event_id": event_id, "revision": after["revision"]}
        event_filter = {"_id": event["_id"], "user_id": owner, "id": event_id,
                        marker_key: {"$exists": False}}
        if job_token is not None:
            event_filter.update(claim(event, job_token, instant(clock or now())))
        changed = await db[EVENTS].update_one(event_filter,
            {"$set": {marker_key: marker}}, session=session)
        if changed.matched_count != 1:
            fail("driver_direct_event_marker_conflict", status=503)
        return marker

    try:
        async with await db.client.start_session() as session:
            return await session.with_transaction(commit, read_concern=ReadConcern("snapshot"),
                write_concern=WriteConcern("majority", j=True), read_preference=ReadPreference.PRIMARY)
    except (ArchiveError, CapacityError):
        fail("driver_direct_archive_unavailable", status=503)
    except Hold as exc:
        return {"status": "held", "reason": str(exc)}
    except (ValueError, TypeError, KeyError, ArithmeticError):
        return {"status": "held", "reason": "driver_direct_evidence_invalid"}
    except HTTPException as exc:
        if exc.status_code in (409, 422):
            code = exc.detail.get("code", "") if isinstance(exc.detail, dict) else ""
            return {"status": "held", "reason": code if code in {
                "operational_accounting_active", "operational_not_active",
                "driver_physical_cash_integrity_failure"} else "driver_direct_evidence_invalid"}
        raise
