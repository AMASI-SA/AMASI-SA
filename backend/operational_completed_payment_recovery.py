"""Owner-initiated reconciliation of a completed, signed payment inbox event.

A separate lease protects each verification attempt. The original done job is
never reopened. Its receipt, durable audit, native proof and monetary effect
are committed in one transaction by the existing prospective writer.
"""
import os
import re
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from operational_payment_direct_provider import InitialCaptureHold, _instant
from operational_payment_prospective_capture_plan import require
from operational_payment_prospective_capture_source import (
    CLAIM_FIELDS, INBOX, _db_stamp, _stamp_now, acquire_claimed_capture, event_scope,
)
from operational_payment_prospective_capture_writer import (
    CUTOFF, FORECAST_FLAG, MARKER, PARTIAL_FLAG, _commit_acquired_capture, enabled,
)
from operational_balance_store import digest, fail

RECOVERIES = "operational_completed_payment_recoveries_v1"
INDEX = "operational_payment_done_owner_clock"
PAGE = 5
LEASE = timedelta(seconds=80)
EVENTS = ["order.created", "order.payment.updated", "order.updated"]


def require_signed_update(item, at):
    if item["event"]["event"] == "order.updated":
        from operational_payment_prospective_capture_writer import eligible_order_update_notice
        require(eligible_order_update_notice(item["event"]["data"], at), "prospective_signed_update_ineligible")


async def ensure_indexes(db):
    await db[INBOX].create_index([("user_id", 1), ("state", 1), ("created_at", 1), ("_id", 1)], name=INDEX)


def _scope(owner, event_id, cutoff, now):
    return {"_id": event_id, "user_id": owner, "state": "done", MARKER: {"$exists": False},
            "event.event": {"$in": EVENTS}, "created_at": {"$gte": _instant(cutoff), "$lte": now},
            "completed_at": {"$type": "date", "$lte": now}}


def _reason(error):
    value = str(error)
    return value if re.fullmatch(r"[a-z][a-z0-9_]{0,90}", value) else "prospective_evidence_unavailable"


def _result(row):
    # No client-provided amounts or provider references are accepted or echoed.
    if row is None:
        return {"status": "not_checked"}
    status = row["status"]
    return {k: row[k] for k in ("status", "reason", "amount", "currency", "provider", "captured_at", "revision", "payment_method", "receipt_key", "receipt_origin")
            if k in row and (status in ("posted", "already_posted") or k in ("status", "reason"))}


async def read_completed_claim(db, item, *, cutoff, at, session=None):
    # Both stored documents are required. No worker state, claim or deadline
    # is synthesized from a previously completed event.
    scope = event_scope(item, cutoff=cutoff, at=at)
    require_signed_update(item, at)
    token = item["recovery_token"]
    require(item["state"] == "done" and type(token) is str and len(token) == 32,
            "prospective_completed_claim_lost")
    lease = await db[RECOVERIES].find_one({
        "_id": scope["event_ref"], "owner": scope["owner"], "status": "checking", "cutoff": cutoff,
        "token": token, "lease_until": {"$gt": at},
    }, {"token": 1, "lease_until": 1}, session=session, max_time_ms=1500)
    original = await db[INBOX].find_one(_scope(scope["owner"], scope["event_ref"], cutoff, at),
                                        {**CLAIM_FIELDS, "completed_at": 1}, session=session, max_time_ms=1500)
    require(lease is not None and original is not None and original["event"] == item["event"]
            and original["completed_at"] == item["completed_at"]
            and _db_stamp(original["created_at"]) == _db_stamp(item["created_at"])
            and _db_stamp(lease["lease_until"]) == _db_stamp(item["recovery_until"])
            and event_scope(original, cutoff=cutoff, at=at) == scope,
            "prospective_completed_claim_lost")
    return {**scope, "claim": token}


def require_no_manual_overlap(state, scope):
    # An older manually recognized collection for this exact order can use a
    # different provider reference (or a different tender). A new native
    # reference does not prove that this was additional money.
    collections = state.get("customer_collections", [])
    require(isinstance(collections, list) and all(isinstance(r, dict) for r in collections),
            "capture_collection_scope_invalid")
    for case in collections:
        if case.get("status") == "confirmed" and (
                str(case.get("order_id")) == scope["order_id"]
                or str(case.get("order_number")) == scope["order_number"]):
            raise InitialCaptureHold("capture_manual_collection_overlap")


async def acknowledge_completed(db, item, marker, source, finished, session):
    # No change to original completion/attempt clocks, ordinary worker claim,
    # job state, or TTL. Audit survives the inbox's normal retention window.
    owner, event = item["user_id"], item["_id"]
    original = await db[INBOX].update_one({
        "_id": event, "user_id": owner, "merchant_id": item["merchant_id"], "state": "done",
        "completed_at": item["completed_at"], MARKER: {"$exists": False},
    }, {"$set": {MARKER: marker}}, session=session)
    require(original.matched_count == 1, "prospective_completed_claim_lost")
    result = await db[RECOVERIES].update_one({
        "_id": event, "owner": owner, "status": "checking", "token": item["recovery_token"], "lease_until": {"$gt": finished},
    }, {"$set": {"status": marker["effect"], "checked_at": finished, "payment_method": marker["payment_method"],
                 "receipt_origin": "owner_completed",
                 "receipt_key": digest([owner, marker["provider"], marker["reference"]]),
                 **{k: marker[k] for k in ("amount", "currency", "provider", "captured_at", "revision")}},
        "$unset": {"token": "", "lease_until": "", "reason": ""}}, session=session)
    require(result.matched_count == 1, "prospective_completed_claim_lost")


async def _known(db, owner, event):
    return await db[RECOVERIES].find_one({"_id": event, "owner": owner}, max_time_ms=1500)


async def verify_one(db, owner, event, attempt, *, expected_cutoff, verify, clock=None):
    at = clock or (lambda: datetime.now(timezone.utc))
    now, cutoff = _stamp_now(at), os.environ.get(CUTOFF)
    require(enabled() and cutoff == expected_cutoff and bool(cutoff), "prospective_activation_changed")
    await verify()
    prior = await _known(db, owner, event)
    if prior and (prior["status"] in ("posted", "already_posted") or
                  prior.get("request_id") == attempt and prior["status"] != "checking"):
        return _result(prior)
    row = await db[INBOX].find_one(_scope(owner, event, cutoff, now),
                                   {**CLAIM_FIELDS, "completed_at": 1}, max_time_ms=1500)
    if row is None:
        raced = await _known(db, owner, event)
        if raced and raced["status"] in ("posted", "already_posted"):
            return _result(raced)
        from operational_pending_payment_recovery import SUMMARY, public_receipt
        saved = await db[INBOX].find_one({"_id": event, "user_id": owner, "state": "done",
            "created_at": {"$gte": _instant(cutoff), "$lte": now}}, SUMMARY, max_time_ms=1500)
        return (public_receipt(owner, saved) if saved else None) or (_result(raced) if raced else {"status": "not_eligible"})
    token = uuid4().hex
    await verify()
    try:
        lease = await db[RECOVERIES].find_one_and_update({
            "_id": event, "owner": owner, "status": {"$nin": ["posted", "already_posted"]},
            "$or": [{"status": {"$ne": "checking"}}, {"lease_until": {"$lte": now}}],
        }, {"$set": {"status": "checking", "checked_at": now, "cutoff": cutoff,
                     "request_id": attempt, "token": token, "lease_until": now + LEASE,
                     "order_number": row["order_number"], "original_completed_at": row["completed_at"]},
            "$unset": {"reason": ""}, "$inc": {"attempts": 1}}, upsert=True, return_document=ReturnDocument.AFTER)
    except DuplicateKeyError:
        return _result(await _known(db, owner, event))
    try:
        item = {**row, "recovery_token": lease["token"], "recovery_until": lease["lease_until"]}
        proof = await acquire_claimed_capture(db, item, cutoff=cutoff, clock=at, completed_recovery=True,
                                              allow_native_partial=os.environ.get(PARTIAL_FLAG) == "1")
        proof["allow_zero_forecast"] = os.environ.get(FORECAST_FLAG) == "1"
        await _commit_acquired_capture(db, item, proof, clock=at, recovery_owner_check=verify)
    except InitialCaptureHold as error:
        reason = _reason(error)
    except HTTPException as error:
        if error.status_code in (401, 403):
            raise
        reason = "prospective_verification_unavailable"
    except Exception:
        # Commit acknowledgement may have been lost. This lease CAS cannot
        # overwrite a committed receipt or a successor's independent attempt.
        reason = "prospective_verification_unavailable"
    else:
        return _result(await _known(db, owner, event))
    await db[RECOVERIES].update_one({"_id": event, "owner": owner, "status": "checking", "token": token},
        {"$set": {"status": "held", "reason": reason, "checked_at": _stamp_now(at)},
         "$unset": {"token": "", "lease_until": ""}})
    return _result(await _known(db, owner, event))


async def page(db, owner, *, until=None, after_time=None, after_id=None, clock=None):
    """Keyset-paged, fixed upper time. Reads no signed event payload or ledger."""
    cutoff = os.environ.get(CUTOFF)
    require(enabled() and bool(cutoff), "prospective_activation_missing")
    floor, now = _instant(cutoff), _stamp_now(clock or (lambda: datetime.now(timezone.utc)))
    # Round to Mongo's datetime precision on the first page.
    upper = _instant(until) if until else now.replace(microsecond=now.microsecond // 1000 * 1000)
    if not floor <= upper <= now or bool(after_time) != bool(after_id) or after_time and not until:
        fail("operational_completed_payment_cursor_invalid", "تعذر التحقق من مؤشر الدفعة", 422)
    from operational_pending_payment_recovery import SUMMARY, saved_result
    # State can change while walking a page. Only the stable creation key is
    # anchored; an event completing mid-run remains discoverable on its page.
    predicate = {"user_id": owner, "state": {"$in": ["pending", "done"]}, "event.event": {"$in": EVENTS},
                 "created_at": {"$gte": floor, "$lte": upper},
                 "$and": [{"$or": [{"state": "pending"}, {"completed_at": {"$type": "date", "$lte": now}}]}]}
    if after_time:
        cursor_at = _instant(after_time)
        if not floor <= cursor_at <= upper:
            fail("operational_completed_payment_cursor_invalid", "مؤشر الدفعة خارج الفترة", 422)
        predicate["$or"] = [{"created_at": {"$gt": cursor_at}}, {"created_at": cursor_at, "_id": {"$gt": after_id}}]
    rows = await db[INBOX].find(predicate, SUMMARY, hint=INDEX, max_time_ms=3000).sort([("created_at", 1), ("_id", 1)]).limit(PAGE+1).to_list(PAGE+1)
    seen = rows[:PAGE]
    audits = {r["_id"]: r for r in await db[RECOVERIES].find({"owner": owner, "_id": {"$in": [r["_id"] for r in seen]}},
        max_time_ms=2000).limit(PAGE).to_list(PAGE)}
    return {"cutoff": cutoff, "until": upper.isoformat(),
            "next": {"after_time": _db_stamp(seen[-1]["created_at"]).isoformat(), "after_id": seen[-1]["_id"]}
            if len(rows) > PAGE else None,
            "rows": [{"event_id": r["_id"], "order_number": r["order_number"],
                      "state": r["state"], **saved_result(owner, r, audits.get(r["_id"]), now)} for r in seen]}
