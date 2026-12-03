"""Persist a STRICTLY preliminary bank-transfer receipt screening result.

Only a signed, canonically verified Chatwoot current customer message
(text, image or file) can submit private extraction *candidates*. Mezan independently compares candidate
beneficiary IBAN/name to an active Salla store receiving bank. Neither this
module nor the model verifies money arrived in the merchant's bank.

Only redacted metadata and HMAC fingerprints are persisted. Raw attachment
stays in private Chatwoot; raw IBAN/reference never stored in this ledger.
"""

from __future__ import annotations

import hashlib
import hmac
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Awaitable, Callable

from .bank_receipt_review import (
    ReceiptVisibleFields, ReceiptAppearanceDenied, inspect_visible_bank_receipt,
)
from .bank_source import read_active_salla_payment_bank
from .bank_receipt_retention import (
    require_bank_receipt_retention, RECEIPT_EVIDENCE_AGE, RECEIPT_REF_AGE,
)
from .service import intent_storage_id
from .bank_receipt_source import CLASSIFICATION_STATE, CLASSIFICATION_POLICY, classified_receipt_valid
from .bank_receipt_review import _money


class BankReceiptStageDenied(ValueError):
    pass


def _digest(secret: bytes, owner: str, bank_id: int, ref: str) -> str:
    if not isinstance(secret, bytes) or len(secret) < 32:
        raise BankReceiptStageDenied("bank_receipt_fingerprint_secret_missing")
    if not owner or not isinstance(ref, str) or not ref.strip():
        raise BankReceiptStageDenied("bank_receipt_reference_unavailable")
    body = f"{owner}\x00{bank_id}\x00{ref.strip().upper()}".encode("utf-8")
    return hmac.new(secret, body, hashlib.sha256).hexdigest()


async def stage_bank_receipt(
    db: Any, *,
    user_id: str,
    intent_id: str,
    account_id: int, inbox_id: int, conversation_id: int,
    contact_id: int, message_id: int, attachment_id: int,
    source_id_sha256: str,
    selected_bank_id: int,
    visible: ReceiptVisibleFields,
    reference_secret: bytes,
    bank_reader: Callable[..., Awaitable[dict]] = read_active_salla_payment_bank,
    enabled: bool = False,
    source_kind: str = "image",
    now: datetime | None = None,
) -> dict:
    """Store first plausible receipt once, no Salla POST and never mark paid."""
    if not enabled:
        raise BankReceiptStageDenied("bank_receipt_review_disabled")
    if (not user_id or not all(type(x) is int and x > 0 for x in (
            account_id, inbox_id, conversation_id, contact_id, message_id,
            selected_bank_id,
        )) or source_kind not in ("image", "file", "text")
            or type(attachment_id) is not int
            or (source_kind == "text" and attachment_id != 0)
            or (source_kind != "text" and attachment_id <= 0)
            or not isinstance(source_id_sha256, str)
            or len(source_id_sha256) != 64
            or any(c not in "0123456789abcdef" for c in source_id_sha256)):
        raise BankReceiptStageDenied("canonical_customer_image_source_required")
    intent_storage_id(user_id, intent_id)
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        raise BankReceiptStageDenied("trusted_receipt_clock_required")
    moment = moment.astimezone(timezone.utc)
    # Fail closed before any bank lookup or customer-source write when the
    # approved Mongo TTL indexes are missing. Purge timestamps alone do not
    # delete temporary receipt evidence.
    await require_bank_receipt_retention(db)

    # Amount shown in a screenshot is a claim, NOT money received.
    # This bank read is scoped to the merchant's installed Salla payments.read.
    source = await bank_reader(db, user_id, selected_bank_id)
    assessment = inspect_visible_bank_receipt(
        visible, salla_bank=source, checked_at=moment, now=moment,
    )
    if assessment["state"] != "appearance_plausible":
        return {
            "state": "needs_customer_clarification",
            "issues": assessment["flags"],
            "bank_credit_confirmed": False,
            "paid": False,
            "order_created": False,
        }
    reference = visible.transfer_reference
    reference_hash = _digest(reference_secret, user_id, selected_bank_id, reference)
    key = hashlib.sha256(
        f"bank-receipt:{user_id}:{intent_id}".encode("utf-8")
    ).hexdigest()
    amount_sar = assessment["receipt_amount_sar"]
    core = {
        "user_id": user_id, "intent_id": intent_id,
        "account_id": account_id, "inbox_id": str(inbox_id),
        "conversation_id": str(conversation_id),
        "source_contact_id": contact_id, "source_message_id": message_id,
        "source_attachment_id": attachment_id,
        "source_kind": source_kind,
        "source_id_sha256": source_id_sha256,
        "bank_id": selected_bank_id,
        "reference_fingerprint": reference_hash,
        "receipt_amount_sar": amount_sar,
    }
    record = {
        "_id": key, **core,
        "state": "appearance_plausible",
        "source": "chatwoot_verified_" + source_kind + "_bank_receipt_v1",
        "credit_received": False, "staff_review_required": True,
        "created_at": moment, "expires_at": moment + timedelta(hours=2),
        "purge_after": moment + RECEIPT_EVIDENCE_AGE,
    }

    # HMAC transfer reference reuse fence avoids attaching the same receipt
    # to multiple order intents, without storing its full reference.
    unique = {
        "_id": reference_hash, "user_id": user_id,
        "intent_id": intent_id, "bank_id": selected_bank_id,
        "purge_after": moment + RECEIPT_REF_AGE,
    }
    try:
        await db.salla_ai_bank_receipt_refs.insert_one(unique)
    except Exception:
        prior = await db.salla_ai_bank_receipt_refs.find_one({
            "_id": reference_hash,
        })
        if not isinstance(prior, dict) or prior.get("user_id") != user_id or (
                prior.get("intent_id") != intent_id or
                prior.get("bank_id") != selected_bank_id):
            raise BankReceiptStageDenied("receipt_reference_already_claimed")

    try:
        await db.salla_ai_bank_receipt_evidence.insert_one(record)
    except Exception:
        prior = await db.salla_ai_bank_receipt_evidence.find_one({"_id": key})
        if not isinstance(prior, dict) or any(
            prior.get(k) != v for k,v in core.items()
        ):
            raise BankReceiptStageDenied("conflicting_receipt_on_same_intent")
        expiry = prior.get("expires_at")
        if not isinstance(expiry, datetime):
            raise BankReceiptStageDenied("receipt_record_expiration_missing")
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=timezone.utc)
        if expiry <= moment:
            raise BankReceiptStageDenied("receipt_evidence_expired")
    return {
        "state": "appearance_plausible",
        "receipt_ref": "receipt." + key[:32],
        "receipt_amount_sar": amount_sar,
        "bank_credit_confirmed": False,
        "paid": False,
        "staff_review_required": True,
        "order_created": False,
    }


async def stage_classified_bank_receipt(
    db: Any, *, user_id: str, action, reference_secret: bytes,
    enabled: bool = False, now: datetime | None = None,
) -> dict:
    """Owner policy: actual receipt + visible amount, then UNPAID review.

    The signed native worker supplies an original attachment and a displayed
    positive amount. No bank/beneficiary/reference lookup or other-order
    receipt reuse search. The amount is a customer claim; no actual credit,
    payment, fulfillment or accounting authority is granted here.
    """
    from .bank_receipt_action import SignedBankReceiptClassification

    if enabled is not True or not isinstance(action, SignedBankReceiptClassification):
        raise BankReceiptStageDenied("bank_receipt_classification_disabled")
    if (not user_id or type(reference_secret) is not bytes or len(reference_secret) < 32):
        raise BankReceiptStageDenied("bank_receipt_fingerprint_secret_missing")
    intent_storage_id(user_id, action.intent_id)
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        raise BankReceiptStageDenied("trusted_receipt_clock_required")
    moment = moment.astimezone(timezone.utc)
    if action.readable is not True or action.bank_transfer_shown is not True:
        return {"state": "needs_customer_clarification",
                "issues": ["receipt_not_legible_as_bank_transfer"],
                "bank_credit_confirmed": False, "paid": False, "order_created": False}
    amount = _money(action.amount)
    if amount is None:
        return {"state": "needs_customer_clarification",
                "issues": ["receipt_amount_not_visible"],
                "bank_credit_confirmed": False, "paid": False, "order_created": False}
    await require_bank_receipt_retention(db)
    # Bind the evidence to THIS intent only. This is not a cross-order
    # uniqueness fence; the owner explicitly removed that business check.
    scope = (user_id, action.intent_id, action.account_id, action.inbox_id,
             action.conversation_id, action.source_message_id, action.source_attachment_id)
    body = ("bank-receipt-intent-v1\x00" + "\x00".join(map(str, scope))).encode()
    fingerprint = hmac.new(reference_secret, body, hashlib.sha256).hexdigest()
    key = hashlib.sha256(
        f"bank-receipt:{user_id}:{action.intent_id}".encode("utf-8")
    ).hexdigest()
    # A non-SAR or unknown currency is not converted or called SAR.
    currency = action.currency.upper() if (
        isinstance(action.currency, str) and len(action.currency) == 3
        and action.currency.isascii() and action.currency.isalpha()
    ) else None
    core = {
        "user_id": user_id, "intent_id": action.intent_id,
        "account_id": action.account_id, "inbox_id": str(action.inbox_id),
        "conversation_id": str(action.conversation_id),
        "source_contact_id": action.source_contact_id,
        "source_message_id": action.source_message_id,
        "source_attachment_id": action.source_attachment_id,
        "source_kind": action.source_kind, "source_id_sha256": action.source_id_sha256,
        "receipt_source_fingerprint": fingerprint,
        "receipt_screening_policy": CLASSIFICATION_POLICY,
        "bank_id": None, "reference_fingerprint": None,
        "receipt_amount_sar": f"{amount:.2f}" if currency == "SAR" else None,
        "receipt_visible_amount": f"{amount:.2f}", "receipt_visible_currency": currency,
        "beneficiary_verified": False, "bank_transfer_shown": True,
    }
    record = {
        "_id": key, **core, "state": CLASSIFICATION_STATE,
        "source": f"chatwoot_classified_{action.source_kind}_bank_receipt_v1",
        "credit_received": False, "staff_review_required": True,
        "created_at": moment, "expires_at": moment + timedelta(hours=2),
        "purge_after": moment + RECEIPT_EVIDENCE_AGE,
    }
    try:
        await db.salla_ai_bank_receipt_evidence.insert_one(record)
    except Exception:
        prior = await db.salla_ai_bank_receipt_evidence.find_one({"_id": key})
        if (not classified_receipt_valid(prior)
                or any(prior.get(k) != v for k, v in core.items())):
            raise BankReceiptStageDenied("conflicting_receipt_on_same_intent") from None
        expiry = prior.get("expires_at")
        if not isinstance(expiry, datetime):
            raise BankReceiptStageDenied("receipt_record_expiration_missing")
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=timezone.utc)
        if expiry <= moment:
            raise BankReceiptStageDenied("receipt_evidence_expired")
    return {"state": CLASSIFICATION_STATE, "receipt_ref": "receipt." + key[:32],
            "receipt_screening_policy": CLASSIFICATION_POLICY,
            "beneficiary_verified": False, "bank_credit_confirmed": False,
            "paid": False, "staff_review_required": True, "order_created": False}
