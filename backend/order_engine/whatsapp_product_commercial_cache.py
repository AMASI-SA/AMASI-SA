"""Private derived product-facts cache; explicit host adapter, no scheduler.

The caller must bind three completed native reports to one verified cohort
and source revision before publication. This is not a coverage verifier.
One atomic owner/day document; one indexed projected read for <=5 products.
No customer data, pricing authority, raw report reads or fallback computation.
"""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re

if __package__:
    from .whatsapp_product_commercial_facts import (
        ID, MAX_PRODUCTS, RIYADH, WINDOWS, _number, _stamp, _stock, build_product_facts,
    )
else:
    from whatsapp_product_commercial_facts import (
        ID, MAX_PRODUCTS, RIYADH, WINDOWS, _number, _stamp, _stock, build_product_facts,
    )

COLLECTION = "wa_product_commercial_facts_v1"
SCHEMA = "whatsapp_product_commercial_cache_v1"
REVISION = re.compile(r"[a-zA-Z0-9_-]{1,128}\Z", re.ASCII)
MAX_READ = 5


def _owner_key(owner_id, day):
    if type(owner_id) is not str or not 1 <= len(owner_id) <= 200:
        raise ValueError("invalid_product_cache_owner")
    return hashlib.sha256((SCHEMA + "\n" + owner_id + "\n" + day).encode()).hexdigest()


def _closed_day(now):
    return (now.astimezone(RIYADH).date() - timedelta(days=1)).isoformat()


def _scope_digest(identities):
    if (type(identities) is not dict or not 1 <= len(identities) <= MAX_PRODUCTS
            or any(type(pid) is not str or ID.fullmatch(pid) is None
                   or type(mid) is not str or not 1 <= len(mid) <= 200
                   for pid, mid in identities.items())
            or len(set(identities.values())) != len(identities)):
        raise ValueError("invalid_product_cache_scope")
    return hashlib.sha256(json.dumps(identities, sort_keys=True, ensure_ascii=True,
                                    separators=(",", ":")).encode()).hexdigest()


def _inventory_time(inventory, current):
    if (type(inventory) is not dict or inventory.get("schema_version") != 1
            or inventory.get("source") != "warehouse_locations"
            or inventory.get("read_only") is not True):
        return None
    stamp = _stamp(inventory.get("observed_at"))
    return stamp if stamp is not None and timedelta(0) <= current-stamp <= timedelta(minutes=15) else None


def _revision(value):
    return type(value) is str and REVISION.fullmatch(value) is not None


def _db_stamp(value):
    # Only used on BSON timestamps in a trusted database response.
    if isinstance(value, datetime) and value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return _stamp(value)


def prepare_document(*, owner_id, identities, reports, inventory, now,
                     history_revision, cohort_revision, history_as_of):
    """Prepare the full reviewed product scope once, not a chat-triggered subset.

    Revisions describe the report observation/cohort, not a ledger revision.
    Every input report must attest the same revisions and exact coverage.
    A new authoritative generation may contain unknown facts; don't fill them
    with older numbers. The inventory observation can expire independently.
    """
    current, source = _stamp(now), _stamp(history_as_of)
    if (current is None or source is None or source > current
            or not _revision(history_revision) or not _revision(cohort_revision)
            or source.astimezone(RIYADH).date() != current.astimezone(RIYADH).date()
            or type(reports) is not dict or set(reports) != set(WINDOWS)):
        raise ValueError("invalid_product_cache_provenance")
    for report in reports.values():
        if (type(report) is not dict or report.get("coverage_verified") is not True
                or report.get("source_revision") != history_revision
                or report.get("cohort_revision") != cohort_revision):
            raise ValueError("unverified_product_history_cohort")
    scope = _scope_digest(identities)
    rows = build_product_facts(identities=identities, reports=reports,
                               inventory=inventory, now=current)
    inventory_time = _inventory_time(inventory, current)
    stock = {pid: row.pop("inventory") for pid, row in rows.items()}
    day = _closed_day(current)
    # Expire immediately at next Riyadh midnight, not relative to request time.
    expiry = datetime.combine(current.astimezone(RIYADH).date() + timedelta(days=1),
                              datetime.min.time(), tzinfo=RIYADH).astimezone(timezone.utc)
    return {"_id": _owner_key(owner_id, day), "schema": SCHEMA,
            "window_end_riyadh": day, "history_revision": history_revision,
            "cohort_revision": cohort_revision, "history_as_of": source,
            "expires_at": expiry, "scope_digest": scope,
            "inventory_as_of": inventory_time, "stock": stock, "products": rows}


async def publish_completed_facts(collection, **inputs):
    """Use only the derived collection. A single atomic replacement pipeline.

    No upsert from a customer or model; only a trusted completed producer may
    invoke this adapter. Older/equal history times cannot replace newer facts.
    Require a TTL index on expires_at at deployment; reads also enforce expiry.
    """
    doc = prepare_document(**inputs)
    newer = {"$lt": [{"$ifNull": ["$history_as_of",
                                 datetime(1970, 1, 1, tzinfo=timezone.utc)]},
                     doc["history_as_of"]]}
    # Preserve a more recent stock observation only for the exact same scope.
    same_scope = {"$eq": ["$scope_digest", doc["scope_digest"]]}
    newer_stock = {"$and": [same_scope, {"$gt": [
        {"$ifNull": ["$inventory_as_of", datetime(1970, 1, 1, tzinfo=timezone.utc)]},
        doc["inventory_as_of"] or datetime(1970, 1, 1, tzinfo=timezone.utc)]}]}
    replacement = {"$mergeObjects": [{"$literal": doc},
        {"dashboard_7": {"$ifNull": ["$dashboard_7", None]},
         "dashboard_30": {"$ifNull": ["$dashboard_30", None]},
         "dashboard_90": {"$ifNull": ["$dashboard_90", None]},
         "dashboard_stock": {"$ifNull": ["$dashboard_stock", None]},
         "catalog_stock": {"$ifNull": ["$catalog_stock", None]}}, {"$cond": [
        newer_stock, {"stock": "$stock", "inventory_as_of": "$inventory_as_of"}, {}
    ]}]}
    await collection.update_one({"_id": doc["_id"]}, [
        {"$replaceWith": {"$cond": [newer, replacement, "$$ROOT"]}},
    ], upsert=True)
    return "published_or_unchanged"


async def refresh_stock_observation(collection, *, owner_id, identities, inventory, now):
    """Consume an existing native stock observation; never run the stock engine.

    Scope-bound update only; no insertion, no history recomputation. A fresh
    observation with incomplete quantity evidence explicitly clears the signal.
    """
    current = _stamp(now)
    if current is None:
        raise ValueError("invalid_product_cache_clock")
    scope = _scope_digest(identities)
    stamp = _inventory_time(inventory, current)
    if stamp is None:
        return "unavailable"
    day = _closed_day(current)
    values = _stock(inventory, current, identities)
    result = await collection.update_one(
        {"_id": _owner_key(owner_id, day), "schema": SCHEMA,
         "scope_digest": scope, "window_end_riyadh": day,
         "expires_at": {"$gt": current},
         "$or": [{"inventory_as_of": None}, {"inventory_as_of": {"$lt": stamp}}]},
        {"$set": {"inventory_as_of": stamp, "stock": values}}, upsert=False)
    return "updated" if result.matched_count == 1 else "unchanged"


def _project_row(row, *, stock, pid, day, now):
    """Validate even cached values; never forward arbitrary stored fields."""
    if (type(row) is not dict or row.get("schema") != "whatsapp_product_commercial_facts_v1"
            or row.get("internal_only") is not True or row.get("product_id") != pid
            or row.get("window_end_riyadh") != day or row.get("can_commit_offer") is not False
            or row.get("sales_basis") != "native_selected_status_not_net_paid_sales"):
        return None
    windows = row.get("sales_windows")
    if type(windows) is not dict or set(windows) != {str(x) for x in WINDOWS}:
        return None
    volumes = {}
    for days in WINDOWS:
        value = windows[str(days)]
        if value is None:
            volumes[str(days)] = None
            continue
        if type(value) is not dict:
            return None
        units = _number(value.get("reported_units"))
        if units is None or units <= 0:
            return None
        volumes[str(days)] = format(units, "f")
    known = [_number(x) for x in volumes.values() if x is not None]
    if any(a > b for a, b in zip(known, known[1:])):
        return None
    stock_signal = "unknown"
    if type(stock) is dict and stock.get("basis") == "all_observed_variants_not_saleability_proof":
        stamp = _stamp(stock.get("source_as_of"))
        quantity = _number(stock.get("available_pieces_observed"))
        if stamp is not None and timedelta(0) <= now - stamp <= timedelta(minutes=15) and quantity is not None:
            stock_signal = "observed_positive" if quantity > 0 else "observed_zero"
    # No numeric stock or cost/margin amounts in the dialogue advisory.
    # Sales volume comparison is also qualitative; not a demand forecast.
    recent, month = volumes["7"], volumes["30"]
    trend = "unknown"
    if recent is not None and month is not None:
        recent, month = _number(recent), _number(month)
        previous = month - recent
        trend = ("higher_recent_rate" if recent * 23 > previous * 7 else
                 "lower_recent_rate" if recent * 23 < previous * 7 else "similar_rate")
    return {"product_id": pid, "sales_history_basis": "selected_status_not_paid_net",
            "observed_sales_windows": {k: "observed" if v is not None else "unknown"
                                       for k, v in volumes.items()},
            "recent_sales_rate": trend, "physical_stock_signal": stock_signal,
            "saleability_verified": False, "profit_verified": False,
            "can_commit_offer": False}


def _dashboard_signal(observation, pid, now, *, days=30):
    if type(observation) is not dict or not _revision(observation.get("generation")):
        return None
    if observation.get("window_days", 30) != days:
        return None
    stamp = _db_stamp(observation.get("as_of"))
    if (stamp is None or stamp > now
            or stamp.astimezone(RIYADH).date() != now.astimezone(RIYADH).date()
            or type(observation.get("products")) is not dict):
        return None
    row = observation["products"].get(pid)
    if (type(row) is not dict or row.get("reported_volume_observed") is not True
            or row.get("reported_product_margin") not in ("positive", "negative", "break_even", "unknown")):
        return None
    return row["reported_product_margin"]


def _dashboard_stock_signal(row, pid, now):
    stock, dashboard = row.get("dashboard_stock"), row.get("dashboard_30")
    if (type(stock) is not dict or type(dashboard) is not dict
            or not _revision(stock.get("inventory_generation"))
            or not _revision(dashboard.get("generation"))
            or stock.get("dashboard_generation") != dashboard.get("generation")
            or type(stock.get("products")) is not dict):
        return None
    stamp = _db_stamp(stock.get("as_of"))
    if stamp is None or not timedelta(0) <= now-stamp <= timedelta(minutes=10):
        return None
    value = stock["products"].get(pid)
    return value if value in ("observed_positive", "observed_zero", "unknown") else None


def _catalog_stock_evidence(observation, pid, now):
    if type(observation) is not dict or not _revision(observation.get("inventory_generation")):
        return None
    stamp = _db_stamp(observation.get("as_of"))
    if (stamp is None or not timedelta(0) <= now-stamp <= timedelta(minutes=10)
            or type(observation.get("products")) is not dict):
        return None
    state = observation["products"].get(pid)
    if state not in ("observed_positive", "observed_zero", "unknown"):
        return None
    return state


async def read_product_advisory(collection, *, owner_id, product_ids, now):
    """One indexed lookup of selected product keys; no raw document returned."""
    current = _stamp(now)
    if (current is None or type(product_ids) not in (list, tuple)
            or not 1 <= len(product_ids) <= MAX_READ
            or any(type(pid) is not str or ID.fullmatch(pid) is None for pid in product_ids)
            or len(set(product_ids)) != len(product_ids)):
        raise ValueError("invalid_product_cache_read")
    day = _closed_day(current)
    projection = {key: 1 for key in ("schema", "window_end_riyadh", "history_revision",
                                     "cohort_revision", "history_as_of", "expires_at")}
    projection.update({"products." + pid: 1 for pid in product_ids})
    projection.update({"stock." + pid: 1 for pid in product_ids})
    for days in WINDOWS:
        prefix = "dashboard_" + str(days) + "."
        projection.update({prefix + key: 1 for key in ("as_of", "generation", "window_days")})
        projection.update({prefix + "products." + pid: 1 for pid in product_ids})
    projection.update({"dashboard_stock.as_of": 1, "dashboard_stock.dashboard_generation": 1,
                       "dashboard_stock.inventory_generation": 1})
    projection.update({"dashboard_stock.products." + pid: 1 for pid in product_ids})
    projection.update({"dashboard_stock.age_by_product." + pid: 1 for pid in product_ids})
    projection.update({"catalog_stock.as_of": 1, "catalog_stock.inventory_generation": 1})
    projection.update({"catalog_stock.products." + pid: 1 for pid in product_ids})
    projection.update({"catalog_stock.age_by_product." + pid: 1 for pid in product_ids})
    row = await collection.find_one({"_id": _owner_key(owner_id, day)}, projection)
    if (type(row) is not dict or row.get("schema") != SCHEMA
            or row.get("window_end_riyadh") != day):
        return {"status": "unavailable", "products": []}
    source, expiry = _db_stamp(row.get("history_as_of")), _db_stamp(row.get("expires_at"))
    if expiry is None or expiry <= current:
        return {"status": "unavailable", "products": []}
    coherent = (source is not None and source <= current
                and source.astimezone(RIYADH).date() == current.astimezone(RIYADH).date()
                and _revision(row.get("history_revision")) and _revision(row.get("cohort_revision"))
                and type(row.get("products")) is dict)
    result = []
    stock = row.get("stock")
    stock = stock if type(stock) is dict else {}
    for pid in product_ids:
        value = (_project_row(row["products"].get(pid), stock=stock.get(pid), pid=pid, day=day, now=current)
                 if coherent else None)
        observed = {str(days): _dashboard_signal(row.get("dashboard_" + str(days)), pid, current, days=days)
                    for days in WINDOWS}
        margin = observed["30"]
        if value is None and any(v is not None for v in observed.values()):
            value = {"product_id": pid, "sales_history_basis": "dashboard_financial_cohort_not_paid_net",
                     "observed_sales_windows": {k: "observed" if v is not None else "unknown"
                                                for k,v in observed.items()},
                     "recent_sales_rate": "unknown", "physical_stock_signal": "unknown",
                     "saleability_verified": False, "profit_verified": False, "can_commit_offer": False}
            if observed["7"] is not None or observed["90"] is not None:
                value["history_observation_basis"] = "independent_completed_windows_not_common_revision"
                value["reported_margin_before_other_costs_by_window"] = {k:v for k,v in observed.items() if v is not None}
        if margin is not None:
            value["reported_30d_margin_before_other_costs"] = margin
            if value["sales_history_basis"] == "dashboard_financial_cohort_not_paid_net":
                observed_stock = _dashboard_stock_signal(row, pid, current)
                if observed_stock is not None:
                    value["physical_stock_signal"] = observed_stock
                    value["physical_stock_basis"] = "native_inventory_observation_not_saleability"
                    age_rows = row["dashboard_stock"].get("age_by_product")
                    age = age_rows.get(pid) if type(age_rows) is dict else None
                    if observed_stock == "observed_positive" and type(age) is dict:
                        weighted = _number(age.get("weighted_age_days"))
                        oldest = age.get("oldest_available_lot_days")
                        if weighted is not None and type(oldest) is int and 0 <= weighted <= oldest <= 36500:
                            value["observed_stock_age_days"] = int(weighted)
                            value["stock_age_basis"] = "original_posted_intake_weighted_available_units"
        catalog = row.get("catalog_stock")
        if catalog is not None:
            state = _catalog_stock_evidence(catalog, pid, current)
            if state is not None:
                if value is None:
                    value = {"product_id": pid, "sales_history_basis": "native_inventory_only_not_sales",
                             "observed_sales_windows": {str(days): "unknown" for days in WINDOWS},
                             "recent_sales_rate": "unknown", "physical_stock_signal": "unknown",
                             "saleability_verified": False, "profit_verified": False, "can_commit_offer": False}
                value["physical_stock_signal"] = state
                value["physical_stock_basis"] = "native_catalog_inventory_observation_not_saleability"
                value.pop("observed_stock_age_days", None)
                value.pop("stock_age_basis", None)
                ages = catalog.get("age_by_product")
                age = ages.get(pid) if type(ages) is dict else None
                if state == "observed_positive" and type(age) is dict:
                    weighted = _number(age.get("weighted_age_days"))
                    oldest = age.get("oldest_available_lot_days")
                    if weighted is not None and type(oldest) is int and 0 <= weighted <= oldest <= 36500:
                        value["observed_stock_age_days"] = int(weighted)
                        value["stock_age_basis"] = "original_posted_intake_weighted_available_units"
        if value is not None:
            result.append(value)
    return {"status": "advisory_only" if result else "unavailable", "products": result}
