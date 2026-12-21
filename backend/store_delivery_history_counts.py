"""Count the original driver's completed orders independently of a money snapshot."""
from fastapi import HTTPException

from store_delivery_domain import DELIVERY_STATUS_DELIVERED, normalize_text
from store_delivery_handover_routes import ASSIGNMENTS


MAX_COMPLETED_HISTORY = 5000


def _unavailable(code):
    raise HTTPException(503, detail={"code": code})


async def completed_delivery_count(db, owner, driver_id):
    # Active/current eligibility can change after delivery. It must not erase
    # a completed native assignment or import the financial opening cutoff.
    rows = await db[ASSIGNMENTS].find(
        {"user_id": owner, "driver_id": driver_id, "status": DELIVERY_STATUS_DELIVERED},
        {"_id": 0, "id": 1, "order_id": 1, "order_number": 1},
    ).to_list(length=MAX_COMPLETED_HISTORY + 1)
    if len(rows) > MAX_COMPLETED_HISTORY:
        _unavailable("driver_completed_history_read_capacity")

    assignments, numbers, order_numbers = set(), {}, {}
    identities = []
    for row in rows:
        assignment = normalize_text(row.get("id"))
        order = normalize_text(row.get("order_id"))
        number = normalize_text(row.get("order_number"))
        if not assignment or assignment in assignments or not (order or number):
            _unavailable("driver_completed_history_identity_unavailable")
        assignments.add(assignment)
        if order and number:
            if numbers.setdefault(number, order) != order or order_numbers.setdefault(order, number) != number:
                _unavailable("driver_completed_history_identity_unavailable")
        identities.append((order, number))

    # Join a sparse old record to the same proved order number instead of
    # counting an old and a current assignment as two completed services.
    completed = set()
    for order, number in identities:
        order = order or numbers.get(number)
        completed.add(("order_id", order) if order else ("order_number", number))
    return len(completed)
