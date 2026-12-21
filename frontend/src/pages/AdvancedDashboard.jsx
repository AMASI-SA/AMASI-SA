import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import PaymentFeeReview from "../components/PaymentFeeReview";
import { Link } from "react-router-dom";
import {
    AlertTriangle, ArrowRight, BarChart3, BriefcaseBusiness, ChevronDown, ChevronLeft,
    CircleDollarSign, Clock3, CreditCard, Instagram, Megaphone, PackageOpen,
    RefreshCw, ShieldCheck, ShoppingBag, ShoppingCart, Sparkles, TrendingUp, Truck, Trophy, UsersRound,
} from "lucide-react";
import { User } from "@phosphor-icons/react";
import { CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import api from "../lib/api";
import { useOptionalAuth } from "../context/AuthContext";
import { clearDashboardPlatformSpendCache } from "../lib/dashboardPlatformSpendClient";
import { demandRead } from "../lib/demandRead";
import MezanLiveSourcesCard from "../components/MezanLiveSourcesCard";
import ProductTrafficSources from "../components/ProductTrafficSources";
import DashboardPanel from "../components/DashboardPanel";
import DashboardTableScroll from "../components/DashboardTableScroll";
import CampaignResearchStatus from "../components/marketing/CampaignResearchStatus";
import CampaignAccountAnalysis from "../components/marketing/CampaignAccountAnalysis";
import AdvancedFilters, { defaultFilters, filtersToQueryString } from "../components/AdvancedFilters";
import AdsExecutiveBreakdownTable from "../components/AdsExecutiveBreakdownTable";
import DashboardAdsSpendCard from "../components/DashboardAdsSpendCard";
import PaymentMethodSetupNotice from "../components/PaymentMethodSetupNotice";
import LatestSoldProductsCard from "../components/LatestSoldProductsCard";
import { buildPaymentFeeRows, PaymentFeeEstimateDetails, PaymentFeeEstimateRowNote } from "../components/ProfitSummaryCard";
import { useOrders } from "../hooks/useOrders";
import useCampaignShadowJob from "../hooks/useCampaignShadowJob";
import useDashboardCardSnapshot from "../hooks/useDashboardCardSnapshot";
import { resolveOrderCampaign, campaignHoverKey } from "../lib/orderCampaignAttribution";
import CampaignHoverBadge from "../components/CampaignHoverBadge";
import useCampaignHover from "../hooks/useCampaignHover";
import { orderCityLabel } from "../lib/orderCityLabel";
import OrderCurrencyAmount from "../components/OrderCurrencyAmount";
import { mergeDashboardWithPlatformSpend, needsCanonicalDashboardSpendRefresh } from "../lib/dashboardPlatformSpendMerge";
import { dashboardRequestRangeKey } from "../lib/dashboardLatestResponseBroker";
import { dashboardExecutiveProfitState } from "../lib/dashboardExecutiveProfit";
import { financialCohortCompleteness, paymentFeeCompleteness } from "../lib/paymentFeeCompleteness";
import { createDashboardFetchAdmission } from "../lib/dashboardFetchAdmission";
import { DASHBOARD_ADS_PROVIDERS, dashboardAvailableAmount, dashboardCanonicalSpendMatches,
    dashboardIndependentProviderAmount, dashboardIndependentProviderSpendMatches,
    getDashboardAdsSpend } from "../services/dashboardAdsSpend";
import {
    DASHBOARD_CARD_REQUEST_TIMEOUT_MS,
    EXECUTIVE_REFRESH_MS,
    PERIOD_SUMMARY_REFRESH_MS,
    TOP_PRODUCTS_REFRESH_MS,
    dashboardCardQuery,
    nextDashboardCardReadAt,
} from "../services/dashboardCardSnapshot";
import { buildMezanProductCostHref, buildMissingMezanCostHref } from "../lib/mezanV2CostLinks";
import {
    DASHBOARD_AUTO_REFRESH_MS,
    ABANDONED_CARTS_DASHBOARD_AUTO_SYNC,
    dashboardOrdersSignature,
    shouldRefreshDashboardForOrders,
} from "../lib/dashboardLiveRefresh";

const PLATFORM_META = [
    { key: "snapchat", label: "سناب شات", color: "#f59e0b" },
    { key: "tiktok", label: "تيك توك", color: "#111827" },
    { key: "meta", label: "Meta", color: "#2563eb" },
    { key: "google", label: "Google Ads", color: "#059669" },
];

const money = (value) => Number(value || 0).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const integer = (value) => Number(value || 0).toLocaleString("en-US", { maximumFractionDigits: 0 });
const CARTS_AUTO_REFRESH_MS = 15_000;
const EMPTY_PRODUCT_SUMMARY = Object.freeze({});

function finiteFinancialValue(value, { nonnegative = false } = {}) {
    if (value === null || value === undefined || value === "" || typeof value === "boolean") return null;
    const parsed = Number(value);
    if (!Number.isFinite(parsed) || (nonnegative && parsed < 0)) return null;
    return parsed;
}

function optionalMoney(value) {
    const parsed = finiteFinancialValue(value);
    return parsed === null ? "—" : money(parsed);
}

export function dashboardSpendDisplay(value, dataState = "") {
    const parsed = finiteFinancialValue(value, { nonnegative: true });
    const state = String(dataState || "");
    if (state === "confirmed_no_data") return parsed === null ? "لا توجد بيانات" : "غير مكتمل";
    if (state === "unknown_incomplete" || state === "incomplete") return "غير مكتمل";
    if (state === "not_connected") return parsed === 0 ? "غير متصل" : "غير مكتمل";
    if (state === "confirmed_zero") return parsed === 0 ? money(0) : "غير مكتمل";
    if (state === "confirmed_data") return parsed !== null && parsed > 0 ? money(parsed) : "غير مكتمل";
    if (state === "provisional_zero") return parsed === 0 ? money(0) : "غير مكتمل";
    if (state === "provisional_data") return parsed !== null && parsed >= 0 ? money(parsed) : "غير مكتمل";
    return parsed === null ? "غير مكتمل" : money(parsed);
}

export function aggregateDashboardAdsHistoryByMonth(daily = []) {
    const grouped = {};
    daily.forEach((row) => {
        const key = String(row?.date || "").slice(0, 7);
        if (!key) return;
        grouped[key] ||= { label: key, snapchat: 0, tiktok: 0, meta: 0, google: 0 };
        PLATFORM_META.forEach(({ key: provider }) => {
            const amount = finiteFinancialValue(row?.[provider], { nonnegative: true });
            if (amount === null || grouped[key][provider] === null) {
                grouped[key][provider] = null;
            } else {
                grouped[key][provider] += amount;
            }
        });
    });
    return Object.values(grouped);
}

function Panel({ children, className = "", testid, title }) {
    return <DashboardPanel title={title} data-testid={testid} className={`min-w-0 max-w-full overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-sm ${className}`}>{children}</DashboardPanel>;
}

const AI_ACTIONS = {
    REVIEW_TRACKING: { label: "مراجعة التتبع", tone: "border-violet-200 bg-violet-50 text-violet-700" },
    REVIEW_ATTRIBUTION: { label: "مراجعة إسناد التحويلات", tone: "border-violet-200 bg-violet-50 text-violet-700" },
    REVIEW_TARGETING: { label: "مراجعة الاستهداف", tone: "border-violet-200 bg-violet-50 text-violet-700" },
    REVIEW_PRODUCT_PRICE: { label: "مراجعة سعر المنتج", tone: "border-violet-200 bg-violet-50 text-violet-700" },
    REVIEW_PRODUCT_PAGE: { label: "مراجعة صفحة المنتج", tone: "border-violet-200 bg-violet-50 text-violet-700" },
    CREATE_TEST_DRAFT: { label: "تجهيز مسودة اختبار", tone: "border-violet-200 bg-violet-50 text-violet-700" },
    RESUME_CAMPAIGN: { label: "تفعيل مقترح للحملة", tone: "border-violet-200 bg-violet-50 text-violet-700" },
    CHANGE_BUDGET: { label: "مراجعة الميزانية", tone: "border-violet-200 bg-violet-50 text-violet-700" },
    CHANGE_BIDDING: { label: "مراجعة المزايدة", tone: "border-violet-200 bg-violet-50 text-violet-700" },

    CONTINUE: { label: "استمرار", tone: "border-sky-200 bg-sky-50 text-sky-700" },
    MONITOR: { label: "مراقبة", tone: "border-amber-200 bg-amber-50 text-amber-700" },
    NO_ACTION_INSUFFICIENT_DATA: { label: "بيانات غير كافية", tone: "border-slate-200 bg-slate-50 text-slate-600" },
    PAUSE_AD: { label: "إيقاف الإعلان", tone: "border-red-200 bg-red-50 text-red-700" },
    PAUSE_ADSET: { label: "إيقاف المجموعة", tone: "border-red-200 bg-red-50 text-red-700" },
    PAUSE_CAMPAIGN: { label: "إيقاف الحملة", tone: "border-red-200 bg-red-50 text-red-700" },
    DECREASE_BUDGET: { label: "خفض الميزانية", tone: "border-orange-200 bg-orange-50 text-orange-700" },
    INCREASE_BUDGET: { label: "زيادة الميزانية", tone: "border-emerald-200 bg-emerald-50 text-emerald-700" },
    TEST_NEW_CREATIVE: { label: "اختبار إبداع جديد", tone: "border-fuchsia-200 bg-fuchsia-50 text-fuchsia-700" },
    REFRESH_CREATIVE: { label: "تحديث الإبداع", tone: "border-fuchsia-200 bg-fuchsia-50 text-fuchsia-700" },
    TEST_NEW_HOOK: { label: "اختبار خطاف جديد", tone: "border-fuchsia-200 bg-fuchsia-50 text-fuchsia-700" },
    STORY_AD: { label: "إعلان ستوري", tone: "border-fuchsia-200 bg-fuchsia-50 text-fuchsia-700" },
    REVIEW_AUDIENCE: { label: "مراجعة الجمهور", tone: "border-violet-200 bg-violet-50 text-violet-700" },
    REVIEW_PRODUCT: { label: "مراجعة المنتج", tone: "border-violet-200 bg-violet-50 text-violet-700" },
    REVIEW_OFFER: { label: "مراجعة العرض", tone: "border-violet-200 bg-violet-50 text-violet-700" },
    REVIEW_PRODUCT_PAGE: { label: "مراجعة صفحة المنتج", tone: "border-violet-200 bg-violet-50 text-violet-700" },
    CHANGE_PRODUCT_TITLE: { label: "تغيير اسم المنتج", tone: "border-indigo-200 bg-indigo-50 text-indigo-700" },
    CHANGE_PRODUCT_DESCRIPTION: { label: "تغيير وصف المنتج", tone: "border-indigo-200 bg-indigo-50 text-indigo-700" },
    CHANGE_HERO_IMAGE: { label: "تغيير صورة العرض", tone: "border-indigo-200 bg-indigo-50 text-indigo-700" },
    REORDER_PRODUCT_IMAGES: { label: "ترتيب صور المنتج", tone: "border-indigo-200 bg-indigo-50 text-indigo-700" },
    REVIEW_PRICE: { label: "مراجعة السعر", tone: "border-indigo-200 bg-indigo-50 text-indigo-700" },
    REVIEW_SHIPPING_COST: { label: "مراجعة تكلفة الشحن", tone: "border-violet-200 bg-violet-50 text-violet-700" },
    REVIEW_CHECKOUT: { label: "مراجعة إتمام الطلب", tone: "border-violet-200 bg-violet-50 text-violet-700" },
    REVIEW_PAYMENT: { label: "مراجعة الدفع", tone: "border-violet-200 bg-violet-50 text-violet-700" },
    INVESTIGATE_ABANDONED_CARTS: { label: "فحص السلات المتروكة", tone: "border-violet-200 bg-violet-50 text-violet-700" },
    INVESTIGATE_WEBSITE: { label: "فحص المتجر", tone: "border-rose-200 bg-rose-50 text-rose-700" },
    INVESTIGATE_TRACKING: { label: "فحص التتبع", tone: "border-violet-200 bg-violet-50 text-violet-700" },
    FIX_TRACKING: { label: "إصلاح التتبع", tone: "border-rose-200 bg-rose-50 text-rose-700" },
    FIX_DESTINATION_URL: { label: "إصلاح رابط المنتج", tone: "border-rose-200 bg-rose-50 text-rose-700" },
    RESTORE_PRODUCT_VISIBILITY: { label: "إظهار المنتج", tone: "border-rose-200 bg-rose-50 text-rose-700" },
    REVIEW_INVENTORY: { label: "مراجعة المخزون", tone: "border-teal-200 bg-teal-50 text-teal-700" },
    RESTOCK_PRODUCT: { label: "إعادة توريد المنتج", tone: "border-teal-200 bg-teal-50 text-teal-700" },
    EXTEND_PROMOTION: { label: "تمديد العرض المقترح", tone: "border-indigo-200 bg-indigo-50 text-indigo-700" },
};

const AI_LEVELS = { campaign: "حملة", ad_group: "مجموعة", ad: "إعلان" };
const AI_ROOT_CAUSES = {
    CAMPAIGN: "الحملة", CREATIVE: "الإبداع", AUDIENCE: "الجمهور", PRODUCT: "المنتج",
    OFFER: "العرض", LANDING_PAGE: "صفحة الهبوط", ADD_TO_CART: "الإضافة للسلة",
    CHECKOUT: "إتمام الطلب", SHIPPING: "الشحن", PAYMENT: "الدفع", WEBSITE: "المتجر",
    TRACKING: "التتبع", ATTRIBUTION: "الإسناد", SEASONALITY: "الموسمية", INVENTORY: "المخزون",
    PRODUCT_VISIBILITY: "ظهور المنتج", PRODUCT_URL: "رابط المنتج", NORMAL_VARIANCE: "تذبذب طبيعي",
    INSUFFICIENT_DATA: "بيانات غير كافية", UNKNOWN: "غير محسوم",
};

function aiActionMeta(item) {
    const key = String(item?.recommended_action || "MONITOR");
    return AI_ACTIONS[key] || {
        label: key.replaceAll("_", " "),
        tone: "border-violet-200 bg-violet-50 text-violet-700",
    };
}

export function CampaignAdvisorCard() {
    const [snapshot, setSnapshot] = useState(null);
    const monitorJob = useCampaignShadowJob(api, "/ads-manager/ai-monitor/manual", 3);
    const shadowJob = useCampaignShadowJob(api, "/ads-manager/ai-monitor/unified-shadow");
    const unifiedShadow = shadowJob.snapshot?.result;
    const [loading, setLoading] = useState(true);
    const [approving, setApproving] = useState({});
    const completedMonitor = monitorJob.snapshot?.result?.snapshot_id;
    useEffect(() => {
        let active = true;
        const load = async () => {
            try {
                const { data } = await api.get("/ads-manager/ai-monitor/latest");
                if (active) setSnapshot(data);
            } catch {
                // A failed refresh does not erase the last saved analysis.
            } finally {
                if (active) setLoading(false);
            }
        };
        load();
        return () => { active = false; };
    }, [completedMonitor]);
    const latestJob = [monitorJob.snapshot?.job, shadowJob.snapshot?.job].filter(Boolean)
        .sort((left, right) => Math.max(...[right.requested_at, right.started_at, right.finished_at].map((v) => Date.parse(v) || 0))
            - Math.max(...[left.requested_at, left.started_at, left.finished_at].map((v) => Date.parse(v) || 0)))[0];
    const activeKind = latestJob?.active ? latestJob.kind : null;
    const recommendations = (snapshot?.recommendations || []).filter((item) => ["snapchat", "meta", "google"].includes(item.provider));
    const visible = [...recommendations].sort((a, b) => ({ critical: 4, high: 3, medium: 2, low: 1 }[b.priority] || 0) - ({ critical: 4, high: 3, medium: 2, low: 1 }[a.priority] || 0)).slice(0, 5);
    const urgent = recommendations.filter((item) => ["PAUSE_AD", "PAUSE_ADSET", "PAUSE_CAMPAIGN", "DECREASE_BUDGET"].includes(item.recommended_action)).length;
    const scale = recommendations.filter((item) => item.recommended_action === "INCREASE_BUDGET").length;
    const shadowDiagnostics = (unifiedShadow?.levels || []).map((level) =>
        `${level.level}: مقارنة ${integer(level.compared_nonzero_rows)} · ناقص ${integer(level.unified_incomplete_rows)} · اختلاف ${integer(level.mismatch_count)}`
    ).join(" | ");
    const shadowErrors = (unifiedShadow?.errors || []).map((item) =>
        `${item.source}: ${item.code}`
    ).join(" | ");
    const approve = async (item) => {
        const canApprove = ["snapchat", "meta"].includes(item.provider) && item.action_type === "ads_write" && item.executable && item.approval_available;
        if (!canApprove) return;
        const action = item.recommended_action;
        const change = action?.startsWith("PAUSE_") ? "الإيقاف" : action === "DECREASE_BUDGET" ? `خفض الميزانية ${item.change_percent || 15}%` : `رفع الميزانية ${item.change_percent || 15}%`;
        if (!window.confirm(`موافقتك ستنفّذ ${change} على ${item.entity_name} في ${item.provider === "meta" ? "Meta" : "Snapchat"}. هل تريد المتابعة؟`)) return;
        setApproving((value) => ({ ...value, [item.recommendation_id]: true }));
        try {
            const { data } = await api.post(`/ads-manager/ai-monitor/recommendations/${encodeURIComponent(item.recommendation_id)}/approve`, { snapshot_id: snapshot.snapshot_id });
            setSnapshot((value) => ({ ...value, recommendations: (value.recommendations || []).map((row) => row.recommendation_id === item.recommendation_id ? { ...row, execution_status: data.status } : row) }));
            window.setTimeout(async () => {
                try {
                    const latest = await api.get("/ads-manager/ai-monitor/latest");
                    setSnapshot(latest.data);
                } catch { /* Keep the last saved analysis visible. */ }
            }, 6000);
        } catch (error) {
            window.alert(error?.response?.data?.detail?.message || "تعذّر تنفيذ التوصية بأمان. حدّث التحليل وحاول مجددًا.");
        } finally {
            setApproving((value) => ({ ...value, [item.recommendation_id]: false }));
        }
    };
    return <Panel className="border-violet-200" testid="advanced-campaign-ai-advisor" title="ملاحظات الذكاء على الحملات">
        <div className="flex min-h-14 flex-wrap items-center justify-between gap-2 border-b border-violet-800 bg-violet-700 px-4 py-3 text-white">
            <div>
                <h2 className="flex items-center gap-2 font-extrabold"><Sparkles className="h-5 w-5" />ملاحظات الذكاء على الحملات</h2>
                <p className="mt-1 text-[10px] text-violet-100">سناب وMeta وجوجل · تحليل وتوصيات في مكان واحد · التنفيذ بعد الاعتماد</p>
            </div>
            <div className="flex items-center gap-2 text-[10px] font-bold">
                <span className="rounded-full bg-white/15 px-2 py-1">هدر محتمل {integer(urgent)}</span>
                <span className="rounded-full bg-white/15 px-2 py-1">فرص توسعة {integer(scale)}</span>
            </div>
        </div>
        <div className="flex flex-wrap items-center justify-between gap-2 border-b bg-violet-50/60 px-4 py-2 text-[10px] text-violet-900">
            <span className="font-bold">{loading ? "جارٍ قراءة آخر تحليل…" : (snapshot?.available === false ? "المراقبة يدوية؛ اضغط تحديث المراقبة عند الحاجة." : snapshot?.summary || "المراقبة يدوية؛ اضغط تحديث المراقبة عند الحاجة.")}</span>
            <div className="flex items-center gap-3 whitespace-nowrap text-violet-600">
                <span className="flex items-center gap-1"><Clock3 className="h-3 w-3" />{snapshot?.generated_at ? relativeTime(snapshot.generated_at) : "بانتظار أول تشغيل"}</span>
                <span className="flex items-center gap-1"><ShieldCheck className="h-3 w-3" />Ads write فقط بعد موافقتك</span>
            </div>
        </div>
        <div className="flex flex-wrap items-center justify-between gap-2 border-b bg-violet-50 px-4 py-2 text-[10px] text-violet-900" data-testid="campaign-monitor-job">
            <span role="status">
                {monitorJob.error || (activeKind === "comparison" ? "مقارنة المصادر جارية؛ تتاح المراقبة بعد اكتمالها."
                    : monitorJob.snapshot?.job?.active
                    ? monitorJob.pollingPaused ? "التحليل مستمر؛ اضغط عرض الحالة لمتابعته." : "جارٍ تحليل الحملات في الخلفية…"
                    : monitorJob.snapshot?.job?.status === "failed" ? "تعذر إكمال التحليل؛ آخر تحليل محفوظ ظاهر إن توفر."
                    : monitorJob.snapshot?.result?.manual_job_status === "partial" ? "حُفظ تحليل جزئي؛ يمكنك طلب تحديث المراقبة لإكمال التحليل."
                    : "تشغيل يدوي · فترة الأداء الأساسية 3 أيام · التوصيات تحتاج اعتمادًا مستقلًا للتنفيذ.")}
            </span>
            <button type="button" onClick={monitorJob.refresh}
                disabled={monitorJob.busy || shadowJob.busy || activeKind === "comparison" || (activeKind === "monitor" && !monitorJob.pollingPaused)}
                className="rounded-lg bg-violet-700 px-3 py-1 font-bold text-white disabled:opacity-50">
                {monitorJob.snapshot?.job?.active ? "عرض الحالة" : "تحديث المراقبة"}
            </button>
        </div>
        <div className="flex flex-wrap items-center justify-between gap-2 border-b bg-slate-50 px-4 py-2 text-[10px] text-slate-600" data-testid="campaign-shadow-job">
            <span role="status">
                {shadowJob.error || (activeKind === "monitor" ? "المراقبة جارية؛ تتاح مقارنة المصادر بعد اكتمالها."
                    : shadowJob.snapshot?.job?.active
                    ? shadowJob.pollingPaused ? "المقارنة مستمرة؛ اضغط عرض الحالة لمتابعتها." : "جارٍ تحديث المقارنة في الخلفية…"
                    : shadowJob.snapshot?.job?.status === "failed" ? "تعذر تحديث المقارنة؛ آخر نتيجة محفوظة ظاهرة إن توفرت."
                    : shadowJob.snapshot?.generated_at ? `آخر مقارنة: ${relativeTime(shadowJob.snapshot.generated_at)}${shadowJob.snapshot.stale ? " · تحتاج تحديثًا" : ""}`
                    : "مقارنة مصادر البيانات اختيارية ومستقلة عن تحليل الحملات.")}
            </span>
            <button type="button" onClick={shadowJob.refresh}
                disabled={shadowJob.busy || monitorJob.busy || activeKind === "monitor" || (activeKind === "comparison" && !shadowJob.pollingPaused)}
                className="rounded-lg border border-slate-300 bg-white px-3 py-1 font-bold disabled:opacity-50">
                {shadowJob.snapshot?.job?.active ? "عرض الحالة" : "تحديث المقارنة"}
            </button>
        </div>
        {unifiedShadow && <div className={`border-b px-4 py-2 text-[10px] font-extrabold ${unifiedShadow.shadow_passed ? "border-emerald-200 bg-emerald-50 text-emerald-800" : "border-amber-200 bg-amber-50 text-amber-800"}`} data-testid="campaign-ai-unified-shadow-status">
            {unifiedShadow.cutover_active
                ? "Snapchat AI يعمل من المصدر الموحد V2 · V1 باقٍ كمراقب وRollback · التنفيذ ما زال بعد موافقتك فقط"
                : unifiedShadow.shadow_passed
                ? "Snapchat AI Shadow متطابق مع المصدر الموحد V2 · التحليل والقرارات ما زالت معزولة حتى اعتماد التحويل"
                : `Snapchat AI Shadow قيد المطابقة · ${shadowErrors || shadowDiagnostics || "لا توجد صفوف متقاطعة"} · V2 مصدر التحليل وV1 مراقب فقط`}
        </div>}
        <CampaignAccountAnalysis snapshot={snapshot} />
        {visible.length ? <div className="grid gap-2 p-3 lg:grid-cols-5">
            {visible.map((item) => {
                const action = aiActionMeta(item);
                const provider = item.provider === "google" ? "جوجل" : item.provider === "meta" ? "Meta" : "سناب";
                const executionLabel = item.execution_status === "completed" ? "تم التنفيذ" : item.execution_status === "verification_required" ? "بانتظار التحقق" : item.execution_status === "failed" ? "تعذر التنفيذ" : item.execution_status === "executing" ? "جارٍ التنفيذ…" : null;
                const blocked = Boolean(executionLabel);
                const canApprove = ["snapchat", "meta"].includes(item.provider) && item.action_type === "ads_write" && item.executable && item.approval_available;
                const rootCause = AI_ROOT_CAUSES[item.root_cause_category] || item.root_cause_category;
                return <div key={item.recommendation_id} className="min-w-0 rounded-xl border border-slate-200 bg-white p-3 hover:border-violet-300 hover:bg-violet-50/30">
                    <div className="flex items-center justify-between gap-2"><span className="text-[9px] font-black text-slate-400">{provider} · {AI_LEVELS[item.entity_level] || item.entity_level}</span><span className={`shrink-0 rounded-full border px-2 py-0.5 text-[9px] font-black ${action.tone}`}>{action.label}</span></div>
                    {item.account_name && <p className="mt-1 truncate text-[9px] font-extrabold text-slate-500">الحساب: {item.account_name}</p>}
                    <Link to={item.provider === "google" ? `/ads-manager?provider=google&tab=ai&account=${encodeURIComponent(item.account_id)}` : `/ads-manager?provider=${item.provider}`} className="mt-2 block truncate text-xs font-extrabold text-slate-900 hover:text-violet-700">{item.provider === "meta" && Number(item.campaign_ad_group_count) === 1 && Number(item.campaign_ad_count) === 1 && item.campaign_name ? item.campaign_name : item.entity_name}</Link>
                    {item.provider === "meta" && item.entity_level === "ad" && <p className="mt-1 truncate text-[9px] font-bold text-slate-400">الإعلان: {item.entity_name}</p>}
                    {item.provider === "google" && <p className="mt-1 text-[9px] text-slate-500">{item.campaign_name} · {item.period_native?.date_from} ← {item.period_native?.date_to} · {item.period_native?.currency_code}</p>}
                    <CampaignResearchStatus research={item.external_research} />
                    {rootCause && <p className="mt-1 truncate text-[9px] font-extrabold text-rose-700">السبب الجذري: {rootCause}</p>}
                    <p className="mt-1 line-clamp-2 text-[10px] leading-5 text-slate-600">{item.diagnosis || item.rationale}</p>
                    <div className="mt-2 flex items-center justify-between gap-2"><p className="text-[9px] font-bold text-violet-700">الثقة: {item.confidence === "high" ? "عالية" : item.confidence === "medium" ? "متوسطة" : "منخفضة"}</p>{item.provider === "google" && <Link to={`/ads-manager?provider=google&tab=ai&account=${encodeURIComponent(item.account_id)}`} className="text-[10px] font-bold text-violet-700">مراجعة في جوجل</Link>}{canApprove && <button type="button" disabled={approving[item.recommendation_id] || blocked} onClick={() => approve(item)} className="rounded-lg bg-violet-700 px-2 py-1 text-[9px] font-extrabold text-white disabled:bg-slate-300">{executionLabel || (approving[item.recommendation_id] ? "جارٍ التنفيذ…" : "موافقة وتنفيذ")}</button>}</div>
                </div>;
            })}
        </div> : <div className="p-5 text-center text-xs text-slate-400">{loading ? "جارٍ التحميل…" : "لا توجد الآن توصيات جديدة موثوقة."}</div>}
        {recommendations.length > 0 && <div className="border-t px-4 py-2 text-left"><Link to="/ads-manager/recommendations" className="text-[10px] font-extrabold text-violet-700">عرض جميع التوصيات ←</Link></div>}
    </Panel>;
}

function relativeTime(value, now = Date.now()) {
    if (!value) return "—";
    const date = new Date(value || 0);
    const seconds = Math.max(0, Math.floor((now - date.getTime()) / 1000));
    if (!Number.isFinite(seconds)) return "—";
    if (seconds < 60) return `منذ ${Math.max(1, seconds)} ثانية`;
    if (seconds < 3600) return `منذ ${Math.floor(seconds / 60)} دقيقة`;
    if (seconds < 86400) return `منذ ${Math.floor(seconds / 3600)} ساعة`;
    if (seconds < 2592000) return `منذ ${Math.floor(seconds / 86400)} يوم`;
    if (seconds < 31536000) return `منذ ${Math.floor(seconds / 2592000)} شهر`;
    return `منذ ${Math.floor(seconds / 31536000)} سنة`;
}

export function AbandonedCartsCard({ carts, summary = {} }) {
    const [visibleCount, setVisibleCount] = useState(5);
    const [clock, setClock] = useState(() => Date.now());
    const cartRows = carts || [];
    const visibleCarts = cartRows.slice(0, visibleCount);
    const hasMore = visibleCount < cartRows.length;
    useEffect(() => { setVisibleCount(5); }, [carts]);
    useEffect(() => {
        const timer = window.setInterval(() => setClock(Date.now()), 1_000);
        return () => window.clearInterval(timer);
    }, []);
    return (
        <Panel className="border-teal-200" testid="advanced-abandoned-carts" title="السلات المتروكة">
            <div className="flex h-14 items-center justify-between border-b border-slate-900 bg-slate-800 px-4 text-white">
                <h2 className="flex items-center gap-2 font-extrabold"><ShoppingCart className="h-5 w-5" />السلات المتروكة</h2>
                <div className="flex items-center gap-1.5 text-[10px] font-black">
                    <span className="rounded-full bg-teal-400/20 px-2 py-1 text-teal-50">متروكة {integer(summary.abandoned_count)}</span>
                    <span className="rounded-full bg-white/10 px-2 py-1 text-slate-100">مكتملة {integer(summary.recovered_count)}</span>
                </div>
            </div>
            <div className="h-[410px] overflow-y-auto overscroll-contain" data-testid="advanced-abandoned-carts-scroll">
            {visibleCarts.length ? visibleCarts.map((cart) => {
                const item = Array.isArray(cart.items) ? cart.items[0] : null;
                const productCount = (cart.items || []).reduce((sum, product) => sum + Math.max(1, Number(product?.quantity || 1)), 0);
                return <div key={cart.cart_id} className="flex min-h-[82px] items-center gap-3 border-b border-slate-100 px-4 py-3 last:border-0 odd:bg-teal-50/30">
                    {item?.image_url
                        ? <img src={item.image_url} alt="" className="h-11 w-11 shrink-0 rounded-xl object-cover" loading="lazy" />
                        : <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-teal-50 text-xl">🛒</div>}
                    <div className="min-w-0 flex-1"><p className="truncate text-xs font-extrabold text-slate-800">{cart.customer_name || "عميل سلة"}</p><p className="mt-1 text-[10px] font-bold text-teal-700">{integer(productCount)} {productCount === 1 ? "منتج" : "منتجات"}</p><p className="mt-0.5 truncate text-[9px] text-slate-400">سلة #{cart.cart_id}</p></div>
                    <div className="text-left"><p className="num text-xs font-black text-teal-700">{money(cart.total)} {cart.currency || "SAR"}</p><p className="mt-1 text-[10px] text-slate-400">{relativeTime(cart.activity_at || cart.cart_updated_at || cart.updated_at || cart.created_at, clock)}</p></div>
                </div>;
            }) : <div className="p-8 text-center text-xs text-slate-400">لا توجد سلات متروكة نشطة.</div>}
            </div>
            {cartRows.length > 5 && <button type="button" onClick={() => hasMore ? setVisibleCount((value) => Math.min(value + 5, cartRows.length)) : setVisibleCount(5)} className="w-full border-t border-teal-200 bg-teal-50/70 px-4 py-3 text-xs font-extrabold text-teal-800 hover:bg-teal-100">{hasMore ? "المزيد" : "عرض أقل"}</button>}
        </Panel>
    );
}

export function TopProductsCard({ rows, summary = {}, filters = {}, loading = false, onRefresh, error = null }) {
    const [visibleCount, setVisibleCount] = useState(5);
    const [openSources, setOpenSources] = useState({});
    const [sort, setSort] = useState({ key: "units_sold", direction: "desc" });
    const products = useMemo(() => [...(rows || [])].sort((a, b) => {
        const left = finiteFinancialValue(a[sort.key]);
        const right = finiteFinancialValue(b[sort.key]);
        // Unknown values stay last in either direction; never treat them as zero.
        if (left === null) return right === null ? 0 : 1;
        if (right === null) return -1;
        return (left - right) * (sort.direction === "asc" ? 1 : -1);
    }), [rows, sort.key, sort.direction]);
    const toggleSort = (key) => {
        setSort(current => ({ key, direction: current.key === key && current.direction === "desc" ? "asc" : "desc" }));
        setVisibleCount(5);
    };
    const productSummary = summary?.product_profit_summary || EMPTY_PRODUCT_SUMMARY;
    const productCount = Math.max(Number(productSummary.product_count || 0), products.length);
    // The rows contain the complete period cohort; visibleCount only controls
    // how many rows are expanded. Sum the rows themselves so the footer always
    // includes products hidden under "المزيد" and stays consistent with the
    // displayed per-product values.
    const { totalUnits, totalSales, totalCost, totalNetProfit, hasUnpricedProducts, salesConversionComplete } = useMemo(() => {
        let units = 0, sales = 0, cost = 0, profit = 0, pricedCount = 0;
        let salesComplete = productSummary.sales_currency_conversion_complete !== false;
        let unpriced = productSummary.has_unpriced_products === true;
        for (const item of rows || []) {
            units += Number(item.units_sold || 0);
            sales += Number(item.total_sales || 0);
            cost += finiteFinancialValue(item.total_cost, { nonnegative: true }) ?? 0;
            const itemProfit = finiteFinancialValue(item.net_profit);
            if (itemProfit !== null) { profit += itemProfit; pricedCount += 1; }
            if (item.sales_currency_conversion_complete === false || item.total_sales == null) salesComplete = false;
            if (item.cost_status === "missing" || itemProfit === null) unpriced = true;
        }
        return {
            totalUnits: units,
            totalSales: salesComplete ? sales : null,
            totalCost: finiteFinancialValue(productSummary.total_cost, { nonnegative: true }) ?? cost,
            totalNetProfit: pricedCount ? profit : null,
            hasUnpricedProducts: unpriced,
            salesConversionComplete: salesComplete,
        };
    }, [rows, productSummary]);
    const visibleProducts = products.slice(0, visibleCount);
    const hasMore = visibleCount < products.length;
    useEffect(() => { setVisibleCount(5); }, [rows]);
    return (
        <Panel className="border-indigo-200" testid="advanced-top-products" title="المنتجات الأكثر مبيعًا">
            <div className="flex h-14 items-center justify-between border-b border-indigo-800 bg-indigo-700 px-4 text-white">
                <h2 className="font-extrabold"><Link to={`/products-v2/sold?from=${encodeURIComponent(filters.from || "")}&to=${encodeURIComponent(filters.to || "")}`} className="flex items-center gap-2 rounded hover:underline focus-visible:outline-2" target="_blank" rel="noopener noreferrer" data-testid="advanced-top-products-report-link"><Trophy className="h-5 w-5" />المنتجات الأكثر مبيعًا ↗</Link></h2>
                <div className="text-left text-[9px] font-bold leading-4"><p>{!rows ? "—" : integer(productCount)} منتجًا خلال الفترة</p><p className="text-indigo-100">بتكلفة سلة {!rows ? "—" : integer(summary.salla_fallback_products_count)} · تكلفة ناقصة {!rows ? "—" : integer(summary.missing_all_cost_products_count)}</p></div>
                {onRefresh && <button type="button" onClick={onRefresh} disabled={loading} aria-busy={loading}
                    aria-label="تحديث المنتجات الأكثر مبيعًا" title="تحديث المنتجات الأكثر مبيعًا"
                    className="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-full border border-white/30 bg-white/10 hover:bg-white/20 focus-visible:outline-2 focus-visible:outline-offset-2 disabled:cursor-wait disabled:opacity-60">
                    <RefreshCw aria-hidden="true" className={`h-5 w-5 ${loading ? "animate-spin" : ""}`} />
                </button>}
            </div>
            {error && <p role="alert" className="border-b border-amber-200 bg-amber-50 px-4 py-3 text-xs font-bold text-amber-900">{error}{rows ? " — تم الاحتفاظ بآخر بيانات موثوقة لهذه الفترة." : " — اضغط زر التحديث للمحاولة مجددًا."}</p>}
            <style>{"@media print { .product-traffic-sources { display: none !important; } }"}</style>
            <div className="dashboard-products-table" tabIndex={0} role="region" aria-label="جدول المنتجات الأكثر مبيعًا"><div className="grid grid-cols-[48px_48px_minmax(80px,1fr)_minmax(86px,1fr)_minmax(86px,1fr)] gap-1.5 border-b px-3 py-2 text-center text-[8px] font-bold leading-4 text-slate-400">
                <span>المنتج</span>
                {[["units_sold", "القطع"], ["total_sales", "إجمالي المبيعات"], ["total_cost", "إجمالي تكلفة القطع"], ["net_profit", "صافي الربح"]].map(([key, label]) => (
                    <button key={key} type="button" onClick={() => toggleSort(key)}
                        data-testid={`top-products-sort-${key}`} aria-pressed={sort.key === key}
                        aria-label={`${label} — ${sort.key === key ? (sort.direction === "desc" ? "تنازلي" : "تصاعدي") : "اضغط للترتيب"}`}
                        className="rounded hover:text-indigo-700 focus-visible:outline-2 focus-visible:outline-indigo-600">
                        {label} <span aria-hidden="true">{sort.key === key ? (sort.direction === "desc" ? "↓" : "↑") : "↕"}</span>
                    </button>
                ))}
            </div>
            <div className="h-[330px] overflow-y-auto overscroll-contain" data-testid="advanced-top-products-scroll">
            {visibleProducts.length ? visibleProducts.map((item) => {
                const missingMezanCost = item.cost_status !== "complete";
                const missingAllCost = item.cost_status === "missing" && item.total_cost == null;
                const partialCost = item.cost_status === "missing" && item.total_cost != null;
                const canOpenProduct = missingMezanCost
                    && item.catalog_product_found !== false
                    && Boolean(item.mezan_product_id || item.salla_product_id);
                const productImage = item.image_url
                    ? <img src={item.image_url} alt="" className={`h-10 w-10 rounded-lg object-cover ${missingMezanCost ? "border-2 border-indigo-400" : ""}`} />
                    : <span className={`flex h-10 w-10 items-center justify-center rounded-lg bg-amber-50 ${missingMezanCost ? "border-2 border-indigo-400" : ""}`}>📦</span>;
                return <div
                    key={item.identity}
                    className={`grid min-h-[66px] grid-cols-[48px_48px_minmax(80px,1fr)_minmax(86px,1fr)_minmax(86px,1fr)] items-center gap-1.5 border-b px-3 py-2 last:border-0 ${missingMezanCost ? "bg-amber-50/40" : ""}`}
                    data-testid={`advanced-top-product-row-${item.identity}`}
                >
                    <div className="relative flex justify-center">
                        <button type="button" className="product-traffic-sources print:hidden absolute -left-1 -top-1 z-10 flex h-6 w-6 items-center justify-center rounded-full border border-slate-200 bg-white text-lg leading-none text-slate-700 shadow-sm"
                            aria-label={`مصادر مبيعات ${item.name || "المنتج"}`} aria-expanded={!!openSources[item.identity]}
                            aria-controls={`product-sources-${encodeURIComponent(item.identity)}`}
                            onClick={() => setOpenSources(current => ({ ...current, [item.identity]: !current[item.identity] }))}>⋮</button>
                        {canOpenProduct ? (
                            <Link
                                to={buildMezanProductCostHref(item, filters)}
                                target="_blank"
                                rel="noopener noreferrer"
                                aria-label="فتح المنتج في ميزان داخل تبويب جديد لإضافة التكلفة"
                                className="rounded-lg outline-none ring-indigo-500 focus-visible:ring-2"
                                data-testid="advanced-top-product-cost-link"
                            >
                                {productImage}
                            </Link>
                        ) : productImage}
                    </div>
                    <span className="num text-center text-xs font-bold">{integer(item.units_sold)}</span>
                    <span className="num whitespace-nowrap text-center text-[10px] font-black text-slate-900">{item.total_sales == null ? "غير مكتمل" : `${money(item.total_sales)} ر.س`}</span>
                    <span className={`num text-center text-[10px] font-black ${missingAllCost || partialCost ? "text-orange-600" : "text-blue-600"}`}>
                        {missingAllCost ? "بدون تكلفة" : `${money(item.total_cost)} ر.س`}
                        {partialCost && <span className="mt-0.5 block text-[7px]">تكلفة جزئية</span>}
                    </span>
                    <span className={`num whitespace-nowrap text-center text-[10px] font-black ${item.net_profit == null ? "text-slate-400" : Number(item.net_profit) >= 0 ? "text-emerald-700" : "text-rose-700"}`}>
                        {item.net_profit == null ? "—" : `${money(item.net_profit)} ر.س`}
                    </span>
                    <div id={`product-sources-${encodeURIComponent(item.identity)}`} hidden={!openSources[item.identity]} className="col-span-5 product-traffic-sources print:hidden border-t border-slate-100 pt-1.5">
                        {openSources[item.identity] && <><p className="mb-1 text-[9px] text-slate-500">القطع حسب المنصة والحساب</p>
                        <ProductTrafficSources sources={item.traffic_sources} promotionContext={{ product_id: item.salla_product_id, from_date: filters.from, to_date: filters.to || filters.from, statuses: "default", report_scope: "dashboard", payment_methods: (filters.payment_methods || []).join(","), shipping_companies: (filters.shipping_companies || []).join(",") }} /></>}
                    </div>
                </div>;
            }) : <div className="p-8 text-center text-xs text-slate-400">{loading ? "جارٍ مزامنة المنتجات المباعة…" : !rows ? "لم تُحمّل بيانات المنتجات لهذه الفترة بعد." : "لا توجد منتجات مباعة في الفترة."}</div>}
            </div>
            </div>
            {products.length > 5 && <button type="button" onClick={() => hasMore ? setVisibleCount((value) => Math.min(value + 5, products.length)) : setVisibleCount(5)} className="w-full border-t border-indigo-200 bg-indigo-50/60 px-4 py-3 text-xs font-extrabold text-indigo-700 hover:bg-indigo-100">{hasMore ? "المزيد" : "عرض أقل"}</button>}
            {products.length > 0 && (
                <div className="border-t-2 border-indigo-600 bg-indigo-50/70 px-3 py-3" data-testid="advanced-top-products-footer">
                    <div className="mb-2 text-center">
                        <p className="text-[11px] font-extrabold text-indigo-700">إجمالي جميع المنتجات</p>
                        <p className="text-[8px] font-bold text-slate-400">يشمل المنتجات المخفية تحت المزيد</p>
                    </div>
                    <div className="grid grid-cols-4 divide-x divide-x-reverse divide-indigo-200 text-center">
                        <TopProductsTotal label="إجمالي القطع" value={integer(totalUnits)} />
                        <TopProductsTotal label="إجمالي المبيعات" value={totalSales == null ? "غير مكتمل" : `${money(totalSales)} ر.س`} />
                        <TopProductsTotal label="إجمالي تكلفة القطع" value={`${money(totalCost)} ر.س`} tone="indigo" />
                        <TopProductsTotal label="إجمالي صافي الربح" value={totalNetProfit == null ? "—" : `${money(totalNetProfit)} ر.س`} tone="emerald" />
                    </div>
                    {hasUnpricedProducts && (
                        <p className="mt-2 text-center text-[8px] font-bold text-amber-700">صافي الربح غير مكتمل حتى تُضاف تكلفة المنتجات الناقصة.</p>
                    )}
                    {!salesConversionComplete && (
                        <p className="mt-2 text-center text-[8px] font-bold text-amber-700">المبيعات غير مكتملة لوجود طلب بعملة أجنبية بلا سعر صرف موثّق.</p>
                    )}
                </div>
            )}
        </Panel>
    );
}

function TopProductsTotal({ label, value, tone = "slate" }) {
    const color = tone === "emerald" ? "text-emerald-700" : tone === "indigo" ? "text-indigo-700" : "text-slate-900";
    return <div className="min-w-0 px-1.5"><p className="text-[7px] font-bold leading-3 text-slate-500">{label}</p><p className={`num mt-1 whitespace-nowrap text-[9px] font-black ${color}`}>{value}</p></div>;
}

function Metric({ label, value, Icon, tone, className = "", valueClassName = "" }) {
    return <div className={`dashboard-metric flex min-w-0 items-center justify-between gap-2 rounded-xl border bg-white px-3 py-3 shadow-sm ${className}`}><div className="min-w-0"><p className="line-clamp-2 text-[11px] font-bold text-slate-500">{label}</p><p className={`num mt-1 whitespace-nowrap text-[17px] font-black leading-tight ${valueClassName}`}>{value}</p></div><span className={`flex h-10 w-10 shrink-0 items-center justify-center rounded-xl ${tone}`}><Icon className="h-[18px] w-[18px]" /></span></div>;
}

function PlatformPeriodSummary({ ads }) {
    const providers = ads?.executive_breakdown?.providers || {};
    const meta = {
        snapchat: { label: "سناب", mark: "👻", tone: "bg-yellow-300 text-slate-950" },
        tiktok: { label: "تيك توك", mark: "♪", tone: "bg-slate-950 text-white" },
        meta: { label: "Meta", mark: "∞", tone: "bg-blue-500 text-white" },
        google: { label: "Google", mark: "G", tone: "bg-white text-blue-600 ring-1 ring-blue-200" },
    };
    return <div className="col-span-2 grid min-h-[78px] grid-cols-2 overflow-hidden rounded-xl border bg-white shadow-sm min-[1180px]:col-span-1 min-[1180px]:grid-cols-4" data-testid="advanced-platform-period-summary">
        {PLATFORM_META.map(({ key }) => {
            const row = providers[key] || {};
            const unverifiedTikTok = key === "tiktok" && ads?.spend_quality?.tiktok?.coverage_complete === false;
            const orderCount = unverifiedTikTok || row.platform_reported_orders == null ? null : Number(row.platform_reported_orders || 0);
            const average = unverifiedTikTok || row.platform_cost_per_order_sar == null ? null : Number(row.platform_cost_per_order_sar || 0);
            const provider = meta[key];
            return <div key={key} className="flex min-w-0 items-center justify-center gap-2 border-l px-2 py-2 last:border-l-0">
                <span className={`flex h-8 w-8 shrink-0 items-center justify-center rounded-full text-[11px] font-black ${provider.tone}`}>{provider.mark}</span>
                <div className="min-w-0 text-[9px] font-bold leading-4 text-slate-500"><p className="truncate text-slate-700">{provider.label}: <b className="num text-[11px] text-slate-950">{unverifiedTikTok ? "غير مكتمل" : orderCount == null ? "—" : integer(orderCount)}</b></p><p className="break-words">متوسط: <b className="num text-[10px] text-slate-950">{unverifiedTikTok ? "غير مكتمل" : average == null ? "—" : `${money(average)} ر.س`}</b></p></div>
            </div>;
        })}
    </div>;
}

export function SummaryStrip({ data, filters, loading = false }) {
    const totals = data?.totals || {};
    const monthTotals = data?.month_kpis || {};
    const missing = Number(data?.product_cost_v2?.missing_products_count || totals.missing_product_cost_count || 0);
    return <div dir="ltr" className="dashboard-columns grid min-w-0 grid-cols-1 gap-3 min-[1180px]:grid-cols-[minmax(0,1.75fr)_minmax(260px,.7fr)]" data-testid="advanced-date-summary">
        <div dir="rtl" className="grid grid-cols-2 gap-2 min-[1180px]:grid-cols-[minmax(118px,.46fr)_minmax(180px,.78fr)_minmax(0,2fr)]">
            <Metric label="طلبات الشهر" value={loading && !data ? "—" : integer(monthTotals.total_orders)} Icon={ShoppingCart} tone="bg-teal-50 text-teal-700" />
            <Metric label="مبيعات الشهر" value={loading && !data ? "—" : monthTotals.total_sales == null ? "غير مكتمل" : `${money(monthTotals.total_sales)} ر.س`} Icon={CircleDollarSign} tone="bg-cyan-50 text-cyan-700" className="px-4" valueClassName="text-[19px]" />
            <PlatformPeriodSummary ads={data?.ads_v2} />
        </div>
        <Link to={buildMissingMezanCostHref(data?.product_cost_v2, filters)} dir="rtl" className="flex min-h-[78px] items-center justify-center gap-3 rounded-xl border border-amber-300 bg-amber-50 px-4 text-center text-amber-900"><AlertTriangle className="h-5 w-5 text-amber-500" /><p className="text-xs font-extrabold">{loading && !data ? "جارٍ مزامنة تكاليف المنتجات…" : `${integer(missing)} منتجًا مبيعًا بدون تكلفة ميزان`}<span className="block text-amber-700">{loading && !data ? "" : "أضف التكلفة لاعتماد الأرباح"}</span></p></Link>
    </div>;
}

export function PeriodSummaryCard({ data, filters, loading = false, error = null, onRefresh }) {
    return <Panel title="ملخص الفترة" testid="advanced-period-summary">
        <div className="bg-slate-50 px-4 text-slate-800">
            <h2 className="font-extrabold">ملخص الفترة</h2>
            <button type="button" onClick={onRefresh} disabled={loading} aria-busy={loading}
                aria-label="تحديث ملخص الفترة" title="تحديث ملخص الفترة"
                className="inline-flex min-h-11 shrink-0 items-center justify-center gap-2 rounded-xl border border-slate-200 bg-white px-3 text-sm font-bold text-blue-700 hover:bg-blue-50 focus-visible:outline-2 focus-visible:outline-offset-2 disabled:cursor-wait disabled:opacity-60">
                <RefreshCw aria-hidden="true" className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} />تحديث
            </button>
        </div>
        {error && <p role="alert" className="border-b border-amber-200 bg-amber-50 px-4 py-3 text-xs font-bold text-amber-900">{error}{data ? " — تم الاحتفاظ بآخر بيانات موثوقة لهذه الفترة." : " — اضغط زر التحديث للمحاولة مجددًا."}</p>}
        <div className="p-3">
            {data ? <SummaryStrip data={data} filters={filters} loading={loading} />
                : <p role="status" className="p-4 text-sm text-slate-500">{loading ? "جارٍ تحميل ملخص الفترة…" : "لم تُحمّل بيانات ملخص الفترة بعد."}</p>}
        </div>
    </Panel>;
}

function AdsCard({ ads, unifiedShadow }) {
    const [monthly, setMonthly] = useState(false);
    const rows = useMemo(() => {
        const daily = ads?.history || [];
        if (!monthly) return daily.map((row) => ({ ...row, label: row.date?.slice(5) }));
        return aggregateDashboardAdsHistoryByMonth(daily);
    }, [ads?.history, monthly]);
    const plotRows = rows;
    const breakdown = ads?.breakdown || {};
    const spendQuality = ads?.spend_quality || {};
    const totalComplete = spendQuality.status === "complete" && spendQuality.amount_complete === true;
    const totalProvisional = spendQuality.status === "provisional" && spendQuality.provisional === true;
    const totalAvailable = totalComplete || (totalProvisional && spendQuality.amount_available === true);
    const chartTotal = totalAvailable
        ? finiteFinancialValue(ads?.total, { nonnegative: true })
        : null;
    const shadowPassed = unifiedShadow?.shadow_passed === true;
    const shadowComparison = unifiedShadow?.comparison?.spend_sar || {};
    const shadowDelta = finiteFinancialValue(shadowComparison.delta);
    const shadowLegacy = finiteFinancialValue(shadowComparison.legacy);
    const shadowUnified = finiteFinancialValue(shadowComparison.unified);
    const shadowCoverageComplete = unifiedShadow?.comparison?.coverage_complete === true;
    const shadowAcceptanceBasis = unifiedShadow?.acceptance_basis;
    const shadowDetails = [
        shadowLegacy === null ? null : `الحالي ${money(shadowLegacy)}`,
        shadowUnified === null ? null : `V2 ${money(shadowUnified)}`,
        shadowDelta === null ? null : `الفرق ${money(shadowDelta)}`,
        unifiedShadow?.comparison && !shadowCoverageComplete ? "التغطية غير مكتملة" : null,
    ].filter(Boolean).join(" · ");
    return <Panel className="border-amber-200" testid="advanced-ads-chart" title="صرفيات الإعلانات">
        <div className="flex h-14 items-center justify-between border-b border-amber-700 bg-amber-600 px-4 text-white"><h2 className="flex items-center gap-2 font-extrabold"><CircleDollarSign className="h-5 w-5" />مصروفات منصات الإعلانات</h2><div className="rounded-lg border border-white/30 bg-white/15 p-1 text-[10px] font-bold"><button onClick={() => setMonthly(false)} className={`rounded-md px-2 py-1 ${!monthly ? "bg-white text-amber-800" : ""}`}>يومي</button><button onClick={() => setMonthly(true)} className={`rounded-md px-2 py-1 ${monthly ? "bg-white text-amber-800" : ""}`}>شهري</button></div></div>
        <div data-testid="advanced-snapchat-unified-shadow" className={`border-b px-3 py-2 text-[10px] font-extrabold ${!unifiedShadow ? "bg-slate-50 text-slate-500" : shadowPassed ? "bg-emerald-50 text-emerald-800" : "bg-amber-50 text-amber-900"}`}>
            {!unifiedShadow
                ? "Snapchat V2 Shadow · جارٍ التحقق من التطابق"
                : shadowPassed
                    ? shadowAcceptanceBasis === "provider_reconciliation_fallback"
                        ? "Snapchat V2 Shadow معتمد · مصالح مباشرة مع Snapchat · V1 غير مكتمل · القرارات غير مفعلة"
                        : `Snapchat V2 Shadow مطابق${shadowDelta === null ? "" : ` · الفرق ${money(shadowDelta)} ر.س`} · القرارات غير مفعلة`
                    : `Snapchat V2 Shadow غير معتمد · ${shadowDetails || unifiedShadow.reason || "يوجد اختلاف أو نقص تغطية"}`}
        </div>
        <div className="h-[190px] px-2 pt-3" dir="ltr"><ResponsiveContainer width="99%" height="100%" minWidth={0} minHeight={0}><LineChart data={plotRows} margin={{ top: 6, right: 6, left: 0, bottom: 4 }}><CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" /><XAxis dataKey="label" tick={{ fontSize: 9 }} minTickGap={8} interval="preserveStartEnd" /><YAxis tick={{ fontSize: 9 }} width={38} /><Tooltip formatter={(value, name) => [`${money(value)} ر.س`, name]} labelFormatter={(value) => `الوقت: ${value}`} contentStyle={{ direction: "rtl", borderRadius: 10, fontFamily: "Cairo" }} />{PLATFORM_META.map((p) => <Line key={p.key} type="monotone" dataKey={p.key} name={p.label} stroke={p.color} strokeWidth={2.5} dot={false} activeDot={{ r: 3 }} connectNulls={false} />)}</LineChart></ResponsiveContainer></div>
        <div className="grid grid-cols-4 gap-1 p-2">{PLATFORM_META.map((p) => { const value = p.key === "google" ? (breakdown.google ?? breakdown.google_transitional) : breakdown[p.key]; const state = spendQuality?.[p.key]?.data_state; return <div key={p.key} className="rounded-lg border p-2 text-center"><p className="text-[9px] font-bold" style={{ color: p.color }}>{p.label}</p><p className="num mt-1 text-[10px] font-black">{dashboardSpendDisplay(value, state)}</p></div>; })}</div>
        {spendQuality?.tiktok?.coverage_complete === false && (
            <p role="alert" data-testid="advanced-tiktok-multi-account-incomplete"
               className="border-t border-amber-200 bg-amber-50 px-3 py-2 text-[10px] font-bold text-amber-900">
                بيانات تيك توك غير مكتملة: تمت تغطية {integer(spendQuality.tiktok.covered_account_days)} من {integer(spendQuality.tiktok.expected_account_days)} يوم/حساب إعلاني. إجمالي الصرف مؤقت حتى تكتمل مزامنة جميع الحسابات.
            </p>
        )}
        <div className="flex h-11 items-center justify-between border-t bg-amber-50 px-4 font-extrabold"><span>إجمالي المصروفات{totalProvisional && <small className="mr-1 text-[9px] text-amber-700">مؤقت حتى آخر مزامنة</small>}</span><span className="num">{chartTotal === null ? "غير مكتمل" : `${optionalMoney(chartTotal)} ر.س`}</span></div>
    </Panel>;
}

function ProfitDetailBox({ children, testid }) {
    return <div data-testid={testid} className="dashboard-profit-details mx-2 mb-3 max-h-72 overflow-auto rounded-xl border border-slate-200 bg-white p-3 shadow-sm">{children}</div>;
}

function ShippingProfitDetails({ rows = [], total = 0 }) {
    const visible = rows.filter((row) => Number(row?.total_cost || 0) > 0);
    return <ProfitDetailBox testid="advanced-profit-shipping-details"><DetailTitle title="🚚 تفاصيل تكاليف الشحن (لكل شركة)" count={`${integer(visible.length)} شركة`} tone="text-sky-900" />{visible.length === 0 ? <EmptyDetails text="لا توجد بيانات شحن في هذه الفترة" /> : <DashboardTableScroll label="تفاصيل تكاليف الشحن"><table className="w-full min-w-[620px] text-[11px]"><thead className="bg-slate-50"><tr><th className="p-2 text-right">الشركة</th><th>الشحنات</th><th>سعر الوحدة</th><th>ضريبة الوحدة</th><th>الإجمالي</th></tr></thead><tbody>{visible.map((row, index) => { const count = Number(row.orders_count || 0); const base = Number(row.cost_per_unit ?? row.cost_per_order ?? 0); const tax = Number(row.tax_per_unit ?? (count > 0 ? Number(row.vat_amount || 0) / count : 0)); return <tr key={`${row.name}-${index}`} className="border-t"><td className="p-2 font-bold">{row.name}{row.is_deferred && <span className="mr-1 rounded bg-amber-100 px-1 py-0.5 text-[9px] text-amber-700">آجل</span>}</td><td className="text-center num">{integer(count)}</td><td className="text-center num">{money(base)}</td><td className="text-center num text-violet-700">{money(tax)}</td><td className="text-center num font-black text-sky-700">{money(row.total_cost)}</td></tr>; })}<tr className="border-t-2 border-sky-200 bg-sky-50"><td colSpan="4" className="p-2 font-black">الإجمالي</td><td className="text-center num font-black text-sky-800">{money(total)}</td></tr></tbody></table></DashboardTableScroll>}</ProfitDetailBox>;
}

function DetailTitle({ title, count, tone }) {
    return <div className="mb-2 flex items-center justify-between border-b pb-2 text-xs"><b className={tone}>{title}</b><span className="text-slate-400">{count}</span></div>;
}

function EmptyDetails({ text }) {
    return <p className="py-3 text-center text-xs text-slate-400">{text}</p>;
}

function PaymentProfitDetails({ authority, knownFees, gatewayOnly, rows = [], total = 0, complete = true, partial = false, hint = null, estimated = false, estimateSources = [] }) {
    const visible = buildPaymentFeeRows(rows, { preserveUnknown: !complete }).filter((row) => row.ordersCount > 0 || row.baseAmount > 0 || row.feeAmount > 0);
    const sources = estimateSources.length ? estimateSources : visible.filter((row) => row.feesEstimated).flatMap((row) => row.feeEstimateSources);
    return <ProfitDetailBox testid="advanced-profit-payment-details">
        <DetailTitle title="💳 تفاصيل رسوم طرق الدفع والعمولات البنكية" count={`${integer(visible.length)} طريقة / حساب`} tone="text-violet-900" />
        {estimated && <PaymentFeeEstimateDetails sources={sources} />}
        {visible.length === 0 ? <EmptyDetails text={complete ? "لا توجد رسوم طرق دفع في هذه الفترة" : hint} /> : <DashboardTableScroll label="تفاصيل رسوم طرق الدفع">
            <table className="w-full min-w-[760px] text-[11px]">
                <thead className="bg-slate-50"><tr><th className="p-2 text-right">طريقة الدفع / الحساب</th><th>الطلبات</th><th>المبلغ الخاضع</th><th>نسبة العمولة</th><th>VAT</th><th>إجمالي الرسوم</th></tr></thead>
                <tbody>
                    {visible.map((row) => <tr key={row.key} className="border-t">
                        <td className="p-2 font-bold">{row.name}{row.parentName && row.parentName !== row.name && <small className="block text-slate-400">{row.parentName}</small>}<PaymentFeeEstimateRowNote row={row} /></td>
                        <td className="text-center num">{row.kind === "ad_bank_commission" ? "—" : integer(row.ordersCount)}</td>
                        <td className="text-center num">{optionalMoney(row.baseAmount)}</td>
                        <td className="text-center num text-violet-700">{row.commissionPercent == null ? "—" : `${row.commissionPercent.toFixed(2)}%`}</td>
                        <td className="text-center num">{row.vatAmount > 0 ? money(row.vatAmount) : row.vatPercent > 0 ? `${row.vatPercent.toFixed(0)}%` : "—"}</td>
                        <td className="text-center num font-black text-violet-800">{row.knownFee != null ? <>{money(row.knownFee)} <small>جزئي</small></> : row.feeAmount == null ? "غير مكتمل" : money(row.feeAmount)}</td>
                    </tr>)}
                    <tr className="border-t-2 border-violet-200 bg-violet-50"><td colSpan="5" className="p-2 font-black">{knownFees != null ? gatewayOnly ? "المتاح من رسوم الطلبات" : "مجموع الرسوم المتاحة" : partial ? "المجموع المثبت (غير مكتمل)" : "الإجمالي"}</td><td className="text-center num font-black text-violet-900">{knownFees != null ? money(knownFees) : complete || partial ? money(total) : "غير مكتمل"}</td></tr>
                </tbody>
            </table>
        </DashboardTableScroll>}
        {(authority?.observation_count > 0 || authority?.complete === false) && <PaymentFeeReview authority={authority} />}
    </ProfitDetailBox>;
}

function OperatingProfitDetails({ totals = {}, total = 0 }) {
    const rows = [["رواتب الموظفين", totals.operating_salaries_employee], ["مصاريف منزلية", totals.operating_salaries_household], ["صدقات / زكاة", totals.operating_salaries_charity], ["إيجارات", totals.operating_rentals_total], ["كهرباء وماء", totals.operating_utilities_total], ["تجديدات وتأمين والتزامات دورية", totals.operating_renewals_total], ["مصاريف مدفوعة مقدماً", totals.operating_prepaid_total], ["مصاريف يومية أخرى", totals.operating_daily_other_total]].filter(([, value]) => Number(value || 0) > 0);
    return <ProfitDetailBox testid="advanced-profit-operating-details"><DetailTitle title="💼 تفاصيل المصروفات التشغيلية" count={`${integer(rows.length)} بند`} tone="text-orange-900" />{rows.length === 0 ? <EmptyDetails text="لا توجد مصروفات تشغيلية في هذه الفترة" /> : <div className="text-xs">{rows.map(([name, value]) => <div key={name} className="flex justify-between border-b py-2"><b>{name}</b><span className="num font-black text-orange-700">{money(value)}</span></div>)}<div className="flex justify-between border-t-2 border-orange-200 py-2"><b>الإجمالي</b><span className="num font-black text-orange-800">{money(total)}</span></div></div>}</ProfitDetailBox>;
}

export function ProfitCard({ data, loading = false, fromDate, toDate, platformSpend,
    refreshing = false, refreshError = false, refreshPaused = false, onRefresh }) {
    const [expanded, setExpanded] = useState(null);
    const t = data?.totals || {};
    const paymentFeesState = paymentFeeCompleteness(t);
    const cohortState = financialCohortCompleteness(t, data?.financial_cohort);
    const finalProfitComplete = paymentFeesState.allowsReportedProfit && cohortState.complete
        && t.ads_spend_amount_available !== false;
    const profitState = dashboardExecutiveProfitState({
        executiveSnapshot: data, spendSnapshot: platformSpend, fromDate, toDate,
    });
    const { productCostComplete, salesConversionComplete, platformSnapshot, currentPlatformIncomplete,
        sharedAdsTotal, adsSpendAvailable, adsSpendProvisional, knownAdsTotal, summarySpendPending,
        displaySpendProvisional } = profitState;
    const netProfit = finalProfitComplete ? profitState.netProfit : null;
    const showKnownFees = paymentFeesState.knownFees != null && profitState.periodMatches;
    const provisional = showKnownFees && cohortState.complete && profitState.reason === "net_profit_unavailable"
        ? paymentFeesState.provisionalProfit : null;
    const monitorQuery = new URLSearchParams({ view: "monitor", section: "gateway_fees" });
    if (fromDate) monitorQuery.set("from", fromDate);
    if (toDate) monitorQuery.set("to", toDate);
    const adsQuality = data?.ads_v2?.spend_quality || {};
    const operationalNoActivityObserved = adsSpendProvisional
        && Array.isArray(adsQuality.snapchat?.reason_codes)
        && adsQuality.snapchat.reason_codes.includes("snapchat_operational_no_activity_observed");
    const accountRangeMatches = (!fromDate || platformSnapshot?.date_from === fromDate)
        && (!(toDate || fromDate) || platformSnapshot?.date_to === (toDate || fromDate));
    const snapchatAccounts = accountRangeMatches ? platformSnapshot?.providers?.snapchat?.accounts : null;
    const googleSpendEvidence = fromDate && platformSnapshot?.date_from === fromDate
        && platformSnapshot?.date_to === (toDate || fromDate) ? platformSnapshot?.providers?.google : null;
    const fees = showKnownFees ? paymentFeesState.knownFees : paymentFeesState.partial ? paymentFeesState.knownSubtotal
        : !paymentFeesState.complete ? null : t.total_payment_fees ?? (Number(t.other_payment_fees || 0) + Number(t.tamara_fees || 0) + Number(t.tabby_fees || 0) + Number(t.emkan_fees || 0) + Number(t.bank_fees || 0) + Number(t.ad_bank_commission_fees || 0));
    const rows = [
        { key: "sales", label: "المبيعات", value: t.total_sales, Icon: CircleDollarSign, color: "text-emerald-700" },
        { key: "products", label: "تكاليف المنتجات", value: t.total_product_cost, Icon: PackageOpen, color: "text-amber-700" },
        { key: "ads", label: knownAdsTotal !== null ? "إجمالي المتاح من الإعلانات" : displaySpendProvisional ? "إجمالي تكاليف الإعلانات (مؤقت)" : "إجمالي تكاليف الإعلانات", value: t.total_ads_cost, Icon: Megaphone, color: "text-rose-600", expandable: true },
        { key: "shipping", label: "إجمالي تكاليف الشحن (مقدم + آجل)", value: t.total_shipping_cost, Icon: Truck, color: "text-sky-700", expandable: true },
        { key: "payment", label: <span>{showKnownFees ? paymentFeesState.gatewayOnly ? "المتاح من رسوم الطلبات" : "رسوم الدفع المتاحة" : paymentFeesState.partial ? "الرسوم المثبتة" : "إجمالي رسوم جميع طرق الدفع"}{(paymentFeesState.complete || paymentFeesState.partial) && paymentFeesState.estimated && <small className="block text-[10px] font-semibold text-violet-700">{paymentFeesState.estimateLabel}</small>}</span>, value: fees, Icon: CreditCard, color: "text-violet-700", expandable: true },
        { key: "operating", label: "المصروفات التشغيلية (رواتب وإيجارات وغيرها)", value: t.operating_expenses_total, Icon: BriefcaseBusiness, color: "text-orange-700", expandable: true },
    ];
    const salesValue = finiteFinancialValue(t.total_sales);
    const sales = salesValue ?? 0;
    const orderCount = Number(t.total_orders || 0);
    const averageBasket = salesConversionComplete && salesValue !== null && orderCount > 0
        ? sales / orderCount
        : null;
    const netMargin = adsSpendAvailable && sales > 0 && netProfit !== null ? (netProfit / sales * 100).toFixed(2) : null;
    const details = {
        ads: <ProfitDetailBox testid="advanced-profit-ads-details"><AdsExecutiveBreakdownTable data={data?.ads_v2?.executive_breakdown} snapchatAccounts={Array.isArray(snapchatAccounts) ? snapchatAccounts : null} googleSpendEvidence={googleSpendEvidence} platformSpendEvidence={platformSpend !== undefined || !adsSpendAvailable ? platformSnapshot : null} fromDate={fromDate} toDate={toDate} financialMetricsPending={Boolean(currentPlatformIncomplete || summarySpendPending)} executivePeriodMatches={profitState.periodMatches} /></ProfitDetailBox>,
        shipping: <ShippingProfitDetails rows={data?.shipping_breakdown} total={t.total_shipping_cost} />,
        payment: <PaymentProfitDetails authority={data?.payment_fee_authority} gatewayOnly={paymentFeesState.gatewayOnly} knownFees={showKnownFees ? fees : null} rows={data?.payment_breakdown} total={fees} complete={paymentFeesState.complete} partial={paymentFeesState.partial} hint={paymentFeesState.hint} estimated={paymentFeesState.estimated} estimateSources={paymentFeesState.estimateSources} />,
        operating: <OperatingProfitDetails totals={t} total={t.operating_expenses_total} />,
    };
    // An unavailable first read remains a mounted placeholder, never a zero snapshot.
    const initialLoading = !data;
    return <Panel className="border-emerald-200" testid="advanced-profit-summary" title="الملخص التنفيذي للأرباح"><div className="flex h-14 items-center justify-between border-b border-emerald-800 bg-emerald-700 px-4 text-white"><h2 className="flex items-center gap-2 font-extrabold"><TrendingUp className="h-5 w-5" />الملخص التنفيذي للأرباح</h2><span className="text-[9px] font-bold text-emerald-100">{initialLoading ? refreshError ? "تعذر تحميل الفترة" : refreshPaused ? "التحديث متوقف مؤقتًا" : "جارٍ مزامنة الفترة…" : !salesConversionComplete ? "تحويل العملات غير مكتمل" : adsSpendProvisional ? "الفترة المحددة · مؤقت" : "الفترة المحددة"}</span></div>
        {(refreshing || refreshError || refreshPaused) && <div data-testid="advanced-profit-refresh-status" role={refreshError ? "alert" : "status"} className="border-b border-amber-100 bg-amber-50 px-4 py-2 text-xs font-semibold text-amber-900">
            {refreshError ? "تعذر تحديث الملخص" : refreshPaused ? "توقف تحديث الملخص مؤقتًا" : "جارٍ تحديث الملخص"}
            {data ? "؛ تُعرض آخر قراءة ناجحة للفترة والفلاتر نفسها." : "؛ لم تتوفر قراءة لهذه الفترة بعد."}
            {(refreshError || refreshPaused) && onRefresh && <button type="button" onClick={onRefresh} disabled={loading || refreshing} className="mr-2 underline" aria-label="إعادة تحميل الملخص التنفيذي">إعادة المحاولة</button>}
        </div>}
        {operationalNoActivityObserved && <p className="border-b border-amber-100 bg-amber-50 px-4 py-2 text-[10px] font-semibold text-amber-800" data-testid="advanced-profit-no-activity-hint">لم يُرصد نشاط في أحد الحسابات حتى آخر فحص. الأرقام أولية وقد تتأخر تقارير سناب.</p>}
        {!initialLoading && cohortState.excludedOrders > 0 && <p data-testid="advanced-profit-financial-cohort-excluded-note" className="border-b border-slate-100 bg-slate-50 px-4 py-2 text-[10px] font-semibold text-slate-600">طلبات بانتظار الدفع: {integer(cohortState.excludedOrders)} مستبعدة من المجاميع المالية، وتبقى ضمن عدد الطلبات.</p>}
        {!initialLoading && !cohortState.complete && <p className="border-b border-amber-100 bg-amber-50 px-4 py-2 text-[10px] font-semibold text-amber-800" data-testid="advanced-profit-financial-cohort-incomplete-hint">{cohortState.hint}؛ لم يُحسم صافي الربح بعد.</p>}
        {!initialLoading && (data?.payment_fee_authority?.observation_count > 0 || showKnownFees) &&
            <div className="border-b bg-amber-50 px-4 py-3 text-xs text-amber-950" dir="rtl">
                {provisional != null && <p className="mb-1 font-bold" data-testid="profit-before-missing-fees">
                    الربح التقديري قبل خصم العمولات الناقصة <bdi>{money(provisional)}</bdi> ر.س
                </p>}
                {data?.payment_fee_authority?.review_order_count > 0 &&
                    <span>طلبات بانتظار تحديد العمولة ({data.payment_fee_authority.review_order_count}) · </span>}
                <Link className="font-bold underline" to={"/operational-balances?" + monitorQuery.toString()}>مراجعة فروقات الفترة في المراقبة</Link>
            </div>}
        {!initialLoading && !paymentFeesState.complete && <p className="border-b border-amber-100 bg-amber-50 px-4 py-2 text-[10px] font-semibold text-amber-800" data-testid="advanced-profit-payment-fees-incomplete-hint">{paymentFeesState.hint}{netProfit === null && "؛ لم يُحسم صافي الربح بعد."}</p>}
        {!initialLoading && !adsSpendAvailable && <p className="border-b border-amber-100 bg-amber-50 px-4 py-2 text-[10px] font-semibold text-amber-800" data-testid="advanced-profit-ads-incomplete-hint">{summarySpendPending ? "تم تحديث الصرف؛ تكلفة الطلب والعائد بانتظار تحديث الملخص" : <>{knownAdsTotal !== null && "المتاح لا يشمل الصرف غير المتوفر، وليس إجماليًا نهائيًا. "}تكلفة الطلب والعائد بانتظار اكتمال الصرف</>}</p>}
        <div data-testid="advanced-profit-kpis" className="grid grid-cols-2 gap-2 border-b border-emerald-100 bg-emerald-50/40 p-3 sm:grid-cols-4"><Metric label="تكلفة الطلب" value={initialLoading || !adsSpendAvailable || t.avg_cost_per_order == null ? "—" : `${money(t.avg_cost_per_order)} ر.س`} Icon={ShoppingBag} tone="bg-blue-50 text-blue-700" /><Metric label="عدد الطلبات" value={initialLoading ? "—" : integer(orderCount)} Icon={ShoppingCart} tone="bg-emerald-50 text-emerald-700" /><Metric label="العائد" value={initialLoading || !salesConversionComplete || !adsSpendAvailable || t.overall_roas == null ? "—" : `${Number(t.overall_roas).toFixed(2)}×`} Icon={TrendingUp} tone="bg-violet-50 text-violet-700" /><Metric label="متوسط قيمة سلة المشتريات" value={initialLoading || averageBasket == null ? "—" : `${money(averageBasket)} ر.س`} Icon={ShoppingBag} tone="bg-rose-50 text-rose-600" /></div><div data-testid="advanced-profit-expenses" className="px-4 py-2">{rows.map((row, index) => { const rowValue = finiteFinancialValue(row.value); const rowIncomplete = (row.key === "ads" && !adsSpendAvailable) || (row.key === "sales" && !salesConversionComplete) || (row.key === "payment" && !paymentFeesState.complete); const rowPartial = row.key === "ads" && knownAdsTotal !== null; const paymentPartial = row.key === "payment" && (paymentFeesState.partial || showKnownFees); const rowShared = row.key === "ads" && sharedAdsTotal !== null; const percentage = index > 0 && sales > 0 && rowValue !== null && !rowIncomplete ? (rowValue / sales * 100).toFixed(2) : null; return <div key={row.key}><button type="button" disabled={!row.expandable || initialLoading} onClick={() => row.expandable && setExpanded((value) => value === row.key ? null : row.key)} aria-expanded={row.expandable ? expanded === row.key : undefined} data-testid={`advanced-profit-row-${row.key}`} dir="rtl" className={`flex min-h-[56px] w-full items-center gap-3 border-b text-right last:border-0 ${row.expandable ? "cursor-pointer rounded-lg hover:bg-slate-50 focus:outline-none focus:ring-2 focus:ring-emerald-200" : "cursor-default"}`}><span className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-slate-50 ${row.color}`}><row.Icon className="h-4 w-4" /></span><p className="flex min-w-0 flex-1 items-center gap-1 text-right text-xs font-extrabold text-slate-700">{row.label}{row.expandable && <ChevronDown className={`h-3 w-3 shrink-0 transition-transform ${expanded === row.key ? "rotate-180" : ""}`} />}</p><div dir="ltr" className={`num flex shrink-0 items-baseline gap-1 text-left text-base font-black ${row.color}`}><span>{initialLoading ? "—" : rowPartial ? money(knownAdsTotal) : paymentPartial ? optionalMoney(row.value) : rowShared ? money(sharedAdsTotal) : rowIncomplete ? "غير مكتمل" : optionalMoney(row.value)}</span>{!initialLoading && (rowPartial || paymentPartial || rowShared || !rowIncomplete && rowValue !== null) && <span className="text-[11px] font-extrabold">ر.س</span>}{!initialLoading && (rowPartial || paymentPartial) && <span className="rounded bg-amber-50 px-1 py-0.5 text-[9px] font-bold text-amber-800">غير مكتمل</span>}{percentage && <span className="ml-1 rounded-md bg-current/10 px-1.5 py-0.5 text-[9px] opacity-80">{percentage}%</span>}</div></button>{row.expandable && !initialLoading && expanded === row.key && details[row.key]}</div>; })}</div><div data-testid="advanced-profit-net-hero" dir="ltr" className="m-4 flex min-h-[64px] items-center justify-between rounded-xl bg-emerald-600 px-5 text-white"><p className="num flex items-baseline gap-1 text-xl font-black">{!initialLoading && productCostComplete && netMargin && <span data-testid="advanced-profit-net-margin" title="هامش صافي الأرباح">{netMargin}%</span>}<span>{initialLoading ? "—" : !productCostComplete ? "ناقص التكلفة" : !salesConversionComplete || !adsSpendAvailable || !finalProfitComplete || netProfit === null ? "غير مكتمل" : optionalMoney(netProfit)}</span>{!initialLoading && productCostComplete && salesConversionComplete && adsSpendAvailable && netProfit !== null && <span className="text-sm">ر.س</span>}</p><div dir="rtl"><p className="font-black">صافي الأرباح{!initialLoading && finalProfitComplete && productCostComplete && salesConversionComplete && adsSpendAvailable && netProfit !== null && paymentFeesState.estimated && <span className="block text-[10px] font-semibold text-emerald-100" data-testid="advanced-profit-net-estimate">{paymentFeesState.estimateLabel}</span>}</p><p className="text-[9px] text-emerald-100">{!initialLoading && !cohortState.complete ? cohortState.hint : !initialLoading && !paymentFeesState.complete && !paymentFeesState.partial ? paymentFeesState.hint : !initialLoading && !productCostComplete ? "بانتظار حسم خيارات المنتجات وتكاليفها" : !initialLoading && !salesConversionComplete ? "بانتظار سعر صرف موثّق من طلب سلة" : !initialLoading && profitState.sharedSpendPeriodPending ? "بانتظار بيانات صرف الإعلانات للفترة المحددة" : !initialLoading && summarySpendPending ? "بانتظار تحديث الملخص وفق الصرف الحالي" : !initialLoading && !adsSpendAvailable ? "بانتظار اكتمال بيانات الإعلانات" : !initialLoading && netProfit === null ? "بانتظار اكتمال احتساب صافي الربح" : adsSpendProvisional ? "تقديري حتى آخر مزامنة للإعلانات" : paymentFeesState.partial ? "بعد خصم الرسوم المثبتة؛ بعض العمولات البنكية غير مكتملة" : "بعد جميع التكاليف والمصروفات"}</p></div></div></Panel>;
}

function orderSource(order) {
    return [
        order?.source?.channel,
        order?.source?.platform,
        order?.source?.source,
        typeof order?.source === "string" ? order.source : "",
        order?.utm?.source,
        order?.utm_source,
        order?.marketing?.source,
        order?.attribution?.source,
        order?.source_channel,
    ].map((value) => String(value || "").trim().toLowerCase()).find(Boolean) || "";
}

function SourceBadge({ order, campaignReport }) {
    const source = orderSource(order);
    let badge = null;
    if (source.includes("snap")) badge = { label: "سناب", mark: "👻", className: "border-yellow-300 bg-yellow-300 text-slate-950" };
    else if (source.includes("tiktok") || source.includes("tik tok")) badge = { label: "تيك توك", mark: "♪", className: "border-slate-900 bg-slate-950 text-white" };
    else if (source.includes("meta") || source.includes("facebook") || source.includes("instagram") || source === "fb" || source === "ig") badge = { label: "ميتا", mark: source.includes("instagram") ? <Instagram className="h-3 w-3" /> : "∞", className: "border-blue-500 bg-blue-500 text-white" };
    else if (source.includes("google") || source.includes("adwords") || source.includes("gads")) badge = { label: "جوجل", mark: "G", className: "border-blue-200 bg-white text-blue-600" };
    if (!badge) return null;
    return <CampaignHoverBadge badge={badge} campaign={resolveOrderCampaign(order)} report={campaignReport} />;
}

const ORDER_STATUS_AR = {
    under_review: "بانتظار المراجعة",
    reviewed: "تمت المراجعة",
    processing: "قيد التنفيذ",
    completed: "تم التنفيذ",
    delivering: "جاري التوصيل",
    delivered: "تم التوصيل",
    shipped: "تم الشحن",
    canceled: "ملغي",
    cancelled: "ملغي",
    refunded: "مسترجع",
};

function orderStatusLabel(order) {
    const raw = order?.status_native || order?.status?.name || order?.status || "";
    const normalized = String(raw).trim().toLowerCase().replaceAll(" ", "_");
    return ORDER_STATUS_AR[normalized] || raw || "بانتظار المراجعة";
}

function orderCity(order) {
    return orderCityLabel(order);
}

function CustomerAvatar({ customer }) {
    const avatarUrl = String(customer?.avatar_url || "").trim();
    const gender = String(customer?.gender || "").toLowerCase();
    const fallback = gender === "female" ? "👩" : gender === "male" ? "👨" : null;
    return <div className="relative flex h-11 w-11 shrink-0 items-center justify-center overflow-hidden rounded-full bg-slate-100 text-slate-600 sm:h-12 sm:w-12">
        {fallback ? <span className="text-xl leading-none sm:text-2xl">{fallback}</span> : <User size={22} weight="fill" />}
        {avatarUrl && <img src={avatarUrl} alt="" className="absolute inset-0 h-full w-full object-cover" loading="lazy" referrerPolicy="no-referrer" onError={(event) => { event.currentTarget.style.display = "none"; }} />}
    </div>;
}

export function LatestOrders({ orders, totals = {}, operatingContext }) {
    // The dashboard and Orders V2 use exactly one shared cached batch reader.
    // Only the eight currently rendered rows contribute campaign identities.
    // Hover itself never fetches a route, touches Mongo or syncs a platform.
    const campaignHover = useCampaignHover(orders, { limit: 8, visibleCount: 8, totals, operatingContext });
    const orderCount = Number(totals.total_orders || 0);
    const totalSales = finiteFinancialValue(totals.total_sales);
    const average = orderCount > 0 && totalSales !== null
        ? totalSales / orderCount
        : null;
    return <Panel className="border-sky-200" testid="advanced-latest-orders" title="أحدث الطلبات">
        <div className="flex h-14 items-center justify-between border-b border-sky-700 bg-sky-600 px-4 text-white">
            <h2 className="flex items-center gap-2 font-extrabold"><ShoppingBag className="h-5 w-5" />أحدث الطلبات</h2>
            <div className="flex items-center gap-3 text-[10px] font-bold"><span className="inline-flex items-center gap-1 rounded-full bg-white/15 px-2 py-1"><ShoppingBag className="h-3.5 w-3.5" />{integer(orderCount)} طلب</span><span className="whitespace-nowrap">متوسط: <b className="num">{average == null ? "—" : `${money(average)} ر.س`}</b></span></div>
        </div>
        <div className="divide-y divide-slate-100">{orders.slice(0, 8).map((order) => {
            const id = String(order.order_number);
            const status = orderStatusLabel(order);
            const itemCount = Array.isArray(order.items) && order.items.length
                ? order.items.reduce((sum, item) => {
                    const quantity = Number(item?.quantity ?? item?.qty ?? 1);
                    return sum + (Number.isInteger(quantity) && quantity >= 0 ? quantity : 1);
                }, 0)
                : Number(order.items_count || 0);
            const payment = order.payment?.method_native || order.payment?.method || order.payment_method || "غير محدد";
            return <Link
                key={id}
                to={`/orders-v2/${encodeURIComponent(id)}?returnTo=${encodeURIComponent("/dashboard-advanced")}`}
                dir="rtl"
                className="dashboard-order-row flex min-h-[88px] items-center gap-3 px-4 py-4 text-right hover:bg-slate-50 sm:px-5"
            >
                <CustomerAvatar customer={order.customer} />
                <div className="min-w-0 flex-1">
                    <div className="flex min-w-0 flex-wrap items-center gap-2">
                        <div className="min-w-0 truncate text-[15px] font-semibold">{order.customer?.name || "عميل بدون اسم"}</div>
                        {order.is_new && <span className="shrink-0 rounded-full border border-rose-300 px-2 py-0.5 text-[11px] font-bold text-rose-600">جديد</span>}
                    </div>
                    <div className="mt-1 flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-[11px] text-slate-400 sm:text-xs">
                        <span className="whitespace-nowrap">#{id}</span><span>•</span>
                        <span className="whitespace-nowrap">{orderCity(order)}</span><span>•</span>
                        <span className="inline-flex items-center gap-1 whitespace-nowrap"><span className="h-2 w-2 shrink-0 rounded-full bg-slate-800" />{status}</span><span>•</span>
                        <span className="whitespace-nowrap">{itemCount} قطعة</span><span>•</span>
                        <span className="whitespace-nowrap">{payment}</span>
                    </div>
                </div>
                <div className="dashboard-order-amount shrink-0 text-left">
                    <div className="flex items-center justify-end gap-1.5"><SourceBadge order={order} campaignReport={campaignHover[campaignHoverKey(order)]} /><OrderCurrencyAmount order={order} /></div>
                    <div className="mt-1 whitespace-nowrap text-[11px] text-slate-400 sm:text-xs">{relativeTime(order.created_at || order.order_date)}</div>
                </div>
                <ChevronLeft className="h-4 w-4 shrink-0 text-slate-300" />
            </Link>;
        })}</div>
    </Panel>;
}

export function GaLive({ data: googleData }) { const [source, setSource] = useState("google"); const [mezanData, setMezanData] = useState(null); const data = source === "google" ? googleData : mezanData; const [hoveredMinute, setHoveredMinute] = useState(null); const pages = data?.top_pages || []; const minutes = data?.active_users?.per_minute || []; const max = Math.max(1, ...pages.map((p) => Number(p.views || 0))); const minuteMax = Math.max(1, ...minutes.map((m) => Number(m.active_users || 0))); return <div className="space-y-4"><div role="group" aria-label="مصدر بيانات الزيارات" className="flex gap-2 rounded-xl border bg-white p-2">{[["google", "Google Analytics"], ["mezan", "ميزان"]].map(([key, label]) => <button type="button" key={key} aria-pressed={source === key} onClick={() => { setSource(key); setHoveredMinute(null); }} className={`flex-1 rounded-lg px-2 py-2 text-xs font-bold ${source === key ? "bg-teal-700 text-white" : "bg-slate-100 text-slate-700"}`}>{label}</button>)}</div>{source === "mezan" && <p className="text-xs text-slate-500">{mezanData ? "زوار رُصد نشاطهم — آخر 30 دقيقة · الصفحات حسب الرابط" : "بيانات ميزان اللحظية غير متاحة بعد"}</p>}<Panel className="border-blue-200" testid="advanced-ga-pages" title={source === "google" ? "Google Analytics 4 — مباشر" : "ميزان — مباشر"}><div className="flex h-14 items-center gap-2 border-b border-blue-800 bg-blue-700 px-4 text-white"><BarChart3 className="h-5 w-5" /><h2 className="text-sm font-black">{source === "google" ? "Google Analytics 4 — مباشر" : "ميزان — مباشر"}</h2></div><div className="p-4"><h3 className="mb-3 text-sm font-extrabold">الصفحات الأكثر مشاهدة</h3>{pages.slice(0, 6).map((p, i) => <div key={`${p.title}-${i}`} className="mb-3"><div className="flex justify-between gap-2 text-[10px]"><span className="truncate">{p.title}</span><b>{p.views}</b></div><div className="mt-1 h-1.5 rounded bg-slate-100"><div className="h-full rounded bg-blue-500" style={{ width: `${Number(p.views || 0) / max * 100}%` }} /></div></div>)}</div></Panel><Panel className="border-violet-200" testid="advanced-ga-users" title="المستخدمون النشطون الآن"><div className="flex h-14 items-center gap-2 border-b border-violet-800 bg-violet-700 px-4 text-white"><UsersRound className="h-5 w-5" /><h2 className="font-black">المستخدمون النشطون الآن</h2></div><div className="grid grid-cols-2 gap-2 p-4"><Metric label="آخر 30 دقيقة" value={data ? integer(data.active_users?.last_30_minutes) : "—"} Icon={UsersRound} tone="bg-blue-50 text-blue-600" /><Metric label="آخر 5 دقائق" value={data ? integer(data.active_users?.last_5_minutes) : "—"} Icon={UsersRound} tone="bg-violet-50 text-violet-600" /></div><div className="relative px-4 pb-4" onMouseLeave={() => setHoveredMinute(null)}>
{hoveredMinute && <div role="tooltip" className="pointer-events-none absolute inset-x-4 top-0 z-10 rounded bg-slate-900 px-2 py-1 text-center text-xs text-white" dir="rtl">{Number(hoveredMinute.minutes_ago) === 0 ? "الدقيقة الحالية" : `قبل ${hoveredMinute.minutes_ago} دقيقة`}: {integer(hoveredMinute.active_users)} مستخدم نشط</div>}
<div className="flex h-32 items-end gap-1" dir="ltr" data-testid="advanced-ga-active-chart">{minutes.map((m, i) => <button type="button" key={i} aria-label={`${Number(m.minutes_ago) === 0 ? "الدقيقة الحالية" : `قبل ${m.minutes_ago} دقيقة`}: ${integer(m.active_users)} مستخدم نشط`} onMouseEnter={() => setHoveredMinute(m)} onFocus={() => setHoveredMinute(m)} onBlur={() => setHoveredMinute(null)} onClick={() => setHoveredMinute(m)} className="max-h-full min-w-0 flex-1 rounded-t bg-violet-600 focus-visible:outline focus-visible:outline-2 focus-visible:outline-violet-900" style={{ height: `${Math.min(100, Math.max(4, Number(m.active_users || 0) / minuteMax * 100))}%` }} />)}</div></div></Panel><MezanLiveSourcesCard onData={setMezanData} /></div>; }

export async function loadDashboardPeriodSnapshot({
    next,
    background = false,
    requestSequence,
    isLatest,
    apiClient = api,
    setData,
    setLoading,
    setLoadError,
    platformSpendLoader = null,
    onPlatformSpend,
    onReadError,
    platformSpendTimeoutMs = 12000,
    now = Date.now,
    endpoint = "/dashboard-v2",
    refresh = false,
    signal,
}) {
    if (!background) {
        setLoading(true);
        setLoadError(null);
    }
    try {
        const query = new URLSearchParams(endpoint === "/dashboard-v2" ? filtersToQueryString(next) : dashboardCardQuery(next));
        if (endpoint === "/dashboard-v2") query.set("_refresh", String(now()));
        if (refresh) query.set("refresh", "true");
        const platformSpendPromise = typeof platformSpendLoader === "function"
            ? platformSpendLoader({
                dateFrom: next.from,
                dateTo: next.to || next.from,
                refresh: false,
            }).then((value) => {
                if (isLatest(requestSequence) && value?.date_from === next.from
                    && value?.date_to === (next.to || next.from)) onPlatformSpend?.(value);
                return value;
            }).catch(() => null)
            : Promise.resolve(null);
        const requestConfig = () => ({
            signal,
            timeout: DASHBOARD_CARD_REQUEST_TIMEOUT_MS,
            _mezanAuthDeadlineAt: Date.now() + DASHBOARD_CARD_REQUEST_TIMEOUT_MS,
            headers: { "Cache-Control": "no-cache", Pragma: "no-cache" },
        });
        const matchesRange = (response) => !response?.config
            || dashboardRequestRangeKey(response.config) === dashboardRequestRangeKey({ url: `${endpoint}?${query.toString()}` });
        const read = async () => {
            const url = `${endpoint}?${query.toString()}`;
            if (!endpoint.startsWith("/dashboard-v2/cards/")) return apiClient.get(url, requestConfig());
            let completed;
            const data = await demandRead(async (network) => {
                completed = await apiClient.get(url, { ...requestConfig(), ...network,
                    params: { demand: true }, _mezanAuthDeadlineAt: Date.now() + DASHBOARD_CARD_REQUEST_TIMEOUT_MS });
                return completed;
            }, { signal });
            return { ...completed, data };
        };
        let response = await read();
        let timeoutId;
        const platformSpend = await Promise.race([
            platformSpendPromise,
            new Promise((resolve) => {
                timeoutId = setTimeout(() => resolve(null), platformSpendTimeoutMs);
            }),
        ]).finally(() => clearTimeout(timeoutId));
        if (!isLatest(requestSequence) || !matchesRange(response)) return;
        const sameRangeSpend = platformSpend?.date_from === next.from
            && platformSpend?.date_to === (next.to || next.from) ? platformSpend : null;
        const spendRange = { fromDate: next.from, toDate: next.to || next.from };
        const executiveBasisChanged = !refresh && endpoint === "/dashboard-v2/cards/executive"
            && (dashboardAvailableAmount(sameRangeSpend, spendRange) !== null
                && !dashboardCanonicalSpendMatches(response.data, sameRangeSpend)
                || DASHBOARD_ADS_PROVIDERS.some((provider) =>
                    dashboardIndependentProviderAmount(sameRangeSpend, provider, spendRange) !== null
                    && !dashboardIndependentProviderSpendMatches(
                        response.data?.ads_v2?.executive_breakdown, sameRangeSpend, provider, spendRange,
                    )));
        if (sameRangeSpend && (executiveBasisChanged
            || needsCanonicalDashboardSpendRefresh(response.data, sameRangeSpend))) {
            // Recompute profit and fees on the backend after saved spend proof
            // becomes available or changes its amount/account basis. Retry only
            // once within this admitted read, without another platform sync or
            // client-side profit/fee arithmetic. A forced read may still join
            // in-flight work; unmatched results retain the rendering gate.
            if (endpoint === "/dashboard-v2") query.set("_refresh", `${now()}-spend-recompute`);
            query.set("refresh", "true");
            response = await read();
            if (!isLatest(requestSequence) || !matchesRange(response)) return;
        }
        // The executive card keeps financial totals and bank fees owned by the
        // canonical reader. Newer spend is a shared display snapshot until the
        // existing scheduled/manual executive read confirms the matching basis.
        const periodData = sameRangeSpend
            ? endpoint === "/dashboard-v2/cards/executive"
                ? { ...response.data, dashboard_platform_spend: sameRangeSpend }
                : mergeDashboardWithPlatformSpend(response.data, sameRangeSpend)
            : response.data;
        if (isLatest(requestSequence)) {
            setData(periodData);
            setLoadError(null);
            return periodData;
        }
    } catch (error) {
        if (isLatest(requestSequence)) {
            onReadError?.(error);
            if (!background && !dashboardReadCancelled(error)) setLoadError("تعذر تحميل بيانات الفترة المحددة");
        }
    } finally {
        if (isLatest(requestSequence)) setLoading(false);
    }
}

function dashboardReadCancelled(error) {
    return error?.name === "AbortError" || error?.name === "CanceledError" || error?.code === "ERR_CANCELED";
}

function dashboardAuthorityRejected(error) {
    const detail = error?.response?.data?.detail;
    const code = typeof detail === "string" ? detail : detail?.code;
    return [401, 403].includes(error?.response?.status)
        || ["read_owner_changed", "read_permission_changed", "read_source_changed", "read_authorization_changed"].includes(code);
}

export default function AdvancedDashboard() {
    const auth = useOptionalAuth();
    const user = auth?.user;
    const authorityKey = JSON.stringify([auth?.authStatus, user?.id, user?.created_by,
        user?.role, user?.is_owner, user?.web_page_access]);
    // Before the new principal's passive reads, discard the date-only transport
    // cache and in-flight join registry. Old mounted callbacks are fenced below.
    useLayoutEffect(() => { clearDashboardPlatformSpendCache(); }, [authorityKey]);
    if (auth && auth.authStatus !== "authenticated") return null;
    return <AdvancedDashboardContent key={authorityKey} />;
}

function AdvancedDashboardContent() {
    const [filters, setFilters] = useState(() => defaultFilters("today"));
    const [data, setData] = useState(null); const [carts, setCarts] = useState([]); const [cartSummary, setCartSummary] = useState({ abandoned_count: 0, recovered_count: 0 }); const [ga, setGa] = useState(null); const [loading, setLoading] = useState(true); const [loadError, setLoadError] = useState(null);
    const [dataKey, setDataKey] = useState(null);
    const [executiveRead, setExecutiveRead] = useState({ key: null, pending: false, error: false, paused: false, retained: null });
    const displayedExecutiveSnapshot = useRef(null);
    const [platformSpend, setPlatformSpend] = useState({ value: null, version: 0 });
    const platformReadSequence = useRef(0);
    const selectedPlatformRange = useRef(null);
    selectedPlatformRange.current = { from: filters.from, to: filters.to || filters.from };
    const beginPlatformRead = useCallback(() => ++platformReadSequence.current, []);
    const receivePlatformSpend = useCallback((value, version) => {
        const range = selectedPlatformRange.current;
        if (!range.from || value?.date_from !== range.from || value?.date_to !== range.to
            || version !== platformReadSequence.current) return;
        setPlatformSpend((current) => version >= current.version ? { value, version } : current);
    }, []);
    const visiblePlatformSpend = platformSpend.value?.date_from === filters.from
        && platformSpend.value?.date_to === (filters.to || filters.from) ? platformSpend.value : null;
    const filterKey = dashboardCardQuery(filters);
    const visibleData = dataKey === filterKey ? data : null;
    const currentExecutiveRead = executiveRead.key === filterKey ? executiveRead : null;
    const retainedExecutive = currentExecutiveRead?.retained;
    const profitData = retainedExecutive?.data || visibleData;
    const profitPlatformSpend = retainedExecutive ? retainedExecutive.platformSpend : visiblePlatformSpend;
    // Preserve the pair actually displayed, including matching spend that arrived
    // after the loader's bounded wait. Never resurrect an older numeric result.
    useLayoutEffect(() => {
        displayedExecutiveSnapshot.current = profitData
            ? { key: filterKey, data: profitData, platformSpend: profitPlatformSpend } : null;
    }, [filterKey, profitData, profitPlatformSpend]);
    const topProducts = useDashboardCardSnapshot({
        endpoint: "/dashboard-v2/cards/top-products",
        filters,
        intervalMs: TOP_PRODUCTS_REFRESH_MS,
        errorMessage: "تعذر تحديث المنتجات الأكثر مبيعًا",
    });
    const periodSummary = useDashboardCardSnapshot({
        endpoint: "/dashboard-v2/cards/period-summary",
        filters,
        intervalMs: PERIOD_SUMMARY_REFRESH_MS,
        errorMessage: "تعذر تحديث ملخص الفترة",
    });
    const { orders, hasMore: hasMoreOrders, loading: ordersLoading, loadMore: loadMoreOrders } = useOrders();
    const dashboardDataRef = useRef(null);
    const requestSequenceRef = useRef(0);
    const executiveControllerRef = useRef(null);
    const executiveDueRef = useRef({ key: null, at: 0 });
    const dashboardRefreshGateRef = useRef(null);
    if (dashboardRefreshGateRef.current === null) {
        dashboardRefreshGateRef.current = createDashboardFetchAdmission();
    }
    const lastOrderSignatureRef = useRef("");
    const orderSignature = useMemo(() => dashboardOrdersSignature(orders), [orders]);
    const loadPeriod = useCallback(async (next, { background = false, refresh = false } = {}) => {
        const nextKey = dashboardCardQuery(next);
        if (background && executiveDueRef.current.key === nextKey && Date.now() < executiveDueRef.current.at) return;
        const gate = dashboardRefreshGateRef.current;
        if (!gate.start(background)) return;
        executiveControllerRef.current?.abort();
        const controller = new AbortController();
        executiveControllerRef.current = controller;
        const requestSequence = ++requestSequenceRef.current;
        const platformVersion = beginPlatformRead();
        const retained = displayedExecutiveSnapshot.current?.key === nextKey ? displayedExecutiveSnapshot.current : null;
        setLoadError(null);
        setExecutiveRead({ key: nextKey, pending: true, error: false, paused: false, retained });
        let readError = null;
        try {
            const result = await loadDashboardPeriodSnapshot({
                next,
                background,
                endpoint: "/dashboard-v2/cards/executive",
                refresh,
                signal: controller.signal,
                requestSequence,
                isLatest: (sequence) => sequence === requestSequenceRef.current,
                setData: (value) => {
                    setData(value); setDataKey(nextKey);
                    // A completed unknown result is authoritative too: commit it,
                    // rather than retaining an older numeric profit indefinitely.
                    setExecutiveRead({ key: nextKey, pending: false, error: false, paused: false, retained: null });
                },
                setLoading,
                setLoadError,
                platformSpendLoader: getDashboardAdsSpend,
                onPlatformSpend: (value) => receivePlatformSpend(value, platformVersion),
                onReadError: (error) => { readError = error; },
            });
            if (requestSequence === requestSequenceRef.current) {
                if (!result) {
                    const rejected = dashboardAuthorityRejected(readError);
                    const paused = !rejected && dashboardReadCancelled(readError);
                    if (rejected) {
                        displayedExecutiveSnapshot.current = null;
                        setDataKey(null);
                    }
                    setExecutiveRead({ key: nextKey, pending: false, error: !paused, paused,
                        retained: rejected ? null : retained });
                }
                executiveDueRef.current = { key: nextKey, at: document.hidden || navigator.onLine === false
                    ? 0 : nextDashboardCardReadAt(result, EXECUTIVE_REFRESH_MS) };
            }
        } finally {
            if (executiveControllerRef.current === controller) executiveControllerRef.current = null;
            gate.finish(background);
        }
    }, [beginPlatformRead, receivePlatformSpend]);
  const refreshDashboard = useCallback(() => {
    if (
      (typeof document !== "undefined" && document.hidden)
      || (typeof navigator !== "undefined" && !navigator.onLine)
    ) return;
    void loadPeriod(filters, { background: true });
  }, [filters, loadPeriod]);
    const refreshAll = () => {
        void loadPeriod(filters, { refresh: true });
        void topProducts.refresh();
        void periodSummary.refresh();
    };
    useEffect(() => {
        void loadPeriod(filters);
        return () => executiveControllerRef.current?.abort();
    }, [filters, loadPeriod]);
    useEffect(() => { dashboardDataRef.current = visibleData; }, [visibleData]);
    useEffect(() => () => { requestSequenceRef.current += 1; executiveControllerRef.current?.abort(); }, []);
    useEffect(() => {
        const previousSignature = lastOrderSignatureRef.current;
        lastOrderSignatureRef.current = orderSignature;
        if (shouldRefreshDashboardForOrders(previousSignature, orderSignature, Boolean(dashboardDataRef.current))) {
      refreshDashboard();
        }
  }, [orderSignature, refreshDashboard]);
    useEffect(() => {
    const pause = () => { executiveControllerRef.current?.abort(); };
    const handleVisibilityChange = () => { if (document.hidden) pause(); else refreshDashboard(); };
    const timer = window.setInterval(refreshDashboard, DASHBOARD_AUTO_REFRESH_MS);
    window.addEventListener("focus", refreshDashboard);
    window.addEventListener("online", refreshDashboard);
    window.addEventListener("offline", pause);
    document.addEventListener("visibilitychange", handleVisibilityChange);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener("focus", refreshDashboard);
      window.removeEventListener("online", refreshDashboard);
      window.removeEventListener("offline", pause);
      document.removeEventListener("visibilitychange", handleVisibilityChange);
    };
  }, [refreshDashboard]);
    useEffect(() => {
        if (!ABANDONED_CARTS_DASHBOARD_AUTO_SYNC) return;
        let active = true;
        let cartRequestInFlight = false;
        const loadCarts = async () => {
            if (cartRequestInFlight || (typeof document !== "undefined" && document.hidden) || (typeof navigator !== "undefined" && !navigator.onLine)) return;
            cartRequestInFlight = true;
            const cartQuery = new URLSearchParams({ from_date: filters.from || "", to_date: filters.to || filters.from || "" }).toString();
            try {
                const result = await api.get(`/dashboard-v2/abandoned-carts/recent?${cartQuery}`);
                if (!active) return;
                setCarts(result.data?.items || []);
                setCartSummary({ abandoned_count: Number(result.data?.abandoned_count || 0), recovered_count: Number(result.data?.recovered_count || 0) });
            } catch { /* Keep the last good cart snapshot during transient failures. */ }
            finally { cartRequestInFlight = false; }
        };
        const handleVisibilityChange = () => { if (!document.hidden) loadCarts(); };
        loadCarts();
        const timer = window.setInterval(loadCarts, CARTS_AUTO_REFRESH_MS);
        window.addEventListener("focus", loadCarts);
        window.addEventListener("online", loadCarts);
        document.addEventListener("visibilitychange", handleVisibilityChange);
        return () => {
            active = false;
            window.clearInterval(timer);
            window.removeEventListener("focus", loadCarts);
            window.removeEventListener("online", loadCarts);
            document.removeEventListener("visibilitychange", handleVisibilityChange);
        };
    }, [filters.from, filters.to]);
    useEffect(() => {
        let active = true;
        let inFlight = false;
        const loadGa = async () => {
            if (!active || inFlight || document.hidden || !navigator.onLine) return;
            inFlight = true;
            try {
                const result = await api.get("/integrations-v2/google_analytics_4/realtime-dashboard");
                if (active) setGa(result.data);
            } catch { /* Preserve the last successful realtime snapshot. */ }
            finally { inFlight = false; }
        };
        loadGa();
        const timer = window.setInterval(loadGa, 60_000);
        return () => { active = false; window.clearInterval(timer); };
    }, []);
    return <div dir="rtl" className="space-y-4" data-testid="advanced-dashboard-page">
        <header className="flex flex-wrap items-center justify-between gap-3">
            <div><p className="text-xs text-slate-400">لوحة التحكم الافتراضية</p><h1 className="text-2xl font-black sm:text-3xl">لوحة التحكم المتقدمة</h1></div>
<Link to={`/dashboard-charts?from=${filters.from}&to=${filters.to}`} className="inline-flex items-center gap-2 rounded-xl bg-blue-700 px-4 py-2 text-sm font-black text-white shadow-sm"><BarChart3 className="h-4 w-4" />لوحة الرسم البياني</Link>
            <Link to="/dashboard-v2" className="inline-flex items-center gap-2 rounded-xl border bg-white px-4 py-2 text-sm font-bold"><ArrowRight className="h-4 w-4" />لوحة التحكم القديمة</Link>
        </header>
        <div className="flex items-stretch gap-2"><div className="min-w-0 flex-1"><AdvancedFilters value={filters} onChange={setFilters} defaultPreset="today" /></div><button type="button" onClick={refreshAll} disabled={loading} aria-busy={loading} className="rounded-xl border bg-white px-4 text-blue-700 disabled:cursor-wait disabled:opacity-60" aria-label="تحديث بيانات الفترة"><RefreshCw aria-hidden="true" className={`h-5 w-5 ${loading ? "animate-spin" : ""}`} /></button></div>
        {!loading && loadError && <Panel className="border-amber-200 bg-amber-50 p-5 text-sm font-bold text-amber-900"><span role="alert">{loadError} — {visibleData ? "تم الاحتفاظ بآخر بيانات موثوقة." : "لم تُعرض أرقام بديلة أو بيانات من فترة سابقة."}</span></Panel>}
        <PaymentMethodSetupNotice setup={visibleData?.payment_method_setup} />
        <PeriodSummaryCard data={periodSummary.data} filters={filters} loading={periodSummary.loading} error={periodSummary.error} onRefresh={periodSummary.refresh} />
        <CampaignAdvisorCard />
        <div dir="ltr" className="dashboard-columns grid min-w-0 grid-cols-1 items-start gap-4 min-[1280px]:grid-cols-[minmax(420px,460px)_minmax(0,1fr)]">
            <aside dir="rtl" className="min-w-0 space-y-4">
                <DashboardAdsSpendCard collapsible fromDate={filters.from} toDate={filters.to}
                    executiveSnapshot={visibleData} salesFilters={filters}
                    snapshot={visiblePlatformSpend} onSnapshot={receivePlatformSpend} beginSnapshotRead={beginPlatformRead} />
                <TopProductsCard rows={topProducts.data?.product_cost_v2?.product_rows} summary={topProducts.data?.product_cost_v2} filters={filters} loading={topProducts.loading} error={topProducts.error} onRefresh={topProducts.refresh} />
                {ABANDONED_CARTS_DASHBOARD_AUTO_SYNC ? <AbandonedCartsCard carts={carts} summary={cartSummary} />
                    : <Panel testid="advanced-abandoned-carts-frozen" title="السلات المتروكة"><div className="bg-slate-800 px-4 text-white"><h2 className="font-bold">السلات المتروكة</h2></div><p role="status" className="p-4 text-sm">تم إيقاف التحديث التلقائي مؤقتًا لتحسين أداء لوحة التحكم.</p></Panel>}
            </aside>
            <main dir="rtl" className="min-w-0">
                <div dir="ltr" className="dashboard-columns grid min-w-0 grid-cols-1 items-start gap-4 min-[1120px]:grid-cols-[minmax(0,2fr)_minmax(280px,.92fr)]">
                    <div dir="rtl" className="min-w-0 space-y-4">
                        <ProfitCard data={profitData} loading={loading} fromDate={filters.from} toDate={filters.to}
                            platformSpend={profitPlatformSpend} refreshing={Boolean(currentExecutiveRead?.pending)}
                            refreshError={Boolean(currentExecutiveRead?.error)} refreshPaused={Boolean(currentExecutiveRead?.paused)}
                            onRefresh={() => { void loadPeriod(filters, { refresh: true }); }} />
                        <LatestOrders orders={orders} totals={visibleData?.totals} operatingContext={visibleData ? filters : null} />
                    </div>
                    <div dir="rtl" className="min-w-0 space-y-4"><GaLive data={ga} /><LatestSoldProductsCard collapsible /></div>
                </div>
            </main>
        </div>
    </div>;
}


