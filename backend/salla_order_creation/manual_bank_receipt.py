"""Manual owner receipt staging: encrypted attachment, visible amount, no payment.

This is separate from Chatwoot original attachment references. Never fabricate
Chatwoot IDs or expose the receipt to a general model. A manual upload uses
the existing private receipt evidence retention policy (seven days).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
from datetime import datetime, timedelta, timezone

from .bank_receipt_review import _money
from .bank_receipt_retention import require_bank_receipt_retention, RECEIPT_EVIDENCE_AGE
from .bank_receipt_source import CLASSIFICATION_POLICY, CLASSIFICATION_STATE, manual_receipt_valid
from .manual_confirmation import MANUAL_INBOX
from .private_fields import _fernet_from_env

MAX_RECEIPT_BYTES = 4 * 1024 * 1024
MIMES = frozenset({"image/jpeg", "image/png", "image/webp", "application/pdf"})
MANUAL_ID = re.compile(r"manual-[0-9a-f]{32}\Z", re.ASCII)


class ManualReceiptDenied(ValueError):
    pass


def manual_bank_pilot_enabled(owner_id):
    return (bool(owner_id)
            and owner_id == (os.environ.get("MEZAN_ASSISTED_SALLA_OWNER_ID") or "").strip()
            and all(os.environ.get(flag, "0") == "1" for flag in (
                "MEZAN_MANUAL_SALLA_ORDER_PILOT_ENABLED",
                "MEZAN_MANUAL_SALLA_BANK_PILOT_ENABLED",
                "MEZAN_ASSISTED_SALLA_BANK_REVIEW_READ_ENABLED",
            )))


def _supported(mime, content):
    if type(content) is not bytes or not 0 < len(content) <= MAX_RECEIPT_BYTES:
        return False
    if mime == "image/jpeg":
        return content.startswith(b"\xff\xd8\xff") and content.endswith(b"\xff\xd9")
    if mime == "image/png":
        return content.startswith(b"\x89PNG\r\n\x1a\n")
    if mime == "image/webp":
        return len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP"
    if mime == "application/pdf":
        return content.startswith(b"%PDF-") and b"%%EOF" in content[-2048:]
    return False


async def read_manual_receipt_body(request):
    """Bound the raw upload while streaming, including chunked requests."""
    if request.headers.get("content-encoding") not in (None, "", "identity"):
        raise ManualReceiptDenied("unsupported_receipt_encoding")
    size = request.headers.get("content-length")
    if size is not None and (not re.fullmatch(r"[0-9]{1,8}", size)
                             or not 0 < int(size) <= MAX_RECEIPT_BYTES):
        raise ManualReceiptDenied("receipt_upload_size_invalid")
    body = bytearray()
    async def receive():
        async for chunk in request.stream():
            if type(chunk) is not bytes or len(body) + len(chunk) > MAX_RECEIPT_BYTES:
                raise ManualReceiptDenied("receipt_upload_size_invalid")
            body.extend(chunk)
    try:
        await asyncio.wait_for(receive(), timeout=30)
    except asyncio.TimeoutError:
        raise ManualReceiptDenied("receipt_upload_timeout") from None
    if size is not None and len(body) != int(size):
        raise ManualReceiptDenied("receipt_upload_size_invalid")
    return bytes(body)


def _header(owner_id, intent_id, mime, amount, currency):
    return {"owner_id": owner_id, "intent_id": intent_id,
            "mime": mime, "amount": amount, "currency": currency}


def _seal(owner_id, intent_id, mime, amount, currency, content):
    try:
        header = json.dumps(_header(owner_id, intent_id, mime, amount, currency),
                            separators=(",", ":"), sort_keys=True).encode()
        return _fernet_from_env().encrypt(header + b"\n" + content)
    except Exception:
        raise ManualReceiptDenied("receipt_encryption_unavailable") from None


def open_manual_receipt(record, *, owner_id, intent_id):
    if (not manual_receipt_valid(record) or record.get("user_id") != owner_id
            or record.get("intent_id") != intent_id):
        raise ManualReceiptDenied("manual_receipt_scope_invalid")
    try:
        encrypted = record["encrypted_receipt"]
        if hashlib.sha256(encrypted).hexdigest() != record["receipt_source_fingerprint"]:
            raise ValueError("receipt digest")
        header, content = _fernet_from_env().decrypt(encrypted).split(b"\n", 1)
        meta = _header(owner_id, intent_id, record["receipt_mime"],
                       record["receipt_visible_amount"], record.get("receipt_visible_currency"))
        if json.loads(header) != meta or not _supported(meta["mime"], content):
            raise ValueError("receipt scope")
        return meta["mime"], content
    except Exception:
        raise ManualReceiptDenied("manual_receipt_unavailable") from None


async def stage_manual_bank_receipt(db, *, owner_id, intent_id, mime, content,
                                    amount, currency=None, enabled=False, now=None):
    """Authenticated owner attests this is an original receipt with visible amount."""
    if (enabled is not True or not owner_id or type(intent_id) is not str
            or not MANUAL_ID.fullmatch(intent_id)):
        raise ManualReceiptDenied("manual_bank_receipt_disabled")
    amount = _money(amount)
    if amount is None or mime not in MIMES or not _supported(mime, content):
        raise ManualReceiptDenied("receipt_and_visible_amount_required")
    amount = f"{amount:.2f}"
    if currency is not None:
        if type(currency) is not str or not re.fullmatch(r"[A-Z]{3}", currency):
            raise ManualReceiptDenied("receipt_currency_invalid")
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        raise ManualReceiptDenied("receipt_clock_invalid")
    await require_bank_receipt_retention(db)
    key = hashlib.sha256(f"bank-receipt:{owner_id}:{intent_id}".encode()).hexdigest()
    cipher = _seal(owner_id, intent_id, mime, amount, currency, content)
    record = {
        "_id": key, "user_id": owner_id, "intent_id": intent_id,
        "inbox_id": MANUAL_INBOX, "conversation_id": intent_id,
        "source_contact_id": None, "source_message_id": None, "source_attachment_id": None,
        "account_id": None, "source_kind": "file" if mime == "application/pdf" else "image",
        "source": "mezan_manual_amount_receipt_v1", "receipt_origin": "manual",
        "state": CLASSIFICATION_STATE, "receipt_screening_policy": CLASSIFICATION_POLICY,
        "receipt_visible_amount": amount, "receipt_visible_currency": currency,
        "receipt_amount_sar": amount if currency == "SAR" else None,
        "bank_id": None, "reference_fingerprint": None,
        "bank_transfer_shown": True, "beneficiary_verified": False,
        "credit_received": False, "staff_review_required": True,
        "receipt_mime": mime, "encrypted_receipt": cipher,
        "receipt_source_fingerprint": hashlib.sha256(cipher).hexdigest(),
        "created_at": moment, "expires_at": moment + timedelta(hours=2),
        "purge_after": moment + RECEIPT_EVIDENCE_AGE,
    }
    try:
        await db.salla_ai_bank_receipt_evidence.insert_one(record)
    except Exception:
        prior = await db.salla_ai_bank_receipt_evidence.find_one({"_id": key})
        if prior is None:
            raise
        if (not manual_receipt_valid(prior)
                or prior.get("receipt_visible_amount") != amount
                or prior.get("receipt_visible_currency") != currency
                or open_manual_receipt(prior, owner_id=owner_id, intent_id=intent_id) != (mime, content)):
            raise ManualReceiptDenied("manual_receipt_intent_conflict") from None
        expiry = prior.get("expires_at")
        if not isinstance(expiry, datetime) or (expiry.replace(tzinfo=timezone.utc) if expiry.tzinfo is None else expiry) <= moment:
            raise ManualReceiptDenied("receipt_evidence_expired")
    return {"state": "receipt_saved_for_review", "receipt_ref": "receipt." + key[:32],
            "paid": False, "bank_credit_confirmed": False, "order_created": False}


async def read_manual_review_attachment(db, *, owner_id, intent_id):
    """Only after the canonical bank-review ACL and a real pending review case."""
    if type(intent_id) is not str or not MANUAL_ID.fullmatch(intent_id):
        raise ManualReceiptDenied("manual_receipt_scope_invalid")
    case = await db.salla_ai_bank_staff_reviews.find_one({
        "user_id": owner_id, "intent_id": intent_id,
        "receipt_origin": "manual", "review_state": "awaiting_staff_bank_verification",
        "paid": False, "bank_credit_confirmed": False, "fulfillment_eligible": False,
    })
    if not isinstance(case, dict):
        raise ManualReceiptDenied("manual_receipt_unavailable")
    record = await db.salla_ai_bank_receipt_evidence.find_one({
        "user_id": owner_id, "intent_id": intent_id, "receipt_origin": "manual",
        "receipt_source_fingerprint": case.get("receipt_source_fingerprint"),
    })
    if (not isinstance(record, dict)
            or not isinstance(record.get("purge_after"), datetime)):
        raise ManualReceiptDenied("manual_receipt_unavailable")
    purge = record["purge_after"]
    if (purge.replace(tzinfo=timezone.utc) if purge.tzinfo is None else purge) <= datetime.now(timezone.utc):
        raise ManualReceiptDenied("manual_receipt_unavailable")
    return open_manual_receipt(record, owner_id=owner_id, intent_id=intent_id)
