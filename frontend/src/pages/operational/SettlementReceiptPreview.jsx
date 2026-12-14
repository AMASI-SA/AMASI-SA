import React, { useEffect, useState } from 'react';
import { operationalMonitoringApi as api } from './operationalMonitoringApi';

// This component is mounted ONLY inside the saved "settlements" category.
// No source read takes place until the owner explicitly clicks the button.
// A preview never replaces the saved category results or posts a journal.
const statusText = {
  needs_review: 'تحتاج مراجعة',
  source_unavailable: 'المصدر غير متاح',
  pending_settlement: 'بانتظار التسوية',
};
const first = { offset: 0, digest: null, revision: 0 };
const idle = { loading: false, data: null, error: null };

export default function SettlementReceiptPreview() {
  const [opened, setOpened] = useState(false);
  const [target, setTarget] = useState(first);
  const [read, setRead] = useState(idle);

  useEffect(() => {
    if (!opened) return undefined;
    const controller = new AbortController();
    setRead({ loading: true, data: null, error: null });
    api.receiptPreview(target.offset, target.digest, controller.signal)
      .then(data => {
        if (!controller.signal.aborted) setRead({ loading: false, data, error: null });
      })
      .catch(error => {
        if (!controller.signal.aborted) setRead({ loading: false, data: null, error });
      });
    return () => controller.abort();
  }, [opened, target.offset, target.digest, target.revision]);

  const start = () => {
    setOpened(true);
    setTarget(current => ({ offset: 0, digest: null, revision: current.revision + 1 }));
  };
  const data = read.data;
  // Fail closed on inconsistent source evidence. One incomplete page is NOT
  // proof that all source receipts were matched or that money was posted.
  const valid = data?.enabled === true && data?.status === 'page_inspected'
    && data?.coverage === 'partial' && data?.count == null
    && data?.financial_posting_performed === false
    && data?.source_full_inventory_verified === false
    && data?.eligible_for_independent_category_publication === false
    && data?.source_reads_performed === true
    && Array.isArray(data?.findings)
    && Number.isSafeInteger(data?.inspected_receipts)
    && data.inspected_receipts >= 0 && data.inspected_receipts <= 25
    && Number.isSafeInteger(data?.observed_count)
    && data.observed_count === data.findings.length
    && data.observed_count <= data.inspected_receipts
    && Number.isSafeInteger(data?.page_offset)
    && data.page_offset === target.offset
    && /^[a-f0-9]{64}$/.test(data?.manifest_digest || '')
    && ((data?.has_more === false && data?.next_offset == null)
      || (data?.has_more === true && Number.isSafeInteger(data?.next_offset)
        && data.next_offset === target.offset + data.inspected_receipts
        && data.next_offset > target.offset && data.next_offset < 512));
  const rows = valid ? data.findings : [];

  const changePage = offset => {
    if (!valid || !Number.isSafeInteger(offset) || offset < 0
        || !/^[a-f0-9]{64}$/.test(data.manifest_digest || '')) return;
    setTarget(current => ({ ...current, offset, digest: data.manifest_digest }));
  };

  return <section className="panel sheet monitor-receipt-preview"
    aria-label="معاينة سندات قبض منصات الدفع" data-testid="monitor-receipt-preview">
    <div className="section-head">
      <h2>معاينة سندات قبض منصات الدفع</h2>
      <button type="button" className="textbtn" onClick={start} disabled={read.loading}
        data-testid="monitor-receipt-preview-start">
        {opened ? 'بدء معاينة جديدة' : 'معاينة سندات القبض'}
      </button>
    </div>
    <p className="monitor-source-disclaimer">
      معاينة مستقلة للمالك، لا تغيّر النتائج المحفوظة أعلاه ولا تسجّل أو تعيد ترحيل أي قيد.
      تعرض حتى 25 سندًا في الصفحة؛ الفحص الجزئي لا يثبت مطابقة جميع سندات المتجر.
    </p>
    {!opened ? <p className="note">لن تبدأ قراءة سندات القبض حتى تختار «معاينة سندات القبض».</p>
      : read.loading ? <p role="status">جارٍ التحقق من سندات القبض المحفوظة…</p>
      : read.error ? <p role="alert" className="note">
          {read.error?.response?.status === 403
            ? 'معاينة سندات القبض مخصصة للمالك المخوّل فقط.'
            : 'تعذرت قراءة المعاينة. لا يعني ذلك عدم وجود سندات أو قيود معلّقة.'}
        </p>
      : !valid ? <p role="status" className="note">
          {data?.enabled === false
            ? 'معاينة سندات القبض غير مفعّلة بعد في خادم ميزان. النتائج المحفوظة أعلاه لا تتغير.'
            : 'مصدر السندات غير مكتمل أو تغيّر خلال الفحص. أعد المعاينة من البداية؛ لا يمكن اعتماد نتيجة جزئية.'}
        </p>
      : <>
        <div className="monitor-coverage-line">
          <span className="monitor-status" data-coverage="partial">فحص جزئي فقط</span>
          <span>سندات فُحصت في هذه الصفحة: {data.inspected_receipts.toLocaleString('ar-SA')}</span>
          <span>استثناءات مرصودة في هذه الصفحة: {data.observed_count.toLocaleString('ar-SA')}</span>
        </div>
        {rows.length === 0 ? <p className="note">
          لا توجد استثناءات مرصودة في هذه الصفحة فقط؛ لا يعني ذلك اكتمال التسويات.
        </p> : <div className="monitor-table-wrap">
          <table className="monitor-table"><thead><tr>
            <th>مرجع السند</th><th>المبلغ المثبت</th><th>سبب المراجعة</th><th>الحالة</th>
          </tr></thead><tbody>{rows.map(row => <tr key={row.source_id}>
            <td><bdi>{row.reference}</bdi></td>
            <td><bdi>{row.amount == null ? 'غير مثبت' :
              row.amount + (row.currency === 'SAR' ? ' ر.س' : ' ' + (row.currency || ''))}</bdi></td>
            <td>{row.reason_label || row.reason_code || 'يتطلب تحققًا من المصدر'}</td>
            <td>{statusText[row.status] || 'غير مؤكد'}</td>
          </tr>)}</tbody></table>
        </div>}
        <div className="monitor-pagination" aria-label="صفحات معاينة سندات القبض">
          <button type="button" disabled={read.loading || target.offset === 0}
            onClick={() => changePage(Math.max(0, target.offset - 25))}>السابق</button>
          <span>الصفحة {Math.floor(target.offset / 25) + 1}</span>
          <button type="button" disabled={read.loading || data.next_offset == null}
            onClick={() => changePage(data.next_offset)}>التالي</button>
        </div>
        {data.has_more && <p className="note" role="status">
          توجد سندات في صفحات أخرى؛ لم يكتمل نطاق العرض الحالي.
        </p>}
      </>}
  </section>;
}
