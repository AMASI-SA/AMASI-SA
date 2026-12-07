"""Conservative confirmed-order execution for Mezan -> Salla.

Only a trusted Mezan quote AND an independently persisted WhatsApp customer
confirmation authorize POST. This module does not create either proof record;
their producer must be integrated and audited separately. Feature flag defaults
OFF and AI never receives a Salla token. No payment-link generation.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Awaitable, Callable

from .discounts import BOUND, applied_discount
from .payload import PendingOrder, build_pending_order_payload
from .bank_receipt_review import bank_pending_payload
from .bank_receipt_source import (
    bank_receipt_source_kind, classified_receipt_valid, load_pending_receipt, CLASSIFICATION_POLICY,
    manual_receipt_valid,
)
from .bank_staff_review import BankReviewDenied, ensure_staff_bank_review
from .manual_confirmation import MANUAL_CHANNEL, MANUAL_INBOX, manual_context_matches, manual_approval_valid

PostSalla = Callable[..., Awaitable[dict[str, Any]]]
_INTENT_RE = re.compile(r"^[a-zA-Z0-9_-]{8,100}$")
_PROOF_MAX_AGE = timedelta(minutes=30)


class CreationDenied(Exception):
    def __init__(self, code: str, status_code: int = 409):
        self.code = code
        self.status_code = status_code
        super().__init__(code)


def order_digest(order: PendingOrder) -> str:
    # Stable digest of only allowlisted Salla fields. Never log raw payloads.
    payload = build_pending_order_payload(order)
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def intent_storage_id(user_id: str, intent_id: str) -> str:
    if not user_id or not _INTENT_RE.fullmatch(intent_id or ""):
        raise CreationDenied("invalid_intent_id", 422)
    return hashlib.sha256(f"{user_id}\n{intent_id}".encode("utf-8")).hexdigest()


def _utc(value: Any) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        # MongoDB stores BSON datetime in UTC and the default Motor codec
        # returns UTC-naive values. Treat ONLY database proof timestamps as
        # UTC; external timestamps are never accepted by this method.
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def quote_pricing_mode(quote: dict | None) -> str | None:
    """Identify the explicitly server-owned checkout pricing contract.

    Full quote: customer accepted an authoritative SAR amount before creation.
    Post-create Salla: customer approved only creation of an UNPAID electronic
    order, and Salla owns the final total shown with its checkout link.
    Neither contract grants the AI permission to mark a payment collected.
    """
    if not isinstance(quote, dict):
        return None
    if (quote.get("source") == "mezan_authoritative_quote_v1"
            and quote.get("state") == "verified"
            and all(quote.get(k) is True for k in (
                "products_verified", "shipping_verified", "pricing_verified",
                "payment_methods_verified",
            ))):
        try:
            price = Decimal(str(quote.get("total_sar") or "0"))
        except (InvalidOperation, TypeError, ValueError):
            return None
        if (price.is_finite() and price > 0
                and price.as_tuple().exponent >= -2):
            return "preverified"
        return None

    if (quote.get("source") == "mezan_verified_unpaid_order_intent_v1"
            and quote.get("state") == "authorized_for_pending_creation"
            and quote.get("post_create_salla_total") is True
            and quote.get("pricing_verified") is False
            and quote.get("shipping_price_verified") is False
            and quote.get("online_only") is True
            and quote.get("total_sar") is None
            and all(quote.get(k) is True for k in (
                "products_verified", "carrier_eligibility_verified",
                "payment_methods_verified",
            ))):
        # The final amount must be read back from the same Salla order in
        # Mezan before any customer checkout link is released.
        return "salla_post_create"

    if (quote.get("source") == "mezan_verified_unpaid_bank_review_intent_v1"
            and quote.get("state") == "authorized_for_pending_bank_review"
            and quote.get("bank_only") is True
            and quote.get("online_only") is False
            and quote.get("post_create_salla_total") is True
            and quote.get("pricing_verified") is False
            and quote.get("shipping_price_verified") is False
            and quote.get("bank_credit_confirmed") is False
            and quote.get("staff_review_required") is True
            and quote.get("total_sar") is None
            and (
                (quote.get("receipt_screening_policy") is None
                 and type(quote.get("bank_id")) is int and quote["bank_id"] > 0)
                or (quote.get("receipt_screening_policy") == CLASSIFICATION_POLICY
                    and quote.get("bank_id") is None
                    and quote.get("receipt_beneficiary_verified") is False
                    and type(quote.get("receipt_source_fingerprint")) is str
                    and re.fullmatch(r"[0-9a-f]{64}", quote["receipt_source_fingerprint"]) is not None)
            )
            and isinstance(quote.get("receipt_ref"), str)
            and quote["receipt_ref"].startswith("receipt.")
            and all(quote.get(k) is True for k in (
                "products_verified", "carrier_eligibility_verified",
                "payment_methods_verified", "bank_method_verified",
                "receipt_appearance_verified",
            ))):
        # Visual receipt screening may authorize a REVIEW QUEUE only.
        # It NEVER confirms the bank has credited the store.
        return "salla_bank_review"
    return None


def _is_verified_quote(quote: dict | None, *, digest: str,
                       user_id: str, intent_id: str,
                       inbox_id: str, conversation_id: str, now: datetime) -> bool:
    if not isinstance(quote, dict) or quote_pricing_mode(quote) is None:
        return False
    if any(quote.get(k) != v for k, v in (
        ("user_id", user_id), ("intent_id", intent_id),
        ("inbox_id", inbox_id), ("conversation_id", conversation_id),
        ("payload_digest", digest),
    )):
        return False
    verified_at = _utc(quote.get("verified_at"))
    expires_at = _utc(quote.get("expires_at"))
    return bool(verified_at and expires_at and verified_at <= now < expires_at)


def _is_customer_confirmed(confirmation: dict | None, quote: dict, *,
                           digest: str, user_id: str, intent_id: str,
                           inbox_id: str, conversation_id: str,
                           now: datetime) -> bool:
    if (not confirmation or confirmation.get("confirmed") is not True
            or inbox_id == MANUAL_INBOX or quote.get("confirmation_channel") is not None):
        return False
    if any(confirmation.get(k) != v for k, v in (
        ("user_id", user_id), ("intent_id", intent_id),
        ("inbox_id", inbox_id), ("conversation_id", conversation_id),
        ("payload_digest", digest),
        ("quote_version", quote.get("version")),
        ("source", "chatwoot_customer_inbound_v1"),
    )):
        return False
    # New encrypted private-field quotes must be approved by the same
    # Chatwoot contact that supplied the customer order details.
    if (quote.get("source_contact_id") is not None and
            confirmation.get("source_contact_id") != quote.get("source_contact_id")):
        return False
    if not isinstance(confirmation.get("message_id"), (str, int)) or not str(
        confirmation["message_id"]
    ).strip():
        return False
    at = _utc(confirmation.get("confirmed_at"))
    quote_at = _utc(quote.get("verified_at"))
    return bool(at and quote_at and quote_at <= at <= now
                and now - at <= _PROOF_MAX_AGE)


async def create_confirmed_salla_order(
    db: Any,
    *,
    user_id: str,
    actor_id: str,
    intent_id: str,
    inbox_id: str,
    conversation_id: str,
    order: PendingOrder,
    post_salla: PostSalla,
    bank_review_status_setter: Callable[..., Awaitable[dict]] | None = None,
    enabled: bool = False,
    manual_owner_pilot: bool = False,
) -> dict[str, Any]:
    """Persist one immutable intent BEFORE POST; unknown outcome is not retried.

    All input identity values come from authenticated Mezan route; provider
    transport is the existing token-refreshing Salla client. This function
    performs no pricing calculation and does not mutate Mezan accounting.
    """
    if not enabled:
        raise CreationDenied("assisted_order_creation_disabled", 503)
    if not user_id or not actor_id or not inbox_id or not conversation_id:
        raise CreationDenied("missing_authenticated_context", 403)

    storage_id = intent_storage_id(user_id, intent_id)
    digest = order_digest(order)
    now = datetime.now(timezone.utc)
    quote = await db.salla_ai_order_quotes.find_one(
        {"user_id": user_id, "intent_id": intent_id}
    )
    if not _is_verified_quote(
        quote, digest=digest, user_id=user_id, intent_id=intent_id,
        inbox_id=inbox_id, conversation_id=conversation_id, now=now,
    ):
        raise CreationDenied("fresh_server_verified_quote_required", 409)
    # Post-create Salla pricing is allowed ONLY for electronically payable
    # unpaid orders. COD/bank require a separately verified financial flow.
    pricing_mode = quote_pricing_mode(quote)
    if (quote.get("discount_code") != order.discount_code or
            (order.discount_code and (quote.get("discount_state") != BOUND or pricing_mode == "preverified"))):
        raise CreationDenied("confirmed_discount_binding_required")
    manual = manual_owner_pilot is True
    if manual:
        if (actor_id != user_id or pricing_mode not in ("salla_post_create", "salla_bank_review")
                or (pricing_mode == "salla_bank_review" and quote.get("receipt_origin") != "manual")
                or not manual_context_matches(quote, owner_id=user_id, intent_id=intent_id)):
            raise CreationDenied("manual_owner_context_required", 403)
    elif inbox_id == MANUAL_INBOX or quote.get("confirmation_channel") is not None:
        raise CreationDenied("manual_quote_requires_owner_approval", 403)
    if "payment_method_evidence" in quote:
        from .payment_history import (
            PaymentHistoryDenied, SOURCE as HISTORY_SOURCE, require_current_history_approval,
        )
        evidence = quote["payment_method_evidence"]
        if (pricing_mode not in {"salla_post_create", "salla_bank_review"}
                or not isinstance(evidence, dict) or evidence.get("source") != HISTORY_SOURCE):
            raise CreationDenied("current_owner_payment_approval_required", 409)
        try:
            current_methods = await require_current_history_approval(db, user_id, evidence)
        except PaymentHistoryDenied:
            raise CreationDenied("current_owner_payment_approval_required", 409) from None
        if not set(order.accepted_methods).issubset(current_methods["eligible_create_order_method_candidates"]):
            raise CreationDenied("current_owner_payment_approval_required", 409)
    if (pricing_mode == "salla_post_create"
            and not set(order.accepted_methods).issubset(
                {"mada", "credit_card"}
            )):
        raise CreationDenied("post_create_pricing_requires_online_payment", 409)

    bank_receipt = None
    if pricing_mode == "salla_bank_review":
        if order.accepted_methods != ["bank"]:
            raise CreationDenied("bank_review_requires_bank_only_payment")
        bank_receipt = await load_pending_receipt(db, {
            "user_id": user_id, "intent_id": intent_id,
            "inbox_id": inbox_id, "conversation_id": conversation_id,
            "source_contact_id": quote.get("source_contact_id"),
            "bank_id": quote.get("bank_id"),
        })
        if (not isinstance(bank_receipt, dict) or
                quote.get("receipt_ref") !=
                    "receipt." + str(bank_receipt.get("_id", ""))[:32]
                or bank_receipt.get("credit_received") is not False
                or bank_receipt.get("staff_review_required") is not True
                or bank_receipt_source_kind(bank_receipt) is None
                or quote.get("receipt_screening_policy") != bank_receipt.get("receipt_screening_policy")
                or quote.get("receipt_source_fingerprint") != bank_receipt.get("receipt_source_fingerprint")
                or quote.get("receipt_origin") != bank_receipt.get("receipt_origin")
                or (manual and not manual_receipt_valid(bank_receipt))
                or (not manual and bank_receipt.get("receipt_origin") is not None)):
            raise CreationDenied("independent_bank_receipt_evidence_required")
        expiry = _utc(bank_receipt.get("expires_at"))
        if not expiry or expiry <= now:
            raise CreationDenied("bank_receipt_evidence_expired")
        if manual:
            from .manual_bank_receipt import open_manual_receipt, ManualReceiptDenied
            try:
                open_manual_receipt(bank_receipt, owner_id=user_id, intent_id=intent_id)
            except ManualReceiptDenied:
                raise CreationDenied("manual_receipt_unavailable") from None

    if (pricing_mode == "salla_bank_review" and
            not callable(bank_review_status_setter)):
        # The bank customer must not be told "under review" unless a trusted
        # status writer can verify the exact merchant-customized status.
        # Fails before any Salla order creation, not after.
        raise CreationDenied("bank_review_status_transition_not_enabled", 503)

    confirmation = await db.salla_ai_order_confirmations.find_one(
        {"user_id": user_id, "intent_id": intent_id}
    )
    if manual:
        if not manual_approval_valid(confirmation, quote, owner_id=user_id,
                                     intent_id=intent_id, now=now):
            raise CreationDenied("independent_manual_owner_approval_required", 409)
    elif not _is_customer_confirmed(
        confirmation, quote, digest=digest, user_id=user_id,
        intent_id=intent_id, inbox_id=inbox_id,
        conversation_id=conversation_id, now=now,
    ):
        raise CreationDenied("independent_customer_confirmation_required", 409)

    record = {
        "_id": storage_id, "user_id": user_id, "intent_id": intent_id,
        "inbox_id": inbox_id, "conversation_id": conversation_id,
        "actor_id": actor_id, "state": "sending", "payload_digest": digest,
        "quote_version": quote["version"],
        "pricing_mode": pricing_mode,
        **({"discount_code": order.discount_code, "discount_state": BOUND} if order.discount_code else {}),
        "receipt_ref": quote.get("receipt_ref") if bank_receipt else None,
        "bank_id": quote.get("bank_id") if bank_receipt else None,
        **({"receipt_screening_policy": CLASSIFICATION_POLICY,
            "receipt_source_fingerprint": bank_receipt["receipt_source_fingerprint"]}
           if classified_receipt_valid(bank_receipt) else {}),
        **({"receipt_origin": "manual"} if manual and bank_receipt else {}),
        "bank_credit_confirmed": False,
        "staff_review_required": bool(bank_receipt),
        **({"confirmation_channel": MANUAL_CHANNEL,
            "manual_approval_ref": confirmation["approval_ref"]}
           if manual else {"confirmation_message_id": str(confirmation["message_id"])}),
        "created_at": now, "updated_at": now,
    }
    try:
        # Mongo's built-in unique _id index is sufficient across processes;
        # no race-prone find-then-insert and no extra index creation per request.
        await db.salla_ai_order_intents.insert_one(record)
    except Exception:
        prior = await db.salla_ai_order_intents.find_one({"_id": storage_id})
        if prior is None:
            raise  # Database error, not a duplicate.
        if (prior.get("user_id") != user_id or prior.get("payload_digest") != digest
                or prior.get("confirmation_channel") != record.get("confirmation_channel")
                or (manual and prior.get("manual_approval_ref") != record.get("manual_approval_ref"))):
            raise CreationDenied("intent_reused_with_different_order", 409)
        return {
            "state": prior.get("state", "unknown"),
            "salla_order_id": prior.get("salla_order_id"),
            "reference_id": prior.get("reference_id"),
            "pricing_mode": prior.get("pricing_mode"),
            "amount_confirmed": (
                prior.get("state") == "created"
                and prior.get("pricing_mode") == "preverified"
            ),
            "replayed": True,
            **({
                "staff_review_required": True,
                "bank_credit_confirmed": False,
                "needs_reconciliation": (
                    prior.get("state") in (
                        "created_bank_review_unqueued",
                        "created_bank_review_status_unverified",
                    )
                ),
                "checkout_url": None,
            } if prior.get("pricing_mode") == "salla_bank_review" else {}),
        }

    # One and only one POST. Never retry on network exception or ambiguous
    # response, because the provider might have committed the order.
    try:
        result = await post_salla(
            db, user_id, "POST", "/orders",
            # The owner's manual transport already enforces single_post_attempt.
            **({"single_post_attempt": True} if order.discount_code and not manual else {}),
            json=(
                bank_pending_payload(order) if pricing_mode == "salla_bank_review"
                else build_pending_order_payload(order)
            ),
        )
        # Reject provider-level failure even when an error envelope happens
        # to contain a numeric id. An uncertain provider outcome is reconciled,
        # never optimistically announced to the customer.
        if not isinstance(result, dict) or result.get("success") is False:
            raise ValueError("Salla create call not confirmed successful")
        data = result.get("data")
        if not isinstance(data, dict) or isinstance(data.get("id"), bool):
            raise ValueError("Salla create response missing order object")
        order_id = data.get("id")
        if not (str(order_id).isdigit() and int(order_id) > 0):
            raise ValueError("Salla create response missing positive order ID")
    except Exception as exc:
        await db.salla_ai_order_intents.update_one(
            {"_id": storage_id, "state": "sending"},
            {"$set": {
                "state": "unknown", "updated_at": datetime.now(timezone.utc),
                "error_class": type(exc).__name__,
            }},
        )
        # Don't return exception detail or customer/provider payload.
        return {"state": "unknown", "salla_order_id": None,
                "replayed": False, "needs_reconciliation": True}

    reference = data.get("reference_id")
    reference = (reference if type(reference) in (str, int)
                 and str(reference).isdigit() and int(reference) > 0 else None)

    # Salla remains the price authority after creation. A mismatched/absent
    # provider total must never lead to automatic checkout-link delivery.
    amounts = data.get("amounts")
    total_raw = amounts.get("total") if isinstance(amounts, dict) else None
    total_currency = ""
    if isinstance(total_raw, dict):
        total_currency = str(total_raw.get("currency") or "").upper()
        total_raw = total_raw.get("amount")
    amount_confirmed = False
    if pricing_mode == "preverified":
        try:
            observed_total = Decimal(str(total_raw))
            expected_total = Decimal(str(quote["total_sar"]))
            amount_confirmed = (
                total_currency == "SAR"
                and observed_total.is_finite()
                and abs(observed_total - expected_total) <= Decimal("0.01")
            )
        except (InvalidOperation, ValueError, TypeError):
            amount_confirmed = False
    # In salla_post_create mode, even a total returned by POST is not enough
    # to release payment; the same order must be read back via Mezan sync.

    discount_proof = (applied_discount(data, order.discount_code)
                      if order.discount_code and result.get("success") is True else None)
    final_state = (
        "created_bank_review_pending" if pricing_mode == "salla_bank_review"
        else ("created" if amount_confirmed else "created_amount_unverified")
    )
    await db.salla_ai_order_intents.update_one(
        {"_id": storage_id, "state": "sending"},
        {"$set": {
            "state": final_state, "salla_order_id": int(order_id),
            **({"discount_state": "provider_verified", "provider_discount": discount_proof}
               if discount_proof else {}),
            "reference_id": int(reference) if reference is not None else None,
            "updated_at": datetime.now(timezone.utc),
        }},
    )
    if pricing_mode == "salla_bank_review":
        # Creating the Salla order does NOT book a received transfer.
        # Queue a private staff case referencing the original Chatwoot image.
        # If this local queue fails, never re-POST Salla: the original ID
        # remains recorded and staff can reconcile the case separately.
        try:
            await ensure_staff_bank_review(
                db, user_id=user_id, intent_id=intent_id,
                salla_order_id=int(order_id),
                reference_id=int(reference) if reference is not None else None,
                receipt=bank_receipt, now=datetime.now(timezone.utc),
            )
        except Exception:
            final_state = "created_bank_review_unqueued"
            await db.salla_ai_order_intents.update_one(
                {"_id": storage_id,
                 "state": "created_bank_review_pending"},
                {"$set": {
                    "state": final_state,
                    "updated_at": datetime.now(timezone.utc),
                }},
            )
            return {
                "state": final_state, "salla_order_id": int(order_id),
                "reference_id": int(reference) if reference is not None else None,
                "pricing_mode": pricing_mode, "replayed": False,
                "amount_confirmed": False, "staff_review_required": True,
                "bank_credit_confirmed": False,
                "needs_reconciliation": True, "checkout_url": None,
            }

        # The public generic under_review slug maps to several different
        # Amasi statuses. Require Salla readback of EXACT active customized
        # «بإنتظار المراجعة» before returning an ACK suitable for WhatsApp.
        try:
            status_result=await bank_review_status_setter(
                db,user_id=user_id,intent_id=intent_id,
                salla_order_id=int(order_id),request=post_salla,
                enabled=True,
            )
        except Exception:
            status_result=None
        if (not isinstance(status_result,dict) or
                status_result.get("state")!="confirmed_under_review" or
                status_result.get("bank_credit_confirmed") is not False):
            final_state="created_bank_review_status_unverified"
            await db.salla_ai_order_intents.update_one(
                {"_id":storage_id,"state":"created_bank_review_pending"},
                {"$set":{
                    "state":final_state,
                    "updated_at":datetime.now(timezone.utc),
                }},
            )
            return {
                "state":final_state,"salla_order_id":int(order_id),
                "reference_id":int(reference) if reference is not None else None,
                "pricing_mode":pricing_mode,"replayed":False,
                "amount_confirmed":False,"staff_review_required":True,
                "bank_credit_confirmed":False,"needs_reconciliation":True,
                "checkout_url":None,
            }
    return {
        "state": final_state, "salla_order_id": int(order_id),
        "reference_id": int(reference) if reference is not None else None,
        "pricing_mode": pricing_mode,
        "replayed": False, "amount_confirmed": amount_confirmed,
        **({
            "staff_review_required": True,
            "bank_credit_confirmed": False,
            "checkout_url": None,
        } if pricing_mode == "salla_bank_review" else {}),
    }
