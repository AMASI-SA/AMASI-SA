"""Separate immutable owner approval of a MANUAL unpaid Salla order.

This is never evidence of an inbound WhatsApp customer message, nor of a
received payment. The authenticated owner-only adapter is the sole writer.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta, timezone

MANUAL_INBOX = "mezan-manual-owner-v1"
MANUAL_CHANNEL = "mezan_manual_owner_v1"
MANUAL_SOURCE = "mezan_owner_unpaid_creation_approval_v1"


class ManualApprovalDenied(ValueError):
    pass


def manual_context_matches(quote, *, owner_id, intent_id):
    return (
        isinstance(quote, dict)
        and quote.get("confirmation_channel") == MANUAL_CHANNEL
        and quote.get("user_id") == owner_id
        and quote.get("intent_id") == intent_id
        and quote.get("inbox_id") == MANUAL_INBOX
        and quote.get("conversation_id") == intent_id
        and quote.get("prepared_by") == owner_id
        and quote.get("source_contact_id") is None
        and quote.get("source_message_id") is None
        and quote.get("carrier_selection_mode") == "company_identity"
        and type(quote.get("version")) is int and quote["version"] > 0
        and type(quote.get("quote_ref")) is str
        and re.fullmatch(r"quote\.[0-9a-f]{32}", quote["quote_ref"]) is not None
        and type(quote.get("payload_digest")) is str
        and re.fullmatch(r"[0-9a-f]{64}", quote["payload_digest"]) is not None
    )


def _identity(quote, owner_id, intent_id):
    return {
        "user_id": owner_id, "actor_id": owner_id, "intent_id": intent_id,
        "inbox_id": MANUAL_INBOX, "conversation_id": intent_id,
        "payload_digest": quote["payload_digest"],
        "quote_ref": quote["quote_ref"], "quote_version": quote["version"],
        "source": MANUAL_SOURCE, "owner_approved": True,
        "unpaid_creation_only": True, "payment_confirmed": False,
        **({"receipt_ref": quote["receipt_ref"],
            "receipt_source_fingerprint": quote["receipt_source_fingerprint"]}
           if quote.get("receipt_origin") == "manual" else {}),
    }


def _proof_key(owner_id, intent_id):
    # Share the existing unique confirmation namespace, not a second approval
    # for the same merchant/intent. A different channel must never be replayed.
    return hashlib.sha256(
        f"assisted-confirmation:{owner_id}:{intent_id}".encode("utf-8")
    ).hexdigest()


def _allowed_manual_pricing(quote, mode):
    return (mode == "salla_post_create" and quote.get("receipt_origin") is None
            or (mode == "salla_bank_review" and quote.get("receipt_origin") == "manual"
                and quote.get("receipt_screening_policy") == "receipt_amount_visible_v1"
                and quote.get("receipt_beneficiary_verified") is False))


def manual_approval_valid(confirmation, quote, *, owner_id, intent_id, now):
    from .service import _utc, _is_verified_quote, quote_pricing_mode

    if not manual_context_matches(quote, owner_id=owner_id, intent_id=intent_id):
        return False
    if (not _allowed_manual_pricing(quote, quote_pricing_mode(quote))
            or not _is_verified_quote(
                quote, digest=quote.get("payload_digest"), user_id=owner_id,
                intent_id=intent_id, inbox_id=MANUAL_INBOX,
                conversation_id=intent_id, now=now,
            ) or not isinstance(confirmation, dict)
            or confirmation.get("_id") != _proof_key(owner_id, intent_id)):
        return False
    if any(confirmation.get(k) != v for k, v in _identity(quote, owner_id, intent_id).items()):
        return False
    if confirmation.get("approval_ref") != "manual." + confirmation["_id"]:
        return False
    if ("message_id" in confirmation or "source_contact_id" in confirmation
            or confirmation.get("owner_approved") is not True
            or confirmation.get("unpaid_creation_only") is not True
            or confirmation.get("payment_confirmed") is not False):
        return False
    approved = _utc(confirmation.get("approved_at"))
    verified = _utc(quote.get("verified_at"))
    return bool(approved and verified and verified <= approved <= now
                and now - approved <= timedelta(minutes=10))


async def persist_manual_owner_approval(
    db, *, owner_id, actor_id, intent_id, quote_ref, quote_digest, quote_version,
    authorize_unpaid_creation, now=None,
):
    from .service import _is_verified_quote, quote_pricing_mode, intent_storage_id

    moment = now or datetime.now(timezone.utc)
    if (not owner_id or actor_id != owner_id or authorize_unpaid_creation is not True
            or type(quote_version) is not int or quote_version < 1
            or moment.tzinfo is None):
        raise ManualApprovalDenied("manual_owner_approval_required")
    intent_storage_id(owner_id, intent_id)
    quote = await db.salla_ai_order_quotes.find_one({
        "user_id": owner_id, "intent_id": intent_id,
        "inbox_id": MANUAL_INBOX, "conversation_id": intent_id,
        "quote_ref": quote_ref,
    })
    if (not manual_context_matches(quote, owner_id=owner_id, intent_id=intent_id)
            or not _allowed_manual_pricing(quote, quote_pricing_mode(quote))
            or quote.get("version") != quote_version
            or not _is_verified_quote(
                quote, digest=quote_digest, user_id=owner_id, intent_id=intent_id,
                inbox_id=MANUAL_INBOX, conversation_id=intent_id, now=moment,
            )):
        raise ManualApprovalDenied("manual_quote_not_verified")
    key = _proof_key(owner_id, intent_id)
    identity = _identity(quote, owner_id, intent_id)
    record = {"_id": key, **identity, "approval_ref": "manual." + key,
              "approved_at": moment, "created_at": moment}
    try:
        await db.salla_ai_order_confirmations.insert_one(record)
    except Exception:
        previous = await db.salla_ai_order_confirmations.find_one({"_id": key})
        if previous is None:
            raise
        if not manual_approval_valid(previous, quote, owner_id=owner_id,
                                     intent_id=intent_id, now=moment):
            raise ManualApprovalDenied("incompatible_manual_approval_replay")
        record = previous
    return {"state": "owner_approval_recorded", "approval_ref": record["approval_ref"]}
