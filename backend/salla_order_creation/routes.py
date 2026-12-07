"""Owner-gated Mezan endpoint for confirmed assisted Salla order creation.

No direct model/provider access. Requires a pre-existing trusted, fresh Mezan
quote and Chatwoot customer confirmation record. The required proof-writer
integration is a separate task; without it this endpoint cannot create orders.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
from datetime import datetime, timezone
from typing import Any, Callable

from fastapi import APIRouter, Depends, HTTPException, Request, Query, Response
from pydantic import BaseModel, ConfigDict, Field

from salla_integration.service import call_salla, get_integration
from order_engine.repository import MongoOrderRepository
from order_engine.service import get_order, OrderNotFoundError

from .confirmation import ConfirmationDenied, persist_signed_confirmation, verify_confirmation
from .checkout_readback import resolve_synced_checkout, verify_checkout_read
from .intent_writer import PrepareDenied, prepare_salla_unpaid_order_intent
from .prepare_action import verify_prepare_unpaid_order
from .private_field_action import verify_private_field
from .private_fields import PrivateOrderFieldDenied, save_private_order_field
from .private_fields import require_private_fields_ttl, require_unchanged_private_vault
from .private_vault_action import verify_private_vault_prepare
from .private_order_builder import PrivateOrderAssemblyDenied, prepare_from_private_vault
from .quote_cipher import EncryptedOrderUnavailable, decrypt_order_payload
from .retention import RetentionNotReady, require_assisted_quote_ttl
from .reference_reconciliation import ReferenceUnverified, recover_salla_reference
from .bank_receipt_action import verify_bank_receipt_action, verify_bank_receipt_classification
from .bank_receipt_stage import stage_bank_receipt, stage_classified_bank_receipt, BankReceiptStageDenied
from .bank_review_readback import read_synced_bank_review
from .capabilities import assisted_salla_scope_report
from .options_action import verify_order_options
from .order_options import (
    OPTIONS_TIMEOUT_SECONDS, DestinationPaginationDenied, OrderOptionsDenied, read_private_order_options,
    resolve_private_destination,
)
from .readers import SourceUnavailable
from .bank_staff_links import attach_bank_staff_links
from .bank_status_guard import (
    BankStatusDenied, ensure_bank_review_custom_status,
    exact_active_review_status,
)
from .bank_staff_worklist import (
    BankWorklistDenied, may_read_bank_review, list_pending_bank_reviews,
)
from .service import intent_storage_id
from .http_limits import BodyTooLarge, read_bounded_action_body
from .payload import PendingOrder
from .service import CreationDenied, create_confirmed_salla_order, intent_storage_id, order_digest
from .signature import SignatureDenied, verify_action


class AssistedCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    intent_id: str = Field(min_length=8, max_length=100, pattern=r"^[a-zA-Z0-9_-]+$")
    inbox_id: str = Field(min_length=1, max_length=80)
    conversation_id: str = Field(min_length=1, max_length=80)
    order: PendingOrder


class AssistedPrepareRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    intent_id: str = Field(min_length=8, max_length=100, pattern=r"^[a-zA-Z0-9_-]+$")
    inbox_id: str = Field(min_length=1, max_length=80)
    conversation_id: str = Field(min_length=1, max_length=80)
    selected_rate_id: int = Field(gt=0)
    order: PendingOrder


def make_assisted_salla_order_router(
    db: Any, current_user: Callable,
    *, can_read_bank_review: Callable | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/orders-v2/assisted-salla", tags=["assisted-orders"])

    async def bank_review_reader_scope(user: dict) -> str:
        # Staff permission is evaluated by Mezan's existing canonical RBAC
        # resolver, supplied from server.py. Never trust a user-supplied
        # permission field or use a staff user's ID as the Salla owner ID.
        if not may_read_bank_review(user, can_read_bank_review):
            raise HTTPException(status_code=403, detail={"code": "bank_review_access_denied"})
        owner_id = str(
            os.environ.get("MEZAN_ASSISTED_SALLA_OWNER_ID") or ""
        ).strip()
        if not owner_id:
            raise HTTPException(status_code=503, detail={"code": "bank_review_owner_unconfigured"})
        actor_owner_id = (
            str(user.get("id") or "").strip()
            if str(user.get("role") or "").strip().casefold() == "owner"
            else str(user.get("created_by") or "").strip()
        )
        if actor_owner_id != owner_id:
            raise HTTPException(status_code=403, detail={"code": "bank_review_merchant_mismatch"})
        # Authenticate the merchant relationship using the stored actor, never
        # an owner ID from a query parameter or a browser-supplied permission.
        # Explicit web profiles retain their independent read-only page grant.
        from auth import account_is_disabled
        from web_page_access import BANK_REVIEW_PAGE, configured_page_modes, require_page_mode

        modes = configured_page_modes(user)
        if modes is not None:
            require_page_mode(modes, BANK_REVIEW_PAGE)
        try:
            merchant = await db.users.find_one(
                {"id": owner_id, "role": "owner"},
                {"_id": 0, "id": 1, "role": 1, "disabled": 1, "is_active": 1, "deleted_at": 1},
            )
        except Exception:
            raise HTTPException(
                status_code=503, detail={"code": "bank_review_owner_unavailable"},
            ) from None
        if merchant is None or account_is_disabled(merchant):
            raise HTTPException(status_code=403, detail={"code": "bank_review_merchant_unavailable"})
        return owner_id

    @router.post("/signed-bank-receipt")
    async def signed_bank_receipt(request: Request) -> dict:
        """Stage only an apparent bank receipt, never mark order paid.

        The original image stays in protected Chatwoot. This route accepts
        canonical image/message metadata and limited preliminary vision
        fields from the separate trusted native bot service. It compares
        against a current active Salla customer-transfer bank.
        """
        if os.environ.get("MEZAN_ASSISTED_SALLA_BANK_RECEIPT_ENABLED", "0") != "1":
            raise HTTPException(status_code=503,detail={"code":"bank_receipt_disabled"})
        owner_id=str(os.environ.get("MEZAN_ASSISTED_SALLA_OWNER_ID") or "").strip()
        secret=str(os.environ.get("MEZAN_ASSISTED_SALLA_BANK_RECEIPT_HMAC_SECRET") or "").encode()
        reference_secret=str(
            os.environ.get("MEZAN_ASSISTED_SALLA_BANK_REFERENCE_HMAC_SECRET") or ""
        ).encode()
        account=str(os.environ.get("MEZAN_ASSISTED_SALLA_CHATWOOT_ACCOUNT") or "")
        inbox=str(os.environ.get("MEZAN_ASSISTED_SALLA_CHATWOOT_INBOX") or "")
        if (not owner_id or len(secret)<32 or len(reference_secret)<32
                or not account.isdigit() or not inbox.isdigit()):
            raise HTTPException(status_code=503,detail={"code":"bank_receipt_scope_not_configured"})
        try:
            raw=await read_bounded_action_body(request)
        except BodyTooLarge as exc:
            raise HTTPException(status_code=413,detail={"code":exc.args[0]}) from exc
        try:
            action=verify_bank_receipt_action(
                raw,request.headers.get("x-mezan-action-timestamp",""),
                request.headers.get("x-mezan-action-delivery",""),
                request.headers.get("x-mezan-action-signature",""),secret,
            )
        except SignatureDenied as exc:
            raise HTTPException(status_code=401,detail={"code":exc.args[0]}) from exc
        if (action.account_id!=int(account) or action.inbox_id!=int(inbox)):
            raise HTTPException(status_code=403,detail={"code":"outside_approved_inbox"})
        try:
            return await stage_bank_receipt(
                db,user_id=owner_id,intent_id=action.intent_id,
                account_id=action.account_id,inbox_id=action.inbox_id,
                conversation_id=action.conversation_id,
                contact_id=action.source_contact_id,
                message_id=action.source_message_id,
                attachment_id=action.source_attachment_id,
                source_kind=action.source_kind,
                source_id_sha256=action.source_id_sha256,
                selected_bank_id=action.selected_bank_id,
                visible=action.visible,reference_secret=reference_secret,
                enabled=True,
            )
        except BankReceiptStageDenied as exc:
            raise HTTPException(status_code=409,detail={"code":str(exc)}) from exc

    @router.post("/signed-bank-receipt-classification")
    async def signed_bank_receipt_classification(request: Request) -> dict:
        """New, separately disabled-by-default receipt type-only intake."""
        if (os.environ.get("MEZAN_ASSISTED_SALLA_BANK_RECEIPT_ENABLED", "0") != "1"
                or os.environ.get("MEZAN_ASSISTED_SALLA_BANK_CLASSIFICATION_ONLY_ENABLED", "0") != "1"):
            raise HTTPException(status_code=503, detail={"code": "bank_receipt_classification_disabled"})
        owner_id = str(os.environ.get("MEZAN_ASSISTED_SALLA_OWNER_ID") or "").strip()
        secret = str(os.environ.get("MEZAN_ASSISTED_SALLA_BANK_RECEIPT_HMAC_SECRET") or "").encode()
        reference_secret = str(os.environ.get("MEZAN_ASSISTED_SALLA_BANK_REFERENCE_HMAC_SECRET") or "").encode()
        account = str(os.environ.get("MEZAN_ASSISTED_SALLA_CHATWOOT_ACCOUNT") or "")
        inbox = str(os.environ.get("MEZAN_ASSISTED_SALLA_CHATWOOT_INBOX") or "")
        if (not owner_id or len(secret) < 32 or len(reference_secret) < 32
                or not account.isdigit() or not inbox.isdigit()
                or int(account) <= 0 or int(inbox) <= 0):
            raise HTTPException(status_code=503, detail={"code": "bank_receipt_scope_not_configured"})
        try:
            raw = await read_bounded_action_body(request)
        except BodyTooLarge as exc:
            raise HTTPException(status_code=413, detail={"code": exc.args[0]}) from None
        try:
            action = verify_bank_receipt_classification(
                raw, request.headers.get("x-mezan-action-timestamp", ""),
                request.headers.get("x-mezan-action-delivery", ""),
                request.headers.get("x-mezan-action-signature", ""), secret,
            )
        except SignatureDenied as exc:
            raise HTTPException(status_code=401, detail={"code": exc.args[0]}) from None
        if action.account_id != int(account) or action.inbox_id != int(inbox):
            raise HTTPException(status_code=403, detail={"code": "outside_approved_inbox"})
        try:
            return await stage_classified_bank_receipt(
                db, user_id=owner_id, action=action, reference_secret=reference_secret, enabled=True,
            )
        except BankReceiptStageDenied as exc:
            raise HTTPException(status_code=409, detail={"code": str(exc)}) from None
        except Exception:
            raise HTTPException(status_code=503, detail={"code": "bank_receipt_classification_unavailable"}) from None

    @router.post("/signed-private-field")
    async def signed_private_field(request: Request) -> dict:
        """Store one current public customer field encrypted in Mezan only.

        Separate purpose HMAC, no model access and no Salla POST. This endpoint
        cannot create a quote or send a payment URL. Off by default.
        """
        if os.environ.get("MEZAN_ASSISTED_SALLA_PRIVATE_FIELDS_ENABLED", "0") != "1":
            raise HTTPException(status_code=503, detail={"code": "private_fields_disabled"})
        owner_id = str(os.environ.get("MEZAN_ASSISTED_SALLA_OWNER_ID") or "").strip()
        secret = str(os.environ.get("MEZAN_ASSISTED_SALLA_FIELD_HMAC_SECRET") or "").encode()
        account = str(os.environ.get("MEZAN_ASSISTED_SALLA_CHATWOOT_ACCOUNT") or "")
        inbox = str(os.environ.get("MEZAN_ASSISTED_SALLA_CHATWOOT_INBOX") or "")
        if (not owner_id or len(secret) < 32 or not account.isdigit()
                or not inbox.isdigit()):
            raise HTTPException(status_code=503, detail={"code": "field_scope_not_configured"})
        try:
            raw = await read_bounded_action_body(request)
        except BodyTooLarge as exc:
            raise HTTPException(status_code=413, detail={"code": exc.args[0]}) from exc
        try:
            action = verify_private_field(
                raw, request.headers.get("x-mezan-action-timestamp", ""),
                request.headers.get("x-mezan-action-delivery", ""),
                request.headers.get("x-mezan-action-signature", ""), secret,
            )
        except SignatureDenied as exc:
            raise HTTPException(status_code=401, detail={"code": exc.args[0]}) from exc
        if (action.account_id != int(account)
                or action.inbox_id != int(inbox)):
            raise HTTPException(status_code=403, detail={"code": "outside_approved_inbox"})
        try:
            return await save_private_order_field(
                db, owner_id=owner_id,
                account_id=action.account_id, inbox_id=action.inbox_id,
                conversation_id=action.conversation_id,
                intent_id=action.intent_id,
                contact_id=action.source_contact_id,
                message_id=action.source_message_id,
                field=action.field, value=action.value,
            )
        except PrivateOrderFieldDenied as exc:
            raise HTTPException(
                status_code=409, detail={"code": str(exc)}
            ) from exc

    @router.post("/signed-prepare-private")
    async def signed_prepare_private(request: Request) -> dict:
        """Server-only encrypted field vault → validated Salla unpaid quote.

        The signed caller never supplies buyer phone/name/email/address.
        It only names a verified Chatwoot contact + Salla catalog selections.
        This endpoint is OFF until private field storage, quote TTL and the
        Salla read scopes are explicitly enabled by the merchant owner.
        """
        if (os.environ.get("MEZAN_ASSISTED_SALLA_SIGNED_PREPARE_ENABLED", "0") != "1" or
                os.environ.get("MEZAN_ASSISTED_SALLA_PRIVATE_FIELDS_ENABLED", "0") != "1" or
                os.environ.get("MEZAN_ASSISTED_SALLA_QUOTE_WRITE_ENABLED", "0") != "1"):
            raise HTTPException(status_code=503, detail={"code":"private_prepare_disabled"})
        owner_id=str(os.environ.get("MEZAN_ASSISTED_SALLA_OWNER_ID") or "").strip()
        secret=str(os.environ.get("MEZAN_ASSISTED_SALLA_PREPARE_VAULT_HMAC_SECRET") or "").encode()
        account=str(os.environ.get("MEZAN_ASSISTED_SALLA_CHATWOOT_ACCOUNT") or "")
        inbox=str(os.environ.get("MEZAN_ASSISTED_SALLA_CHATWOOT_INBOX") or "")
        if (not owner_id or len(secret)<32 or not account.isdigit()
                or not inbox.isdigit()):
            raise HTTPException(status_code=503,detail={"code":"private_prepare_scope_not_configured"})
        try:
            raw=await read_bounded_action_body(request)
        except BodyTooLarge as exc:
            raise HTTPException(status_code=413,detail={"code":exc.args[0]}) from exc
        try:
            action=verify_private_vault_prepare(
                raw,request.headers.get("x-mezan-action-timestamp",""),
                request.headers.get("x-mezan-action-delivery",""),
                request.headers.get("x-mezan-action-signature",""),secret,
            )
        except SignatureDenied as exc:
            raise HTTPException(status_code=401,detail={"code":exc.args[0]}) from exc
        if (action.account_id!=int(account) or action.inbox_id!=int(inbox)):
            raise HTTPException(status_code=403,detail={"code":"outside_approved_inbox"})
        try:
            await require_assisted_quote_ttl(db)
            await require_private_fields_ttl(db)
            return await prepare_from_private_vault(
                db,owner_id=owner_id,
                account_id=action.account_id,inbox_id=action.inbox_id,
                conversation_id=action.conversation_id,
                intent_id=action.intent_id,contact_id=action.source_contact_id,
                current_message_id=action.source_message_id,
                expected_vault_ref=action.vault_ref,
                expected_vault_revision=action.vault_revision,
                receiver_country_code=action.receiver_country_code,
                country_id=action.country_id,city_id=action.city_id,
                district_id=action.district_id,courier_id=action.courier_id,
                selected_rate_id=action.selected_rate_id,
                discount_code=action.discount_code,
                products=[p.model_dump(exclude_none=True) for p in action.products],
                accepted_methods=list(action.accepted_methods),
                branch_id=action.branch_id,
                enabled=True,
            )
        except (RetentionNotReady,PrivateOrderFieldDenied,PrivateOrderAssemblyDenied,
                PrepareDenied) as exc:
            raise HTTPException(status_code=409,detail={"code":str(exc)}) from exc

    @router.post("/signed-prepare")
    async def signed_prepare(request: Request) -> dict:
        """Authorize trusted Chatwoot service to prepare an UNPAID order.

        This never POSTs to Salla. All catalog, carrier and payment-method
        facts are re-read by Mezan. A separate verified inbound customer
        confirmation and an independent create-order permission are required
        before the real order is created.
        """
        if os.environ.get("MEZAN_ASSISTED_SALLA_SIGNED_PREPARE_ENABLED", "0") != "1":
            raise HTTPException(status_code=503, detail={"code": "signed_prepare_disabled"})
        owner_id = str(os.environ.get("MEZAN_ASSISTED_SALLA_OWNER_ID") or "").strip()
        secret = str(os.environ.get("MEZAN_ASSISTED_SALLA_PREPARE_HMAC_SECRET") or "").encode()
        account = str(os.environ.get("MEZAN_ASSISTED_SALLA_CHATWOOT_ACCOUNT") or "")
        inbox = str(os.environ.get("MEZAN_ASSISTED_SALLA_CHATWOOT_INBOX") or "")
        if (not owner_id or len(secret) < 32 or not account.isdigit()
                or not inbox.isdigit()):
            raise HTTPException(status_code=503, detail={"code": "prepare_scope_not_configured"})
        try:
            raw = await read_bounded_action_body(request)
        except BodyTooLarge as exc:
            raise HTTPException(
                status_code=413, detail={"code": exc.args[0]}
            ) from exc
        try:
            verified = verify_prepare_unpaid_order(
                raw,
                request.headers.get("x-mezan-action-timestamp", ""),
                request.headers.get("x-mezan-action-delivery", ""),
                request.headers.get("x-mezan-action-signature", ""),
                secret,
            )
        except SignatureDenied as exc:
            raise HTTPException(status_code=401, detail={"code": exc.args[0]}) from exc
        if (verified.account_id != int(account)
                or verified.inbox_id != int(inbox)):
            raise HTTPException(status_code=403, detail={"code": "outside_approved_inbox"})
        try:
            await require_assisted_quote_ttl(db)
        except RetentionNotReady as exc:
            raise HTTPException(
                status_code=503, detail={"code": str(exc)}
            ) from exc
        try:
            return await prepare_salla_unpaid_order_intent(
                db,
                user_id=owner_id, intent_id=verified.intent_id,
                inbox_id=str(verified.inbox_id),
                conversation_id=str(verified.conversation_id),
                source_message_id=verified.source_message_id,
                source_contact_id=verified.source_contact_id,
                order=verified.order,
                selected_rate_id=verified.selected_rate_id,
                enabled=(
                    os.environ.get("MEZAN_ASSISTED_SALLA_QUOTE_WRITE_ENABLED", "0")
                    == "1"
                ),
            )
        except PrepareDenied as exc:
            raise HTTPException(
                status_code=exc.status_code, detail={"code": str(exc)}
            ) from exc

    @router.post("/prepare-unpaid-intent")
    async def prepare_unpaid_order_intent(
        request: AssistedPrepareRequest,
        user: dict = Depends(current_user),
    ) -> dict:
        """Owner-only synthetic pilot: verify Salla cart inputs BEFORE order.

        Creation and checkout are separately gated. Do not give owner auth
        to CSA agents. Production chat integration requires a scoped service
        endpoint and signed contact/recipient identity proof.
        """
        role = str((user or {}).get("role") or "").strip().lower()
        if not user or (role != "owner" and user.get("is_owner") is not True):
            raise HTTPException(status_code=403, detail={"code": "owner_only"})
        try:
            await require_assisted_quote_ttl(db)
        except RetentionNotReady as exc:
            raise HTTPException(
                status_code=503, detail={"code": str(exc)}
            ) from exc
        try:
            return await prepare_salla_unpaid_order_intent(
                db,
                user_id=str(user["id"]),
                intent_id=request.intent_id,
                inbox_id=request.inbox_id,
                conversation_id=request.conversation_id,
                order=request.order,
                selected_rate_id=request.selected_rate_id,
                enabled=(
                    os.environ.get("MEZAN_ASSISTED_SALLA_QUOTE_WRITE_ENABLED", "0")
                    == "1"
                ),
            )
        except PrepareDenied as exc:
            raise HTTPException(
                status_code=exc.status_code, detail={"code": str(exc)}
            ) from exc

    @router.get("/capabilities")
    async def get_capabilities(user: dict = Depends(current_user)) -> dict:
        role = str((user or {}).get("role") or "").strip().lower()
        if not user or (role != "owner" and user.get("is_owner") is not True):
            raise HTTPException(status_code=403, detail={"code": "owner_only"})
        doc = await get_integration(db, str(user["id"]))
        return assisted_salla_scope_report(
            doc,
            creation_enabled=(
                os.environ.get("MEZAN_ASSISTED_SALLA_ORDER_POST_ENABLED", "0") == "1"
            ),
            bank_read_enabled=(
                os.environ.get("MEZAN_ASSISTED_SALLA_BANK_REVIEW_READ_ENABLED", "0") == "1"
            ),
        )

    @router.get("/destination-readback")
    async def destination_readback(
        response: Response, user: dict = Depends(current_user),
    ) -> dict:
        """Fixed, owner-only live localization probe; no order or quote writes."""
        headers = {"Cache-Control": "no-store"}
        role = str((user or {}).get("role") or "").strip().lower()
        if not user or (role != "owner" and user.get("is_owner") is not True):
            raise HTTPException(status_code=403, detail={"code": "owner_only"}, headers=headers)
        from auth import account_is_disabled

        owner_id = str(user.get("id") or "").strip()
        if not owner_id or account_is_disabled(user):
            raise HTTPException(status_code=403, detail={"code": "owner_only"}, headers=headers)
        try:
            # No customer fields or user-controlled provider URLs. Reuse the
            # exact same resolver and merchant OAuth client as assisted orders.
            result = await asyncio.wait_for(
                resolve_private_destination(
                    db, owner_id, country_code="SA", city_name="الرياض",
                ),
                timeout=OPTIONS_TIMEOUT_SECONDS,
            )
        except SourceUnavailable:
            raise HTTPException(
                status_code=409, detail={"code": "metadata_scope_or_source_unavailable"},
                headers=headers,
            ) from None
        except DestinationPaginationDenied as exc:
            raise HTTPException(
                status_code=409,
                detail={"code": str(exc), "pagination": exc.diagnostic},
                headers=headers,
            ) from None
        except OrderOptionsDenied as exc:
            # Only allowlisted protocol diagnostics; never forward provider
            # exception messages or payloads to the browser.
            safe = {
                "salla_destination_metadata_unavailable",
                "salla_destination_metadata_invalid",
                "salla_destination_pagination_unverified",
                "salla_destination_pagination_limit",
                "salla_destination_country_ambiguous",
                "salla_destination_city_ambiguous",
            }
            code = str(exc)
            raise HTTPException(
                status_code=409,
                detail={"code": code if code in safe else "destination_readback_unavailable"},
                headers=headers,
            ) from None
        except asyncio.TimeoutError:
            raise HTTPException(
                status_code=504, detail={"code": "destination_readback_timeout"},
                headers=headers,
            ) from None
        except Exception:
            raise HTTPException(
                status_code=503, detail={"code": "destination_readback_unavailable"},
                headers=headers,
            ) from None
        response.headers["Cache-Control"] = "no-store"
        return {
            "country_code": "SA",
            "city_name": "الرياض",
            "country_id": result["country_id"],
            "city_id": result["city_id"],
            "live_destination_metadata_verified": True,
            "order_created": False,
        }

    @router.post("/signed-order-options")
    async def signed_order_options(request: Request) -> dict:
        """Native-only public choices; private destination stays in Mezan."""
        if (os.environ.get("MEZAN_ASSISTED_SALLA_OPTIONS_READ_ENABLED", "0") != "1"
                or os.environ.get("MEZAN_ASSISTED_SALLA_PRIVATE_FIELDS_ENABLED", "0") != "1"):
            raise HTTPException(status_code=503, detail={"code": "order_options_read_disabled"})
        owner_id = str(os.environ.get("MEZAN_ASSISTED_SALLA_OWNER_ID") or "").strip()
        secret = str(os.environ.get("MEZAN_ASSISTED_SALLA_OPTIONS_HMAC_SECRET") or "").encode()
        account = str(os.environ.get("MEZAN_ASSISTED_SALLA_CHATWOOT_ACCOUNT") or "")
        inbox = str(os.environ.get("MEZAN_ASSISTED_SALLA_CHATWOOT_INBOX") or "")
        if not owner_id or len(secret) < 32 or not account.isdigit() or not inbox.isdigit():
            raise HTTPException(status_code=503, detail={"code": "order_options_scope_unconfigured"})
        try:
            raw = await read_bounded_action_body(request)
        except BodyTooLarge as exc:
            raise HTTPException(status_code=413, detail={"code": exc.args[0]}) from None
        try:
            action = verify_order_options(
                raw, request.headers.get("x-mezan-action-timestamp", ""),
                request.headers.get("x-mezan-action-delivery", ""),
                request.headers.get("x-mezan-action-signature", ""), secret,
            )
        except SignatureDenied:
            raise HTTPException(status_code=401, detail={"code": "invalid_order_options_signature"}) from None
        if action.account_id != int(account) or action.inbox_id != int(inbox):
            raise HTTPException(status_code=403, detail={"code": "outside_approved_inbox"})
        try:
            return await read_private_order_options(
                db, owner_id=owner_id, action=action, enabled=True,
                **({"bank_visible_amount_enabled": True} if all(
                    os.environ.get(flag, "0") == "1" for flag in (
                        "MEZAN_ASSISTED_SALLA_BANK_RECEIPT_ENABLED",
                        "MEZAN_ASSISTED_SALLA_BANK_CLASSIFICATION_ONLY_ENABLED",
                        "MEZAN_ASSISTED_SALLA_BANK_SET_REVIEW_STATUS_ENABLED",
                    )
                ) else {}),
            )
        except OrderOptionsDenied as exc:
            raise HTTPException(status_code=409, detail={"code": str(exc)}) from None
        except Exception:
            raise HTTPException(status_code=503, detail={"code": "order_options_unavailable"}) from None

    @router.post("/bank-review/{intent_id}/ensure-under-review")
    async def ensure_bank_status_owner_pilot(
        intent_id: str, user: dict = Depends(current_user),
    ) -> dict:
        """Explicit owner-only, default-OFF Salla custom status update pilot.

        Never update payment.status, Qoyod, GL or fulfillment here. Multiple
        custom statuses share under_review slug; select the exact active
        «بإنتظار المراجعة» target from Salla before at most one status POST.
        """
        role=str((user or {}).get("role") or "").strip().lower()
        if not user or (role!="owner" and user.get("is_owner") is not True):
            raise HTTPException(status_code=403,detail={"code":"owner_only"})
        if os.environ.get("MEZAN_ASSISTED_SALLA_BANK_SET_REVIEW_STATUS_ENABLED","0")!="1":
            raise HTTPException(status_code=503,detail={"code":"bank_status_update_disabled"})
        owner_id=str(user["id"])
        try:
            key=intent_storage_id(owner_id,intent_id)
        except Exception:
            raise HTTPException(status_code=422,detail={"code":"invalid_bank_intent"}) from None
        record=await db.salla_ai_order_intents.find_one({
            "_id":key,"user_id":owner_id,"intent_id":intent_id,
            "pricing_mode":"salla_bank_review",
        })
        if not isinstance(record,dict) or type(record.get("salla_order_id")) is not int:
            raise HTTPException(status_code=404,detail={"code":"verified_bank_order_missing"})
        try:
            return await ensure_bank_review_custom_status(
                db,user_id=owner_id,intent_id=intent_id,
                salla_order_id=record["salla_order_id"],
                request=call_salla,enabled=True,
            )
        except BankStatusDenied as exc:
            raise HTTPException(status_code=409,detail={"code":str(exc)}) from exc

    @router.get("/bank-review/worklist")
    async def get_bank_staff_worklist(
        response: Response,
        limit: int = Query(default=20, ge=1, le=25),
        offset: int = Query(default=0, ge=0, le=1000),
        user: dict = Depends(current_user),
    ) -> dict:
        """Redacted staff-visible bank review queue, NEVER bank settlement.

        The Chatwoot attachment remains protected by Chatwoot staff ACL;
        this returns only the existing source message/attachment identifiers.
        """
        owner_id = await bank_review_reader_scope(user)
        if os.environ.get("MEZAN_ASSISTED_SALLA_BANK_REVIEW_READ_ENABLED", "0") != "1":
            raise HTTPException(status_code=503, detail={"code": "bank_review_read_disabled"})
        response.headers["Cache-Control"] = "private, no-store"
        try:
            result = await list_pending_bank_reviews(
                db, owner_id=owner_id, limit=limit, offset=offset,
            )
            return attach_bank_staff_links(
                result,
                chatwoot_origin=os.environ.get("MEZAN_ASSISTED_SALLA_CHATWOOT_ORIGIN"),
                expected_account_id=os.environ.get("MEZAN_ASSISTED_SALLA_CHATWOOT_ACCOUNT"),
                expected_inbox_id=os.environ.get("MEZAN_ASSISTED_SALLA_CHATWOOT_INBOX"),
            )
        except BankWorklistDenied:
            raise HTTPException(
                status_code=503, detail={"code": "bank_review_worklist_unavailable"}
            ) from None

    @router.get("/bank-review/{intent_id}/receipt")
    async def get_manual_bank_review_receipt(
        intent_id: str, user: dict = Depends(current_user),
    ):
        from .manual_bank_receipt import read_manual_review_attachment, ManualReceiptDenied
        owner_id = await bank_review_reader_scope(user)
        if os.environ.get("MEZAN_ASSISTED_SALLA_BANK_REVIEW_READ_ENABLED", "0") != "1":
            raise HTTPException(status_code=503, detail={"code": "bank_review_read_disabled"})
        try:
            mime, content = await read_manual_review_attachment(db, owner_id=owner_id, intent_id=intent_id)
        except ManualReceiptDenied:
            raise HTTPException(status_code=404, detail={"code": "manual_receipt_unavailable"}) from None
        except Exception:
            raise HTTPException(status_code=503, detail={"code": "manual_receipt_unavailable"}) from None
        extension = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp",
                     "application/pdf": "pdf"}[mime]
        return Response(content=content, media_type=mime, headers={
            "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
            "Content-Disposition": 'attachment; filename="bank-receipt.' + extension + '"',
        })

    @router.get("/bank-review/{intent_id}")
    async def get_bank_review_readback(
        intent_id: str, response: Response, user: dict = Depends(current_user),
    ) -> dict:
        """Read-only bank review facts for authorized Mezan owner pilot.

        Does NOT approve/mark paid; the customer-service reviewer must check
        real bank credit independently before any financial or fulfillment
        action. Broader staff ACL/UI requires separate owner-approved scope.
        """
        owner_id = await bank_review_reader_scope(user)
        if os.environ.get("MEZAN_ASSISTED_SALLA_BANK_REVIEW_READ_ENABLED","0") != "1":
            raise HTTPException(status_code=503,detail={"code":"bank_review_read_disabled"})
        response.headers["Cache-Control"] = "private, no-store"

        async def load_current_order(owner_id: str, reference: str):
            try:
                return await get_order(
                    MongoOrderRepository(db),user_id=owner_id,
                    order_number=reference,
                )
            except OrderNotFoundError as exc:
                raise LookupError("mezan_bank_order_not_synced") from exc

        try:
            # Recover only the reference of the already-created Salla order.
            # Also repairs an interrupted staff-case reference update; never
            # repeat order creation or claim that the transfer was received.
            await recover_salla_reference(
                db, user_id=owner_id, intent_id=intent_id,
                provider_get=call_salla,
            )
            # A merchant may rename/create custom statuses after deployment:
            # resolve the current active, unique review ID from Mezan's OWN
            # authenticated Salla integration on each intentional staff GET.
            # Never infer an ID from a stored slug or another app's token.
            source = await call_salla(
                db, owner_id, "GET", "/orders/statuses",
            )
            if (not isinstance(source, dict)
                    or source.get("success") is False):
                raise BankStatusDenied("bank_review_status_metadata_unavailable")
            review_id = exact_active_review_status(source.get("data"))
            return await read_synced_bank_review(
                db,user_id=owner_id,
                intent_id=intent_id,load_order=load_current_order,
                expected_review_customized_id=review_id,
            )
        except Exception:
            # Do not print bank identifiers or private Chatwoot content.
            raise HTTPException(
                status_code=503,
                detail={"code":"bank_review_readback_unavailable"},
            ) from None

    @router.get("/intents/{intent_id}")
    async def get_intent_status(
        intent_id: str, user: dict = Depends(current_user),
    ) -> dict:
        role = str((user or {}).get("role") or "").strip().lower()
        if not user or (role != "owner" and user.get("is_owner") is not True):
            raise HTTPException(status_code=403, detail={"code": "owner_only"})
        try:
            key = intent_storage_id(str(user["id"]), intent_id)
        except CreationDenied as exc:
            raise HTTPException(
                status_code=exc.status_code, detail={"code": exc.code}
            ) from exc
        record = await db.salla_ai_order_intents.find_one({
            "_id": key, "user_id": str(user["id"]),
        })
        if not record:
            raise HTTPException(status_code=404, detail={"code": "not_found"})
        # Never return payload/customer data, secrets or private quote contents.
        return {
            "state": record.get("state"),
            "salla_order_id": record.get("salla_order_id"),
            "reference_id": record.get("reference_id"),
            "needs_reconciliation": record.get("state") == "unknown",
        }

    @router.post("/create-confirmed")
    async def create_confirmed(
        request: AssistedCreateRequest,
        user: dict = Depends(current_user),
    ) -> dict:
        # This owner-only preview does not grant chat agents owner credentials.
        # Later trusted service-to-service access must go through Action Gateway.
        role = str((user or {}).get("role") or "").strip().lower()
        if not user or (role != "owner" and user.get("is_owner") is not True):
            raise HTTPException(status_code=403, detail={"code": "owner_only"})
        try:
            return await create_confirmed_salla_order(
                db,
                user_id=str(user["id"]),
                actor_id=str(user["id"]),
                intent_id=request.intent_id,
                inbox_id=request.inbox_id,
                conversation_id=request.conversation_id,
                order=request.order,
                post_salla=call_salla,
                bank_review_status_setter=(
                    ensure_bank_review_custom_status
                    if os.environ.get(
                        "MEZAN_ASSISTED_SALLA_BANK_SET_REVIEW_STATUS_ENABLED","0"
                    ) == "1" else None
                ),
                enabled=(
                    os.environ.get("MEZAN_ASSISTED_SALLA_ORDER_POST_ENABLED", "0") == "1"
                ),
            )
        except CreationDenied as exc:
            raise HTTPException(
                status_code=exc.status_code, detail={"code": exc.code}
            ) from exc

    @router.post("/signed-confirmation")
    async def signed_confirmation(request: Request) -> dict:
        """Record customer consent without authorizing a Salla POST.

        This endpoint is independently feature-gated, so a pilot can verify
        signed Chatwoot consent safely while order creation remains OFF.
        Only the native worker may sign after a canonical current-message read.
        """
        if os.environ.get("MEZAN_ASSISTED_SALLA_CONFIRMATION_ENABLED", "0") != "1":
            raise HTTPException(status_code=503, detail={"code": "confirmation_disabled"})
        owner_id = str(os.environ.get("MEZAN_ASSISTED_SALLA_OWNER_ID") or "").strip()
        secret = str(os.environ.get("MEZAN_ASSISTED_SALLA_CONFIRMATION_HMAC_SECRET") or "").encode()
        account = str(os.environ.get("MEZAN_ASSISTED_SALLA_CHATWOOT_ACCOUNT") or "")
        inbox = str(os.environ.get("MEZAN_ASSISTED_SALLA_CHATWOOT_INBOX") or "")
        if (not owner_id or len(secret) < 32 or
                not account.isdigit() or not inbox.isdigit()):
            raise HTTPException(status_code=503, detail={"code": "action_scope_not_configured"})
        try:
            raw = await read_bounded_action_body(request)
        except BodyTooLarge as exc:
            raise HTTPException(
                status_code=413, detail={"code": exc.args[0]}
            ) from exc
        delivery = request.headers.get("x-mezan-action-delivery", "")
        try:
            verified = verify_confirmation(
                raw, request.headers.get("x-mezan-action-timestamp", ""),
                delivery,
                request.headers.get("x-mezan-action-signature", ""),
                secret,
            )
        except SignatureDenied as exc:
            raise HTTPException(
                status_code=401, detail={"code": exc.args[0]}
            ) from exc
        try:
            return await persist_signed_confirmation(
                db,
                owner_id=owner_id,
                expected_account_id=int(account),
                expected_inbox_id=int(inbox),
                action=verified,
            )
        except ConfirmationDenied as exc:
            raise HTTPException(
                status_code=exc.status_code, detail={"code": exc.args[0]}
            ) from exc

    @router.post("/signed-checkout")
    async def signed_checkout(request: Request) -> dict:
        """Read a Salla checkout URL already present on the Mezan order.

        No generation, no browser clipboard, no raw customer lookup or order
        number from the caller. Separate read-only capability from Salla POST.
        """
        if os.environ.get("MEZAN_ASSISTED_SALLA_CHECKOUT_READ_ENABLED", "0") != "1":
            raise HTTPException(status_code=503, detail={"code": "checkout_read_disabled"})
        owner_id = str(os.environ.get("MEZAN_ASSISTED_SALLA_OWNER_ID") or "").strip()
        secret = str(os.environ.get("MEZAN_ASSISTED_SALLA_CHECKOUT_HMAC_SECRET") or "").encode()
        account = str(os.environ.get("MEZAN_ASSISTED_SALLA_CHATWOOT_ACCOUNT") or "")
        inbox = str(os.environ.get("MEZAN_ASSISTED_SALLA_CHATWOOT_INBOX") or "")
        host_setting = str(os.environ.get("MEZAN_ASSISTED_SALLA_CHECKOUT_ALLOWED_HOSTS") or "")
        allowed_hosts = frozenset(
            h.strip().lower() for h in host_setting.split(",") if h.strip()
        )
        if (not owner_id or len(secret) < 32 or not account.isdigit()
                or not inbox.isdigit() or not allowed_hosts
                or any("/" in host or ":" in host or "@" in host
                       or host in {"localhost", "127.0.0.1"}
                       for host in allowed_hosts)):
            raise HTTPException(status_code=503, detail={"code": "checkout_scope_not_configured"})
        try:
            raw = await read_bounded_action_body(request)
        except BodyTooLarge as exc:
            raise HTTPException(
                status_code=413, detail={"code": exc.args[0]}
            ) from exc
        try:
            action = verify_checkout_read(
                raw, request.headers.get("x-mezan-action-timestamp", ""),
                request.headers.get("x-mezan-action-delivery", ""),
                request.headers.get("x-mezan-action-signature", ""), secret,
            )
        except SignatureDenied as exc:
            raise HTTPException(
                status_code=401, detail={"code": exc.args[0]}
            ) from exc
        if (action.account_id != int(account)
                or action.inbox_id != int(inbox)):
            raise HTTPException(status_code=403, detail={"code": "outside_approved_inbox"})

        # An API-created order can have a numeric Salla ID before the
        # human-facing order reference is present in the initial response.
        # Recover that reference using an authenticated Salla GET only.
        # This never makes a second Salla POST or changes payment state.
        try:
            recovery = await recover_salla_reference(
                db, user_id=owner_id, intent_id=action.intent_id,
                provider_get=call_salla,
            )
        except ReferenceUnverified:
            return {
                "state": "order_reference_unverified",
                "checkout_url": None, "amount_verified": False,
            }
        if recovery["state"] == "reference_not_yet_available":
            return {
                "state": "waiting_for_salla_reference",
                "checkout_url": None, "amount_verified": False,
            }

        async def read_existing_mezan_order(user_id: str, ref: str):
            try:
                return await get_order(
                    MongoOrderRepository(db), user_id=user_id,
                    order_number=ref,
                )
            except OrderNotFoundError as exc:
                raise LookupError("mezan_order_not_synced") from exc

        observation_started = datetime.now(timezone.utc)
        result = await resolve_synced_checkout(
            db,
            owner_id=owner_id,
            intent_id=action.intent_id,
            inbox_id=str(action.inbox_id),
            conversation_id=str(action.conversation_id),
            quote_ref=action.quote_ref,
            quote_digest=action.quote_digest,
            quote_version=action.quote_version,
            confirmation_message_id=action.confirmation_message_id,
            load_order=read_existing_mezan_order,
            allowed_hosts=allowed_hosts,
        )
        # Optional private commercial observation only after native readback.
        # No second order/provider read; never alter checkout response.
        if os.environ.get("AMASI_WHATSAPP_OUTCOME_OBSERVATION_ENABLED") == "1":
            try:
                from order_engine.whatsapp_payment_observation_journal import capture_verified_checkout
                await capture_verified_checkout(
                    db, owner=owner_id, intent_id=action.intent_id, result=result,
                    observed_at=observation_started, checkout_secret=secret)
            except Exception:
                pass
        return result

    @router.post("/signed-action")
    async def signed_action(request: Request) -> dict:
        """Purpose-bound CSA service call, disabled unless specifically enabled.

        The caller signs ONLY opaque refs. Mezan loads the full verified cart
        from its own quote ledger and validates the independent customer
        confirmation. No Salla token or owner credential goes to the worker.
        """
        if os.environ.get("MEZAN_ASSISTED_SALLA_ORDER_POST_ENABLED", "0") != "1":
            raise HTTPException(status_code=503, detail={"code": "creation_disabled"})
        owner_id = str(os.environ.get("MEZAN_ASSISTED_SALLA_OWNER_ID") or "").strip()
        secret = str(os.environ.get("MEZAN_ASSISTED_SALLA_ORDER_HMAC_SECRET") or "").encode()
        configured_account = str(
            os.environ.get("MEZAN_ASSISTED_SALLA_CHATWOOT_ACCOUNT") or ""
        )
        configured_inbox = str(
            os.environ.get("MEZAN_ASSISTED_SALLA_CHATWOOT_INBOX") or ""
        )
        if (not owner_id or len(secret) < 32 or not configured_account.isdigit()
                or not configured_inbox.isdigit()):
            raise HTTPException(status_code=503, detail={"code": "action_scope_not_configured"})
        try:
            raw = await read_bounded_action_body(request)
        except BodyTooLarge as exc:
            raise HTTPException(
                status_code=413, detail={"code": exc.args[0]}
            ) from exc
        delivery = request.headers.get("x-mezan-action-delivery", "")
        try:
            action = verify_action(
                raw,
                request.headers.get("x-mezan-action-timestamp", ""),
                delivery,
                request.headers.get("x-mezan-action-signature", ""),
                secret,
            )
        except SignatureDenied as exc:
            raise HTTPException(status_code=401, detail={"code": exc.args[0]}) from exc
        if (action.account_id != int(configured_account)
                or action.inbox_id != int(configured_inbox)):
            raise HTTPException(status_code=403, detail={"code": "outside_approved_inbox"})

        quote = await db.salla_ai_order_quotes.find_one({
            "user_id": owner_id,
            "intent_id": action.intent_id,
            "inbox_id": str(action.inbox_id),
            "conversation_id": str(action.conversation_id),
            "quote_ref": action.quote_ref,
        })
        if (not quote or quote.get("version") != action.quote_version
                or quote.get("payload_digest") != action.quote_digest):
            raise HTTPException(status_code=409, detail={"code": "quote_reference_not_verified"})
        confirmation = await db.salla_ai_order_confirmations.find_one({
            "user_id": owner_id, "intent_id": action.intent_id,
            "inbox_id": str(action.inbox_id),
            "conversation_id": str(action.conversation_id),
        })
        if (not confirmation or
                str(confirmation.get("message_id")) != str(action.confirmation_message_id)):
            raise HTTPException(status_code=409, detail={"code": "confirmation_reference_missing"})
        # If quote preparation read the encrypted private customer vault,
        # prevent a different edit/revision from being submitted even if
        # another worker changes fields concurrently after initial validation.
        if quote.get("private_vault_revision") is not None:
            try:
                await require_unchanged_private_vault(
                    db, owner_id=owner_id,
                    account_id=action.account_id,
                    inbox_id=action.inbox_id,
                    conversation_id=action.conversation_id,
                    intent_id=action.intent_id,
                    contact_id=quote.get("source_contact_id"),
                    expected_revision=quote["private_vault_revision"],
                    expected_vault_ref=quote.get("private_vault_ref"),
                )
            except PrivateOrderFieldDenied:
                raise HTTPException(
                    status_code=409,
                    detail={"code": "private_order_fields_changed_or_expired"},
                ) from None
        try:
            # Full customer/product/address data comes from Mezan storage,
            # never from the AI caller or signed action body.
            # New source records never persist raw customer/order PII.
            # Transitional legacy authoritative quotes are supported only by
            # the explicit older source; new unpriced quotes MUST be encrypted.
            if quote.get("source") == "mezan_authoritative_quote_v1":
                order = PendingOrder.model_validate(quote.get("order_payload"))
            else:
                order = decrypt_order_payload(
                    quote.get("encrypted_order_payload"),
                    owner_id=owner_id, intent_id=action.intent_id,
                )
            if order_digest(order) != action.quote_digest:
                raise ValueError("quote mismatch")
        except (EncryptedOrderUnavailable, ValueError, TypeError):
            raise HTTPException(status_code=409, detail={"code": "verified_payload_missing"}) from None

        # Durable delivery replay fence in Mongo; unique native _id across pods.
        delivery_key = hashlib.sha256(
            (owner_id + ":" + delivery).encode("utf-8")
        ).hexdigest()
        try:
            await db.salla_ai_action_deliveries.insert_one({
                "_id": delivery_key,
                "owner_id": owner_id,
                "intent_id": action.intent_id,
                "digest": action.quote_digest,
                "created_at": datetime.now(timezone.utc),
            })
        except Exception:
            previous = await db.salla_ai_action_deliveries.find_one({
                "_id": delivery_key,
                "owner_id": owner_id,
            })
            if (not previous or previous.get("intent_id") != action.intent_id
                    or previous.get("digest") != action.quote_digest):
                raise HTTPException(status_code=503, detail={"code": "delivery_ledger_busy"})
            return {"state": "replayed_delivery", "order_id": None}

        try:
            return await create_confirmed_salla_order(
                db,
                user_id=owner_id,
                actor_id="signed-customer-service",
                intent_id=action.intent_id,
                inbox_id=str(action.inbox_id),
                conversation_id=str(action.conversation_id),
                order=order,
                post_salla=call_salla,
                bank_review_status_setter=(
                    ensure_bank_review_custom_status
                    if os.environ.get(
                        "MEZAN_ASSISTED_SALLA_BANK_SET_REVIEW_STATUS_ENABLED","0"
                    ) == "1" else None
                ),
                enabled=True,
            )
        except CreationDenied as exc:
            raise HTTPException(
                status_code=exc.status_code, detail={"code": exc.code}
            ) from exc

    from .manual_draft import mount_manual_draft_routes

    mount_manual_draft_routes(router, db, current_user)
    from .manual_owner_order import mount_manual_owner_routes
    mount_manual_owner_routes(router, db, current_user)
    return router
