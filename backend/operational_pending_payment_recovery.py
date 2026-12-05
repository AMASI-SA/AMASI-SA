"""Verify one due pending inbox event on owner request, without invoking order sync or legacy posting."""
import asyncio
import os
from datetime import datetime, timezone

from fastapi import HTTPException

from operational_balance_store import digest
from operational_completed_payment_recovery import (EVENTS, RECOVERIES, _known, _reason, _result, require_signed_update)
from operational_payment_direct_provider import InitialCaptureHold, _instant
from operational_payment_prospective_capture_plan import require
from operational_payment_prospective_capture_source import INBOX, _db_stamp, _stamp_now, event_scope
from operational_payment_prospective_capture_writer import CUTOFF, MARKER, enabled, post_claimed_full_capture
from salla_integration.payment_update_inbox import PROSPECTIVE_HOLD, _claim_filter, claim_due_payment, retry_fields

SUMMARY = {"user_id": 1, "state": 1, "order_number": 1, "created_at": 1, MARKER: 1,
           "lease_until": 1, "next_attempt_at": 1, "claim": 1, PROSPECTIVE_HOLD: 1, "manual_payment_check": 1}


def public_receipt(owner, row):
    marker = row.get(MARKER)
    if not isinstance(marker, dict) or row.get("state") != "done":
        return None
    if not (marker.get("schema") == 1 and marker.get("event_ref") == row["_id"]
            and marker.get("order_number") == row["order_number"] and marker.get("status") == "posted"
            and marker.get("effect") in ("posted", "already_posted") and marker.get("currency") == "SAR"
            and all(isinstance(marker.get(k), str) and marker[k] for k in ("reference","provider","amount","captured_at"))
            and type(marker.get("revision")) is int):
        return {"status": "worker_receipt", "reason": "prospective_receipt_requires_review"}
    return {"status": marker["effect"], "receipt_origin": "worker",
            "receipt_key": digest([owner, marker["provider"], marker["reference"]]),
            "payment_method": marker.get("payment_method") or
                              ("salla_unspecified" if marker["provider"] == "salla" else marker["provider"]),
            **{k: marker[k] for k in ("provider","amount","currency","captured_at","revision")}}


def saved_result(owner, row, audit, now):
    if audit and audit["status"] in ("posted", "already_posted"):
        return _result(audit)
    if not row:
        return {"status": "not_eligible"}
    receipt = public_receipt(owner, row)
    if receipt:
        return receipt
    if row["state"] == "done":
        return _result(audit)
    if row["state"] != "pending" or MARKER in row:
        return {"status": "not_eligible"}
    hold = row.get(PROSPECTIVE_HOLD) or {}
    result = {"status": "held", "reason": _reason(hold["reason"])} if hold.get("reason") else {"status": "not_checked"}
    if not all(isinstance(row.get(k), datetime) for k in ("lease_until", "next_attempt_at")):
        return {"status": "not_eligible", "reason": "prospective_retry_clock_invalid"}
    if _db_stamp(row["lease_until"]) > now:
        return {"status": "checking", "retry_at": _db_stamp(row["lease_until"]).isoformat()}
    if _db_stamp(row["next_attempt_at"]) > now:
        return {**result, "status": "retry_scheduled", "retry_at": _db_stamp(row["next_attempt_at"]).isoformat()}
    return result


async def save_pending_receipt(db, item, marker, finished, session):
    # Receipt is durably published alongside the regular worker's exact marker.
    # This audit survives the inbox TTL. No financial amount originates here.
    attempt = item["manual_payment_check"]
    require(attempt["claim"] == item["claim"], "prospective_claim_lost")
    facts = {"status": marker["effect"], "receipt_key": digest([item["user_id"],marker["provider"],marker["reference"]]),
             "receipt_origin": "owner_pending", "request_id": attempt["request_id"], "checked_at": finished,
             "order_number": item["order_number"], **{k: marker[k] for k in (
                 "payment_method","provider","amount","currency","captured_at","revision")}}
    await db[RECOVERIES].update_one({"_id": item["_id"], "owner": item["user_id"],
        "status": {"$nin": ["posted", "already_posted"]}}, {"$set": facts}, upsert=True, session=session)


async def verify_pending(db, owner, event, attempt, *, expected_cutoff, verify, clock=None):
    clock = clock or (lambda: datetime.now(timezone.utc))
    now, cutoff = _stamp_now(clock), os.environ.get(CUTOFF)
    require(enabled() and bool(cutoff) and expected_cutoff == cutoff, "prospective_activation_changed")
    scope = {"_id": event, "user_id": owner, "event.event": {"$in": EVENTS},
             "created_at": {"$gte": _instant(cutoff), "$lte": now}}

    async def current():
        row = await db[INBOX].find_one(scope, SUMMARY, max_time_ms=1500)
        audit = await _known(db, owner, event)
        outcome = saved_result(owner, row, audit, _stamp_now(clock))
        if row and row["state"] == "done" and not row.get(MARKER) and outcome["status"] == "not_checked":
            return {"status": "not_eligible", "reason": "prospective_completed_without_receipt"}
        return outcome

    await verify()
    item = await claim_due_payment(db, now, scope=scope, request_id=attempt)
    if not item:
        return await current()
    auth_error = None
    try:
        event_scope(item, cutoff=cutoff, at=now)
        require_signed_update(item, now)
        result = await asyncio.wait_for(post_claimed_full_capture(db, item, clock=clock,
            pending_owner_check=verify, expected_cutoff=cutoff), timeout=50)
        if result["status"] in ("posted", "already_posted"):
            return await current()
        reason = {"disabled":"prospective_activation_changed",
                  "not_applicable":"prospective_payment_not_applicable"}.get(result["status"]) or _reason(result.get("reason"))
    except InitialCaptureHold as exc:
        reason = _reason(exc)
    except HTTPException as exc:
        if exc.status_code in (401,403):
            auth_error = exc
        reason = "prospective_owner_scope_changed" if auth_error else "prospective_verification_unavailable"
    except TimeoutError:
        reason = "prospective_acquisition_timeout"
    except Exception:
        reason = "prospective_verification_unavailable"
    finished = _stamp_now(clock)
    await db[INBOX].update_one(_claim_filter(item, item["claim"]), {"$set": {
        **retry_fields(item, finished, "pending"), PROSPECTIVE_HOLD: {"reason": reason},
        "manual_payment_check.checked_at": finished}})
    if auth_error is not None:
        raise auth_error
    return await current()
