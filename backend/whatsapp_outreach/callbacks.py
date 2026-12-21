"""Consume only events authenticated by the existing Meta inbound adapter."""
import hashlib
from datetime import timedelta

from .policy import STOP_PAYLOAD, customer_key, phone
from .service import utcnow
from .store import OutreachStore, _utc


async def observe_verified_message(db, context, message):
    store = OutreachStore(db)
    settings = await store.settings(context.user_id)
    if not settings or settings.get("channel_id") != context.channel_id or str(settings.get("merchant_id")) != context.merchant_id:
        return
    if message.direction != "inbound" or message.sender_type != "customer":
        return
    now = utcnow()
    connected = settings.get("connection_verified_at")
    if (connected and _utc(message.occurred_at) >= _utc(connected)
            and now - timedelta(minutes=15) <= _utc(message.occurred_at) <= now + timedelta(minutes=5)):
        await store.rows.update_one({"_id": settings["_id"], "channel_id": context.channel_id},
                                    {"$set": {"callback_verified_at": now}})
    payload = message.content_payload
    interactive = payload.get("interactive") if isinstance(payload.get("interactive"), dict) else {}
    button = payload.get("button") or interactive.get("button_reply") or {}
    button = button if isinstance(button, dict) else {}
    stop = (button.get("payload") == STOP_PAYLOAD or button.get("id") == STOP_PAYLOAD
            or str(payload.get("text", "")).strip() == "إيقاف الرسائل")
    secret = message.customer_mobile or message.external_customer_id
    if not stop or secret is None:
        return
    try:
        key = customer_key(context.user_id, phone(secret.get_secret_value()))
    except ValueError:
        return
    await store.rows.update_one({"_id": f"consent:{context.user_id}:{key}"}, {
        "$set": {"kind": "consent", "owner": context.user_id, "customer_key": key,
                  "granted": False, "updated_at": now, "source": "verified_whatsapp_opt_out"},
    }, upsert=True)


async def observe_verified_status(db, context, event):
    store = OutreachStore(db)
    settings = await store.settings(context.user_id)
    if not settings or settings.get("channel_id") != context.channel_id or str(settings.get("merchant_id")) != context.merchant_id:
        return
    key = hashlib.sha256(event.external_message_id.encode()).hexdigest()
    selector = {"kind": "job", "owner": context.user_id}
    reference = getattr(event, "outreach_reference", None)
    selector.update({"callback_key": reference} if reference else {"provider_message_key": key})
    event_state = event.delivery_state
    # Signed provider callbacks can resolve an unknown ACK, but never resend.
    predecessors = {"sent": ["accepted", "uncertain", "dispatching"],
                    "delivered": ["accepted", "sent", "failed", "uncertain", "dispatching"],
                    "read": ["accepted", "sent", "failed", "delivered", "uncertain", "dispatching"],
                    "failed": ["accepted", "sent", "uncertain", "dispatching"]}
    selector["state"] = {"$in": predecessors.get(event_state, [])}
    await store.rows.update_one(selector, {"$set": {"state": event_state, "provider_message_key": key,
                                                   "delivery_observed_at": utcnow()}})
