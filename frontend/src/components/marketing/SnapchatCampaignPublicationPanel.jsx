import { useEffect, useRef, useState } from "react";
import SnapchatMediaUploadPanel from "./SnapchatMediaUploadPanel";
import { getSnapchatManagementReadiness } from "../../services/snapchatCampaignManagement";
import { searchCampaignProductsV2 } from "../../services/mezanProductsV2";
import {
    approveSnapchatPublication, executeSnapchatPublication, getSnapchatPublication,
    getSnapchatPublicationByKey, listSnapchatPublications, previewSnapchatPublication,
    publicationAmountToMicro, publicationDateTimeInAccount, publicationError,
    reconcileSnapchatPublication, reviewSnapchatPublication, saveSnapchatPublicationDraft,
} from "../../services/snapchatCampaignPublication";

const EMPTY = { campaignName: "", groupName: "", creativeName: "", adName: "",
    headline: "", callToAction: "SHOP_NOW", url: "", budget: "", budgetMode: "daily", cap: "",
    start: "", end: "", country: "", pixel: "", gender: "", minAge: "", maxAge: "",
    bidStrategy: "AUTO_BID", bidAmount: "", expansion: false, placement: "AUTOMATIC",
    window: "SWIPE_28DAY_VIEW_1DAY", product: "", variant: "", reason: "" };
const STAGES = ["الحملة", "المجموعة", "الإبداع", "الإعلان"];
const NAME_FIELDS = ["campaign_name", "group_name", "creative_name", "ad_name"];
const PLACEMENT_BUNDLES = {
    CHAT_USER: ["CHAT_FEED", "INTERSTITIAL_USER"],
    CHAT_CONTENT: ["CHAT_FEED", "INTERSTITIAL_CONTENT"],
};
const PLACEMENT_LABELS = {
    CHAT_FEED: "المحادثات", INTERSTITIAL_USER: "بين قصص الأصدقاء",
    INTERSTITIAL_CONTENT: "بين محتوى الناشرين", INTERSTITIAL_SPOTLIGHT: "بين محتوى Spotlight",
    INSTREAM: "داخل محتوى الناشرين", PUBLIC_STORIES_INSTREAM: "داخل القصص العامة",
};
const STATUS = { draft: "مسودة محفوظة", previewed: "معاينة بانتظار الاعتماد", approved: "معتمدة بانتظار التنفيذ",
    running: "جارٍ الإنشاء النشط والتحقق", interrupted: "العملية تحتاج مراجعة أو استئنافًا", completed: "تم الإنشاء والتحقق بحالة نشطة" };
const productId = (product) => String(product?.salla_product_id || product?.mezan_product_id || product?.id || "");
const cls = "mt-1 min-h-11 w-full rounded-lg border border-slate-300 bg-white px-3 text-sm text-slate-900 disabled:bg-slate-100";

function Field({ label, value, onChange, type = "text", testId, maxLength, required = true }) {
    return <label className="block text-sm">{label}<input className={cls} type={type} required={required}
        value={value} maxLength={maxLength} data-testid={testId}
        onChange={(event) => onChange(event.target.value)} /></label>;
}

export default function SnapchatCampaignPublicationPanel({ ownerId, accountId = "", onChanged, readiness: sharedReadiness }) {
    const [accounts, setAccounts] = useState([]);
    const [executionEnabled, setExecutionEnabled] = useState(false);
    const [activationEnabled, setActivationEnabled] = useState(false);
    const [selectedAccount, setSelectedAccount] = useState(accountId);
    const [form, setForm] = useState(EMPTY);
    const [products, setProducts] = useState([]);
    const [query, setQuery] = useState("");
    const [media, setMedia] = useState(null);
    const [profile, setProfile] = useState("");
    const [job, setJob] = useState(null);
    const [jobs, setJobs] = useState([]);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState("");
    const [notice, setNotice] = useState("");
    const [following, setFollowing] = useState(false);
    const scope = JSON.stringify([String(ownerId || ""), selectedAccount]);
    const currentScope = useRef(scope);
    const displayedOwner = useRef(ownerId);
    const displayedScope = useRef(scope);
    currentScope.current = scope;
    const pendingPreview = useRef(null);
    const busyRef = useRef(false);
    const account = accounts.find((item) => item.account_id === selectedAccount);
    const product = products.find((item) => productId(item) === form.product);
    const allowed = Boolean(ownerId && account?.management_allowed && account?.creative_allowed);
    const editable = !job || ["draft", "previewed"].includes(job.status);
    const same = (context) => JSON.stringify([context?.ownerId, context?.accountId]) === currentScope.current;

    useEffect(() => { setSelectedAccount(accountId); }, [accountId]);
    useEffect(() => {
        let live = true;
        displayedOwner.current = ownerId;
        setAccounts([]); setJobs([]); setExecutionEnabled(false); setActivationEnabled(false);
        if (!ownerId) return undefined;
        // A failed history read must not hide independent, verified readiness.
        Promise.resolve(sharedReadiness || getSnapchatManagementReadiness()).then((readiness) => {
            if (live) { setAccounts(readiness.accounts || []);
                setExecutionEnabled(readiness.execution_enabled === true);
                setActivationEnabled(readiness.activation_enabled === true); }
        }).catch((failure) => { if (live) setError(publicationError(failure)); });
        listSnapchatPublications().then((rows) => { if (live) setJobs(rows); })
            .catch((failure) => { if (live) setError(publicationError(failure)); });
        return () => { live = false; };
    }, [ownerId, sharedReadiness]);
    useEffect(() => {
        pendingPreview.current = null;
        displayedScope.current = scope;
        setForm({ ...EMPTY }); setMedia(null); setProfile(""); setJob(null);
        setFollowing(false); setError(""); setNotice(""); setProducts([]);
        busyRef.current = false; setBusy(false);
    }, [ownerId, selectedAccount]);

    async function search() {
        const captured = currentScope.current;
        try {
            const result = await searchCampaignProductsV2({ page: 1, perPage: 30, query });
            if (captured === currentScope.current) setProducts(result.items || []);
        } catch (failure) { if (captured === currentScope.current) setError(publicationError(failure)); }
    }

    async function perform(action, { follow = false } = {}) {
        if (busyRef.current) return;
        const captured = currentScope.current;
        busyRef.current = captured; setBusy(true); setError("");
        try {
            const value = await action();
            if (captured !== currentScope.current) return;
            if (value?.publication_id) {
                setJob(value);
                if (follow) setFollowing(true);
                setJobs((rows) => [value, ...rows.filter((row) => row.publication_id !== value.publication_id)]);
                if (value.status === "completed") onChanged?.();
            }
        } catch (failure) {
            if (captured === currentScope.current) setError(publicationError(failure));
        } finally {
            if (busyRef.current === captured) busyRef.current = false;
            if (captured === currentScope.current) setBusy(false);
        }
    }

    useEffect(() => {
        if (!following || !job?.publication_id) return undefined;
        const captured = currentScope.current;
        const id = job.publication_id;
        let live = true, timer, attempts = 0;
        const read = async () => {
            try {
                const value = await getSnapchatPublication(id);
                if (!live || captured !== currentScope.current) return;
                setJob(value);
                if (["completed", "interrupted"].includes(value.status)) {
                    setFollowing(false);
                    if (value.status === "completed") onChanged?.();
                    return;
                }
            } catch (failure) {
                if (!live || captured !== currentScope.current) return;
                setError(publicationError(failure)); setFollowing(false); return;
            }
            if (++attempts < 120) timer = setTimeout(read, 1500);
            else { setFollowing(false); setNotice("ما زالت العملية محفوظة؛ حدّث النتيجة لاحقًا."); }
        };
        timer = setTimeout(read, 500);
        return () => { live = false; clearTimeout(timer); };
    }, [following, job?.publication_id, onChanged]);

    function field(key, value) {
        setForm((current) => ({ ...current, [key]: value, ...(key === "product" ? { variant: "",
            url: products.find((item) => productId(item) === value)?.destination_url
                || products.find((item) => productId(item) === value)?.url || "" } : {}) }));
        pendingPreview.current = null; setJob(null);
    }

    async function preview(event, draftOnly = false) {
        event.preventDefault();
        await perform(async () => {
            if (!allowed || !media?.ready_for_creative || !profile || !product) {
                throw new Error("اختر الحساب والمنتج والفيديو الجاهز والملف العام أولًا.");
            }
            if (!pendingPreview.current) {
                pendingPreview.current = {
                    account_id: selectedAccount, currency: account.currency, product_id: form.product,
                    product_variant_id: form.variant || null, media_upload_id: media.upload_id,
                    profile_id: profile, pixel_id: form.pixel, campaign_name: form.campaignName,
                    group_name: form.groupName, creative_name: form.creativeName, ad_name: form.adName,
                    headline: form.headline, call_to_action: form.callToAction, destination_url: form.url,
                    ...(form.budgetMode === "lifetime" ? { lifetime_budget_micro: publicationAmountToMicro(form.budget) }
                        : { daily_budget_micro: publicationAmountToMicro(form.budget) }),
                    ...(form.cap ? { lifetime_spend_cap_micro: publicationAmountToMicro(form.cap) } : {}),
                    start_time: publicationDateTimeInAccount(form.start, account.timezone),
                    ...(form.end ? { end_time: publicationDateTimeInAccount(form.end, account.timezone) } : {}),
                    account_timezone: account.timezone, country: form.country,
                    targeting: { regulated_content: false, geos: [{ country_code: form.country.toLowerCase() }],
                        ...((form.gender || form.minAge || form.maxAge) ? { demographics: [{
                            ...(form.gender ? { gender: form.gender } : {}),
                            ...(form.minAge ? { min_age: form.minAge } : {}),
                            ...(form.maxAge ? { max_age: form.maxAge } : {}),
                        }] } : {}),
                        ...(form.expansion ? { enable_targeting_expansion: true, auto_expansion_options: {
                            interest_expansion_option: { enabled: true }, custom_audience_expansion_option: { enabled: true },
                        } } : {}),
                    },
                    bid_strategy: form.bidStrategy,
                    ...(form.bidStrategy !== "AUTO_BID" ? { bid_micro: publicationAmountToMicro(form.bidAmount) } : {}),
                    placement_v2: form.placement === "AUTOMATIC" ? { config: "AUTOMATIC" }
                        : { config: "CUSTOM", platforms: ["SNAPCHAT"], snapchat_positions: PLACEMENT_BUNDLES[form.placement] },
                    conversion_window: form.window, reason: form.reason,
                    idempotency_key: "mzpub-" + window.crypto.randomUUID(),
                };
            }
            return draftOnly ? saveSnapchatPublicationDraft(pendingPreview.current)
                : previewSnapchatPublication(pendingPreview.current);
        });
    }

    function reopen(value) {
        if (value.account_id !== selectedAccount) { setError("اختر حساب هذه العملية أولًا."); return; }
        setJob(value); setFollowing(false); setError(""); setNotice("");
    }

    if (displayedOwner.current !== ownerId || displayedScope.current !== scope) {
        return <section dir="rtl" role="status">جارٍ تحميل نطاق المالك الحالي…</section>;
    }
    return <section dir="rtl" className="space-y-4 rounded-2xl border border-slate-200 bg-white p-4"
        data-testid="snapchat-publication-panel">
        <h3 className="text-base font-black">إنشاء حملة متكاملة نشطة مباشرةً</h3>
        <p className="text-sm text-slate-600">تنشأ الحملة والمجموعة والإعلان نشطة مباشرةً، وقد يبدأ الصرف ضمن حدود سناب المعتمدة في الخطة. الهدف مبيعات وتحسين الشراء. راجع الميزانية والوقت والاستهداف والمزايدة قبل اعتماد الإنشاء والتشغيل.</p>
        {!executionEnabled && <p role="status" className="text-sm">تنفيذ عمليات Snapchat متوقف حاليًا.</p>}
        {!activationEnabled && <p role="status" className="text-sm">التشغيل المباشر غير متاح حاليًا؛ لا يمكن إنشاء هذه الخطة حتى يتاح.</p>}
        {error && <p role="alert" className="text-sm text-rose-700">{error}</p>}
        {notice && <p role="status">{notice}</p>}
        <label className="block text-sm">الحساب الإعلاني<select className={cls} value={selectedAccount}
            disabled={busy} data-testid="publication-account"
            onChange={(event) => setSelectedAccount(event.target.value)}>
            <option value="">اختر الحساب</option>
            {accounts.map((item) => <option key={item.account_id} value={item.account_id}>{item.display_name} · {item.currency}</option>)}
        </select></label>
        {ownerId && <form onSubmit={preview} className="space-y-4">
            <fieldset disabled={busy || !editable} className="space-y-3">
                <div className="flex items-end gap-2"><label className="flex-1 text-sm">بحث المنتجات<input
                    className={cls} value={query} onChange={(event) => setQuery(event.target.value)} /></label>
                    <button type="button" onClick={search} className="min-h-11 rounded-lg border px-4">بحث</button></div>
                <label className="block text-sm">المنتج<select className={cls} required value={form.product}
                    data-testid="publication-product" onChange={(event) => field("product", event.target.value)}>
                    <option value="">اختر المنتج</option>
                    {products.map((item) => <option key={productId(item)} value={productId(item)}>{item.name}</option>)}
                </select></label>
                {product && <div className="flex items-center gap-3 rounded-lg bg-slate-50 p-3 text-sm">
                    {product.image_url && <img src={product.image_url} alt="" className="h-16 w-16 rounded-lg object-cover" />}
                    <span>{product.name} · {product.price?.amount ?? product.price ?? "السعر غير متاح"} {product.currency || "SAR"}</span>
                </div>}
                {product?.variants?.length > 0 && <label className="block text-sm">الخيار<select className={cls}
                    value={form.variant} onChange={(event) => field("variant", event.target.value)}>
                    <option value="">المنتج كاملًا</option>{product.variants.map((item) => {
                        const id = String(item.id || item.variant_id || "");
                        return <option key={id} value={id}>{item.display_name || item.name || item.sku || id}</option>;
                    })}</select></label>}
                <div className="grid gap-3 sm:grid-cols-2">
                    <Field label="اسم الحملة" value={form.campaignName} onChange={(v) => field("campaignName", v)} maxLength={200} />
                    <Field label="اسم المجموعة" value={form.groupName} onChange={(v) => field("groupName", v)} maxLength={200} />
                    <Field label="اسم الإبداع" value={form.creativeName} onChange={(v) => field("creativeName", v)} maxLength={200} />
                    <Field label="اسم الإعلان" value={form.adName} onChange={(v) => field("adName", v)} maxLength={200} />
                    <Field label="العنوان" value={form.headline} onChange={(v) => field("headline", v)} maxLength={34} />
                    <label className="block text-sm">زر الدعوة<select className={cls} required
                        data-testid="publication-cta" value={form.callToAction}
                        onChange={(event) => field("callToAction", event.target.value)}>
                        <option value="SHOP_NOW">تسوق الآن</option><option value="ORDER_NOW">اطلب الآن</option>
                    </select></label>
                    <Field label="رابط المنتج HTTPS" type="url" value={form.url} onChange={(v) => field("url", v)} />
                    <label className="block text-sm">نوع الميزانية<select className={cls}
                        data-testid="publication-budget-mode" value={form.budgetMode}
                        onChange={(event) => field("budgetMode", event.target.value)}>
                        <option value="daily">يومية</option><option value="lifetime">إجمالية طوال المدة</option>
                    </select></label>
                    <Field label={(form.budgetMode === "lifetime" ? "ميزانية المجموعة الإجمالية · " : "ميزانية المجموعة اليومية · ") + (account?.currency || "اختر الحساب")}
                        value={form.budget} onChange={(v) => field("budget", v)} testId="publication-budget" />
                    <Field label={"سقف إنفاق الحملة الإجمالي · " + (account?.currency || "عملة الحساب") + " · اختياري"}
                        value={form.cap} onChange={(v) => field("cap", v)} testId="publication-cap" required={false} />
                    <Field label={"وقت البدء بتوقيت الحساب · " + (account?.timezone || "غير موثق")}
                        type="datetime-local" value={form.start}
                        onChange={(v) => field("start", v)} testId="publication-start" />
                    <Field label={"وقت الانتهاء بتوقيت الحساب · " + (account?.timezone || "غير موثق")}
                        type="datetime-local" value={form.end} required={form.budgetMode === "lifetime"}
                        onChange={(v) => field("end", v)} testId="publication-end" />
                    <Field label="رمز البلد من حرفين" value={form.country} onChange={(v) => field("country", v)} maxLength={2} testId="publication-country" />
                    <label className="block text-sm">الجنس<select className={cls} value={form.gender}
                        data-testid="publication-gender" onChange={(event) => field("gender", event.target.value)}>
                        <option value="">الجميع</option><option value="MALE">رجال</option><option value="FEMALE">نساء</option>
                    </select></label>
                    <Field label="الحد الأدنى للعمر · اختياري" type="number" required={false}
                        value={form.minAge} onChange={(v) => field("minAge", v)} />
                    <Field label="الحد الأعلى للعمر · اختياري" type="number" required={false}
                        value={form.maxAge} onChange={(v) => field("maxAge", v)} />
                    <label className="block text-sm">استراتيجية المزايدة<select className={cls} value={form.bidStrategy}
                        onChange={(event) => field("bidStrategy", event.target.value)}>
                        <option value="AUTO_BID">أقل تكلفة تلقائيًا</option><option value="TARGET_COST">تكلفة شراء مستهدفة</option>
                        <option value="LOWEST_COST_WITH_MAX_BID">أقل تكلفة مع حد للمزايدة</option>
                    </select></label>
                    {form.bidStrategy !== "AUTO_BID" && <Field label={"قيمة المزايدة · " + (account?.currency || "عملة الحساب")}
                        value={form.bidAmount} onChange={(v) => field("bidAmount", v)} />}
                    <label className="block text-sm">المواضع الإعلانية<select className={cls} value={form.placement}
                        data-testid="publication-placement"
                        onChange={(event) => field("placement", event.target.value)}>
                        <option value="AUTOMATIC">تلقائية</option>
                        <option value="CHAT_USER">المحادثات وبين قصص الأصدقاء</option>
                        <option value="CHAT_CONTENT">المحادثات وبين محتوى الناشرين</option>
                    </select></label>
                    <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={form.expansion}
                        onChange={(event) => field("expansion", event.target.checked)} />السماح لسناب بتوسيع الاهتمامات والجمهور المخصص</label>
                    <label className="block text-sm">Snap Pixel<select className={cls} required value={form.pixel}
                        onChange={(event) => field("pixel", event.target.value)}>
                        <option value="">اختر Pixel</option>{(account?.pixels || []).map((item) =>
                            <option key={item.pixel_id} value={item.pixel_id}>{item.display_name}</option>)}
                    </select></label>
                    <label className="block text-sm">نافذة التحويل<select className={cls} value={form.window}
                        onChange={(event) => field("window", event.target.value)}>
                        <option value="SWIPE_28DAY_VIEW_1DAY">نقر 28 يومًا ومشاهدة يوم</option>
                        <option value="SWIPE_7DAY">نقر 7 أيام</option>
                    </select></label>
                    <Field label="سبب إنشاء الحملة" value={form.reason} onChange={(v) => field("reason", v)} maxLength={500} />
                </div>
                <SnapchatMediaUploadPanel ownerId={ownerId} accountId={selectedAccount}
                    accountName={account?.display_name || ""} allowed={allowed} disabled={busy || !editable || !executionEnabled}
                    profileId={profile} onProfileChange={(id, context) => { if (same(context)) { setProfile(id); setJob(null); pendingPreview.current = null; } }}
                    onClear={(context) => { if (same(context)) { setMedia(null); setJob(null); } }}
                    onReady={(value, context) => { if (same(context) && value.ready_for_creative === true
                        && value.account_id === selectedAccount) { setMedia(value); setJob(null); pendingPreview.current = null; } }} />
            </fieldset>
            <button type="submit" disabled={busy || !editable || !allowed || !media?.ready_for_creative || !profile}
                data-testid="publication-preview" className="min-h-11 rounded-lg bg-amber-300 px-4 font-bold">معاينة الحملة كاملة</button>
            <button type="button" disabled={busy || !editable || !allowed || !media?.ready_for_creative || !profile}
                data-testid="publication-save-draft" className="min-h-11 rounded-lg border px-4"
                onClick={(event) => preview(event, true)}>حفظ المسودة كاملة</button>
            {pendingPreview.current && !job && <button type="button" disabled={busy} className="min-h-11 border px-4"
                onClick={() => perform(() => getSnapchatPublicationByKey(pendingPreview.current.idempotency_key))}>استعادة نتيجة المعاينة</button>}
        </form>}
        {job && <article className="space-y-3 rounded-xl bg-slate-50 p-3" data-testid="publication-progress">
            <strong>{STATUS[job.status] || job.status}</strong>
            <p className="text-sm">ميزانية المجموعة {job.plan?.lifetime_budget_micro ? "الإجمالية" : "اليومية"}: {(Number(job.plan?.lifetime_budget_micro ?? job.plan?.daily_budget_micro) / 1_000_000).toLocaleString("ar-SA")} {job.plan?.currency}
                {" · "}{job.plan?.country?.toUpperCase()}{" · "}{job.plan?.start_time}{job.plan?.end_time ? " ← " + job.plan.end_time : ""}</p>
            <p className="text-sm">سقف الحملة: {job.plan?.lifetime_spend_cap_micro
                ? (job.plan.lifetime_spend_cap_micro / 1_000_000).toLocaleString("ar-SA") + " " + job.plan.currency
                : "لم يُحدد سقف إجمالي"} · الرسوم والضرائب المتوقعة: غير متاحة من Snapchat.</p>
            <p className="text-sm">الاستهداف: {job.plan?.country?.toUpperCase()}
                {" · "}الجنس: {({ MALE: "رجال", FEMALE: "نساء" })[job.plan?.targeting?.demographics?.[0]?.gender] || "الجميع"}
                {" · "}العمر: {job.plan?.targeting?.demographics?.[0]?.min_age || "الافتراضي لدى سناب"}
                {job.plan?.targeting?.demographics?.[0]?.max_age ? "–" + job.plan.targeting.demographics[0].max_age : " فأكثر"}
                {" · "}الاهتمامات: {job.plan?.targeting?.interests?.length || 0} · الجماهير: {job.plan?.targeting?.segments?.length || 0}
                {" · "}المزايدة: {({ AUTO_BID: "أقل تكلفة تلقائيًا", TARGET_COST: "تكلفة شراء مستهدفة",
                    LOWEST_COST_WITH_MAX_BID: "أقل تكلفة مع حد للمزايدة" })[job.plan?.bid_strategy || "AUTO_BID"]}
                {job.plan?.bid_micro ? " · " + job.plan.bid_micro / 1_000_000 + " " + job.plan.currency : ""}</p>
            <p className="text-sm">زر الدعوة: {job.plan?.call_to_action === "ORDER_NOW" ? "اطلب الآن" : "تسوق الآن"}</p>
            <p className="text-sm">المواضع المعتمدة في الخطة: {job.plan?.placement_v2?.config === "CUSTOM"
                ? (job.plan.placement_v2.snapchat_positions || []).map((position) => PLACEMENT_LABELS[position] || position).join("، ")
                : "تلقائية"}</p>
            <p className="text-sm">{job.plan?.product_name} · {job.plan?.headline} · {job.plan?.destination_url}</p>
            <p className="text-sm">الخيار: {job.plan?.product_variant_id || "المنتج كاملًا"} · نافذة التحويل: {job.plan?.conversion_window}</p>
            <p className="break-all text-xs">Pixel: {job.plan?.pixel_id} · الملف العام: {job.plan?.profile_id} · الفيديو الموثق: {job.plan?.media_id}</p>
            <p className="text-xs">يضيف ميزان رمزًا فريدًا إلى أسماء هذه العملية. سبب الإنشاء: {job.plan?.reason}</p>
            <ol className="grid gap-2 sm:grid-cols-4">{(job.steps || []).map((step, index) =>
                <li key={step.action} className="rounded-lg border p-2">{STAGES[index]} · {job.plan?.[NAME_FIELDS[index]]}
                    <span className="block text-xs">{step.status === "completed" ? (step.configured_status === "ACTIVE" ? "تم التحقق · نشط" : "تم التحقق") : job.status === "running" && job.current_step === index ? "جارٍ الإنشاء" : "بانتظار الإنشاء"}</span>
                    <code className="block break-all text-xs" dir="ltr">{step.provider_entity_id || "بانتظار التحقق"}</code></li>)}</ol>
            {job.failure?.code && <p role="alert">{job.failure.code} · افحص النتيجة قبل الاستئناف.</p>}
            {job.status === "previewed" && <button type="button" disabled={busy || !job.confirm_token}
                data-testid="publication-approve" className="min-h-11 rounded-lg bg-amber-300 px-4"
                onClick={() => perform(() => approveSnapchatPublication(job))}>اعتماد الإنشاء والتشغيل المباشر</button>}
            {job.status === "draft" && <button type="button" disabled={busy}
                className="min-h-11 rounded-lg border px-4"
                onClick={() => perform(() => reviewSnapchatPublication(job.publication_id))}>معاينة المسودة والتحقق من جاهزيتها</button>}
            {job.status !== "completed" && job.status !== "running" && <button type="button" disabled={busy}
                data-testid="publication-review" className="min-h-11 rounded-lg border px-4"
                onClick={() => perform(() => reviewSnapchatPublication(job.publication_id))}>مراجعة الخطة المتبقية وتجديد اعتمادها</button>}
            {["approved", "interrupted"].includes(job.status) && <button type="button" disabled={busy || !executionEnabled || !activationEnabled || job.delivery_outcome_unknown}
                data-testid="publication-execute" className="min-h-11 rounded-lg bg-emerald-100 px-4"
                onClick={() => perform(() => executeSnapchatPublication(job.publication_id), { follow: true })}>{job.status === "approved" ? "إنشاء الحملة النشطة" : "استئناف العملية"}</button>}
            <button type="button" disabled={busy} className="min-h-11 rounded-lg border px-4"
                onClick={() => perform(() => getSnapchatPublication(job.publication_id))}>تحديث النتيجة</button>
            {job.status === "interrupted" && <button type="button" disabled={busy} data-testid="publication-reconcile"
                className="min-h-11 rounded-lg border px-4"
                onClick={() => perform(() => reconcileSnapchatPublication(job.publication_id))}>فحص النتيجة</button>}
            {job.delivery_outcome_unknown && <p role="alert">قد يكون الإعلان نشطًا وبدأ الصرف. افحص النتيجة؛ لن يعيد ميزان إرسال طلب إنشاء غير محسوم.</p>}
            {job.steps?.some((step) => step.configured_status === "ACTIVE") && job.status !== "completed" && <p role="status">المستويات التي اكتمل إنشاؤها نشطة وتبقى ظاهرة في سجل هذه العملية.</p>}
            {job.status === "completed" && <p role="status">أُنشئت الحملة والمجموعة والإعلان نشطة مباشرةً.
                مراجعة الإبداع: {job.review?.creative_review_status || "غير متاحة"} · تجهيز الإبداع: {job.review?.creative_packaging_status || "غير متاح"}
                · مراجعة الإعلان: {job.review?.ad_review_status || "غير متاحة"} · حالة التسليم لدى Snapchat: {JSON.stringify(job.review?.ad_delivery_status ?? "غير متاحة")}.</p>}
        </article>}
        <div className="space-y-2"><p className="text-sm font-bold">العمليات المحفوظة لهذا الحساب</p>
            {jobs.filter((item) => item.account_id === selectedAccount).map((item) => <button
                type="button" key={item.publication_id} disabled={busy} onClick={() => reopen(item)}
                className="block min-h-11 w-full rounded-lg border px-3 text-right">
                {item.plan?.campaign_name} · {STATUS[item.status] || item.status}</button>)}</div>
    </section>;
}

