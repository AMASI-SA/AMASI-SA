"""One current-work policy for staff lists and the installed courier reader.

Keep contradictory native assignments available for explicit review. This read
never revokes an assignment, confirms delivery, posts a fee or moves customer cash.
"""
from collections import defaultdict

from fastapi import HTTPException

MAX_CURRENT = 5000
MAX_DRIVERS = 100


async def read_current_work(db, owner, *, driver_id=None):
    from store_delivery_handover_routes import ASSIGNMENTS
    from store_delivery_driver_app_routes import _enrich_assignments_with_order_state

    query = {'user_id': owner, 'active': True, 'status': {'$in': ['assigned', 'out_for_delivery']}}
    if driver_id:
        query['driver_id'] = driver_id
    candidates = await db[ASSIGNMENTS].find(query, {'_id': 0, 'user_id': 0}).sort(
        'assigned_at', -1).to_list(length=MAX_CURRENT + 1)
    groups = defaultdict(list)
    identifiers = set()
    for row in candidates:
        identifier, driver = row.get('id'), row.get('driver_id')
        if not identifier or identifier in identifiers or not driver:
            raise HTTPException(503, detail={'code': 'driver_current_assignment_identity_unavailable'})
        identifiers.add(identifier)
        groups[driver].append(row)
    if len(candidates) > MAX_CURRENT or len(groups) > MAX_DRIVERS:
        raise HTTPException(503, detail={'code': 'driver_current_assignment_read_capacity'})

    visible = []
    for driver, rows in groups.items():
        # Reuse the actual courier home/search policy, including an unresolved
        # original completion. Do not create a second carrier/status predicate.
        eligible = await _enrich_assignments_with_order_state(
            db, owner, rows, current_only=True, driver_id=driver)
        for row in eligible:
            # Restart payloads belong to the original courier actor. Staff need
            # the pending state, never that actor's replay payload or token.
            row = dict(row)
            pending = row.pop('pending_delivery_completion', None)
            if pending:
                row['completion_pending_verification'] = True
            visible.append(row)
    by_id = {row['id']: row for row in visible}
    visible = [by_id[row['id']] for row in candidates if row['id'] in by_id]
    review = [{'assignment_id': row['id'], 'driver_id': row['driver_id'],
               'order_id': row.get('order_id'), 'order_number': row.get('order_number'),
               'recorded_status': row.get('status'), 'reason': 'current_source_or_carrier_mismatch'}
              for row in candidates if row['id'] not in by_id]
    return visible, review
