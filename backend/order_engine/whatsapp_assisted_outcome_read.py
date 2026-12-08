"""Read one verified assisted-order intent and canonical payment observation.

Internal-only source adapter for future mature outcome reconciliation.
A paid observation is not a retained sale; no customer history, guessed
conversation-to-order joins, provider calls, writes, or background scans.
"""
import asyncio
import hashlib
import re

if __package__:
    from .whatsapp_sales_outcome_evidence import _ref
else:
    from whatsapp_sales_outcome_evidence import _ref

CREATED = frozenset(("created", "created_amount_unverified", "created_bank_review_pending"))
ID = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z", re.ASCII)
DIGEST = re.compile(r"[a-f0-9]{64}\Z", re.ASCII)


async def observe_assisted_payment(db, *, owner, intent_id, inbox_id, conversation_id,
                                   quote_digest, quote_version, secret, load_order,
                                   payment_evidence=None):
    """Scope comes from an authenticated host-held original intent, not model args.

    load_order must be the existing merchant-scoped canonical Mezan read.
    payment_evidence defaults to native checkout readback's strict online
    evidence; test injection is local only. Bank/COD remain unknown here.
    """
    if (type(owner) is not str or not 1 <= len(owner) <= 200
            or any(type(x) is not str or ID.fullmatch(x) is None
                   for x in (intent_id,inbox_id,conversation_id))
            or type(quote_digest) is not str or DIGEST.fullmatch(quote_digest) is None
            or type(quote_version) is not int or quote_version < 1
            or type(secret) is not bytes or len(secret) < 32 or not callable(load_order)):
        raise ValueError("invalid_assisted_outcome_scope")
    unavailable = {"status":"unavailable"}
    storage_id = hashlib.sha256(f"{owner}\n{intent_id}".encode()).hexdigest()
    fields = {k:1 for k in ("user_id","intent_id","inbox_id","conversation_id",
                           "state","payload_digest","quote_version","confirmation_channel",
                           "confirmation_message_id","salla_order_id","reference_id")}
    try:
        intent = await asyncio.wait_for(db["salla_ai_order_intents"].find_one(
            {"_id":storage_id,"user_id":owner}, fields), timeout=1.5)
        if (type(intent) is not dict or intent.get("user_id") != owner
                or intent.get("intent_id") != intent_id or intent.get("inbox_id") != inbox_id
                or intent.get("conversation_id") != conversation_id
                or intent.get("state") not in CREATED
                or intent.get("confirmation_channel") is not None
                or not str(intent.get("confirmation_message_id") or "").isdigit()
                or int(intent["confirmation_message_id"]) <= 0
                or intent.get("payload_digest") != quote_digest
                or intent.get("quote_version") != quote_version):
            return unavailable
        oid, ref = intent.get("salla_order_id"), intent.get("reference_id")
        if type(oid) is not int or type(ref) is not int or min(oid,ref) <= 0:
            return unavailable
        order = await asyncio.wait_for(load_order(owner,str(ref)),timeout=2)
        if (str(getattr(order,"order_id","")) != str(oid)
                or str(getattr(order,"order_number","")) != str(ref)):
            return unavailable
        if payment_evidence is None:
            from salla_order_creation.checkout_readback import _online_payment_evidence
            payment_evidence = _online_payment_evidence
        evidence = payment_evidence(order)
        state = evidence.get("payment_state") if type(evidence) is dict and evidence.get("payment_state_verified") is True else None
        return {"status":"matched_observation","opportunity_ref":_ref(secret,owner,"opportunity",intent_id),
                "order_ref":_ref(secret,owner,"order",str(oid)),
                "payment_observation":state if state in ("paid","partial","pending") else "unknown",
                "retained_outcome_verified":False,"contribution_verified":False}
    except Exception:
        return unavailable
