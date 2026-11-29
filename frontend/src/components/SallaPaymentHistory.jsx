import { useEffect, useRef, useState } from "react";
import api from "../lib/api";

const LABELS = { mada: "مدى", credit_card: "البطاقات البنكية", bank: "التحويل البنكي", cod: "الدفع عند الاستلام" };
const SOURCE = "owner_confirmed_salla_order_history";
const validMethods = methods => Array.isArray(methods) && methods.length <= 4
    && new Set(methods).size === methods.length && methods.every(method => Object.hasOwn(LABELS, method));

function safePreview(value) {
    if (value?.source !== "salla_order_history" || value.read_only !== true || value.can_create_order !== false
        || value.currently_active_verified_by_salla !== false || value.complete_catalog !== false
        || typeof value.history_digest !== "string" || !/^[a-f0-9]{64}$/.test(value.history_digest)
        || !Number.isInteger(value.sampled_orders) || value.sampled_orders < 0 || value.sampled_orders > 500
        || value.sample_limit !== 500 || typeof value.sample_truncated !== "boolean"
        || !validMethods(value.approved_methods) || !Array.isArray(value.method_candidates)
        || !validMethods(value.method_candidates.map(row => row?.method))
        || value.method_candidates.some(row => !Number.isInteger(row.orders_seen)
            || row.orders_seen < 1 || row.orders_seen > value.sampled_orders)) return null;
    return { digest: value.history_digest, approved: [...value.approved_methods],
        methods: value.method_candidates.map(row => ({ method: row.method, count: row.orders_seen })),
        sampled: value.sampled_orders, truncated: value.sample_truncated };
}

function safeError(failure) {
    const status = failure?.response?.status;
    return status === 403 ? "اعتماد طرق الدفع متاح لمالك الحساب فقط."
        : status === 401 ? "انتهت جلسة ميزان. سجّل الدخول ثم أعد المحاولة."
            : status === 409 ? "تغيرت بيانات الربط أو السجل. أعد قراءة الطرق قبل اعتمادها."
                : "تعذر تأكيد العملية. أعد قراءة الطرق للتحقق ثم حاول مجددًا.";
}

export default function SallaPaymentHistory() {
    const request = useRef(null);
    const [pending, setPending] = useState("");
    const [preview, setPreview] = useState(null);
    const [selected, setSelected] = useState([]);
    const [confirmed, setConfirmed] = useState(false);
    const [message, setMessage] = useState("");
    const [error, setError] = useState("");
    useEffect(() => () => { request.current?.abort(); request.current = null; }, []);

    async function perform(kind) {
        if (request.current) return;
        if (kind === "approve" && (!preview || !confirmed || !selected.length)) return;
        if (kind === "revoke" && !preview?.approved.length) return;
        const controller = new AbortController();
        request.current = controller;
        setPending(kind); setMessage(""); setError("");
        if (kind === "read") { setPreview(null); setSelected([]); setConfirmed(false); }
        try {
            const config = { signal: controller.signal, timeout: 12000 };
            if (kind === "read") {
                const response = await api.get("/salla/payment-history", config);
                if (request.current !== controller) return;
                const reviewed = safePreview(response.data);
                if (!reviewed) throw new Error("invalid_history_contract");
                setPreview(reviewed);
                setSelected(reviewed.methods.map(row => row.method)
                    .filter(method => !reviewed.approved.length || reviewed.approved.includes(method)));
            } else if (kind === "approve") {
                const methods = [...selected].sort();
                const response = await api.post("/salla/payment-history/approve", {
                    methods, history_digest: preview.digest, confirm_active: true,
                }, config);
                if (request.current !== controller) return;
                const data = response.data;
                if (data?.source !== SOURCE || data.configuration_only !== true || data.can_create_order !== false
                    || !validMethods(data.approved_methods) || JSON.stringify([...data.approved_methods].sort()) !== JSON.stringify(methods)) {
                    throw new Error("invalid_approval_contract");
                }
                setPreview({ ...preview, approved: methods }); setConfirmed(false);
                setMessage("تم اعتماد الطرق المحددة من سجل الطلبات.");
            } else {
                const response = await api.post("/salla/payment-history/revoke", null, config);
                if (request.current !== controller) return;
                if (response.data?.revoked !== true || response.data.configuration_only !== true
                    || response.data.can_create_order !== false) throw new Error("invalid_revocation_contract");
                setPreview({ ...preview, approved: [] }); setConfirmed(false);
                setMessage("أُلغي الاعتماد على سجل طرق الدفع.");
            }
        } catch (failure) {
            if (request.current !== controller) return;
            setPreview(null); setSelected([]); setConfirmed(false); setError(safeError(failure));
        } finally {
            if (request.current === controller) { request.current = null; setPending(""); }
        }
    }

    return (
        <section className="bg-white border border-slate-200 rounded-xl p-5 space-y-3" aria-labelledby="salla-payment-history-title"
            data-testid="salla-payment-history">
            <div className="flex flex-wrap items-center justify-between gap-3">
                <div>
                    <h3 id="salla-payment-history-title" className="font-extrabold text-slate-900">طرق الدفع من الطلبات السابقة</h3>
                    <p className="text-xs text-slate-600 mt-1">اعتمد طرقًا استُخدمت في متجرك وتؤكد أنها ما زالت مفعّلة.</p>
                </div>
                <button type="button" disabled={!!pending} onClick={() => perform("read")} data-testid="salla-payment-history-read"
                    className="px-4 py-2 rounded-lg bg-slate-100 hover:bg-slate-200 disabled:opacity-50 text-sm font-bold">
                    {pending === "read" ? "جارٍ قراءة السجل…" : "قراءة الطرق من سجل الطلبات"}
                </button>
            </div>
            <div aria-live="polite" aria-busy={!!pending}>
                {error && <p role="alert" className="text-sm text-rose-700">{error}</p>}
                {message && <p role="status" className="text-sm text-emerald-700">{message}</p>}
            </div>
            {preview && <>
                {!!preview.approved.length && <p className="text-sm text-emerald-800">المعتمدة حاليًا: {preview.approved.map(method => LABELS[method]).join("، ")}</p>}
                <p className="text-xs text-slate-500">قُرئت {preview.sampled} طلبًا{preview.truncated ? " من أحدث الطلبات" : ""}. هذه طرق ظهرت في السجل، وقد توجد طرق أخرى.</p>
                {!preview.methods.length ? <p className="text-sm text-slate-600">لم تظهر طرق معروفة في العينة المقروءة.</p> : (
                    <fieldset disabled={!!pending} className="space-y-2">
                        <legend className="text-sm font-bold mb-2">الطرق التي تريد اعتمادها</legend>
                        {preview.methods.map(({ method, count }) => (
                            <label key={method} className="flex items-center gap-2 rounded-lg border border-slate-200 bg-slate-50 p-3 text-sm">
                                <input type="checkbox" checked={selected.includes(method)} data-testid={`salla-payment-history-${method}`}
                                    onChange={event => { setConfirmed(false); setSelected(event.target.checked
                                        ? [...selected, method] : selected.filter(value => value !== method)); }} />
                                <span>{LABELS[method]} · {count} طلب</span>
                                {preview.approved.includes(method) && <span className="text-xs text-emerald-700">معتمدة من المالك</span>}
                            </label>
                        ))}
                        <label className="flex items-center gap-2 py-2 text-sm">
                            <input type="checkbox" checked={confirmed} onChange={event => setConfirmed(event.target.checked)}
                                data-testid="salla-payment-history-confirm" />
                            <span>أؤكد أن الطرق المحددة مفعّلة حاليًا في متجري</span>
                        </label>
                        <button type="button" disabled={!confirmed || !selected.length || !!pending} onClick={() => perform("approve")}
                            data-testid="salla-payment-history-approve"
                            className="px-4 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-700 disabled:opacity-50 text-white text-sm font-bold">
                            {pending === "approve" ? "جارٍ الاعتماد…" : "اعتماد الطرق المحددة"}
                        </button>
                    </fieldset>
                )}
                {!!preview.approved.length && <button type="button" disabled={!!pending} onClick={() => perform("revoke")}
                    data-testid="salla-payment-history-revoke" className="text-xs text-rose-700 underline">
                    إلغاء الاعتماد على سجل طرق الدفع
                </button>}
            </>}
            <p className="text-xs text-slate-500 leading-relaxed">يُستخدم نوع طريقة الدفع فقط. حالة السداد والمبلغ ورابط الدفع تُؤخذ من طلب سلة الجديد نفسه.</p>
        </section>
    );
}
