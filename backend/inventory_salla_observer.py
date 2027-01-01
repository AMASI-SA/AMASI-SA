"""Opt-in GET-only Salla quantity observations; never an inventory writer.

The existing mapping and native physical projection are fenced before/after
bounded provider reads. Saved reports have no executable sync payload. Unknown
identity, quantity, completeness or a changed source remains unverified.
"""
from __future__ import annotations

import asyncio
from collections import Counter
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import logging
import os
import re
from uuid import uuid4

import httpx
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError
from pymongo.read_concern import ReadConcern

from mezan_mcp.security import ReadOnlyHttpClient
from mezan_mcp.services import _decrypt_salla_access_token
from operational_inventory_projection import _projection, _SnapshotReads
from salla_inventory_sync_rules import (
    validate_branch_mappings, build_mezan_branch_targets, build_branch_sync_plan,
    remote_quantity_key,
)

FLAG = "MEZAN_INVENTORY_SALLA_OBSERVATION_ENABLED"
RUNS = "mezan_salla_inventory_sync_runs_v2"
MAPPINGS = "mezan_salla_branch_mappings_v2"
KIND = "inventory_integrity_observation"
CONTROL = "inventory_integrity_observer_control"
INTERVAL_SECONDS = 300
LEASE_SECONDS = 90
ROUND_SECONDS = 45
MAX_BRANCHES = 5
MAX_PAGES = 20
MAX_REQUESTS = 50
MAX_REMOTE_ROWS = 5000
MAX_REPORT_ROWS = 2000
MAX_PAGE_BYTES = 1024 * 1024
MAX_SOURCE_BYTES = 8 * 1024 * 1024
ENDPOINT = "https://api.salla.dev/admin/v2/products/quantities"
ID = re.compile(r"[A-Za-z0-9_.:-]{1,180}\Z")
CODE = re.compile(r"[a-z][a-z0-9_]{0,95}\Z")
log = logging.getLogger("mezan.inventory_salla_observer")


class ObservationError(Exception):
    def __init__(self, code):
        self.code = code if isinstance(code, str) and CODE.fullmatch(code) else "inventory_observation_unavailable"


def enabled():
    return os.environ.get(FLAG, "").strip().lower() in {"1", "true"}


def _now():
    return datetime.now(timezone.utc)


def _time(value):
    if isinstance(value, datetime):
        # Trusted BSON dates represent UTC even on Motor's default client.
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    try:
        result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if result.tzinfo is None:
            raise ValueError
        return result.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        raise ObservationError("inventory_observation_timestamp_unverified") from None


def _id(value):
    value = str(value) if isinstance(value, (str, int)) and not isinstance(value, bool) else ""
    return value if ID.fullmatch(value) else None


def _hash(value):
    wire = json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"), default=str).encode()
    if len(wire) > MAX_SOURCE_BYTES:
        raise ObservationError("inventory_observation_source_limit")
    return hashlib.sha256(wire).hexdigest()


def document_id(owner):
    return "inventory-observer:" + hashlib.sha256(str(owner).encode()).hexdigest()


async def _rows(db, collection, owner, columns, session, *, limit=30000, extra=None):
    rows = await db[collection].find({"user_id": owner, **(extra or {})}, columns, session=session).max_time_ms(5000).limit(limit + 1).to_list(limit + 1)
    if len(rows) > limit:
        raise ObservationError("inventory_observation_source_limit")
    return rows


async def _native_snapshot(db, owner):
    async with await db.client.start_session() as session:
        async with session.start_transaction(read_concern=ReadConcern("snapshot")):
            actors = await db.users.find({"id": owner}, {"role": 1, "disabled": 1, "deleted_at": 1, "is_active": 1}, session=session).limit(2).to_list(2)
            settings = await _rows(db, "settings", owner, {"g47_inventory.inventory_reconciliation_enabled": 1}, session, limit=1)
            if (len(actors) != 1 or actors[0].get("role") != "owner" or actors[0].get("disabled")
                    or actors[0].get("deleted_at") or actors[0].get("is_active") is False or len(settings) != 1
                    or (settings[0].get("g47_inventory") or {}).get("inventory_reconciliation_enabled") is not True):
                raise ObservationError("inventory_observation_owner_not_enabled")
            revisions = await db.mz2_atomic_owners.find({"_id": owner}, {"revision": 1}, session=session).limit(2).to_list(2)
            if len(revisions) != 1 or type(revisions[0].get("revision")) is not int:
                raise ObservationError("inventory_observation_revision_unverified")
            mappings = await _rows(db, MAPPINGS, owner, {"revision": 1, "mappings": 1}, session, limit=1)
            if len(mappings) != 1 or type(mappings[0].get("revision")) is not int:
                raise ObservationError("inventory_observation_mapping_unverified")
            try:
                normalized = validate_branch_mappings(mappings[0].get("mappings") or [])
            except (ValueError, TypeError):
                raise ObservationError("inventory_observation_mapping_unverified") from None
            if not normalized or len(normalized) > MAX_BRANCHES or any(
                    not _id(row["salla_branch_id"]) or not row["salla_branch_id"].isdecimal()
                    or not _id(row["mezan_warehouse_id"]) for row in normalized):
                raise ObservationError("inventory_observation_mapping_limit")
            warehouses = await _rows(db, "warehouse_locations_warehouses", owner, {"id": 1, "status": 1}, session)
            usable = {row.get("id") for row in warehouses if row.get("status") != "disabled"}
            if any(row["mezan_warehouse_id"] not in usable for row in normalized):
                raise ObservationError("inventory_observation_warehouse_unverified")
            integrations = await _rows(db, "salla_integrations", owner, {
                "status": 1, "scope": 1, "expires_at": 1, "access_token_encrypted": 1,
                "merchant_id": 1, "store_id": 1}, session, limit=1)
            if len(integrations) != 1 or integrations[0].get("status") != "connected":
                raise ObservationError("inventory_observation_read_connection_unavailable")
            integration = integrations[0]
            scopes = integration.get("scope") or []
            if isinstance(scopes, str):
                scopes = scopes.split()
            if not isinstance(scopes, list) or not set(scopes).intersection({"products.read", "products.read_write"}):
                raise ObservationError("inventory_observation_read_scope_unavailable")
            products = await _rows(db, "mezan_products_v2", owner, {"mezan_product_id": 1, "salla_product_id": 1,
                "sku": 1, "variants": 1, "variants_count": 1, "raw_salla.options": 1,
                "archived": 1, "deleted": 1, "deleted_at": 1}, session)
            profiles = await _rows(db, "mezan_product_operation_profiles_v2", owner, {"salla_product_id": 1,
                "inventory_policy": 1, "stockout_policy": 1, "low_stock_threshold": 1}, session)
            bundles = await _rows(db, "mezan_bundle_definitions_v2", owner, {"id": 1, "product_id": 1,
                "salla_product_id": 1, "revision": 1, "status": 1}, session, limit=5000)
            stock = await _projection(_SnapshotReads(db, session), owner)
            # Generated observation times are not source revisions. Retain
            # exact native facts while excluding the reader's own wall clock.
            fingerprint = _hash({"revision": revisions[0]["revision"], "mapping": mappings,
                "products": products, "profiles": profiles, "bundles": bundles,
                "items": stock["items"], "warnings": stock.get("warnings"), "integration": integration})
            return {"fingerprint": fingerprint, "revision": revisions[0]["revision"],
                "mapping_revision": mappings[0]["revision"], "mappings": normalized,
                "products": products, "profiles": profiles, "bundles": bundles,
                "stock": stock, "integration": integration}


class _BoundedGet:
    def __init__(self, client):
        self.client = client

    async def get(self, url, **kwargs):
        chunks, length = [], 0
        async with self.client.stream("GET", url, **kwargs) as response:
            async for chunk in response.aiter_bytes():
                length += len(chunk)
                if length > MAX_PAGE_BYTES:
                    raise ObservationError("inventory_observation_provider_response_limit")
                chunks.append(chunk)
            return httpx.Response(response.status_code, headers=response.headers, content=b"".join(chunks))


async def _quantities(client, token, branch, budget):
    result = []
    declared_pages = None
    for page in range(1, MAX_PAGES + 1):
        budget["requests"] += 1
        if budget["requests"] > MAX_REQUESTS:
            raise ObservationError("inventory_observation_provider_page_limit")
        response = await client.get(ENDPOINT, params={"branch": branch, "page": page, "per_page": 100},
            headers={"Authorization": "Bearer " + token, "Accept": "application/json"})
        if response.status_code == 401:
            raise ObservationError("inventory_observation_read_token_rejected")
        if response.status_code == 429:
            raise ObservationError("inventory_observation_provider_rate_limited")
        if response.status_code != 200 or "application/json" not in response.headers.get("Content-Type", "").lower():
            raise ObservationError("inventory_observation_provider_read_failed")
        try:
            body = response.json()
            rows = body.get("data")
            pagination = body.get("pagination") or {}
            total = pagination.get("totalPages", pagination.get("total_pages", pagination.get("last_page")))
            if total is not None:
                if isinstance(total, bool) or int(total) != float(total) or not 0 <= int(total) <= MAX_PAGES:
                    raise ObservationError("inventory_observation_provider_page_limit")
                if declared_pages is not None and declared_pages != int(total):
                    raise ObservationError("inventory_observation_provider_pagination_changed")
                declared_pages = int(total)
            if (body.get("success") is False or not isinstance(rows, list) or len(rows) > 100
                    or any(not isinstance(row, dict) for row in rows)):
                raise ValueError
            if rows and declared_pages is not None and page > declared_pages:
                raise ObservationError("inventory_observation_provider_pagination_changed")
        except ObservationError:
            raise
        except (ValueError, TypeError, AttributeError, OverflowError):
            raise ObservationError("inventory_observation_provider_shape_unverified") from None
        result.extend(rows)
        if len(result) > MAX_REMOTE_ROWS:
            raise ObservationError("inventory_observation_provider_row_limit")
        if not rows and declared_pages is not None and page < declared_pages:
            raise ObservationError("inventory_observation_provider_pagination_changed")
        if not rows or declared_pages is not None and page >= declared_pages:
            return result
    raise ObservationError("inventory_observation_provider_page_limit")


def _remote_valid(row):
    try:
        value = row.get("quantity")
        amount = Decimal(str(value))
        return (remote_quantity_key(row) and type(row.get("unlimited_quantity")) is bool
            and not isinstance(value, bool) and amount.is_finite() and 0 <= amount <= 10**15
            and amount == amount.to_integral_value())
    except (InvalidOperation, ValueError, TypeError):
        return False


def comparison(snapshot, branches):
    """Reuse existing exact identity rules, never their publishable payload."""
    products = snapshot["products"]
    stock = snapshot["stock"]["items"]
    product_counts = Counter(str(row.get("salla_product_id")) for row in products)
    canonical_counts = Counter(str(row.get("mezan_product_id")) for row in products)
    canonical = {str(row.get("mezan_product_id")): row for row in products}
    issues, rows = [], []
    if snapshot["stock"].get("warnings"):
        issues.append({"code": "inventory_observation_native_coverage_unverified"})
    mapped_warehouses = {mapping["mezan_warehouse_id"] for mapping, _ in branches}
    unmapped_warehouses = {item.get("warehouse_id") for item in stock if item.get("warehouse_id") not in mapped_warehouses}
    if unmapped_warehouses:
        issues.append({"code": "inventory_observation_warehouse_mapping_incomplete", "count": len(unmapped_warehouses)})
    native = []
    unknown_products = set()
    for item in stock:
        if item.get("kind") != "product":
            continue
        product = canonical.get(str(item.get("product_id")))
        if not product:
            issues.append({"code": "inventory_observation_product_identity_unverified"})
            continue
        pid = str(product.get("salla_product_id") or "")
        if (product_counts[pid] != 1 or canonical_counts[str(item.get("product_id"))] != 1
                or any(item.get(field) is None for field in ("physical", "reserved", "held", "available"))
                or item.get("unit") not in {"piece", "pieces", "unit", "units", "set", "pair"}
                or Decimal(str(item["available"])) != Decimal(str(item["available"])).to_integral_value()):
            unknown_products.add(pid)
            continue
        native.append({"warehouse_id": item.get("warehouse_id"),
            "identifiers": {str(item.get("product_id")), pid}, "remaining": item["available"],
            "salla_variant_id": item.get("variant_id"), "eligibility_reason": None})
    observed_products = {str(item) for row in native for item in row["identifiers"]}
    catalog = [row for row in products if str(row.get("salla_product_id")) in observed_products
        and str(row.get("salla_product_id")) not in unknown_products and not any(row.get(k) for k in ("archived", "deleted", "deleted_at"))]
    profiles = [{"salla_product_id": row["salla_product_id"], "inventory_policy": "branch_stock_required"} for row in catalog]
    for pid in unknown_products:
        issues.append({"code": "inventory_observation_native_quantity_unverified", "salla_product_id": _id(pid)})
    for mapping, remote in branches:
        branch, warehouse = mapping["salla_branch_id"], mapping["mezan_warehouse_id"]
        target_result = build_mezan_branch_targets(products=catalog, profiles=profiles, stock_rows=native, warehouse_id=warehouse)
        targets = [target for target in target_result["targets"] if target.get("has_stock_evidence") is True]
        for target in target_result["targets"]:
            if target.get("has_stock_evidence") is not True:
                issues.append({"code": "inventory_observation_target_without_native_evidence",
                    "target_key": _id(target.get("target_key")), "salla_branch_id": branch})
        issues.extend({"code": reason.get("code"), "salla_product_id": _id(reason.get("salla_product_id")),
            "salla_branch_id": branch} for reason in target_result["issues"])
        valid, invalid = [], set()
        for row in remote:
            key = remote_quantity_key(row)
            if not _remote_valid(row):
                invalid.add(key)
            else:
                valid.append({**row, "quantity": int(Decimal(str(row["quantity"])))})
        for key in invalid:
            issues.append({"code": "inventory_observation_remote_quantity_unverified", "target_key": _id(key), "salla_branch_id": branch})
        targets = [target for target in targets if target["target_key"] not in invalid]
        plan = build_branch_sync_plan(salla_branch_id=branch, warehouse_id=warehouse, targets=targets, remote_quantities=valid)
        issues.extend({"code": reason.get("code"), "target_key": _id(reason.get("target_key")), "salla_branch_id": branch} for reason in plan["issues"])
        for row in plan["rows"]:
            unlimited = row["remote_unlimited"]
            if unlimited:
                issues.append({"code": "inventory_observation_unlimited_policy_not_quantity_comparable",
                    "salla_product_id": _id(row.get("salla_product_id")), "salla_branch_id": branch})
            rows.append({"salla_branch_id": branch, "warehouse_id": warehouse,
                "salla_product_id": _id(row.get("salla_product_id")), "variant_id": _id(row.get("salla_variant_id")),
                "native_available": row["desired_quantity"], "salla_quantity": None if unlimited else row["remote_quantity"],
                "salla_unlimited": unlimited, "difference": None if unlimited else row["remote_quantity"] - row["desired_quantity"],
                "state": "unlimited_policy_not_quantity_comparable" if unlimited else "difference" if row["remote_quantity"] != row["desired_quantity"] else "matched"})
    components = sum(item.get("kind") == "component" for item in stock)
    if components:
        issues.append({"code": "inventory_observation_component_provider_mapping_unverified", "count": components})
    if snapshot["bundles"]:
        issues.append({"code": "inventory_observation_kit_parent_coverage_unverified", "count": len(snapshot["bundles"])})
    truncated = len(rows) > MAX_REPORT_ROWS or len(issues) > MAX_REPORT_ROWS
    return {"comparisons": rows[:MAX_REPORT_ROWS], "issues": issues[:MAX_REPORT_ROWS],
        "comparison_rows": len(rows), "difference_rows": sum(row["state"] == "difference" for row in rows),
        "unlimited_rows": sum(row["salla_unlimited"] for row in rows),
        "component_rows_unmapped": components, "kit_definitions_unmapped": len(snapshot["bundles"]),
        "warehouse_scopes_unmapped": len(unmapped_warehouses),
        "scope_complete": not issues and not truncated and bool(rows), "report_truncated": truncated}


async def observe_owner(db, owner, *, now=None, transport=None):
    started = _time(now) if now is not None else _now()
    report = {"kind": KIND, "read_only": True, "executable": False,
        "stock_write_performed": False, "provider_write_performed": False,
        "financial_posting_performed": False, "credential_refresh_performed": False,
        "started_at": started.isoformat(), "interval_seconds": INTERVAL_SECONDS,
        "coverage": "native_product_lots_in_configured_branches",
        "status": "unverified", "source_current": False, "comparisons": [], "issues": []}
    try:
        if not enabled():
            raise ObservationError("inventory_observation_disabled")
        async with asyncio.timeout(ROUND_SECONDS):
            before = await _native_snapshot(db, owner)
            integration = before["integration"]
            if _time(integration.get("expires_at")) <= started:
                raise ObservationError("inventory_observation_read_token_expired")
            try:
                token = _decrypt_salla_access_token(integration.get("access_token_encrypted"))
                if not token:
                    raise ValueError
            except Exception:
                raise ObservationError("inventory_observation_read_token_unavailable") from None
            budget, branches = {"requests": 0}, []
            async with httpx.AsyncClient(timeout=httpx.Timeout(8), follow_redirects=False, transport=transport) as raw:
                client = ReadOnlyHttpClient(_BoundedGet(raw), allowed_hosts={"api.salla.dev"})
                for mapping in before["mappings"]:
                    remote = await _quantities(client, token, mapping["salla_branch_id"], budget)
                    branches.append((mapping, remote))
            after = await _native_snapshot(db, owner)
            if not enabled() or before["fingerprint"] != after["fingerprint"]:
                raise ObservationError("inventory_observation_source_changed")
            report.update(comparison(before, branches), source_current=True,
                source_revision=before["revision"], mapping_revision=before["mapping_revision"],
                source_fingerprint=before["fingerprint"], provider_requests=budget["requests"],
                provider_consistency="bounded_window_without_provider_snapshot_watermark")
            report["status"] = "partial" if not report["scope_complete"] else "differences" if report["difference_rows"] else "matched"
    except ObservationError as exc:
        report["issues"] = [{"code": exc.code}]
    except TimeoutError:
        report["issues"] = [{"code": "inventory_observation_deadline_exceeded"}]
    except Exception:
        # Never persist provider bodies, credentials or exception text.
        report["issues"] = [{"code": "inventory_observation_unavailable"}]
    report["completed_at"] = (_time(now) if now is not None else _now()).isoformat()
    return report


async def run_once(db, *, now=None, limit=5, transport=None):
    if not enabled():
        return {"disabled": True, "claimed": 0, "saved": 0}
    if type(limit) is not int or not 1 <= limit <= 20:
        raise ValueError("inventory_observation_batch_limit")
    at = _time(now) if now is not None else _now()
    settings = await db.settings.find({"g47_inventory.inventory_reconciliation_enabled": True}, {"user_id": 1}).sort("user_id", 1).limit(101).to_list(101)
    owners = list(dict.fromkeys(row.get("user_id") for row in settings[:100] if _id(row.get("user_id"))))
    counts = {"disabled": False, "claimed": 0, "saved": 0, "owner_window_complete": len(settings) <= 100}
    for owner in owners:
        if counts["claimed"] >= limit or not enabled():
            break
        key = document_id(owner)
        try:
            await db[RUNS].update_one({"_id": key}, {"$setOnInsert": {"user_id": owner, "kind": CONTROL,
                "status": "observation_control", "executable": False, "next_attempt_at": at, "lease_until": at}}, upsert=True)
        except DuplicateKeyError:
            pass
        token = uuid4().hex
        claimed = await db[RUNS].find_one_and_update({"_id": key, "user_id": owner, "kind": CONTROL,
            "next_attempt_at": {"$lte": at}, "lease_until": {"$lte": at}},
            {"$set": {"claim_token": token, "lease_until": at + timedelta(seconds=LEASE_SECONDS),
                      "next_attempt_at": at + timedelta(seconds=INTERVAL_SECONDS)}}, return_document=ReturnDocument.AFTER)
        if not claimed:
            continue
        counts["claimed"] += 1
        report = await observe_owner(db, owner, now=now, transport=transport)
        settled_at = _time(now) if now is not None else _now()
        settled = await db[RUNS].update_one({"_id": key, "claim_token": token, "lease_until": {"$gt": settled_at}},
            {"$set": {"last_report": report, "last_observed_at": settled_at, "lease_until": settled_at},
             "$unset": {"claim_token": ""}})
        counts["saved"] += settled.matched_count == 1
    return counts


async def start_worker(db):
    if not enabled():
        return None

    async def run():
        while True:
            try:
                await run_once(db)
            except Exception:
                log.warning("inventory_observation_worker_retry_required")
            await asyncio.sleep(5)
    return asyncio.create_task(run(), name="inventory-salla-observation")
