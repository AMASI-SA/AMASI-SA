"""Optional private assisted-payment observation journal.

Capture only already verified checkout readback observations. No additional
provider/order reads, payment or financial writes. This is NOT a sales cohort:
uncreated orders, nonpurchase and retained/refunded outcome are not covered.
"""
import asyncio
from datetime import datetime, timedelta, timezone
import os

if __package__:
    from .whatsapp_sales_outcome_evidence import _ref
    from .whatsapp_sales_outcomes import TOKEN
else:
    from whatsapp_sales_outcome_evidence import _ref
    from whatsapp_sales_outcomes import TOKEN

COLLECTION = "wa_assisted_payment_observations_v1"
TTL_INDEX = "wa_assisted_payment_observation_ttl_v1"
OPPORTUNITY_INDEX = "wa_assisted_payment_observation_opportunity_v1"
RETENTION_DAYS = 90
STATES = frozenset(("pending", "partial", "paid"))


def _valid_indexes(indexes):
    if type(indexes) is not dict:
        return False
    ttl, unique = indexes.get(TTL_INDEX), indexes.get(OPPORTUNITY_INDEX)
    return (type(ttl) is dict and ttl.get("expireAfterSeconds") == 0
            and ttl.get("key") == [("expires_at", 1)]
            and type(unique) is dict and unique.get("unique") is True
            and unique.get("key") == [("opportunity_ref", 1)]
            and not unique.get("sparse") and "partialFilterExpression" not in unique)


async def install_observation_indexes(collection):
    """Explicit migration only; never invoked from signed checkout."""
    await collection.create_index([("expires_at",1)], expireAfterSeconds=0, name=TTL_INDEX)
    await collection.create_index([("opportunity_ref",1)], unique=True, name=OPPORTUNITY_INDEX)
    if not _valid_indexes(await collection.index_information()):
        raise RuntimeError("observation_indexes_unverified")


def build_observation(*, secret, owner, intent_id, result, observed_at):
    if (not isinstance(observed_at,datetime) or observed_at.utcoffset() is None
            or type(result) is not dict or result.get("payment_state_verified") is not True
            or result.get("payment_state") not in STATES
            or type(result.get("salla_order_id")) is not int or result["salla_order_id"] <= 0
            or type(result.get("reference_id")) is not int or result["reference_id"] <= 0):
        return None
    stamp=observed_at.astimezone(timezone.utc)
    opportunity=_ref(secret,owner,"opportunity",intent_id)
    order=_ref(secret,owner,"order",str(result["salla_order_id"]))
    return {"_id":order,"schema":"wa_assisted_payment_observation_v1",
            "owner_ref":_ref(secret,owner,"owner",owner),
            "opportunity_ref":opportunity,"payment_observation":result["payment_state"],
            "observed_at":stamp,"retained_outcome_verified":False,"contribution_verified":False}


async def save_observation(collection, observation):
    """One immutable order/opportunity binding; monotonic observation time.

    Duplicate order/intent or an older observation is a no-op, not a retry.
    The expiry is fixed at first observation (provisional 90-day retention).
    Caller must prove index setup, never create indexes here.
    """
    if (type(observation) is not dict or set(observation) != {
            "_id","schema","owner_ref","opportunity_ref","payment_observation",
            "observed_at","retained_outcome_verified","contribution_verified"}
            or observation.get("schema") != "wa_assisted_payment_observation_v1"
            or any(type(observation[k]) is not str or TOKEN.fullmatch(observation[k]) is None
                   for k in ("_id","owner_ref","opportunity_ref"))
            or observation["payment_observation"] not in STATES
            or observation["retained_outcome_verified"] is not False
            or observation["contribution_verified"] is not False
            or not isinstance(observation["observed_at"],datetime)
            or observation["observed_at"].utcoffset() is None):
        raise ValueError("invalid_payment_observation")
    if not _valid_indexes(await collection.index_information()):
        return "unavailable"
    stamp=observation["observed_at"]
    query={"_id":observation["_id"],"owner_ref":observation["owner_ref"],
           "opportunity_ref":observation["opportunity_ref"],
           "$or":[{"observed_at":{"$lt":stamp}},{"observed_at":{"$exists":False}}]}
    try:
        await collection.update_one(query,{"$set":{
            "schema":observation["schema"],"payment_observation":observation["payment_observation"],
            "observed_at":stamp,"retained_outcome_verified":False,"contribution_verified":False},
            "$setOnInsert":{"owner_ref":observation["owner_ref"],
                "opportunity_ref":observation["opportunity_ref"],"first_observed_at":stamp,
                "expires_at":stamp+timedelta(days=RETENTION_DAYS)}},upsert=True)
        return "recorded"
    except Exception:
        # No retries, source error details or changes to checkout availability.
        return "unavailable"


async def capture_verified_checkout(db, *, owner, intent_id, result, observed_at,
                                    checkout_secret, environ=None):
    """Optional hook called only after the existing authenticated readback."""
    env=os.environ if environ is None else environ
    if (env.get("AMASI_WHATSAPP_OUTCOME_OBSERVATION_ENABLED") != "1"
            or env.get("AMASI_WHATSAPP_OUTCOME_OWNER_ID") != owner
            or type(result) is not dict or result.get("payment_state_verified") is not True):
        return "skipped"
    try:
        secret=bytes.fromhex(env.get("AMASI_WHATSAPP_OUTCOME_KEY_HEX",""))
        if not 32 <= len(secret) <= 128 or secret == checkout_secret:
            return "unavailable"
        observation=build_observation(secret=secret,owner=owner,intent_id=intent_id,
                                      result=result,observed_at=observed_at)
        if observation is None:
            return "unavailable"
        return await asyncio.wait_for(save_observation(db[COLLECTION],observation),timeout=1.5)
    except Exception:
        return "unavailable"
