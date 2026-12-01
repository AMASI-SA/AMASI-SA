"""Prospective noncash delivery projection: frozen fee and reserved receipt responsibility."""
from copy import deepcopy
from decimal import Decimal

from operational_new_driver_cash_posting import _keys, identity, require
from operational_balance_sources import instant, _old_delivery_cod, _attach_delivery_sources
from operational_balance_engine import reconcile, fingerprint
from operational_balance_store import initial, digest
from operational_delivery_evidence import resolve_delivery_event
from operational_shipping_fee_review import DriverEarnings, amount
from operational_courier_tariffs import with_tariffs
from operational_driver_responsibility import register_pending, checked, PREFIX

MARKER = "operational_noncash_posting"
METHODS = {None, "bank_transfer", "card_terminal"}


def verify_marker(state, event, marker):
    """A retry can follow approval; verify the saved release as well as fee."""
    require(isinstance(marker, dict) and marker.get("status") == "posted"
            and marker.get("seal") == digest({k: v for k, v in marker.items() if k not in {"seal", "revision", "event_id"}})
            and marker.get("event_id") == event["id"]
            and marker.get("assignment_id") == event["assignment_id"]
            and marker.get("order_id") == event["order_id"]
            and marker.get("collection_id") == event["operational_noncash_source"]["collection_id"],
            "driver_noncash_marker_conflict")
    engine = state["engine"]
    fee = engine["obligations"][marker["fee_obligation_id"]]
    earning = engine["facts"]["native_driver_earning:" + marker["order_id"]]
    require(fee.get("confirmed") == marker["fee"] and fee.get("direction") == "payable"
            and fee.get("party_id") == event["driver_id"]
            and earning.get("earning_id") == event["operational_noncash_source"]["earning_id"],
            "driver_noncash_marker_effect_conflict")
    key = marker["responsibility_id"]
    if key is None:
        require(event["payment_method"] is None, "driver_noncash_marker_effect_conflict")
    else:
        row = engine["obligations"][key]
        source = checked(row, state["owner_id"])
        require(key == PREFIX + event["assignment_id"] and source["delivery_event_id"] == event["id"]
                and source["amount"] == marker["responsibility"], "driver_noncash_marker_effect_conflict")
        if row.get("responsibility_status") == "released":
            from operational_driver_review_report import validated_review_facts
            require(any(f.get("responsibility_id") == key for f in validated_review_facts(state)[0]),
                    "driver_noncash_marker_effect_conflict")


def project_noncash(state, event, order, data, *, cutoff, as_of):
    """Use the established delivery reducer on one order; never post bank/POS liquidity."""
    owner = identity(state["owner_id"])
    aid, oid, driver = (identity(event[k]) for k in ("assignment_id", "order_id", "driver_id"))
    at, end, start = instant(event["occurred_at"]), instant(as_of), instant(state["started_at"])
    method = event.get("payment_method")
    binding = event["operational_noncash_source"]
    require(state["status"] == "active" and start <= instant(cutoff) <= at <= end
            and event.get("user_id") == owner and event.get("event_type") == "store_delivery_delivered"
            and method in METHODS and set(binding) == {"version", "collection_id", "earning_id", "review_id"}
            and type(binding["version"]) is int and binding["version"] == 1,
            "driver_noncash_event_invalid")
    raw = (order.get("raw_by_source") or {}).get("salla_direct") or {}
    number = identity(str(raw.get("reference_id") or raw.get("order_number") or ""))
    created = instant(raw.get("date") or raw.get("created_at") or raw.get("order_date"))
    require(order.get("user_id") == owner and str(raw.get("id")) == oid
            and str(order.get("order_number")) == number and start <= created <= at
            and not (order.get("g47_salla_snapshot") or {}).get("cancelled"),
            "driver_noncash_order_conflict")
    total, cod = _old_delivery_cod(raw)
    assignments = data["store_delivery_assignments"]
    collections, earnings, reviews = (data[k] for k in ("store_delivery_collections",
        "store_delivery_driver_earnings", "store_delivery_payment_reviews"))
    require(len(assignments) == len(collections) == len(earnings) == 1
            and len(reviews) == (0 if method is None else 1), "driver_noncash_ambiguous_sources")
    a, c, e = assignments[0], collections[0], earnings[0]
    for row in (a, c, e):
        require(row.get("user_id") == owner and row.get("driver_id") == driver
                and str(row.get("order_id")) == oid and str(row.get("order_number")) == number
                and row.get("financial_source") == "store_delivery_operational"
                and row.get("accounting_status") == "operational_only"
                and row.get("financial_handoff_status") == "pending_mz2_driver_balance_link"
                and not row.get("ledger_txn_group_id") and not row.get("accounting_operation_id")
                and not row.get("financial_txn_group_id") and row.get("currency", "SAR") == "SAR",
                "driver_noncash_source_identity_conflict")
    value, fee = amount(c["amount"]), amount(e["amount"])
    require(a["id"] == aid == c["assignment_id"] == e["assignment_id"]
            and c["id"] == identity(binding["collection_id"]) and e["id"] == identity(binding["earning_id"])
            and a.get("active") is True and a.get("status") == "delivered" and e.get("status") == "due"
            and a.get("collection_method") == c.get("payment_method") == method
            and instant(a["delivered_at"]) == instant(c["collected_at"]) == instant(e["earned_at"]) == at
            and amount(c["cod_custody_amount"]) == 0 and not c.get("physical_cash_evidence")
            and c.get("amount_source") == "unified_orders.remaining_amount" == event.get("amount_source")
            and c.get("payment_confirmed") is not True
            and value == amount(a["collection_amount"]) == amount(event["collection_amount"])
            and 0 <= value <= total
            and fee == amount(a["delivery_fee_snapshot"]) == amount(event["earning_amount"])
            and bool(value) == (method is not None)
            and c.get("delivery_proof_reference") == a.get("delivery_proof_reference") == event.get("delivery_proof_reference")
            and bool(c.get("delivery_proof_reference")),
            "driver_noncash_delivery_conflict")
    review = reviews[0] if reviews else None
    if review is not None:
        require(review.get("id") == identity(binding["review_id"]) and review.get("status") == "pending"
                and instant(review["submitted_at"]) == at
                and not review.get("ledger_txn_group_id") and not review.get("financial_txn_group_id")
                and bool(c.get("receipt_reference"))
                and c["receipt_reference"] == review.get("receipt_reference") == event.get("receipt_reference")
                and c.get("bank_account_id") == review.get("bank_account_id"),
                "driver_noncash_review_conflict")
    else:
        require(binding["review_id"] is None and not c.get("receipt_reference"),
                "driver_noncash_review_conflict")

    setup_rows = data["mz2_shipping_setup_v2"]
    require(len(setup_rows) <= 1, "driver_noncash_setup_ambiguous")
    setup, conflicts = with_tariffs(setup_rows[0] if setup_rows else {}, owner, state)
    require(driver not in conflicts, "driver_noncash_tariff_conflict")
    delivery = resolve_delivery_event(raw, source=order, owner=owner, assignments=assignments,
        setup=setup, started_at=state["started_at"], as_of=as_of)
    require(delivery and delivery.get("schema") == "operational_delivery_event_v1"
            and delivery.get("assignment_id") == aid and delivery.get("party_id") == driver
            and delivery.get("party_type") == "store_driver" and delivery.get("currency") == "SAR"
            and instant(delivery["delivered_at"]) == at, "driver_noncash_delivery_proof_invalid")

    fkeys, okeys = _keys(oid)
    engine = state.get("engine") or {}
    facts, obligations = engine.get("facts", {}), engine.get("obligations", {})
    require(not any((key.startswith("shipping:" + oid + ":") and key not in fkeys)
            or key in {"native_driver_earned:" + oid, "completed_shipping:" + oid,
                       "prepaid_shipping:" + oid, "cod_customer_confirmation:" + oid}
            for key in facts), "driver_noncash_existing_fact_review_required")
    for key, row in obligations.items():
        if key in okeys or key.startswith("shipping:" + oid + ":"):
            require(key in okeys and row.get("party_id") == driver
                    and row.get("party_type") == "store_driver" and row.get("currency") == "SAR"
                    and row.get("kind") == ("cod" if key == "cod:" + oid else "shipping")
                    and row.get("direction") == ("receivable" if key == "cod:" + oid else "payable"),
                    "driver_noncash_existing_obligation_review_required")
    data = {**data, "_fee_review_numbers": set(),
            "_driver_fee_review": DriverEarnings(data, owner, state, start, end)}
    source = {"id": oid, "order_number": number, "created_at": created.isoformat(),
              "updated_at": at.isoformat(), "status": "delivered", "currency": "SAR",
              "items": [], "items_complete": False, "delivered_at": delivery["delivered_at"],
              "delivery_event": delivery}
    payment = raw.get("payment") or {}
    methods = {str(v).strip().lower() for v in (raw.get("payment_method"), payment.get("method")) if v is not None}
    is_cod = bool(value) and bool(methods) and methods <= {"cod", "cash_on_delivery", "cashondelivery",
        "cash on delivery", "الدفع عند الاستلام", "دفع عند الاستلام", "دفع عند الإستلام"}
    if is_cod:
        source.update(cod_required=True, cod=cod, cod_amount=cod["outstanding"])
    out = {"issues": []}
    _attach_delivery_sources(data, setup, owner, raw, source, out, end, total, is_cod,
                             delivery_event=delivery, started_at=state["started_at"])
    carrier = source.get("carrier") or {}
    components = carrier.get("fee_components") or []
    require(not out["issues"] and carrier.get("id") == driver and carrier.get("kind") == "store_driver"
            and carrier.get("currency") == "SAR" and len(components) == 1
            and components[0].get("id") == "base_shipping" and components[0].get("complete") is True
            and amount(components[0]["amount"]) == fee
            and (source.get("native_driver_earning") or {}).get("earning_id") == e["id"]
            and amount(source.get("cod_amount", 0)) == 0,
            "driver_noncash_delivery_calculation_held")

    fee_key, cash_key = "shipping:" + oid + ":base_shipping", "cod:" + oid
    prior = {k: deepcopy(v) for k, v in obligations.items() if k in okeys}
    slice_state = {**initial(owner), "status": "active", "started_at": state["started_at"],
        "engine": {"facts": {}, "obligations": {k: v for k, v in prior.items() if amount(v["confirmed"]) == 0}}}
    reduced = reconcile(slice_state, {"orders": [source], "delivery_register": {}}, end.isoformat())
    projected = reduced["engine"]
    new_facts, rows = projected["facts"], projected["obligations"]
    require(set(new_facts) <= fkeys and set(rows) <= okeys
            and new_facts.get("delivery_event:" + oid) == delivery
            and new_facts.get("native_driver_earning:" + oid, {}).get("earning_id") == e["id"]
            and rows.get(fee_key, {}).get("confirmed") == format(fee, ".2f")
            and rows[fee_key].get("direction") == "payable"
            and amount(rows.get(cash_key, {}).get("confirmed", 0)) == 0
            and amount(new_facts.get("cod_collection:" + oid, {}).get("amount", 0)) == 0
            and not reduced["movements"], "driver_noncash_reducer_parity_failed")
    # An exact pre-existing refresh is adoptable, not a second financial effect.
    require(all(new_facts.get(k) == facts[k] for k in fkeys if k in facts),
            "driver_noncash_existing_fact_review_required")
    for key, row in prior.items():
        if amount(row["confirmed"]) != 0:
            require(key in rows and row == rows[key], "driver_noncash_existing_obligation_review_required")
    for movement in state.get("movements", []):
        require(not any(a.get("obligation_id") in okeys for a in movement.get("allocations", [])),
                "driver_noncash_prior_settlement_review_required")

    after = deepcopy(state)
    dest = after.setdefault("engine", {})
    dest.setdefault("facts", {}).update(new_facts)
    dest.setdefault("obligations", {}).update(rows)
    reports = projected.get("cod_reports", {})
    require(set(reports) <= {cash_key}, "driver_noncash_report_scope_invalid")
    dest.setdefault("cod_reports", {}).update(reports)
    key = None
    if review is not None:
        key, _ = register_pending(after, delivery, review, c, event_id=event["id"], cutoff=cutoff, as_of=as_of)
    history = dest.setdefault("audit", [])
    changed_rows = {**rows, **({key: dest["obligations"][key]} if key else {})}
    for k, row in changed_rows.items():
        if obligations.get(k) != row:
            entry = {"action": "operational_reconciled", "obligation_id": k,
                "actor_id": "operational_worker", "source": "store_delivery_noncash_direct",
                "reason": "إثبات أجرة المندوب وعهدة التحصيل غير النقدي عند التسليم",
                "before": deepcopy(obligations.get(k)), "after": deepcopy(row), "at": at.isoformat()}
            entry["id"] = fingerprint({**entry, "sequence": len(history)})
            history.append(entry)
    marker = {"status": "posted", "fee_obligation_id": fee_key, "fee": format(fee, ".2f"),
        "responsibility_id": key, "responsibility": format(value, ".2f"),
        "collection_id": c["id"], "assignment_id": aid, "order_id": oid, "delivered_at": at.isoformat()}
    return after, {**marker, "seal": digest(marker)}


async def post_noncash_delivery_event(db, *, owner, event_id, job_token, clock=None):
    from operational_new_driver_cash_posting import _post_delivery_event
    return await _post_delivery_event(db, owner=owner, event_id=event_id, clock=clock,
        job_token=job_token, noncash=True)
