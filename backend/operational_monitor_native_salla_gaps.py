"""Read-only native Salla order-list discovery for orders absent from Mezan.

Unlike local signed inbox/source verification, an authentic Salla /orders list
can surface orders that NEVER reached unified_orders or a posting queue.
This code does not classify payment eligibility, post a journal, update order
status, or run during an accounting report. It is independent, OFF by default,
and intentionally NOT attached to the saved monitor worker until source
versions and local probes have passed production-safe acceptance.

One page is only a PARTIAL observation: even reading all current pages is not
a frozen Salla listing or proof that every eligible financial event was posted.
"""
from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo
import os

FLAG = "MEZAN_MONITOR_NATIVE_SALLA_ORDER_SCAN_ENABLED"
PAGE_SIZE = 50
MAX_PAGES_PER_CALL = 2
MAX_SOURCE_ROWS = PAGE_SIZE * MAX_PAGES_PER_CALL
MAX_LOCAL_ROWS = 2 * MAX_SOURCE_ROWS + 1
CANONICAL = "raw_by_source.salla_direct"
LOCAL_FIELDS = {
    "_id": 1, "user_id": 1, "order_number": 1,
    CANONICAL + ".id": 1, CANONICAL + ".reference_id": 1,
    CANONICAL + ".order_number": 1,
    "g47_salla_snapshot.requires_authoritative_refresh": 1,
}


def _id(value):
    if type(value) not in (str, int):
        return None
    key = str(value).strip()
    return key if key and len(key) <= 64 and key.isascii() and key.isdecimal() else None


def _variants(ids):
    out = set(ids)
    for key in ids:
        if len(key) <= 18 and int(key) < 2**63:
            out.add(int(key))
    return list(out)


def _time(value):
    if isinstance(value, dict):
        raw, zone = value.get("date"), value.get("timezone")
        if not isinstance(raw, str) or not isinstance(zone, str):
            return None
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if parsed.utcoffset() is None:
                parsed = parsed.replace(tzinfo=ZoneInfo(zone))
        except (ValueError, TypeError, OverflowError, KeyError):
            return None
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except (ValueError, TypeError, OverflowError):
            return None
    else:
        return None
    return parsed.astimezone(timezone.utc) if parsed.utcoffset() is not None else None


def _source_order(row):
    if not isinstance(row, dict):
        raise ValueError("native Salla order row invalid")
    identity = _id(row.get("id"))
    number = _id(row.get("reference_id") or row.get("order_number"))
    if not identity or not number or (
        row.get("reference_id") is not None and row.get("order_number") is not None
        and _id(row["reference_id"]) != _id(row["order_number"])
    ):
        raise ValueError("native Salla order identity incomplete")
    created = _time(row.get("created_at") or row.get("date") or row.get("order_date"))
    return {"order_id": identity, "order_number": number, "created": created}


def validated_list_page(payload, *, page, expected_total=None, expected_pages=None):
    """Salla API pagination must be consistent within each bounded call."""
    if not isinstance(payload, dict) or payload.get("success") is False:
        raise ValueError("native Salla order list invalid")
    rows, pagination = payload.get("data"), payload.get("pagination")
    if not isinstance(rows, list) or len(rows) > PAGE_SIZE or not isinstance(pagination, dict):
        raise ValueError("native Salla pagination missing")
    total, pages, current = (pagination.get(k) for k in
                             ("total", "totalPages", "currentPage"))
    if (any(type(v) is not int for v in (total, pages, current))
        or total < 0 or pages < 1 or current != page
        or (expected_total is not None and total != expected_total)
        or (expected_pages is not None and pages != expected_pages)
        or page > pages or (page < pages and not rows)):
        raise ValueError("native Salla pagination changed")
    required_pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    required_rows = max(0, min(PAGE_SIZE, total - PAGE_SIZE * (page - 1)))
    if pages != required_pages or len(rows) != required_rows:
        raise ValueError("native Salla pagination row count incomplete")
    # Pagination can change between worker runs. Results remain partial even
    # when totalPages is small and each page appears internally coherent.
    return rows, {"total": total, "pages": pages}


def classify_native_salla_gaps(source_orders, local_orders, *, owner_id, started_at):
    """Compare original Salla membership with locally saved source IDs.

    No arrival here proves payment. Absence from a consistent local lookup is
    a SOURCE GAP requiring review, not proof that a monetary entry was due.
    """
    opening = _time(started_at)
    if opening is None or not isinstance(owner_id, str) or not owner_id:
        raise ValueError("native Salla monitoring opening/owner invalid")
    if (not isinstance(source_orders, (tuple, list)) or len(source_orders) > MAX_SOURCE_ROWS
            or not isinstance(local_orders, (tuple, list))
            or len(local_orders) > MAX_LOCAL_ROWS):
        raise ValueError("native Salla monitor source scope exceeded")

    indexed_id, indexed_number = {}, {}
    for local in local_orders:
        if not isinstance(local, dict) or local.get("user_id") != owner_id:
            raise ValueError("local order owner not verified")
        raw = (local.get("raw_by_source") or {}).get("salla_direct")
        oid = _id(raw.get("id")) if isinstance(raw, dict) else None
        number = _id(local.get("order_number"))
        if oid:
            indexed_id.setdefault(oid, []).append(local)
        if number:
            indexed_number.setdefault(number, []).append(local)

    findings, seen_ids, seen_numbers = [], set(), set()
    for source in source_orders:
        native = _source_order(source)
        oid, num, created = native["order_id"], native["order_number"], native["created"]
        if oid in seen_ids or num in seen_numbers:
            raise ValueError("native Salla source identities duplicated")
        seen_ids.add(oid)
        seen_numbers.add(num)
        if created is not None and created < opening:
            continue  # opening and historic returns are monitored separately
        base = {
            "source_id": "salla-source:" + oid,
            "reference": num,
            "source_type": "native_salla_order_list",
            "currency": None,  # list membership is not a money/currency proof
        }
        if created is None:
            findings.append({
                **base, "status": "source_unavailable",
                "reason_code": "salla_order_created_at_unverified",
                "reason_label": "طلب في سلة يحتاج تاريخ إنشاء موثق قبل تحديد نطاق المراقبة",
            })
            continue
        by_id, by_number = indexed_id.get(oid, []), indexed_number.get(num, [])
        if not by_id and not by_number:
            findings.append({
                **base, "status": "needs_review",
                "reason_code": "salla_order_absent_from_mezan_source",
                "reason_label": "الطلب موجود في سلة ولم يظهر في مصدر الطلبات المحفوظ بميزان؛ راجع مزامنته وقيده",
            })
            continue
        matched = by_id[0] if len(by_id) == 1 else {}
        raw = ((matched.get("raw_by_source") or {}).get("salla_direct") or {})
        if (len(by_id) != 1 or len(by_number) != 1 or by_id[0] is not by_number[0]
                or (matched.get("g47_salla_snapshot") or {}).get("requires_authoritative_refresh")
                or not isinstance(raw, dict)
                or _id(raw.get("reference_id") or raw.get("order_number")) != num):
            findings.append({
                **base, "status": "needs_review",
                "reason_code": "salla_order_local_identity_or_freshness_conflict",
                "reason_label": "هوية الطلب أو حداثة مصدره في ميزان تحتاج مراجعة",
            })
            continue
        # This proves only SOURCE membership; recorded sales/fees/payments
        # require a distinct exact source-to-committed financial effect match.
    return {
        "category": "orders", "coverage": "partial", "count": None,
        "observed_count": len(findings), "findings": findings,
        "source_reads_performed": True, "financial_posting_performed": False,
        "provenance": "native_salla_order_membership_vs_saved_mezan_orders_only",
        "financial_effects_checked": False,
    }


async def compare_native_order_batch(db, owner_id, bound_owner_id, *,
                                     read_page, start_page=1,
                                     expected_total=None, expected_pages=None,
                                     opening_at=None):
    """Read at most two authentic pages and one owner-scoped local lookup.

    read_page is a trusted owner-authenticated function taking
    (owner_id, page, per_page). It MUST perform only a Salla GET. No worker
    or web route invokes this when the separate opt-in is off.
    """
    if (os.environ.get(FLAG) != "1"
            or not isinstance(owner_id, str) or not owner_id.strip()
            or bound_owner_id != owner_id):
        return {"enabled": False, "source_reads_performed": False,
                "financial_posting_performed": False, "categories": []}
    if (type(start_page) is not int or start_page < 1
            or (expected_total is None) != (expected_pages is None)
            or expected_total is not None and (
                type(expected_total) is not int or expected_total < 0
                or type(expected_pages) is not int or expected_pages < 1
                or start_page > expected_pages)):
        raise ValueError("native Salla cursor invalid")
    if opening_at is None or _time(opening_at) is None:
        raise ValueError("native Salla verified opening required")
    if not callable(read_page):
        raise ValueError("native Salla owner reader unavailable")
    all_rows, seen_ids, seen_numbers, total, pages, next_page = [], set(), set(), expected_total, expected_pages, None
    for page in range(start_page, start_page + MAX_PAGES_PER_CALL):
        response = await read_page(owner_id, page, PAGE_SIZE)
        rows, meta = validated_list_page(
            response, page=page, expected_total=total, expected_pages=pages)
        total, pages = meta["total"], meta["pages"]
        for row in rows:
            source = _source_order(row)
            if source["order_id"] in seen_ids or source["order_number"] in seen_numbers:
                raise ValueError("native Salla order repeated across pages")
            seen_ids.add(source["order_id"]); seen_numbers.add(source["order_number"])
        all_rows.extend(rows)
        if page == pages:
            next_page = None
            break
        next_page = page + 1
    if len(all_rows) > MAX_SOURCE_ROWS or not all_rows and next_page is not None:
        raise ValueError("native Salla source batch invalid")

    ids = {str(row["id"]) for row in all_rows}
    numbers = {str(row.get("reference_id") or row.get("order_number")) for row in all_rows}
    local = []
    if ids:
        query = {"user_id": owner_id, "$or": [
            {CANONICAL + ".id": {"$in": _variants(ids)}},
            {"order_number": {"$in": _variants(numbers)}},
        ]}
        cursor = db["unified_orders"].find(query, LOCAL_FIELDS).limit(MAX_LOCAL_ROWS + 1)
        local = await cursor.to_list(MAX_LOCAL_ROWS + 1)
        if len(local) > MAX_LOCAL_ROWS:
            raise ValueError("local order identity lookup incomplete")
    result = classify_native_salla_gaps(all_rows, local, owner_id=owner_id,
                                        started_at=opening_at)
    return {**result, "enabled": True, "page_start": start_page,
            "page_last": start_page + min(MAX_PAGES_PER_CALL, pages-start_page+1)-1,
            "next_page": next_page,
            "list_total_observed": total, "source_full_inventory_verified": False}


async def collect_authenticated_native_salla_order_gaps(
        db, *, owner_id, bound_owner_id, authorize_owner, opening_at,
        start_page=1, expected_total=None, expected_pages=None):
    """Private, explicit opt-in owner-worker adapter to the EXISTING Salla GET.

    No HTTP route or background scheduler imports this adapter. Salla's token
    service may refresh OAuth credentials, but no Salla order, Mezan ledger,
    payment, local order, or journal entry is written by this monitor.
    authorize_owner is injected by the server's authenticated worker and must
    re-confirm the exact owner identity before AND after source acquisition.
    """
    if os.environ.get(FLAG) != "1":
        return {"enabled": False, "source_reads_performed": False,
                "financial_posting_performed": False, "categories": []}
    if (not isinstance(owner_id, str) or not owner_id
            or owner_id != bound_owner_id or not callable(authorize_owner)):
        raise ValueError("native Salla monitor owner authorization required")
    if await authorize_owner() != owner_id:
        raise ValueError("native Salla monitor owner authorization changed")

    # Reuse the *existing* uniquely selected merchant binding; a latest-token
    # guess or a foreign store row is not permission to inspect Salla orders.
    from salla_binding_authority import BINDING_FIELDS, select_merchant_binding
    from salla_integration.service import call_salla
    collection = db["salla_integrations"]
    owned = await collection.find(
        {"user_id": owner_id}, BINDING_FIELDS, max_time_ms=1500
    ).limit(2).to_list(2)
    if len(owned) != 1 or owned[0].get("status") != "connected":
        raise ValueError("native Salla monitor unique connected store required")
    original = owned[0]
    merchant = _id(original.get("store_id"))
    if not merchant:
        raise ValueError("native Salla monitor merchant identity invalid")
    candidates = await collection.find(
        {"store_id": {"$in": _variants({merchant})}},
        BINDING_FIELDS, max_time_ms=1500,
    ).limit(3).to_list(3)
    binding = await select_merchant_binding(db, candidates, owner_id)
    if not binding or binding.get("_id") != original.get("_id"):
        raise ValueError("native Salla monitor store binding ambiguous")

    async def read_page(owner, page, per_page):
        if owner != owner_id:
            raise ValueError("native Salla monitor owner changed")
        return await call_salla(
            db, owner, "GET", "/orders",
            params={"page": page, "per_page": per_page},
        )

    value = await compare_native_order_batch(
        db, owner_id, bound_owner_id, read_page=read_page,
        start_page=start_page, expected_total=expected_total,
        expected_pages=expected_pages, opening_at=opening_at,
    )
    if await authorize_owner() != owner_id:
        raise ValueError("native Salla monitor owner changed after source read")
    latest = await collection.find(
        {"user_id": owner_id}, BINDING_FIELDS, max_time_ms=1500
    ).limit(2).to_list(2)
    if (len(latest) != 1 or latest[0].get("_id") != original.get("_id")
            or _id(latest[0].get("store_id")) != merchant
            or latest[0].get("status") != "connected"):
        raise ValueError("native Salla monitor store changed after source read")
    return {**value, "merchant_binding_verified": True}
