"""Optional internal manual staff-to-order evidence. No route or activation."""
import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import re

from .manual_confirmation import MANUAL_CHANNEL, MANUAL_INBOX, _proof_key
from .service import intent_storage_id, _utc
from .checkout_readback import _online_payment_evidence

COLLECTION="wa_manual_staff_order_links_v1"
STAFF_INDEX="wa_manual_staff_unique_v1"
TTL_INDEX="wa_manual_staff_ttl_v1"
HEX=re.compile(r"[a-f0-9]{64}\Z",re.ASCII)
INTENT=re.compile(r"manual-[a-f0-9]{32}\Z",re.ASCII)
FIELDS=frozenset(("schema","owner_ref","intent_ref","staff_ref","observed_at",
                  "retention_until","issued_at","expires_at","signature"))
CREATED=frozenset(("created","created_amount_unverified","created_bank_review_pending"))
RETENTION=90*86400


def ref(secret,owner,namespace,value):
    body=json.dumps([owner,namespace,value],ensure_ascii=True,separators=(",",":")).encode("ascii")
    return hmac.new(secret,body,hashlib.sha256).hexdigest()


def verify_receipt(receipt, *, owner, intent_id, secret, now):
    if (type(receipt) is not dict or set(receipt)!=FIELDS
            or receipt.get("schema")!="amasi_manual_staff_link_v1"
            or type(owner) is not str or not 1<=len(owner)<=200
            or type(intent_id) is not str or INTENT.fullmatch(intent_id) is None
            or type(secret) is not bytes or not 32<=len(secret)<=128
            or not isinstance(now,datetime) or now.utcoffset() is None
            or any(type(receipt[k]) is not str or HEX.fullmatch(receipt[k]) is None
                   for k in ("owner_ref","intent_ref","staff_ref","signature"))
            or any(type(receipt[k]) is not int or not 0<receipt[k]<253402300799
                   for k in ("observed_at","retention_until","issued_at","expires_at"))):
        return False
    stamp=int(now.timestamp())
    observed,retention,issued,expires=(receipt[k] for k in
                                      ("observed_at","retention_until","issued_at","expires_at"))
    if not (observed<=issued<=stamp+10 and stamp<expires<=min(issued+300,retention)
            and retention==observed+RETENTION):
        return False
    unsigned={k:v for k,v in receipt.items() if k!="signature"}
    wire=json.dumps(unsigned,ensure_ascii=True,sort_keys=True,separators=(",",":")).encode("ascii")
    expected=hmac.new(secret,wire,hashlib.sha256).hexdigest()
    return (hmac.compare_digest(expected,receipt["signature"])
            and hmac.compare_digest(ref(secret,owner,"owner",owner),receipt["owner_ref"])
            and hmac.compare_digest(ref(secret,owner,"intent",intent_id),receipt["intent_ref"]))


async def verified_manual_order_link(db, *, owner, intent_id, receipt, secret,
                                     now, authorize, load_order):
    """One scoped intent read, one canonical order read. No provider writes.

    Trusted host must independently authenticate explicit owner selection of
    this exact staff_ref and intent (not mere permission to create an order).
    The shared dedicated key must be independently provisioned and distinct
    from catalog, checkout, local observer, and payment journal secrets.
    No model argument, heuristic join, or public request is accepted here.
    """
    unavailable={"status":"unavailable"}
    if not callable(authorize) or not callable(load_order):
        return unavailable
    try:
        if not verify_receipt(receipt,owner=owner,intent_id=intent_id,secret=secret,now=now):
            return unavailable
        async def allowed():
            return await asyncio.wait_for(authorize(owner,intent_id,receipt["staff_ref"]),timeout=1.5) is True
        if not await allowed():
            return unavailable
        scope={"_id":intent_storage_id(owner,intent_id),"user_id":owner,"actor_id":owner,
               "intent_id":intent_id,"inbox_id":MANUAL_INBOX,"conversation_id":intent_id,
               "confirmation_channel":MANUAL_CHANNEL}
        fields={k:1 for k in (*scope,"state","manual_approval_ref","created_at",
                              "salla_order_id","reference_id")}
        row=await asyncio.wait_for(db["salla_ai_order_intents"].find_one(scope,fields),timeout=1.5)
        if (type(row) is not dict or any(row.get(k)!=v for k,v in scope.items())
                or row.get("state") not in CREATED
                or row.get("manual_approval_ref")!="manual."+_proof_key(owner,intent_id)):
            return unavailable
        created=_utc(row.get("created_at"))
        if (created is None or not receipt["observed_at"]<=created.timestamp()<=now.timestamp()):
            return unavailable
        oid,number=row.get("salla_order_id"),row.get("reference_id")
        if type(oid) is not int or type(number) is not int or min(oid,number)<=0:
            return unavailable
        order=await asyncio.wait_for(load_order(owner,str(number)),timeout=2)
        if (str(getattr(order,"order_id",""))!=str(oid)
                or str(getattr(order,"order_number",""))!=str(number)
                or not await allowed()):
            return unavailable
        evidence=_online_payment_evidence(order)
        state=evidence.get("payment_state") if evidence.get("payment_state_verified") is True else None
        return {"status":"verified_explicit_link",
                "record":{"_id":ref(secret,owner,"order",str(oid)),
                          "schema":"wa_manual_staff_order_link_v1",
                          "owner_ref":receipt["owner_ref"],"staff_ref":receipt["staff_ref"],
                          "intent_ref":receipt["intent_ref"],"linked_at":now.astimezone(timezone.utc),
                          "expires_at":datetime.fromtimestamp(receipt["retention_until"],timezone.utc)},
                "payment_observation":state if state in ("paid","partial","pending") else "unknown",
                "retained_outcome_verified":False,"contribution_verified":False,
                "all_opportunities_verified":False,"conversion_percent":None}
    except Exception:
        return unavailable


def _indexes_valid(indexes):
    if type(indexes) is not dict:
        return False
    unique,ttl=indexes.get(STAFF_INDEX),indexes.get(TTL_INDEX)
    return (type(unique) is dict and unique.get("key")==[("staff_ref",1)]
            and unique.get("unique") is True and not unique.get("sparse")
            and "partialFilterExpression" not in unique
            and type(ttl) is dict and ttl.get("key")==[("expires_at",1)]
            and ttl.get("expireAfterSeconds")==0)


async def install_link_indexes(collection):
    """Explicit separately approved migration; never invoked by verification."""
    await collection.create_index([("staff_ref",1)],unique=True,name=STAFF_INDEX)
    await collection.create_index([("expires_at",1)],expireAfterSeconds=0,name=TTL_INDEX)
    if not _indexes_valid(await collection.index_information()):
        raise RuntimeError("manual_link_indexes_unverified")


async def save_verified_link(collection, result, *, now):
    """Internal trusted result only, fixed retention; no overwrite/retry."""
    if type(result) is not dict or result.get("status")!="verified_explicit_link":
        return "unavailable"
    row=result.get("record")
    if (type(row) is not dict or set(row)!={"_id","schema","owner_ref","staff_ref",
                                           "intent_ref","linked_at","expires_at"}
            or row.get("schema")!="wa_manual_staff_order_link_v1"
            or any(type(row[k]) is not str or HEX.fullmatch(row[k]) is None
                   for k in ("_id","owner_ref","staff_ref","intent_ref"))
            or not isinstance(now,datetime) or now.utcoffset() is None
            or any(not isinstance(row[k],datetime) or row[k].utcoffset() is None
                   for k in ("linked_at","expires_at"))
            or not row["linked_at"]<=now<row["expires_at"]
            or row["expires_at"]-row["linked_at"]>timedelta(days=90)):
        return "unavailable"
    try:
        if not _indexes_valid(await asyncio.wait_for(collection.index_information(),timeout=1.5)):
            return "unavailable"
        await asyncio.wait_for(collection.insert_one(dict(row)),timeout=1.5)
        return "recorded"
    except Exception:
        return "unavailable"
