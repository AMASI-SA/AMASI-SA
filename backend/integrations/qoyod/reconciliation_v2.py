"""Reconciliation v2 — Salla orders (unified_orders) ↔ local
`qoyod_invoices`.

User directive (2026-07-09): the reconciliation page is the SINGLE
source of truth for Mezan/قيود parity. The comparison is between:

    (A) Salla-side orders from `unified_orders` under the JWT tenant
        — same source as /orders — filtered by:
          • order_date >= 2026-07-01
          • order_status ∈ {completed / in_delivery / delivered}
    (B) Local `qoyod_invoices` — kept fresh by `qoyod_invoices_sync`
        and by the Plan-B write-through hook.

`integration_inbox`, `manual_qoyod_invoice_id`, `qoyod_invoice_id`
are used ONLY as helper signals for the "Repair Marker" hint —
NEVER as the authoritative marker.

Five reconciliation outcomes (per user directive):
    • matched              — مطابق
    • needs_plan_b_send    — يحتاج إرسال Plan B
    • qoyod_only           — موجود في قيود فقط
    • needs_repair_marker  — يحتاج Repair Marker
    • amount_mismatch      — فرق مبلغ

READ-ONLY. No writes to قيود. No writes to `qoyod_invoices` here
(the sync module owns that). No writes to unified_orders.
"""
from __future__ import annotations

import asyncio

from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from integrations.qoyod.payment_methods import is_cod_family
from typing import Any, Optional

from integrations.qoyod.eligible_orders import (
    QOYOD_SYNC_START_DATE, _parse_iso_date,
)
from integrations.qoyod.unsent_orders import _is_real
from integrations.qoyod.header_summary import cache_report_summary
from integrations.qoyod.candidate_orders import (
    build_candidate_audit,
    load_qoyod_reference_evidence,
    reference_set_sha256,
    resolve_candidate_date_range,
)
from integrations.qoyod_manual.missing_diagnostics import (
    _status_key_from_unified, _unified_salla_date,
)

MATCHED             = "مطابق"
NEEDS_PLAN_B_SEND   = "يحتاج إرسال Plan B"
QOYOD_ONLY          = "موجود في قيود فقط"
NEEDS_REPAIR_MARKER = "يحتاج Repair Marker"
AMOUNT_MISMATCH     = "فرق مبلغ"

_ALL_STATUSES = (MATCHED, NEEDS_PLAN_B_SEND, QOYOD_ONLY,
                 NEEDS_REPAIR_MARKER, AMOUNT_MISMATCH)

_FLOOR_DATE: date = date.fromisoformat(QOYOD_SYNC_START_DATE)
_TOLERANCE = 0.01

# ── Match-key extractor (user directive 2026-07-09) ──────────────
# Salla order numbers are LONG numeric strings — typically 9 digits,
# always ≥ 8. This pattern is intentionally strict to avoid picking
# up random receipt/customer ids in `notes` / `description`.
import re
_ORDER_NUMBER_RE = re.compile(r"\b(\d{8,12})\b")


def _extract_match_key(inv: dict) -> tuple[Optional[str], str]:
    """Return (order_number, source) — the STRICT reconciliation key
    for this Qoyod invoice.

    User directive 2026-07-09 (final): `order_number` is the SOLE
    match-key between Salla, Mezan, and قيود. The primary path is
    ONLY these authoritative reference fields:

        1. `reference`          — Qoyod's canonical field
        2. `salla_order_number` — alias written by write-through
        3. `external_reference` — Qoyod alias
        4. `source_reference`   — Qoyod alias

    `notes` and `description` are NEVER used as a matching source —
    they carry too much free-text noise. They are surfaced in the
    row-level `debug` bag purely for the operator to inspect why an
    orphan invoice failed to join a Salla order.

    Returns (None, "orphan") when no strict key can be resolved.
    """
    for field in ("reference", "salla_order_number",
                  "external_reference", "source_reference"):
        v = str(inv.get(field) or "").strip()
        if v and _ORDER_NUMBER_RE.fullmatch(v):
            return v, field
    # Last resort: reference itself, even if it doesn't match the
    # strict digit pattern (e.g. legacy invoices with alphanumeric
    # references — still countable, still deduped, but won't join
    # to a Salla order_number).
    ref = str(inv.get("reference") or "").strip()
    if ref:
        return ref, "reference_loose"
    son = str(inv.get("salla_order_number") or "").strip()
    if son:
        return son, "salla_order_number_loose"
    return None, "orphan"



async def _load_eligible_unified(db, *, user_id: str) -> dict[str, dict]:
    """Return `order_number → row` for every Salla order eligible
    for Plan-B (same rules as /orders + Plan-B pending)."""
    q = {
        "user_id": user_id,
        "order_date": {"$gte": _FLOOR_DATE.isoformat()},
    }
    projection = {
        "_id": 0, "order_number": 1, "order_id": 1,
        "order_status": 1, "order_status_slug": 1,
        "order_date": 1, "order_date_inferred": 1, "created_at": 1,
        "payment_method": 1, "total_amount": 1, "currency": 1,
        "customer_name": 1, "customer_mobile": 1,
    }
    out: dict[str, dict] = {}
    cursor = db.unified_orders.find(q, projection).sort("order_date", -1)
    async for u in cursor:
        on = str(u.get("order_number") or "").strip()
        if not on:
            continue
        if u.get("order_date_inferred"):
            continue
        d = _unified_salla_date(u)
        if d is None or d < _FLOOR_DATE:
            continue
        if _status_key_from_unified(u) is None:
            continue
        out.setdefault(on, u)
    return out


async def _load_local_qoyod_invoices(
    db, *, markers_user_id: str,
) -> dict[str, dict]:
    """Return `match_key → newest invoice row` using the strict
    fallback chain from `_extract_match_key`. Orphans (no
    resolvable order_number) get a synthetic key
    `__ORPHAN__:{qid}` so they still surface as `qoyod_only`
    with an explicit marker.
    """
    out: dict[str, dict] = {}
    cursor = db.qoyod_invoices.find(
        {"user_id": markers_user_id},
        {"_id": 0, "qoyod_invoice_id": 1, "invoice_number": 1,
         "reference": 1, "salla_order_number": 1,
         "customer_name": 1, "issue_date": 1,
         "total": 1, "paid_amount": 1, "remaining": 1,
         "status": 1, "source": 1, "last_sync_at": 1,
         "notes": 1, "description": 1},
    ).sort([("issue_date", -1), ("qoyod_invoice_id", -1)])
    async for inv in cursor:
        # DRY/PREVIEW markers are placeholders from non-writing runs, not
        # invoices that exist in Qoyod. They must never affect parity counts
        # or suppress a real Plan-B send.
        qoyod_invoice_id = inv.get("qoyod_invoice_id")
        if not qoyod_invoice_id or not _is_real(qoyod_invoice_id):
            continue
        key, source = _extract_match_key(inv)
        # Stash the resolved key + source on the row for the
        # reconciliation UI to show as a debug badge on qoyod_only
        # rows.
        inv["_match_key"] = key
        inv["_match_source"] = source
        if key is None:
            k = f"__ORPHAN__:{inv.get('qoyod_invoice_id')}"
            out[k] = inv
            continue
        if key in out:
            continue  # keep newest by issue_date sort
        out[key] = inv
    return out


def _normalize_marker_user_ids(marker_user_ids: list[str]) -> list[str]:
    """Return unique, non-empty inbox owner ids without changing order."""
    normalized_user_ids = list(dict.fromkeys(
        str(value).strip() for value in marker_user_ids
        if str(value).strip()
    ))
    return normalized_user_ids


def _marker_owner_query(normalized_user_ids: list[str]) -> str | dict:
    """Build the tenant-isolated owner part of the inbox query."""
    owner_query: str | dict = normalized_user_ids[0]
    if len(normalized_user_ids) > 1:
        owner_query = {"$in": normalized_user_ids}
    return owner_query


async def _load_inbox_marker_rows(
    db, *, marker_user_ids: list[str], order_numbers: list[str],
) -> dict[str, list[dict]]:
    """Bulk-load helper marker rows for exact Salla order numbers.

    Reconciliation can contain thousands of eligible orders.  Loading the
    inbox once keeps this helper signal O(1) database round-trips instead of
    issuing one query per matched invoice.  The query remains strictly scoped
    to the authenticated Qoyod/settings owner and current Salla orders owner.
    """
    normalized_user_ids = _normalize_marker_user_ids(marker_user_ids)
    normalized_order_numbers = list(dict.fromkeys(
        str(value).strip() for value in order_numbers
        if str(value).strip()
    ))
    if not normalized_user_ids or not normalized_order_numbers:
        return {}

    cursor = db.integration_inbox.find(
        {
            "user_id": _marker_owner_query(normalized_user_ids),
            "salla_order_number": {"$in": normalized_order_numbers},
            "$or": [
                {"manual_qoyod_invoice_id": {
                    "$exists": True, "$nin": [None, ""]}},
                {"manual_qoyod_payment_id": {
                    "$exists": True, "$nin": [None, ""]}},
                {"qoyod_invoice_id": {
                    "$exists": True, "$nin": [None, ""]}},
            ],
        },
        {"_id": 0, "salla_order_number": 1,
         "manual_qoyod_invoice_id": 1,
         "manual_qoyod_payment_id": 1, "qoyod_invoice_id": 1},
    )

    rows_by_order: dict[str, list[dict]] = {}
    allowed_order_numbers = set(normalized_order_numbers)
    async for row in cursor:
        order_number = str(row.get("salla_order_number") or "").strip()
        if order_number not in allowed_order_numbers:
            continue
        rows_by_order.setdefault(order_number, []).append(row)
    return rows_by_order


def _resolve_inbox_marker_rows(
    rows: list[dict], *, expected_invoice_id: Any = None,
) -> tuple[bool, Optional[str], Optional[str]]:
    """Resolve one order's preloaded rows using exact invoice-id semantics."""
    inv_marker: Optional[str] = None
    pay_marker: Optional[str] = None
    expected_id = (
        str(expected_invoice_id).strip()
        if expected_invoice_id not in (None, "") else None
    )
    for r in rows:
        row_invoice_ids = [
            str(value)
            for value in (
                r.get("manual_qoyod_invoice_id"),
                r.get("qoyod_invoice_id"),
            )
            if value and _is_real(value)
        ]
        row_invoice_id: Optional[str] = None
        if expected_id is not None and expected_id in row_invoice_ids:
            row_invoice_id = expected_id
        elif expected_id is None and row_invoice_ids:
            row_invoice_id = row_invoice_ids[0]
        # A stale marker for another Qoyod invoice must not satisfy the
        # reconciliation row merely because it shares an order number.
        if row_invoice_id is None:
            continue
        inv_marker = row_invoice_id
        pid = r.get("manual_qoyod_payment_id")
        if pay_marker is None and pid and _is_real(pid):
            pay_marker = str(pid)
        if inv_marker and (pay_marker or expected_id is not None):
            break
    return (inv_marker is not None), inv_marker, pay_marker


async def _has_marker_in_inbox(
    db, *, marker_user_ids: list[str], order_number: str,
    expected_invoice_id: Any = None,
) -> tuple[bool, Optional[str], Optional[str]]:
    """Helper signal ONLY. Is there ANY real marker for this order?

    Kept as a single-order compatibility helper for focused diagnostics and
    tests.  The reconciliation report itself uses `_load_inbox_marker_rows`
    once for all matched orders.
    """
    order_number = str(order_number or "").strip()
    rows_by_order = await _load_inbox_marker_rows(
        db,
        marker_user_ids=marker_user_ids,
        order_numbers=[order_number],
    )
    return _resolve_inbox_marker_rows(
        rows_by_order.get(order_number, []),
        expected_invoice_id=expected_invoice_id,
    )


def _decimal_money(value):
    if isinstance(value, dict):
        value = value.get("amount")
    if value in (None, "") or isinstance(value, bool):
        return None
    try:
        value = Decimal(str(value))
        return value if value.is_finite() else None
    except (InvalidOperation, TypeError, ValueError):
        return None


def _fmt(v):
    value = _decimal_money(v)
    try:
        return float(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)) if value is not None else None
    except (InvalidOperation, OverflowError):
        return None


def _currency(value):
    if isinstance(value, dict):
        value = value.get("code") or value.get("currency") or value.get("value")
    return str(value or "").strip().upper()


def _verified_fx_total(node, *, reference, currency, original_total):
    """Only historical, exact-reference Salla FX with the same native total."""
    if not isinstance(node, dict):
        return None
    ref = node.get("reference_id") or node.get("order_number") or node.get("reference")
    if str(ref or "") != reference:
        return None
    exchange = node.get("exchange_rate")
    amounts = node.get("amounts")
    if not isinstance(exchange, dict) or not isinstance(amounts, dict):
        return None
    native = amounts.get("total")
    source_total = _decimal_money(native)
    if source_total is None or source_total != _decimal_money(original_total) or source_total <= 0:
        return None
    declared = _currency(native.get("currency")) if isinstance(native, dict) else ""
    if any(value and value != currency for value in (declared, _currency(node.get("currency")))):
        return None
    rate = _decimal_money(exchange.get("rate"))
    if rate is None or rate <= 0 or _currency(exchange.get("base_currency")) != "SAR" or _currency(exchange.get("exchange_currency")) != currency:
        return None
    try:
        return (source_total * rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except InvalidOperation:
        return None


async def _saved_foreign_totals(db, *, orders, invoice_references, orders_user_id):
    """Read only narrow historical Salla FX facts for existing non-COD invoices."""
    foreign = {ref: row for ref, row in orders.items()
               if ref in invoice_references
               and _currency(row.get("currency")) in {"KWD", "AED", "BHD", "OMR", "QAR"}
               and not any(is_cod_family(row.get(key)) for key in ("payment_method", "payment_method_native"))}
    if not foreign:
        return {}
    from integrations.qoyod_manual.send import _iter_order_payload_nodes
    prefixes = ("raw_payload", "adapted_payload")
    paths = ("", ".data", ".order", ".data.order", ".data.data", ".payload", ".payload.data")
    fields = ("reference_id", "order_number", "reference", "currency", "amounts.total", "exchange_rate")
    projection = {"_id": 0, "salla_order_number": 1}
    projection.update({prefix + path + "." + field: 1
                       for prefix in prefixes for path in paths for field in fields})
    direct_projection = {"_id": 0, "order_number": 1}
    direct_projection.update({"raw_by_source.salla_direct" + path + "." + field: 1
                              for path in paths for field in fields})
    values = {}

    def collect(ref, payload):
        order = foreign.get(ref)
        if order is None:
            return
        for node in _iter_order_payload_nodes(payload):
            total = _verified_fx_total(node, reference=ref,
                currency=_currency(order.get("currency")),
                original_total=order.get("total_amount"))
            if total is not None:
                values.setdefault(ref, set()).add(total)

    refs = list(foreign)
    for offset in range(0, len(refs), 100):
        batch = refs[offset:offset + 100]
        # Accounting facts must belong to the exact Orders V2 owner,
        # never a legacy marker owner, even when the reference matches.
        cursor = db.integration_inbox.find(
            {"user_id": str(orders_user_id),
             "salla_order_number": {"$in": batch}}, projection)
        if hasattr(cursor, "batch_size"):
            cursor = cursor.batch_size(100)
        async for event in cursor:
            ref = str(event.get("salla_order_number") or "")
            for prefix in prefixes:
                collect(ref, event.get(prefix))
        cursor = db.unified_orders.find(
            {"user_id": str(orders_user_id), "order_number": {"$in": batch},
             "raw_by_source.salla_direct": {"$exists": True}}, direct_projection)
        if hasattr(cursor, "batch_size"):
            cursor = cursor.batch_size(100)
        async for row in cursor:
            collect(str(row.get("order_number") or ""),
                    (row.get("raw_by_source") or {}).get("salla_direct"))
        await asyncio.sleep(0)
    # Conflicting historical conversions are unresolved, never a match.
    return {ref: float(next(iter(totals))) for ref, totals in values.items() if len(totals) == 1}



def _invoice_row_in_range(inv: dict, *, start: date, end: date) -> bool:
    issue_date = _parse_iso_date(inv.get("issue_date"))
    return issue_date is not None and start <= issue_date <= end


async def run_reconciliation_v2(
    db, *,
    orders_user_id: str,
    markers_user_id: Optional[str] = None,
    from_date: Any = None,
    to_date: Any = None,
    days: int = 90,
    now: Optional[datetime] = None,
    full_scan: bool = False,
    publish_summary: bool = True,
) -> dict:
    """The reconciliation report itself. Read-only."""
    if markers_user_id is None:
        markers_user_id = orders_user_id
    marker_user_ids = list(dict.fromkeys(
        value for value in (
            str(markers_user_id or "").strip(),
            str(orders_user_id or "").strip(),
        ) if value
    ))

    date_range = resolve_candidate_date_range(
        from_date=from_date,
        to_date=to_date,
        days=days,
        now=now,
    )
    settings_collection = getattr(db, "qoyod_settings", None)
    header_settings = (await settings_collection.find_one(
        {"user_id": str(markers_user_id)}, {"_id": 0, "invoice_presence_snapshot": 1},
    ) or {}) if settings_collection is not None else {}
    audit = await build_candidate_audit(
        db,
        orders_user_id=str(orders_user_id),
        markers_user_id=str(markers_user_id),
        marker_user_ids=marker_user_ids,
        from_date=date_range.from_date,
        to_date=date_range.to_date,
        days=days,
        now=now,
        full_scan=full_scan,
        lightweight=full_scan,
    )
    if publish_summary:
        await cache_report_summary(
            db, user_id=markers_user_id, orders_user_id=orders_user_id,
            proofs=audit.get("orders") or [], from_date=date_range.from_date,
            to_date=date_range.to_date, now=now, settings=header_settings,
            scan_truncated=audit.get("scan_truncated", False),
        )
    unified = {
        row["order_number"]: {
            **(row.get("unified_order") or {}),
            "order_number": row["order_number"],
            "order_date": row.get("order_date"),
            "order_status": row.get("current_status"),
            "total_amount": row.get("total_amount"),
            "customer_name": row.get("customer_name"),
        }
        for row in audit["orders"]
    }
    invoice_evidence = audit['_invoice_evidence']
    local_inv: dict[str, dict] = {}
    for reference, invoice_rows in invoice_evidence["by_reference"].items():
        if not invoice_rows:
            continue
        invoice = dict(invoice_rows[0])
        invoice["_match_key"] = reference
        invoice["_match_source"] = invoice.get(
            "reference_match_provenance", "qoyod.reference"
        )
        local_inv[reference] = invoice
    for invoice in invoice_evidence["unreferenced"]:
        key = f"__ORPHAN__:{invoice.get('qoyod_invoice_id')}"
        orphan = dict(invoice)
        orphan["_match_key"] = None
        orphan["_match_source"] = invoice.get(
            "reference_match_provenance", "orphan"
        )
        local_inv[key] = orphan

    # The candidate audit already bulk-loaded every inbox trace for the exact
    # eligible set. Reuse that evidence instead of issuing a second query or
    # falling back to a per-invoice lookup.
    inbox_marker_rows = {
        proof["order_number"]: list(proof.get("inbox_rows") or [])
        for proof in audit["orders"]
        if proof["order_number"] in local_inv
    }

    foreign_totals = await _saved_foreign_totals(
        db, orders=unified, invoice_references=local_inv,
        orders_user_id=str(orders_user_id))
    counts: dict[str, int] = {k: 0 for k in _ALL_STATUSES}
    rows: list[dict] = []
    claimed_refs: set[str] = set()

    for position, (on, u) in enumerate(unified.items()):
        if position % 100 == 0:
            await asyncio.sleep(0)
        inv = local_inv.get(on)
        salla_total = _fmt(u.get("total_amount"))
        salla_date = u.get("order_date")
        customer = u.get("customer_name")
        salla_status = u.get("order_status") or u.get("order_status_slug")

        base = {
            "order_number":     on,
            "salla_date":       salla_date,
            "salla_status":     salla_status,
            "customer_name":    customer,
            "salla_total":      salla_total,
            "salla_currency":   _currency(u.get("currency")) or None,
            "qoyod_invoice_id": None,
            "invoice_number":   None,
            "qoyod_date":       None,
            "qoyod_total":      None,
            "paid_amount":      None,
            "remaining":        None,
            "qoyod_status":     None,
            "match":            None,
            "note":             None,
        }

        if inv is None:
            counts[NEEDS_PLAN_B_SEND] += 1
            rows.append({**base,
                         "match": NEEDS_PLAN_B_SEND,
                         "note": ("طلب موجود في سلة (ضمن النطاق) "
                                  "لكن لا يوجد فاتورة مقابلة في "
                                  "قيود — يحتاج إرسال يدوي عبر Plan B"),
                         "debug": {
                             "order_number":     on,
                             "qoyod_reference":  None,
                             "invoice_id":       None,
                             "payment_id":       None,
                             "remaining":        None,
                             "match_source":     "none",
                         }})
            continue

        claimed_refs.add(on)
        qoyod_total = _fmt(inv.get("total"))
        qoyod_paid = _fmt(inv.get("paid_amount"))
        qoyod_remaining = _fmt(inv.get("remaining"))
        qoyod_status = inv.get("status")
        qoyod_date = inv.get("issue_date")
        qoyod_invoice_id = inv.get("qoyod_invoice_id")
        invoice_number = inv.get("invoice_number") or qoyod_invoice_id

        # Marker check — helper signal only. If invoice exists in
        # قيود but NO marker in inbox → Mezan needs a Repair Marker.
        has_marker, inv_marker, pay_marker = _resolve_inbox_marker_rows(
            inbox_marker_rows.get(on, []),
            expected_invoice_id=qoyod_invoice_id,
        )

        # Debug bag (user directive 2026-07-09): STRICT match by
        # `order_number == reference` — proves the match without
        # ambiguity. `match_source` is always populated.
        _match_source = inv.get("_match_source") or "reference"
        debug = {
            "order_number":     on,
            "qoyod_reference":  inv.get("reference"),
            "invoice_id":       qoyod_invoice_id,
            "payment_id":       pay_marker,
            "remaining":        qoyod_remaining,
            "match_source":     _match_source,
        }

        base.update({
            "qoyod_invoice_id": qoyod_invoice_id,
            "invoice_number":   invoice_number,
            "qoyod_date":       qoyod_date,
            "qoyod_total":      qoyod_total,
            "paid_amount":      qoyod_paid,
            "remaining":        qoyod_remaining,
            "qoyod_status":     qoyod_status,
            "debug":            debug,
        })

        if not has_marker:
            counts[NEEDS_REPAIR_MARKER] += 1
            rows.append({**base,
                         "match": NEEDS_REPAIR_MARKER,
                         "note": ("فاتورة موجودة في قيود لكن لا يوجد "
                                  "marker في ميزان — شغّل "
                                  "repair-recon-markers")})
            continue

        cod = any(is_cod_family(u.get(key)) for key in ("payment_method", "payment_method_native"))
        currency = base["salla_currency"]
        comparison_total = salla_total if currency == "SAR" or cod else foreign_totals.get(on)
        if not cod:
            base["salla_total_sar"] = comparison_total
        diff = None
        if comparison_total is not None and qoyod_total is not None:
            diff = round(comparison_total - qoyod_total, 2)

        if (diff is not None and abs(diff) <= _TOLERANCE) or (cod and diff is None):
            counts[MATCHED] += 1
            note = "مطابق تماماً" if diff is not None else "مطابق (المبلغ غير محدد)"
            rows.append({**base, "match": MATCHED, "note": note,
                         "difference": diff})
        else:
            counts[AMOUNT_MISMATCH] += 1
            if diff is None:
                note = ("المبلغ أو دليل سعر صرف سلة التاريخي غير مكتمل؛ "
                        "لا يمكن إثبات فرق بالريال، يحتاج مراجعة")
            else:
                note = f"فرق {diff:+.2f} ريال بين سلة وقيود — يحتاج مراجعة"
            rows.append({**base, "match": AMOUNT_MISMATCH,
                         "difference": diff, "note": note})

    # قيود invoices that had NO matching Salla order eligible.
    for ref, inv in local_inv.items():
        if ref.startswith("__ORPHAN__:") or ref not in claimed_refs:
            if not ref.startswith("__ORPHAN__:") and ref in claimed_refs:
                continue
            if not _invoice_row_in_range(
                inv, start=date_range.from_date, end=date_range.to_date
            ):
                continue
            counts[QOYOD_ONLY] += 1
            match_key = inv.get("_match_key")
            match_source = inv.get("_match_source", "orphan")
            # Debug bag — surfaces WHY we couldn't join this invoice
            # to a Salla order, so the operator can decide whether
            # to backfill the reference on the قيود side.
            notes_snippet = (
                (inv.get("notes") or "")[:120] or None)
            desc_snippet = (
                (inv.get("description") or "")[:120] or None)
            rows.append({
                "order_number":     (match_key if not ref.startswith(
                    "__ORPHAN__:") else None),
                "salla_date":       None,
                "salla_status":     None,
                "customer_name":    inv.get("customer_name"),
                "salla_total":      None,
                "qoyod_invoice_id": inv.get("qoyod_invoice_id"),
                "invoice_number":   inv.get("invoice_number"),
                "qoyod_date":       inv.get("issue_date"),
                "qoyod_total":      _fmt(inv.get("total")),
                "paid_amount":      _fmt(inv.get("paid_amount")),
                "remaining":        _fmt(inv.get("remaining")),
                "qoyod_status":     inv.get("status"),
                "match":            QOYOD_ONLY,
                "debug": {
                    "reference":            inv.get("reference"),
                    "salla_order_number":   inv.get("salla_order_number"),
                    "match_key":            match_key,
                    "match_source":         match_source,
                    "notes_snippet":        notes_snippet,
                    "description_snippet":  desc_snippet,
                },
                "note": (
                    "فاتورة موجودة في قيود بلا مرجع سلة صالح "
                    f"(source={match_source}) — لا يمكن ربطها بطلب"
                    if ref.startswith("__ORPHAN__:") or match_source
                    in ("reference_loose", "salla_order_number_loose",
                        "orphan") else
                    ("فاتورة قيود موجودة لكن لا يوجد طلب مقابل في سلة "
                     "ضمن النطاق — قد يكون طلب خارج النطاق أو تم "
                     "إنشاؤه من مسار خارجي")
                ),
            })

    all_matched = all(counts[k] == 0 for k in _ALL_STATUSES
                       if k != MATCHED)

    eligible_refs = set(unified)
    exact_invoice_refs = set(invoice_evidence["references"])
    sent_refs = eligible_refs & exact_invoice_refs
    unsent_refs = eligible_refs - exact_invoice_refs
    qoyod_only_refs = {
        reference
        for reference, invoice_rows in invoice_evidence[
            "by_reference"
        ].items()
        if reference not in eligible_refs
        and invoice_rows
        and _invoice_row_in_range(
            invoice_rows[0],
            start=date_range.from_date,
            end=date_range.to_date,
        )
    }
    return {
        "ok":                    True,
        "run_at":                datetime.now(timezone.utc).isoformat(),
        "sync_start_date":       _FLOOR_DATE.isoformat(),
        "from_date":             date_range.from_date.isoformat(),
        "to_date":               date_range.to_date.isoformat(),
        "source_authority":      "unified_orders",
        "_candidate_audit": audit,
        "match_contract":        audit["match_contract"],
        "captured_at":           audit["captured_at"],
        "snapshot_fingerprint":  audit["snapshot_fingerprint"],
        "status_counts":         audit["status_counts"],
        "status_display_counts": audit["status_display_counts"],
        "worker_candidate_status_counts": audit[
            "worker_candidate_status_counts"
        ],
        "worker_candidate_status_display_counts": audit[
            "worker_candidate_status_display_counts"
        ],
        "counts":                counts,
        "salla_orders_total":    len(unified),
        "qoyod_invoices_total":  len(local_inv),
        "set_counts": {
            "eligible": len(eligible_refs),
            "sent_exact": len(sent_refs),
            "needs_plan_b_send": len(unsent_refs),
            "qoyod_only": len(qoyod_only_refs),
        },
        "reference_sets": {
            "eligible": sorted(eligible_refs),
            "sent_exact": sorted(sent_refs),
            "needs_plan_b_send": sorted(unsent_refs),
            "qoyod_only": sorted(qoyod_only_refs),
        },
        "reference_hashes": {
            "eligible": reference_set_sha256(eligible_refs),
            "sent_exact": reference_set_sha256(sent_refs),
            "needs_plan_b_send": reference_set_sha256(unsent_refs),
            "qoyod_only": reference_set_sha256(qoyod_only_refs),
        },
        "duplicate_qoyod_references": {
            ref: len(rows) for ref, rows in
            invoice_evidence["duplicate_references"].items()
        },
        "invariant_holds": len(eligible_refs) == (
            len(sent_refs) + len(unsent_refs)
        ),
        "all_matched":           all_matched,
        "rows":                  rows,
        "outcome_labels":        list(_ALL_STATUSES),
    }
