import React, { useEffect, useMemo, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { Heading, Icon } from './ApprovedFinanceUI';
import { operationalMonitoringApi as api } from './operationalMonitoringApi';
import './approvedMonitoring.css';

// Category list is UI metadata, not proof that any source has been scanned.
export const MONITOR_SECTIONS = [
  ['orders', 'الطلبات', 'shopping-bag', 'طلبات تستحق قيدًا ولم يصل قيدها.'],
  ['suppliers', 'فواتير الموردين', 'file-text', 'الفواتير المعتمدة التي لم تُسجل.'],
  ['shipping', 'شركات الشحن', 'truck', 'الأجور والمستحقات والتسويات غير المسجلة.'],
  ['drivers', 'الموصلون', 'users', 'عهد التحصيل وأجور الموصلين.'],
  ['pos_receipts', 'إيصالات الشبكة', 'credit-card', 'إيصالات تنتظر الاعتماد أو الترحيل.'],
  ['cash_receipts', 'إيصالات النقد', 'banknote', 'تحصيلات نقدية لم يُستكمل مسارها.'],
  ['providers', 'منصات الدفع', 'wallet', 'المدفوعات والتسويات غير المسجلة.'],
  ['commissions', 'العمولات', 'coins', 'العمولات المستحقة غير المثبتة.'],
  ['expenses', 'المصروفات', 'receipt-text', 'مصاريف مؤكدة لم تُسجل.'],
  ['advertising', 'الإعلانات', 'megaphone', 'الإنفاق والرسوم المستحقة غير المسجلة.'],
  ['returns', 'المرتجعات', 'arrow-left-right', 'استردادات وتسويات مستحقة لم تُثبت.'],
  ['other', 'قيود أخرى', 'layers', 'باقي العمليات المستحقة للتسجيل.'],
];
const SECTIONS_BY_ID = Object.fromEntries(MONITOR_SECTIONS.map(s => [s[0], s]));
const stateLabel = {
  not_posted: 'لم يسجل قيد', posting_failed: 'فشل الترحيل',
  partial_posting: 'ترحيل جزئي', awaiting_approval: 'بانتظار الاعتماد',
  source_unavailable: 'مصدر غير متاح', needs_review: 'تحتاج مراجعة',
  unmatched_receipt: 'إيصال غير مطابق',
};
const coverageLabel = {
  complete: 'مُطابَق بالمصدر', partial: 'فحص جزئي',
  unavailable: 'المصدر غير متاح', not_connected: 'لم يُربط المصدر',
  invalid_projection: 'نتيجة فحص غير صالحة',
};
const initial = { loading: true, data: null, error: null };
const dateLabel = value => {
  if (!value) return 'لم يُفحص بعد';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? 'تاريخ غير متاح' : date.toLocaleString('ar-SA');
};
const messageForError = error => error?.response?.status === 403
  ? 'ليست لديك صلاحية قراءة إدارة المراقبة.'
  : 'تعذر قراءة نتيجة المراقبة المحفوظة. لا يعني هذا عدم وجود قيود معلقة.';

function Coverage({ meta }) {
  if (!meta) return <span className="monitor-status">غير مفحوص</span>;
  return <span className="monitor-status" data-coverage={meta.coverage}>
    {coverageLabel[meta.coverage] || 'حالة غير معلومة'}
  </span>;
}

function SectionCard({ entry, meta, onOpen }) {
  const [id, title, icon, description] = entry;
  const known = meta?.coverage === 'complete' && Number.isSafeInteger(meta?.count);
  return <button type="button" className="monitor-category panel" onClick={() => onOpen(id)}
    data-testid={'monitor-category-' + id}>
    <span className="monitor-category-top"><Icon name={icon}/><strong>{title}</strong><Icon name="chevron-left"/></span>
    <small>{description}</small>
    <span className="monitor-category-bottom">
      <Coverage meta={meta}/>
      <b aria-label={known ? meta.count + ' عنصرًا معلقًا' : 'عدد غير معروف'}>
        {known ? meta.count.toLocaleString('ar-SA') : '—'}
      </b>
    </span>
  </button>;
}

function Results({ selected, data, error, loading, onRetry, offset, onPage }) {
  const meta = data;
  const rows = Array.isArray(meta?.items) ? meta.items : [];
  return <section className="panel sheet monitor-results" data-testid="monitor-results">
    <div className="section-head">
      <h2>العمليات المعلقة — {selected[1]}</h2>
      <button type="button" className="textbtn" onClick={onRetry}>إعادة قراءة النتائج المحفوظة</button>
    </div>
    {loading ? <p role="status">جارٍ قراءة نتائج المراقبة المحفوظة…</p>
      : error ? <p role="alert" className="note">{messageForError(error)}</p>
      : <>
        <div className="monitor-coverage-line">
          <Coverage meta={meta}/>
          <span>آخر فحص: {dateLabel(meta?.scanned_at)}</span>
        </div>
        {meta?.coverage !== 'complete' && <p className="note" role="status">
          {meta?.coverage === 'partial'
            ? 'الفحص جزئي. العناصر الظاهرة موثقة، لكن العدد الإجمالي غير معروف.'
            : 'لم تجهز بيانات هذا المصدر للمراقبة بعد. عدم ظهور سجلات لا يعني أن القيود مكتملة.'}
        </p>}
        {meta?.coverage === 'complete' && meta.count === 0 && <p className="empty">
          لم تُكتشف قيود معلقة ضمن نطاق الفحص المثبت بتاريخ أعلاه.
        </p>}
        {rows.length > 0 && <div className="monitor-table-wrap">
          <table className="monitor-table"><thead><tr>
            <th>المرجع</th><th>العملية</th><th>المشكلة</th><th>الحالة</th><th>أثر القيد</th>
          </tr></thead><tbody>{rows.map((item, index) =>
            <tr key={(item.source_id || 'row') + ':' + index}>
              <td><bdi>{item.reference || item.source_id}</bdi></td>
              <td>{item.source_type || 'عملية مالية'}</td>
              <td>{item.reason_label || item.reason_code || 'لم يُحدد السبب'}</td>
              <td>{stateLabel[item.status] || 'غير معروف'}</td>
              <td>{item.recorded_effect_id
                ? <bdi>{item.recorded_effect_id}</bdi>
                : item.expected_effect || 'لم يُثبت الأثر'}</td>
            </tr>)}</tbody></table>
        </div>}
        {rows.length > 0 && <div className="monitor-pagination">
          <button type="button" disabled={offset === 0} onClick={() => onPage(Math.max(0, offset - 25))}>السابق</button>
          <span>من {offset + 1} إلى {offset + rows.length}</span>
          <button type="button" disabled={meta?.next_offset == null}
            onClick={() => onPage(meta.next_offset)}>التالي</button>
        </div>}
      </>}
  </section>;
}

export default function ApprovedMonitoringCenter() {
  const [params, setParams] = useSearchParams();
  const requested = params.get('section');
  const selected = SECTIONS_BY_ID[requested] || null;
  const [overview, setOverview] = useState(initial);
  const [result, setResult] = useState(initial);
  const [offset, setOffset] = useState(0);
  const [reload, setReload] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    setOverview(initial);
    api.overview(controller.signal).then(data => {
      if (!controller.signal.aborted) setOverview({ loading: false, data, error: null });
    }).catch(error => {
      if (!controller.signal.aborted) setOverview({ loading: false, data: null, error });
    });
    return () => controller.abort();
  }, [reload]);

  useEffect(() => {
    if (!selected) { setResult({ loading: false, data: null, error: null }); return; }
    const controller = new AbortController();
    setResult(initial);
    api.section(selected[0], offset, controller.signal).then(data => {
      if (!controller.signal.aborted) setResult({ loading: false, data, error: null });
    }).catch(error => {
      if (!controller.signal.aborted) setResult({ loading: false, data: null, error });
    });
    return () => controller.abort();
  }, [selected?.[0], offset, reload]);

  const byId = useMemo(() => Object.fromEntries((overview.data?.categories || [])
    .map(item => [item.category, item])), [overview.data]);

  const select = category => {
    const next = new URLSearchParams(params);
    if (category) next.set('section', category);
    else next.delete('section');
    next.set('view', 'monitor');
    setOffset(0);
    setParams(next);
  };

  return <div className="monitor-page" data-testid="operational-monitor-page">
    <Heading title="إدارة المراقبة المحاسبية"
      subtitle="تكتشف القيود التي لم تُسجل، دون تغيير مسار تسجيل الأرصدة التشغيلية."/>
    <div className="monitor-intro">
      <Icon name="shield-check"/>
      <p>هذه الصفحة مستقلة عن تقارير الأرصدة. تقرأ نتائج فحص محفوظة فقط؛ ولا تُنشئ قيودًا أو تحدّث الأرصدة أو تعيد الترحيل تلقائيًا.</p>
    </div>
    {overview.error && <p role="alert" className="note">{messageForError(overview.error)}</p>}
    {overview.loading && <p role="status">جارٍ قراءة ملخص المراقبة…</p>}
    {selected && <div className="monitor-breadcrumb">
      <button type="button" onClick={() => select(null)}>جميع أقسام المراقبة</button>
      <Icon name="chevron-left"/><strong>{selected[1]}</strong>
    </div>}
    {!selected ? <div className="monitor-grid" data-testid="monitor-sections">
      {MONITOR_SECTIONS.map(entry => <SectionCard key={entry[0]} entry={entry}
        meta={byId[entry[0]]} onOpen={select}/>)}
    </div> : <Results selected={selected} data={result.data} error={result.error}
      loading={result.loading} onRetry={() => setReload(n => n + 1)}
      offset={offset} onPage={setOffset}/>}
    <p className="monitor-footer">العدد «—» يعني أن مصدر هذا القسم لم يقدّم فحصًا مكتملًا، وليس صفر قيود مفقودة.</p>
  </div>;
}
