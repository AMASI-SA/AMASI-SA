"""Consume an already completed, aliased native inventory generation.

No independent inventory scan or computation. The existing stock producer
supplies its own pages, metadata and owner-scoped alias function after its
publication fence succeeds. Join only a verified dashboard identity map.
"""
import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal

if __package__:
    from .whatsapp_product_commercial_cache import SCHEMA, _owner_key, _closed_day, _db_stamp
    from .whatsapp_product_commercial_facts import ID, RIYADH, _number, _stamp
else:
    from whatsapp_product_commercial_cache import SCHEMA, _owner_key, _closed_day, _db_stamp
    from whatsapp_product_commercial_facts import ID, RIYADH, _number, _stamp

CACHE = "wa_product_commercial_facts_v1"
MAX_ROWS = 20000
MAX_PRODUCTS = 1000


def project_stock(identities, meta, pages, *, owner, alias, now):
    """Known physical evidence only; never infer zero from missing lots."""
    current = _stamp(now)
    if (current is None or type(meta) is not dict or type(pages) is not list
            or type(identities) is not dict or not 1 <= len(identities) <= MAX_PRODUCTS
            or any(type(pid) is not str or ID.fullmatch(pid) is None
                   or type(mid) is not str or not 1 <= len(mid) <= 200
                   for pid, mid in identities.items())
            or len(set(identities.values())) != len(identities)
            or type(meta.get("count")) is not int or not 0 <= meta["count"] <= MAX_ROWS
            or type(meta.get("page_count")) is not int or meta["page_count"] != len(pages)
            or len(pages) > 400 or any(type(page) is not list or len(page) > 50 for page in pages)
            or sum(map(len, pages)) != meta["count"]):
        return None
    observed = _stamp(meta.get("observed_at"))
    if observed is None or not timedelta(0) <= current-observed <= timedelta(minutes=10):
        return None
    refs = {alias(owner, mid): pid for pid, mid in identities.items()}
    if len(refs) != len(identities):
        return None
    unknown = {pid: "unknown" for pid in identities}
    # A native source warning can indicate excluded or ambiguous records.
    if type(meta.get("warning_count")) is not int or meta["warning_count"] != 0:
        return unknown
    totals, blocked, seen = {}, set(), set()
    for page in pages:
        for row in page:
            if type(row) is not dict or type(row.get("row_ref")) is not str:
                return unknown
            ref = row["row_ref"]
            if ref in seen:
                return unknown
            seen.add(ref)
            if row.get("kind") != "product":
                continue
            pid = refs.get(row.get("product_id_ref"))
            if pid is None:
                continue
            values = [_number(row.get(k)) for k in ("physical", "reserved", "held", "available")]
            if (any(v is None for v in values) or row.get("unit") != "piece"
                    or type(row.get("availability_issue_count")) is not int
                    or row["availability_issue_count"] != 0):
                blocked.add(pid)
                continue
            physical, reserved, held, available = values
            if physical != reserved+held+available:
                blocked.add(pid)
                continue
            totals[pid] = totals.get(pid, Decimal(0))+available
    for pid, amount in totals.items():
        if pid not in blocked:
            unknown[pid] = "observed_positive" if amount > 0 else "observed_zero"
    return unknown


async def publish_completed_stock(db, *, owner, meta, pages, alias, now, ages=None):
    """Derived cache update only, fenced to the exact dashboard generation."""
    current = _stamp(now)
    if current is None:
        return "unavailable"
    day = _closed_day(current)
    collection = db[CACHE]
    key = _owner_key(owner, day)
    row = await collection.find_one({"_id": key, "schema": SCHEMA, "window_end_riyadh": day},
        {"dashboard_30.generation": 1, "dashboard_30.as_of": 1,
         "dashboard_30.identity_map": 1, "expires_at": 1})
    if type(row) is not dict or row.get("schema", SCHEMA) != SCHEMA:
        return "unavailable"
    expires = _db_stamp(row.get("expires_at"))
    obs = row.get("dashboard_30")
    if expires is None or expires <= current or type(obs) is not dict:
        return "unavailable"
    generation = obs.get("generation")
    source = _db_stamp(obs.get("as_of"))
    if (type(generation) is not str or len(generation) != 32
            or any(c not in "0123456789abcdef" for c in generation)
            or source is None or source > current
            or source.astimezone(RIYADH).date() != current.astimezone(RIYADH).date()):
        return "unavailable"
    signals = await asyncio.to_thread(project_stock, obs.get("identity_map"), meta, pages,
                                      owner=owner, alias=alias, now=current)
    if signals is None:
        return "unavailable"
    age_by_id = {}
    if type(ages) is dict:
        for pid, mid in obs["identity_map"].items():
            value = ages.get(mid)
            if signals.get(pid) != "observed_positive" or type(value) is not dict:
                continue
            weighted = _number(value.get("weighted_age_days"))
            oldest = value.get("oldest_available_lot_days")
            if weighted is not None and type(oldest) is int and 0 <= weighted <= oldest <= 36500:
                age_by_id[pid] = {"weighted_age_days": format(weighted, "f"),
                                  "oldest_available_lot_days": oldest}
    stamp = _stamp(meta["observed_at"])
    inventory_generation = meta.get("generation")
    if (type(inventory_generation) is not str or len(inventory_generation) != 32
            or any(c not in "0123456789abcdef" for c in inventory_generation)):
        return "unavailable"
    result = await collection.update_one(
        {"_id": key, "schema": SCHEMA, "window_end_riyadh": day,
         "expires_at": {"$gt": current}, "dashboard_30.generation": generation,
         "$or": [{"dashboard_stock.dashboard_generation": {"$ne": generation}},
                 {"dashboard_stock.as_of": {"$lt": stamp}}]},
        {"$set": {"dashboard_stock": {"dashboard_generation": generation,
             "inventory_generation": inventory_generation, "as_of": stamp,
             "products": signals, "age_by_product": age_by_id}}}, upsert=False)
    return "updated" if result.matched_count == 1 else "unchanged"


def native_stock_identity_map(catalog_rows, items):
    """Use exact unique parent IDs from the same native snapshot, including unsold stock."""
    if type(catalog_rows) is not list or type(items) is not list or len(catalog_rows)>MAX_ROWS or len(items)>MAX_ROWS:
        return {}
    from collections import Counter
    pairs=[]
    sids,mids=Counter(),Counter()
    for row in catalog_rows:
        if type(row) is not dict:
            return {}
        mid=row.get("mezan_product_id")
        sid=row.get("salla_product_id")
        if type(sid) is int:
            sid=str(sid)
        valid_mid=type(mid) is str and 1 <= len(mid) <= 200
        valid_sid=type(sid) is str and ID.fullmatch(sid) is not None
        if valid_mid:
            mids[mid]+=1
        if valid_sid:
            sids[sid]+=1
        if valid_mid and valid_sid:
            pairs.append((sid,mid))
    present={r.get("product_id") for r in items if type(r) is dict and r.get("kind")=="product"
             and type(r.get("product_id")) is str}
    result={s:m for s,m in pairs if sids[s]==mids[m]==1 and m in present}
    return result if len(result)<=MAX_PRODUCTS else {}


async def publish_native_catalog_stock(db, *, owner, identities, meta, pages, alias, now, ages=None):
    """Publish a separate stock-only observation; no dependence on a sales report."""
    current=_stamp(now)
    if current is None:
        return "unavailable"
    generation=meta.get("generation") if type(meta) is dict else None
    if type(generation) is not str or len(generation)!=32 or any(c not in "0123456789abcdef" for c in generation):
        return "unavailable"
    signals=await asyncio.to_thread(project_stock,identities,meta,pages,owner=owner,alias=alias,now=current)
    if signals is None:
        # Do not replace independently verified history with an incomplete stock source.
        return "unavailable"
    age_rows={}
    if type(ages) is dict:
        for pid,mid in identities.items():
            value=ages.get(mid)
            if signals.get(pid)!="observed_positive" or type(value) is not dict:
                continue
            weighted=_number(value.get("weighted_age_days"))
            oldest=value.get("oldest_available_lot_days")
            if weighted is not None and type(oldest) is int and 0<=weighted<=oldest<=36500:
                age_rows[pid]={"weighted_age_days":format(weighted,"f"),"oldest_available_lot_days":oldest}
    stamp=_stamp(meta["observed_at"])
    day=_closed_day(current)
    expiry=datetime.combine(current.astimezone(RIYADH).date()+timedelta(days=1),
                            datetime.min.time(),tzinfo=RIYADH).astimezone(timezone.utc)
    observation={"inventory_generation":generation,"as_of":stamp,"products":signals,"age_by_product":age_rows}
    newer={"$lt":[{"$ifNull":["$catalog_stock.as_of",datetime(1970,1,1,tzinfo=timezone.utc)]},stamp]}
    await db[CACHE].update_one({"_id":_owner_key(owner,day)},[{"$set":{
        "schema":{"$ifNull":["$schema",SCHEMA]},
        "window_end_riyadh":{"$ifNull":["$window_end_riyadh",day]},
        "expires_at":{"$ifNull":["$expires_at",expiry]},
        "catalog_stock":{"$cond":[newer,{"$literal":observation},"$catalog_stock"]},
    }}],upsert=True)
    return "published_or_unchanged"
