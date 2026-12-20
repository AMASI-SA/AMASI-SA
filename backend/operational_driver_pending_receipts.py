"""Reconcile unapproved post-opening receipt responsibility independently of inbox rollout.

This imports neither bank liquidity nor a receipt decision. The ordinary financial
refresh owns persistence; account/statement GETs retain their read-only contract.
"""
from copy import deepcopy

from fastapi import HTTPException

from operational_balance_store import digest
from operational_demand_refresh import calculation_checkpoint
from operational_driver_responsibility import (
    ERROR, PREFIX, checked, money, register_pending, require, source_for,
)

REVIEWS = "store_delivery_payment_reviews"
EVENTS = "store_delivery_events"
EVENT_FIELDS = ("id", "user_id", "event_type", "assignment_id", "order_id", "order_number",
                "driver_id", "occurred_at", "payment_method", "currency")
REVIEW_FIELDS = (
    "id", "user_id", "assignment_id", "order_id", "order_number", "driver_id",
    "currency", "payment_method", "amount", "status", "submitted_at", "receipt_reference",
    "ledger_txn_group_id", "financial_txn_group_id", "accounting_operation_id",
    "financial_source", "operational_event_id", "operational_review_revision", "operational_approval_status",
    "reviewed_at", "reviewed_by", "revision", "resubmitted_at",
)
COLLECTION_FIELDS = (
    "id", "user_id", "assignment_id", "order_id", "order_number", "driver_id",
    "currency", "payment_method", "amount", "cod_custody_amount", "amount_source",
    "collected_at", "payment_confirmed",
)


def review_index(rows):
    result = {}
    for row in rows:
        calculation_checkpoint()
        result.setdefault(row.get("assignment_id"), []).append(row)
    return result


def _require_collection_provenance(assignment, collection, review, delivery, owner, as_of):
    from operational_balance_sources import instant

    original = "store_delivery_operational"
    decision_fields = ("operational_event_id", "operational_review_revision", "operational_approval_status")
    if (assignment.get("financial_source") == collection.get("financial_source") == original
            and review.get("financial_source") in {None, original}
            and not any(row.get(field) is not None for row in (assignment, collection, review)
                        for field in decision_fields)):
        return
    # Receipt rejection stamps all three original records as operational. It
    # does not approve the receipt, clear the driver's debt, or undo the service.
    revision = review.get("operational_review_revision")
    require(type(revision) is int and revision >= 1 and bool(review.get("id")))
    key = digest([owner, "operational-driver-review", review["id"], revision])
    reviewer, reviewed = assignment.get("reviewed_by"), instant(assignment["reviewed_at"])
    require(isinstance(reviewer, str) and bool(reviewer.strip())
            and instant(delivery["delivered_at"]) <= reviewed <= instant(as_of)
            and assignment.get("payment_reviewed_by") == reviewer
            and instant(assignment["payment_reviewed_at"]) == reviewed)
    for row in (assignment, collection, review):
        require(row.get("financial_source") == "operational" and row.get("operational_event_id") == key
                and type(row.get("operational_review_revision")) is int
                and row["operational_review_revision"] == revision
                and row.get("operational_approval_status") == "rejected")
    require(collection.get("reviewed_by") == reviewer and instant(collection["reviewed_at"]) == reviewed)
    require(collection.get("payment_confirmed") is False and assignment.get("payment_confirmed") is False)
    if review.get("status") == "rejected":
        require(type(review.get("revision", 1)) is int and review.get("revision", 1) == revision
                and review.get("reviewed_by") == reviewer
                and instant(review["reviewed_at"]) == reviewed
                and instant(review["submitted_at"]) <= reviewed
                and collection.get("review_status") == "rejected"
                and assignment.get("payment_review_status") == "rejected"
                and collection.get("payment_status") == assignment.get("payment_status") == "payment_evidence_rejected")
    else:
        # The native resubmission writer retains the rejection identity and
        # original collection, advances one review revision, and binds a new receipt.
        require(type(review.get("revision")) is int and review["revision"] == revision + 1
                and review.get("reviewed_by") is None and review.get("reviewed_at") is None
                and reviewed <= instant(review["resubmitted_at"]) == instant(review["submitted_at"])
                and collection.get("review_status") == "pending_accountant_review"
                and assignment.get("payment_review_status") == "pending_accountant_review")


async def delivery_events(db, owner, reviews):
    from operational_balance_sources import MAX_ROWS, _checked_source_rows
    from operational_read_runtime import load_collections, read_source_cursor

    identities = sorted({r["assignment_id"] for r in reviews
                         if isinstance(r.get("assignment_id"), str) and 0 < len(r["assignment_id"]) <= 256})
    if not identities:
        return {}

    async def reader(database, scope, collection):
        cursor = database[collection].find({"user_id": scope, "event_type": "store_delivery_delivered",
            "assignment_id": {"$in": identities}, "operational_noncash_source": {"$exists": True}},
            {"_id": 0, **dict.fromkeys(EVENT_FIELDS, 1)})
        return _checked_source_rows(await read_source_cursor(cursor, MAX_ROWS + 1), scope)

    rows = await load_collections(db, owner, [EVENTS], reader=reader)
    return review_index(rows[EVENTS])


def attach(data, order, delivery, assignment, collections, *, owner, started_at, as_of, total, out):
    from operational_balance_sources import instant, issue, _event_collection_valid

    reviews = data.get("_pending_review_index", {}).get(assignment.get("id"), ())
    if not reviews or not delivery or not started_at:
        return
    try:
        # Settled/carry-forward history must not be replayed as new responsibility.
        if instant(order["created_at"]) < instant(started_at):
            return
        require(len(reviews) == len(collections) == 1)
        review, collection = reviews[0], collections[0]
        require(review.get("status") in {"pending", "rejected"}
                and assignment.get("active") is True and assignment.get("status") == "delivered"
                and assignment.get("financial_source") in {"store_delivery_operational", "operational"}
                and assignment.get("collection_method") == collection.get("payment_method")
                and money(assignment.get("collection_amount")) == money(collection.get("amount"))
                and collection.get("payment_confirmed") is not True
                and bool(collection.get("receipt_reference"))
                and collection.get("receipt_reference") == review.get("receipt_reference")
                and instant(delivery["delivered_at"]) <= instant(review["submitted_at"]) <= instant(as_of))
        _require_collection_provenance(assignment, collection, review, delivery, owner, as_of)
        for row in (assignment, collection):
            require(row.get("accounting_status") == "operational_only"
                    and row.get("financial_handoff_status") == "pending_mz2_driver_balance_link")
        for row in (assignment, collection, review):
            require(not any(row.get(k) for k in
                    ("ledger_txn_group_id", "financial_txn_group_id", "accounting_operation_id")))
        _event_collection_valid(collection, delivery, total, instant(as_of))
        # A stable identity of the resolved assignment event, not a fabricated
        # native inbox event. Existing prospective proofs retain their own IDs.
        event_id = digest({"source": "pending_receipt_reconciliation_v1", "delivery": delivery})
        events = data.get("_pending_event_index", {}).get(assignment["id"], ())
        if events:
            # A refresh can finish before the queued delivery worker. Use that
            # same native event identity so either order posts exactly once.
            require(len(events) == 1)
            event = events[0]
            require(event.get("user_id") == owner and event.get("event_type") == "store_delivery_delivered"
                    and str(event.get("order_id")) == delivery["order_id"]
                    and event.get("order_number", delivery["order_number"]) == delivery["order_number"]
                    and event.get("driver_id") == delivery["party_id"]
                    and instant(event["occurred_at"]) == instant(delivery["delivered_at"])
                    and event.get("payment_method", collection["payment_method"]) == collection["payment_method"]
                    and event.get("currency", "SAR") == "SAR")
            event_id = event["id"]
        state = {"owner_id": owner, "status": "active", "started_at": started_at}
        source_for(state, delivery, review, collection, event_id)
        order["driver_pending_receipt"] = {
            "delivery": deepcopy(delivery), "review": {k: review[k] for k in REVIEW_FIELDS
                                                       if k in review and k != "receipt_reference"},
            "collection": {k: collection[k] for k in COLLECTION_FIELDS if k in collection}, "event_id": event_id}
    except (HTTPException, ValueError, KeyError, TypeError, ArithmeticError):
        issue(out, ERROR, order["id"], order_id=order["id"], order_number=order["order_number"],
              party_type="store_driver", party_id=assignment.get("driver_id"), currency="SAR",
              component="driver_account", required_action="طابق الإيصال المعلّق مع أصل تحصيل التوصيلة قبل اعتماد الرصيد.")


def apply(state, candidates, as_of, issue):
    for candidate in candidates:
        calculation_checkpoint()
        delivery, review, collection = (candidate[k] for k in ("delivery", "review", "collection"))
        oid, aid = delivery["order_id"], delivery["assignment_id"]
        try:
            require(state["engine"].get("facts", {}).get("delivery_event:" + oid) == delivery)
            existing = state["engine"]["obligations"].get(PREFIX + aid)
            event_id = candidate["event_id"]
            if existing is not None:
                source = checked(existing, state["owner_id"])
                require(existing["responsibility_status"] == "pending")
                event_id = source["delivery_event_id"]
            register_pending(state, delivery, review, collection, event_id=event_id,
                             cutoff=state["started_at"], as_of=as_of)
        except (HTTPException, ValueError, KeyError, TypeError, ArithmeticError):
            issue(ERROR, oid, order_id=oid, order_number=delivery["order_number"],
                  party_type="store_driver", party_id=delivery["party_id"], currency="SAR",
                  component="driver_account", required_action="طابق الإيصال المعلّق مع الرصيد السابق؛ لم يُضف مبلغ مكرر.")
