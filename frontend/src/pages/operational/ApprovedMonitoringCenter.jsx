import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { Heading, Icon } from './ApprovedFinanceUI';
import { operationalMonitoringApi as api } from './operationalMonitoringApi';
import SettlementReceiptPreview from './SettlementReceiptPreview';
import http from '../../lib/api';
import { demandRead } from '../../lib/demandRead';
import PaymentFeeReview from './ApprovedMonitoringCenterFeeReview';
import MonitoringOrderParties from './ApprovedMonitoringCenterOrderParties';
import MonitoringSavedParties from './ApprovedMonitoringCenterSavedParties';
import { useOptionalAuth } from '../../context/AuthContext';
import { authIdentity } from './simpleBalancesHooks';
import './approvedMonitoring.css';
import './ApprovedMonitoringCenterParties.css';

// Presentation taxonomy only. No category triggers a live scan on page load.
export const MONITOR_GROUPS = [
  { id: 'sales', title: 'الطلبات والاسترجاعات', items: [
    ['orders', 'الطلبات المعلقة', 'shopping-bag', 'طلبات عليها ملاحظات تحتاج مراجعة التسجيل أو دليل المصدر.'],
    ['order_payments', 'تحصيلات الطلبات', 'credit-card', 'دفعات الطلبات الجزئية أو الإضافية غير المسجلة.'],
    ['returns', 'المرتجعات الكلية والجزئية', 'arrow-left-right', 'مبالغ الاسترجاع والتعويض التي لم يكتمل إثباتها.'],
    ['refund_sources', 'استرجاعات دون حساب صرف', 'wallet', 'استرجاع تم رصده لكن لم يُحدد البنك أو المنصة التي أعادت المبلغ.'],
    ['return_shipping', 'شحن المرتجعات', 'truck', 'رسوم شحن وإعادة منتجات مستحقة ولم تُثبت.'],
  ]},
  { id: 'suppliers', title: 'الموردون والمخزون', items: [
    ['suppliers', 'فواتير الموردين', 'file-text', 'فواتير معتمدة لم يُسجل قيدها.'],
    ['supplier_payments', 'سداد الموردين', 'hand-coins', 'سداد معتمد لم يُقفل مستحق المورد.'],
    ['inventory', 'المخزون والتكلفة', 'package-check', 'حركات الاستلام وتكلفة المبيعات التي تستوجب قيدًا.'],
  ]},
  { id: 'shipping', title: 'شركات الشحن والموصلون', items: [
    ['shipping', 'شركات الشحن المعلقة', 'truck', 'طلبات عليها ملاحظات في أجور الشحن والتحصيل والتسويات.'],
    ['drivers', 'التواصيل المعلقة', 'users', 'طلبات عليها ملاحظات في عهد الموصلين وتحصيلاتهم ومستحقاتهم.'],
    ['driver_receipts', 'إيصالات الموصلين غير المعتمدة', 'receipt-text', 'إيصالات شبكة أو كاش بانتظار اعتماد المسؤول.'],
  ]},
  { id: 'payments', title: 'التحصيلات والمنصات والتسويات', items: [
    ['pos_receipts', 'إيصالات الشبكة', 'credit-card', 'الإيصالات التي تحتاج اعتمادًا أو إثبات وصول البنك.'],
    ['cash_receipts', 'إيصالات النقد', 'banknote', 'المبالغ المقبوضة دون استكمال تسجيلها.'],
    ['providers', 'منصات الدفع', 'wallet', 'طلبات عليها ملاحظات في مدفوعات المنصات واسترداداتها.'],
    ['gateway_fees', 'رسوم بوابات الدفع', 'coins', 'العمولات الفعلية والرسوم المحسومة ولم تُثبت.'],
    ['settlements', 'التسويات والكشوف', 'list-checks', 'كشف معتمد لم تُطابق أو تُرحّل حركاته المستحقة.'],
    ['bank_transfers', 'التحويلات البنكية', 'landmark', 'طلبات عليها ملاحظات في ربط الحوالات بالحساب الصحيح.'],
  ]},
  { id: 'obligations', title: 'الالتزامات والمصروفات', items: [
    ['commissions', 'العمولات', 'coins', 'عمولات بيع وشحن وموصلين مستحقة لم تُثبت.'],
    ['expenses', 'المصروفات', 'receipt-text', 'صرفيات ومصاريف معتمدة دون قيودها.'],
    ['advertising', 'الإعلانات', 'megaphone', 'صرف إعلاني وتمويل حسابات لم يُثبت محاسبيًا.'],
    ['payroll', 'الرواتب', 'users', 'استحقاقات الرواتب والمكافآت غير المسجلة.'],
    ['custody', 'العهد والسلف', 'hand-coins', 'عهد ومصروفات عهد وسلف غير مثبتة.'],
  ]},
  { id: 'control', title: 'الضرائب والفروقات والقيود الأخرى', items: [
    ['taxes', 'الضرائب', 'file-text', 'ضريبة مستحقة أو تسوية ضريبية غير مسجلة.'],
    ['fx', 'فروقات العملات', 'coins', 'فروق صرف مثبتة تستوجب قيدًا ولم تسجل.'],
    ['other', 'قيود وتسويات أخرى', 'layers', 'باقي القيود المستحقة التي لا تنتمي للأقسام السابقة.'],
  ]},
];
export const MONITOR_SECTIONS = MONITOR_GROUPS.flatMap(group => group.items);
const SECTIONS_BY_ID = Object.fromEntries(MONITOR_SECTIONS.map(s => [s[0], s]));
const NATIVE_ORDER_REVIEWS = { orders: undefined, providers: 'provider', shipping: 'courier', drivers: 'store_driver', bank_transfers: 'bank' };

const EXISTING_REVIEW_ROUTES = {
  orders: ['/operational-balances?view=monitor&review=orders', 'فتح طلبات الأرصدة التي تحتاج مراجعة'],
  providers: ['/operational-balances?view=monitor&review=orders', 'فتح مراجعة طلبات منصات الدفع'],
  driver_receipts: ['/operational-balances?view=reviews', 'فتح مراجعة تحصيلات الموصلين'],
  pos_receipts: ['/operational-balances?view=reviews', 'فتح مراجعة الإيصالات'],
  shipping: ['/operational-balances/shipping-review', 'فتح مراجعة أجور الشحن'],
  suppliers: ['/operational-balances?view=parties', 'فتح حسابات الموردين'],
};

const stateLabel = {
  not_posted: 'لم يسجل قيد', posting_failed: 'فشل الترحيل',
  partial_posting: 'ترحيل جزئي', awaiting_approval: 'بانتظار الاعتماد',
  source_unavailable: 'مصدر غير متاح', needs_review: 'تحتاج مراجعة',
  unmatched_receipt: 'إيصال غير مطابق', awaiting_account_source: 'حدد حساب الصرف',
  awaiting_execution: 'بانتظار التنفيذ', pending_settlement: 'بانتظار التسوية',
};
const coverageLabel = {
  complete: 'مُطابَق بالمصدر', partial: 'فحص جزئي',
  unavailable: 'نتيجة الفحص غير متاحة', not_connected: 'لا توجد نتيجة محفوظة',
  invalid_projection: 'نتيجة فحص غير صالحة',
  generation_changed: 'تغيرت نتيجة الفحص', generation_required: 'أعد فتح نتائج الفحص',
};
const initial = { loading: true, data: null, error: null };
const dateLabel = value => {
  if (!value) return 'لا يوجد فحص محفوظ';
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

function SectionCard({ entry, meta, onOpen, active = false, nativeReview = false, reviewMeta }) {
  const [id, title, icon, description] = entry;
  const reviewCount = Number.isSafeInteger(reviewMeta?.available) && reviewMeta.available >= 0 ? reviewMeta.available : null;
  const count = !nativeReview && reviewCount === 0 && reviewMeta?.unattributed_note_count > 0 ? null : reviewCount;
  return <button type="button"
    className={'monitor-category' + (active ? ' monitor-category-active' : '')}
    onClick={() => onOpen(id)} aria-current={active ? 'page' : undefined}
    title={description} data-testid={'monitor-category-' + id}>
    <span className="monitor-category-top">
      <Icon name={icon}/><strong>{title}</strong>
    </span>
    <span className="monitor-category-count"
      aria-label={nativeReview ? count == null ? 'عدد الطلبات التي عليها ملاحظات غير معروف' : count + ' طلبًا عليه ملاحظات في لقطة التحقق'
        : count == null ? 'عدد المستندات التي عليها ملاحظات غير معروف' : count + ' مستندًا عليه ملاحظات في الفحص المحفوظ'}>
      <b>{count == null ? '—' : count.toLocaleString('ar-SA')}</b>
      {count != null && <small>عليها ملاحظات</small>}
      {!nativeReview && reviewMeta?.unattributed_note_count > 0 && <small>توجد ملاحظات لم تُربط بجهة</small>}
    </span>
  </button>;
}

function Results({ selected, data, error, loading, onRetry, offset, onPage }) {
  const meta = data;
  const rows = Array.isArray(meta?.items) ? meta.items : [];
  const canPage = typeof meta?.generation === 'string' && /^[0-9a-f]{64}$/.test(meta.generation);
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
          {['generation_changed', 'generation_required'].includes(meta?.coverage)
            ? 'تغير الفحص المحفوظ أو انتهى ارتباط الصفحة به. أعد قراءة النتائج المحفوظة للبدء من الصفحة الأولى.'
            : meta?.coverage === 'partial'
            ? 'الفحص جزئي. العناصر الظاهرة موثقة، لكن العدد الإجمالي غير معروف.'
            : 'لا توجد نتيجة فحص محفوظة متاحة لهذا القسم. هذا لا يثبت انقطاع ربط المصدر، ولا يعني اكتمال القيود.'}
        </p>}
        {meta?.coverage === 'complete' && meta.count === 0 && <p className="empty">
          لم تُكتشف قيود معلقة ضمن نطاق الفحص المثبت بتاريخ أعلاه.
        </p>}
        {rows.length > 0 && <div className="monitor-table-wrap">
          <table className="monitor-table"><thead><tr>
            <th>المرجع</th><th>العملية</th><th>المبلغ</th>
            {['returns','refund_sources'].includes(selected[0]) && <th>نوع الاسترجاع</th>}
            {['returns','refund_sources'].includes(selected[0]) && <th>الحساب الذي صُرف منه</th>}
            <th>المشكلة</th><th>الحالة</th><th>أثر القيد</th>
          </tr></thead><tbody>{rows.map((item, index) =>
            <tr key={(item.case_id || item.source_id || 'row') + ':' + index}>
              <td><bdi>{item.reference || item.source_id}</bdi>
                {item.refund_reference && <small>مرجع الاسترجاع: <bdi>{item.refund_reference}</bdi></small>}</td>
              <td>{item.source_type || 'عملية مالية'}</td>
              <td><bdi>{item.amount == null ? '—' : item.amount + ' ' + (item.currency === 'SAR' ? 'ر.س' : item.currency || '')}</bdi></td>
              {['returns','refund_sources'].includes(selected[0]) && <td>{
                item.refund_scope === 'partial' ? 'جزئي' : item.refund_scope === 'full' ? 'كامل' : 'غير مثبت'
              }</td>}
              {['returns','refund_sources'].includes(selected[0]) && <td>{
                item.refund_source_label ||
                (item.refund_source_type && item.refund_source_id
                  ? item.refund_source_type === 'bank' ? 'بنك مسجل' : 'منصة مسجلة'
                  : 'لم يُحدد بعد')
              }</td>}
              <td>{item.reason_label || item.reason_code || 'لم يُحدد السبب'}</td>
              <td>{stateLabel[item.status] || 'غير معروف'}</td>
              <td>{item.recorded_effect_id
                ? <bdi>{item.recorded_effect_id}</bdi>
                : item.expected_effect || 'لم يُثبت الأثر'}</td>
            </tr>)}</tbody></table>
        </div>}
        {EXISTING_REVIEW_ROUTES[selected[0]] && <p className="monitor-refund-advice">
          لمعالجة المشكلة استخدم صفحة المراجعة الحالية، دون إنشاء مسار ترحيل إضافي.
          <Link to={EXISTING_REVIEW_ROUTES[selected[0]][0]}>{EXISTING_REVIEW_ROUTES[selected[0]][1]}</Link>
        </p>}
        {['returns', 'refund_sources'].includes(selected[0]) && <p className="monitor-refund-advice">
          تحديد مصدر الصرف يحتاج مستندًا فعليًا من البنك أو منصة الدفع، وليس طريقة الدفع الأصلية للطلب.
          <Link to="/operational-balances?view=refund">افتح مسار تسجيل الاسترجاع الموجود في ميزان</Link>
          ؛ عرض المراقبة لا يُنشئ قيدًا.
        </p>}
        {rows.length > 0 && <div className="monitor-pagination">
          <button type="button" disabled={offset === 0 || !canPage} onClick={() => onPage(Math.max(0, offset - 25))}>السابق</button>
          <span>من {offset + 1} إلى {offset + rows.length}</span>
          <button type="button" disabled={meta?.next_offset == null || !canPage}
            onClick={() => onPage(meta.next_offset)}>التالي</button>
        </div>}
      </>}
  </section>;
}

/**
 * Original Salla order-list gaps are separate saved source observations.
 * They do NOT replace the signed payment inbox monitor or prove due journals.
 * Only mounted when the owner explicitly opens the orders monitor category.
 */
function OriginalSallaSourceGaps() {
  const [read, setRead] = useState(initial);
  const [version, setVersion] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setRead(initial);
    api.nativeSallaGaps(controller.signal).then(data => {
      if (!controller.signal.aborted) setRead({ loading: false, data, error: null });
    }).catch(error => {
      if (!controller.signal.aborted) setRead({ loading: false, data: null, error });
    });
    return () => controller.abort();
  }, [version]);
  const meta = read.data;
  const rows = Array.isArray(meta?.items) ? meta.items : [];
  const valid = meta?.coverage === 'partial';
  return <section className="panel sheet monitor-native-salla" data-testid="monitor-original-salla-source-gaps">
    <div className="section-head">
      <h2>طلبات سلة التي لم تصل إلى ميزان</h2>
      <button type="button" className="textbtn" onClick={() => setVersion(n => n + 1)}>
        إعادة قراءة نتائج المصدر المحفوظة
      </button>
    </div>
    <p className="monitor-source-disclaimer">
      هذه مقارنة بين قائمة طلبات سلة المحفوظة وبيانات مصدر الطلبات بميزان.
      عدم وجود طلب في ميزان ليس دليلًا كافيًا أنه مدفوع أو يستحق قيدًا.
      هذه الصفحة لا تشغّل فحص سلة الحي ولا تُنشئ أي قيد.
    </p>
    {read.loading ? <p role="status">جارٍ فتح نتائج سلة المحفوظة…</p> : read.error
      ? <p role="alert" className="note">{messageForError(read.error)}</p>
      : !valid ? <p className="note" role="status">
        {meta?.coverage === 'invalid_projection'
          ? 'نتيجة مصدر سلة المحفوظة غير صالحة؛ لم تُعتمد أي حالات.'
          : 'لم تُحفظ بعد نتيجة صالحة لفحص طلبات سلة الأصلية. لا يعني ذلك اكتمال الطلبات.'}
      </p>
      : <>
        <p className="monitor-coverage-line">
          <span className="monitor-status" data-coverage="partial">فحص جزئي فقط</span>
          <span>آخر قراءة: {dateLabel(meta.as_of)}</span>
          <span>{meta.observed_count?.toLocaleString('ar-SA') || '٠'} حالات مرصودة من النوافذ المحفوظة، الإجمالي غير معروف</span>
        </p>
        {rows.length ? <div className="monitor-table-wrap">
          <table className="monitor-table"><thead><tr>
            <th>رقم الطلب في سلة</th><th>نوع المشكلة</th><th>حالة المراجعة</th>
          </tr></thead><tbody>{rows.map(item => <tr key={item.source_id}>
            <td><bdi>{item.reference}</bdi></td>
            <td>{item.reason_label}</td>
            <td>مطابقة مصدر الطلب، لا قيد مالي مؤكد</td>
          </tr>)}</tbody></table>
        </div> : <p className="note">لا توجد حالات مرصودة داخل النوافذ المحفوظة فقط؛ بقية الطلبات لم يثبت اكتمال فحصها.</p>}
        {(meta.more_items || meta.more_audits) &&
          <p className="note" role="status">توجد نتائج أخرى خارج حدود العرض. هذا ليس كشفًا كاملًا لجميع طلبات سلة.</p>}
      </>}
  </section>;
}

function FeeComparison({ from, to }) {
  const today = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Riyadh' }).format(new Date());
  const valid = value => /^\d{4}-\d{2}-\d{2}$/.test(value || '');
  const [start, setStart] = useState(valid(from) ? from : today);
  const [end, setEnd] = useState(valid(to) ? to : valid(from) ? from : today);
  const [request, setRequest] = useState(null);
  const [result, setResult] = useState(null);
  useEffect(() => {
    if (!request) return;
    const controller = new AbortController();
    const { signal } = controller;
    const query = new URLSearchParams({ from_date: request.start, to_date: request.end });
    demandRead(network => http.get('/dashboard-v2/cards/executive?' + query.toString(), {
      ...network, params: { demand: true }, timeout: 60000,
    }), { signal }, { maxWaitMs: 120000 }).then(data => {
      if (signal.aborted) return;
      if (data?.range?.from_date !== request.start || data?.range?.to_date !== request.end ||
          !data?.payment_fee_authority) throw new Error('unavailable');
      setResult({ authority: data.payment_fee_authority });
    }).catch(() => { if (!signal.aborted) setResult({ error: true }); });
    return () => controller.abort();
  }, [request]);
  const reset = () => { setRequest(null); setResult(null); };
  return <section className="panel sheet" style={{ minWidth: 0, padding: 12 }} data-testid="fee-comparison">
    <h3>فروقات رسوم الدفع</h3>
    <p>جميع طرق الدفع في الفترة حسب تقرير الأرباح. هذه المقارنة لا تسجّل أي قيد أو استرداد.</p>
    <form style={{ display: 'flex', flexWrap: 'wrap', gap: 12, alignItems: 'center' }}
      onSubmit={event => { event.preventDefault(); setResult(null); setRequest({ start, end }); }}>
      <label>من <input type="date" required value={start} max={end} onChange={event => { reset(); setStart(event.target.value); }}/></label>
      <label>إلى <input type="date" required value={end} min={start} onChange={event => { reset(); setEnd(event.target.value); }}/></label>
      <button className="rounded-lg bg-emerald-800 px-3 py-2 text-white" type="submit"
        disabled={Boolean(request && !result) || !start || !end || start > end}>عرض الفروقات</button>
    </form>
    {request && !result && <p role="status">جارٍ قراءة تقرير الأرباح…</p>}
    {request && result?.error && <p role="alert">تعذرت قراءة تقرير الفترة. راجع صلاحية لوحة الأرباح أو أعد المحاولة.</p>}
    {request && result?.authority && <PaymentFeeReview authority={result.authority}/>}
  </section>;
}

export default function ApprovedMonitoringCenter(props = {}) {
  const auth = useOptionalAuth(), identity = authIdentity(auth);
  return <MonitoringCenterBody key={JSON.stringify([identity, props.sessionScope, props.permissionVersion])}
    actorId={auth?.user?.id} sessionScope={props.sessionScope} permissionVersion={props.permissionVersion}/>;
}

function MonitoringCenterBody({ sessionScope, permissionVersion, actorId } = {}) {
  const [params, setParams] = useSearchParams();
  const requested = params.get('section');
  const selected = SECTIONS_BY_ID[requested] || null;
  const isSourcePanel = Boolean(selected && ['orders', 'settlements'].includes(selected[0])
    && params.get('detail') === 'source');
  const nativeReview = Boolean(selected && Object.hasOwn(NATIVE_ORDER_REVIEWS, selected[0]));
  const isPartyReview = Boolean(selected && !isSourcePanel && params.get('detail') !== 'incidents');
  const isNativeReview = nativeReview && isPartyReview;
  const [nativeSummaries, setNativeSummaries] = useState({});
  const onNativeSummary = useCallback(data => setNativeSummaries(previous => ({ ...previous, [requested]: data })), [requested]);
  const [overview, setOverview] = useState(initial);
  const [result, setResult] = useState(initial);
  const [page, setPage] = useState({ category: null, offset: 0, generation: null });
  const [reload, setReload] = useState(0);
  const category = selected?.[0];
  const offset = page.category === category ? page.offset : 0;
  const generation = page.category === category ? page.generation : null;
  const requestKey = selected && !isSourcePanel && !isPartyReview
    ? JSON.stringify([category, offset, generation, reload]) : null;
  // Never paint the previous category/page while the next effect starts.
  const visibleResult = result.requestKey === requestKey ? result : initial;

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
    // Read the currently displayed saved section only. Opening a native
    // source panel must not start a hidden saved-results fetch.
    if (!selected || isSourcePanel || isPartyReview) {
      setResult({ loading: false, data: null, error: null });
      return;
    }
    const controller = new AbortController();
    setResult({ ...initial, requestKey });
    const request = generation
      ? api.section(category, offset, controller.signal, generation)
      : api.section(category, offset, controller.signal);
    request.then(data => {
      if (!controller.signal.aborted) setResult({ loading: false, data, error: null, requestKey });
    }).catch(error => {
      if (!controller.signal.aborted) setResult({ loading: false, data: null, error, requestKey });
    });
    return () => controller.abort();
  }, [selected, category, isSourcePanel, isPartyReview, offset, generation, requestKey]);

  const byId = useMemo(() => Object.fromEntries((overview.data?.categories || [])
    .map(item => [item.category, item])), [overview.data]);

  const select = category => {
    const next = new URLSearchParams(params);
    if (category && SECTIONS_BY_ID[category]) next.set('section', category);
    else next.delete('section');
    next.delete('detail');
    next.set('view', 'monitor');
    setParams(next);
  };
  const setDetail = detail => {
    if (!selected) return;
    const next = new URLSearchParams(params);
    if (detail === 'source') next.set('detail', 'source');
    else if (detail === 'incidents') next.set('detail', 'incidents');
    else next.delete('detail');
    setParams(next);
  };

  return <div className="monitor-page" data-testid="operational-monitor-page">
    <Heading title="إدارة المراقبة المحاسبية"
      subtitle="كل قسم مستقل لعرض القيود والعمليات التي تحتاج مراجعة، دون تغيير تسجيل الأرصدة."/>
    <div className="monitor-intro">
      <Icon name="shield-check"/>
      <p>المراقبة تعرض النتائج المحفوظة فقط. لا تُنشئ قيودًا أو تُحدّث الأرصدة أو تعيد الترحيل تلقائيًا.</p>
    </div>
    {overview.error && <p role="alert" className="note">{messageForError(overview.error)}</p>}
    {overview.loading && <p role="status">جارٍ قراءة ملخص المراقبة…</p>}

    <div className="monitor-workspace">
      <aside className="monitor-sidebar" aria-label="أقسام المراقبة" data-testid="monitor-sections">
        <div className="monitor-sidebar-head">
          <strong>أقسام المراقبة</strong>
          <small>اختر قسمًا لعرض عملياته فقط</small>
        </div>
        <nav className="monitor-sidebar-scroll" aria-label="التنقل بين أقسام المراقبة">
          {MONITOR_GROUPS.map(group => <section className="monitor-nav-group"
            key={group.id} aria-label={group.title}>
            <h2 className="monitor-group-title">{group.title}</h2>
            <div className="monitor-nav-items">{group.items.map(entry =>
              <SectionCard key={entry[0]} entry={entry} meta={byId[entry[0]]}
                nativeReview={Object.hasOwn(NATIVE_ORDER_REVIEWS, entry[0])}
                reviewMeta={(actorId ? nativeSummaries[entry[0]]?.actor_id === actorId
                  : nativeSummaries[entry[0]]?.session_scope === sessionScope
                    && nativeSummaries[entry[0]]?.permission_version === permissionVersion) ? nativeSummaries[entry[0]] : null}
                active={selected?.[0] === entry[0]} onOpen={select}/>)}</div>
          </section>)}
        </nav>
      </aside>

      <div className="monitor-content">
        <div className="monitor-mobile-navigation">
          <label htmlFor="monitor-mobile-section">القسم الذي تريد مراقبته</label>
          <select id="monitor-mobile-section" data-testid="monitor-mobile-select"
            value={selected?.[0] || ''} onChange={event => select(event.target.value)}
            aria-label="اختر قسم المراقبة">
            <option value="">اختر قسم المراقبة</option>
            {MONITOR_GROUPS.map(group => <optgroup key={group.id} label={group.title}>
              {group.items.map(([id, title]) => <option value={id} key={id}>{title}</option>)}
            </optgroup>)}
          </select>
        </div>
        {!selected ? <section className="panel sheet monitor-empty-category"
            data-testid="monitor-empty-category">
          <Icon name="list-checks"/>
          <h2>اختر القسم الذي تريد متابعته</h2>
          <p>الطلبات المعلقة، التواصيل، الموردون، التسويات وغيرها؛ كل قسم له صفحة نتائج مستقلة.</p>
          <p>العدد «—» يعني أن ملاحظات الجهات لم تُقرأ بعد أو أن نتيجتها غير متاحة. افتح القسم لعرض عدد الطلبات أو المستندات التي عليها ملاحظات.</p>
        </section> : <>
          <div className="monitor-section-heading">
            <div>
              <small>إدارة المراقبة / {MONITOR_GROUPS.find(group =>
                group.items.some(item => item[0] === selected[0]))?.title}</small>
              <h2>{selected[1]}</h2>
              <p>{selected[3]}</p>
            </div>
            {nativeReview ? <span className="monitor-status">ملاحظات لقطة الأرصدة</span> : <Coverage meta={byId[selected[0]]}/>}
          </div>
          {selected[0] === 'gateway_fees' && <FeeComparison key={params.toString()} from={params.get('from')} to={params.get('to')}/>}
          <div
              className="monitor-detail-tabs" aria-label="طريقة عرض القسم">
            <button type="button" aria-pressed={isPartyReview}
              data-testid="monitor-tab-parties" className={isPartyReview ? 'monitor-detail-active' : ''}
              onClick={() => setDetail('parties')}>الملاحظات حسب الجهة</button>
            <button type="button" aria-pressed={!isSourcePanel && !isPartyReview}
              data-testid="monitor-tab-saved"
              className={!isSourcePanel && !isPartyReview ? 'monitor-detail-active' : ''}
              onClick={() => setDetail('incidents')}>ملاحظات المصدر المحفوظة</button>
            {['orders', 'settlements'].includes(selected[0]) && <button type="button" aria-pressed={isSourcePanel}
              data-testid="monitor-tab-source"
              className={isSourcePanel ? 'monitor-detail-active' : ''}
              onClick={() => setDetail('source')}>
              {selected[0] === 'orders' ? 'طلبات سلة التي لم تصل' : 'معاينة سندات القبض'}
            </button>}
          </div>
          {isNativeReview && <MonitoringOrderParties key={category} sessionScope={sessionScope} actorId={actorId}
            permissionVersion={permissionVersion} category={category}
            reviewKind={NATIVE_ORDER_REVIEWS[category]} onSummary={onNativeSummary}/>}
          {isPartyReview && !nativeReview && <MonitoringSavedParties key={category} category={category}
            sessionScope={sessionScope} actorId={actorId} permissionVersion={permissionVersion} onSummary={onNativeSummary}/>}
          {!isSourcePanel && !isPartyReview && <Results selected={selected} data={visibleResult.data}
            error={visibleResult.error} loading={visibleResult.loading}
            onRetry={() => {
              setPage({ category, offset: 0, generation: null });
              setReload(n => n + 1);
            }} offset={offset} onPage={nextOffset => setPage({
              category, offset: nextOffset, generation: visibleResult.data?.generation,
            })}/>}
          {isSourcePanel && selected[0] === 'orders' && <OriginalSallaSourceGaps/>}
          {isSourcePanel && selected[0] === 'settlements' && <SettlementReceiptPreview/>}
        </>}
      </div>
    </div>
    <p className="monitor-footer">كل قسم يعرض نتائج فحصه فقط، والنتائج الجزئية لا تثبت اكتمال تسجيل جميع القيود.</p>
  </div>;
}
