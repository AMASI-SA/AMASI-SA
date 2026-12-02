"""Read-only store-courier backlog. One eligibility predicate for badge and list."""
from __future__ import annotations

import asyncio
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from math import ceil
import heapq

from pymongo.errors import ExecutionTimeout
from assembly_status_policy import canonical_status
from mobile_carrier_handoff import (
    BATCH_SIZE, MAX_CANDIDATES, MAX_HISTORY_ROWS, MAX_TIME_MS,
    READ_TIMEOUT_SECONDS, CREATION_INDEX, PROOF_PROJECTION,
    HISTORY_PROJECTION, HISTORY, _metadata_batches, _read, execution_time,
    source_identity, raw_order, order_created_at, _creation_range, LIST_PROJECTION, fail, now, session_scope,
)
from store_courier_domain import (
    current_carrier, is_salla_store_courier, store_courier_assignment_blocker, WORKFLOWS,
)
from store_delivery_handover_routes import ORDERS, ASSIGNMENTS

PAGE_SIZE = 10
START = datetime(2026, 11, 1, tzinfo=timezone(timedelta(hours=3))).astimezone(timezone.utc)
# The badge and page scan use only creation, identity, current status and
# carrier metadata. Native transition history is loaded for visible rows only.
from operational_completed_capture import _RAW_SHIPPING_KEYS
PROJECTION = {**LIST_PROJECTION, "shipping_company_code": 1, "store_delivery_status": 1,
    **{"raw_by_source.salla_direct." + key: 1 for key in _RAW_SHIPPING_KEYS}}
DETAIL_PROJECTION = {**PROOF_PROJECTION, "store_delivery_status": 1}
WORKFLOW_FIELDS = {"_id": 0, "order_number": 1, "store_delivery_assignment_id": 1,
    "store_courier_assignee_id": 1, "store_courier_driver_profile_id": 1,
    "store_courier_assignment_state": 1, "store_courier_picked_up_at": 1,
    "store_courier_delivered_at": 1, "carrier_handoff_employee_id": 1}
ACTIVE_FIELDS = {"_id": 0, "order_number": 1, "order_id": 1}


def candidate_query(owner, end):
    # A fixed creation cutoff, not execution time. Widen the indexed helper
    # by two dates for offset representations; enforce the exact native instant.
    prefix = "raw_by_source.salla_direct."
    indexed_date = {"$or": [
        {"order_date": {"$gte": (START - timedelta(days=2)).date().isoformat(),
                        "$lte": (end + timedelta(days=2)).date().isoformat()}},
        {"order_date": {"$in": [None, ""]}},
    ]}
    return {"user_id": owner, "store_delivery_assignment_id": {"$in": [None, ""]},
        "$and": [indexed_date, _creation_range(START, end),
            {"$or": [{prefix + field: {"$in": ["completed", "تم التنفيذ"]}} for field in (
            "status", "status.slug", "status.name", "status.customized.slug",
            "status.customized.name", "status_slug")]}]}

def eligible(source, workflow, active_ids, active_numbers, owner):
    if not source_identity(source, owner) or canonical_status(source) != "completed":
        return False
    if store_courier_assignment_blocker(source) is not None:
        return False
    if source.get("store_delivery_assignment_id") or source.get("store_delivery_status") in {
        "assigned", "out_for_delivery", "delivered", "delivering",
    }:
        return False
    if any(workflow.get(key) for key in (
        "store_delivery_assignment_id", "store_courier_assignee_id", "store_courier_driver_profile_id",
        "store_courier_picked_up_at", "store_courier_delivered_at", "carrier_handoff_employee_id",
    )) or workflow.get("store_courier_assignment_state") in {"assigned_waiting_pickup", "delivering", "delivered"}:
        return False
    return str(raw_order(source)["id"]) not in active_ids and source["order_number"] not in active_numbers


def creation_in_window(source, end):
    try:
        created = order_created_at(source)
    except (ValueError, TypeError, AttributeError):
        return None
    return created if START <= created <= end else None


def build_item(source, end):
    created = creation_in_window(source, end)
    if created is None:
        return None
    name, code = current_carrier(source)
    if not name or not is_salla_store_courier(name, code):
        return None
    return {"order_number": source["order_number"], "courier_name": name,
            "created_at": created.isoformat(), "executed_at": None}

async def waiting_page(db, owner, actor, *, page=1, query="", count_only=False):
    if not owner or not actor:
        fail("store_courier_waiting_scope_required", "تعذر التحقق من حساب المتجر.", 403)
    query = query.strip().lstrip("#")
    if query and (not query.isascii() or not query.isdigit()):
        fail("store_courier_waiting_query_invalid", "أدخل رقم الطلب فقط.", 422)
    if count_only and (page != 1 or query):
        fail("store_courier_waiting_count_invalid", "طلب العدد غير صالح.", 422)
    end, seen, total, waiting, selected = now(), set(), 0, 0, []
    try:
        async with asyncio.timeout(READ_TIMEOUT_SECONDS):
            cursor = (db[ORDERS].find(candidate_query(owner, end), PROJECTION)
                .hint(CREATION_INDEX).sort([("order_date", -1)]).max_time_ms(MAX_TIME_MS)
                .batch_size(BATCH_SIZE).limit(MAX_CANDIDATES + 1))
            async for batch in _metadata_batches(cursor):
                numbers = [row.get("order_number") for row in batch]
                if any(not isinstance(n, str) or not n for n in numbers) or len(set(numbers)) != len(numbers) or seen.intersection(numbers):
                    fail("store_courier_waiting_ambiguous", "تعذر التحقق من هوية الطلبات.", 503)
                seen.update(numbers)
                if len(seen) > MAX_CANDIDATES:
                    fail("store_courier_waiting_budget", "تعذر إكمال العدد الآن؛ أعد المحاولة.", 503)
                # Only completed local-courier rows in the creation window need joins.
                candidates = [s for s in batch if source_identity(s, owner)
                    and canonical_status(s) == "completed" and store_courier_assignment_blocker(s) is None
                    and creation_in_window(s, end) is not None]
                if not candidates:
                    continue
                numbers = [s["order_number"] for s in candidates]
                ids = [str(raw_order(s)["id"]) for s in candidates]
                workflows = await _read(db[WORKFLOWS], {"user_id": owner, "order_number": {"$in": numbers}},
                                        WORKFLOW_FIELDS, limit=BATCH_SIZE + 1)
                by_number = {w["order_number"]: w for w in workflows}
                if len(workflows) != len(by_number):
                    fail("store_courier_waiting_ambiguous", "تعذر التحقق من عهدة الطلبات.", 503)
                assignments = await _read(db[ASSIGNMENTS], {"user_id": owner, "active": True,
                    "$or": [{"order_id": {"$in": ids}}, {"order_number": {"$in": numbers}}]},
                    ACTIVE_FIELDS, limit=BATCH_SIZE * 2 + 1)
                if len(assignments) > BATCH_SIZE * 2:
                    fail("store_courier_waiting_ambiguous", "تعذر التحقق من الإسناد الحالي.", 503)
                active_ids = {str(a.get("order_id") or "") for a in assignments}
                active_numbers = {str(a.get("order_number") or "") for a in assignments}
                eligible_rows = [s for s in candidates if eligible(s, by_number.get(s["order_number"], {}),
                                 active_ids, active_numbers, owner)]
                if not eligible_rows:
                    continue
                for source in eligible_rows:
                    # Unknown execution time never excludes an eligible order.
                    item = build_item(source, end)
                    if item is None:
                        continue
                    waiting += 1
                    if query and item["order_number"] != query:
                        continue
                    total += 1
                    if count_only:
                        continue
                    entry = (datetime.fromisoformat(item["created_at"]), item["order_number"], item)
                    if len(selected) < page * PAGE_SIZE:
                        heapq.heappush(selected, entry)
                    elif entry[:2] > selected[0][:2]:
                        heapq.heapreplace(selected, entry)
            pages = ceil(total / PAGE_SIZE)
            if page > max(1, pages):
                fail("store_courier_waiting_page_changed", "تغيرت القائمة؛ أعد التحميل من الصفحة الأولى.")
            items = [r[2] for r in sorted(selected, reverse=True)][(page-1)*PAGE_SIZE:page*PAGE_SIZE]
            # Recheck the displayed rows after the scan; avoid showing a row
            # assigned or changed while the list was being read.
            if items:
                numbers = [item["order_number"] for item in items]
                latest = await _read(db[ORDERS], {"user_id": owner, "order_number": {"$in": numbers}}, DETAIL_PROJECTION, limit=PAGE_SIZE + 1)
                ids = [str(raw_order(s).get("id") or "") for s in latest]
                wf = await _read(db[WORKFLOWS], {"user_id": owner, "order_number": {"$in": numbers}}, WORKFLOW_FIELDS, limit=PAGE_SIZE + 1)
                active = await _read(db[ASSIGNMENTS], {"user_id": owner, "active": True,
                    "$or": [{"order_id": {"$in": ids}}, {"order_number": {"$in": numbers}}]}, ACTIVE_FIELDS, limit=PAGE_SIZE*2+1)
                wf_map = {w["order_number"]: w for w in wf}
                latest_map = {s["order_number"]: s for s in latest}
                if len(latest_map) != len(items) or len(latest) != len(items) or len(wf_map) != len(wf):
                    fail("store_courier_waiting_page_changed", "تغيرت القائمة؛ حدّث الصفحة.")
                for item in items:
                    s = latest_map.get(item["order_number"])
                    if not s or not eligible(s, wf_map.get(item["order_number"], {}),
                        {str(a.get("order_id") or "") for a in active},
                        {str(a.get("order_number") or "") for a in active}, owner) or build_item(s, end) != item:
                        fail("store_courier_waiting_page_changed", "تغيرت القائمة؛ حدّث الصفحة.")
                # Date of execution is display-only, with no history scan for
                # the badge and no history read for rows outside this page.
                histories = await _read(db[HISTORY], {"user_id": owner,
                    "order_number": {"$in": numbers}, "native_status_transition": {"$exists": True}},
                    HISTORY_PROJECTION, limit=MAX_HISTORY_ROWS + 1)
                if len(histories) <= MAX_HISTORY_ROWS:
                    events = defaultdict(list)
                    for event in histories:
                        events[event["order_number"]].append(event)
                    for item in items:
                        executed = execution_time(latest_map[item["order_number"]],
                            events[item["order_number"]], end)
                        item["executed_at"] = executed.isoformat() if executed else None
    except (TimeoutError, ExecutionTimeout):
        fail("store_courier_waiting_timeout", "تعذر إكمال قراءة الطلبات الآن؛ أعد المحاولة.", 503)
    return {"schema": 1, "actor_id": actor, "session_scope": session_scope(owner, actor),
        "basis": "created_at", "from": START.isoformat(), "to": end.isoformat(),
        "page": page, "page_size": PAGE_SIZE, "total": total, "total_pages": pages,
        "waiting_count": waiting,
        "query": query, "count_only": count_only, "items": items}
