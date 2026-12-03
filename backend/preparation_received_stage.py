"""Live supplier-received custody queue; never mutate receipt or invoice history."""
from collections import Counter
from order_engine.service import _provider_status_native
from supplier_dispatch_waiting_policy import _WAITING_REVIEW_ELIGIBLE

PIECES = "mezan_preparation_pieces_v1"
CHUNK = 100
MAX_RECEIVED_DETAIL = 5000
RAW = "raw_by_source.salla_direct"
ACTIVE = _WAITING_REVIEW_ELIGIBLE | {"تم المراجعه", "تمت المراجعه"}
TERMINAL_PIECE = {"cancelled", "canceled", "ready for assembly", "shipped", "delivering", "delivered", "completed", "ready", "returned", "refunded"}
FIELDS = (
    "piece_id", "order_number", "status", "supplier_dispatch_status", "received_at",
    "supplier_receiving_history.received_at", "supplier_receiving_history.invoice_id",
    "assembly_status", "assembly_ready_at", "preparation_receipt_status", "preparation_received_at",
    "branch_handoff_at", "branch_handoff_status", "preparation_employee_custody_status",
    "experiment_archived_at", "virtual_kind", "assignment_status", "execution_status",
)
PROJECTION = {"_id": 0, **{field: 1 for field in FIELDS}}
SOURCE_PROJECTION = {
    "_id": 0, "order_number": 1, "order_status": 1, "order_status_slug": 1,
    "g47_salla_snapshot.requires_authoritative_refresh": 1, "g47_salla_snapshot.cancelled": 1,
    **{f"{RAW}.{field}": 1 for field in ("id", "reference_id", "order_number", "status", "status_slug")},
}
WORKFLOW_PROJECTION = {"_id": 0, "order_number": 1, "stage": 1, "assembly_status": 1}


def _text(value):
    return str(value or "").strip()


def _status(value):
    return " ".join(_text(value).replace("_", " ").casefold().split())


def received_query(owner, employee):
    return {
        "user_id": owner, "responsible_employee_id": employee,
        "experiment_archived_at": {"$in": [None, ""]},
        "virtual_kind": {"$in": [None, ""]},
        "status": {"$nin": ["cancelled", "canceled", "ready_for_assembly", "shipped", "delivered", "completed", "ready"]},
        "assembly_status": {"$ne": "ready"},
        "preparation_receipt_status": {"$ne": "received"},
        "branch_handoff_at": {"$in": [None, ""]},
        "$or": [{"supplier_dispatch_status": {"$in": ["partial_received", "received"]}},
                {"status": "received"}],
    }


def received_candidate(piece):
    if (not _text(piece.get("piece_id")) or not _text(piece.get("order_number"))
            or piece.get("virtual_kind") or _text(piece.get("experiment_archived_at"))
            or _status(piece.get("status")) in TERMINAL_PIECE
            or _status(piece.get("assembly_status")) == "ready" or piece.get("assembly_ready_at")
            or _status(piece.get("preparation_receipt_status")) == "received" or piece.get("preparation_received_at")
            or _text(piece.get("branch_handoff_at"))
            or _status(piece.get("branch_handoff_status")) == "received by branch"
            or _status(piece.get("preparation_employee_custody_status")) == "handed to branch"
            or _status(piece.get("assignment_status")) in {"unassigned", "unassigned after rejection"}
            or _status(piece.get("execution_status")) in TERMINAL_PIECE):
        return False
    receipt_state = (_status(piece.get("supplier_dispatch_status")) in {"received", "partial received"}
                     or _status(piece.get("status")) == "received")
    history = piece.get("supplier_receiving_history") or []
    # Partial service receipts intentionally lack received_at until all services
    # finish. A committed invoice history row still proves the receipt.
    proof = bool(piece.get("received_at")) or any(
        isinstance(row, dict) and row.get("invoice_id") and row.get("received_at") for row in history
    )
    return bool(receipt_state and proof)


def received_stage_eligible(piece):
    return piece.get("supplier_received_stage_eligible") is True and received_candidate(piece)


def _eligible_source(source):
    raw = (source.get("raw_by_source") or {}).get("salla_direct") or {}
    if not isinstance(raw, dict) or not _text(raw.get("id")):
        return False
    if _text(raw.get("reference_id") or raw.get("order_number")) != _text(source.get("order_number")):
        return False
    snapshot = source.get("g47_salla_snapshot") or {}
    if snapshot.get("cancelled") or snapshot.get("requires_authoritative_refresh"):
        return False
    # Check both observed provider status and root status. A stale active root
    # must not hide a completed/cancelled provider status (or vice versa).
    provider = _provider_status_native(raw) or raw.get("status_slug")
    effective = _provider_status_native(raw, current_status=source.get("order_status")) or source.get("order_status_slug")
    if _status(provider) not in ACTIVE or _status(effective) not in ACTIVE:
        return False
    # A provider custom state is more specific than its parent; root/status
    # slug may retain that parent. Never allow an explicit terminal slug.
    from order_engine.repository import _STATUS_PATTERNS
    import re
    return not any(re.fullmatch(_STATUS_PATTERNS[group], _status(value), re.I)
        for value in (source.get("order_status"), source.get("order_status_slug"), raw.get("status_slug"))
        for group in ("completed", "shipping", "cancelled", "refunded") if _text(value))


async def eligible_orders(db, owner, numbers):
    numbers = sorted(set(numbers) - {""})
    result = set()
    for start in range(0, len(numbers), CHUNK):
        batch = numbers[start:start+CHUNK]
        query = {"user_id": owner, "order_number": {"$in": batch}}
        sources = await db["unified_orders"].find(query, SOURCE_PROJECTION).to_list(None)
        workflows = await db["order_review_workflows"].find(query, WORKFLOW_PROJECTION).to_list(None)
        source_counts = Counter(_text(row.get("order_number")) for row in sources)
        workflow_counts = Counter(_text(row.get("order_number")) for row in workflows)
        by_workflow = {_text(row.get("order_number")): row for row in workflows}
        for source in sources:
            number = _text(source.get("order_number"))
            workflow = by_workflow.get(number, {})
            # Old physical records may have no local workflow, but an existing
            # completed/shipping workflow cannot be reopened by an old receipt.
            if (number in batch and source_counts[number] == 1 and workflow_counts[number] <= 1
                    and (not workflow or _status(workflow.get("stage")) in {"reviewed", "in progress", "ready to ship"})
                    and _status(workflow.get("assembly_status")) not in {"ready", "completed"}
                    and _eligible_source(source)):
                result.add(number)
    return result


async def annotate_received_stage(db, owner, pieces):
    candidates = [piece for piece in pieces if received_candidate(piece)]
    eligible = await eligible_orders(db, owner, [_text(piece.get("order_number")) for piece in candidates])
    # Override any persisted flag, even for an ineligible row. No stored
    # stage flag or previous client response grants present eligibility.
    return [{**piece, "supplier_received_stage_eligible":
             received_candidate(piece) and _text(piece.get("order_number")) in eligible}
            for piece in pieces]


async def received_ids(db, owner, employee):
    cursor = db[PIECES].find(received_query(owner, employee), PROJECTION).batch_size(CHUNK)
    selected = set()
    try:
        while True:
            rows = await cursor.to_list(CHUNK)
            if not rows:
                break
            annotated = await annotate_received_stage(db, owner, rows)
            selected.update(row["piece_id"] for row in annotated if received_stage_eligible(row))
    finally:
        await cursor.close()
    return selected
