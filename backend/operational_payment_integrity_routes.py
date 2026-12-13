"""Owner-only revision-bound inspection. No sync, refresh, posting or mutation."""
import asyncio
from fastapi import Depends, Query, Request, Response
import pymongo
from pymongo.errors import PyMongoError

from operational_balance_archive import ArchiveError, SNAPSHOT, MAX_SNAPSHOT_BSON, unpack_financial_snapshot
from operational_balance_store import STATES, fail
from operational_financial_activity_runtime import prepare_in_thread
from operational_payment_snapshot_integrity import IntegrityLimit, audit_payment_snapshot
from operational_state_pages import FORMAT_PROJECTION, read_view, storage_fields
from operational_visible_report_read import run_visible_report_read

FIELDS = ('openings', 'movements', 'customer_collections', 'payment_event_evidence_inbox',
          'payment_evidence_review_inbox', 'engine.facts', 'engine.obligations')
PROJECTION = dict.fromkeys(('_id', 'owner_id', 'revision', 'engine.as_of', SNAPSHOT, *FIELDS), 1)
MAX_PROJECTED_PAGED_BYTES = 2 * MAX_SNAPSHOT_BSON


def incomplete(reason, revision, stamp=None):
    return {'scope': 'saved_operational_snapshot_only', 'status': 'incomplete', 'reason': reason,
            'revision': revision, 'snapshot_as_of': stamp, 'counts': None, 'issues': None,
            'enumeration_complete': False, 'external_payment_completeness_verified': False,
            'canonical_receipts': None, 'preservation': None, 'safe_for_automatic_posting': False}


def changed():
    fail('operational_payment_snapshot_changed', 'تغيّرت نسخة الأرصدة أثناء القراءة؛ أعد الفحص', 409)


async def read_integrity(db, owner, *, expected_revision=None):
    scope = {'_id': owner, 'owner_id': owner}
    header = await db[STATES].find_one(scope, {'revision': 1, **FORMAT_PROJECTION})
    if header is None:
        if expected_revision is not None:
            changed()
        return incomplete('snapshot_missing', None)
    rev = header.get('revision')
    if (header.get('_id') != owner or header.get('owner_id') != owner
            or type(rev) is not int or rev < 0):
        raise ArchiveError('invalid operational integrity header')
    if expected_revision is not None and rev != expected_revision:
        changed()
    fields = storage_fields(owner, header)
    if sum(fields[key]['size'] for key in FIELDS if key in fields) > MAX_PROJECTED_PAGED_BYTES:
        result = incomplete('projected_state_byte_limit', rev)
    else:
        state = await read_view(db, {**scope, 'revision': rev}, PROJECTION)
        if state is None:
            changed()
        if state.get('_id') != owner or state.get('owner_id') != owner or state.get('revision') != rev:
            raise ArchiveError('invalid operational integrity view')
        state = await prepare_in_thread(unpack_financial_snapshot, state, selected={'facts','obligations'})
        try:
            result = await prepare_in_thread(audit_payment_snapshot, state)
        except IntegrityLimit as exc:
            result = incomplete(str(exc), rev, state.get('engine', {}).get('as_of'))
    if not await db[STATES].find_one({**scope, 'revision': rev}, {'_id': 1}):
        changed()
    return result


def attach_payment_integrity_routes(router, db, current_user, scope):
    @router.get("/payment-events/integrity-preview")
    async def payment_integrity_preview(request: Request, response: Response, user=Depends(current_user),
                                        expected_revision: int | None = Query(default=None, ge=0)):
        response.headers['Cache-Control'] = 'no-store, private'

        async def owner_scope():
            actor, owner, _ = await scope(db, user, "reports")
            if actor.get("role") != "owner" or actor.get("id") != owner:
                fail("operational_payment_integrity_owner_required",
                     "مراجعة سلامة القيود متاحة للمالك فقط", 403)
            return owner

        async def preview():
            owner = await owner_scope()
            try:
                with pymongo.timeout(10):
                    async with asyncio.timeout(12):
                        result = await read_integrity(db, owner, expected_revision=expected_revision)
            except (ArchiveError, ValueError, TypeError, ArithmeticError):
                fail('operational_payment_integrity_snapshot_invalid', 'تعذر التحقق من سلامة نسخة الأرصدة', 503)
            except (TimeoutError, PyMongoError):
                fail('operational_payment_integrity_unavailable', 'تعذرت قراءة نسخة الأرصدة كاملة', 503)
            if await owner_scope() != owner:
                fail("operational_actor_scope_changed", "تغير ارتباط الحساب؛ أعد فتح الصفحة", 403)
            return result

        return await run_visible_report_read(request, preview)

    return router
