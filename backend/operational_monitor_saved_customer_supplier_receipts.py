"""Review-only supplier-piece receipt hints for advanced *customer* order stages.

Reads the existing Mezan order-review workflow, materialized supplier pieces,
and exact saved supplier receipt events. All findings are owner-bound,
partial SOURCE-INCONSISTENCY warnings, never proof that a physical item,
supplier invoice, or GL journal is missing. Unmaterialized pieces and legacy
customer-order paths are NOT covered by this reader.

Does not read the live Salla API, modify workflow readiness, consume stock,
create a supplier receipt, write a supplier invoice, or post accounting.
"""
from __future__ import annotations
from operational_monitor_party_identity import identity_fields

from hashlib import sha256
import re

CATEGORY = "inventory"
WORKFLOWS = "order_review_workflows"
PIECES = "mezan_preparation_pieces_v1"
EVENTS = "mezan_supplier_receiving_events_v1"
REFERENCE_FIELD = "bundle_supplier_reference"
FINISHED = frozenset({"completed", "delivering", "delivered"})
EVENT_TYPE = "supplier_piece_service_recorded"
MAX_WORKFLOWS = 200
MAX_PIECES = 1000
MAX_EVENTS = 1000
MAX_FINDINGS = 1500
HEX = re.compile(r"[0-9a-f]{64}\Z")
WORKFLOW_FIELDS = {
    "_id": 0, "user_id": 1, "order_number": 1,
    "stage": 1, "claimed_by": 1,
}
PIECE_FIELDS = {
    "_id": 0, "user_id": 1, "piece_id": 1,
    "order_number": 1, "order_item_id": 1,
    "unit_index": 1, REFERENCE_FIELD: 1,
    "supplier_dispatch_status": 1, "bundle_supplier_retired": 1,
}
EVENT_FIELDS = {
    "_id": 0, "user_id": 1, "piece_id": 1,
    "order_number": 1, "order_item_id": 1,
    "unit_index": 1, REFERENCE_FIELD: 1,
    "event_type": 1,
    "financial_invoice_created": 1, "liability_created": 1,
}


def _id(value, limit=160):
    return (type(value) is str and 0 < len(value) <= limit
            and value == value.strip()
            and not any(ord(c) < 32 or ord(c) == 127 for c in value))


def _reference(value):
    return (
        type(value) is dict
        and set(("version", "plan_id", "unit_id", "leaf_id",
                 "leaf_fingerprint", "leaf_unit_index")).issubset(value)
        and type(value.get("version")) is int and value["version"] == 1
        and all(_id(value.get(k)) for k in (
            "plan_id", "unit_id", "leaf_id"))
        and type(value.get("leaf_fingerprint")) is str
        and bool(HEX.fullmatch(value["leaf_fingerprint"]))
        and type(value.get("leaf_unit_index")) is int
        and 1 <= value["leaf_unit_index"] <= 2
    )


def prepared_customer_supplier_receipt_reviews(
    workflows, pieces, events, *, owner_id,
):
    """Partial review of exact materialized supplier pieces in advanced orders."""
    if not _id(owner_id, 256):
        raise ValueError("customer supplier monitor owner invalid")
    for name, rows, bound in (
        ("workflows", workflows, MAX_WORKFLOWS),
        ("pieces", pieces, MAX_PIECES),
        ("events", events, MAX_EVENTS),
    ):
        if not isinstance(rows, (tuple, list)) or len(rows) > bound:
            raise ValueError("customer supplier source " + name + " unbounded")

    advanced = {}
    for row in workflows:
        if not isinstance(row, dict) or row.get("user_id") != owner_id:
            raise ValueError("customer order workflow owner invalid")
        order_number, stage = row.get("order_number"), row.get("stage")
        if (not _id(order_number) or order_number in advanced
                or stage not in FINISHED or not _id(row.get("claimed_by"))):
            raise ValueError("customer order stage or employee identity invalid")
        advanced[order_number] = stage

    source = {}
    for row in pieces:
        if not isinstance(row, dict) or row.get("user_id") != owner_id:
            raise ValueError("customer supplier piece owner invalid")
        piece_id, order_number = row.get("piece_id"), row.get("order_number")
        ref = row.get(REFERENCE_FIELD)
        if (not _id(piece_id) or piece_id in source
                or order_number not in advanced
                or not _id(row.get("order_item_id"))
                or type(row.get("unit_index")) is not int
                or row["unit_index"] < 1
                or not _reference(ref)
                or row.get("bundle_supplier_retired") is True):
            raise ValueError("customer supplier source piece identity invalid")
        source[piece_id] = row

    by_piece = {}
    for event in events:
        if not isinstance(event, dict) or event.get("user_id") != owner_id:
            raise ValueError("customer supplier event owner invalid")
        pid = event.get("piece_id")
        piece = source.get(pid)
        if (piece is None or pid in by_piece or event.get("event_type") != EVENT_TYPE
                or event.get("order_number") != piece["order_number"]
                or event.get("order_item_id") != piece["order_item_id"]
                or event.get("unit_index") != piece["unit_index"]
                or event.get(REFERENCE_FIELD) != piece[REFERENCE_FIELD]):
            raise ValueError("customer supplier receiving event identity invalid")
        by_piece[pid] = event

    findings = []
    for piece_id, piece in sorted(source.items()):
        event = by_piece.get(piece_id)
        marked_received = piece.get("supplier_dispatch_status") == "received"
        if (marked_received and event is not None
                and event.get("financial_invoice_created") is True
                and event.get("liability_created") is True):
            # Saved markers agree, but the actual supplier invoice and ledger
            # remain independently unverified. Never certify completeness.
            continue
        if event is None and not marked_received:
            status, code, label = (
                "needs_review", "advanced_customer_supplier_piece_receipt_unconfirmed",
                "تقدم الطلب بعد إسناده للموظف، لكن قطعة المورد لا تملك دليل استلام نهائي محفوظ؛ راجع المصدر",
            )
        elif marked_received and event is None:
            status, code, label = (
                "needs_review", "customer_supplier_piece_received_without_event",
                "قطعة المورد موسومة مستلمة ولا يظهر حدث الاستلام النهائي المطابق",
            )
        elif not marked_received and event is not None:
            status, code, label = (
                "needs_review", "customer_supplier_piece_event_status_conflict",
                "حدث الاستلام محفوظ لكن حالة قطعة المورد لا تطابقه؛ راجع السجلين",
            )
        else:
            status, code, label = (
                "source_unavailable", "customer_supplier_receipt_financial_proof_unverified",
                "استلام قطعة المورد ظاهر لكن ربط دليل الفاتورة المعتمدة غير مكتمل",
            )
        if len(findings) >= MAX_FINDINGS:
            raise ValueError("customer supplier monitor result over bound")
        identity = sha256(
            ("customer-order-supplier-piece-review-v1\0" + owner_id
             + "\0" + piece_id).encode("utf-8")
        ).hexdigest()
        findings.append({
            **identity_fields(owner_id, "piece", piece_id),
            "source_id": "supplier-piece:" + identity,
            "reference": "طلب " + piece["order_number"] + " / قطعة " + piece_id[-8:],
            "source_type": "saved_customer_order_supplier_piece_receiving",
            "status": status, "reason_code": code, "reason_label": label,
        })
    return {
        "category": CATEGORY, "coverage": "partial", "count": None,
        "observed_count": len(findings), "findings": findings,
        "source_reads_performed": True, "financial_posting_performed": False,
        "provenance": "saved_materialized_customer_supplier_pieces_not_complete_order_inventory",
    }


async def collect_customer_supplier_receipt_reviews(db, owner_id):
    """Advancing bounded source pages; no prefix truncation, writes or live calls."""
    if not _id(owner_id, 256):
        raise ValueError("customer supplier monitor owner invalid")
    from operational_monitor_source_batches import source_batches, combine_candidates
    pages, orders_seen, pieces_seen = [], set(), set()
    workflow_query = {"user_id": owner_id, "stage": {"$in": sorted(FINISHED)},
                      "claimed_by": {"$nin": ["", None]}}
    async for workflows in source_batches(db, WORKFLOWS, workflow_query, WORKFLOW_FIELDS,
                                          owner_id=owner_id, size=MAX_WORKFLOWS, max_time_ms=1500):
        # Validate every workflow even when it has no materialized pieces.
        pages.append(prepared_customer_supplier_receipt_reviews(workflows, [], [], owner_id=owner_id))
        numbers = [row["order_number"] for row in workflows]
        if orders_seen.intersection(numbers):
            raise ValueError("customer workflow source order duplicate")
        orders_seen.update(numbers)
        piece_query = {"user_id": owner_id, "order_number": {"$in": sorted(numbers)},
                       REFERENCE_FIELD + ".version": 1, "bundle_supplier_retired": {"$ne": True}}
        async for pieces in source_batches(db, PIECES, piece_query, PIECE_FIELDS,
                                           owner_id=owner_id, size=MAX_PIECES, max_time_ms=1500):
            ids = [row.get("piece_id") for row in pieces]
            if (any(not _id(pid) for pid in ids) or len(ids) != len(set(ids))
                    or pieces_seen.intersection(ids)):
                raise ValueError("customer supplier piece IDs invalid")
            pieces_seen.update(ids)
            cursor = db[EVENTS].find(
                {"user_id": owner_id, "piece_id": {"$in": sorted(ids)}, "event_type": EVENT_TYPE},
                EVENT_FIELDS, max_time_ms=1500).sort([("piece_id", 1)]).limit(MAX_EVENTS + 1)
            events = await cursor.to_list(MAX_EVENTS + 1)
            # More events than pieces is an ambiguous receipt identity, not
            # permission to drop a duplicate or accept its financial marker.
            if len(events) > MAX_EVENTS:
                raise ValueError("customer supplier receipt events truncated")
            pages.append(prepared_customer_supplier_receipt_reviews(workflows, pieces, events, owner_id=owner_id))
    return combine_candidates(CATEGORY, pages,
        "paged_saved_materialized_customer_supplier_pieces_not_complete_order_inventory")
