#!/usr/bin/env python3
"""Inspect/prime derived WhatsApp caches from exact, already completed jobs.

Operator-only inputs: MEZAN_WHATSAPP_CACHE_OWNER_ID, MONGO_URL, DB_NAME.
The owner variable is not an application feature flag. Default is read-only;
--apply requires enabled matching application scopes and existing TTL indexes.
No server import, job discovery/creation, inventory build, key or config write.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import importlib
import importlib.machinery
import json
import os
from pathlib import Path
import re
import stat
import sys
import types
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

OWNER_ENV = "MEZAN_WHATSAPP_CACHE_OWNER_ID"
JOBS = "mezan_demand_read_jobs_v1"
COMMERCIAL = "wa_commercial_summary_v1"
PRODUCT = "wa_product_commercial_facts_v1"
INVENTORY = "operational_inventory_read_models_v1"
RIYADH = timezone(timedelta(hours=3))
HEX_KEY = re.compile(r"[a-f0-9]{64}\Z")
HEX_GENERATION = re.compile(r"[a-f0-9]{32}\Z")
PRODUCT_ID = re.compile(r"[1-9][0-9]{0,15}\Z", re.ASCII)
MAX_SECONDS, READ_SECONDS, MAX_READS = 20, 2, 40
MAX_DOCUMENT_BYTES, MAX_PRODUCTS, MAX_INDEXES = 2 * 1024 * 1024, 1000, 64
WINDOWS = (7, 30, 90)
MARGINS = frozenset(("positive", "negative", "break_even", "unknown"))
CAVEATS = frozenset(("product_costs_incomplete", "advertising_freshness_unknown",
    "advertising_freshness_delayed", "snapshot_delayed", "shipping_breakdown_unreconciled",
    "payment_breakdown_unreconciled", "sales_currency_incomplete", "financial_cohort_incomplete",
    "payment_fees_incomplete", "advertising_amount_incomplete", "recorded_components_incomplete",
    "dashboard_net_profit_unavailable"))
SOURCE_SHA = "fbfc103ef6a8941af4ef0ffa6b2dad545941a24f"
# Complete repository-local import closure of the two native publishers and
# their readers, independently hashed from the accepted M commit above.
SOURCE_HASHES = {
    "backend/shipping_companies.py": "db5e17bf81d4814d8f5a766fbaf6276bb0e3974cb00d869bfdca85869928a9e7",
    "backend/order_engine/whatsapp_product_commercial_facts.py": "bd8ee3f5bef4eee17459d8010e01f32f6ebcbfed4374deb004a72da119a3cd82",
    "backend/order_engine/whatsapp_commercial_snapshot.py": "d3a47c6c175de5a43b76aae19626be6919d294b89ce84e606343b8e72e86017b",
    "backend/order_engine/whatsapp_product_commercial_cache.py": "f2db7c0544fd71ac9ff8ace84ff3e55d9dfa26294ea14d0cf1e71a7c58b42950",
    "backend/order_engine/whatsapp_dashboard_projection.py": "430b284d6a5db284745ac9b97c94bd17f727a81347d91c578f9ba610b20c1254",
    "backend/order_engine/whatsapp_product_dashboard_projection.py": "c001a2874b903e104acd000e1f1e0ee0b4c9b78f4a566b8bc7bf220fc354277f",
}


class ReadinessError(Exception):
    """Fixed internal codes only; never echo DB exceptions or operator inputs."""


@dataclass(frozen=True)
class Job:
    kind: str
    key: str
    generation: str

    @property
    def ref(self):
        return hashlib.sha256((self.kind + ":" + self.key + ":" + self.generation).encode()).hexdigest()[:16]


def parse_job(kind, value):
    parts = value.split(":") if type(value) is str else []
    if len(parts) != 2 or HEX_KEY.fullmatch(parts[0]) is None or HEX_GENERATION.fullmatch(parts[1]) is None:
        raise ReadinessError("invalid_job_identity")
    return Job(kind, *parts)


def _stamp(value):
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if value.utcoffset() is None:
                return None
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    # Trusted BSON dates may be naive; the CLI client itself is tz_aware.
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _clock(clock):
    value = clock()
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ReadinessError("invalid_clock")
    return value.astimezone(timezone.utc)


def _json_value(value):
    if isinstance(value, datetime):
        return _stamp(value).isoformat()
    raise TypeError("unsupported_document_type")


def _fingerprint(value):
    try:
        encoded = json.dumps(value, sort_keys=True, ensure_ascii=True,
                             allow_nan=False, default=_json_value).encode()
    except (TypeError, ValueError, OverflowError):
        raise ReadinessError("invalid_source_document") from None
    if len(encoded) > MAX_DOCUMENT_BYTES:
        raise ReadinessError("source_document_capacity")
    return hashlib.sha256(encoded).hexdigest()


def load_source(source_root):
    """Verify the entire fixed import closure before executing any source.

    Execute the verified byte buffers, avoiding a hash/import file replacement
    race and avoiding sys.path access to unreviewed files in the supplied tree.
    This proves these six source files, not a live deployment or full release.
    """
    try:
        root = Path(source_root).resolve(strict=True)
        sources = {}
        for relative, expected in SOURCE_HASHES.items():
            path = root / relative
            if path.resolve(strict=True) != path or not stat.S_ISREG(path.lstat().st_mode):
                raise ReadinessError("accepted_source_unavailable")
            with path.open("rb") as stream:
                raw = stream.read(128 * 1024 + 1)
            if len(raw) > 128 * 1024 or hashlib.sha256(raw).hexdigest() != expected:
                raise ReadinessError("accepted_source_hash_mismatch")
            sources[relative] = raw
    except ReadinessError:
        raise
    except (OSError, RuntimeError, TypeError, ValueError):
        raise ReadinessError("accepted_source_unavailable") from None
    backend, engine = root / "backend", root / "backend/order_engine"
    shipping = sys.modules.get("shipping_companies")
    if shipping is not None and Path(shipping.__file__).resolve() != backend / "shipping_companies.py":
        raise ReadinessError("source_namespace_conflict")
    namespace = "_wa_cache_source_" + hashlib.sha256(str(root).encode()).hexdigest()[:16]
    if namespace not in sys.modules:
        package = types.ModuleType(namespace)
        package.__path__ = [str(engine)]
        package.__package__ = namespace
        package.__spec__ = importlib.machinery.ModuleSpec(namespace, loader=None, is_package=True)
        sys.modules[namespace] = package
    for relative, raw in sources.items():
        name = ("shipping_companies" if relative == "backend/shipping_companies.py"
                else namespace + "." + Path(relative).stem)
        module = types.ModuleType(name)
        module.__file__ = str(root / relative)
        module.__package__ = "" if name == "shipping_companies" else namespace
        module.__spec__ = importlib.machinery.ModuleSpec(name, loader=None)
        sys.modules[name] = module
        exec(compile(raw, module.__file__, "exec"), module.__dict__)
    return types.SimpleNamespace(
        executive=sys.modules[namespace + ".whatsapp_dashboard_projection"],
        product=sys.modules[namespace + ".whatsapp_product_dashboard_projection"],
        snapshot=sys.modules[namespace + ".whatsapp_commercial_snapshot"],
        cache=sys.modules[namespace + ".whatsapp_product_commercial_cache"])


def _scope(environment, owner, kind):
    prefix = "AMASI_WHATSAPP_" + ("COMMERCIAL" if kind == "executive" else "PRODUCT_COMMERCIAL") + "_"
    configured = environment.get(prefix + "OWNER_ID", "")
    stage_owner = environment.get("AMASI_WHATSAPP_STAGE_OWNER_ID", "")
    matches = configured == owner and (not stage_owner or stage_owner == owner)
    enabled = environment.get(prefix + "ENABLED", "") == "1"
    return {"owner_configured": bool(configured), "owner_matches": matches, "enabled": enabled}


def _bounded_job_projection(projection):
    """Bound executive arrays while retaining only original allowed columns."""
    result = dict(projection)
    for field, columns in (("shipping_breakdown", ("name", "total_cost", "orders_count")),
                           ("payment_breakdown", ("key", "fee_amount", "orders_count"))):
        prefix = "header." + field
        if any(key.startswith(prefix + ".") for key in result):
            for key in list(result):
                if key.startswith(prefix + "."):
                    del result[key]
            result[prefix] = {"$cond": [{"$isArray": "$" + prefix}, {"$map": {
                "input": {"$slice": ["$" + prefix, 101]}, "as": "item",
                "in": {key: "$$item." + key for key in columns}}}, None]}
    return result


class BoundedDB:
    """Capability boundary: exact reads; only existing publishers can write caches."""
    def __init__(self, db, modules, owner, jobs, environment, clock):
        self.db, self.modules, self.owner, self.jobs = db, modules, owner, jobs
        self.environment, self.clock = environment, clock
        self.deadline = asyncio.get_running_loop().time() + MAX_SECONDS
        self.now = _clock(clock)
        self.day = self.now.astimezone(RIYADH).date()
        self.ids = {COMMERCIAL: modules.snapshot.latest_snapshot_key(owner, self.day.isoformat()),
                    PRODUCT: modules.cache._owner_key(owner, modules.cache._closed_day(self.now))}
        self.reads, self.attempted, self.completed = 0, 0, 0
        self.mode, self.current_job = "inspect", None
        self.fingerprints, self.plans, self.last_read = {}, {}, None
        self.ttl = {}

    def __getitem__(self, name):
        if name not in (JOBS, COMMERCIAL, PRODUCT, INVENTORY):
            raise ReadinessError("collection_not_permitted")
        return Collection(self, name)

    async def bounded(self, factory):
        self.reads += 1
        if self.reads > MAX_READS:
            raise ReadinessError("read_budget_exceeded")
        remaining = self.deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise ReadinessError("operation_timeout")
        try:
            return await asyncio.wait_for(factory(), min(READ_SECONDS, remaining))
        except ReadinessError:
            raise
        except asyncio.TimeoutError:
            raise ReadinessError("database_timeout") from None
        except Exception:
            raise ReadinessError("database_read_failed") from None

    async def indexes(self, name):
        if name not in (COMMERCIAL, PRODUCT):
            raise ReadinessError("index_scope_invalid")
        async def read():
            try:
                # PyMongo list_indexes accepts session/comment only. Keep the
                # existing async deadline, client socket limit and row cap;
                # forwarding maxTimeMS through Motor raises before any read.
                return await self.db[name].list_indexes().to_list(length=MAX_INDEXES + 1)
            except Exception as exc:
                if getattr(exc, "code", None) == 26:  # Collection absent, never create it here.
                    return []
                raise
        rows = await self.bounded(read)
        if type(rows) is not list or len(rows) > MAX_INDEXES:
            raise ReadinessError("index_capacity")
        found = any(isinstance(row, dict) and list((row.get("key") or {}).items()) == [("expires_at", 1)]
                    and isinstance(row.get("expireAfterSeconds"), (int, float))
                    and not isinstance(row.get("expireAfterSeconds"), bool)
                    and row["expireAfterSeconds"] == 0 and "partialFilterExpression" not in row for row in rows)
        self.ttl[name] = found
        return found


class Collection:
    def __init__(self, context, name):
        self.ctx, self.name = context, name

    async def find_one(self, query, projection):
        ctx, name = self.ctx, self.name
        if name == JOBS:
            job = ctx.current_job
            if job is None or query != {"_id": job.key, "owner_id": ctx.owner, "actor_id": ctx.owner,
                    "family": "dashboard_card", "status": "ready", "generation": job.generation,
                    "spec.resource": "executive" if job.kind == "executive" else "top-products"}:
                raise ReadinessError("job_read_scope_invalid")
            projection = _bounded_job_projection(projection)
        elif name in ctx.ids:
            if query != {"_id": ctx.ids[name]}:
                raise ReadinessError("cache_read_scope_invalid")
        elif query != {"_id": ctx.owner, "owner_id": ctx.owner}:
            raise ReadinessError("inventory_read_scope_invalid")
        row = await ctx.bounded(lambda: ctx.db[name].find_one(query, projection, max_time_ms=1500))
        fingerprint = _fingerprint(row)
        if name == JOBS:
            ref = ctx.current_job.ref
            if ctx.mode == "capture":
                ctx.fingerprints[ref] = fingerprint
            elif ctx.mode == "apply" and fingerprint != ctx.fingerprints.get(ref):
                raise ReadinessError("job_changed_since_preview")
            ctx.last_read = (query, projection, fingerprint)
        return row

    async def update_one(self, query, update, *, upsert):
        ctx, name, job = self.ctx, self.name, self.ctx.current_job
        if (job is None or name != (COMMERCIAL if job.kind == "executive" else PRODUCT)
                or query != {"_id": ctx.ids[name]} or upsert is not True
                or type(update) is not list or len(update) != 1 or set(update[0]) != {"$set"}):
            raise ReadinessError("write_scope_invalid")
        fields = update[0]["$set"]
        if name == COMMERCIAL:
            if set(fields) != {"snapshot", "published_source_time", "expires_at"}:
                raise ReadinessError("write_scope_invalid")
            observation = fields["snapshot"]["$cond"][1]["$literal"]
            summary = snapshot_summary(observation, _clock(ctx.clock))
        else:
            windows = [key for key in fields if key in ("dashboard_7", "dashboard_30", "dashboard_90")]
            if len(windows) != 1 or set(fields) != {"schema", "window_end_riyadh", "expires_at", windows[0]}:
                raise ReadinessError("write_scope_invalid")
            observation = fields[windows[0]]["$cond"][1]["$literal"]
            summary = window_summary(observation, int(windows[0].split("_")[1]), _clock(ctx.clock), True)
        if ctx.mode == "capture":
            ctx.plans[job.ref] = summary
            return types.SimpleNamespace(matched_count=0, modified_count=0)
        if ctx.mode != "apply":
            raise ReadinessError("writes_disabled")
        now = _clock(ctx.clock)
        if now.astimezone(RIYADH).date() != ctx.day:
            raise ReadinessError("business_day_changed")
        if not all(_scope(ctx.environment, ctx.owner, job.kind).get(key) for key in ("owner_matches", "enabled")):
            raise ReadinessError("application_scope_changed")
        if not await ctx.indexes(name):
            raise ReadinessError("required_ttl_missing")
        # Recheck this exact source immediately before the derived write. The
        # existing publisher still supplies its monotonic cache update; this
        # is not an atomic transaction spanning all source jobs/cache slots.
        source_query, source_projection, fingerprint = ctx.last_read
        row = await ctx.bounded(lambda: ctx.db[JOBS].find_one(source_query, source_projection, max_time_ms=1500))
        if _fingerprint(row) != fingerprint:
            raise ReadinessError("job_changed_before_write")
        remaining = ctx.deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise ReadinessError("operation_timeout")
        ctx.attempted += 1
        try:
            result = await asyncio.wait_for(ctx.db[name].update_one(query, update, upsert=True), min(READ_SECONDS, remaining))
        except Exception:
            raise ReadinessError("cache_write_completion_unknown") from None
        ctx.completed += 1
        return result


def snapshot_summary(value, now):
    if type(value) is not dict:
        return {"available": False}
    source = _stamp(value.get("source_as_of"))
    valid = (value.get("schema") == "whatsapp_commercial_snapshot_v1"
             and value.get("internal_only") is True and value.get("status") in ("ready", "partial")
             and value.get("day") == now.astimezone(RIYADH).date().isoformat()
             and source is not None and source <= now
             and source.astimezone(RIYADH).date() == now.astimezone(RIYADH).date())
    age = int((now-source).total_seconds()) if valid else None
    return {"available": bool(valid), "source_age_seconds": age,
            "freshness": ("recent" if age <= 1800 else "delayed") if valid else "unavailable",
            "quality": value.get("status") if valid else "unavailable",
            "caveats": sorted(set(value.get("caveats", ())) & CAVEATS) if valid else [],
            "profit_verified": False}


def window_summary(value, days, now, cache_valid):
    source = _stamp(value.get("as_of")) if type(value) is dict else None
    products = value.get("products") if type(value) is dict else None
    valid = (cache_valid and source is not None and source <= now
             and source.astimezone(RIYADH).date() == now.astimezone(RIYADH).date()
             and type(value.get("generation")) is str and HEX_GENERATION.fullmatch(value["generation"]) is not None
             and value.get("window_days", 30) == days and type(products) is dict and len(products) <= MAX_PRODUCTS)
    count = sum(type(pid) is str and PRODUCT_ID.fullmatch(pid) is not None
                and type(row) is dict and row.get("reported_volume_observed") is True
                and row.get("reported_product_margin") in MARGINS for pid, row in products.items()) if valid else 0
    return {"window_days": days, "available": bool(valid and count),
            "observed_product_count": count,
            "source_age_seconds": int((now-source).total_seconds()) if valid else None,
            "basis": "independent_completed_window_not_common_revision", "profit_verified": False}


async def _cache_status(ctx):
    now = _clock(ctx.clock)
    snapshot = await ctx.modules.snapshot.read_latest_snapshot(ctx[COMMERCIAL], owner_id=ctx.owner, now=now)
    product_projection = {"schema": 1, "window_end_riyadh": 1, "expires_at": 1}
    for days in WINDOWS:
        product_projection.update({f"dashboard_{days}." + key: 1 for key in ("as_of", "generation", "window_days", "products")})
    product_projection.update({"catalog_stock." + key: 1 for key in ("as_of", "inventory_generation", "products")})
    row = await ctx[PRODUCT].find_one({"_id": ctx.ids[PRODUCT]}, product_projection) or {}
    expires = _stamp(row.get("expires_at"))
    valid = (row.get("schema") == "whatsapp_product_commercial_cache_v1"
             and row.get("window_end_riyadh") == ctx.modules.cache._closed_day(now)
             and expires is not None and expires > now)
    windows = [window_summary(row.get("dashboard_" + str(days)), days, now, valid) for days in WINDOWS]
    stock = row.get("catalog_stock")
    stamp = _stamp(stock.get("as_of")) if type(stock) is dict else None
    stock_products = stock.get("products") if type(stock) is dict else None
    fresh = (valid and stamp is not None and timedelta(0) <= now-stamp <= timedelta(minutes=10)
             and type(stock.get("inventory_generation")) is str
             and HEX_GENERATION.fullmatch(stock["inventory_generation"]) is not None
             and type(stock_products) is dict and len(stock_products) <= MAX_PRODUCTS)
    known = sum(type(pid) is str and PRODUCT_ID.fullmatch(pid) is not None
                and state in ("observed_positive", "observed_zero") for pid, state in stock_products.items()) if fresh else 0
    native = await ctx[INVENTORY].find_one({"_id": ctx.owner, "owner_id": ctx.owner},
        {"schema": 1, "ready.generation": 1, "ready.observed_at": 1, "ready.count": 1, "update_state": 1}) or {}
    meta = native.get("ready") if type(native.get("ready")) is dict else {}
    observed = _stamp(meta.get("observed_at"))
    native_valid = (native.get("schema") == "native-physical-inventory-v1"
                    and type(meta.get("generation")) is str and HEX_GENERATION.fullmatch(meta["generation"]) is not None
                    and observed is not None and timedelta(0) <= now-observed <= timedelta(minutes=10))
    return {"commercial": snapshot_summary(snapshot, now), "product_windows": windows,
            "inventory": {"cache_available": bool(fresh and known), "known_product_count": known,
                "cache_age_seconds": int((now-stamp).total_seconds()) if fresh else None,
                "native_observation_recent": bool(native_valid),
                "matches_current_native_generation": bool(fresh and native_valid and stock["inventory_generation"] == meta["generation"]),
                "next_action": "none" if fresh and known else "needs_native_refresh_hook",
                "inventory_refresh_requested": False, "saleability_verified": False}}


async def _publish(ctx, job):
    ctx.current_job, ctx.last_read = job, None
    now = _clock(ctx.clock)
    if job.kind == "executive":
        return await ctx.modules.executive.publish_saved_executive(
            ctx, owner_id=ctx.owner, key=job.key, generation=job.generation, now=now)
    return await ctx.modules.product.publish_saved_product_card(
        ctx, owner=ctx.owner, key=job.key, generation=job.generation, now=now)


async def inspect(db, modules, environment, *, jobs=(), apply=False, clock=lambda: datetime.now(timezone.utc)):
    """Inject DB/clock for isolated verification. CLI uses actual UTC only."""
    result = {"schema": "whatsapp_cache_readiness_v1", "mode": "apply" if apply else "preview",
              "ok": False, "apply_ready": False, "writes_attempted": 0, "writes_completed": 0,
              "publish_results": [], "blockers": [], "sources": []}
    ctx = None
    try:
        owner = environment.get(OWNER_ENV, "")
        if type(owner) is not str or not 1 <= len(owner) <= 200 or owner.strip() != owner or any(ord(c) < 32 for c in owner):
            raise ReadinessError("operator_owner_required")
        if (len(jobs) > 4 or any(not isinstance(job, Job) or job.kind not in ("executive", "product")
                or HEX_KEY.fullmatch(job.key) is None or HEX_GENERATION.fullmatch(job.generation) is None for job in jobs)
                or sum(job.kind == "executive" for job in jobs) > 1
                or sum(job.kind == "product" for job in jobs) > 3 or len({job.key for job in jobs}) != len(jobs)):
            raise ReadinessError("job_scope_invalid")
        ctx = BoundedDB(db, modules, owner, jobs, environment, clock)
        async with asyncio.timeout(MAX_SECONDS):
            result["configured"] = {kind: _scope(environment, owner, kind) for kind in ("executive", "product")}
            result["ttl"] = {"commercial": await ctx.indexes(COMMERCIAL), "product": await ctx.indexes(PRODUCT)}
            result["before"] = await _cache_status(ctx)
            ctx.mode = "capture"
            seen_windows = set()
            for job in jobs:
                try:
                    status = await _publish(ctx, job)
                    candidate = ctx.plans.get(job.ref)
                except ReadinessError:
                    raise
                except Exception:
                    status, candidate = "unavailable", None
                source = {"kind": job.kind, "job_ref": job.ref, "eligible": candidate is not None}
                if candidate is not None:
                    source["observation"] = candidate
                    if job.kind == "product":
                        days = candidate["window_days"]
                        if days in seen_windows:
                            raise ReadinessError("duplicate_product_window")
                        seen_windows.add(days)
                else:
                    result["blockers"].append("selected_source_unavailable")
                result["sources"].append(source)
            if not jobs:
                result["blockers"].append("exact_completed_jobs_required_for_apply")
            for kind in sorted({job.kind for job in jobs}):
                scope = result["configured"][kind]
                if not scope["owner_matches"]:
                    result["blockers"].append(kind + "_owner_scope_mismatch")
                if not scope["enabled"]:
                    result["blockers"].append(kind + "_feature_not_enabled")
                if not ctx.ttl[COMMERCIAL if kind == "executive" else PRODUCT]:
                    result["blockers"].append(kind + "_required_ttl_missing")
            result["blockers"] = sorted(set(result["blockers"]))
            result["apply_ready"] = not result["blockers"]
            if apply and result["apply_ready"]:
                ctx.mode = "apply"
                for job in jobs:
                    status = await _publish(ctx, job)
                    if status not in ("ready", "partial", "published_or_unchanged"):
                        raise ReadinessError("source_became_unavailable")
                    result["publish_results"].append({"kind": job.kind, "job_ref": job.ref,
                                                      "publisher_status": status})
                ctx.mode = "inspect"
                result["after"] = await _cache_status(ctx)
            result["ok"] = not apply or result["apply_ready"]
    except asyncio.TimeoutError:
        result["blockers"].append("operation_timeout")
    except ReadinessError as exc:
        result["blockers"].append(str(exc))
    except Exception:
        result["blockers"].append("cache_readiness_failed")
    if ctx is not None:
        if ctx.attempted and "after" not in result:
            # A partial result is observable, not rolled back. Readback uses
            # the same remaining operation deadline and read budget.
            ctx.mode = "inspect"
            try:
                result["after"] = await _cache_status(ctx)
            except Exception:
                result["readback_available"] = False
        result.update(writes_attempted=ctx.attempted, writes_completed=ctx.completed, bounded_reads=ctx.reads)
        result["write_completion_unknown"] = ctx.attempted != ctx.completed
    if not result["ok"]:
        result["apply_ready"] = False
    result["blockers"] = sorted(set(result["blockers"]))
    return result


class SafeParser(argparse.ArgumentParser):
    def error(self, _message):
        raise ReadinessError("invalid_arguments")


def parser():
    p = SafeParser(description=__doc__)
    p.add_argument("--source-root", required=True, help="Accepted Mezan source root; never starts server")
    p.add_argument("--executive-job", action="append", default=[], metavar="KEY:GENERATION")
    p.add_argument("--product-job", action="append", default=[], metavar="KEY:GENERATION")
    p.add_argument("--apply", action="store_true", help="Publish only derived caches from selected saved jobs")
    return p


async def _main_async(args):
    if len(args.executive_job) > 1 or len(args.product_job) > 3:
        raise ReadinessError("job_scope_invalid")
    jobs = [parse_job("executive", value) for value in args.executive_job]
    jobs += [parse_job("product", value) for value in args.product_job]
    modules = load_source(args.source_root)
    mongo_url, db_name = os.environ.get("MONGO_URL", ""), os.environ.get("DB_NAME", "")
    if not mongo_url or not db_name or len(db_name) > 128 or any(ord(c) < 32 for c in db_name):
        raise ReadinessError("database_configuration_required")
    from motor.motor_asyncio import AsyncIOMotorClient
    client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=1500, connectTimeoutMS=1500,
                               socketTimeoutMS=2000, maxPoolSize=2, tz_aware=True, connect=False)
    try:
        return await inspect(client[db_name], modules, os.environ, jobs=jobs, apply=args.apply)
    finally:
        client.close()


def main(argv=None):
    try:
        args = parser().parse_args(argv)
        result = asyncio.run(_main_async(args))
    except ReadinessError as exc:
        result = {"ok": False, "error_code": str(exc), "writes_attempted": 0}
    except Exception:
        result = {"ok": False, "error_code": "operator_tool_failed", "writes_attempted": 0}
    print(json.dumps(result, sort_keys=True, ensure_ascii=True, allow_nan=False))
    return 0 if result["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
