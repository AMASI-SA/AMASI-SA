"""Owner-only control plane. Tokens are write-only and encrypted at rest."""
import json
import os
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Request, Response

from customer_intelligence.channel_gateway import build_channel_account_key
from customer_intelligence.foundation import CHANNELS_COLLECTION
from salla_integration.crypto import encrypt_token

from .policy import RATE_VALID_UNTIL, origin
from .provider import MetaProvider, ProviderUnavailable, identifier
from .service import OutreachService, current_release
from .store import OutreachStore

INTENT = "manage-whatsapp-outreach-v1"
CONTROL_ORIGIN = "https://mezansalla.com"
MESSAGES = {
    "same_origin_required": "تعذر التحقق من مصدر الطلب. افتح إعدادات واتساب من موقع ميزان ثم حدّث الصفحة.",
    "settings_changed": "تغيرت الإعدادات. حدّث الصفحة ثم أعد المحاولة.",
    "invalid_daily_limit": "أدخل حدًا يوميًا بين 0.01 و1000 ريال، بمنزلتين عشريتين كحد أقصى.",
    "verified_whatsapp_connection_required": "أكمل ربط رقم واتساب الموثق أولًا.",
    "verified_inbound_callback_required": "لم يتلق ميزان إشعار واتساب موثقًا لهذا الرقم. يلزم التحقق من استقبال إيقاف الرسائل قبل التشغيل.",
    "approved_template_required": "لا يوجد قالب مختار معتمد وجاهز للإرسال بعد.",
    "pricing_review_required": "يلزم تحديث تعرفة الرسائل قبل استئناف الإرسال.",
    "existing_channel_binding_required": "يلزم ربط استقبال الرقم نفسه بميزان والتحقق منه. لا تغيّر ربط البوت الحالي.",
    "pause_before_connection_change": "أوقف الإرسال قبل تعديل اتصال الرقم.",
    "explicit_consent_evidence_required": "سجّل مصدر موافقة العميل على رسائل واتساب.",
    "recipient_market_not_priced": "تعرفة هذا الإعداد تغطي أرقام العملاء السعودية فقط.",
    "billing_currency_not_priced": "عملة حساب ميتا غير مشمولة بتعرفة هذا الإعداد.",
    "verified_release_required": "يلزم تفعيل الإرسال لهذا الإصدار بعد التحقق من نشره.",
}


def failure(code, status=400):
    return HTTPException(status_code=status, detail={"code": code, "message": MESSAGES.get(code, "تعذر إكمال إعداد رسائل واتساب.")})


async def bounded_body(request):
    body = bytearray()
    async for part in request.stream():
        body.extend(part)
        if len(body) > 16_384:
            raise failure("request_too_large", 413)
    try:
        value = json.loads(body)
        if not isinstance(value, dict):
            raise ValueError
        return value
    except (ValueError, UnicodeDecodeError):
        raise failure("invalid_request", 422) from None


def make_whatsapp_outreach_router(db, current_user):
    router = APIRouter(prefix="/whatsapp-outreach", tags=["WhatsApp outreach"])
    store = OutreachStore(db)
    service = OutreachService(db)

    async def owner(request):
        user = await current_user(request)
        if (not isinstance(user, dict) or not user.get("id")
                or not (user.get("role") == "owner" or user.get("is_owner") is True)):
            raise failure("owner_only", 403)
        return str(user["id"])

    async def write(request):
        user_id = await owner(request)
        supplied = request.headers.get("origin", "").strip()
        # The governed client has one public origin. A reverse proxy may use
        # an internal Host; neither Host nor caller-supplied forwarded headers
        # may choose which browser origin is trusted for these owner writes.
        if (request.headers.get("x-mezan-outreach-intent") != INTENT
                or supplied != CONTROL_ORIGIN
                or request.headers.get("sec-fetch-site", "").strip().lower() != "same-origin"):
            raise failure("same_origin_required", 403)
        if request.headers.get("content-type", "").split(";", 1)[0] != "application/json":
            raise failure("json_required", 415)
        return user_id, await bounded_body(request)

    @router.get("/settings")
    async def settings(request: Request, response: Response):
        user_id = await owner(request)
        response.headers["Cache-Control"] = "no-store"
        now = datetime.now(timezone.utc)
        result = await store.status(user_id, now=now)
        current = await store.settings(user_id) or {}
        release = current_release()
        result["source_release_ready"] = bool(release)
        result["source_release_matches"] = bool(release and current.get("active_release_sha") == release)
        result["pricing_valid_until"] = RATE_VALID_UNTIL.isoformat()
        result["ingress_configured"] = (
            os.getenv("MEZAN_WHATSAPP_INGRESS_ENABLED", "").lower() in {"1", "true", "yes", "on"}
            and bool(os.getenv("MEZAN_WHATSAPP_APP_SECRET", ""))
            and bool(os.getenv("MEZAN_WHATSAPP_WEBHOOK_VERIFY_TOKEN", ""))
        )
        return result

    @router.put("/settings")
    async def save(request: Request):
        user_id, body = await write(request)
        try:
            await store.create(user_id, now=datetime.now(timezone.utc))
            changes = {}
            for key in ("cart_enabled", "review_enabled"):
                if key in body:
                    if type(body[key]) is not bool:
                        raise ValueError("invalid_settings")
                    changes[key] = body[key]
            for key in ("cart_delay_minutes", "review_delay_minutes"):
                if key in body:
                    if type(body[key]) is not int or not 30 <= body[key] <= 10_080:
                        raise ValueError("invalid_settings")
                    changes[key] = body[key]
            if set(body) - {"version", "daily_limit_sar", *changes}:
                raise ValueError("invalid_settings")
            await store.configure(user_id, version=body.get("version"), daily_limit=body.get("daily_limit_sar"),
                                  changes=changes, now=datetime.now(timezone.utc))
            return await store.status(user_id, now=datetime.now(timezone.utc))
        except ValueError as exc:
            raise failure(str(exc), 409 if str(exc) == "settings_changed" else 422) from None

    @router.post("/connection")
    async def connect(request: Request):
        user_id, body = await write(request)
        try:
            if set(body) - {"version", "phone_number_id", "waba_id", "store_origin", "access_token", "authorize_sending"}:
                raise ValueError("invalid_connection")
            if body.get("authorize_sending") is not True:
                raise ValueError("sending_authorization_required")
            await store.create(user_id, now=datetime.now(timezone.utc))
            current = await store.settings(user_id)
            if type(body.get("version")) is not int or current.get("version") != body["version"]:
                raise ValueError("settings_changed")
            if current.get("enabled"):
                raise ValueError("pause_before_connection_change")
            phone_id, waba_id = identifier(body.get("phone_number_id")), identifier(body.get("waba_id"))
            store_origin = origin(body.get("store_origin"))
            provider = MetaProvider(body.get("access_token"))
            suffix = await provider.binding(waba_id, phone_id)
            channel = await getattr(db, CHANNELS_COLLECTION).find_one({
                "user_id": user_id, "provider": "whatsapp", "status": "connected", "ingress_enabled": True,
                "external_account_key": build_channel_account_key("whatsapp", phone_id),
            })
            if not channel:
                raise ValueError("existing_channel_binding_required")
            integration = await db.salla_integrations.find_one({"user_id": user_id}, {"store_id": 1})
            if not integration or str(integration.get("store_id")) != str(channel["merchant_id"]):
                raise ValueError("existing_channel_binding_required")
            changed = (current.get("phone_number_id") != phone_id or current.get("waba_id") != waba_id
                       or current.get("channel_id") != channel["channel_id"])
            await store.configure(user_id, version=body.get("version"),
                daily_limit=(await store.status(user_id, now=datetime.now(timezone.utc)))["daily_limit_sar"],
                now=datetime.now(timezone.utc), changes={
                    "phone_number_id": phone_id, "waba_id": waba_id, "store_origin": store_origin,
                    "phone_suffix": suffix, "channel_id": channel["channel_id"],
                    "merchant_id": str(channel["merchant_id"]),
                    "token_ciphertext": encrypt_token(body["access_token"]),
                    "connection_verified_at": datetime.now(timezone.utc),
                    "callback_verified_at": None if changed else current.get("callback_verified_at"),
                })
            return {"connected": True, "phone_suffix": suffix}
        except ProviderUnavailable:
            raise failure("provider_connection_unverified", 422) from None
        except (ValueError, TypeError) as exc:
            # Never echo a submitted token, even in validation errors.
            raise failure(str(exc) if str(exc) in MESSAGES else "connection_not_ready", 422) from None

    @router.post("/activation")
    async def activation(request: Request):
        user_id, body = await write(request)
        try:
            if set(body) != {"version", "enabled"} or type(body.get("enabled")) is not bool:
                raise ValueError("invalid_settings")
            await service.activate(user_id, version=body.get("version"), enabled=body["enabled"])
            return await store.status(user_id, now=datetime.now(timezone.utc))
        except ValueError as exc:
            raise failure(str(exc) if str(exc) in MESSAGES else "activation_not_ready", 409) from None

    @router.put("/consent")
    async def consent(request: Request):
        user_id, body = await write(request)
        try:
            if set(body) != {"phone", "granted", "source"}:
                raise ValueError("invalid_request")
            return await service.consent(user_id, body["phone"], granted=body["granted"], source=body["source"])
        except ValueError as exc:
            raise failure(str(exc) if str(exc) in MESSAGES else "consent_not_saved", 422) from None

    return router
