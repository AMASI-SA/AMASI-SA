"""Prepare an UNPAID Salla order intent from Mezan-verified input facts.

This solves the owner's order-of-operations request: Salla, NOT the AI,
calculates the final payable amount AFTER creating a pending-payment order.
Mezan then reads the SAME synced order and its existing payment checkout URL.
No new checkout/link generator, no guessed final total.

The writer is disabled by default. The owner/bot identity, recipient and
shipping address must be sourced from authenticated and scope-checked
conversation state BEFORE this server-owned validation is invoked.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable
from uuid import uuid4

from .carrier_history import read_historical_shipping_company_preview
from .catalog_validation import CartUnverified, validate_selected_cart
from .discounts import BOUND, DiscountUnavailable, check_eligibility, read_coupon
from .payload import PendingOrder
from .manual_confirmation import MANUAL_INBOX, MANUAL_CHANNEL
from .quote_cipher import EncryptedOrderUnavailable, encrypt_order_payload
from .readers import (
    SourceUnavailable,
    read_checkout_payment_methods,
    read_exact_product,
    read_shipping_rate_candidates,
)
from .bank_source import read_active_salla_payment_bank
from .bank_receipt_source import (
    bank_receipt_source_kind, classified_receipt_valid, load_pending_receipt, CLASSIFICATION_POLICY,
    manual_receipt_valid,
)
from .payment_history import (
    PaymentHistoryDenied, SOURCE as HISTORY_SOURCE, require_current_history_approval,
)
from .service import intent_storage_id, order_digest, quote_pricing_mode
from .shipping_selection import (
    ShippingSelectionUnverified, validate_shipping_selection,
    validate_shipping_company_selection,
)

ONLINE_ONLY = frozenset({"mada", "credit_card"})
QUOTE_MAX_AGE = timedelta(minutes=10)
QUOTE_RETENTION = timedelta(days=7)


class PrepareDenied(ValueError):
    def __init__(self, reason: str, status_code: int = 409):
        self.status_code = status_code
        super().__init__(reason)


async def prepare_salla_unpaid_order_intent(
    db: Any,
    *,
    user_id: str,
    intent_id: str,
    inbox_id: str,
    conversation_id: str,
    order: PendingOrder,
    selected_rate_id: int | None = None,
    selected_company_id: int | None = None,
    company_identity_only_enabled: bool = False,
    manual_owner_pilot: bool = False,
    manual_bank_pilot: bool = False,
    source_message_id: int | None = None,
    source_contact_id: int | None = None,
    private_vault_revision: int | None = None,
    private_vault_ref: str | None = None,
    enabled: bool = False,
    product_reader: Callable[..., Awaitable[dict]] = read_exact_product,
    rate_reader: Callable[..., Awaitable[list[dict]]] = read_shipping_rate_candidates,
    company_reader: Callable[..., Awaitable[dict]] = read_historical_shipping_company_preview,
    methods_reader: Callable[..., Awaitable[dict]] = read_checkout_payment_methods,
    bank_reader: Callable[..., Awaitable[dict]] = read_active_salla_payment_bank,
    now: datetime | None = None,
) -> dict:
    """Read authenticated Salla facts; store an immutable provider-priced intent.

    Never accepts input claiming that a total or eligibility was verified.
    Products/rates require provider validation; historical payment methods
    require the current store owner's explicit, rechecked active approval.
    It does not charge the customer or create any Salla order.
    """
    if not enabled:
        raise PrepareDenied("assisted_quote_writer_disabled", 503)
    if (not user_id or not inbox_id or not conversation_id or
            not isinstance(order, PendingOrder)):
        raise PrepareDenied("invalid_verified_order_intent", 422)
    identity_only = selected_company_id is not None
    manual_bank = (manual_owner_pilot is True and manual_bank_pilot is True
                   and order.accepted_methods == ["bank"])
    if identity_only:
        # Internal opt-in only. Do not reinterpret rate IDs, and do not
        # expose this flag via any existing signed/owner request schema.
        if (company_identity_only_enabled is not True
                or selected_rate_id is not None
                or type(selected_company_id) is not int
                or not 0 < selected_company_id <= 9007199254740991
                or str(selected_company_id) != str(order.courier_id)):
            raise PrepareDenied("invalid_online_company_selection", 422)
        if (not order.accepted_methods or
                (not set(order.accepted_methods).issubset(ONLINE_ONLY) and not manual_bank)):
            raise PrepareDenied("company_identity_selection_online_only")
    elif type(selected_rate_id) is not int or selected_rate_id <= 0:
        raise PrepareDenied("invalid_verified_order_intent", 422)
    manual = manual_owner_pilot is True
    if ((inbox_id == MANUAL_INBOX) != manual
            or (manual and (conversation_id != intent_id or not identity_only
                            or source_message_id is not None or source_contact_id is not None
                            or private_vault_revision is not None or private_vault_ref is not None))):
        raise PrepareDenied("invalid_manual_order_context", 422)
    # When supplied by a signed Chatwoot sender, both origin IDs must
    # come from the same canonical public inbound customer snapshot.
    if (source_message_id is not None or source_contact_id is not None):
        if (type(source_message_id) is not int or source_message_id < 1 or
                type(source_contact_id) is not int or source_contact_id < 1):
            raise PrepareDenied("invalid_signed_customer_origin", 422)
    if private_vault_revision is not None or private_vault_ref is not None:
        if (type(private_vault_revision) is not int or
                private_vault_revision < 1 or
                type(private_vault_ref) is not str or
                not private_vault_ref.startswith("vault.") or
                len(private_vault_ref) != 38 or
                source_contact_id is None):
            raise PrepareDenied("invalid_private_vault_quote_binding", 422)
    # Validate stable ID before doing ANY remote reads or Mongo writes.
    intent_storage_id(user_id, intent_id)
    is_bank_review = order.accepted_methods == ["bank"]
    if (not is_bank_review and
            (not order.accepted_methods or
             not set(order.accepted_methods).issubset(ONLINE_ONLY))):
        raise PrepareDenied("post_create_pricing_online_only")

    timestamp = now or datetime.now(timezone.utc)
    if timestamp.tzinfo is None:
        raise PrepareDenied("utc_server_clock_required", 503)
    timestamp = timestamp.astimezone(timezone.utc)

    bank_receipt = None
    if is_bank_review:
        if not manual_bank and (type(source_contact_id) is not int or source_contact_id < 1):
            raise PrepareDenied("bank_review_requires_signed_customer_contact")
        evidence_rows = getattr(db, "salla_ai_bank_receipt_evidence", None)
        if evidence_rows is None:
            raise PrepareDenied("independent_bank_receipt_appearance_required")
        bank_receipt = await load_pending_receipt(db, {
            "user_id": user_id, "intent_id": intent_id,
            "inbox_id": inbox_id, "conversation_id": conversation_id,
            "source_contact_id": source_contact_id,
        })
        if (not isinstance(bank_receipt, dict) or
                bank_receipt_source_kind(bank_receipt) is None
                or bank_receipt.get("credit_received") is not False
                or bank_receipt.get("staff_review_required") is not True
                or (not classified_receipt_valid(bank_receipt) and (
                    type(bank_receipt.get("bank_id")) is not int or bank_receipt["bank_id"] <= 0))
                or (manual_bank and not manual_receipt_valid(bank_receipt))
                or (not manual_bank and (bank_receipt.get("receipt_origin") is not None
                    or type(bank_receipt.get("source_attachment_id")) is not int))):
            raise PrepareDenied("independent_bank_receipt_appearance_required")
        if manual_bank:
            from .manual_bank_receipt import open_manual_receipt, ManualReceiptDenied
            try:
                open_manual_receipt(bank_receipt, owner_id=user_id, intent_id=intent_id)
            except ManualReceiptDenied:
                raise PrepareDenied("manual_receipt_unavailable") from None
        expiry = bank_receipt.get("expires_at")
        if not isinstance(expiry, datetime):
            raise PrepareDenied("bank_receipt_expiry_missing")
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=timezone.utc)
        if expiry <= timestamp:
            raise PrepareDenied("bank_receipt_appearance_expired")

    payment_method_evidence = None
    # Product options and shipping are never declared verified by AI text.
    # Every product is looked up by the existing merchant Salla OAuth client.
    product_ids = set()
    for line in order.products:
        if line.identifier_type != "id" or type(line.identifier) is not int:
            raise PrepareDenied("canonical_salla_product_id_required")
        product_ids.add(line.identifier)
    try:
        products = {
            product_id: await product_reader(db, user_id, product_id)
            for product_id in sorted(product_ids)
        }
        product_checked_at = now or datetime.now(timezone.utc)
        shipping_inputs = {
            "country_id": order.ship_to.country,
            "city_id": order.ship_to.city,
            "postal_code": order.ship_to.postal_code,
        }
        shipping_checked_at = now or datetime.now(timezone.utc)
        if identity_only:
            companies = await company_reader(db, user_id, **shipping_inputs)
        else:
            rates = await rate_reader(db, user_id, **shipping_inputs)
        methods = await methods_reader(db, user_id)
        if is_bank_review and not classified_receipt_valid(bank_receipt):
            # Legacy fully screened receipt: re-verify the configured receiving account.
            # Classified-only evidence does not claim beneficiary verification.
            # Do not accept a
            # model-chosen bank ID or reuse a stale, inactive account.
            bank_info = await bank_reader(db, user_id, bank_receipt["bank_id"])
            if (not isinstance(bank_info, dict) or
                    bank_info.get("source") != "salla_store_payment_banks" or
                    bank_info.get("status") != "active" or
                    bank_info.get("bank_id") != bank_receipt["bank_id"]):
                raise PrepareDenied("active_bank_account_not_verified")
        # Capture elapsed time between product and shipping/payment reads.
        # Never mark catalog fresh merely by using an earlier request start
        # timestamp for both source and verification time.
        timestamp = now or datetime.now(timezone.utc)
        if (not isinstance(methods, dict) or
                methods.get("source") not in {"salla_payment_methods", HISTORY_SOURCE} or
                methods.get("can_create_order") is not False):
            raise PrepareDenied("payment_method_source_unverified")
        if methods["source"] == HISTORY_SOURCE:
            # A model-supplied source label is insufficient: re-read the
            # authenticated owner's fixed approval for this exact store.
            payment_method_evidence = await require_current_history_approval(db, user_id, methods)
        allowed = methods.get("eligible_create_order_method_candidates")
        if (not isinstance(allowed, list) or
                not all(type(value) is str for value in allowed) or
                not set(order.accepted_methods).issubset(set(allowed))):
            raise PrepareDenied("online_payment_method_not_enabled")

        product_evidence = validate_selected_cart(
            order, catalog_by_product_id=products,
            checked_at=product_checked_at, now=timestamp,
        )
        if identity_only:
            shipping_evidence = validate_shipping_company_selection(
                order, selected_company_id=selected_company_id,
                provider_choices=companies,
                checked_at=shipping_checked_at, now=timestamp,
                **({"bank_review_identity_enabled": True} if manual_bank else {}),
            )
        else:
            shipping_evidence = validate_shipping_selection(
                order, selected_rate_id=selected_rate_id,
                rate_candidates=rates,
                checked_at=timestamp, now=timestamp,
            )
        if (not product_evidence or
                shipping_evidence.get("can_create_order") is not False or
                shipping_evidence.get("shipping_company_id") !=
                int(order.courier_id)):
            raise PrepareDenied("provider_cart_selection_unverified")
    except PaymentHistoryDenied:
        raise PrepareDenied("current_owner_payment_approval_required") from None
    except (SourceUnavailable, CartUnverified,
            ShippingSelectionUnverified) as exc:
        # No provider payload/PII is returned to the chat client.
        raise PrepareDenied("salla_cart_inputs_unverified") from exc

    discount_binding = {}
    expires_at = timestamp + QUOTE_MAX_AGE
    if order.discount_code is not None:
        try:
            coupon = await read_coupon(db, user_id, order.discount_code)
            current = now or datetime.now(timezone.utc)
            end = check_eligibility(coupon, order, product_evidence, products, current)
            if end is not None:
                expires_at = min(expires_at, end)
            if current >= expires_at:
                raise DiscountUnavailable("discount_eligibility_unverified")
        except DiscountUnavailable as exc:
            raise PrepareDenied(str(exc)) from None
        discount_binding = {"discount_code": order.discount_code, "discount_state": BOUND}

    digest = order_digest(order)
    try:
        encrypted_payload = encrypt_order_payload(
            order, owner_id=user_id, intent_id=intent_id,
        )
    except EncryptedOrderUnavailable as exc:
        raise PrepareDenied("private_quote_encryption_not_ready", 503) from None
    storage_id = hashlib.sha256(
        f"assisted-unpaid-quote:{user_id}:{intent_id}".encode("utf-8")
    ).hexdigest()
    record = {
        "_id": storage_id,
        "user_id": user_id, "intent_id": intent_id,
        "inbox_id": inbox_id, "conversation_id": conversation_id,
        "source_message_id": source_message_id,
        "source_contact_id": source_contact_id,
        **({"confirmation_channel": MANUAL_CHANNEL, "prepared_by": user_id} if manual else {}),
        "private_vault_revision": private_vault_revision,
        "private_vault_ref": private_vault_ref,
        "quote_ref": "quote." + uuid4().hex,
        "version": 1,
        "payload_digest": digest,
        **discount_binding,
        # Keep required nullable Salla address fields (district/block/postal_code)
        # so the persisted payload survives PendingOrder.model_validate() later.
        # Only the Salla POST formatter decides which optional fields to omit.
        "encrypted_order_payload": encrypted_payload,
        "source": (
            "mezan_verified_unpaid_bank_review_intent_v1" if is_bank_review
            else "mezan_verified_unpaid_order_intent_v1"
        ),
        "state": (
            "authorized_for_pending_bank_review" if is_bank_review
            else "authorized_for_pending_creation"
        ),
        "post_create_salla_total": True,
        "online_only": not is_bank_review,
        "bank_only": is_bank_review,
        "bank_id": bank_receipt["bank_id"] if is_bank_review else None,
        "receipt_ref": (
            "receipt." + bank_receipt["_id"][:32] if is_bank_review else None
        ),
        "receipt_appearance_verified": is_bank_review,
        **({"receipt_screening_policy": CLASSIFICATION_POLICY,
            "receipt_beneficiary_verified": False,
            "receipt_source_fingerprint": bank_receipt["receipt_source_fingerprint"]}
           if classified_receipt_valid(bank_receipt) else {}),
        **({"receipt_origin": "manual"} if manual_bank else {}),
        "bank_method_verified": is_bank_review,
        "bank_credit_confirmed": False,
        "staff_review_required": is_bank_review,
        "total_sar": None,
        "pricing_verified": False,
        "shipping_price_verified": False,
        "products_verified": True,
        "carrier_eligibility_verified": True,
        **({"carrier_selection_mode": "company_identity",
            "carrier_identity_evidence": shipping_evidence}
           if identity_only else {}),
        "payment_methods_verified": True,
        **({"payment_method_evidence": payment_method_evidence}
           if payment_method_evidence is not None else {}),
        "verified_at": timestamp,
        "expires_at": expires_at,
        "purge_after": timestamp + QUOTE_RETENTION,
        "created_at": timestamp,
    }
    pricing_mode = "salla_bank_review" if is_bank_review else "salla_post_create"
    if quote_pricing_mode(record) != pricing_mode:
        raise PrepareDenied("quote_policy_not_verified")
    try:
        await db.salla_ai_order_quotes.insert_one(record)
    except Exception:
        previous = await db.salla_ai_order_quotes.find_one({
            "_id": storage_id,
        })
        if not isinstance(previous, dict):
            raise  # Persistence failure, not a duplicate.
        if (previous.get("payload_digest") != digest or
                any(previous.get(k) != v for k, v in discount_binding.items()) or
                previous.get("inbox_id") != inbox_id or
                previous.get("conversation_id") != conversation_id or
                previous.get("source_message_id") != source_message_id or
                previous.get("source_contact_id") != source_contact_id or
                previous.get("confirmation_channel") != record.get("confirmation_channel") or
                previous.get("prepared_by") != record.get("prepared_by") or
                previous.get("private_vault_revision") != private_vault_revision or
                previous.get("private_vault_ref") != private_vault_ref or
                previous.get("bank_id") != record["bank_id"] or
                previous.get("receipt_ref") != record["receipt_ref"] or
                previous.get("receipt_origin") != record.get("receipt_origin") or
                previous.get("receipt_screening_policy") != record.get("receipt_screening_policy") or
                previous.get("receipt_source_fingerprint") != record.get("receipt_source_fingerprint") or
                previous.get("carrier_selection_mode") != record.get("carrier_selection_mode") or
                previous.get("carrier_identity_evidence") != record.get("carrier_identity_evidence") or
                quote_pricing_mode(previous) != pricing_mode):
            raise PrepareDenied("quote_intent_reused_with_different_cart")
        old_expiry = previous.get("expires_at")
        if not isinstance(old_expiry, datetime):
            raise PrepareDenied("quote_expiration_missing")
        if old_expiry.tzinfo is None:
            old_expiry = old_expiry.replace(tzinfo=timezone.utc)
        if old_expiry <= timestamp:
            raise PrepareDenied("quote_expired_new_intent_required")
        record = previous
    return {
        "state": "ready_for_owner_confirmation" if manual else "ready_for_customer_confirmation",
        "intent_id": intent_id,
        "quote_ref": record["quote_ref"],
        "quote_version": record["version"],
        "quote_digest": digest,
        **discount_binding,
        "pricing_mode": pricing_mode,
        "bank_review_required": is_bank_review,
        "verified_total_sar": None,
        "checkout_url": None,
    }
