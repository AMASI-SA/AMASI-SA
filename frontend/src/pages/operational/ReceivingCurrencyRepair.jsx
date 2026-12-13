import React, {useEffect, useRef, useState} from 'react';
import {operationalApi as api, messageFor, requestId} from './api';

const hash = value => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value);
export function canRepairReceiptCurrency(plan, invoiceId) {
  return plan?.schema === 'supplier_receipt_currency_repair_v1' && plan.invoice_id === invoiceId &&
    plan.can_correct === true && plan.bank_movements_created === 0 && plan.allocations_changed === false &&
    plan.openings_changed === false && hash(plan.preview_hash) && hash(plan.source_hash) &&
    Array.isArray(plan.reasons) && plan.reasons.length === 0 && Array.isArray(plan.legs) && plan.legs.length > 0 &&
    plan.legs.every(leg => typeof leg.obligation_id === 'string' && typeof leg.receipt_id === 'string' &&
      typeof leg.piece_id === 'string' && typeof leg.component === 'string' &&
      /^(QAR|AED|KWD|BHD|OMR|USD)$/.test(leg.before_currency) && leg.after_currency === 'SAR' &&
      /^\d+\.\d{2}$/.test(leg.amount));
}

export default function ReceivingCurrencyRepair({plan, invoiceId, asOf, revision, sessionScope}) {
  const [busy, setBusy] = useState(false), [done, setDone] = useState(false), [error, setError] = useState('');
  const pending = useRef(null), saving = useRef(false), generation = useRef(0);
  useEffect(() => {
    generation.current += 1; pending.current = null; saving.current = false;
    setBusy(false); setDone(false); setError('');
    return () => { generation.current += 1; };
  }, [invoiceId, asOf, revision, sessionScope, plan?.preview_hash]);
  if (!canRepairReceiptCurrency(plan, invoiceId) || !asOf || !Number.isInteger(revision) || !sessionScope) return null;
  async function save() {
    if (saving.current || done) return;
    saving.current = true; setBusy(true); setError('');
    const token = generation.current;
    pending.current ||= {invoice_id:invoiceId, expected_as_of:asOf, expected_revision:revision,
      expected_preview_hash:plan.preview_hash, expected_session_scope:sessionScope, request_id:requestId()};
    try {
      const result = await api.repairReceivingCurrency(pending.current);
      if (generation.current !== token) return;
      if (result.ok !== true || result.invoice_id !== invoiceId || result.bank_movements_created !== 0 ||
          result.allocations_changed !== false || result.openings_changed !== false) throw new Error();
      setDone(true);
    } catch (e) {
      if (generation.current === token) setError(e.response ? messageFor(e) : 'تعذر تأكيد النتيجة. أعد التحقق من التصحيح.');
    } finally {
      if (generation.current === token) { saving.current = false; setBusy(false); }
    }
  }
  return <section aria-label="تصحيح عملة تكلفة الاستلام">
    <p>عملة فاتورة المورد هي الريال. يمكن تصحيح عملة القيد الموجود مع حفظ قيمته وتاريخه وسجل التصحيح.</p>
    <ul>{plan.legs.map(leg => <li key={leg.obligation_id}>
      <bdi>{leg.amount} {leg.before_currency}</bdi> ← <bdi>{leg.amount} SAR</bdi>
    </li>)}</ul>
    <button type="button" disabled={busy || done} onClick={save}>
      {busy ? 'جارٍ التحقق والتصحيح…' : done ? 'تم تصحيح عملة التكلفة' : error ? 'التحقق من نتيجة التصحيح' : 'تصحيح عملة التكلفة من الفاتورة'}
    </button>
    {done && <p role="status">تم التصحيح. أعد فحص فواتير الاستلام لقراءة النتيجة المحدثة.</p>}
    {error && <p role="alert">{error}</p>}
  </section>;
}
