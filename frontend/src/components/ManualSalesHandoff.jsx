import { useEffect, useState } from "react";
import api from "../lib/api";
import WhatsAppSalesOutcomePanel from "./orders/WhatsAppSalesOutcomePanel";

const BASE = "/orders-v2/assisted-salla/manual-draft";
const REF = /^[a-f0-9]{64}$/;
const BUTTON = "rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm font-bold disabled:opacity-40";
const MESSAGES = {
    sales_handoff_cart_mismatch: "المنتجات أو الكميات أو الخيارات تختلف عن ملخص واتساب المحدد. راجع الملخص والمسودة.",
    sales_handoff_private_review_required: "راجع الاسم أو التطريز والحقول الخاصة من الملخص الأصلي ثم أكد المراجعة.",
    sales_handoff_native_order_mismatch: "لم تتطابق تفاصيل الطلب المتزامن مع المسودة المعتمدة. لم يُحتسب هذا الطلب للذكاء.",
    sales_handoff_already_selected: "هذا الملخص مرتبط بمحاولة أخرى. تابع المحاولة المعروضة بدل إنشاء ربط ثانٍ.",
    sales_handoff_display_reference_ambiguous: "ظهر أكثر من ملخص بالمرجع المختصر نفسه. لا يمكن اعتماد نسبة الطلب بهذه الإشارة وحدها.",
    sales_handoff_dispatch_already_reserved: "بدأ إرسال هذه المحاولة أو أُنشئ طلبها؛ لا يمكن تحرير ملخصها. تابع الطلب نفسه.",
    sales_handoff_disabled: "ربط ملخصات واتساب غير مفعّل في هذه البيئة.",
    sales_outcome_unconfigured: "قراءة النتيجة المالية لم تُفعّل بعد.",
    outcome_evidence_changed_review_again: "تغيّرت أدلة الطلب منذ عرضها. حدّث الأدلة وراجعها قبل اعتماد النتيجة.",
    outcome_evidence_incomplete: "أدلة التحصيل أو التكاليف لم تكتمل بعد. حدّث الأدلة لمعرفة المتبقي.",
    outcome_linked_cart_changed: "تغيّرت سلة الطلب بعد الربط. لا يمكن اعتماد نتيجة البيع على الربط السابق.",
    outcome_review_not_authorized: "تعذر إثبات صلاحية المالك لاعتماد هذه النتيجة.",
};
export const manualSalesHandoffError = error => MESSAGES[error?.response?.data?.detail?.code] || "تعذر التحقق من ربط الملخص. أعد فحص المرجع والمسودة.";
const message = manualSalesHandoffError;

export function readySalesHandoff(value) {
    return !value || (REF.test(value.handoff_ref || "") && value.source_summary_reviewed === true &&
        (!value.private_options_required || value.private_options_reviewed === true));
}

export async function bindManualSalesHandoff(prepared, value, config) {
    if (!value) return;
    if (!readySalesHandoff(value)) throw Error("sales_handoff_review_required");
    const { data } = await api.post(BASE + "/handoffs/" + value.handoff_ref + "/select", {
        intent_id: prepared.intent_id, quote_ref: prepared.quote_ref,
        quote_digest: prepared.quote_digest, quote_version: prepared.quote_version,
        source_summary_reviewed: true, private_options_reviewed: value.private_options_reviewed === true,
    }, { ...config, timeout: 65000 });
    if (data?.status !== "selected" || data.handoff_ref !== value.handoff_ref || data.intent_id !== prepared.intent_id ||
        data.catalog_choices_verified !== true || data.handoff_private_text_machine_verified !== false) throw Error("sales_handoff_selection_unverified");
}

function Outcome({ handoffRef }) {
    const [preview, setPreview] = useState(null);
    const [loading, setLoading] = useState(false);
    const [error, setError] = useState("");
    async function refresh() {
        if (loading || !REF.test(handoffRef || "")) return;
        setLoading(true); setError("");
        try {
            const { data } = await api.get(BASE + "/handoffs/" + handoffRef + "/outcome");
            setPreview(data);
        } catch (err) { setError(message(err)); } finally { setLoading(false); }
    }
    async function certify(body) {
        if (loading || !REF.test(handoffRef || "")) return;
        setLoading(true); setError("");
        try {
            const { data } = await api.post(BASE + "/handoffs/" + handoffRef + "/outcome/certify", body);
            setPreview(data);
        } catch (err) { setError(message(err)); } finally { setLoading(false); }
    }
    return <WhatsAppSalesOutcomePanel preview={preview} onRefresh={refresh} onCertify={certify} loading={loading} error={error} />;
}

export default function ManualSalesHandoff({ value, onChange, onReleased, disabled = false }) {
    const [enabled, setEnabled] = useState(false);
    const [rows, setRows] = useState(null);
    const [prefix, setPrefix] = useState("");
    const [loading, setLoading] = useState(false);
    const [error, setError] = useState("");
    const [outcomeRef, setOutcomeRef] = useState(null);
    useEffect(() => {
        const controller = new AbortController();
        api.get(BASE + "/handoffs/capability", { signal: controller.signal }).then(({ data }) => {
            if (!controller.signal.aborted) setEnabled(data?.sales_handoff_enabled === true);
        }).catch(() => {});
        return () => controller.abort();
    }, []);
    if (!enabled) return null;
    async function refresh() {
        if (loading) return;
        setLoading(true); setError("");
        try {
            const { data } = await api.get(BASE + "/handoffs", { params: prefix.trim() ? { prefix: prefix.trim().toLowerCase() } : {} });
            if (data?.enabled !== true || !Array.isArray(data.handoffs) || data.handoffs.some(row => !REF.test(row.handoff_ref || ""))) throw Error("source");
            setRows(data.handoffs);
        } catch (err) { setError(message(err)); } finally { setLoading(false); }
    }
    function choose(ref) {
        const row = rows?.find(item => item.handoff_ref === ref && item.status === "pending");
        onChange(row ? { handoff_ref: row.handoff_ref, display_ref: row.display_ref,
            private_options_required: row.private_options_required === true,
            source_summary_reviewed: false, private_options_reviewed: false } : null);
    }
    async function release(row) {
        if (loading) return;
        setLoading(true); setError("");
        try {
            const { data } = await api.post(BASE + "/intent/" + encodeURIComponent(row.intent_id) + "/handoff/release", { release_unsubmitted_selection: true });
            if (data?.status !== "aborted_before_dispatch" || data.intent_id !== row.intent_id || data.handoff_ref !== row.handoff_ref ||
                data.selection_released !== true || data.order_created !== false) throw Error("release_unverified");
            setRows(old => old.map(item => item.handoff_ref === row.handoff_ref ? { ...item, status: "pending" } : item));
            onChange(null); onReleased?.();
        } catch (err) { setError(message(err)); } finally { setLoading(false); }
    }
    return <section className="space-y-3 rounded-xl border border-teal-200 p-4" data-testid="manual-sales-handoff">
        <h3 className="font-bold">ملخص الشراء من واتساب</h3>
        <p className="text-sm text-slate-600">اختر المرجع المكتوب في الملخص الذي تسلمه الموظف. سيتحقق ميزان من المنتجات والكميات والخيارات قبل نسبة الطلب إلى هذه المحادثة.</p>
        <div className="flex flex-wrap gap-2">
            <label className="flex-1 text-sm">مرجع الملخص (اختياري للبحث)
                <input className="mt-1 w-full rounded-lg border px-3 py-2" dir="ltr" maxLength={64} value={prefix}
                    onChange={event => setPrefix(event.target.value)} disabled={disabled || loading} placeholder="12 حرفًا من الملخص" />
            </label>
            <button className={BUTTON} type="button" disabled={disabled || loading || (prefix.trim() !== "" && !/^[a-fA-F0-9]{12,64}$/.test(prefix.trim()))} onClick={refresh}>عرض ملخصات واتساب</button>
        </div>
        {error && <p role="alert" className="text-sm text-rose-800">{error}</p>}
        {rows && <label className="block text-sm">الملخص المطابق للطلب
            <select className="mt-1 w-full rounded-lg border p-2" value={value?.handoff_ref || ""} onChange={event => choose(event.target.value)} disabled={disabled || loading}>
                <option value="">طلب دون نسبة إلى ملخص واتساب</option>
                {rows.filter(row => row.status === "pending").map(row => <option key={row.handoff_ref} value={row.handoff_ref}>
                    {row.display_ref} · {new Date(row.observed_at * 1000).toLocaleString("ar-SA")} · {row.lines.length} منتجات
                </option>)}
            </select>
        </label>}
        {value && <div className="space-y-2 rounded-lg bg-slate-50 p-3 text-sm">
            <p>مرجع الملخص: <bdi className="font-bold">{value.display_ref}</bdi></p>
            <label className="flex items-start gap-2"><input type="checkbox" disabled={disabled} checked={value.source_summary_reviewed === true}
                onChange={event => onChange({ ...value, source_summary_reviewed: event.target.checked })} />راجعت الملخص الأصلي وأؤكد أنه يخص العميل والطلب المعروضين.</label>
            {value.private_options_required && <label className="flex items-start gap-2"><input type="checkbox" disabled={disabled} checked={value.private_options_reviewed === true}
                onChange={event => onChange({ ...value, private_options_reviewed: event.target.checked })} />راجعت الاسم والتطريز والحقول الخاصة من المحادثة وأثبت صحتها في المسودة، وتركت الاختياري منها فارغًا حيث لا يطلبه الملخص. هذه مراجعة بشرية للقيم وترك الحقول فارغة؛ لم يُنقل نصها من البوت.</label>}
        </div>}
        {rows?.filter(row => row.status !== "pending").map(row => <div key={row.handoff_ref} className="rounded-lg bg-slate-50 p-3 text-sm">
            <p><bdi>{row.display_ref}</bdi> · {row.status === "linked" ? "مرتبط بالطلب " + row.order_number : "محجوز للمحاولة المعتمدة"}</p>
            {row.intent_id && <p className="break-all"><bdi>{row.intent_id}</bdi></p>}
            {row.status === "linked" && <button type="button" className={BUTTON} onClick={() => setOutcomeRef(row.handoff_ref)}>مراجعة نتيجة البيع</button>}
            {row.status === "selected" && <><p className="text-slate-600">يمكن تحرير الملخص إذا لم يبدأ إرسال المحاولة. يبقى أي طلب بدأ إرساله محفوظًا.</p>
                <button type="button" className={BUTTON} disabled={disabled || loading} onClick={() => release(row)}>ترك المحاولة غير المرسلة وتحرير الملخص</button></>}
        </div>)}
        {outcomeRef && <Outcome key={outcomeRef} handoffRef={outcomeRef} />}
    </section>;
}

export function ManualSalesHandoffRecovery({ intentId, handoffRef, onReleased }) {
    const [state, setState] = useState(handoffRef ? { status: "selected", handoff_ref: handoffRef, display_ref: handoffRef.slice(0, 12) } : null);
    const [loading, setLoading] = useState(false);
    const [error, setError] = useState("");
    async function inspect(link = false) {
        if (loading) return;
        setLoading(true); setError("");
        try {
            const path = BASE + "/intent/" + encodeURIComponent(intentId) + "/handoff";
            const { data } = link ? await api.post(path + "/link", {}) : await api.get(path);
            if (data?.status !== "not_selected" && (!REF.test(data?.handoff_ref || "") || data.intent_id !== intentId)) throw Error("scope");
            setState(data);
        } catch (err) { setError(message(err)); } finally { setLoading(false); }
    }
    async function release() {
        if (loading) return;
        setLoading(true); setError("");
        try {
            const { data } = await api.post(BASE + "/intent/" + encodeURIComponent(intentId) + "/handoff/release", { release_unsubmitted_selection: true });
            if (data?.status !== "aborted_before_dispatch" || data.intent_id !== intentId || data.selection_released !== true || data.order_created !== false) throw Error("release_unverified");
            setState(data);
        } catch (err) { setError(message(err)); } finally { setLoading(false); }
    }
    return <section className="space-y-3 rounded-xl border p-4" data-testid="manual-sales-handoff-recovery">
        <h2 className="font-bold">متابعة ربط ملخص واتساب</h2>
        {!state && <button type="button" className={BUTTON} disabled={loading} onClick={() => inspect()}>قراءة ربط هذه المحاولة</button>}
        {error && <p role="alert" className="text-sm text-rose-800">{error}</p>}
        {state?.status === "not_selected" && <p className="text-sm text-slate-600">لم يُعتمد ملخص واتساب لهذه المحاولة.</p>}
        {state?.handoff_ref && <>
            <p className="text-sm">مرجع الملخص: <bdi>{state.display_ref}</bdi></p>
            {state.status === "aborted_before_dispatch" ? <>
                <p className="text-sm text-teal-800">أُغلقت المحاولة قبل إرسالها إلى سلة. يمكن استخدام الملخص في مسودة جديدة، وأي تأكيد متأخر لهذه المحاولة سيُرفض.</p>
                {state.selection_released === true ? <button type="button" className={BUTTON} onClick={onReleased}>بدء مسودة جديدة</button> :
                    <button type="button" className={BUTTON} disabled={loading} onClick={release}>استكمال تحرير الملخص</button>}
            </> : state.status === "linked" ? <>
                <p className="text-sm font-bold text-teal-800">ثبت ربط الملخص بالطلب {state.order_number} بعد مطابقة تفاصيله. الدفع والربح لهما تحقق مستقل.</p>
                {state.basis === "owner_attested_private_options" && <p className="text-sm text-slate-600">الحقول الخاصة اعتمدها المالك من المحادثة، ثم طابقها ميزان مع الطلب.</p>}
                <Outcome handoffRef={state.handoff_ref} />
            </> : <>
                {state.status?.startsWith("waiting_") && <p className="text-sm text-amber-800">بانتظار اكتمال بيانات الطلب نفسه في ميزان. أعد التحقق فقط؛ لا تنشئ طلبًا آخر.</p>}
                <button type="button" className={BUTTON} disabled={loading} onClick={() => inspect(true)}>التحقق من الطلب وتثبيت ربط الملخص</button>
                {["selected", "waiting_for_created_order"].includes(state.status) && <button type="button" className={BUTTON} disabled={loading} onClick={release}>ترك المحاولة إذا لم يبدأ إرسالها</button>}
            </>}
        </>}
    </section>;
}
