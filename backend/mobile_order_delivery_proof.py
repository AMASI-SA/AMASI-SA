"""Read-only photo binding for the completed native delivery, never a receipt.

Tracking metadata contains an order/assignment route, not a private upload token.
The media read revalidates that binding and the saved bytes on every request.
"""
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import re
from urllib.parse import quote

from fastapi import HTTPException, Response
from pymongo.errors import PyMongoError

PROOFS = "store_delivery_delivery_proofs"
LATE = "store_delivery_late_evidence_events_v1"
MAX_BYTES = 8 * 1024 * 1024
TYPES = {"image/png", "image/jpeg", "image/webp"}


def _at(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if not isinstance(value, datetime):
        raise ValueError("delivery time unavailable")
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _valid_metadata(row):
    return (row.get("evidence_kind") == "delivery_proof" and row.get("content_type") in TYPES
            and type(row.get("size")) is int and 0 < row["size"] <= MAX_BYTES
            and isinstance(row.get("sha256"), str) and re.fullmatch(r"[0-9a-f]{64}", row["sha256"]))


def _original(assignment, proof):
    if (not _valid_metadata(proof) or proof.get("status") != "bound"
            or proof.get("assignment_id") != assignment["id"]
            or proof.get("bound_assignment_id") != assignment["id"]
            or proof.get("driver_id") != assignment["driver_id"]
            or proof.get("token") != assignment.get("delivery_proof_reference")
            or _at(proof.get("bound_at")) != _at(assignment["delivered_at"])):
        raise ValueError("delivery photo binding unavailable")
    return proof


def _late(assignment, events, proofs, owner, number, order_id):
    from accounting_shipping_native_contract import digest
    from store_delivery_late_evidence import verify_event

    if not events:
        return None
    # A saved but unreviewed late photo is not a verified absent attachment.
    approved = [row for row in events if row.get("kind") == "review" and row.get("decision") == "approved"]
    if len(approved) != 1:
        raise ValueError("late delivery photo review unavailable")
    decision = verify_event(approved[0], owner)
    attachments = [row for row in events if row.get("kind") == "attachment" and row.get("id") == decision.get("attachment_id")]
    if len(attachments) != 1:
        raise ValueError("late delivery photo attachment unavailable")
    attachment = verify_event(attachments[0], owner)
    identity = {"order_id": order_id, "order_number": number, "assignment_id": assignment["id"],
                "driver_id": assignment["driver_id"]}
    anchor = attachment.get("source", {})
    if (not isinstance(anchor, dict) or not isinstance(anchor.get("delivery_actor_source"), dict)
            or any(attachment.get(k) != v or decision.get(k) != v or anchor.get(k) != v for k, v in identity.items())
            or decision.get("attachment_seal") != attachment.get("seal")
            or attachment.get("source_hash") != digest(anchor)
            or anchor.get("original_proof_present") is not False or anchor.get("original_proof_reference")
            or _at(anchor.get("delivered_at")) != _at(assignment["delivered_at"])
            or not anchor.get("driver_account_user_id")
            or anchor.get("delivery_actor_source", {}).get("actor_id") != anchor["driver_account_user_id"]
            or _at(anchor.get("delivery_actor_source", {}).get("delivered_at")) != _at(assignment["delivered_at"])
            or any(decision.get(k) != attachment.get(k) for k in (
                "collection_id", "proof_reference", "proof_sha256", "source_hash", "uploader_id", "uploaded_at", "attached_at"))):
        raise ValueError("late delivery photo identity conflict")
    matches = proofs.get(attachment.get("proof_reference"), [])
    if len(matches) != 1:
        raise ValueError("late delivery photo artifact unavailable")
    proof = matches[0]
    if (not _valid_metadata(proof) or proof.get("origin") != "late_attachment"
            or proof.get("status") != "uploaded" or proof.get("driver_id") != assignment["driver_id"]
            or proof.get("assignment_id") != assignment["id"]
            or proof.get("sha256") != attachment.get("proof_sha256")
            or proof.get("created_at") != attachment.get("uploaded_at")
            or proof.get("created_by_account_user_id") != attachment.get("uploader_id")):
        raise ValueError("late delivery photo artifact conflict")
    return proof


async def delivery_photos(db, *, owner, number, order_id, assignments, content=False):
    """Bounded batched reads; incomplete/failed evidence never becomes absence."""
    selected = {row["id"]: row for row in assignments if row.get("id") and row.get("driver_id") and row.get("delivered_at")}
    if not selected:
        return {}
    result = {identity: {"state": "unavailable", "assignment_id": identity} for identity in selected}
    try:
        no_original = [identity for identity, row in selected.items() if not row.get("delivery_proof_reference")]
        events = await db[LATE].find({"user_id": owner, "assignment_id": {"$in": no_original},
            "kind": {"$in": ["attachment", "review"]}}).limit(401).max_time_ms(1500).to_list(401) if no_original else []
        late_complete = len(events) <= 400
        event_groups = defaultdict(list)
        for event in events[:400]:
            event_groups[event.get("assignment_id")].append(event)
        tokens = {row["delivery_proof_reference"] for row in selected.values() if row.get("delivery_proof_reference")}
        tokens.update(row["proof_reference"] for row in events[:400] if isinstance(row.get("proof_reference"), str))
        records = await db[PROOFS].find({"user_id": owner, "token": {"$in": sorted(tokens)}},
            None if content else {"content": 0}).limit(len(tokens) * 2 + 1).max_time_ms(1500).to_list(len(tokens) * 2 + 1) if tokens else []
        by_token = defaultdict(list)
        for row in records:
            by_token[row.get("token")].append(row)
        for identity, assignment in selected.items():
            try:
                original = assignment.get("delivery_proof_reference")
                if original:
                    matches = by_token.get(original, [])
                    if len(matches) != 1:
                        raise ValueError("delivery photo missing or ambiguous")
                    proof = _original(assignment, matches[0])
                else:
                    if not late_complete:
                        raise ValueError("delivery photo history incomplete")
                    proof = _late(assignment, event_groups.get(identity, []), by_token, owner, number, order_id)
                if proof is None:
                    result[identity]["state"] = "absent"
                else:
                    result[identity].update(state="available", path=f"/mobile/order-tracking/{number}/delivery-proof/{quote(identity, safe='')}")
                    if content:
                        result[identity]["_record"] = proof
            except (ValueError, TypeError, KeyError, HTTPException):
                pass
    except (PyMongoError, ValueError, TypeError, KeyError):
        pass
    return result


def image_response(record):
    try:
        raw = record.get("content")
        if not isinstance(raw, (bytes, bytearray, memoryview)) or not 0 < len(raw) <= MAX_BYTES:
            raise ValueError("delivery photo bytes unavailable")
        data = bytes(raw)
        detected = ("image/png" if data.startswith(b"\x89PNG\r\n\x1a\n") else
                    "image/jpeg" if data.startswith(b"\xff\xd8\xff") else
                    "image/webp" if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP" else None)
        if (not _valid_metadata(record) or not 0 < len(data) <= MAX_BYTES or record["size"] != len(data)
                or detected != record["content_type"] or hashlib.sha256(data).hexdigest() != record["sha256"]):
            raise ValueError("delivery photo bytes conflict")
    except (ValueError, TypeError, KeyError):
        raise HTTPException(409, detail={"code": "mobile_delivery_proof_unavailable"}) from None
    return Response(content=data, media_type=detected,
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})
