"""Private aggregate of observed assisted-order payments, NOT conversion.

This journal covers only authenticated checkout readbacks that reached the
collector. A fully paid observation can later be refunded. Missing rows or
unseen orders must never be counted as failed sales. No raw refs in output.
"""
import asyncio
from datetime import datetime, timedelta, timezone

if __package__:
    from .whatsapp_payment_observation_journal import COLLECTION, STATES, RETENTION_DAYS
    from .whatsapp_sales_outcome_evidence import _ref
    from .whatsapp_sales_outcomes import TOKEN
else:
    from whatsapp_payment_observation_journal import COLLECTION, STATES, RETENTION_DAYS
    from whatsapp_sales_outcome_evidence import _ref
    from whatsapp_sales_outcomes import TOKEN

REPORT_INDEX = "wa_assisted_payment_observation_owner_first_v1"
MAX_ROWS = 10000
WINDOWS = (7,30,90)


def _utc(value):
    if not isinstance(value,datetime):
        return None
    # BSON datetime decoding is UTC-naive by default.
    return value.replace(tzinfo=timezone.utc) if value.utcoffset() is None else value.astimezone(timezone.utc)


def summarize_observations(rows, *, owner_ref, now, days):
    if (type(rows) is not list or len(rows)>MAX_ROWS
            or type(owner_ref) is not str or TOKEN.fullmatch(owner_ref) is None
            or not isinstance(now,datetime) or now.utcoffset() is None
            or type(days) is not int or days not in WINDOWS):
        return {"status":"unavailable","reason":"scope_or_capacity"}
    now=now.astimezone(timezone.utc)
    start=now-timedelta(days=days)
    counts={state:0 for state in sorted(STATES)}
    orders,opportunities=set(),set()
    for row in rows:
        if (type(row) is not dict or row.get("schema")!="wa_assisted_payment_observation_v1"
                or row.get("owner_ref")!=owner_ref
                or row.get("retained_outcome_verified") is not False
                or row.get("contribution_verified") is not False
                or any(type(row.get(k)) is not str or TOKEN.fullmatch(row[k]) is None
                       for k in ("_id","opportunity_ref"))
                or row.get("payment_observation") not in STATES):
            return {"status":"unavailable","reason":"observation_evidence_invalid"}
        first,stamp,expires=(_utc(row.get(k)) for k in ("first_observed_at","observed_at","expires_at"))
        if (first is None or stamp is None or expires is None
                or not start<=first<=stamp<=now or expires<=now
                or expires!=first+timedelta(days=RETENTION_DAYS)
                or row["_id"] in orders or row["opportunity_ref"] in opportunities):
            return {"status":"unavailable","reason":"observation_evidence_invalid"}
        orders.add(row["_id"])
        opportunities.add(row["opportunity_ref"])
        counts[row["payment_observation"]]+=1
    return {"status":"observed_payments_only","window_days":days,
            "basis":"first_observed_created_orders_not_all_opportunities",
            "observed_created_orders":len(rows),"payment_states":counts,
            "coverage_verified":False,"retained_sales_verified":False,
            "conversion_percent":None,"realized_contribution_sar":None,
            "causal_effect_verified":False}


async def install_report_index(collection):
    """Explicit migration; never during a customer conversation."""
    await collection.create_index([("owner_ref",1),("first_observed_at",1)],
                                  name=REPORT_INDEX)


async def read_observation_report(db, *, secret, owner, days, now):
    """Internal administrator callable; no chat tool or public route."""
    if (type(days) is not int or days not in WINDOWS or not isinstance(now,datetime)
            or now.utcoffset() is None):
        return {"status":"unavailable","reason":"scope_or_capacity"}
    try:
        owner_ref=_ref(secret,owner,"owner",owner)
        collection=db[COLLECTION]
        indexes=await asyncio.wait_for(collection.index_information(),timeout=1)
        index=indexes.get(REPORT_INDEX) if type(indexes) is dict else None
        if (type(index) is not dict or index.get("key")!=[("owner_ref",1),("first_observed_at",1)]
                or index.get("sparse") or "partialFilterExpression" in index):
            return {"status":"unavailable","reason":"report_index_unverified"}
        fields={k:1 for k in ("_id","schema","owner_ref","opportunity_ref","payment_observation",
                    "first_observed_at","observed_at","expires_at","retained_outcome_verified","contribution_verified")}
        cursor=collection.find({"owner_ref":owner_ref,
            "first_observed_at":{"$gte":now-timedelta(days=days),"$lte":now},
            "expires_at":{"$gt":now}},fields).hint(REPORT_INDEX)
        try:
            rows=await asyncio.wait_for(cursor.to_list(length=MAX_ROWS+1),timeout=2)
        finally:
            await cursor.close()
        return summarize_observations(rows,owner_ref=owner_ref,now=now,days=days)
    except Exception:
        return {"status":"unavailable","reason":"observation_read_unavailable"}
