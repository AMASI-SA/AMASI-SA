import { useEffect, useRef, useState } from 'react';
import { operationalApi as api, messageFor, requestId } from './api';
import { visibleOperationalRead } from './visibleOperationalRead';

const hash = /^[a-f0-9]{64}$/;
const money = /^\d+\.\d{2}$/;
const cashCents = value => {
    if (!/^\d+(?:\.\d{1,2})?$/.test(value)) return NaN;
    const [whole, decimal = ''] = value.split('.');
    const result = Number(whole) * 100 + Number(decimal.padEnd(2, '0'));
    return Number.isSafeInteger(result) && result > 0 && result <= 100000000 ? result : NaN;
};
const cashReviewMatches = (value, body) => {
    const requested = new Map((body.cash_collections || []).map(row => [row.order_number, row.amount]));
    const items = value.cash_items || [];
    if (!Array.isArray(items) || new Set(items.map(row => row.order_number)).size !== items.length
        || items.some(row => !row.order_id || requested.get(row.order_number) !== row.amount
            || !money.test(row.amount) || !['available', 'pending_reconciliation', 'applied'].includes(row.state))
        || value.can_confirm && items.length !== requested.size) return false;
    const available = items.filter(row => row.state === 'available');
    const total = available.reduce((sum, row) => sum + cashCents(row.amount), 0);
    return value.cash_effect === (total / 100).toFixed(2)
        && (!requested.size || value.cashbox_effect === '0.00' && value.cash_count === available.length);
};

export default function DriverDeliveryAdoption({ sessionScope }) {
    const [open, setOpen] = useState(false), [drivers, setDrivers] = useState([]);
    const [driver, setDriver] = useState(''), [numbers, setNumbers] = useState('');
    const [kind, setKind] = useState('missing_driver');
    const [amount, setAmount] = useState(''), [createdFrom, setCreatedFrom] = useState('');
    const [reference, setReference] = useState(''), [confirmed, setConfirmed] = useState(false);
    const [cashRows, setCashRows] = useState([]), [cashConfirmed, setCashConfirmed] = useState(false);
    const [result, setResult] = useState(null), [busy, setBusy] = useState(false), [notice, setNotice] = useState('');
    const identity = useRef({ scope: sessionScope, generation: 0 });
    const cleanup = useRef(null), lane = useRef({}), lock = useRef(false), pending = useRef(null);
    if (identity.current.scope !== sessionScope) identity.current = { scope: sessionScope, generation: identity.current.generation + 1 };
    useEffect(() => {
        cleanup.current?.(); pending.current = null; lock.current = false;
        setOpen(false); setDrivers([]); setDriver(''); setNumbers(''); setAmount(''); setCreatedFrom('');
        setReference(''); setConfirmed(false); setResult(null); setNotice(''); setBusy(false);
        setCashRows([]); setCashConfirmed(false);
        setKind('missing_driver');
        return () => { identity.current.generation += 1; cleanup.current?.(); };
    }, [sessionScope]);
    const current = expected => expected.scope === identity.current.scope && expected.generation === identity.current.generation;
    const read = (operation, accept) => {
        if (lock.current || !hash.test(sessionScope || '')) return;
        const expected = { ...identity.current };
        cleanup.current?.(); lock.current = true; setBusy(true); setNotice('');
        cleanup.current = visibleOperationalRead(operation, {
            onData: value => { if (current(expected)) accept(value); },
            onError: error => { if (current(expected)) setNotice(messageFor(error)); },
            onEnd: () => { if (current(expected)) { lock.current = false; setBusy(false); } },
        }, lane.current);
    };
    const toggle = () => {
        if (busy) return;
        setOpen(value => !value);
        if (!open) read(config => api.entities('store_driver', config), value => setDrivers(value.items || []));
    };
    const edit = setter => event => {
        setter(event.target.value); setResult(null); setConfirmed(false); pending.current = null; setNotice('');
        setCashConfirmed(false);
    };
    const invalidateCash = () => { setResult(null); setConfirmed(false); pending.current = null; setNotice(''); };
    const editCash = (index, field) => event => {
        const value = event.target.value;
        setCashRows(rows => rows.map((row, i) => i === index ? { ...row, [field]: value } : row));
        setCashConfirmed(false); invalidateCash();
    };
    const selection = () => ({ order_numbers: numbers.trim().split(/[\s,،]+/).filter(Boolean).sort(),
        driver_id: driver, amount, created_from: createdFrom, expected_session_scope: sessionScope, visible: true,
        ...(kind === 'existing_assignment' ? {adoption_kind: kind} : {}),
        ...(cashRows.length ? {cash_collections: cashRows.map(row => ({order_number: row.order_number.trim(),
            amount: Number.isFinite(cashCents(row.amount.trim())) ? (cashCents(row.amount.trim()) / 100).toFixed(2) : row.amount.trim(),
            physical_collection_confirmed: cashConfirmed, not_remitted: cashConfirmed}))
            .sort((a, b) => a.order_number.localeCompare(b.order_number))} : {}) });
    const preview = () => {
        const body = selection();
        if (!body.order_numbers.length || body.order_numbers.length > 50 || new Set(body.order_numbers).size !== body.order_numbers.length) {
            setNotice('اختر من طلب واحد إلى 50 طلبًا دون تكرار.'); return;
        }
        const cash = body.cash_collections || [];
        if (cash.length && (!cashConfirmed || new Set(cash.map(row => row.order_number)).size !== cash.length
            || cash.some(row => !body.order_numbers.includes(row.order_number) || !/^\d{1,30}$/.test(row.order_number)
                || !Number.isFinite(cashCents(row.amount))))) {
            setNotice('حدد الطلبات والمبالغ المحصلة دون تكرار، وأكد أنها حصلت فعليًا ولم تورد بعد.'); return;
        }
        setResult(null); setConfirmed(false); pending.current = null;
        read(config => api.previewDriverAdoption(body, config), value => {
            if (value.session_scope !== sessionScope || !hash.test(value.preview_hash || '')
                || value.driver_id !== driver || !money.test(value.fee_total || '')
                || (value.adoption_kind || 'missing_driver') !== kind
                || !cashReviewMatches(value, body) || value.opening_change !== '0.00'
                || !Array.isArray(value.items) || !Array.isArray(value.issues)) throw new Error('invalid review');
            setResult(value);
        });
    };
    const save = async () => {
        if (lock.current || !result?.can_confirm || result.session_scope !== sessionScope || !confirmed
            || cashRows.length > 0 && !cashConfirmed || reference.trim().length < 3) return;
        const expected = { ...identity.current };
        const body = { ...selection(), expected_preview_hash: result.preview_hash,
            evidence_ref: reference.trim(), confirm_delivery_fee_and_previous_payments: true };
        const fingerprint = JSON.stringify(body);
        if (pending.current?.fingerprint !== fingerprint) pending.current = { fingerprint, id: requestId() };
        lock.current = true; setBusy(true); setNotice('');
        try {
            const saved = await api.confirmDriverAdoption({ ...body, request_id: pending.current.id });
            if (!current(expected)) return;
            if (saved.ok !== true || saved.session_scope !== sessionScope) throw new Error('invalid saved review');
            setNotice(cashRows.length ? 'حُفظ اعتماد التوصيلات والأجرة والتحصيل المحدد. يطبق بعد مطابقة المصادر؛ التوريد يسجل عند الاستلام الفعلي.'
                : 'حُفظ اعتماد التوصيلات والأجرة. يحتاج تطبيقه إلى مطابقة المصادر؛ التحصيل والتوريد يبقيان مستقلين.');
            setResult(null); setConfirmed(false);
        } catch (error) { if (current(expected)) setNotice(messageFor(error)); }
        finally { if (current(expected)) { lock.current = false; setBusy(false); } }
    };
    return <section>
        <button type="button" onClick={toggle} disabled={busy}>اعتماد توصيلات وأجور سابقة</button>
        {open && <div className="op-card">
            <p>اختر الموصل الذي سلّم الطلبات فعليًا وأجرته، ثم راجع الافتتاح والسدادات السابقة. يبقى التحصيل والتوريد بحاجة إلى دليلهما المستقل.</p>
            <label>نوع المراجعة<select aria-label="نوع مراجعة التوصيل" value={kind} disabled={busy} onChange={event => {
                setKind(event.target.value); setCashRows([]); setCashConfirmed(false); invalidateCash();
            }}><option value="missing_driver">توصيل سابق بلا موصل محفوظ</option>
                <option value="existing_assignment">أجرة مفقودة بإسناد محفوظ</option></select></label>
            {kind === 'existing_assignment' && <p>يجب أن يطابق الموصل والأجرة الإسناد الأصلي للتوصيل السابق.</p>}
            <label>الموصل<select aria-label="الموصل الفعلي" value={driver} onChange={edit(setDriver)} disabled={busy}>
                <option value="">اختر الموصل</option>{drivers.filter(d => d.ready !== false).map(d => <option key={d.id} value={d.id}>{d.name}</option>)}
            </select></label>
            <label>أرقام الطلبات<textarea aria-label="أرقام الطلبات" value={numbers} onChange={edit(setNumbers)} disabled={busy} /></label>
            <label>أجرة التوصيلة بالريال<input aria-label="أجرة التوصيلة" inputMode="decimal" value={amount} onChange={edit(setAmount)} disabled={busy} /></label>
            <label>الطلبات المنشأة من<input aria-label="بداية إنشاء الطلبات" type="date" value={createdFrom} onChange={edit(setCreatedFrom)} disabled={busy} /></label>
            {kind === 'missing_driver' && <div>
                <button type="button" disabled={busy || cashRows.length >= 10} onClick={() => {
                    setCashRows(rows => [...rows, {order_number: '', amount: ''}]); setCashConfirmed(false); invalidateCash();
                }}>إضافة تحصيل نقدي غير مورّد</button>
                {cashRows.map((row, index) => <div key={index}>
                    <label>رقم طلب التحصيل<input aria-label={`رقم طلب التحصيل ${index + 1}`} value={row.order_number} onChange={editCash(index, 'order_number')} disabled={busy} /></label>
                    <label>المبلغ المحصل بالريال<input aria-label={`المبلغ المحصل ${index + 1}`} inputMode="decimal" value={row.amount} onChange={editCash(index, 'amount')} disabled={busy} /></label>
                    <button type="button" disabled={busy} onClick={() => {
                        setCashRows(rows => rows.filter((_, i) => i !== index)); setCashConfirmed(false); invalidateCash();
                    }}>إزالة التحصيل</button>
                </div>)}
                {cashRows.length > 0 && <label><input type="checkbox" aria-label="تأكيد التحصيل وعدم التوريد" checked={cashConfirmed}
                    disabled={busy} onChange={event => {setCashConfirmed(event.target.checked); invalidateCash();}} />أؤكد أن الموصل حصل هذه المبالغ نقدًا ولم يوردها حتى وقت هذه المراجعة.</label>}
            </div>}
            <button type="button" disabled={busy || !driver || !amount || !createdFrom || !numbers.trim()} onClick={preview}>معاينة التوصيلات والأجرة</button>
            {result && <div>
                <p>الموصل: {result.driver_name} · {kind === 'existing_assignment' ? 'الأجور الجديدة' : 'التوصيلات الجديدة'}: {result.new_count} · إجمالي الأجرة: <bdi>{result.fee_total} ريال</bdi></p>
                <p>{result.collection_note}</p>
                {result.cash_items?.length > 0 && <div>
                    <p>التحصيل الجديد بعهدة الموصل: <bdi>{result.cash_effect} ريال</bdi> · التوريد المسجل بهذه المراجعة: <bdi>{result.cashbox_effect} ريال</bdi></p>
                    <ul>{result.cash_items.map(item => <li key={item.order_id}>تحصيل الطلب {item.order_number} · {item.amount} ريال · {item.state === 'available' ? 'للاعتماد' : 'اعتماد محفوظ سابقًا'}</li>)}</ul>
                </div>}
                <ul>{result.items.map(item => <li key={item.order_id}>الطلب {item.order_number} · {item.amount} ريال · {item.state === 'available' ? 'مؤهل للاعتماد' : 'اعتماد محفوظ سابقًا'}</li>)}</ul>
                <p>الافتتاحات وتسويات الرصيد السابقة:</p><ul>{result.openings?.map(row => <li key={row.id}>
                    {row.kind === 'correction' && 'تسوية رصيد موثقة · '}{row.amount} {row.currency} · {row.direction === 'for_party' ? 'له' : 'عليه'}
                    {row.kind === 'correction' && <p>{row.note}{row.reference && ` · ${row.reference}`}</p>}
                </li>)}</ul>
                <p>السدادات السابقة:</p><ul>{result.payouts?.map(row => <li key={row.id}>{row.amount} {row.currency}</li>)}</ul>
                {result.issues.map((issue, index) => <p role="alert" key={index}>الطلب {issue.order_number}: {issue.message}</p>)}
                {result.can_confirm && <>
                    <label>مرجع المراجعة<input aria-label="مرجع المراجعة" value={reference} onChange={event => setReference(event.target.value)} disabled={busy} /></label>
                    <label><input type="checkbox" aria-label="تأكيد التوصيل والأجرة" checked={confirmed} onChange={event => setConfirmed(event.target.checked)} disabled={busy} />أؤكد أن الموصل سلّم هذه الطلبات، وأن الأجرة لم تُحتسب ضمن الافتتاح أو السدادات السابقة.</label>
                    <button type="button" disabled={busy || !confirmed || reference.trim().length < 3} onClick={save}>حفظ اعتماد التوصيلات والأجرة</button>
                </>}
            </div>}
            {busy && <p role="status">جاري مطابقة التوصيلات…</p>}
            {notice && <p role="status">{notice}</p>}
        </div>}
    </section>;
}
