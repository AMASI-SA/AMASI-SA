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
    const items = authority?.observations;
    const count = authority?.observation_count;
    if (!Array.isArray(items) || !Number.isInteger(count) || count < items.length ||
        items.some(item => !item?.order_number || !item.reason) || (!items.length && (!authority.complete || count))) {
        return <p role="status">تفاصيل الفروقات غير متاحة لهذه القراءة.</p>;
    }
    if (!count) return <p>لم تظهر فروقات في رسوم الطلبات المشمولة.</p>;
    return <details dir="rtl" className="my-3 rounded-xl border border-amber-200 bg-white p-3 text-right text-xs text-slate-800">
        <summary className="cursor-pointer font-bold">فروقات رسوم الدفع ({count})</summary>
        {count > items.length && <p>تظهر أول {items.length} حالة. اختر فترة أقصر لمراجعة البقية.</p>}
        <ul className="max-h-72 overflow-auto">
            {items.map(item => <li key={item.order_number + "/" + item.reason} className="border-b py-2">
                <strong><bdi>#{item.order_number}</bdi> · {method[String(item.method).toLowerCase()] || item.method}</strong>
                <span> · {reasons[item.reason] || "مراجعة مصدر العمولة"}</span>
                <div className="mt-1 flex flex-wrap gap-3">
                    {Object.entries({order_sar: "الطلب", paid_sar: "المدفوع", difference_sar: "الفرق",
                        estimated_fee_sar: "العمولة التقديرية", actual_fee_sar: "العمولة الفعلية"})
                        .filter(([field]) => Number.isFinite(item[field]))
                        .map(([field, label]) => <span key={field}>{label} <bdi>{money(item[field])}</bdi> ر.س</span>)}
                </div>
            </li>)}
        </ul>
    </details>;
}
