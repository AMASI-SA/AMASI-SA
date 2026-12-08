"""Refresh an existing private WhatsApp payment observation after native sync.

The verified payment inbox owns authorization and processing. This optional
post-completion observer never creates an order/journal row, invokes Salla,
reopens a financial job or treats a payment as a retained sale.
"""
import asyncio
from datetime import datetime, timezone
import os
import re

if __package__:
    from .whatsapp_payment_observation_journal import COLLECTION, STATES
    from .whatsapp_sales_outcome_evidence import _ref
    from .whatsapp_sales_outcomes import TOKEN
else:
    from whatsapp_payment_observation_journal import COLLECTION, STATES
    from whatsapp_sales_outcome_evidence import _ref
    from whatsapp_sales_outcomes import TOKEN

NUMERIC = re.compile(r"[1-9][0-9]{0,17}\Z", re.ASCII)


def _id(value):
    if type(value) is int:
        value = str(value)
    return value if type(value) is str and NUMERIC.fullmatch(value) else None


async def refresh_existing_observation(db, *, item, now, load_order=None,
                                       payment_evidence=None, environ=None):
    """Call ONLY after the existing owner-verified payment job finishes done.

    One indexed private lookup; an unmatched order never triggers a canonical
    order read. Known orders get one local read and one conditional update.
    The read-start time fences concurrent observations. No extra retries.
    """
    env = os.environ if environ is None else environ
    if (env.get("AMASI_WHATSAPP_OUTCOME_OBSERVATION_ENABLED") != "1"
            or type(item) is not dict
            or not isinstance(now, datetime) or now.utcoffset() is None):
        return "skipped"
    owner = item.get("user_id")
    event = item.get("event")
    if (type(owner) is not str or not owner
            or owner != env.get("AMASI_WHATSAPP_OUTCOME_OWNER_ID")
            or type(event) is not dict or event.get("event") != "order.payment.updated"):
        return "skipped"
    raw = event.get("data")
    if type(raw) is not dict:
        return "unavailable"
    oid, ref = _id(raw.get("id")), _id(item.get("order_number"))
    if (oid is None or ref is None
            or any(_id(raw[k]) != ref for k in ("reference_id","order_number")
                   if raw.get(k) is not None)
            or not any(raw.get(k) is not None for k in ("reference_id","order_number"))):
        return "unavailable"
    try:
        secret = bytes.fromhex(env.get("AMASI_WHATSAPP_OUTCOME_KEY_HEX",""))
        if not 32 <= len(secret) <= 128:
            return "unavailable"
        stamp = now.astimezone(timezone.utc)
        key = _ref(secret,owner,"order",oid)
        owner_ref = _ref(secret,owner,"owner",owner)
        collection = db[COLLECTION]
        selector = {"_id":key,"owner_ref":owner_ref,"expires_at":{"$gt":stamp}}
        saved = await collection.find_one(selector,
            {"_id":1,"schema":1,"owner_ref":1,"opportunity_ref":1,
             "retained_outcome_verified":1,"contribution_verified":1})
        if (type(saved) is not dict or saved.get("_id") != key or saved.get("owner_ref") != owner_ref
                or saved.get("schema") != "wa_assisted_payment_observation_v1"
                or type(saved.get("opportunity_ref")) is not str
                or TOKEN.fullmatch(saved["opportunity_ref"]) is None
                or saved.get("retained_outcome_verified") is not False
                or saved.get("contribution_verified") is not False):
            return "unavailable"
        if load_order is None:
            from order_engine.repository import MongoOrderRepository
            from order_engine.service import get_order
            async def load_order(owner_id, number):
                return await get_order(MongoOrderRepository(db),user_id=owner_id,order_number=number)
        order = await load_order(owner,ref)
        if _id(getattr(order,"order_id",None)) != oid or _id(getattr(order,"order_number",None)) != ref:
            return "unavailable"
        if payment_evidence is None:
            from salla_order_creation.checkout_readback import _online_payment_evidence
            payment_evidence = _online_payment_evidence
        evidence = payment_evidence(order)
        if (type(evidence) is not dict or evidence.get("payment_state_verified") is not True
                or evidence.get("payment_state") not in STATES):
            return "unavailable"
        changed = await collection.update_one({**selector,"opportunity_ref":saved["opportunity_ref"],
            "schema":"wa_assisted_payment_observation_v1","retained_outcome_verified":False,
            "contribution_verified":False,"observed_at":{"$lt":stamp}},
            {"$set":{"payment_observation":evidence["payment_state"],"observed_at":stamp}},upsert=False)
        return "updated" if changed.matched_count == 1 else "unchanged"
    except Exception:
        return "unavailable"


async def after_completed_payment(db, item, *, now):
    """Bound optional overhead, never change the existing worker result."""
    if os.environ.get("AMASI_WHATSAPP_OUTCOME_OBSERVATION_ENABLED") != "1":
        return "skipped"
    try:
        return await asyncio.wait_for(refresh_existing_observation(db,item=item,now=now),timeout=1.5)
    except Exception:
        return "unavailable"
