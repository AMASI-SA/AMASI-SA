import { useEffect, useRef, useState } from "react";
import api from "../lib/api";

const OPERATIONS = [
    ["payment_methods", "طرق الدفع", "payments.read"],
    ["shipping_companies", "شركات الشحن", "shipping.read"],
    ["countries", "الدول والعناوين", "metadata.read"],
];
const STATES = {
    available: "نجحت القراءة",
    permission_denied: "سلة رفضت الصلاحية",
    reauthorization_required: "يلزم إعادة الربط",
    not_connected: "المتجر غير مربوط",
    not_checked: "لم يُفحص",
    unavailable: "تعذر الوصول إلى الخدمة",
    timeout: "انتهت مهلة الفحص",
    invalid_response: "رد سلة غير صالح للفحص",
};

function reviewedResult(value) {
    if (value?.read_only !== true || value.order_creation_authorized !== false
        || ![true, false, null].includes(value.connected)
        || !Array.isArray(value.checks) || value.checks.length !== OPERATIONS.length) return null;
    const checks = OPERATIONS.map(([operation, , scope]) => {
        const matches = value.checks.filter(check => check?.operation === operation);
        const check = matches[0];
        if (matches.length !== 1 || check.required_read_scope !== scope
            || !Object.hasOwn(STATES, check.state) || check.complete_catalog !== false
            || ![true, false, null].includes(check.scope_claimed)) return null;
        if (check.state === "available" && (check.http_status !== 200
            || !Number.isInteger(check.item_count) || check.item_count < 0 || check.item_count > 100)) return null;
        // Keep only the reviewed display contract, never raw provider records/errors.
        return { operation, state: check.state, count: check.state === "available" ? check.item_count : null,
            claimed: check.scope_claimed };
    });
    return checks.every(Boolean) ? checks : null;
}

export default function SallaOptionReadiness() {
    const request = useRef(null);
    const [pending, setPending] = useState(false);
    const [checks, setChecks] = useState(null);
    const [error, setError] = useState("");
    useEffect(() => () => { request.current?.abort(); request.current = null; }, []);

    async function inspect() {
        if (request.current) return;
        const controller = new AbortController();
        request.current = controller;
        setPending(true);
        setChecks(null);
        setError("");
        try {
            const response = await api.get("/salla/options-readiness", {
                signal: controller.signal, timeout: 35000,
            });
            if (request.current !== controller) return;
            const result = reviewedResult(response.data);
            if (result) setChecks(result);
            else setError("تعذر التحقق من نتيجة الفحص. أعد المحاولة.");
        } catch (failure) {
            if (request.current !== controller) return;
            setError(failure?.response?.status === 403 ? "الفحص متاح لمالك الحساب فقط."
                : failure?.response?.status === 401 ? "انتهت جلسة ميزان. سجّل الدخول ثم أعد الفحص."
                    : "تعذر إتمام الفحص. أعد المحاولة.");
        } finally {
            if (request.current === controller) { request.current = null; setPending(false); }
        }
    }

    return (
        <section className="bg-white border border-slate-200 rounded-xl p-5 space-y-3" aria-labelledby="salla-options-title"
            data-testid="salla-option-readiness">
            <div className="flex flex-wrap items-center justify-between gap-3">
                <div>
                    <h3 id="salla-options-title" className="font-extrabold text-slate-900">خيارات الدفع والشحن</h3>
                    <p className="text-xs text-slate-600 mt-1">تحقق من وصول اتصال ميزان الحالي إلى قوائم سلة.</p>
                </div>
                <button type="button" onClick={inspect} disabled={pending} data-testid="salla-options-check"
                    className="px-4 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-700 disabled:opacity-50 text-white text-sm font-bold">
                    {pending ? "جارٍ الفحص…" : "فحص خيارات الدفع والشحن"}
                </button>
            </div>
            <div aria-live="polite" aria-busy={pending}>
                {error && <p role="alert" className="text-sm text-rose-700">{error}</p>}
                {checks && (
                    <ul className="space-y-2">
                        {OPERATIONS.map(([operation, label]) => {
                            const check = checks.find(item => item.operation === operation);
                            return (
                                <li key={operation} data-testid={`salla-options-${operation}`}
                                    className="rounded-lg border border-slate-200 bg-slate-50 p-3 text-sm">
                                    <span className="font-bold">{label}: </span>
                                    <span className={check.state === "available" ? "text-emerald-700" : "text-amber-800"}>{STATES[check.state]}</span>
                                    {check.count !== null && <span> · {check.count} نتيجة في الصفحة المقروءة</span>}
                                    <div className="text-xs text-slate-500 mt-1">الصلاحية في بيانات الربط: {check.claimed === null ? "تعذر التحقق"
                                        : check.claimed ? "مذكورة" : "غير مذكورة"}</div>
                                </li>
                            );
                        })}
                    </ul>
                )}
            </div>
            <p className="text-xs text-slate-500 leading-relaxed">الفحص يقرأ القوائم فقط. توفر الخيارات والسعر النهائي يحددهما طلب سلة نفسه.</p>
        </section>
    );
}
