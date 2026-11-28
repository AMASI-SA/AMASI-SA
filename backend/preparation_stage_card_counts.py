"""Metadata-only employee stage badge counts shared by My Products and Monitoring.

The routes return counts, never product DTOs, pictures, customer content or
supplier file history. Scoped to the same canonical preparation actor.
"""
from preparation_progress_counts import progress_count, CHUNK
from preparation_supplier_dispatch import (
    PIECES, _waiting_query, piece_is_available_for_supplier_dispatch,
    annotate_waiting_pieces,
)


from preparation_received_stage import received_stage_ids


async def _waiting_ids(db, owner, employee):
    # Exact same prefilter and current-order eligibility as the waiting queue.
    projection = {"_id": 0, "piece_id": 1, "order_number": 1, "status": 1,
                  "experiment_archived_at": 1, "assignment_status": 1,
                  "supplier_dispatch_status": 1, "supplier_receiving_session_id": 1}
    cursor = db[PIECES].find(_waiting_query(owner, employee), projection).batch_size(CHUNK)
    selected = set()
    try:
        while True:
            rows = await cursor.to_list(CHUNK)
            if not rows:
                break
            valid = [row for row in rows if piece_is_available_for_supplier_dispatch(row)]
            if not valid:
                continue
            annotated = await annotate_waiting_pieces(db, user_id=owner, pieces=valid)
            selected.update(row["piece_id"] for row in annotated
                            if row.get("piece_id") and row.get("waiting_review_eligible") is True)
    finally:
        await cursor.close()
    return selected


async def _received_ids(db, owner, employee):
    query = {"user_id": owner, "responsible_employee_id": employee,
             "experiment_archived_at": {"$in": [None, ""]}, "status": {"$ne": "cancelled"},
             "supplier_dispatch_status": "received", "assembly_status": {"$ne": "ready"}}
    projection = {"_id": 0, "piece_id": 1, "order_number": 1, "responsible_employee_id": 1,
                  "status": 1, "supplier_dispatch_status": 1, "assembly_status": 1, "received_at": 1,
                  "services.status": 1, "services.required_quantity": 1, "services.completed_quantity": 1}
    cursor = db[PIECES].find(query, projection).batch_size(CHUNK)
    selected = set()
    try:
        while True:
            rows = await cursor.to_list(CHUNK)
            if not rows:
                break
            selected.update(await received_stage_ids(db, owner, employee, rows))
    finally:
        await cursor.close()
    return selected


async def progress_stage_card_counts(db, *, user_id, employee_id):
    progress = await progress_count(db, user_id=user_id, employee_id=employee_id)
    waiting = await _waiting_ids(db, user_id, employee_id)
    received = await _received_ids(db, user_id, employee_id)
    return {"ok": True, "read_only": True, "employee_id": employee_id,
            "remaining": progress["remaining"],
            "waiting_for_supplier": len(waiting),
            "received_from_supplier": len(received)}
