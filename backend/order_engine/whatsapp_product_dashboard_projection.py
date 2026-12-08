"""Reuse one completed native top-products card, without a new report job.

This observation is NOT a common 7/30/90-day cohort. Native dashboard product
margin is sales minus product cost, not order net profit or discount authority.
"""
import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import json

if __package__:
    from .whatsapp_product_commercial_cache import SCHEMA, _owner_key, _closed_day
    from .whatsapp_product_commercial_facts import ID, RIYADH, _number
    from .whatsapp_dashboard_projection import KEY, GENERATION, JOBS, _utc
else:
    from whatsapp_product_commercial_cache import SCHEMA, _owner_key, _closed_day
    from whatsapp_product_commercial_facts import ID, RIYADH, _number
    from whatsapp_dashboard_projection import KEY, GENERATION, JOBS, _utc

PATH = "/api/dashboard-v2/cards/top-products"
CACHE = "wa_product_commercial_facts_v1"
MAX_ROWS = 1000


WINDOWS = (7, 30, 90)


def filters_for(now, days=30):
    if type(days) is not int or days not in WINDOWS:
        raise ValueError("invalid_dashboard_window")
    end = now.astimezone(RIYADH).date() - timedelta(days=1)
    return {"from_date": (end-timedelta(days=days-1)).isoformat(), "to_date": end.isoformat()}


def window_for(filters, now):
    return next((days for days in WINDOWS if filters == filters_for(now, days)), None)


def _scope(row, owner, key, generation, now):
    if (type(row) is not dict or row.get("_id") != key or row.get("generation") != generation
            or row.get("status") != "ready" or row.get("family") != "dashboard_card"
            or row.get("code_version") != "demand-read-v1" or row.get("paged") is not False
            or row.get("owner_id") != owner or row.get("actor_id") != owner):
        return False
    spec = row.get("spec")
    days = window_for(spec.get("filters"), now) if type(spec) is dict else None
    if days is None:
        return False
    filters = filters_for(now, days)
    if (type(spec) is not dict or spec.get("family") != "dashboard_card"
            or spec.get("owner_id") != owner or spec.get("actor_id") != owner
            or spec.get("resource") != "top-products" or spec.get("projection_version") != "dashboard-card-v1"
            or spec.get("currency") != "SAR" or spec.get("filters") != filters
            or spec.get("period") != list(filters.values())
            or spec.get("request") != {"path": PATH, "method": "GET", "query": filters}):
        return False
    return key == hashlib.sha256(json.dumps(["demand-read-v1", spec],
                    sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                    allow_nan=False).encode("utf-8")).hexdigest()


def project_saved_card(row, *, owner, key, generation, now):
    if not _scope(row, owner, key, generation, now):
        return None
    stamp = _utc(row.get("generated_at"))
    if stamp > now or stamp.astimezone(RIYADH).date() != now.astimezone(RIYADH).date():
        return None
    header = row.get("header")
    if type(header) is not dict:
        return None
    cohort, cost = header.get("financial_cohort"), header.get("product_cost_v2")
    if (type(cohort) is not dict or cohort.get("complete") is not True
            or cohort.get("review_orders") != 0
            or cohort.get("reader_version") != "financial-cohort-deferred-dashboard-v2"
            or type(cost) is not dict):
        return None
    rows = cost.get("product_rows")
    if type(rows) is not list or len(rows) > MAX_ROWS:
        return None
    products, identities, seen = {}, {}, set()
    for product in rows:
        if type(product) is not dict:
            return None
        pid = product.get("salla_product_id")
        if type(pid) is not str or ID.fullmatch(pid) is None:
            continue
        if pid in seen:
            products.pop(pid, None)
            identities.pop(pid, None)
            continue
        seen.add(pid)
        if (product.get("identity") != pid or product.get("catalog_product_found") is not True
                or type(product.get("mezan_product_id")) is not str or not product["mezan_product_id"]
                or (_number(product.get("units_sold")) or 0) <= 0):
            continue
        sales, expense = _number(product.get("total_sales")), _number(product.get("total_cost"))
        margin = "unknown"
        if (product.get("sales_currency_conversion_complete") is True
                and product.get("cost_status") == "complete"
                and product.get("cost_is_partial") is False
                and product.get("uses_salla_fallback") is False
                and product.get("missing_everywhere") is False
                and sales is not None and expense is not None):
            margin = "positive" if sales > expense else "negative" if sales < expense else "break_even"
        products[pid] = {"reported_volume_observed": True, "reported_product_margin": margin}
        mid = product["mezan_product_id"]
        if len(mid) <= 200:
            identities[pid] = mid
    from collections import Counter
    counts = Counter(identities.values())
    identities = {pid: mid for pid, mid in identities.items() if counts[mid] == 1}
    return {"as_of": stamp, "generation": generation, "products": products,
            "identity_map": identities, "window_days": window_for(row["spec"]["filters"], now)}


async def publish_saved_product_card(db, *, owner, key, generation, now):
    if (type(owner) is not str or not 1 <= len(owner) <= 200
            or type(key) is not str or KEY.fullmatch(key) is None
            or type(generation) is not str or GENERATION.fullmatch(generation) is None
            or not isinstance(now, datetime) or now.utcoffset() is None):
        return "unavailable"
    # Bounded existing completed job only. Fetch no individual orders.
    row = await db[JOBS].find_one(
        {"_id": key, "owner_id": owner, "actor_id": owner,
         "family": "dashboard_card", "status": "ready", "generation": generation,
         "spec.resource": "top-products"},
        {"_id": 1, "owner_id": 1, "actor_id": 1, "family": 1, "status": 1,
         "code_version": 1, "paged": 1, "spec": 1, "generation": 1, "generated_at": 1,
         "header.financial_cohort": 1, "header.product_cost_v2.product_rows": {"$slice": MAX_ROWS+1}})
    if row is None:
        return "unavailable"
    observation = project_saved_card(row, owner=owner, key=key, generation=generation, now=now)
    if observation is None:
        return "unavailable"
    day = _closed_day(now)
    expiry = datetime.combine(now.astimezone(RIYADH).date()+timedelta(days=1),
                              datetime.min.time(), tzinfo=RIYADH).astimezone(timezone.utc)
    field = "dashboard_" + str(observation["window_days"])
    newer = {"$lt": [{"$ifNull": ["$" + field + ".as_of", datetime(1970, 1, 1, tzinfo=timezone.utc)]},
                     observation["as_of"]]}
    # Single derived document. Preserve coherent history/stock if already saved.
    await db[CACHE].update_one({"_id": _owner_key(owner, day)}, [{"$set": {
        "schema": {"$ifNull": ["$schema", SCHEMA]},
        "window_end_riyadh": {"$ifNull": ["$window_end_riyadh", day]},
        "expires_at": {"$ifNull": ["$expires_at", expiry]},
        field: {"$cond": [newer, {"$literal": observation}, "$" + field]},
    }}], upsert=True)
    return "published_or_unchanged"


async def publish_completed_product_card(db, claim, *, enabled, owner, now):
    if enabled is not True or type(claim) is not dict or not isinstance(now, datetime) or now.utcoffset() is None:
        return "skipped"
    spec = claim.get("spec")
    if (type(spec) is not dict or claim.get("family") != "dashboard_card"
            or claim.get("owner_id") != owner or claim.get("actor_id") != owner
            or spec.get("resource") != "top-products" or window_for(spec.get("filters"), now) is None):
        return "skipped"
    try:
        return await asyncio.wait_for(publish_saved_product_card(
            db, owner=owner, key=claim["_id"], generation=claim["generation"], now=now), timeout=1.5)
    except Exception:
        return "unavailable"
