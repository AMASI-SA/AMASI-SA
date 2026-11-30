"""Current supplier receipt stage for employee workspace rows and badge counts."""
from supplier_receipt_ready_policy import supplier_status


async def received_stage_ids(db, owner, employee, pieces):
    from preparation_piece_operations import _preparation_incomplete_services

    candidates = [
        piece for piece in pieces
        if piece.get("responsible_employee_id") == employee
        and piece.get("piece_id") and piece.get("order_number")
        and piece.get("received_at")
        and piece.get("supplier_dispatch_status") == "received"
        and not piece.get("experiment_archived_at")
        and piece.get("status") != "cancelled"
        and piece.get("assembly_status") != "ready"
        and not _preparation_incomplete_services(piece)
    ]
    numbers = sorted({piece["order_number"] for piece in candidates})
    eligible = set()
    for start in range(0, len(numbers), 500):
        orders = await db["unified_orders"].find(
            {"user_id": owner, "order_number": {"$in": numbers[start:start + 500]}},
            {"_id": 0, "order_number": 1, "order_status": 1, "order_status_slug": 1,
             "raw_by_source.salla_direct.status": 1, "raw_by_source.salla_direct.status_slug": 1},
        ).to_list(None)
        eligible.update(row["order_number"] for row in orders if supplier_status(row) == "in_progress")
    return {piece["piece_id"] for piece in candidates if piece["order_number"] in eligible}
