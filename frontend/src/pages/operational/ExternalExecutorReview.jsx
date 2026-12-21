import { useEffect, useRef, useState } from 'react';
import { operationalApi as api, messageFor, requestId } from './api';
import { canReadOperationalPage, visibleOperationalRead } from './visibleOperationalRead';

const hash = /^[a-f0-9]{64}$/;
const matches = (value, body) => value?.session_scope === body.expected_session_scope
    && value.order_number === body.order_number && hash.test(value.preview_hash || '')
    && value.can_confirm === true && value.financial_effect === 'no_fee_cash_or_posting'
    && typeof value.order_id === 'string' && !!value.order_id
    && typeof value.before?.assignment_id === 'string' && !!value.before.assignment_id
    && typeof value.before?.driver_id === 'string' && !!value.before.driver_id
    && typeof value.after?.courier_party_id === 'string' && !!value.after.courier_party_id
    && typeof value.after?.courier_name === 'string' && !!value.after.courier_name;

export default function ExternalExecutorReview({ sessionScope }) {
    const [open, setOpen] = useState(false), [number, setNumber] = useState(''), [reason, setReason] = useState('');
    const [plan, setPlan] = useState(null), [confirmed, setConfirmed] = useState(false);
    const [busy, setBusy] = useState(false), [notice, setNotice] = useState('');
    const identity = useRef({ scope: sessionScope, generation: 0 });
    const cleanup = useRef(null), lane = useRef({}), locked = useRef(false), pending = useRef(null);
    if (identity.current.scope !== sessionScope) identity.current = { scope: sessionScope, generation: identity.current.generation + 1 };
    useEffect(() => {
        cleanup.current?.(); pending.current = null; locked.current = false;
        setOpen(false); setNumber(''); setReason(''); setPlan(null); setConfirmed(false); setBusy(false); setNotice('');
        return () => { identity.current.generation += 1; cleanup.current?.(); };
    }, [sessionScope]);
    const current = expected => expected.scope === identity.current.scope && expected.generation === identity.current.generation;
    const edit = setter => event => {
        if (locked.current || pending.current) return;
        identity.current.generation += 1; cleanup.current?.();
        setter(event.target.value); setPlan(null); setConfirmed(false); setNotice('');
    };
    const preview = () => {
        if (locked.current || pending.current || !hash.test(sessionScope || '') || !canReadOperationalPage()) return;
        const body = { order_number: number.trim(), reason: reason.trim(), expected_session_scope: sessionScope, visible: true };
        if (!/^[0-9]{1,30}$/.test(body.order_number) || body.reason.length < 3 || body.reason.length > 500) return;
        const expected = { ...identity.current };
        locked.current = true; setBusy(true); setPlan(null); setConfirmed(false); setNotice('');
        cleanup.current = visibleOperationalRead(config => api.previewExecutorReview(body, config), {
            onData: value => {
                if (!current(expected)) return;
                if (!matches(value, body)) { setNotice('تغير نطاق المعاينة؛ أعد فتح المراجعة.'); return; }
                setPlan({ value, body });
            },
            onError: error => { if (current(expected)) setNotice(messageFor(error)); },
            onPaused: () => { if (current(expected)) setNotice('توقفت المعاينة؛ أعدها عند العودة للصفحة.'); },
            onEnd: () => { if (current(expected)) { locked.current = false; setBusy(false); } },
        }, lane.current, { singleAttemptTimeoutMs: 35000, deferUntilVisible: false });
    };
    const save = async () => {
        if (locked.current || !canReadOperationalPage() || !plan || !confirmed || !matches(plan.value, plan.body)) return;
        const expected = { ...identity.current };
        if (!pending.current) pending.current = { ...plan.body, expected_preview_hash: plan.value.preview_hash,
            request_id: requestId('owner-executor-review'), physical_external_delivery_confirmed: true };
        const body = pending.current;
        locked.current = true; setBusy(true); setNotice('');
        try {
            const value = await api.confirmExecutorReview(body);
            if (!current(expected)) return;
            if (value?.ok !== true || value.session_scope !== sessionScope || value.order_id !== plan.value.order_id
                || value.order_number !== body.order_number || value.assignment_id !== plan.value.before.assignment_id
                || !hash.test(value.confirmation_id || '') || value.financial_effect !== 'no_fee_cash_or_posting') throw new Error('unverified review result');
            pending.current = null; setPlan(null); setConfirmed(false);
            setNotice('حُفظ تصحيح الإسناد وتاريخه. يظهر أثره عند مطابقة المصادر؛ لم تسجل أجرة أو تحصيل أو توريد جديد.');
        } catch (error) {
            if (!current(expected)) return;
            const status = error?.response?.status;
            if (status >= 400 && status < 500) {
                pending.current = null; setPlan(null); setConfirmed(false); setNotice(messageFor(error));
            } else setNotice('نتيجة الحفظ غير مؤكدة. تحقق بنفس العملية قبل تغيير الطلب.');
        } finally {
            if (current(expected)) { locked.current = false; setBusy(false); }
        }
    };
    const blocked = busy || !!pending.current;
    return <div className="ofp-no-print" dir="rtl">
        <button type="button" disabled={busy} onClick={() => setOpen(value => !value)}>مراجعة شركة التوصيل الفعلية</button>
        {open && <div className="op-card">
            <p>راجع الطلب الذي سلّمته شركة شحن وبقي إسناده القديم عند موصل المتجر. يتوقف التصحيح إذا وجدت أجرة أو تحصيل أو إثبات توصيل محفوظ.</p>
            <label>رقم الطلب<input aria-label="رقم طلب تصحيح الإسناد" inputMode="numeric" value={number} disabled={blocked} onChange={edit(setNumber)} /></label>
            <label>سبب التصحيح<textarea aria-label="سبب تصحيح الإسناد" value={reason} disabled={blocked} maxLength={500} onChange={edit(setReason)} /></label>
            <button type="button" disabled={blocked || !number.trim() || reason.trim().length < 3} onClick={preview}>معاينة تصحيح الإسناد</button>
            {plan && <div>
                <p>الطلب <bdi>{plan.value.order_number}</bdi> · الموصل المسند سابقًا: {plan.value.before.driver_id}</p>
                <p>شركة التوصيل المعروضة: {plan.value.after.courier_name}</p>
                <p>يبقى الإسناد الأصلي في التاريخ. لا يسجل هذا التصحيح أجرة أو تحصيلًا أو توريدًا.</p>
                <label><input type="checkbox" aria-label="تأكيد شركة التوصيل الفعلية" disabled={blocked} checked={confirmed}
                    onChange={event => setConfirmed(event.target.checked)} />أؤكد أن الشركة المعروضة هي التي سلّمت هذا الطلب فعليًا.</label>
                <button type="button" disabled={busy || !confirmed} onClick={save}>{pending.current ? 'تحقق من نتيجة الحفظ' : 'حفظ تصحيح الإسناد'}</button>
            </div>}
            {busy && <p role="status">جاري مطابقة الإسناد…</p>}
            {notice && <p role="status">{notice}</p>}
        </div>}
    </div>;
}
