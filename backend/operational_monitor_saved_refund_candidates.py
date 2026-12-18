"""Standalone read-only saved-Salla refund candidate collector.

A candidate is NOT proof that money left a bank or payment provider. This
module is unmounted, unscheduled, off every operational balance/report/write
request. It accepts owner-scoped existing snapshots and always returns PARTIAL
coverage because the cached Salla order view cannot certify original-source
completeness or actual posted ledger effects.
"""
from __future__ import annotations
from operational_monitor_party_identity import identity_fields

from datetime import datetime, timezone
from typing import Callable

from operational_monitor_refund_detector import monitor_refunds

MAX_CASES = 300
MAX_CANDIDATES = 300
SOURCE_PATH = "raw_by_source.salla_direct"
REFUND_SIGNAL = SOURCE_PATH + ".payment_actions.refund_action.refunded_transactions"
FIELDS = {
    "_id": 0, "user_id": 1, "g47_salla_snapshot.requires_authoritative_refresh": 1,
    SOURCE_PATH + ".id": 1, SOURCE_PATH + ".reference_id": 1,
    SOURCE_PATH + ".order_number": 1, SOURCE_PATH + ".currency": 1,
    SOURCE_PATH + ".created_at": 1, SOURCE_PATH + ".date": 1,
    SOURCE_PATH + ".order_date": 1, REFUND_SIGNAL: 1,
}


def _instant(value):
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        result = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        if result.utcoffset() is None:
            return None
        return result.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def _cases(snapshot, owner_id):
    if (not isinstance(snapshot, dict) or snapshot.get("_id") != owner_id
            or snapshot.get("owner_id") != owner_id
            or snapshot.get("status") != "active"
            or not _instant(snapshot.get("started_at"))):
        raise ValueError("monitor refund snapshot identity or opening missing")
    rows = snapshot.get("customer_returns")
    if not isinstance(rows, list) or len(rows) > MAX_CASES:
        raise ValueError("monitor refund case snapshot exceeds bounded capacity")
    by_order = {}
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("monitor refund case invalid")
        owner = row.get("owner_id")
        if owner is not None and owner != owner_id:
            raise ValueError("monitor refund case tenant changed")
        identity, order_id = row.get("id"), str(row.get("order_id") or "")
        if not isinstance(identity, str) or not identity or not order_id or identity in seen:
            raise ValueError("monitor refund case identity missing or duplicated")
        seen.add(identity)
        by_order.setdefault(order_id, []).append({**row, "owner_id": owner_id})
    return by_order


def prepared_candidates(snapshot, documents, *, owner_id: str,
                        observe: Callable | None = None):
    """Convert bounded saved order hints to immutable monitor-only findings.

    Optional observe is injected for synthetic tests; the real worker uses
    existing operational_customer_returns.observed_salla_refund verbatim.
    """
    by_order = _cases(snapshot, owner_id)
    if not isinstance(documents, (list, tuple)) or len(documents) > MAX_CANDIDATES:
        raise ValueError("saved refund order inventory exceeds bounded capacity")
    if observe is None:
        from operational_customer_returns import observed_salla_refund
        observe = observed_salla_refund
    started = _instant(snapshot["started_at"])
    findings = []
    order_ids = set()
    for doc in documents:
        if not isinstance(doc, dict) or doc.get("user_id") != owner_id:
            raise ValueError("saved refund order tenant mismatch")
        raw = (doc.get("raw_by_source") or {}).get("salla_direct")
        if not isinstance(raw, dict):
            raise ValueError("saved refund original source missing")
        order_id = str(raw.get("id") or "")
        number = str(raw.get("reference_id") or raw.get("order_number") or "")
        if not order_id or not number or order_id in order_ids:
            raise ValueError("saved refund order identity missing or duplicated")
        order_ids.add(order_id)
        observed = observe(raw)
        if not isinstance(observed, dict):
            raise ValueError("saved refund observation invalid")
        if (doc.get("g47_salla_snapshot") or {}).get("requires_authoritative_refresh"):
            observed = {"status": "invalid_evidence", "amount": None}
        case_list = by_order.get(order_id, [])
        created = _instant(raw.get("created_at") or raw.get("date") or raw.get("order_date"))
        executed = [_instant(r.get("refunded_at")) for r in case_list]
        executed = [value for value in executed if value is not None]
        # Cannot prove a refund before opening merely because its ORIGINAL order
        # was created before opening. Missing refund timestamps remain unknown.
        within_period = True if (created is not None and created >= started
                                 or any(at >= started for at in executed)) else None
        result = monitor_refunds(
            owner_id=owner_id,
            order={
                "owner_id": owner_id, "order_id": order_id, "order_number": number,
                "paid_original_sar": None,  # net order total is never original capture proof
                "salla_refund_observation": observed,
            },
            cases=case_list, effect_by_case={}, source_complete=False,
            effects_complete=False, within_period=within_period,
        )
        findings.extend(result["findings"])

    missing = set(by_order) - order_ids
    for order_id in sorted(missing):
        # A saved local refund case without its original source is not a proved
        # new liability, even if its status says completed.
        for case in by_order[order_id]:
            findings.append({
                **identity_fields(owner_id, "order", order_id),
                "source_id": order_id,
                "reference": str(case.get("order_number") or order_id),
                "case_id": case["id"],
                "source_type": "salla_customer_refund",
                "status": "source_unavailable",
                "reason_code": "original_refund_order_source_missing",
                "reason_label": "حالة استرجاع محفوظة دون مصدر سلة الأصلي المثبت",
                "currency": "SAR",
            })
    if len(findings) > MAX_CANDIDATES * 5:
        raise ValueError("saved refund candidate output exceeds bounded capacity")
    return {
        "category": "refund_sources", "coverage": "partial", "count": None,
        "observed_count": len(findings), "findings": findings,
        "source_reads_performed": False, "financial_posting_performed": False,
        "provenance": "saved_salla_refund_hints_not_original_source",
    }


async def collect_saved_refund_candidates(db, owner_id):
    """Worker-only owner-scoped saved scan; no network, refresh or finance writer.

    There is deliberately no API route, task registration or scheduler here.
    No result is marked complete. An independent original-Salla reader and
    verified committed-effect inventory are required for a complete snapshot.
    """
    if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 200:
        raise ValueError("monitor refund owner identity missing")
    from operational_state_pages import read_view
    from operational_customer_returns import observed_salla_refund

    snapshot = await read_view(
        db, {"_id": owner_id, "owner_id": owner_id},
        {"_id": 1, "owner_id": 1, "revision": 1, "status": 1,
         "started_at": 1, "customer_returns": 1},
    )
    by_order = _cases(snapshot, owner_id)
    conditions = [{REFUND_SIGNAL: {"$exists": True, "$nin": [None, []]}}]
    if by_order:
        ids = list(by_order)
        ids.extend(int(value) for value in by_order if value.isascii()
                   and value.isdecimal() and len(value) <= 18)
        conditions.append({SOURCE_PATH + ".id": {"$in": ids}})
    cursor = db["unified_orders"].find(
        {"user_id": owner_id, "$or": conditions}, FIELDS,
    ).sort([("_id", 1)]).limit(MAX_CANDIDATES + 1)
    documents = await cursor.to_list(MAX_CANDIDATES + 1)
    if len(documents) > MAX_CANDIDATES:
        raise ValueError("saved refund order inventory not complete within bounded page")
    result = prepared_candidates(snapshot, documents, owner_id=owner_id,
                                 observe=observed_salla_refund)
    # Unlike the pure in-memory classifier, the dedicated worker has read
    # cached source documents. It has not queried live Salla or posted money.
    return {**result, "source_reads_performed": True}
