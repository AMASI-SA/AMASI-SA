"""Owner-only, disabled-by-default manual unpaid order adapter.

No extra OAuth scopes, no direct payment or financial writes. The same shared
intent writer and single-dispatch service handle catalog/carrier verification,
encrypted quote, independent manual approval and idempotency. Customer data is
never returned in errors. This pilot supports actual supplied new-buyer details;
existing customer IDs require a separate verified lookup before being accepted.
"""

from __future__ import annotations

import asyncio
import json
import os
import re

from fastapi import Depends, Request, Response

from .capabilities import scope_claims
from .customer_identity import new_salla_customer, normalized_mobile
from .http_limits import BodyTooLarge, read_bounded_action_body
from .intent_writer import PrepareDenied, prepare_salla_unpaid_order_intent
from .manual_confirmation import (
    MANUAL_CHANNEL, MANUAL_INBOX, ManualApprovalDenied,
    manual_context_matches, persist_manual_owner_approval,
)
from .manual_draft import _owner, _fail, _products, _HEADERS
from .order_options import MANUAL_COUNTRY_CODES, resolve_selected_destination
from .payload import PendingOrder
from .quote_cipher import decrypt_order_payload
from .retention import require_assisted_quote_ttl
from .service import CreationDenied, create_confirmed_salla_order, intent_storage_id, order_digest
from .checkout_readback import resolve_synced_checkout
from .reference_reconciliation import recover_salla_reference, ReferenceUnverified
from .privacy_http_logs import private_http_request_logs
from .signature import REF, DIGEST
from .manual_bank_receipt import (
    manual_bank_pilot_enabled, stage_manual_bank_receipt, read_manual_receipt_body, ManualReceiptDenied,
)
from .bank_status_guard import ensure_bank_review_custom_status

_PILOT = "MEZAN_MANUAL_SALLA_ORDER_PILOT_ENABLED"
_INTENT = re.compile(r"manual-[0-9a-f]{32}\Z", re.ASCII)
_MAX_ID = 9007199254740991


def _owner_matches(owner_id):
    configured = (os.environ.get("MEZAN_ASSISTED_SALLA_OWNER_ID") or "").strip()
    return bool(configured and configured == owner_id)


def _hosts():
    hosts = frozenset(x.strip().lower() for x in
        (os.environ.get("MEZAN_ASSISTED_SALLA_CHECKOUT_ALLOWED_HOSTS") or "").split(",") if x.strip())
    if any(not re.fullmatch(r"[a-z0-9.-]+", host) or "." not in host
           or host in {"localhost", "127.0.0.1"} for host in hosts):
        return frozenset()
    return hosts


def _enabled(owner_id):
    # Manual pilot can be enabled independently of WhatsApp. Never turn on
    # the signed chat write/read flags merely to test the human workflow.
    return (_owner_matches(owner_id) and bool(_hosts())
            and os.environ.get(_PILOT, "0") == "1")


def _require_enabled(owner_id):
    if not _enabled(owner_id):
        raise _fail(503, "manual_order_pilot_disabled")


async def _integration_check(db, owner_id):
    from salla_integration.service import get_integration
    record = await get_integration(db, owner_id)
    claims = scope_claims((record or {}).get("scope"))
    if (not record or record.get("status") != "connected"
            or "orders.read_write" not in claims
            or not claims.intersection({"metadata.read", "metadata.read_write"})
            or not claims.intersection({"products.read", "products.read_write"})):
        raise _fail(409, "manual_order_scope_unavailable")


def _intent_id(value):
    if type(value) is not str or not _INTENT.fullmatch(value):
        raise _fail(400, "invalid_manual_intent")
    return value


def _id(value):
    return type(value) is int and 0 < value <= _MAX_ID


def _pairs(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate")
        value[key] = item
    return value


def _reject_number(_value):
    raise ValueError("nonfinite")


async def _request_json(request):
    if (request.headers.get("content-type") or "").split(";")[0].strip().lower() != "application/json":
        raise _fail(415, "manual_json_required")
    try:
        raw = await read_bounded_action_body(request, max_body=64 * 1024)
        value = json.loads(raw, object_pairs_hook=_pairs, parse_constant=_reject_number)
    except (BodyTooLarge, ValueError, UnicodeError):
        raise _fail(400, "invalid_manual_order") from None
    if type(value) is not dict:
        raise _fail(400, "invalid_manual_order")
    return value


def parse_manual_order(raw, *, allow_bank=False):
    """Only the actual owner's selected/input fields; never an inferred total."""
    try:
        if (type(raw) is not dict or ("discount_code" in raw and raw["discount_code"] is None)
                or set(raw) - {"discount_code"} != {
                "customer", "receiver", "courier_id", "ship_to", "accepted_methods", "products"}):
            raise ValueError("order shape")
        buyer, receiver, address = (raw[x] for x in ("customer", "receiver", "ship_to"))
        if (type(buyer) is not dict or set(buyer) != {"name", "mobile", "email"}
                or type(receiver) is not dict or set(receiver) != {"name", "phone", "country_code"}
                or type(address) is not dict
                or not {"country", "city", "district", "block", "street_number",
                        "address_line", "postal_code"}.issubset(address)
                or not set(address).issubset({"country", "city", "district", "block",
                        "street_number", "address_line", "postal_code", "short_address",
                        "building_number", "additional_number", "geo_coordinates"})
                or not _id(raw["courier_id"])
                or not _id(address["country"]) or not _id(address["city"])
                or (address["district"] is not None and not _id(address["district"]))
                or type(receiver["country_code"]) is not str
                or receiver["country_code"] not in MANUAL_COUNTRY_CODES
                or raw["accepted_methods"] not in (
                    (["mada"], ["credit_card"], ["bank"]) if allow_bank is True
                    else (["mada"], ["credit_card"]))):
            raise ValueError("invalid selection")
        geo = address.get("geo_coordinates")
        if geo is not None and (
            type(geo) is not dict or set(geo) != {"lat", "lng"}
            or any(type(geo[k]) not in (int, float) for k in ("lat", "lng"))
            or (geo["lat"] == 0 and geo["lng"] == 0)
        ):
            raise ValueError("invalid coordinates")
        rows = raw["products"]
        if not isinstance(rows, list):
            raise ValueError("products")
        for row in rows:
            if type(row) is not dict or type(row.get("options", [])) is not list:
                raise ValueError("options")
            for option in row.get("options", []):
                if (type(option) is not dict or not _id(option.get("id"))
                        or type(option.get("value")) is not list
                        or not all(type(v) is str for v in option["value"])):
                    raise ValueError("option selection")
        buyer = new_salla_customer(**buyer)
        products = _products({"products": rows})
        return PendingOrder.model_validate({
            "customer": buyer.model_dump(exclude_none=True),
            "receiver": {**receiver, "phone": normalized_mobile(receiver["phone"])},
            "courier_id": raw["courier_id"], "ship_to": address,
            "accepted_methods": raw["accepted_methods"],
            "discount_code": raw.get("discount_code"),
            "products": [product.model_dump() for product in products],
        })
    except (ValueError, TypeError, KeyError):
        raise _fail(400, "invalid_or_incomplete_manual_order") from None


async def _manual_dispatch_record(db, owner_id, intent_id):
    return await db.salla_ai_order_intents.find_one({
        "_id": intent_storage_id(owner_id, intent_id), "user_id": owner_id,
        "intent_id": intent_id, "confirmation_channel": MANUAL_CHANNEL,
        "actor_id": owner_id, "inbox_id": MANUAL_INBOX, "conversation_id": intent_id,
    })


def _status(record):
    state = record.get("state")
    return {"state": state, "salla_order_id": record.get("salla_order_id"),
            "reference_id": record.get("reference_id"),
            "needs_reconciliation": state in ("sending", "unknown",
                "created_bank_review_unqueued", "created_bank_review_status_unverified"),
            "amount_verified": False, "checkout_url": None,
            **({"pricing_mode": "salla_bank_review", "staff_review_required": True,
                "bank_credit_confirmed": False} if record.get("pricing_mode") == "salla_bank_review" else {})}


async def _prepare(db, owner_id, intent_id, order):
    await require_assisted_quote_ttl(db)
    existing = await db.salla_ai_order_intents.find_one({
        "_id": intent_storage_id(owner_id, intent_id),
    })
    if existing is not None:
        raise _fail(409, "manual_intent_already_dispatched")
    expected = {"receiver_country_code": order.receiver.country_code,
                "country_id": order.ship_to.country, "city_id": order.ship_to.city,
                "district_id": order.ship_to.district}
    facts = await resolve_selected_destination(
        db, owner_id, country_code=expected["receiver_country_code"],
        country_id=expected["country_id"], city_id=expected["city_id"],
        district_id=expected["district_id"],
    )
    if facts != expected:
        raise _fail(409, "manual_destination_changed")
    return await prepare_salla_unpaid_order_intent(
        db, user_id=owner_id, intent_id=intent_id, inbox_id=MANUAL_INBOX,
        conversation_id=intent_id, order=order, selected_company_id=int(order.courier_id),
        company_identity_only_enabled=True, manual_owner_pilot=True,
        manual_bank_pilot=manual_bank_pilot_enabled(owner_id), enabled=True,
    )


async def _confirm(db, owner_id, data):
    from salla_integration.service import call_salla

    intent_id = _intent_id(data.get("intent_id"))
    if (set(data) != {"intent_id", "quote_ref", "quote_digest", "quote_version", "authorize_unpaid_creation"}
            or type(data.get("quote_ref")) is not str or not REF.fullmatch(data["quote_ref"])
            or type(data.get("quote_digest")) is not str or not DIGEST.fullmatch(data["quote_digest"])
            or type(data.get("quote_version")) is not int or data["quote_version"] < 1
            or data.get("authorize_unpaid_creation") is not True):
        raise _fail(400, "manual_owner_approval_required")
    quote = await db.salla_ai_order_quotes.find_one({
        "user_id": owner_id, "intent_id": intent_id, "inbox_id": MANUAL_INBOX,
        "conversation_id": intent_id, "quote_ref": data["quote_ref"],
    })
    if (not manual_context_matches(quote, owner_id=owner_id, intent_id=intent_id)
            or quote.get("payload_digest") != data["quote_digest"]
            or quote.get("version") != data["quote_version"]):
        raise _fail(409, "manual_quote_not_verified")
    existing = await _manual_dispatch_record(db, owner_id, intent_id)
    if existing is not None:
        if (existing.get("payload_digest") != data["quote_digest"]
                or existing.get("quote_version") != data["quote_version"]):
            raise _fail(409, "manual_intent_mismatch")
        return {**_status(existing), "replayed": True}
    order = decrypt_order_payload(quote.get("encrypted_order_payload"),
                                  owner_id=owner_id, intent_id=intent_id)
    if order_digest(order) != data["quote_digest"]:
        raise _fail(409, "manual_quote_not_verified")
    is_bank = order.accepted_methods == ["bank"]
    if is_bank and not manual_bank_pilot_enabled(owner_id):
        raise _fail(503, "manual_bank_order_pilot_disabled")
    await persist_manual_owner_approval(
        db, owner_id=owner_id, actor_id=owner_id, intent_id=intent_id,
        quote_ref=data["quote_ref"], quote_digest=data["quote_digest"],
        quote_version=data["quote_version"], authorize_unpaid_creation=True,
    )

    async def single_post(database, merchant, method, path, **kwargs):
        if merchant != owner_id:
            raise ValueError("unexpected dispatch")
        # The shared status guard reads the already-created ID and reserves
        # its own one-shot status transition. No generic order mutation.
        if method == "POST" and (path == "/orders" or (
                is_bank and re.fullmatch(r"/orders/[1-9][0-9]*/status", path))):
            if set(kwargs) != {"json"}:
                raise ValueError("unexpected dispatch")
            kwargs["single_post_attempt"] = True
        elif not (is_bank and method == "GET" and not kwargs and (
                path == "/orders/statuses" or re.fullmatch(r"/orders/[1-9][0-9]*", path))):
            raise ValueError("unexpected dispatch")
        with private_http_request_logs():
            return await call_salla(database, merchant, method, path, **kwargs)

    return await create_confirmed_salla_order(
        db, user_id=owner_id, actor_id=owner_id, intent_id=intent_id,
        inbox_id=MANUAL_INBOX, conversation_id=intent_id, order=order,
        post_salla=single_post, enabled=True, manual_owner_pilot=True,
        bank_review_status_setter=ensure_bank_review_custom_status if is_bank else None,
    )


def mount_manual_owner_routes(router, db, current_user):
    from .manual_handoff_routes import mount_owner_routes
    mount_owner_routes(router, db, current_user)
    @router.get("/manual-draft/creation-capability")
    async def capability(response: Response, user: dict = Depends(current_user)):
        owner_id = _owner(user)
        response.headers.update(_HEADERS)
        return {"manual_creation_enabled": _enabled(owner_id),
                "online_only": True, "pricing_mode": "salla_post_create",
                "provider_live_verified": False,
                **({"bank_creation_enabled": True} if _enabled(owner_id)
                   and manual_bank_pilot_enabled(owner_id) else {})}

    @router.post("/manual-draft/{intent_id}/receipt")
    async def upload_receipt(intent_id: str, request: Request, response: Response,
                             user: dict = Depends(current_user)):
        owner_id = _owner(user)
        _require_enabled(owner_id)
        if not manual_bank_pilot_enabled(owner_id):
            raise _fail(503, "manual_bank_order_pilot_disabled")
        intent_id = _intent_id(intent_id)
        existing = await db.salla_ai_order_intents.find_one({
            "_id": intent_storage_id(owner_id, intent_id),
        })
        if existing is not None:
            raise _fail(409, "manual_intent_already_dispatched")
        try:
            content = await read_manual_receipt_body(request)
            result = await stage_manual_bank_receipt(
                db, owner_id=owner_id, intent_id=intent_id,
                mime=(request.headers.get("content-type") or "").strip().lower(),
                content=content, amount=request.headers.get("x-mezan-receipt-amount"),
                currency=request.headers.get("x-mezan-receipt-currency") or None, enabled=True,
            )
        except ManualReceiptDenied:
            raise _fail(400, "manual_receipt_invalid_or_conflicting") from None
        except Exception:
            raise _fail(503, "manual_receipt_storage_unavailable") from None
        response.headers.update(_HEADERS)
        return result

    @router.post("/manual-draft/prepare")
    async def prepare(request: Request, response: Response, user: dict = Depends(current_user)):
        owner_id = _owner(user)
        _require_enabled(owner_id)
        data = await _request_json(request)
        if set(data) != {"intent_id", "order"}:
            raise _fail(400, "invalid_manual_order")
        intent_id = _intent_id(data["intent_id"])
        order = parse_manual_order(data["order"], allow_bank=manual_bank_pilot_enabled(owner_id))
        try:
            await _integration_check(db, owner_id)
            result = await asyncio.wait_for(_prepare(db, owner_id, intent_id, order), timeout=120)
        except PrepareDenied as exc:
            code = str(exc)
            raise _fail(409, code if code in {"discount_lookup_unavailable_or_code_invalid",
                                             "discount_eligibility_unverified"} else "manual_prepare_unverified") from None
        except (CreationDenied, ManualApprovalDenied):
            raise _fail(409, "manual_prepare_unverified") from None
        except asyncio.TimeoutError:
            raise _fail(504, "manual_prepare_timeout") from None
        except Exception as exc:
            from fastapi import HTTPException
            if isinstance(exc, HTTPException):
                raise
            raise _fail(503, "manual_prepare_unavailable") from None
        response.headers.update(_HEADERS)
        return result

    @router.post("/manual-draft/confirm")
    async def confirm(request: Request, response: Response, user: dict = Depends(current_user)):
        owner_id = _owner(user)
        _require_enabled(owner_id)
        data = await _request_json(request)
        try:
            await _integration_check(db, owner_id)
            result = await _confirm(db, owner_id, data)
        except (PrepareDenied, CreationDenied, ManualApprovalDenied):
            raise _fail(409, "manual_confirmation_unverified") from None
        except Exception as exc:
            from fastapi import HTTPException
            if isinstance(exc, HTTPException):
                raise
            # If an unexpected failure occurred after dispatch reservation,
            # the stable intent/status route is the only recovery path.
            raise _fail(503, "manual_confirmation_outcome_unverified") from None
        response.headers.update(_HEADERS)
        return result

    @router.get("/manual-draft/intent/{intent_id}")
    async def status(intent_id: str, response: Response, user: dict = Depends(current_user)):
        owner_id = _owner(user)
        if not _owner_matches(owner_id):
            raise _fail(403, "manual_owner_context_required")
        record = await _manual_dispatch_record(db, owner_id, _intent_id(intent_id))
        if record is None:
            raise _fail(404, "manual_dispatch_not_found")
        response.headers.update(_HEADERS)
        return _status(record)

    @router.get("/manual-draft/intent/{intent_id}/checkout")
    async def checkout(intent_id: str, response: Response, user: dict = Depends(current_user)):
        from salla_integration.service import call_salla
        from order_engine.repository import MongoOrderRepository
        from order_engine.service import get_order, OrderNotFoundError

        owner_id = _owner(user)
        # Existing, already-dispatched manual orders remain readable by the
        # configured owner even if the pilot write switch has been turned off.
        if not _owner_matches(owner_id) or not _hosts():
            raise _fail(503, "manual_checkout_read_disabled")
        intent_id = _intent_id(intent_id)
        record = await _manual_dispatch_record(db, owner_id, intent_id)
        if record is None:
            raise _fail(404, "manual_dispatch_not_found")
        response.headers.update(_HEADERS)
        if record.get("state") not in ("created", "created_amount_unverified"):
            return _status(record)
        quote = await db.salla_ai_order_quotes.find_one({
            "user_id": owner_id, "intent_id": intent_id, "inbox_id": MANUAL_INBOX,
            "conversation_id": intent_id,
        })
        if (not manual_context_matches(quote, owner_id=owner_id, intent_id=intent_id)
                or quote.get("payload_digest") != record.get("payload_digest")
                or quote.get("version") != record.get("quote_version")):
            return {**_status(record), "state": "original_quote_not_verified"}
        try:
            recovery = await recover_salla_reference(
                db, user_id=owner_id, intent_id=intent_id, provider_get=call_salla,
            )
        except ReferenceUnverified:
            return {**_status(record), "state": "order_reference_unverified"}
        if recovery.get("reference_id") is None:
            return {**_status(record), "state": "waiting_for_salla_reference"}

        async def load_order(user_id, reference):
            try:
                return await get_order(MongoOrderRepository(db), user_id=user_id,
                                       order_number=reference)
            except OrderNotFoundError as exc:
                raise LookupError("mezan_order_not_synced") from exc

        return await resolve_synced_checkout(
            db, owner_id=owner_id, intent_id=intent_id, inbox_id=MANUAL_INBOX,
            conversation_id=intent_id, quote_ref=quote["quote_ref"],
            quote_digest=quote["payload_digest"], quote_version=quote["version"],
            confirmation_message_id=None, manual_approval_ref=record.get("manual_approval_ref"),
            load_order=load_order, allowed_hosts=_hosts(),
        )
