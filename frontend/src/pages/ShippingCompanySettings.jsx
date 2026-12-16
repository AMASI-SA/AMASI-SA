/**
 * Iter-144 — Shipping company settings (deferred/immediate + COD fees).
 *
 * Lives alongside (NOT replacing) the existing Settings → Shipping
 * Companies tab.  This page focuses on the fields that drive the new
 * unified ledger.
 */
import { useEffect, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { toast } from "sonner";
import api from "../lib/api";
import CourierTariffApproval from "./operational/CourierTariffApproval";
import CourierPricingFields from "./CourierPricingFields";


const fmt = (v) => Number(v || 0).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });


export default function ShippingCompanySettings({ mezan2 = false }) {
    const location = useLocation();
    const financeTools = mezan2 && new URLSearchParams(location.search).get("from") === "operational-tools";
    const backPath = financeTools ? "/operational-balances?view=tools" : mezan2 ? "/operational-balances" : "/shipping/ledger";
    const [settings, setSettings] = useState(null);
    const [busy, setBusy] = useState(false);
    const [settingsRevision, setSettingsRevision] = useState(0);
    const [observedCompanies, setObservedCompanies] = useState([]);
    const [discoveryFailed, setDiscoveryFailed] = useState(false);

    useEffect(() => {
        api.get("/settings").then(({ data }) => setSettings(data)).catch(() => { });
        api.get("/shipping-companies/discover")
            .then(({ data }) => setObservedCompanies(Array.isArray(data?.unconfigured) ? data.unconfigured : []))
            .catch(() => setDiscoveryFailed(true));
    }, []);

    if (!settings) return <div className="p-8 text-center text-slate-500">جاري التحميل…</div>;
    const companies = settings.shipping_companies || [];
    const newCompanies = observedCompanies.filter(observed => observed.name?.trim()
        && !companies.some(company => company.name?.trim().toLowerCase() === observed.name.trim().toLowerCase()));

    // Storage is 0-1 decimal (e.g. 0.05 = 5%); UI shows percent (e.g. 5).
    // These helpers do the conversion at the edge so users type "5" and
    // not "0.05" — matching the convention used by payment_methods on
    // the main Settings page.
    const pctToDecimal = (v) => {
        const n = Number(v);
        if (!Number.isFinite(n)) return 0;
        return Math.max(0, Math.min(100, n)) / 100;
    };
    const decimalToPct = (v) => {
        const n = Number(v || 0);
        if (!Number.isFinite(n)) return 0;
        return Math.round(n * 10000) / 100; // 2-decimal percent
    };

    const updateCompany = (idx, patch) => {
        const next = companies.map((c, i) => i === idx ? { ...c, ...patch } : c);
        setSettings({ ...settings, shipping_companies: next });
    };

    const addCodFeeTier = (companyIndex) => {
        const current = companies[companyIndex]?.cod_fee_tiers || [];
        updateCompany(companyIndex, {
            cod_fee_tiers: [...current, {
                min_amount: 0,
                max_amount: null,
                min_inclusive: true,
                max_inclusive: true,
                commission_percent: 0,
                fixed_fee: 0,
                vat_percent: 15,
            }],
        });
    };

    const updateCodFeeTier = (companyIndex, tierIndex, patch) => {
        const tiers = (companies[companyIndex]?.cod_fee_tiers || []).map(
            (tier, index) => index === tierIndex ? { ...tier, ...patch } : tier,
        );
        updateCompany(companyIndex, { cod_fee_tiers: tiers });
    };

    const removeCodFeeTier = (companyIndex, tierIndex) => {
        const tiers = (companies[companyIndex]?.cod_fee_tiers || []).filter(
            (_tier, index) => index !== tierIndex,
        );
        updateCompany(companyIndex, { cod_fee_tiers: tiers });
    };

    const addCompanyRow = (rawName, carrierKey = null) => {
        const name = (rawName || "").trim();
        if (!name) return;
        if (companies.some((c) => (c.name || "").trim() === name)) {
            toast.error("شركة بهذا الاسم موجودة بالفعل");
            return;
        }
        const next = [...companies, {
            name,
            salla_carrier_key: carrierKey,
            cost_per_order: 0.0,
            vat_percent: 15.0,
            is_deferred: true,
            cod_fee_percent: 0.0,
            cod_fee_fixed_per_order: 0.0,
            cod_fee_vat_percent: 15.0,
            cod_fee_tiers: [],
        }];
        setSettings({ ...settings, shipping_companies: next });
    };

    // Both manual and observed companies remain drafts until Save is pressed.
    const addCompany = () => addCompanyRow(window.prompt("اسم شركة الشحن الجديدة:"));

    const removeCompany = (idx) => {
        const name = companies[idx]?.name || "";
        if (!window.confirm(`حذف «${name}» من قائمة شركات الشحن؟ هذا لن يحذف الطلبات المرتبطة، فقط يزيلها من الإعدادات.`)) return;
        const next = companies.filter((_, i) => i !== idx);
        setSettings({ ...settings, shipping_companies: next });
    };

    const save = async () => {
        const incomplete = companies.find(company => company.pricing_mode === 'city' && (
            !(Number(company.cost_per_order ?? company.cost) > 0) || !(company.city_rates || []).length
            || company.city_rates.some(rate => !(Number(rate.cost_per_order) > 0)
                || !(rate.cities || []).some(city => city.trim()))));
        if (incomplete) {
            toast.error(`أكمل أسماء المدن وأسعارها وسعر باقي مدن السعودية لشركة ${incomplete.name}`);
            return;
        }
        setBusy(true);
        try {
            // Iter-178 — clamp every cod_fee_percent to its valid 0-1
            // decimal range BEFORE sending, in case any legacy row
            // arrived with a stale percent-shaped value (e.g. 5 instead
            // of 0.05). Without this guard the whole save fails when a
            // user adds a NEW company because Pydantic rejects ANY row
            // outside [0, 1].
            const payload = {
                ...settings,
                shipping_companies: (settings.shipping_companies || []).map((c) => ({
                    ...c,
                    city_rates: (c.city_rates || []).map(rate => ({
                        cities: (rate.cities || []).map(city => city.trim()).filter(Boolean),
                        cost_per_order: Number(rate.cost_per_order),
                    })),
                    salla_carrier_key: c.salla_carrier_key?.trim() || null,
                    cod_fee_percent: Math.max(
                        0, Math.min(1, Number(c.cod_fee_percent) || 0)),
                    cod_fee_fixed_per_order: Math.max(
                        0, Number(c.cod_fee_fixed_per_order) || 0),
                    cod_fee_vat_percent: Math.max(
                        0, Math.min(100, Number(c.cod_fee_vat_percent ?? 15) || 0)),
                    cod_fee_tiers: (c.cod_fee_tiers || []).map((tier) => ({
                        ...tier,
                        min_amount: Math.max(0, Number(tier.min_amount) || 0),
                        max_amount: tier.max_amount === null || tier.max_amount === ""
                            ? null : Math.max(0, Number(tier.max_amount) || 0),
                        commission_percent: Math.max(
                            0, Math.min(1, Number(tier.commission_percent) || 0)),
                        fixed_fee: Math.max(0, Number(tier.fixed_fee) || 0),
                        vat_percent: Math.max(
                            0, Math.min(100, Number(tier.vat_percent ?? 15) || 0)),
                    })),
                })),
            };
            await api.put("/settings", payload);
            setSettingsRevision(value => value + 1);
            toast.success("تم حفظ الإعدادات");
        } catch (e) {
            const detail = e?.response?.data?.detail;
            const msg = typeof detail === "string"
                ? detail
                : Array.isArray(detail)
                    ? detail.map((d) => d?.msg || JSON.stringify(d)).join(" · ")
                    : "فشل الحفظ — راجع الكونسول";
            toast.error(msg.includes('shipping_city_rate_ambiguous')
                ? 'تكررت المدينة في أكثر من سعر. اجمع أسماء المدينة في سطر واحد.'
                : msg.includes('shipping_city_') ? 'راجع أسماء المدن وأسعارها؛ السعر يجب أن يكون موجبًا بمنزلتين عشريتين على الأكثر.' : msg);
            console.error("Settings save failed:", detail || e);
        } finally { setBusy(false); }
    };

    return (
        <div className="p-6 max-w-6xl mx-auto space-y-5" dir="rtl" data-testid="shipping-settings-page">
            <header className="flex items-center justify-between gap-2 flex-wrap">
                <h1 className="text-2xl font-extrabold text-slate-900">⚙️ إعدادات شركات الشحن</h1>
                <Link to={backPath} className="px-3 py-2 bg-slate-200 hover:bg-slate-300 text-slate-800 text-sm font-bold rounded-lg" data-testid="settings-back">
                    {financeTools ? "العمليات والكشوف" : "← الأرصدة"}
                </Link>
            </header>
            {mezan2 && <p role="status" className="rounded-xl bg-amber-50 p-3 text-sm">هذه الإعدادات مشتركة مع تقارير الأرباح الحالية؛ تعديل الأسعار يؤثر على الحسابات التي تعتمد عليها. لا تُنقل أرصدة أو حركات قديمة عند فتح الصفحة. أرصدة مندوبي المتجر تُدار من مسار المناديب، وليست ضمن شركات الشحن الخارجية.</p>}

            <div className="rounded-xl bg-blue-50 border-2 border-blue-200 text-blue-900 text-[12px] p-3" data-testid="settings-help">
                <strong>نوع الشركة:</strong>
                <span className="me-3"><span className="px-1.5 py-0.5 bg-emerald-200 rounded text-emerald-900 text-[10px] font-bold mx-1">آجلة</span> تدخل أرصدة شركات الشحن (دائن/مدين/COD/رسوم).</span>
                <span><span className="px-1.5 py-0.5 bg-slate-200 rounded text-slate-700 text-[10px] font-bold mx-1">دفع مقدم</span> {mezan2 ? 'تُخصم الأجرة من الصندوق المعتمد عند «تم التنفيذ».' : 'تكلفة الشحن مصروف مباشر.'}</span>
                <div className="mt-2 pt-2 border-t border-blue-200">
                    <strong>رسوم COD:</strong> اكتب النسبة كرقم عادي مثل <code className="bg-white px-1 rounded">5</code> لتعني 5%. الحقل الثاني للرسوم الثابتة بالريال لكل طلب موصَّل.
                </div>
                <div className="mt-2 pt-2 border-t border-blue-200">
                    <strong>الشرائح:</strong> عند إضافة شريحة تُحسب العمولة على مبلغ COD لكل شحنة موصّلة، وتعلو الشرائح على النسبة الثابتة القديمة. استخدم شمول الحدود لضبط مبلغ 1,000 أو 3,000 بدقة.
                </div>
            </div>

            {discoveryFailed && <p role="status" className="rounded-xl border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">
                تعذّر قراءة شركات الشحن من الطلبات. يمكنك إضافة الشركة يدويًا من «إضافة شركة جديدة».
            </p>}
            {newCompanies.length > 0 && <section className="space-y-3 rounded-xl border border-sky-200 bg-sky-50 p-4" aria-label="شركات شحن جديدة من الطلبات">
                <h2 className="text-base font-extrabold text-sky-950">شركات ظهرت في طلباتك وتحتاج إعداد الرسوم</h2>
                <p className="text-sm text-sky-900">أضف الشركة إلى الجدول وأدخل تكلفتها الفعلية وطريقة السداد، ثم احفظ الإعدادات. مبلغ الشحن في الطلب لا يحدد تعرفة الشركة تلقائيًا.</p>
                <div className="flex flex-wrap gap-3">
                    {newCompanies.map(company => <div key={company.name} className="flex flex-wrap items-center gap-3 rounded-lg border border-sky-200 bg-white p-3 text-sm">
                        <div>
                            <strong>{company.name}</strong>
                            <span className="mx-2 text-slate-600">{company.orders_count} طلب</span>
                            {company.salla_carrier_key && <span className="text-xs text-slate-500">رمز سلة: <bdi>{company.salla_carrier_key}</bdi></span>}
                        </div>
                        <button type="button" disabled={busy} onClick={() => addCompanyRow(company.name, company.salla_carrier_key || null)}
                            className="rounded-lg bg-sky-700 px-3 py-2 text-xs font-bold text-white disabled:opacity-50"
                            data-testid={`add-observed-carrier-${company.name}`}>إضافة للإعدادات</button>
                    </div>)}
                </div>
            </section>}
            {mezan2 && <>
                <p className="text-sm text-slate-600">لربط أي شركة جديدة، أدخل رمزها الأصلي في سلة كما يظهر في بيانات الشحنة، وحدد طريقة السداد والتعرفة ثم احفظ الإعدادات. راجع التعرفة لاعتماد الربط واختيار صندوق الدفع المقدم. يُثبت رمز الشركة عند أول اعتماد، ويمكن بعدها تغيير التعرفة أو الصندوق لفترة جديدة.</p>
                <CourierTariffApproval key={settingsRevision} />
            </>}
            <div className="bg-white border-2 border-slate-200 rounded-xl overflow-x-auto">
                <table className="w-full text-xs" data-testid="settings-table">
                    <thead className="bg-slate-50 text-slate-700">
                        <tr>
                            <th className="p-2 text-right">الاسم</th>
                            <th className="p-2 text-right">طريقة السداد</th>
                            <th className="p-2 text-right">تعرفة الشحن واستحقاق الأجرة</th>
                            <th className="p-2 num text-right">VAT %</th>
                            <th className="p-2 num text-right">رسوم COD %</th>
                            <th className="p-2 num text-right">رسوم COD ثابتة/طلب</th>
                            <th className="p-2 text-right w-12">إجراءات</th>
                        </tr>
                    </thead>
                    <tbody>
                        {companies.map((c, idx) => (
                            <tr key={c.name + idx} className="border-t border-slate-100" data-testid={`settings-row-${c.name}`}>
                                <td className="p-2 font-bold">{c.name}
                                    {mezan2 && <label className="block mt-2 text-[10px] font-normal text-slate-600">
                                        رمز الشركة الأصلي في سلة
                                        <input type="text" dir="ltr" maxLength={200}
                                            aria-label={`رمز الشركة الأصلي في سلة — ${c.name}`}
                                            value={c.salla_carrier_key || ''}
                                            onChange={event => updateCompany(idx, {salla_carrier_key: event.target.value})}
                                            className="mt-1 block w-40 rounded border border-slate-300 p-1 text-xs" />
                                    </label>}
                                </td>
                                <td className="p-2">
                                    {/* Iter-189 — Prominent payment-mode picker.
                                        Replaces the old "آجلة / فورية" pill with
                                        clear two-card toggle showing icon + label. */}
                                    <div className="inline-flex gap-1 bg-slate-50 rounded-lg p-1 border border-slate-200">
                                        <button type="button"
                                            onClick={() => updateCompany(idx, { is_deferred: false, payment_mode: "prepaid", fee_recognition_status: "delivered" })}
                                            className={`flex items-center gap-1.5 px-3 py-1.5 rounded text-[11px] font-extrabold transition-colors ${
                                                !c.is_deferred
                                                    ? "bg-emerald-600 text-white shadow-sm"
                                                    : "text-slate-600 hover:bg-slate-100"
                                            }`}
                                            data-testid={`payment-mode-prepaid-${c.name}`}>
                                            <span>🟢</span>
                                            <span>دفع مقدم</span>
                                        </button>
                                        <button type="button"
                                            onClick={() => updateCompany(idx, { is_deferred: true, payment_mode: "deferred" })}
                                            className={`flex items-center gap-1.5 px-3 py-1.5 rounded text-[11px] font-extrabold transition-colors ${
                                                c.is_deferred
                                                    ? "bg-amber-600 text-white shadow-sm"
                                                    : "text-slate-600 hover:bg-slate-100"
                                            }`}
                                            data-testid={`payment-mode-deferred-${c.name}`}>
                                            <span>🟠</span>
                                            <span>دفع آجل</span>
                                        </button>
                                    </div>
                                    <div className="text-[10px] text-slate-500 mt-1 leading-tight max-w-[180px]">
                                        {c.is_deferred
                                            ? "تكلفة الشحن مستحقة على الشركة (ذمة)."
                                            : mezan2
                                                ? "تُخصم من الصندوق عند تم التنفيذ بعد اعتماد التعرفة وربط الصندوق."
                                                : "أجرة الشحن مدفوعة مقدمًا."}
                                    </div>
                                </td>
                                <td className="p-2"><CourierPricingFields company={c} onChange={patch => updateCompany(idx, patch)} /></td>
                                <td className="p-2"><input type="number" step="0.01" value={(c.vat_percent ?? (c.vat_rate || 0) * 100) || 0} onChange={(e) => updateCompany(idx, { vat_percent: Number(e.target.value), vat_rate: Number(e.target.value) / 100 })} className="w-16 border border-slate-300 rounded px-1 py-1 text-xs num text-right" data-testid={`vat-${c.name}`} /></td>
                                <td className="p-2">
                                    <div className="flex items-center border border-slate-300 rounded overflow-hidden bg-white">
                                        <input
                                            type="number"
                                            step="0.01"
                                            min="0"
                                            max="100"
                                            value={decimalToPct(c.cod_fee_percent)}
                                            onChange={(e) => updateCompany(idx, { cod_fee_percent: pctToDecimal(e.target.value) })}
                                            className="w-16 px-1 py-1 text-xs num text-right bg-transparent focus:outline-none"
                                            data-testid={`cod-pct-${c.name}`}
                                            placeholder="5"
                                            disabled={!c.is_deferred || (c.cod_fee_tiers || []).length > 0}
                                            title="نسبة مئوية مثل 5 = 5%"
                                        />
                                        <span className="px-1.5 text-[10px] text-slate-500 border-s border-slate-300 bg-slate-50">%</span>
                                    </div>
                                </td>
                                <td className="p-2"><input type="number" step="0.01" min="0" value={c.cod_fee_fixed_per_order ?? 0} onChange={(e) => updateCompany(idx, { cod_fee_fixed_per_order: Number(e.target.value) })} className="w-20 border border-slate-300 rounded px-1 py-1 text-xs num text-right" data-testid={`cod-fixed-${c.name}`} placeholder="5.00" disabled={!c.is_deferred || (c.cod_fee_tiers || []).length > 0} /></td>
                                <td className="p-2">
                                    <button type="button" onClick={() => removeCompany(idx)} className="text-rose-500 hover:text-rose-700 text-sm font-extrabold" title="حذف من الإعدادات" data-testid={`remove-${c.name}`}>×</button>
                                </td>
                            </tr>
                        ))}
                    </tbody>
                </table>
            </div>

            <section className="space-y-3" data-testid="cod-fee-tiers-section">
                <div>
                    <h2 className="text-lg font-extrabold text-slate-900">شرائح عمولة التحصيل عند الاستلام</h2>
                    <p className="mt-1 text-xs text-slate-500">كل شريحة = شرط مبلغ + نسبة + رسم ثابت + ضريبة العمولة. الفاتورة أو كشف الشركة يبقى المرجع الفعلي.</p>
                </div>
                {companies.filter((company) => company.is_deferred).map((company) => {
                    const companyIndex = companies.indexOf(company);
                    const tiers = company.cod_fee_tiers || [];
                    return (
                        <article key={`tiers-${company.name}-${companyIndex}`} className="rounded-xl border-2 border-slate-200 bg-white p-4">
                            <div className="flex flex-wrap items-center justify-between gap-2">
                                <div>
                                    <div className="font-extrabold text-slate-900">{company.name}</div>
                                    <div className="text-[11px] text-slate-500">{tiers.length ? `${tiers.length} شرائح مفعلة` : "لا توجد شرائح؛ تُستخدم العمولة الثابتة أعلاه"}</div>
                                </div>
                                <button type="button" onClick={() => addCodFeeTier(companyIndex)} className="rounded-lg bg-sky-700 px-3 py-2 text-xs font-extrabold text-white" data-testid={`add-cod-tier-${company.name}`}>
                                    + إضافة شريحة
                                </button>
                            </div>
                            {tiers.length > 0 && (
                                <div className="mt-3 space-y-2">
                                    {tiers.map((tier, tierIndex) => (
                                        <div key={`${company.name}-tier-${tierIndex}`} className="grid gap-2 rounded-xl border border-slate-200 bg-slate-50 p-3 sm:grid-cols-2 lg:grid-cols-8" data-testid={`cod-tier-${company.name}-${tierIndex}`}>
                                            <label className="text-[10px] font-bold text-slate-600">شرط البداية
                                                <select value={tier.min_inclusive === false ? "exclusive" : "inclusive"} onChange={(e) => updateCodFeeTier(companyIndex, tierIndex, { min_inclusive: e.target.value === "inclusive" })} className="mt-1 w-full rounded border px-2 py-2 text-xs">
                                                    <option value="inclusive">أكبر أو يساوي</option>
                                                    <option value="exclusive">أكبر من</option>
                                                </select>
                                            </label>
                                            <label className="text-[10px] font-bold text-slate-600">من مبلغ
                                                <input type="number" min="0" step="0.01" value={tier.min_amount ?? 0} onChange={(e) => updateCodFeeTier(companyIndex, tierIndex, { min_amount: Number(e.target.value) })} className="mt-1 w-full rounded border px-2 py-2 text-xs num" />
                                            </label>
                                            <label className="text-[10px] font-bold text-slate-600">شرط النهاية
                                                <select value={tier.max_inclusive === false ? "exclusive" : "inclusive"} onChange={(e) => updateCodFeeTier(companyIndex, tierIndex, { max_inclusive: e.target.value === "inclusive" })} disabled={tier.max_amount === null || tier.max_amount === ""} className="mt-1 w-full rounded border px-2 py-2 text-xs disabled:bg-slate-100">
                                                    <option value="inclusive">أقل أو يساوي</option>
                                                    <option value="exclusive">أقل من</option>
                                                </select>
                                            </label>
                                            <label className="text-[10px] font-bold text-slate-600">إلى مبلغ
                                                <input type="number" min="0" step="0.01" placeholder="بدون حد" value={tier.max_amount ?? ""} onChange={(e) => updateCodFeeTier(companyIndex, tierIndex, { max_amount: e.target.value === "" ? null : Number(e.target.value) })} className="mt-1 w-full rounded border px-2 py-2 text-xs num" />
                                            </label>
                                            <label className="text-[10px] font-bold text-slate-600">العمولة %
                                                <input type="number" min="0" max="100" step="0.01" value={decimalToPct(tier.commission_percent)} onChange={(e) => updateCodFeeTier(companyIndex, tierIndex, { commission_percent: pctToDecimal(e.target.value) })} className="mt-1 w-full rounded border px-2 py-2 text-xs num" />
                                            </label>
                                            <label className="text-[10px] font-bold text-slate-600">الرسم الثابت
                                                <input type="number" min="0" step="0.01" value={tier.fixed_fee ?? 0} onChange={(e) => updateCodFeeTier(companyIndex, tierIndex, { fixed_fee: Number(e.target.value) })} className="mt-1 w-full rounded border px-2 py-2 text-xs num" />
                                            </label>
                                            <label className="text-[10px] font-bold text-slate-600">ضريبة العمولة %
                                                <input type="number" min="0" max="100" step="0.01" value={tier.vat_percent ?? 15} onChange={(e) => updateCodFeeTier(companyIndex, tierIndex, { vat_percent: Number(e.target.value) })} className="mt-1 w-full rounded border px-2 py-2 text-xs num" />
                                            </label>
                                            <div className="flex items-end">
                                                <button type="button" onClick={() => removeCodFeeTier(companyIndex, tierIndex)} className="w-full rounded border border-rose-200 bg-rose-50 px-2 py-2 text-xs font-extrabold text-rose-700">حذف</button>
                                            </div>
                                        </div>
                                    ))}
                                </div>
                            )}
                        </article>
                    );
                })}
            </section>

            <div className="flex items-center justify-between gap-3">
                <button onClick={addCompany} type="button" className="px-4 py-2 bg-blue-600 hover:bg-blue-700 text-white text-sm font-bold rounded-lg" data-testid="add-shipping-company">
                    ➕ إضافة شركة جديدة
                </button>
                <button onClick={save} disabled={busy} className="px-5 py-2 bg-emerald-600 hover:bg-emerald-700 text-white text-sm font-bold rounded-lg disabled:opacity-50" data-testid="settings-save">
                    {busy ? "جاري الحفظ…" : "💾 حفظ الإعدادات"}
                </button>
            </div>
        </div>
    );
}
