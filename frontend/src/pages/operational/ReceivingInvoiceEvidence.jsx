import React from 'react';
import PaginatedReportTable from './PaginatedReportTable';

const money = (amount, currency) => typeof amount === 'string' && /^\d+\.\d{2}$/.test(amount)
  && typeof currency === 'string' && /^[A-Z]{3}$/.test(currency) ? `${amount} ${currency}` : 'غير متاح';
const allocationLabels = {
  unallocated: 'غير مخصص', partly_allocated: 'مخصص جزئيًا',
  fully_allocated: 'مخصص بالكامل', requires_review: 'التخصيص يحتاج مراجعة',
};

export default function ReceivingInvoiceEvidence({evidence, invoiceId, asOf}) {
  if (evidence?.schema !== 'receiving_invoice_evidence_review_v1' || evidence.read_only !== true
      || evidence.posting_allowed !== false || evidence.invoice?.id !== invoiceId
      || evidence.saved_balance_as_of !== asOf || !Array.isArray(evidence.operational?.openings)
      || !Array.isArray(evidence.operational?.movements) || !Array.isArray(evidence.piece_proofs)) return null;
  const {openings, movements} = evidence.operational;
  return <details aria-label="أدلة سداد الفاتورة واستلامها">
    <summary>أدلة السداد والافتتاحي وربط القطع</summary>
    <p>وجود سداد للمورد لا يثبت سداد هذه الفاتورة. تعرض هذه القراءة التخصيصات المحفوظة، ولا تغيّر السداد أو رصيد البداية.</p>
    {typeof evidence.invoice.supplier_id === 'string' && evidence.invoice.supplier_id && <p>
      <a href={`/operational-balances?view=ledger&kind=supplier&id=${encodeURIComponent(evidence.invoice.supplier_id)}`}>عرض كشف المورد المرتبط بالفاتورة</a>
    </p>}
    {evidence.source_checks && <p>مرجع قيد الفاتورة في السجل المالي: {evidence.source_checks.has_native_invoice_contract && evidence.source_checks.has_native_journal_reference ? 'موجود؛ يلزم التحقق من السداد والتغطية' : 'غير مثبت في هذا المسار'}.</p>}
    <h4>الرصيد الافتتاحي للمورد</h4>
    {openings.length ? <div className="ofp-table-scroll"><table>
      <thead><tr><th>المرجع</th><th>المبلغ والعملة</th></tr></thead>
      <tbody>{openings.map((row,index)=><tr key={row.id || index}><td><bdi>{row.id || 'غير متاح'}</bdi></td>
        <td><bdi>{money(row.amount,row.currency)}</bdi></td></tr>)}</tbody>
    </table><p>تغطية هذه الفاتورة ضمن الافتتاحي لم تُثبت بهذه القراءة.</p></div>
      : <p>لا يوجد رصيد افتتاحي لهذا المورد ضمن السجل المقروء.</p>}
    <h4>حركات المورد والتخصيص</h4>
    {movements.length ? <PaginatedReportTable rows={movements} label="أدلة حركات سداد الفاتورة" resetKey={`${invoiceId}:${asOf}`}>{page=><div className="ofp-table-scroll"><table>
      <thead><tr><th>مرجع الحركة</th><th>نوع الحركة</th><th>تاريخ الحركة</th><th>المبلغ والعملة</th><th>مرتبط بهذه الفاتورة</th><th>مرتبط بفواتير أخرى</th><th>غير مخصص</th><th>حالة التخصيص</th></tr></thead>
      <tbody>{page.map((row,index)=><tr key={`${row.id}:${index}`}>
        <td><bdi>{row.id || 'غير متاح'}</bdi></td><td>{row.kind === 'payment' && row.direction === 'outgoing' ? 'سداد للمورد' : row.kind === 'reversal' ? 'عكس حركة' : 'حركة تحتاج مراجعة نوعها'}</td>
        <td><bdi>{row.business_date || row.date || row.occurred_at || 'غير متاح'}</bdi></td><td><bdi>{money(row.amount,row.currency)}</bdi></td>
        <td>{(row.invoice_allocations || []).length ? row.invoice_allocations.map((a,i)=><div key={i}><bdi>{money(a.amount,row.currency)}</bdi></div>) : 'لا يوجد تخصيص محفوظ'}</td>
        <td>{(row.other_allocations || []).length ? row.other_allocations.map((a,i)=><div key={i}><bdi>{a.invoice_id || 'مرجع يحتاج مراجعة'}</bdi> · <bdi>{money(a.amount,row.currency)}</bdi></div>) : 'لا يوجد تخصيص محفوظ'}</td>
        <td><bdi>{money(row.unallocated_amount,row.currency)}</bdi></td>
        <td>{allocationLabels[row.allocation_coverage] || 'التخصيص يحتاج مراجعة'}</td>
      </tr>)}</tbody>
    </table></div>}</PaginatedReportTable> : <p>لا توجد حركات مرتبطة بالمورد أو بمكونات هذه الفاتورة ضمن السجل المقروء.</p>}
    <h4>أدلة استلام القطع المختلفة</h4>
    {evidence.piece_proofs.map(piece=><details key={piece.piece_id}>
      <summary><bdi>{piece.piece_id}</bdi> · {piece.canonical_order_verified ? 'ربط القطعة بالطلب مثبت' : 'ربط القطعة يحتاج مراجعة'}</summary>
      {(piece.receiving_events || []).map((event,index)=><p key={index}>
        حدث الاستلام <bdi>{event.id || 'غير متاح'}</bdi> · الطلب <bdi>{event.order_number || 'غير متاح'}</bdi>
        {' · '}بند الطلب <bdi>{event.order_item_id || 'غير متاح'}</bdi> · الوحدة <bdi>{event.unit_index ?? 'غير متاح'}</bdi>
      </p>)}
      {!(piece.receiving_events || []).length && <p>لم يُعثر على حدث استلام مرتبط بهذه القطعة والفاتورة.</p>}
      {(piece.order_candidates || []).map((order,index)=><div key={index}>
        <p>الطلب المقابل <bdi>{order.order_number}</bdi> · الهوية <bdi>{order.order_id}</bdi>
          {order.requires_authoritative_refresh && ' · يحتاج تحديثًا موثقًا من سلة'}</p>
        {(order.order_lines || []).map((line,i)=><p key={i}>البند <bdi>{line.id || line.item_id || line.order_item_id || 'غير متاح'}</bdi> · الكمية <bdi>{line.quantity ?? 'غير متاح'}</bdi></p>)}
      </div>)}
    </details>)}
  </details>;
}
