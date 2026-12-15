"""Durable receipt accounting after the employee's fast saved acknowledgement."""
import asyncio
import logging

from operational_driver_review_store import EVENTS
from operational_manual_receipt_review import POLICY, process_one

_log = logging.getLogger(__name__)


async def ensure_indexes(db):
    await db[EVENTS].create_index([('approval_policy', 1), ('posting_status', 1), ('at', 1)],
                                name='manual_receipt_post_queue_v1')


async def run_once(db, *, limit=3):
    rows = await db[EVENTS].find({'approval_policy': POLICY, 'decision': 'approved', 'posting_status': 'queued'},
                               {'_id': 1, 'user_id': 1}).sort('at', 1).limit(limit).to_list(limit)
    completed = 0
    for row in rows:
        try:
            await process_one(db, owner=row['user_id'], event_id=row['_id'])
            completed += 1
        except asyncio.CancelledError:
            raise
        except Exception:
            # The durable queued decision remains recoverable by this or a
            # different replica after a restart; no customer rows are logged.
            _log.warning('manual_receipt_post_retry')
    return {'found': len(rows), 'completed': completed}


async def start_worker(db):
    async def loop():
        while True:
            try:
                await ensure_indexes(db)
                break
            except asyncio.CancelledError:
                raise
            except Exception:
                _log.warning('manual_receipt_queue_index_retry')
                await asyncio.sleep(10)
        while True:
            try:
                result = await run_once(db)
                await asyncio.sleep(0.5 if result['found'] else 3)
            except asyncio.CancelledError:
                raise
            except Exception:
                _log.warning('manual_receipt_queue_retry')
                await asyncio.sleep(10)
    return asyncio.create_task(loop(), name='manual-receipt-accounting')
