import { useEffect, useRef, useState } from 'react';
import { operationalApi as api, messageFor, requestId } from './api';
import { visibleOperationalRead } from './visibleOperationalRead';

const hash = /^[a-f0-9]{64}$/;
const money = /^\d+\.\d{2}$/;

export default function DriverDeliveryAdoption({ sessionScope }) {
    const [open, setOpen] = useState(false), [drivers, setDrivers] = useState([]);
    const [driver, setDriver] = useState(''), [numbers, setNumbers] = useState('');
    const [amount, setAmount] = useState(''), [createdFrom, setCreatedFrom] = useState('');
    const [reference, setReference] = useState(''), [confirmed, setConfirmed] = useState(false);
    const [result, setResult] = useState(null), [busy, setBusy] = useState(false), [notice, setNotice] = useState('');
    const identity = useRef({ scope: sessionScope, generation: 0 });
    const cleanup = useRef(null), lane = useRef({}), lock = useRef(false), pending = useRef(null);
    if (identity.current.scope !== sessionScope) identity.current = { scope: sessionScope, generation: identity.current.generation + 1 };
    useEffect(() => {
        cleanup.current?.(); pending.current = null; lock.current = false;
        setOpen(false); setDrivers([]); setDriver(''); setNumbers(''); setAmount(''); setCreatedFrom('');
        setReference(''); setConfirmed(false); setResult(null); setNotice(''); setBusy(false);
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
    };
    const selection = () => ({ order_numbers: numbers.trim().split(/[\s,،]+/).filter(Boolean).sort(),
        driver_id: driver, amount, created_from: createdFrom, expected_session_scope: sessionScope, visible: true });
    const preview = () => {
        const body = selection();
        if (!body.order_numbers.length || body.order_numbers.length > 50 || new Set(body.order_numbers).size !== body.order_numbers.length) {
            setNotice('اختر من طلب واحد إلى 50 طلبًا دون تكرار.'); return;
        }
        setResult(null); setConfirmed(false); pending.current = null;
        read(config => api.previewDriverAdoption(body, config), value => {
            if (value.session_scope !== sessionScope || !hash.test(value.preview_hash || '')
                || value.driver_id !== driver || !money.test(value.fee_total || '')
                || value.cash_effect !== '0.00' || value.opening_change !== '0.00'
                || !Array.isArray(value.items) || !Array.isArray(value.issues)) throw new Error('invalid review');
            setResult(value);
        });
    };
    const save = async () => {
        if (lock.current || !result?.can_confirm || result.session_scope !== sessionScope || !confirmed || reference.trim().length < 3) return;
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
            setNotice('حُفظ اعتماد التوصيلات والأجرة. يحتاج تطبيقه إلى مطابقة المصادر؛ التحصيل والتوريد يبقيان مستقلين.');
            setResult(null); setConfirmed(false);
        } catch (error) { if (current(expected)) setNotice(messageFor(error)); }
        finally { if (current(expected)) { lock.current = false; setBusy(false); } }
    };
    return <section>
        <button type="button" onClick={toggle} disabled={busy}>اعتماد توصيلات سابقة بلا موصل</button>
        {open && <div className="op-card">
            <p>اختر الموصل الذي سلّم الطلبات فعليًا وأجرته، ثم راجع الافتتاح والسدادات السابقة. يبقى التحصيل والتوريد بحاجة إلى دليلهما المستقل.</p>
            <label>الموصل<select aria-label="الموصل الفعلي" value={driver} onChange={edit(setDriver)} disabled={busy}>
                <option value="">اختر الموصل</option>{drivers.filter(d => d.ready !== false).map(d => <option key={d.id} value={d.id}>{d.name}</option>)}
            </select></label>
            <label>أرقام الطلبات<textarea aria-label="أرقام الطلبات" value={numbers} onChange={edit(setNumbers)} disabled={busy} /></label>
            <label>أجرة التوصيلة بالريال<input aria-label="أجرة التوصيلة" inputMode="decimal" value={amount} onChange={edit(setAmount)} disabled={busy} /></label>
            <label>الطلبات المنشأة من<input aria-label="بداية إنشاء الطلبات" type="date" value={createdFrom} onChange={edit(setCreatedFrom)} disabled={busy} /></label>
            <button type="button" disabled={busy || !driver || !amount || !createdFrom || !numbers.trim()} onClick={preview}>معاينة التوصيلات والأجرة</button>
            {result && <div>
                <p>الموصل: {result.driver_name} · التوصيلات الجديدة: {result.new_count} · إجمالي الأجرة: <bdi>{result.fee_total} ريال</bdi></p>
                <p>{result.collection_note}</p>
                <ul>{result.items.map(item => <li key={item.order_id}>الطلب {item.order_number} · {item.amount} ريال · {item.state === 'available' ? 'مؤهل للاعتماد' : 'اعتماد محفوظ سابقًا'}</li>)}</ul>
                <p>افتتاحات الموصل:</p><ul>{result.openings?.map(row => <li key={row.id}>{row.amount} {row.currency} · {row.direction === 'for_party' ? 'له' : 'عليه'}</li>)}</ul>
                <p>السدادات السابقة:</p><ul>{result.payouts?.map(row => <li key={row.id}>{row.amount} {row.currency}</li>)}</ul>
                {result.issues.map((issue, index) => <p role="alert" key={index}>الطلب {issue.order_number}: {issue.message}</p>)}
                {result.can_confirm && <>
                    <label>مرجع المراجعة<input aria-label="مرجع المراجعة" value={reference} onChange={event => setReference(event.target.value)} disabled={busy} /></label>
                    <label><input type="checkbox" checked={confirmed} onChange={event => setConfirmed(event.target.checked)} disabled={busy} />أؤكد أن الموصل سلّم هذه الطلبات، وأن الأجرة لم تُحتسب ضمن الافتتاح أو السدادات السابقة.</label>
                    <button type="button" disabled={busy || !confirmed || reference.trim().length < 3} onClick={save}>حفظ اعتماد التوصيلات والأجرة</button>
                </>}
            </div>}
            {busy && <p role="status">جاري مطابقة التوصيلات…</p>}
            {notice && <p role="status">{notice}</p>}
        </div>}
    </section>;
}
