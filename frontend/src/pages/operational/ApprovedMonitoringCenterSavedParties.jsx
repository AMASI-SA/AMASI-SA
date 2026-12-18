import React, { useEffect, useState } from 'react';
import { operationalMonitoringApi as api } from './operationalMonitoringApi';
import { useBalanceRead } from './simpleBalancesHooks';

const integer = value => Number.isSafeInteger(value) && value >= 0;
const hex = value => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value);
const label = { order: 'طلب', invoice: 'فاتورة', receipt: 'إيصال', payment: 'سداد',
  statement: 'كشف', salary: 'استحقاق راتب', advance: 'سلفة', movement: 'حركة',
  period: 'فترة مطابقة', event: 'عملية', return: 'مرتجع', asset: 'أصل',
  stock_order: 'أمر مخزون', piece: 'قطعة', source_case: 'حالة مصدر' };
const valid = (data, scope, category, actorId) => data && hex(data.session_scope)
  && (actorId ? data.actor_id === actorId : data.session_scope === scope) && data.category === category
  && data.source_reads_performed === false && data.financial_posting_performed === false
  && Array.isArray(data.parties) && Array.isArray(data.documents)
  && data.parties.every(p => hex(p.key) && typeof p.name === 'string' && p.name.trim()
    && integer(p.document_count) && integer(p.note_count))
  && new Set(data.parties.map(p => p.key)).size === data.parties.length
  && (!['partial', 'complete'].includes(data.coverage) || hex(data.generation)
    && integer(data.document_count) && integer(data.note_count) && integer(data.unattributed_note_count))
  && data.documents.length <= 25 && data.documents.every(d => hex(d.key) && label[d.kind]
    && typeof d.reference === 'string' && integer(d.note_count) && Array.isArray(d.notes)
    && d.notes.length <= 20 && d.notes.every(n => typeof n.reason_code === 'string'));

/** Group the same saved verification results; never infer a missing posting. */
export default function MonitoringSavedParties({ category, sessionScope, permissionVersion, actorId, onSummary }) {
  const [selection, setSelection] = useState(null);
  const [offset, setOffset] = useState(0);
  const scoped = hex(sessionScope) || typeof actorId === 'string' && Boolean(actorId);
  const key = JSON.stringify([category, sessionScope, permissionVersion, actorId, selection, offset]);
  const read = useBalanceRead(async ({ signal }) => {
    const data = await api.partyGroups(category, selection?.key, offset, selection?.generation, signal);
    if (!valid(data, sessionScope, category, actorId)) throw new Error('monitor_scope');
    return data;
  }, key, scoped);
  useEffect(() => {
    if (read.data) onSummary?.({ ...read.data, permission_version: permissionVersion,
      available: read.data.document_count });
  }, [read.data, onSummary, permissionVersion]);
  const data = read.data;
  const known = data && ['partial', 'complete'].includes(data.coverage);
  const open = partyKey => { setSelection({ key: partyKey, generation: data.generation }); setOffset(0); };
  const refresh = () => { setSelection(null); setOffset(0); read.reload(); };
  return <section className="panel sheet monitor-party-review" data-testid="monitor-saved-parties">
    <div className="section-head"><h2>الملاحظات حسب الجهة</h2>
      <button type="button" className="textbtn" onClick={refresh}>إعادة قراءة ملاحظات الجهات</button></div>
    {!scoped ? <p role="status">تعذر التحقق من جلسة المراقبة. أعد فتح الصفحة.</p>
      : read.error ? <p className="note" role="alert">{read.error}</p>
      : !data ? <p role="status">جارٍ قراءة ملاحظات الجهات…</p>
      : !known ? <p className="note" role="status">{['generation_changed', 'generation_required'].includes(data.coverage)
        ? 'تغيرت نتيجة الفحص. أعد قراءة ملاحظات الجهات للبدء من جديد.'
        : 'لا تتوفر نتيجة محفوظة يمكن التحقق منها لهذا القسم. العدد غير معروف.'}</p>
      : <>
        <p className="monitor-source-disclaimer">نفس ملاحظات فحص هذا القسم، مجمعة حسب الجهة. يُحسب المستند مرة واحدة لكل جهة، وتُجمع ملاحظاته تحته.</p>
        <p className="monitor-coverage-line">آخر تحقق محفوظ: <bdi>{new Date(data.scanned_at).toLocaleString('ar-SA')}</bdi>
          {data.coverage === 'partial' && ' · فحص جزئي؛ إجمالي الحالات غير معروف.'}</p>
        {!selection ? <div className="monitor-party-grid">{data.parties.map(party =>
          <button type="button" key={party.key} className="monitor-party-card"
            data-testid={'monitor-saved-party-' + party.key} onClick={() => open(party.key)}>
            <strong>{party.name}</strong><b>{party.document_count.toLocaleString('ar-SA')} مستندًا عليه ملاحظات</b>
            <span className="textbtn">عرض المستندات وأسباب الملاحظات</span>
          </button>)}
          {data.unattributed_note_count > 0 && <button type="button" className="monitor-party-card"
            data-testid="monitor-unattributed" onClick={() => open('unattributed')}>
            <strong>ملاحظات لم تُربط بجهة</strong>
            <b>{data.unattributed_note_count.toLocaleString('ar-SA')} ملاحظة</b>
            <small>لا تُحتسب كطلبات أو فواتير لجهة بعينها.</small>
          </button>}
          {!data.parties.length && !data.unattributed_note_count && <p className="empty">لم تظهر ملاحظات ضمن نطاق الفحص المحفوظ.</p>}
        </div> : <>
          <div className="section-head"><h3>{data.selected_party?.name || 'الجهة غير متاحة في هذا الفحص'}</h3>
            <button type="button" className="textbtn" onClick={() => { setSelection(null); setOffset(0); }}>جميع الجهات</button></div>
          {data.documents.map(document => <article className="monitor-document" key={document.kind + document.key}>
            <h4>{label[document.kind]}: <bdi>{document.reference}</bdi></h4>
            <ul>{document.notes.map((note, index) => <li key={index}>
              <span>{note.reason_label || note.reason_code}</span>
              {note.amount != null && <bdi> · {note.amount} {note.currency || ''}</bdi>}
            </li>)}</ul>
            {document.more_notes && <p>عُرضت أول {document.notes.length.toLocaleString('ar-SA')} ملاحظة من {document.note_count.toLocaleString('ar-SA')}؛ بقية التفاصيل متاحة في ملاحظات المصدر المحفوظة.</p>}
          </article>)}
          <div className="monitor-pagination">
            <button type="button" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - 25))}>السابق</button>
            <span>من {offset + 1} إلى {offset + data.documents.length}</span>
            <button type="button" disabled={data.next_offset == null} onClick={() => setOffset(data.next_offset)}>التالي</button>
          </div>
        </>}
        <p className="monitor-footer">وجود ملاحظة لا يعني أن أصل المبلغ غير مسجل. الحالات غير المنسوبة لجهة تبقى للمراجعة دون تخمين أو إعادة ترحيل.</p>
      </>}
  </section>;
}
