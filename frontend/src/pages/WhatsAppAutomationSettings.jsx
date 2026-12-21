import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import api, { formatApiErrorDetail } from "../lib/api";

const intent = { headers: { "X-Mezan-Outreach-Intent": "manage-whatsapp-outreach-v1" } };
const errorText = (error) => {
    const detail = error?.response?.data?.detail;
    if (typeof detail?.message === "string" && detail.message.trim()) return detail.message;
    return formatApiErrorDetail(detail) || "تعذر حفظ إعدادات واتساب.";
};

export function WhatsAppAutomationView({ state, limit, setLimit, saving, save, toggle, reactivate, refresh, connection, setConnection, connect, consent, setConsent, saveConsent }) {
    const pricingExpired = !!state.pricing_valid_until && new Date(state.pricing_valid_until).getTime() <= Date.now();
    const ready = state.has_token && state.callback_verified && state.ingress_configured && state.source_release_ready !== false && !pricingExpired;
    const needsReactivation = state.enabled && state.source_release_matches === false;
    const statusText = !state.enabled ? "متوقف" : pricingExpired ? "متوقف لحين مراجعة التعرفة" : needsReactivation ? "متوقف لحين إعادة تفعيله بعد تحديث النظام" : "مفعّل";
    return <div className="space-y-6 max-w-4xl mx-auto p-4" dir="rtl">
        <Link to="/settings" className="text-brand underline">الإعدادات</Link>
        <div><h1 className="text-2xl font-bold">واتساب — الرسائل التلقائية</h1>
            <p className="text-slate-600 mt-2">رسالة لاستعادة السلة المتروكة وطلب تقييم المنتجات بعد التسليم، للعملاء الذين وافقوا على رسائل واتساب.</p></div>
        <section className="rounded-xl border bg-white p-6 space-y-4" aria-labelledby="wa-budget-title">
            <h2 id="wa-budget-title" className="text-xl font-bold">الحد اليومي بالريال</h2>
            <p role="status">الإرسال {statusText}{state.phone_suffix ? ` — الرقم المنتهي بـ${state.phone_suffix}` : ""}</p>
            <form onSubmit={save} className="flex flex-wrap gap-3 items-end">
                <label className="grid gap-2" htmlFor="wa-daily-limit">الحد اليومي
                    <input id="wa-daily-limit" type="number" min="0.01" max="1000" step="0.01" required
                        value={limit} onChange={(event) => setLimit(event.target.value)}
                        className="rounded-lg border p-3 w-48" inputMode="decimal" />
                </label>
                <button type="submit" disabled={saving} className="rounded-lg bg-brand text-white px-5 py-3 disabled:opacity-50">حفظ الحد</button>
            </form>
            <dl className="grid grid-cols-2 gap-3 text-sm">
                <div><dt>المحجوز من حد اليوم</dt><dd className="font-bold">{state.reserved_sar || "0.00"} ريال</dd></div>
                <div><dt>المتبقي اليوم</dt><dd className="font-bold">{state.remaining_sar || "0.00"} ريال</dd></div>
            </dl>
            <p className="text-sm text-slate-600">يتجدد الحد عند منتصف الليل بتوقيت الرياض. تعديل المبلغ يحافظ على حجز الرسائل السابقة.</p>
            {state.in_flight_count > 0 && <p className="text-sm text-amber-900">هناك {state.in_flight_count} رسالة قيد المعالجة. الرسائل التي بدأ إرسالها قد تكتمل بعد الإيقاف.</p>}
            <p className="text-sm text-slate-600">يشمل رسائل السلات والتقييمات التلقائية فقط. يُحجز 0.25 ريال احتياطيًا لكل رسالة إلى رقم سعودي؛ هذا حجز محافظ، وتحدد ميتا الفاتورة الفعلية عند التسليم.</p>
            <p className="text-sm text-slate-600">تتوقف الرسائل عند انتهاء صلاحية التعرفة لحين مراجعتها. صلاحية التعرفة: {state.pricing_valid_until ? state.pricing_valid_until.slice(0, 10) : "غير متحققة"}.</p>
            {!ready && <p className="rounded-lg bg-amber-50 p-3 text-amber-900">تشغيل الإرسال يتطلب اتصال الرقم والتحقق من استقبال إشعارات واتساب وإيقاف الرسائل.</p>}
            <div className="flex flex-wrap gap-3">
                <button type="button" onClick={toggle} disabled={saving || (!state.enabled && !ready)}
                    className="rounded-lg border px-5 py-3 disabled:opacity-50">{state.enabled ? "إيقاف الإرسال" : "تفعيل الإرسال"}</button>
                <button type="button" onClick={refresh} disabled={saving} className="rounded-lg border px-5 py-3">تحديث الحالة</button>
                {needsReactivation && <button type="button" onClick={reactivate} disabled={saving || !ready} className="rounded-lg border px-5 py-3 disabled:opacity-50">تفعيل لهذا الإصدار</button>}
            </div>
            <p className="text-sm text-slate-600">التشغيل للأحداث الجديدة فقط؛ تذكير واحد بعد ساعتين من ترك السلة، وتقييم واحد بعد 48 ساعة من التسليم المؤكد. ينتظر كل قالب موافقة ميتا ورابط العميل الصحيح قبل إرساله.</p>
        </section>
        <details className="rounded-xl border bg-white p-6">
            <summary className="font-bold cursor-pointer">إعداد اتصال رقم البوت</summary>
            <form onSubmit={connect} className="grid gap-4 mt-4">
                <p className="text-sm text-slate-600">استخدم حساب واتساب ورقم البوت المرتبطين بقناة الاستقبال في ميزان. احفظ رمز الوصول هنا مباشرة.</p>
                {[ ["phone_number_id", "معرّف رقم الهاتف"], ["waba_id", "معرّف حساب واتساب للأعمال"], ["store_origin", "نطاق المتجر، مثال https://amasi-sa.com"] ].map(([key, label]) => <label key={key} className="grid gap-2">{label}
                    <input value={connection[key] || ""} onChange={(event) => setConnection({ ...connection, [key]: event.target.value })}
                        required className="border rounded-lg p-3" dir="ltr" />
                </label>)}
                <label className="grid gap-2">رمز الوصول
                    <input type="password" autoComplete="off" value={connection.access_token || ""} required
                        onChange={(event) => setConnection({ ...connection, access_token: event.target.value })} className="border rounded-lg p-3" dir="ltr" />
                </label>
                <label className="flex gap-2 items-start"><input type="checkbox" required checked={!!connection.authorize_sending}
                    onChange={(event) => setConnection({ ...connection, authorize_sending: event.target.checked })} />
                    أسمح لميزان باستخدام هذا الرمز لإرسال القوالب المختارة من هذا الرقم ضمن الحد اليومي.</label>
                <button type="submit" disabled={saving || state.enabled} className="justify-self-start rounded-lg border px-5 py-3 disabled:opacity-50">التحقق وحفظ الاتصال</button>
            </form>
        </details>
        <details className="rounded-xl border bg-white p-6">
            <summary className="font-bold cursor-pointer">موافقة العميل وإيقاف رسائله</summary>
            <form onSubmit={saveConsent} className="grid gap-4 mt-4">
                <label className="grid gap-2">رقم واتساب العميل
                    <input type="tel" required value={consent.phone} onChange={(event) => setConsent({ ...consent, phone: event.target.value })} className="border rounded-lg p-3" dir="ltr" />
                </label>
                <label className="grid gap-2">مصدر الموافقة وتاريخها
                    <input required minLength={3} maxLength={500} value={consent.source} onChange={(event) => setConsent({ ...consent, source: event.target.value })} className="border rounded-lg p-3" />
                </label>
                <label className="flex gap-2"><input type="checkbox" checked={consent.granted} onChange={(event) => setConsent({ ...consent, granted: event.target.checked })} />لدي موافقة هذا العميل على رسائل واتساب</label>
                <p className="text-sm text-slate-600">إلغاء الاختيار يوقف الرسائل لهذا العميل. زر «إيقاف الرسائل» في واتساب يسجّل الإيقاف تلقائيًا.</p>
                <button type="submit" disabled={saving} className="justify-self-start rounded-lg border px-5 py-3 disabled:opacity-50">حفظ تفضيل العميل</button>
            </form>
        </details>
    </div>;
}

export default function WhatsAppAutomationSettings() {
    const [state, setState] = useState(null);
    const [limit, setLimit] = useState("10.00");
    const [saving, setSaving] = useState(false);
    const [loadError, setLoadError] = useState("");
    const [connection, setConnection] = useState({});
    const [consent, setConsent] = useState({ phone: "", source: "", granted: false });
    const refresh = async () => {
        const { data } = await api.get("/whatsapp-outreach/settings");
        setState(data); setLimit(data.daily_limit_sar); setLoadError("");
        setConnection((previous) => ({ ...previous, phone_number_id: data.phone_number_id, waba_id: data.waba_id, store_origin: data.store_origin }));
    };
    useEffect(() => { refresh().catch((error) => setLoadError(errorText(error))); }, []);
    const perform = async (action, success) => {
        setSaving(true);
        try { await action(); await refresh(); toast.success(success); }
        catch (error) {
            // Reconcile an uncertain save/activation with GET, never a blind
            // mutation retry. Block further actions if readback also fails.
            try { await refresh(); }
            catch { setLoadError("تعذر التحقق من الحالة الحالية. حدّث الحالة قبل إعادة أي عملية."); }
            toast.error(error?.response ? errorText(error) : "تعذر تأكيد العملية. راجع الحالة المحدثة قبل المحاولة.");
        }
        finally { setSaving(false); }
    };
    const save = (event) => { event.preventDefault(); perform(() => api.put("/whatsapp-outreach/settings", { version: state.version, daily_limit_sar: limit }, intent), "تم حفظ الحد اليومي."); };
    const toggle = () => perform(() => api.post("/whatsapp-outreach/activation", { version: state.version, enabled: !state.enabled }, intent), state.enabled ? "تم إيقاف الإرسال." : "تم تفعيل إرسال الأحداث الجديدة.");
    const reactivate = () => perform(() => api.post("/whatsapp-outreach/activation", { version: state.version, enabled: true }, intent), "تم تفعيل إرسال الأحداث الجديدة لهذا الإصدار.");
    const connect = (event) => { event.preventDefault(); perform(async () => {
        await api.post("/whatsapp-outreach/connection", { ...connection, version: state.version }, intent);
        setConnection((previous) => ({ ...previous, access_token: "", authorize_sending: false }));
    }, "تم التحقق من الاتصال وحفظه."); };
    const saveConsent = (event) => { event.preventDefault(); perform(async () => {
        await api.put("/whatsapp-outreach/consent", consent, intent);
        setConsent({ phone: "", source: "", granted: false });
    }, "تم حفظ تفضيل العميل."); };
    if (loadError) return <div className="p-6" dir="rtl"><p role="alert">{loadError}</p><button type="button" onClick={() => refresh().catch((error) => setLoadError(errorText(error)))}>إعادة المحاولة</button></div>;
    if (!state) return <p role="status" className="p-6" dir="rtl">جارٍ تحميل إعدادات واتساب…</p>;
    return <WhatsAppAutomationView {...{ state, limit, setLimit, saving, save, toggle, reactivate, refresh: () => perform(async () => {}, "تم تحديث الحالة."), connection, setConnection, connect, consent, setConsent, saveConsent }} />;
}
