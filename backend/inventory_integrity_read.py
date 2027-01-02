"""Bounded, read-only evidence for order inventory integrity.

Warehouse occupancy and the existing reservation authorities remain the only
stock sources. This reader never evaluates a shipping decision, invokes a
writer, changes a provider quantity, or applies its correction candidates.
"""
from __future__ import annotations

import base64
import asyncio
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import json
import re

from bson import BSON
from fastapi import HTTPException
from pymongo.read_concern import ReadConcern
from pymongo.errors import PyMongoError

from operational_balance_store import digest
from operational_inventory_projection import _projection, SOURCE_COLUMNS
from operational_financial_activity_runtime import prepare_in_thread
from product_fulfillment_rules import FULFILLMENT_DECISIONS

SCHEMA = "inventory-integrity-v1"
PAGE_SIZE = 100
HISTORY_LIMIT = 500
ALLOCATION_LIMIT = 10000
ACTIVE_COMMITMENT_LIMIT = 10000
ACTIVE_REFERENCE_BYTES = 4 * 1024 * 1024
IDENTIFIER = re.compile(r"[A-Za-z0-9_.:-]{1,180}\Z")
CODE = re.compile(r"[A-Za-z0-9_:-]{1,100}\Z")
TERMINAL = ["cancelled", "canceled", "deleted", "refunded", "returned", "completed", "delivered"]
READ_SOURCES = frozenset({
    "unified_orders", FULFILLMENT_DECISIONS, "warehouse_locations", "warehouse_locations_warehouses",
    "mezan_products_v2", "mezan_cost_resources_v2", "mezan_inventory_reservations_v2",
    "mezan_component_consumption_units_v1", "mz2_inventory_cost_states", "mezan_inventory_receipts_v2",
    "mz2_atomic_owners", "warehouse_location_events", "mz2_opening_inventory_initializations",
    "mz2_standalone_inventory_entries_v1", "mezan_salla_opening_reviews_v1", "mezan_bundle_definitions_v2",
    "mezan_salla_inventory_sync_runs_v2", "mezan_salla_branch_mappings_v2",
})


def identity(value):
    return str(value) if isinstance(value, (str, int)) and not isinstance(value, bool) and IDENTIFIER.fullmatch(str(value)) else None


def code(value):
    return value if isinstance(value, str) and CODE.fullmatch(value) else None


def quantity(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = value.to_decimal() if hasattr(value, "to_decimal") else Decimal(str(value))
        return parsed if parsed.is_finite() and 0 <= parsed <= Decimal("1000000000000000") else None
    except (InvalidOperation, TypeError, ValueError):
        return None


def timestamp(value):
    try:
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.astimezone(timezone.utc) if parsed.tzinfo is not None else None
    except (TypeError, ValueError, OverflowError):
        return None


def iso(value):
    parsed = timestamp(value)
    return parsed.isoformat() if parsed else None


def numeric(value):
    parsed = quantity(value)
    return float(parsed) if parsed is not None else None


def signed_numeric(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = Decimal(str(value))
        return float(parsed) if parsed.is_finite() and abs(parsed) <= Decimal("1000000000000000") else None
    except (InvalidOperation, TypeError, ValueError):
        return None


def _cursor(value):
    if value is None:
        return None
    try:
        if len(value) > 600:
            raise ValueError
        parts = json.loads(base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)))
        if (not isinstance(parts, list) or len(parts) != 2
                or (parts[0] is not None and (not isinstance(parts[0], str) or len(parts[0]) > 100))
                or not identity(parts[1])):
            raise ValueError
        return parts
    except Exception:
        raise HTTPException(422, detail={"code": "inventory_integrity_cursor_invalid"}) from None


def _next_cursor(row):
    date = str(row["order_date"]) if row.get("order_date") is not None else None
    return base64.urlsafe_b64encode(json.dumps([date, row["order_number"]], separators=(",", ":")).encode()).decode().rstrip("=")


class _ReadSnapshot:
    """Only find is exposed to the projection and this audit."""
    def __init__(self, db, session):
        self.db, self.session = db, session

    def __getitem__(self, name):
        if name not in READ_SOURCES:
            raise ValueError("inventory_integrity_source_not_allowed")
        collection, session = self.db[name], self.session

        class ReadCollection:
            def find(self, *args, **kwargs):
                if name == "mezan_component_consumption_units_v1" and len(args) < 2 and "projection" not in kwargs:
                    kwargs["projection"] = SOURCE_COLUMNS[name]
                return collection.find(*args, **kwargs, session=session).max_time_ms(5000)

        return ReadCollection()


def _allocations(rows, *, field="allocations"):
    result = []
    for allocation in rows.get(field) or []:
        if not isinstance(allocation, dict):
            continue
        original = allocation.get("eligibility_identity") or allocation.get("inventory_identity") or {}
        original = original if isinstance(original, dict) else {}
        result.append({
            "allocation_id": identity(allocation.get("id")),
            "inventory_row_key": identity(allocation.get("inventory_row_key")),
            "location_id": identity(allocation.get("location_id")),
            "warehouse_id": identity(allocation.get("warehouse_id")),
            "lot_id": identity(allocation.get("lot_id") or allocation.get("receipt_id")),
            "product_id": identity(original.get("product_id") or rows.get("mezan_product_id") or rows.get("product_id")),
            "variant_id": identity(original.get("variant_id") or original.get("salla_variant_id")),
            "resource_id": None if original.get("item_type") == "product" else identity(allocation.get("resource_id") or original.get("resource_id")),
            "bundle_leaf_id": identity(allocation.get("bundle_leaf_id")),
            "quantity": numeric(allocation.get("quantity")),
        })
    return result


def _hold(row, *, component=False):
    return {
        "id": identity(row.get("id") or str(row.get("_id") or "")),
        "kind": "component_unit" if component else "product",
        "line_key": identity(row.get("order_line_id") if component else row.get("line_key")),
        "state": code(row.get("state") if component else row.get("status")),
        "requested_quantity": numeric(row.get("requested_quantity", row.get("quantity"))),
        "reserved_quantity": numeric(row.get("reserved_quantity")),
        "issued_quantity": numeric(row.get("issued_quantity")),
        "source_revision": row.get("source_revision") if type(row.get("source_revision")) is int else None,
        "created_at": iso(row.get("created_at")), "updated_at": iso(row.get("updated_at")),
        "consumed_at": iso(row.get("consumed_at")), "released_at": iso(row.get("released_at")),
        "release_reason": code(row.get("release_reason")),
        "allocations": _allocations(row), "issued_allocations": _allocations(row, field="issued_allocations"),
    }


def _queue(row):
    queue = row.get("inventory_order_intake")
    queue = queue if isinstance(queue, dict) else {}
    return {
        "state": code(queue.get("state")),
        "attempts": queue.get("attempts") if type(queue.get("attempts")) is int and queue["attempts"] >= 0 else None,
        "source_revision": queue.get("source_revision") if type(queue.get("source_revision")) is int else None,
        "received_at": iso(queue.get("received_at") or queue.get("first_received_at") or queue.get("queued_at")),
        "next_attempt_at": iso(queue.get("next_attempt_at")),
        "completed_at": iso(queue.get("completed_at")),
        "error_code": code(queue.get("error_code") or queue.get("last_error_code")),
        "first_reserved_at": iso(queue.get("first_reserved_at")),
        "reservation_latency_ms": numeric(queue.get("reservation_latency_ms")),
        "receipt_basis": queue.get("receipt_basis") if queue.get("receipt_basis") in {"webhook_ingress", "canonical_commit"} else None,
    }


def public_observer_report(report, *, revision, mapping_revision, observed_at):
    if (not isinstance(report, dict) or report.get("kind") != "inventory_integrity_observation"
            or report.get("read_only") is not True or report.get("executable") is not False):
        return None
    completed = timestamp(report.get("completed_at"))
    now = timestamp(observed_at)
    age = (now - completed).total_seconds() if now and completed else None
    rows = []
    for row in (report.get("comparisons") or [])[:2000]:
        if not isinstance(row, dict):
            continue
        rows.append({**{key: identity(row.get(key)) for key in ("salla_branch_id", "warehouse_id", "salla_product_id", "variant_id")},
            "native_available": numeric(row.get("native_available")), "salla_quantity": numeric(row.get("salla_quantity")),
            "salla_unlimited": row.get("salla_unlimited") if type(row.get("salla_unlimited")) is bool else None,
            "difference": signed_numeric(row.get("difference")), "state": code(row.get("state"))})
    source_revision = report.get("source_revision") if type(report.get("source_revision")) is int else None
    original_mapping = report.get("mapping_revision") if type(report.get("mapping_revision")) is int else None
    return {"kind": "inventory_integrity_observation", "read_only": True, "executable": False,
        "status": report.get("status") if report.get("status") in {"matched", "differences", "partial", "unverified"} else "unverified",
        "started_at": iso(report.get("started_at")), "completed_at": iso(report.get("completed_at")),
        "source_revision": source_revision, "mapping_revision": original_mapping,
        "current_at_read": report.get("source_current") is True and source_revision == revision
            and original_mapping == mapping_revision and age is not None and 0 <= age <= 360,
        "observation_age_seconds": int(age) if age is not None and age >= 0 else None,
        "scope_complete": report.get("scope_complete") is True,
        "coverage": "native_product_lots_in_configured_branches",
        "difference_rows": report.get("difference_rows") if type(report.get("difference_rows")) is int else None,
        "component_rows_unmapped": report.get("component_rows_unmapped") if type(report.get("component_rows_unmapped")) is int else None,
        "kit_definitions_unmapped": report.get("kit_definitions_unmapped") if type(report.get("kit_definitions_unmapped")) is int else None,
        "comparisons": rows, "issues": [{"code": code(row.get("code")) or "inventory_observation_unavailable"}
            for row in (report.get("issues") or [])[:2000] if isinstance(row, dict)]}


def project_integrity(*, stock, orders, decisions, reservations, units, events, revision,
                      observed_at, orders_complete=True, history_complete=True, next_cursor=None,
                      observer_report=None, mapping_revision=None):
    """Pure projection: unknown source/quantity evidence stays unknown."""
    by_order, direct, component = {}, defaultdict(list), defaultdict(list)
    duplicate_decisions = {key for key, count in Counter(row.get("order_number") for row in decisions).items() if count > 1}
    duplicate_orders = {key for key, count in Counter(row.get("order_number") for row in orders).items() if count > 1}
    for row in decisions:
        key = row.get("order_number")
        if key and key not in duplicate_decisions:
            by_order[key] = row
    for row in reservations:
        direct[row.get("order_number")].append(_hold(row))
    for row in units:
        component[row.get("order_id")].append(_hold(row, component=True))
    projected, correction_preview = [], []
    slo_measured, slo_over, canonical_measured = 0, 0, 0
    for order in orders:
        number = identity(order.get("order_number"))
        if not number:
            continue
        decision = by_order.get(number, {})
        fence = decision.get("inventory_source_fence")
        fence = fence if isinstance(fence, dict) else {}
        watermark = order.get("g47_salla_snapshot")
        watermark = watermark if isinstance(watermark, dict) else {}
        current_revision = watermark.get("revision") if type(watermark.get("revision")) is int else None
        fence_revision = fence.get("source_revision") if type(fence.get("source_revision")) is int else None
        current = (number not in duplicate_orders and current_revision is not None and current_revision == fence_revision
            and iso(watermark.get("source_updated_at")) == iso(fence.get("source_updated_at")))
        combined = decision.get("inventory_commitment_summary")
        combined = combined if isinstance(combined, dict) else {}
        combined_current = bool(combined) and combined.get("source_revision") == fence_revision and current
        effective = combined if combined_current else fence
        queue = _queue(order)
        findings, shortages, line_exceptions = [], [], []
        if number in duplicate_orders:
            findings.append("duplicate_inventory_source_order")
        if number in duplicate_decisions:
            findings.append("duplicate_inventory_decision")
        elif not fence:
            findings.append("inventory_source_fence_missing")
        elif not current:
            findings.append("inventory_source_revision_unverified")
        if combined and not combined_current:
            findings.append("inventory_commitment_summary_stale")
            current = False
        if component[number] and not combined:
            findings.append("component_commitment_summary_missing")
            current = False
        for entry in effective.get("exceptions") or []:
            if isinstance(entry, dict):
                reason = code(entry.get("code")) or "inventory_line_exception"
                findings.append(reason)
                line_exceptions.append({"line_key": identity(entry.get("line_key") or entry.get("order_line_id")), "code": reason})
        for entry in effective.get("shortages") or []:
            if not isinstance(entry, dict):
                findings.append("inventory_shortage_evidence_invalid")
                continue
            amount = numeric(entry.get("missing_quantity"))
            if amount is None:
                findings.append("inventory_shortage_evidence_invalid")
                continue
            if amount > 0:
                shortages.append({"line_key": identity(entry.get("line_key") or entry.get("order_line_id")),
                    "component_id": identity(entry.get("component_id")),
                    "unit_index": entry.get("unit_index") if type(entry.get("unit_index")) is int and entry["unit_index"] >= 0 else None,
                    **{key: numeric(entry.get(key)) for key in ("requested_quantity", "reserved_quantity", "issued_quantity", "missing_quantity")}})
        if shortages:
            findings.append("inventory_shortage")
        if queue["error_code"]:
            findings.append(queue["error_code"])
        if queue["state"] in {"pending", "queued", "retry", "failed", "error", "processing"}:
            findings.append("inventory_intake_" + queue["state"])
        holds = direct[number] + component[number]
        cancelled = watermark.get("cancelled") is True or str(order.get("order_status_slug") or "").casefold() in {"cancelled", "canceled", "deleted"}
        if cancelled and any(row["state"] in {"active", "reserved"} for row in holds):
            findings.append("cancelled_order_active_reservation")
        if not history_complete:
            findings.append("inventory_history_window_incomplete")
        elapsed, canonical_elapsed = None, None
        # Reconciliation updates evaluated_at repeatedly. Measure the worker's
        # persisted first successful reservation for this exact source revision.
        if current and queue["source_revision"] == current_revision and queue["reservation_latency_ms"] is not None:
            if queue["receipt_basis"] == "webhook_ingress":
                elapsed = queue["reservation_latency_ms"] / 1000
                slo_measured += 1
                slo_over += elapsed > 10
            elif queue["receipt_basis"] == "canonical_commit":
                canonical_elapsed = queue["reservation_latency_ms"] / 1000
                canonical_measured += 1
        state = code(effective.get("state") or effective.get("status")) or "unverified"
        item = {"order_number": number, "status": code(order.get("order_status_slug")),
            "source_revision": current_revision, "evaluated_revision": fence_revision,
            "source_updated_at": iso(watermark.get("source_updated_at")),
            "evaluated_at": iso(effective.get("updated_at")), "state": state,
            "component_summary_current": combined_current,
            "source_current": current, "queue": queue, "shortages": shortages, "line_exceptions": line_exceptions,
            "findings": list(dict.fromkeys(findings)), "holds": holds,
            "receipt_to_reserve_seconds": elapsed, "canonical_commit_to_reserve_seconds": canonical_elapsed}
        projected.append(item)
        # This is evidence to review, never an executable financial/stock plan.
        # Prior issued or ambiguous history makes automatic correction unsafe.
        if item["findings"] or shortages:
            issued = any(row["state"] == "consumed" or (row["issued_quantity"] or 0) > 0 for row in holds)
            candidate = {"order_number": number, "source_revision": current_revision,
                "existing_reservation_ids": [row["id"] for row in holds if row["id"]],
                "line_shortages": shortages, "findings": item["findings"],
                "inventory_revision": revision, "source_current": current,
                "history_window_complete": history_complete,
                "action": "review_original_issue_history" if issued else "review_cancellation_release" if cancelled else "evaluate_current_source_and_reservations",
                "blocked": not current or not history_complete or issued,
                "stock_write_performed": False, "requires_separate_approval": True,
                "movement_audit_required": True}
            candidate["evidence_hash"] = digest(candidate)
            correction_preview.append(candidate)
    stock_fields = ("id", "kind", "product_id", "resource_id", "variant_id", "unit", "location_id", "warehouse_id",
                    "physical", "reserved", "held", "available")
    balances = [{key: row.get(key) for key in stock_fields} for row in stock.get("items") or []]
    movements = []
    for row in events:
        allocations = _allocations(row)
        locations = sorted({entry["location_id"] for entry in allocations if entry["location_id"]})
        before, after = numeric(row.get("quantity_before")), numeric(row.get("quantity_after"))
        physical_delta = signed_numeric(row.get("physical_quantity_delta"))
        amount = numeric(row.get("quantity"))
        if amount is None:
            if row.get("event_type") == "inventory_issue" and physical_delta is not None:
                amount = abs(physical_delta)
            elif before is not None and after is not None:
                amount = abs(after - before)
        movements.append({"id": identity(row.get("id") or str(row.get("_id") or "")),
            "event_type": code(row.get("event_type")), "occurred_at": iso(row.get("occurred_at")),
            "order_number": identity(row.get("order_number") or row.get("order_id")),
            "reservation_id": identity(row.get("reservation_id")), "line_key": identity(row.get("line_key") or row.get("order_line_id") or row.get("order_item_id")),
            "location_id": identity(row.get("location_id")) or (locations[0] if len(locations) == 1 else None),
            "location_ids": locations, "warehouse_id": identity(row.get("warehouse_id")),
            "quantity": amount, "quantity_before": before, "quantity_after": after,
            "physical_quantity_delta": physical_delta,
            "source_revision": row.get("source_revision") if type(row.get("source_revision")) is int else None})
    return {"schema_version": SCHEMA, "read_only": True, "stock_write_performed": False,
        "financial_posting_performed": False, "provider_calls_made": False,
        "observed_at": iso(observed_at), "inventory_revision": revision,
        "window_complete": orders_complete, "history_window_complete": history_complete,
        "next_cursor": next_cursor, "orders": projected, "balances": balances, "movements": movements,
        "correction_preview": correction_preview,
        "salla_observation": public_observer_report(observer_report, revision=revision,
            mapping_revision=mapping_revision, observed_at=observed_at),
        "summary": {"orders_observed": len(projected), "orders_with_findings": sum(bool(row["findings"]) for row in projected),
                    "shortage_lines": sum(len(row["shortages"]) for row in projected),
                    "queue_pending": sum(row["queue"]["state"] in {"pending", "queued", "retry", "failed", "error", "processing"} for row in projected)},
        "slo": {"target_seconds": 10, "reconciliation_interval_seconds": 300,
                "measured_orders": slo_measured, "over_target_orders": slo_over,
                "canonical_commit_measured_orders": canonical_measured,
                "unmeasured_orders": len(projected) - slo_measured},
        "salla_comparison_basis": "saved_catalogue_snapshot_not_same_interval_provider_audit",
        "warnings": list(stock.get("warnings") or [])}


async def read_integrity(db, owner, *, order_number=None, cursor=None, clock=None):
    try:
        async with asyncio.timeout(20):
            return await _read_integrity(db, owner, order_number=order_number, cursor=cursor, clock=clock)
    except (TimeoutError, PyMongoError):
        raise HTTPException(503, detail={"code": "inventory_integrity_snapshot_unavailable"}) from None


async def _active_order_numbers(reads, owner):
    """Expand coverage from native live commitments, never from issued history.

    Project references only, share the audit snapshot/deadline, and fail closed
    rather than certify a truncated set or a commitment without an owner order.
    """
    numbers, count, remaining = set(), 0, ACTIVE_REFERENCE_BYTES

    def incomplete():
        raise HTTPException(503, detail={"code": "inventory_integrity_active_commitments_incomplete"})

    for collection, field, active in (
            ("mezan_inventory_reservations_v2", "order_number", {"status": "active"}),
            ("mezan_component_consumption_units_v1", "order_id", {"state": "reserved"})):
        cursor = reads[collection].find({"user_id": owner, **active}, {"_id": 0, field: 1})
        cursor = cursor.limit(ACTIVE_COMMITMENT_LIMIT + 1).batch_size(PAGE_SIZE)
        try:
            async for row in cursor:
                count += 1
                remaining -= len(BSON.encode(row))
                number = row.get(field)
                if (count > ACTIVE_COMMITMENT_LIMIT or remaining < 0
                        or not isinstance(number, str) or not identity(number)):
                    incomplete()
                numbers.add(number)
        finally:
            await cursor.close()
    numbers = sorted(numbers)
    # Small exact membership queries avoid a wide orphan-detection read. Both
    # sides retain the tenant predicate; a foreign order cannot resolve a hold.
    for offset in range(0, len(numbers), PAGE_SIZE):
        batch = numbers[offset:offset + PAGE_SIZE]
        rows = await reads["unified_orders"].find({"user_id": owner, "order_number": {"$in": batch}},
            {"_id": 0, "order_number": 1}).limit(len(batch) + 1).to_list(len(batch) + 1)
        remaining -= sum(len(BSON.encode(row)) for row in rows)
        if remaining < 0 or len(rows) != len(batch) or {row.get("order_number") for row in rows} != set(batch):
            incomplete()
    return numbers


async def _read_integrity(db, owner, *, order_number=None, cursor=None, clock=None):
    if order_number is not None and not identity(order_number):
        raise HTTPException(422, detail={"code": "inventory_integrity_order_invalid"})
    before = _cursor(cursor)
    observed = clock or datetime.now(timezone.utc)
    query = {"user_id": owner}
    if order_number:
        query["order_number"] = order_number
    else:
        query["$or"] = [
            {"order_date": {"$gte": (observed - timedelta(hours=48)).isoformat()}},
            {"order_status_slug": {"$nin": TERMINAL}},
            {"inventory_order_intake.state": {"$in": ["pending", "queued", "retry", "failed", "processing", "error"]}},
        ]
    if before:
        # Missing/null dates sort after string dates. Keep them reachable and
        # preserve their order-number tie break on subsequent pages.
        query["$and"] = [{"order_date": None, "order_number": {"$lt": before[1]}} if before[0] is None else
            {"$or": [{"order_date": {"$lt": before[0]}},
                {"order_date": before[0], "order_number": {"$lt": before[1]}}, {"order_date": None}]}]
    order_columns = {"order_number": 1, "order_date": 1, "order_status_slug": 1,
                     "g47_salla_snapshot.revision": 1, "g47_salla_snapshot.cancelled": 1,
                     "g47_salla_snapshot.source_updated_at": 1, "inventory_order_intake": 1}
    async with await db.client.start_session() as session:
        async with session.start_transaction(read_concern=ReadConcern("snapshot")):
            reads = _ReadSnapshot(db, session)
            if not order_number:
                active_numbers = await _active_order_numbers(reads, owner)
                if active_numbers:
                    query["$or"].append({"order_number": {"$in": active_numbers}})
            stock = await _projection(reads, owner)
            owners = await reads["mz2_atomic_owners"].find({"_id": owner}, {"revision": 1}).limit(2).to_list(2)
            revision = owners[0].get("revision") if len(owners) == 1 and type(owners[0].get("revision")) is int else None
            from inventory_salla_observer import document_id, RUNS, MAPPINGS, CONTROL
            observer = await reads[RUNS].find({"_id": document_id(owner), "user_id": owner, "kind": CONTROL}, {"last_report": 1}).limit(2).to_list(2)
            mapping = await reads[MAPPINGS].find({"user_id": owner}, {"revision": 1}).limit(2).to_list(2)
            mapping_revision = mapping[0].get("revision") if len(mapping) == 1 and type(mapping[0].get("revision")) is int else None
            orders = await reads["unified_orders"].find(query, order_columns).sort([("order_date", -1), ("order_number", -1)]).limit(PAGE_SIZE + 1).to_list(PAGE_SIZE + 1)
            orders_complete = len(orders) <= PAGE_SIZE
            orders = orders[:PAGE_SIZE]
            numbers = [row["order_number"] for row in orders if identity(row.get("order_number"))]
            decisions = await reads[FULFILLMENT_DECISIONS].find({"user_id": owner, "order_number": {"$in": numbers}}, {"order_number": 1, "inventory_source_fence": 1, "inventory_commitment_summary": 1}).limit(PAGE_SIZE * 2 + 1).to_list(PAGE_SIZE * 2 + 1)
            hold_fields = {key: 1 for key in ("id", "order_number", "line_key", "status", "quantity", "requested_quantity",
                "reserved_quantity", "issued_quantity", "source_revision", "created_at", "updated_at", "consumed_at",
                "released_at", "release_reason", "allocations", "issued_allocations", "product_id", "mezan_product_id")}
            holds = await reads["mezan_inventory_reservations_v2"].find({"user_id": owner, "order_number": {"$in": numbers}}, hold_fields).limit(ALLOCATION_LIMIT + 1).to_list(ALLOCATION_LIMIT + 1)
            unit_fields = {key: 1 for key in ("id", "order_id", "order_line_id", "state", "created_at", "consumed_at", "released_at", "allocations")}
            units = await reads["mezan_component_consumption_units_v1"].find({"user_id": owner, "order_id": {"$in": numbers}}, unit_fields).limit(ALLOCATION_LIMIT + 1).to_list(ALLOCATION_LIMIT + 1)
            event_query = {"user_id": owner}
            if order_number:
                event_query["$or"] = [{"order_number": order_number}, {"order_id": order_number}]
            event_fields = {key: 1 for key in ("id", "event_type", "occurred_at", "order_number", "order_id", "reservation_id", "line_key", "order_line_id", "order_item_id", "location_id", "warehouse_id", "quantity", "source_revision", "quantity_before", "quantity_after", "physical_quantity_delta", "allocations")}
            events = await reads["warehouse_location_events"].find(event_query, event_fields).sort([("occurred_at", -1), ("_id", -1)]).limit(HISTORY_LIMIT + 1).to_list(HISTORY_LIMIT + 1)
            complete = len(holds) <= ALLOCATION_LIMIT and len(units) <= ALLOCATION_LIMIT and len(events) <= HISTORY_LIMIT and len(decisions) <= PAGE_SIZE * 2
            return await prepare_in_thread(project_integrity, stock=stock, orders=orders, decisions=decisions,
                reservations=holds[:ALLOCATION_LIMIT], units=units[:ALLOCATION_LIMIT], events=events[:HISTORY_LIMIT],
                revision=revision, observed_at=observed, orders_complete=orders_complete,
                history_complete=complete, next_cursor=_next_cursor(orders[-1]) if not orders_complete and orders else None,
                observer_report=observer[0].get("last_report") if len(observer) == 1 else None,
                mapping_revision=mapping_revision)
