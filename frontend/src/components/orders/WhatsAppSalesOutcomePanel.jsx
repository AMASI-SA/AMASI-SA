import { useEffect, useState } from "react";

const money = value => typeof value === "string" && /^-?\d+\.\d{2}$/.test(value)
    ? `${Number(value).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })} ر.س`
    : "غير متحقق";

const reasonLabel = code => {
    if (code.includes("indexes")) return "استعداد حفظ الأدلة لم يكتمل بعد";
    if (code === "refund_inventory_recovery_unverified") return "تكلفة المخزون المستعاد بعد المرتجع غير مثبتة؛ لا يمكن اعتماد الهامش";
    if (code === "payment_statement_review_limit") return "الملف الأصلي يتجاوز حد القراءة الفورية؛ أدلة رسوم الطلب ما زالت غير مكتملة";
    if (code === "outcome_linked_cart_changed") return "تغيرت منتجات الطلب أو كمياته أو خياراته بعد اعتماد الربط";
    if (code.startsWith("financial_event_")) return "تاريخ الدليل المالي لا يتفق مع تاريخ الطلب أو وقت المراجعة";
    if (code.includes("statement_original") || code.includes("statement_order_rows") || code.includes("statement_posted_amount")) return "رسوم الطلب لا تطابق أصل ملف التسوية الموثق";
    if (code.includes("reversed") || code.includes("changed")) return "تغيّر أحد الأدلة أو عُكس قيده؛ أعد المراجعة";
    if (code.includes("product_cost")) return "التكلفة الفعلية للمنتجات والخدمات غير مكتملة";
    if (code.includes("shipping")) return "تكلفة الشحن المرحلة غير متحققة";
    if (code.includes("provider_cost")) return "يوجد رسم تسوية يحتاج توزيعًا موثقًا على الطلب";
    if (code.includes("settlement") || code.includes("fee")) return "رسوم الدفع أو تسويتها المرحلة غير مكتملة";
    if (code.includes("refund")) return "المرتجعات أو مدفوعات الاسترداد تحتاج تسوية";
    if (code.includes("final_status")) return "حالة الطلب النهائية لم تثبت";
    if (code.includes("sale") || code.includes("recognition")) return "إثبات الإيراد المرحّل غير مكتمل";
    if (code.includes("currency") || code.includes("amount")) return "قيمة الطلب أو عملته تحتاج مطابقة";
    if (code.includes("limit")) return "أدلة هذا الطلب تتجاوز حد المراجعة المحدد";
    return "لم تكتمل مطابقة الأدلة الموثقة لهذا الطلب";
};

export default function WhatsAppSalesOutcomePanel({ preview, onRefresh, onCertify, loading = false, error = "" }) {
    const [finality, setFinality] = useState(false);
    const [coverage, setCoverage] = useState(false);
    useEffect(() => { setFinality(false); setCoverage(false); }, [preview?.evidence_digest, loading, error]);
    const verified = preview?.review_status === "verified";
    const invalidated = preview?.review_status === "invalidated";
    const components = preview?.components || {};
    const payment = { paid: "تحصيل موثق", partial: "تحصيل جزئي", pending: "بانتظار الدفع", unknown: "الدفع غير متحقق" }[preview?.payment_observation || "unknown"];
    const canCertify = Boolean(preview?.can_certify && preview?.evidence_digest && finality && coverage && !loading);
    const reasons = [...new Set((preview?.reasons || []).map(reasonLabel))];
    return <section className="mt-4 rounded-xl border border-slate-200 bg-white p-4" aria-label="نتيجة بيع واتساب" dir="rtl">
        <div className="flex items-center justify-between gap-3">
            <h3 className="font-bold">نتيجة بيع واتساب</h3>
            <button type="button" onClick={onRefresh} disabled={loading} className="text-sm font-bold text-violet-700">تحديث أدلة النتائج</button>
        </div>
        {loading && <p role="status" className="mt-2 text-sm">جارٍ التحقق من أدلة الطلب…</p>}
        {error && <p role="alert" className="mt-2 text-sm text-rose-700">{error}</p>}
        {!preview && !loading && <p className="mt-2 text-sm text-slate-500">اقرأ أدلة التحصيل والتكاليف بعد اعتماد ربط الطلب.</p>}
        {preview && !loading && !error && <>
            <p className="mt-3 text-sm">{payment} · {verified
                ? preview.financial_state === "fully_refunded" ? "طلب مسترد بالكامل بعد المراجعة" : "بيع مكتمل وفق الأدلة المعتمدة"
                : "نتيجة البيع النهائية بانتظار المراجعة"}</p>
            {invalidated && <p role="alert" className="mt-2 text-sm text-amber-700">تغيّرت أدلة الطلب بعد الاعتماد السابق. أُوقف عرض هامشه المحقق حتى مراجعة الأدلة الجديدة.</p>}
            <dl className="mt-3 grid gap-3 text-sm sm:grid-cols-2">
                <div><dt>قيمة البيع المثبتة</dt><dd>{money(components.gross_sales_sar)}</dd></div>
                <div><dt>الاستردادات المنفذة</dt><dd>{money(components.refunded_gross_sar)}</dd></div>
                <div><dt>الإيراد بعد المرتجعات وضريبة المبيعات</dt><dd>{money(components.net_revenue_sar)}</dd></div>
                <div><dt>تكلفة المنتجات والخدمات الفعلية</dt><dd>{money(components.product_cost_sar)}</dd></div>
                <div><dt>تكلفة الشحن المرحلة</dt><dd>{money(components.shipping_cost_sar)}</dd></div>
                <div><dt>رسوم الدفع وضريبتها المرحلة</dt><dd>{money(components.payment_fees_sar)}</dd></div>
            </dl>
            <div className="mt-4 rounded-lg bg-slate-50 p-3">
                <div className="font-bold">هامش الطلب المحقق</div>
                <div className="mt-1 text-lg font-bold">{money(preview.realized_contribution_sar)}</div>
                <p className="mt-1 text-xs text-slate-600">بعد التكاليف المباشرة المثبتة، وقبل الإعلانات والرواتب والإيجارات والمصاريف المشتركة.</p>
                {!verified && preview.candidate_contribution_sar != null && <p className="mt-2 text-sm text-amber-800">الهامش المحسوب للمراجعة: {money(preview.candidate_contribution_sar)}. يعتمد بعد تأكيد نهائية المرتجعات واكتمال التكاليف.</p>}
            </div>
            {reasons.length > 0 && <ul className="mt-3 list-inside list-disc text-sm text-amber-800" aria-label="أدلة متبقية">{reasons.map(reason => <li key={reason}>{reason}</li>)}</ul>}
            {preview.can_certify && <div className="mt-4 space-y-3 border-t pt-3">
                <label className="flex items-start gap-2 text-sm"><input type="checkbox" checked={finality} onChange={event => setFinality(event.target.checked)} disabled={loading} />
                    <span>راجعت نهائية حالة الطلب والمرتجعات، ولا توجد استردادات معلقة لهذا الطلب.</span></label>
                <label className="flex items-start gap-2 text-sm"><input type="checkbox" checked={coverage} onChange={event => setCoverage(event.target.checked)} disabled={loading} />
                    <span>راجعت اكتمال التكاليف المباشرة وتسوية المخزون المستعاد وأي رسوم مرتبطة بالطلب.</span></label>
                <p className="text-xs text-slate-500">يُحفظ الاعتماد على الأدلة المعروضة، ويتوقف عند تغيّرها. لا ينشئ الاعتماد قيدًا محاسبيًا.</p>
                <button type="button" disabled={!canCertify} className="rounded-lg bg-violet-700 px-4 py-2 text-sm font-bold text-white disabled:opacity-40"
                    onClick={() => onCertify({ evidence_digest: preview.evidence_digest, finality_confirmed: true, costs_complete_confirmed: true })}>اعتماد نتيجة الطلب</button>
            </div>}
        </>}
    </section>;
}
