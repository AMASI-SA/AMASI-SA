"""Owner-only, source-bound and idempotent repair through the existing state CAS."""
from operational_balance_service import active_gate
from operational_balance_store import audit, check_authorization, digest, fail, mutate, now, remember, replay
from operational_receipt_currency_repair import apply_correction
from operational_supplier_invoice_preview import supplier_invoice_preview


async def _owner(db, owner, actor):
    user = await db.users.find_one({'id': actor}, {'_id': 0, 'role': 1, 'disabled': 1, 'is_active': 1, 'deleted_at': 1})
    if (actor != owner or not user or user.get('role') != 'owner' or user.get('disabled')
            or user.get('deleted_at') or user.get('is_active') is False):
        fail('supplier_currency_owner_required', 'تصحيح عملة التكلفة متاح للمالك فقط', 403)
    await check_authorization()


async def _fresh_plan(db, owner, payload):
    result = await supplier_invoice_preview(db, owner, invoice_id=payload['invoice_id'],
        expected_as_of=payload['expected_as_of'], expected_revision=payload['expected_revision'])
    plan = result.get('currency_repair') or {}
    if not plan.get('can_correct') or plan.get('preview_hash') != payload['expected_preview_hash']:
        fail('supplier_currency_preview_stale', 'تغير دليل الفاتورة أو تخصيص السداد؛ أعد فحصها')
    return plan


async def correct(db, owner, actor, payload, *, clock=None):
    await _owner(db, owner, actor)
    if payload.get('expected_session_scope') != digest([owner, actor]):
        fail('operational_actor_scope_changed', 'تغير الحساب؛ أعد فتح الصفحة', 403)
    stamp, action = clock or now(), 'repair_supplier_receipt_currency:' + actor
    admitted = {}

    async def change(state):
        await _owner(db, owner, actor)
        await active_gate(db, owner, state)
        old = replay(state, action, payload)
        if old is not None:
            return old
        if state.get('revision') != payload['expected_revision']:
            fail('supplier_currency_preview_stale', 'تغيرت اللقطة؛ أعد فحص الفاتورة')
        plan = await _fresh_plan(db, owner, payload)
        try:
            record = apply_correction(state, plan, actor=actor, stamp=stamp)
        except (ValueError, KeyError, TypeError):
            fail('supplier_currency_preview_stale', 'تغير القيد؛ أعد فحص الفاتورة')
        await _owner(db, owner, actor)
        await active_gate(db, owner, state)
        audit(state, actor, 'repair_supplier_receipt_currency', record['before'], record['after'],
              'تصحيح عملة تكلفة الاستلام من فاتورة المورد المعتمدة مع حفظ أصل الدليل والسداد',
              'approved_supplier_receipt_currency_repair', stamp)
        result = dict(ok=True, invoice_id=payload['invoice_id'], bank_movements_created=0,
                      allocations_changed=False, openings_changed=False)
        remember(state, action, payload, result)
        admitted['hash'] = plan['source_hash']
        return result

    async def recheck(before, after):
        await _owner(db, owner, actor)
        await active_gate(db, owner, before)
        if admitted:
            plan = await _fresh_plan(db, owner, payload)
            if plan['source_hash'] != admitted['hash']:
                fail('supplier_currency_preview_stale', 'تغير مصدر الاستلام؛ أعد فحص الفاتورة')

    return await mutate(db, owner, change, threaded_preparation=True, before_commit=recheck)
