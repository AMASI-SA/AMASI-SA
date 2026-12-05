import React, { useEffect, useRef, useState } from "react";
import http from "../../lib/api";

const endpoint = "/operational-balances/payment-events/completed-recovery";
const labels = { not_checked: "لم يُفحص", not_eligible: "خرج من نطاق الفحص",
    checking: "قيد التحقق", posted: "سُجّل مستحق المنصة", already_posted: "طابق قيدًا موجودًا",
    retry_scheduled: "بانتظار موعد إعادة المحاولة", worker_receipt: "يوجد إيصال يحتاج مراجعة", held: "يحتاج إلى متابعة" };
const reasons = { prospective_native_read_forbidden: "صلاحية قراءة عمليات سلة غير متاحة",
    prospective_native_authentication_required: "يحتاج ربط سلة إلى تجديد التفويض",
    prospective_native_rate_limited: "وصلت قراءة عمليات سلة إلى الحد المؤقت",
    prospective_acquisition_timeout: "انتهت مهلة قراءة الإثبات",
    prospective_payment_not_applicable: "لم يثبت أن الطلب مؤهل للتسجيل المباشر",
    prospective_completed_without_receipt: "انتهى الحدث أثناء التحقق. أعد قراءة الدفعة للتحقق من القيد",
    prospective_signed_update_ineligible: "لا يتضمن تحديث الطلب دليل الدفع المطلوب",
    prospective_receipt_requires_review: "بيانات الإيصال غير مكتملة",
    prospective_native_single_capture_required: "لم توجد عملية تحصيل واحدة مطابقة",
    prospective_native_capture_unverified: "دليل سلة لا يثبت المبلغ وتاريخ التحصيل",
    prospective_currency_unsupported: "العملة تحتاج مطابقة مستقلة",
    prospective_order_before_activation: "الطلب قبل التفعيل",
    prospective_order_clock_or_cutoff_invalid: "تاريخ الطلب خارج النطاق أو غير مثبت",
    capture_manual_collection_overlap: "يوجد تحصيل يدوي مسجل لهذا الطلب",
    preexisting_order_financial_effect: "يوجد أثر مالي سابق يحتاج مراجعة",
    historical_capture_requires_reconciliation: "يتداخل مع فترة محتسبة سابقًا",
    provider_pooled_settlement_review_required: "يجب مطابقة التسوية أو الرصيد الافتتاحي",
    prospective_payment_basis_unverified: "حالة الدفع أو مبلغ التحصيل غير مكتمل" };
const methods = {mada: "مدى", credit_card: "بطاقة ائتمانية", visa: "فيزا", mastercard: "ماستركارد",
    apple_pay: "Apple Pay", stc_pay: "STC Pay", tamara: "تمارا", tabby: "تابي", emkan: "إمكان",
    salla_unspecified: "سلة · وسيلة الدفع غير محددة"};
function ReceiptDetails({ row }) {
    if (!["posted", "already_posted"].includes(row.status) || !/^[a-f0-9]{64}$/.test(row.receipt_key || "")) return null;
    const dt = new Date(row.captured_at);
    return <details><summary>تفاصيل إيصال التسجيل</summary>
        {row.payment_method && <div>طريقة الدفع · {methods[row.payment_method] || <bdi>{row.payment_method}</bdi>}</div>}
        {row.captured_at && Number.isFinite(dt.getTime()) && <div>وقت التحصيل · <time dateTime={row.captured_at}>
            {dt.toLocaleString("ar-SA", { timeZone: "Asia/Riyadh", calendar: "gregory" })}</time> بتوقيت الرياض</div>}
        {Number.isSafeInteger(row.revision) && <div>نسخة السجل · <bdi>{row.revision}</bdi></div>}
        <div>معرّف الإيصال في ميزان · <bdi style={{overflowWrap: "anywhere"}}>{row.receipt_key}</bdi></div>
    </details>;
}
const actionable = row => ["not_checked", "held", "checking"].includes(row.status);
const origins = {worker: "العامل التلقائي", owner_pending: "تحقق يدوي لحدث معلّق", owner_completed: "استدراك يدوي لحدث مكتمل"};

export default function CompletedPaymentRecovery({ context }) {
    const [data, setData] = useState(null), [pageCursor, setPageCursor] = useState(null);
    const [busy, setBusy] = useState(false), [error, setError] = useState("");
    const active = useRef(null);
    const session = context?.session_scope;
    const owner = context?.actor?.is_owner === true && Boolean(session);
    useEffect(() => {
        const stop = () => { if (document.visibilityState === "hidden" || navigator.onLine === false) active.current?.abort(); };
        document.addEventListener("visibilitychange", stop);
        window.addEventListener("offline", stop);
        return () => { active.current?.abort(); active.current = null;
            document.removeEventListener("visibilitychange", stop); window.removeEventListener("offline", stop); };
    }, [session, owner]);
    if (!owner) return null;
    async function run(fn) {
        if (active.current || document.visibilityState === "hidden" || navigator.onLine === false) return;
        const control = new AbortController(); active.current = control; setError(""); setBusy(true);
        try { await fn(control); }
        catch { if (active.current === control) setError("توقف الفحص. أعد قراءة الدفعة لاستعادة النتيجة المحفوظة قبل المتابعة."); }
        finally { if (active.current === control) { active.current = null; setBusy(false); } }
    }
    function load(cursor) {
        return run(async c => {
            const response = (await http.get(endpoint, { params: cursor || {}, signal: c.signal, timeout: 8000 })).data;
            if (response.session_scope !== session || !Array.isArray(response.rows) || response.rows.length > 5) throw Error();
            if (!c.signal.aborted) { setData(response); setPageCursor({ ...cursor, until: response.until }); }
        });
    }
    function verify() {
        return run(async c => {
            for (const row of data.rows.filter(actionable)) {
                if (c.signal.aborted || document.visibilityState === "hidden" || navigator.onLine === false) break;
                const result = (await http.post(endpoint, { expected_session_scope: session,
                    expected_cutoff: data.cutoff, event_id: row.event_id, expected_state: row.state || "done", request_id: crypto.randomUUID() },
                    { signal: c.signal, timeout: 85000 })).data;
                if (result.session_scope !== session || result.event_id !== row.event_id || !labels[result.status]) throw Error();
                if (c.signal.aborted) break;
                setData(d => ({...d, rows: d.rows.map(r => r.event_id === row.event_id ? {...r, reason: undefined, retry_at: undefined, ...result} : r)}));
            }
        });
    }
    return <section aria-label="استدراك المدفوعات">
        <h3>التحقق من المدفوعات المعلّقة والمكتملة</h3>
        <p>كل دفعة تعرض حتى خمسة إشعارات بعد تاريخ التفعيل. تُفحص المحاولات المعلّقة عند حلول موعدها. يتحقق ميزان من عملية سلة والقيد الموجود قبل تسجيل أي مبلغ.</p>
        <button type="button" disabled={busy} onClick={() => load(pageCursor)}>{data ? "إعادة قراءة الدفعة" : "عرض دفعة المدفوعات"}</button>
        {data && <>
            <ul>{data.rows.map(r => <li key={r.event_id}>طلب <bdi>{r.order_number}</bdi> · {labels[r.status]}
                {r.state && <> · {r.state === "pending" && !r.receipt_key ? "إشعار معلّق" : "إشعار مكتمل"}</>}
                {r.receipt_origin && <> · {origins[r.receipt_origin]}</>}
                {r.retry_at && <> · <time dateTime={r.retry_at}>{new Date(r.retry_at).toLocaleTimeString("ar-SA", {timeZone:"Asia/Riyadh"})}</time> بتوقيت السعودية</>}
                {r.amount && <> · <bdi>{r.amount}</bdi> ريال</>}
                {r.reason && <> · {reasons[r.reason] || <bdi>{r.reason}</bdi>}</>}<ReceiptDetails row={r}/></li>)}</ul>
            {!data.rows.length && <p>لا توجد إشعارات في هذه الدفعة.</p>}
            <button type="button" disabled={busy || !!error || !data.rows.some(actionable)} onClick={verify}>تحقق وسجّل المدفوعات المثبتة لهذه الدفعة</button>
            {data.next && <button type="button" disabled={busy || !!error} onClick={() => load({ until: data.until, ...data.next })}>عرض الدفعة التالية</button>}
            {!data.next && <button type="button" disabled={busy} onClick={() => load(null)}>بدء جولة جديدة</button>}
            {busy && <button type="button" onClick={() => active.current?.abort()}>إيقاف المتابعة بعد الطلب الجاري</button>}
        </>}
        {error && <p role="alert">{error}</p>}
    </section>;
}
