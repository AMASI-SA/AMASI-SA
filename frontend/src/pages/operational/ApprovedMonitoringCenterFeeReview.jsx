import React from "react";

const reasons = {
    paid_difference: "فرق بين المدفوع وإجمالي الطلب، والعمولة تقديرية",
    actual_difference: "فرق في مبلغ الطلب مع توفر العمولة الفعلية",
    edited_payment: "تعديل الطلب بعد الدفع",
    provider_payment_amount_conflict: "مبلغ الدفع لا يطابق الطلب",
    provider_fee_source_unavailable: "مصدر الرسوم غير متاح",
    provider_capture_evidence_incomplete: "بيانات التحصيل ناقصة",
    provider_payment_plan_required: "خطة التقسيط غير محددة",
    provider_fee_policy_incomplete_or_ambiguous: "تعرفة الدفع غير محسومة",
    provider_fee_transaction_date_required: "تاريخ التحصيل غير مثبت",
    provider_refund_execution_evidence_required: "تنفيذ الاسترداد غير مثبت",
    provider_split_payment_review_required: "تحتاج الدفعات المتعددة إلى مطابقة",
    provider_statement_fee_coverage_incomplete: "كشف المنصة يغطي جزءًا من الدفع",
    payment_method_unconfigured: "رسوم طريقة الدفع غير مضبوطة",
    payment_awaiting_collection: "بانتظار التحصيل",
};
const method = { mada: "مدى", credit_card: "بطاقة ائتمانية", stc_pay: "STC Pay",
    tabby_installment: "تابي", tamara_installment: "تمارا", emkaninstallment: "إمكان" };
const money = value => Number.isFinite(value) ? value.toFixed(2) : "—";

export default function PaymentFeeReview({ authority }) {
    const legacy = !Array.isArray(authority?.observations);
    const items = legacy && Array.isArray(authority?.review_orders)
        ? authority.review_orders.map(row => ({ order_number: row?.order_number, method: row?.payment_method, reason: row?.reason_code }))
        : authority?.observations;
    const count = legacy && items?.length ? items.length + (authority.review_rows_truncated || 0) : authority?.observation_count;
    if (!Array.isArray(items) || !Number.isInteger(count) || count < items.length ||
        items.some(item => !item?.order_number || !item.reason) || (!items.length && (!authority.complete || count))) {
        return <p role="status">تفاصيل الفروقات غير متاحة لهذه القراءة.</p>;
    }
    if (!count) return <p>لم تظهر فروقات في رسوم الطلبات المشمولة.</p>;
    return <section dir="rtl" className="my-3 rounded-xl border border-amber-200 bg-white p-3 text-right text-xs text-slate-800">
        <h3 className="font-bold">حالات المراجعة ({count})</h3>
        {legacy && <p>القراءة السابقة تعرض أرقام الطلبات والأسباب فقط.</p>}
        <p className="my-2">المبالغ بالريال. الفرق هو المدفوع ناقص قيمة الطلب. الشرطة تعني أن المبلغ غير متاح.</p>
        {count > items.length && <p>تظهر أول {items.length} حالة. اختر فترة أقصر لمراجعة البقية.</p>}
        <div className="overflow-x-auto"><table className="w-full min-w-[720px] text-right">
            <thead><tr>{["الطلب", "الطريقة", "قيمة الطلب", "المدفوع", "الفرق", "تقديرية", "فعلية", "سبب المراجعة"].map(label =>
                <th key={label} className="p-2">{label}</th>)}</tr></thead>
            <tbody>{items.map(item => <tr className="border-t" key={item.order_number + "/" + item.reason}>
                <td className="p-2" dir="ltr">{item.order_number}</td>
                <td>{method[String(item.method).toLowerCase()] || item.method}</td>
                {["order_sar", "paid_sar", "difference_sar", "estimated_fee_sar", "actual_fee_sar"].map(key =>
                    <td dir="ltr" className="p-2 tabular-nums" key={key}>{money(item[key])}</td>)}
                <td className="p-2">{reasons[item.reason] || <span title={item.reason}>مراجعة مصدر العمولة ({item.reason})</span>}</td>
            </tr>)}</tbody>
        </table></div>
    </section>;
}
