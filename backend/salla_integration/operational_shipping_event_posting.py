"""Verified inbox -> prospective courier fee posting, default off.

Only the existing durable worker calls this after strict business dispatch.
The separately enabled prepaid path books the approved completion-based
expense and allocated cash-box payment; it never calls a purchase API.
Order ingestion, COD and full reconciliation are unchanged.
A scoped transaction binds the financial result to the claimed inbox row.
Technical failures roll back and use the existing bounded queue retry.
A financial hold is retained as a separate disposition, not a posted claim.
"""
from datetime import datetime, timezone
import os

from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from operational_balance_sources import instant
from operational_courier_transitions import COMPLETED_PROOF, completed_state
from operational_new_shipping_posting import FLAG, CUTOFF, post_new_deferred_shipping

WEBHOOK_FLAG = "OPERATIONAL_SHIPPING_WEBHOOK_POST_ENABLED"
DISPOSITION = "operational_shipping_posting"


def enabled():
    return os.environ.get(FLAG) == "1" and os.environ.get(WEBHOOK_FLAG) == "1"


def _utcnow():
    return datetime.now(timezone.utc)


def _claim_selector(item, owner, merchant, at):
    return {"_id": item["_id"], "event_hash": item["_id"],
            "event_name": "order.status.updated", "merchant_id": merchant,
            "user_id": owner, "verified_before_enqueue": True,
            "state": "processing", "claim_token": item["claim_token"],
            "worker_token": item["worker_token"], "lease_until": {"$gt": at}}


async def _save_disposition(db, item, owner, merchant, disposition, session, at):
    from .webhook_inbox import COLLECTION, _LeaseLost
    query = _claim_selector(item, owner, merchant, at)
    query[DISPOSITION] = {"$exists": False}
    changed = await db[COLLECTION].update_one(
        query, {"$set": {DISPOSITION: disposition}}, session=session)
    if changed.matched_count != 1:
        raise _LeaseLost()


def _held(reason):
    return {"status": "held", "reason": reason}


async def post_verified_completion(db, item, event, dispatch, *, owner, clock=None):
    """Commit one canonical fee and its inbox disposition, or neither.

    Holds finish only the source-ingestion job; they are not financial success.
    The existing courier reconciliation path remains enabled independently.
    No historical queue rows are replayed by this hook.
    """
    if not enabled() or event.get("event") != "order.status.updated":
        return None
    from .webhook_inbox import COLLECTION, LEASES_COLLECTION, WORKER_LEASE_ID, _prepare_event, _LeaseLost, _QuarantineProcessing
    from .webhook_order_sync import _order_payload, _event_data, _merchant_values, _resolve_user_id
    from .store_scope import is_attribution_pilot_store
    from operational_order_completed_evidence import verified_completed_webhook
    from operational_completed_shipping_sources import _values
    from salla_shipping import extract_shipping

    clock = clock or _utcnow
    data = _event_data(event)
    payload = _order_payload(event)
    target = data.get("to_status") or data.get("new_status") or data.get("status")
    if completed_state(target) is not True:
        return None  # Never equate a delivery/status label with payment evidence.
    _, name, merchant, event_hash = _prepare_event(event)
    if (name != item.get("event_name") or merchant != item.get("merchant_id")
            or event_hash != item.get("_id") or not owner):
        raise _QuarantineProcessing("shipping_event_identity_mismatch")
    if is_attribution_pilot_store(merchant):
        return None
    if await _resolve_user_id(db, merchant) != owner:
        raise _QuarantineProcessing("owner_binding_changed")
    # A valid future configuration is mandatory, including original receipt
    # time. A previously queued event cannot become eligible by retrying today.
    try:
        cutoff = instant(os.environ[CUTOFF])
        if instant(item["first_received_at"]) < cutoff:
            return None
    except (KeyError, ValueError, TypeError):
        raise ValueError("shipping_direct_activation_or_receipt_invalid") from None
    shipping = extract_shipping(payload, event_name=name, event_time=event.get("created_at")) or {}
    proof = verified_completed_webhook(event, payload, shipping, owner)
    if proof and instant(proof["at"]) < cutoff:
        return None

    async def commit(session):
        at = clock()
        query = _claim_selector(item, owner, merchant, at)
        row = await db[COLLECTION].find_one(query, session=session)
        worker = await db[LEASES_COLLECTION].find_one(
            {"_id": WORKER_LEASE_ID, "lease_token": item["worker_token"],
             "lease_until": {"$gt": at}}, {"_id": 1}, session=session)
        if not row or not worker:
            raise _LeaseLost()
        if instant(row["first_received_at"]) < cutoff:
            raise _LeaseLost()
        old = row.get(DISPOSITION)
        if old is not None:
            if not isinstance(old, dict) or old.get("event_hash") != event_hash:
                raise _QuarantineProcessing("shipping_disposition_identity_conflict")
            return old  # A crash after commit cannot post again.
        bindings = await db["salla_integrations"].find(
            {"store_id": {"$in": _merchant_values(merchant)}}, {"user_id": 1},
            session=session).to_list(3)
        if len(bindings) != 1 or str(bindings[0].get("user_id") or "") != owner:
            raise _QuarantineProcessing("owner_binding_changed")
        source = (dispatch.get("capture") or {}).get("order_sync") or {}
        if not proof:
            result = _held("shipping_direct_completion_proof_missing")
        elif instant(proof["at"]) > instant(at) or instant(proof["at"]) > instant(row["first_received_at"]):
            result = _held("shipping_direct_completion_time_invalid")
        elif source.get("synced") is not True or source.get("order_number") != proof["order_number"]:
            result = _held("shipping_direct_order_snapshot_not_synced")
        else:
            # Require the same typed signed completion proof to be present in
            # the canonical order that strict dispatch has just persisted.
            # A raw status or a different carrier/waybill is insufficient.
            orders = await db["unified_orders"].find(
                {"user_id": owner,
                 "raw_by_source.salla_direct.id": {"$in": _values(proof["order_id"])},
                 "order_number": {"$in": _values(proof["order_number"])}},
                {"salla_shipping_current": 1}, session=session).to_list(2)
            current = (orders[0].get("salla_shipping_current") or {}) if len(orders) == 1 else {}
            if current.get(COMPLETED_PROOF) != proof:
                result = _held("shipping_direct_persisted_proof_mismatch")
            else:
                result = await post_new_deferred_shipping(
                    db, owner=owner, order_id=proof["order_id"],
                    order_number=proof["order_number"], completed_at=proof["at"],
                    session=session, clock=instant(at))
                if result.get("status") not in {"posted", "already_posted", "held"}:
                    raise ValueError("shipping_direct_invalid_outcome")
        # Store only finite identifiers and fixed diagnostic codes, not a
        # customer payload. The inbox tombstone survives ordinary settlement.
        disposition = {"schema": 1, "event_hash": event_hash, **result,
                       "recorded_at": instant(at).isoformat()}
        if proof:
            disposition.update(order_id=proof["order_id"], order_number=proof["order_number"],
                               completed_at=proof["at"])
        # Recheck the current mapping at dispatch time as well as in snapshot.
        if await _resolve_user_id(db, merchant) != owner:
            raise _QuarantineProcessing("owner_binding_changed")
        await _save_disposition(db, item, owner, merchant, disposition, session, clock())
        return disposition

    async with await db.client.start_session() as session:
        return await session.with_transaction(
            commit, read_concern=ReadConcern("snapshot"),
            write_concern=WriteConcern(w="majority", j=True))
