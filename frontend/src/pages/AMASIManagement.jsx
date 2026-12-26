import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import api from "../lib/api";

const GOALS = [
    { key: "daily_ads_cap_sar", label: "هدف سقف الإعلان اليومي الموحّد", max: 15000, suffix: "ريال" },
    { key: "monthly_min_profit_sar", label: "هدف الربح الشهري الأدنى", max: 100000000, suffix: "ريال" },
    { key: "ramadan_sales_goal_sar", label: "هدف مبيعات رمضان", max: 100000000, suffix: "ريال" },
    { key: "ramadan_selling_days", label: "أيام البيع الفعلي لرمضان", min: 1, max: 366, suffix: "يومًا" },
];
const TASK_KINDS = { team_digest: "ملخص أعمال الفريق", saved_budget_review: "مراجعة سقف الإنفاق",
    saved_finance_review: "مراجعة الأرباح والتكاليف المحفوظة", saved_inventory_review: "مراجعة جاهزية المخزون",
    saved_campaign_review: "مراجعة ربحية الحملات المحفوظة" };
const TASK_STATES = { queued: "في الانتظار", running: "قيد المعالجة", retry_wait: "بانتظار إعادة المحاولة", failed: "تحتاج مراجعة", completed: "مكتملة" };
const SCHEDULE_STATES = { pending_owner_activation: "بانتظار اعتماد المالك", active: "معتمد", paused: "متوقف" };
const REVIEW_REASONS = {
    external_research_and_cost_policy_require_owner_review: "المصادر الخارجية وأي تكلفة بحث إضافية تحتاج مراجعة.",
    product_proposals_require_content_and_pricing_review: "تحتاج مقترحات المنتجات مراجعة المحتوى والتسعير.",
    creative_rights_and_generation_costs_require_owner_review: "تحتاج حقوق المحتوى وتكاليف الإنشاء مراجعة.",
    store_content_changes_require_separate_native_preview: "تعديلات المتجر تحتاج معاينة مستقلة قبل التنفيذ.",
    experiments_require_separate_native_evidence_and_authority: "التجارب تحتاج أدلة وتفويضًا مستقلًا قبل التنفيذ.",
    strategy_has_no_approved_deterministic_executor: "تحتاج خطة استراتيجية يراجعها المالك.",
    accounting_close_requires_existing_accounting_workflow: "الإقفال يتم عبر إجراءات المحاسبة المعتمدة.",
};
const BUDGET_REASONS = {
    native_remaining_commitment_proof_absent: "لم تُثبت الالتزامات الإعلانية المتبقية لجميع الحسابات.",
    native_monetary_reporting_lag_bound_absent: "لم يُثبت احتياط مالي يغطي تأخر تقارير الإنفاق.",
    native_account_set_unproven: "لم يُثبت اكتمال قائمة الحسابات المتصلة.",
    combined_spend_coverage_incomplete: "بيانات الإنفاق لا تغطي جميع الحسابات والفترة المطلوبة.",
    native_spend_observation_not_fresh_for_admission: "بيانات الإنفاق تحتاج ملاحظة أحدث قبل أي تفويض.",
    native_fx_proof_not_current_or_complete: "أسعار التحويل إلى الريال غير مكتملة أو غير حديثة.",
    native_policy_not_configured: "لم تُحفظ سياسة تفويض معتمدة.",
    native_emergency_stop: "إيقاف الطوارئ يمنع القرارات الإعلانية الجديدة.",
    native_policy_expired_or_expiry_unproven: "انتهت صلاحية سياسة التفويض أو تعذّر إثبات مدتها.",
};
const PROVIDERS = { snapchat: "Snapchat", tiktok: "TikTok", meta: "Meta", google: "Google Ads", google_ads: "Google Ads" };
const TOOL_LABELS = {
    mezan_product_profitability: "ربحية المنتجات والخيارات", mezan_order_profitability: "ربحية الطلب وبنوده",
    mezan_business_profitability: "ربحية المتجر", mezan_campaign_profitability: "ربحية الحملات",
    mezan_inventory_availability: "المخزون والمتاح للبيع", mezan_ads_budget_monitor: "السقف الإعلاني الموحّد",
    mezan_ads_decision_dashboard: "ملخص القرار الإعلاني", mezan_ai_executive_dashboard: "ملخص الإدارة التنفيذية",
    mezan_ai_memory_search: "البحث في ذاكرة الفريق", mezan_ai_memory_get: "قراءة سجل من الذاكرة",
    mezan_ai_memory_save: "حفظ مقترح أو تجربة", mezan_ai_decisions_history: "تاريخ القرارات",
    mezan_ai_experiments_history: "تاريخ التجارب", mezan_ai_team_activity: "نشاط الفريق",
    mezan_ai_tasks: "المهام المسجلة", mezan_ai_schedules: "الجداول المسجلة",
    mezan_ai_task_enqueue: "طلب مراجعة برمجية", mezan_ai_task_schedule: "اقتراح جدول مراجعة",
};
const inputClass = "w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm focus:border-indigo-500 focus:outline-none focus:ring-2 focus:ring-indigo-100 disabled:bg-slate-100";
const buttonClass = "rounded-lg bg-indigo-700 px-4 py-2 text-sm font-bold text-white hover:bg-indigo-800 disabled:cursor-not-allowed disabled:opacity-50";
const linkClass = "font-bold text-indigo-700 hover:underline";

function number(value) {
    return typeof value === "number" && Number.isFinite(value) ? value.toLocaleString("ar-SA", { maximumFractionDigits: 2 }) : "غير متاح";
}

function dateLabel(value) {
    if (!value || !/(?:Z|[+-]\d\d:\d\d)$/.test(String(value))) return "وقت التحديث غير موثّق";
    const stamp = new Date(value);
    return Number.isNaN(stamp.valueOf()) ? "وقت التحديث غير متاح" : new Intl.DateTimeFormat("ar-SA-u-ca-gregory", {
        timeZone: "Asia/Riyadh", dateStyle: "medium", timeStyle: "short",
    }).format(stamp);
}

function sourceState(source) {
    if (!source) return "غير متاح";
    return { ready: "لقطة جاهزة", building: "جارٍ التحديث", failed: "تعذّر التحديث", stale: "تحتاج تحديثًا", pending: "بانتظار التحديث" }[source.update_state] || "حالة غير مكتملة";
}

function clockLabel(schedule = {}) {
    if (schedule.cadence === "interval") return `كل ${number(schedule.interval_minutes)} دقيقة`;
    const clock = `${String(schedule.hour ?? 7).padStart(2, "0")}:${String(schedule.minute ?? 0).padStart(2, "0")}`;
    return `${{ daily: "يوميًا", weekly: "أسبوعيًا", monthly: "شهريًا" }[schedule.cadence] || "جدول محفوظ"}، ${clock} بتوقيت الرياض`;
}

function Panel({ title, children, id, className = "" }) {
    return <section id={id} className={`rounded-2xl border border-slate-200 bg-white p-5 shadow-sm ${className}`}>
        <h2 className="mb-4 text-lg font-extrabold text-slate-900">{title}</h2>{children}
    </section>;
}

function errorText(error) {
    const code = error?.response?.data?.detail?.code;
    const specific = { plan_runtime_not_ready: "محرك المتابعة أو ربط البيانات المالية غير جاهز. أعد قراءة الحالة قبل الاعتماد.",
        team_emergency_stop: "العمل متوقف بإيقاف الطوارئ؛ تعذّر تفعيل الجداول.",
        plan_goal_policy_changed_prepare_again: "تغيّرت الأهداف المعتمدة. جهّز الخطة مجددًا وراجعها قبل التفعيل.",
        plan_revision_changed: "تغيّرت نسخة الخطة أو أحد الجداول. حدّث الحالة وراجع الاختيارات مجددًا.",
        plan_schedule_namespace_conflict: "تعارض جدول محفوظ مع الخطة. تحتاج الحالة مراجعة قبل تجهيزها." };
    if (specific[code]) return specific[code];
    if (error?.response?.status === 409) return "تغيّرت البيانات أثناء العمل. حدّث الحالة ثم أعد المحاولة.";
    if (error?.response?.status === 403) return "الصلاحية أو إمكانية الحفظ غير متاحة حاليًا. راجع إعدادات المالك.";
    return "تعذّر تأكيد العملية. أعد المحاولة؛ يُحتفظ بمعرّف طلب الحفظ لمنع التكرار.";
}

function budgetErrorText(error) {
    const code = error?.response?.data?.detail?.code;
    if (["finance_mcp_owner_binding_required", "finance_mcp_scope_required", "finance_mcp_binding_revoked",
        "ai_management_budget_owner_binding_mismatch"].includes(code)) return "فحص الميزانية غير متاح: إعدادات القراءة المالية وربط حساب المالك تحتاج مراجعة.";
    if (code === "ai_ads_budget_collector_policy_revision_changed") return "تغيّرت سياسة التفويض أثناء الفحص. حدّث الحالة ثم اطلب الفحص مجددًا.";
    if (["ai_ads_budget_collector_release_changed", "finance_mcp_release_unverified"].includes(code)) return "تعذّر التحقق من إصدار النظام. حدّث الحالة وأعد الفحص بعد جاهزية الإصدار.";
    if (error?.response?.status === 403) return "لم يعد فحص الميزانية متاحًا لهذه الجلسة. حدّث الحالة أو أعد تسجيل الدخول.";
    if (error?.response?.status === 409) return "تغيّرت بيانات الفحص أثناء قراءتها. حدّث الحالة ثم اطلب الفحص مجددًا.";
    return "تعذّرت قراءة أدلة الميزانية الآن. يمكنك متابعة بقية المركز وإعادة الفحص لاحقًا.";
}

function BudgetEvidence({ evidence }) {
    const reasons = [...new Set((Array.isArray(evidence.blocked_reasons) ? evidence.blocked_reasons : []).map((reason) =>
        BUDGET_REASONS[reason] || "توجد أدلة إضافية غير مكتملة تحتاج مراجعة."))];
    return <div data-testid="amasi-budget-evidence" className="mt-4 space-y-3 text-sm">
        <p className="rounded-lg bg-amber-50 p-3 font-bold text-amber-950">أدلة حماية الميزانية غير مكتملة.</p>
        <p className="text-xs leading-6 text-slate-600">يوم الإنفاق بتوقيت الرياض: {evidence.day || "غير متاح"}. وقت بيانات الإنفاق: {dateLabel(evidence.native_spend_as_of)}.</p>
        <dl className="grid gap-3 sm:grid-cols-2">
            {[["إنفاق اليوم المتحقق", evidence.actual_spend_sar, "actual"], ["المجموع المعلوم للبيانات المتاحة", evidence.known_spend_subtotal_sar, "subtotal"],
                ["الالتزامات الإعلانية المتبقية", evidence.committed_remaining_sar, "commitments"], ["احتياط تأخر تقارير الإنفاق", evidence.reporting_lag_buffer_sar, "lag"]]
                .map(([label, value, key]) => <div className="rounded-lg border border-slate-200 p-3" key={key}><dt className="text-xs text-slate-600">{label}</dt>
                    <dd className="mt-1 font-bold" data-testid={`amasi-budget-${key}`}>{number(value)}{typeof value === "number" && Number.isFinite(value) ? " ريال" : ""}</dd></div>)}
            <div><dt className="text-xs text-slate-600">تغطية الإنفاق لجميع الحسابات</dt><dd className="mt-1 font-bold">{evidence.spend_coverage_complete === true ? "مكتملة للمصدر المحفوظ" : "غير مكتملة"}</dd></div>
            <div><dt className="text-xs text-slate-600">حداثة بيانات الإنفاق</dt><dd className="mt-1 font-bold">{evidence.spend_observation_fresh_for_admission === true ? "ضمن مهلة التحقق" : "تحتاج بيانات أحدث"}</dd></div>
        </dl>
        <ul data-testid="amasi-budget-reasons" className="list-inside list-disc space-y-2 leading-6 text-amber-950">{reasons.map((reason) => <li key={reason}>{reason}</li>)}</ul>
        <p className="text-xs leading-6 text-slate-600">المجموع المعلوم قد يغطي جزءًا من البيانات فقط. هذه ملاحظة محفوظة وقت الفحص، ولا تثبت ضمان سقف الإنفاق أو تمنح تفويضًا للتنفيذ.</p>
    </div>;
}

export default function AMASIManagement() {
    const [status, setStatus] = useState(null);
    const [team, setTeam] = useState(null);
    const [plan, setPlan] = useState(null);
    const [planError, setPlanError] = useState(false);
    const [selectedSchedules, setSelectedSchedules] = useState({});
    const [eventCatchUp, setEventCatchUp] = useState(false);
    const [goals, setGoals] = useState({});
    const [loading, setLoading] = useState(true);
    const [statusError, setStatusError] = useState(false);
    const [teamError, setTeamError] = useState(false);
    const [error, setError] = useState("");
    const [notice, setNotice] = useState("");
    const [busy, setBusy] = useState({});
    const [instruction, setInstruction] = useState({ title: "", body: "" });
    const [budgetEvidence, setBudgetEvidence] = useState(null);
    const [budgetError, setBudgetError] = useState("");
    const [budgetLoading, setBudgetLoading] = useState(false);
    const mounted = useRef(true);
    const loadVersion = useRef(0);
    const budgetVersion = useRef(0);
    const budgetAbort = useRef(null);
    const inFlight = useRef(new Set());
    const instructionAttempt = useRef(null);

    const load = useCallback(async (signal) => {
        const version = ++loadVersion.current;
        ++budgetVersion.current;
        budgetAbort.current?.abort(); budgetAbort.current = null;
        setBudgetEvidence(null); setBudgetError(""); setBudgetLoading(false);
        setLoading(true);
        await Promise.allSettled([
            api.get("/ai-management/status", { signal }).then(({ data }) => {
                if (!mounted.current || version !== loadVersion.current) return;
                setStatus(data);
                setStatusError(false);
                setGoals(Object.fromEntries(GOALS.map(({ key }) => [key, data?.goals?.goals?.[key] ?? ""])));
            }, () => { if (mounted.current && version === loadVersion.current) setStatusError(true); }),
            api.get("/ai-management/team", { signal }).then(({ data }) => {
                if (mounted.current && version === loadVersion.current) { setTeam(data); setTeamError(false); }
            }, () => { if (mounted.current && version === loadVersion.current) setTeamError(true); }),
            api.get("/ai-management/team/default-plan", { signal }).then(({ data }) => {
                if (mounted.current && version === loadVersion.current) {
                    setPlan(data); setPlanError(false); setSelectedSchedules({}); setEventCatchUp(false);
                }
            }, () => { if (mounted.current && version === loadVersion.current) setPlanError(true); }),
        ]);
        if (mounted.current && version === loadVersion.current) setLoading(false);
    }, []);

    useEffect(() => {
        mounted.current = true;
        const controller = new AbortController();
        load(controller.signal);
        return () => { mounted.current = false; controller.abort(); ++budgetVersion.current; budgetAbort.current?.abort(); };
    }, [load]);

    async function action(key, work) {
        if (inFlight.current.has(key)) return;
        inFlight.current.add(key);
        setBusy((previous) => ({ ...previous, [key]: true }));
        setError(""); setNotice("");
        try { await work(); }
        catch (failure) { if (mounted.current) setError(errorText(failure)); }
        finally {
            inFlight.current.delete(key);
            if (mounted.current) setBusy((previous) => ({ ...previous, [key]: false }));
        }
    }

    async function checkBudgetEvidence() {
        const revision = status?.ads_authority?.revision;
        if (budgetAbort.current || loading || statusError || !Number.isSafeInteger(revision) || revision < 0) return;
        const version = ++budgetVersion.current;
        const viewVersion = loadVersion.current;
        const controller = new AbortController();
        budgetAbort.current = controller;
        setBudgetEvidence(null); setBudgetError(""); setBudgetLoading(true);
        try {
            const { data } = await api.get("/ai-management/ads-authority/budget-evidence", {
                params: { expected_policy_revision: revision }, signal: controller.signal,
            });
            if (!mounted.current || controller.signal.aborted || version !== budgetVersion.current || viewVersion !== loadVersion.current) return;
            if (data?.read_only !== true || data.expected_policy_revision !== revision || data.status !== "blocked_native_commitment_and_lag_proof"
                || data.hard_spend_cap_guaranteed !== false || data.execution_authority_granted !== false) throw new Error("budget_diagnostic_contract_changed");
            setBudgetEvidence(data);
        } catch (failure) {
            if (mounted.current && !controller.signal.aborted && version === budgetVersion.current && viewVersion === loadVersion.current) setBudgetError(budgetErrorText(failure));
        } finally {
            if (mounted.current && version === budgetVersion.current) { budgetAbort.current = null; setBudgetLoading(false); }
        }
    }

    function saveGoals(event) {
        event.preventDefault();
        const values = Object.fromEntries(GOALS.map(({ key }) => [key, Number(goals[key])]));
        if (GOALS.some(({ key, min = 0, max }) => goals[key] === "" || !Number.isInteger(values[key]) || values[key] < min || values[key] > max)) {
            setError("أدخل أعدادًا صحيحة ضمن حدود الأهداف المعروضة."); return;
        }
        action("goals", async () => {
            const { data } = await api.put("/ai-management/goals", { expected_revision: status.goals.revision, ...values });
            if (!mounted.current) return;
            setStatus((previous) => ({ ...previous, goals: { ...previous.goals, revision: data.revision, goals: values } }));
            setNotice("حُفظت الأهداف. يبقى تفعيل التفويض خاضعًا لشروطه المستقلة.");
        });
    }

    function saveInstruction(event) {
        event.preventDefault();
        if (!status?.memory_writes_enabled || statusError) return;
        const payload = { title: instruction.title.trim(), body: instruction.body.trim() };
        if (!payload.title || !payload.body) return;
        const signature = JSON.stringify(payload);
        if (instructionAttempt.current?.signature !== signature) instructionAttempt.current = {
            signature, key: `amasi-owner-note-${Date.now()}-${Math.random().toString(36).slice(2)}`,
        };
        action("instruction", async () => {
            await api.post("/ai-management/team/owner-instructions", { ...payload, idempotency_key: instructionAttempt.current.key });
            if (!mounted.current) return;
            instructionAttempt.current = null;
            setInstruction({ title: "", body: "" });
            setNotice("حُفظت تعليمات المالك في الذاكرة المشتركة بمصدرها المعتمد.");
        });
    }

    function toggleSchedule(schedule) {
        if (!status?.memory_writes_enabled || statusError || status?.emergency_stop || team?.emergency_stop) return;
        action(`schedule:${schedule.schedule_id}`, async () => {
            const { data } = await api.post(`/ai-management/team/schedules/${encodeURIComponent(schedule.schedule_id)}/activation`, {
                active: schedule.state !== "active", expected_revision: schedule.revision,
            });
            if (!mounted.current) return;
            setTeam((previous) => ({ ...previous, schedules: (previous?.schedules || []).map((row) => row.schedule_id === schedule.schedule_id ? { ...row, ...data } : row) }));
            if ((plan?.entries || []).some((entry) => entry.schedule_id === schedule.schedule_id)) await load();
            setNotice(data.state === "active" ? "اعتُمد الجدول. تنفيذه مرتبط بإتاحة محرك المتابعة." : "أُوقف الجدول.");
        });
    }

    function stopTeam() {
        action("stop", async () => {
            const { data } = await api.post("/ai-management/emergency-stop", {});
            if (!mounted.current) return;
            setStatus((previous) => previous ? { ...previous, emergency_stop: data.team?.emergency_stop === true } : previous);
            if (data.team?.emergency_stop === true) {
                setTeam((previous) => previous ? { ...previous, emergency_stop: true } : previous);
                setSelectedSchedules({}); setEventCatchUp(false);
            }
            setNotice(data.provider_ads_paused === true ? "توقف العمل الجديد؛ راجع حالة الحملات في المنصات." :
                "توقف العمل الجديد للفريق. الإعلانات المنشورة تحتاج إجراءات الإيقاف المخصصة في منصاتها.");
        });
    }

    function preparePlan() {
        if (!writable || planError) return;
        action("plan", async () => {
            const { data } = await api.post("/ai-management/team/default-plan/prepare", {});
            if (!mounted.current) return;
            setPlan(data); setSelectedSchedules({}); setEventCatchUp(false);
            setNotice("جُهّزت خطة المتابعة للمراجعة. اختر الجداول التي تريد اعتمادها؛ لم يبدأ تشغيل جديد.");
            await load();
        });
    }

    function selectPlanSchedule(entry, checked) {
        setSelectedSchedules((previous) => ({ ...previous, [entry.schedule_id]: checked }));
        if (!checked && ["finance_13", "inventory_12"].includes(entry.entry_id)) setEventCatchUp(false);
    }

    function activatePlan() {
        if (!plan?.prepared || !writable || planError || stopped || !status?.team_worker_enabled || planGoalsChanged) return;
        const entries = (plan.entries || []).filter((entry) => selectedSchedules[entry.schedule_id]);
        if (!entries.length || entries.some((entry) => !Number.isInteger(entry.schedule_revision))) return;
        const payload = { expected_plan_revision: plan.revision,
            selections: entries.map((entry) => ({ schedule_id: entry.schedule_id, expected_revision: entry.schedule_revision })),
            enable_event_catch_up: eventCatchUp };
        action("plan", async () => {
            const { data } = await api.post("/ai-management/team/default-plan/activate", payload);
            if (!mounted.current) return;
            setPlan(data); setSelectedSchedules({}); setEventCatchUp(false);
            setNotice("اعتُمدت الجداول المختارة للمراجعات البرمجية من البيانات المحفوظة.");
            await load();
        });
    }

    const writable = status?.memory_writes_enabled === true && !statusError;
    const stopped = status?.emergency_stop === true || team?.emergency_stop === true;
    const tasks = Array.isArray(team?.tasks) ? team.tasks : [];
    const schedules = Array.isArray(team?.schedules) ? team.schedules : [];
    const planEntries = Array.isArray(plan?.entries) ? plan.entries : [];
    const planSchedules = new Set(planEntries.map((entry) => entry.schedule_id));
    const extraSchedules = schedules.filter((schedule) => !planSchedules.has(schedule.schedule_id) && !schedule.name?.startsWith("amasi-plan-v1:"));
    const selectedPlanCount = planEntries.filter((entry) => selectedSchedules[entry.schedule_id]).length;
    const canSelectEvents = planEntries.some((entry) => selectedSchedules[entry.schedule_id] && ["finance_13", "inventory_12"].includes(entry.entry_id));
    const planGoalsChanged = plan?.prepared && status?.goals && plan.goal_policy?.revision !== status.goals.revision;
    const financialTools = Array.isArray(status?.mcp_financial_tools) ? status.mcp_financial_tools : [];
    const teamTools = Array.isArray(status?.mcp_team_tools) ? status.mcp_team_tools : [];
    const authority = status?.ads_authority;

    return <div dir="rtl" data-testid="amasi-management" className="mx-auto max-w-7xl space-y-5 pb-10 text-slate-800">
        <header className="flex flex-wrap items-start justify-between gap-4">
            <div><p className="text-sm font-bold text-indigo-700">AMASI AI Management</p>
                <h1 className="mt-1 text-2xl font-extrabold text-slate-950 md:text-3xl">إدارة أماسي بالذكاء الاصطناعي</h1>
                <p className="mt-2 max-w-3xl text-sm leading-7 text-slate-600">الأهداف والسياسات، جاهزية البيانات، ومتابعة أعمال الفريق من مكان واحد.</p>
                {status?.generated_at && <p className="mt-1 text-xs text-slate-500">آخر قراءة: {dateLabel(status.generated_at)} — الرياض</p>}
            </div>
            <button type="button" className="rounded-lg border bg-white px-4 py-2 text-sm font-bold disabled:opacity-50" onClick={() => load()} disabled={loading}>
                {loading ? "جارٍ قراءة الحالة…" : "تحديث الحالة"}
            </button>
        </header>

        {error && <p role="alert" className="rounded-xl border border-red-200 bg-red-50 p-4 text-sm text-red-900">{error}</p>}
        {notice && <p role="status" className="rounded-xl border border-emerald-200 bg-emerald-50 p-4 text-sm text-emerald-900">{notice}</p>}
        {statusError && <p role="alert" className="rounded-xl border border-amber-200 bg-amber-50 p-4 text-sm">تعذّرت قراءة حالة الإدارة. استخدم تحديث الحالة لإعادة المحاولة؛ القيم غير المتاحة تظل غير محسومة.</p>}

        <section className="flex flex-wrap items-center justify-between gap-4 rounded-2xl border border-red-200 bg-red-50 p-5" aria-label="إيقاف العمل الجديد">
            <div><h2 className="font-extrabold text-red-950">{stopped ? "العمل الجديد للفريق متوقف" : "إيقاف العمل الجديد للفريق"}</h2>
                <p className="mt-1 max-w-3xl text-sm leading-7 text-red-900">يوقف المهام وطلبات التنفيذ الجديدة. إيقاف الإعلانات المنشورة يتم من أدوات المنصة المخصصة.</p>
            </div>
            <button type="button" data-testid="amasi-emergency-stop" onClick={stopTeam} disabled={busy.stop || stopped}
                className="rounded-lg bg-red-700 px-5 py-3 text-sm font-extrabold text-white hover:bg-red-800 disabled:opacity-50">{busy.stop ? "جارٍ الإيقاف…" : "إيقاف العمل الجديد الآن"}</button>
        </section>

        {status?.goals?.goals && <>
            <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">{GOALS.map(({ key, label, suffix }) => <div key={key} className="rounded-xl border border-slate-200 bg-white p-4">
                <p className="text-sm text-slate-600">{label}</p><p className="mt-3 text-2xl font-extrabold text-slate-950">{number(status.goals.goals[key])} <span className="text-xs font-normal text-slate-500">{suffix}</span></p>
            </div>)}</div>
            <Panel title="الأهداف المعتمدة">
                <form onSubmit={saveGoals} className="space-y-4">
                    <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">{GOALS.map(({ key, label, min = 0, max }) => <label key={key} className="space-y-2 text-sm font-bold">
                        <span>{label}</span><input name={key} type="number" step="1" min={min} max={max} required value={goals[key] ?? ""}
                            disabled={statusError || busy.goals} onChange={(event) => setGoals((previous) => ({ ...previous, [key]: event.target.value }))} className={inputClass} />
                    </label>)}</div>
                    <div className="flex flex-wrap items-center gap-3"><button data-testid="amasi-goals-save" type="submit" className={buttonClass} disabled={statusError || busy.goals}>{busy.goals ? "جارٍ الحفظ…" : "حفظ الأهداف"}</button>
                        <p className="text-xs leading-6 text-slate-600">السقف الأقصى 15,000 ريال لجميع الحسابات يوميًا بتوقيت الرياض. تعديل الهدف يُحفظ للتخطيط؛ راجع سياسة التفويض لتطبيق حد التنفيذ.</p></div>
                </form>
            </Panel>
        </>}

        <Panel title="جاهزية المصادر">
            <div className="grid gap-4 md:grid-cols-3">
                <div data-testid="amasi-finance-state" className="rounded-xl border bg-slate-50 p-4"><h3 className="font-bold">البيانات المالية</h3><p className="mt-2 text-sm">{sourceState(status?.finance)}</p><p className="mt-1 text-xs text-slate-500">{dateLabel(status?.finance?.updated_at)}</p><Link to="/operational-balances" className={`${linkClass} mt-3 inline-block text-sm`}>فتح المحاسبة والأرصدة</Link></div>
                <div data-testid="amasi-inventory-state" className="rounded-xl border bg-slate-50 p-4"><h3 className="font-bold">المخزون</h3><p className="mt-2 text-sm">{sourceState(status?.inventory)}</p><p className="mt-1 text-xs text-slate-500">{dateLabel(status?.inventory?.ready?.observed_at || status?.inventory?.updated_at)}</p><Link to="/inventory-v2" className={`${linkClass} mt-3 inline-block text-sm`}>فتح المخزون الفعلي</Link></div>
                <div className="rounded-xl border bg-slate-50 p-4"><h3 className="font-bold">التشغيل المستمر</h3><p className="mt-2 text-sm">{status ? status.team_worker_enabled ? "المحرك متاح" : "المحرك متوقف" : "غير متاح"}</p><p className="mt-1 text-xs leading-6 text-slate-500">المتابعات الحالية برمجية من البيانات المحفوظة. الجداول تحتاج اعتماد المالك وإتاحة المحرك.</p><a href="#amasi-tasks" className={`${linkClass} mt-3 inline-block text-sm`}>متابعة المهام والجداول</a></div>
            </div>
            <p className="mt-4 text-sm leading-7 text-slate-600">تُقرأ الأرباح والتكاليف من أدواتها المتخصصة، مع اكتمال البيانات وتاريخها. الربح غير المثبت يبقى غير محسوم.</p>
            <div className="mt-3 flex flex-wrap gap-x-5 gap-y-2 text-sm"><Link className={linkClass} to="/product-costs">تكاليف المنتجات</Link><Link className={linkClass} to="/ads-manager/recommendations">قرارات الحملات الحالية</Link><Link className={linkClass} to="/ai/control-center">مركز الذكاء والتحقق</Link></div>
        </Panel>

        <div className="grid items-start gap-5 lg:grid-cols-2">
            <Panel title="التفويض وحدود التشغيل">
                <p className={`rounded-lg p-3 text-sm font-bold ${authority?.effective_enabled ? "bg-emerald-50 text-emerald-900" : "bg-amber-50 text-amber-950"}`}>
                    {authority ? authority.effective_enabled ? "التفويض مفعّل ضمن السياسة المحفوظة" : "التفويض المستمر غير مفعّل" : "حالة التفويض غير متاحة"}
                </p>
                <dl className="mt-4 space-y-3 text-sm"><div className="flex justify-between gap-3"><dt>تفويضات مسجلة</dt><dd>{Array.isArray(authority?.grants) ? number(authority.grants.length) : "غير متاح"}</dd></div>
                    <div className="flex justify-between gap-3"><dt>سقف سياسة التفويض المحفوظة</dt><dd>{number(authority?.daily_cap_sar)}{typeof authority?.daily_cap_sar === "number" ? " ريال يوميًا" : ""}</dd></div>
                    <div className="flex justify-between gap-3"><dt>استدعاءات النماذج المدفوعة</dt><dd>{status?.paid_model_calls_enabled === false ? "غير مفعّلة" : "تحتاج مراجعة الحالة"}</dd></div>
                    <div className="flex justify-between gap-3"><dt>صلاحية حفظ الذاكرة والمهام</dt><dd>{status ? writable ? "متاحة للمالك" : "غير مفعّلة" : "غير متاح"}</dd></div>
                </dl>
                <p className="mt-4 text-xs leading-7 text-slate-600">التفويض الفعلي مرتبط بسياسة المالك، وحدود الميزانية، وصلاحيات كل منصة والتحقق بعد التنفيذ. سقف الإنفاق لا يُعرض كضمان تقني مكتمل.</p>
                <div className="mt-5 border-t border-slate-200 pt-4">
                    <h3 className="font-bold text-slate-900">فحص أدلة الميزانية</h3>
                    <p id="amasi-budget-description" className="mt-2 text-xs leading-6 text-slate-600">قراءة واحدة للإنفاق المحفوظ وتغطية الالتزامات، عند طلبك فقط. النتيجة لا تغيّر سياسة التفويض.</p>
                    <button type="button" data-testid="amasi-budget-check" aria-describedby="amasi-budget-description" className={`${buttonClass} mt-3`}
                        disabled={budgetLoading || loading || statusError || !Number.isSafeInteger(authority?.revision) || authority.revision < 0}
                        onClick={checkBudgetEvidence}>{budgetLoading ? "جارٍ فحص الأدلة…" : "فحص الأدلة المحفوظة"}</button>
                    {budgetLoading && <p role="status" className="mt-3 text-xs text-slate-600">جارٍ قراءة أدلة الميزانية…</p>}
                    {budgetError && <p data-testid="amasi-budget-error" role="alert" className="mt-3 rounded-lg bg-amber-50 p-3 text-sm text-amber-950">{budgetError}</p>}
                    {budgetEvidence && <BudgetEvidence evidence={budgetEvidence} />}
                </div>
            </Panel>
            <Panel title="تخصصات الفريق">
                {Array.isArray(status?.roles) && status.roles.length ? <><p className="mb-3 text-sm leading-7 text-slate-600">تخصصات لتوزيع المهام عند الحاجة. النشاط الفعلي يظهر في سجل المهام.</p><ul className="flex flex-wrap gap-2">{status.roles.map((role) => <li key={role} className="rounded-full border bg-slate-50 px-3 py-1 text-xs">{role}</li>)}</ul></> : <p className="text-sm text-slate-500">تخصصات الفريق غير متاحة حاليًا.</p>}
            </Panel>
        </div>

        <Panel id="amasi-default-plan" title="خطة المتابعة المقترحة">
            <p className="mb-3 text-sm leading-7 text-slate-600">جداول بتوقيت الرياض من وثيقة أماسي، للمراجعات البرمجية من البيانات المحفوظة. تجهيز الخطة يحفظها للمراجعة؛ اختيار الجداول واعتمادها خطوة مستقلة.</p>
            {planError ? <p data-testid="amasi-plan-error" role="alert" className="rounded-lg bg-amber-50 p-3 text-sm">تعذّرت قراءة خطة المتابعة. حدّث الحالة قبل تجهيزها أو اعتمادها.</p> : !plan ? <p className="text-sm text-slate-500">جارٍ قراءة خطة المتابعة…</p> : <>
                <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border bg-slate-50 p-4">
                    <div><p data-testid="amasi-plan-state" className="text-sm font-bold">{plan.prepared ? `خطة محفوظة للمراجعة — ${number(planEntries.filter((entry) => entry.state === "active").length)} من ${number(planEntries.length)} جداول معتمدة` : "الخطة لم تُجهّز بعد"}</p>
                        {plan.prepared && <p className="mt-1 text-xs text-slate-500">آخر مراجعة: {dateLabel(plan.updated_at)}. حالات الجداول أدناه تعكس الاعتماد المسجل.</p>}
                    </div>
                    <button type="button" data-testid="amasi-plan-prepare" className={buttonClass} disabled={!writable || busy.plan || loading}
                        onClick={preparePlan}>{busy.plan ? "جارٍ حفظ المراجعة…" : planGoalsChanged ? "تحديث مراجعة الأهداف" : plan.prepared ? "مراجعة الخطة المحفوظة" : "تجهيز خطة المتابعة"}</button>
                </div>
                {plan.prepared && <>
                    {planGoalsChanged && <p className="mt-3 rounded-lg bg-amber-50 p-3 text-sm text-amber-950">تغيّرت الأهداف المعتمدة منذ إعداد الخطة. حدّث مراجعة الأهداف قبل اعتماد أي جدول.</p>}
                    {!status?.team_worker_enabled && <p className="mt-3 rounded-lg bg-amber-50 p-3 text-sm text-amber-950">محرك المتابعة متوقف. يمكنك مراجعة الخطة؛ الاعتماد التشغيلي يتطلب إتاحته في الخادم.</p>}
                    <fieldset className="mt-4 space-y-3" disabled={!writable || busy.plan || loading || stopped}>
                        <legend className="mb-3 text-sm font-bold">اختر الجداول لاعتماد نسخها المعروضة</legend>
                        {planEntries.map((entry) => <div key={entry.schedule_id} className="rounded-xl border p-4 text-sm" data-testid={`amasi-plan-row-${entry.entry_id}`}>
                            <div className="flex flex-wrap items-start justify-between gap-3">
                                <label className="flex min-w-0 items-start gap-3"><input type="checkbox" className="mt-1 h-4 w-4 accent-indigo-700" data-testid={`amasi-plan-select-${entry.entry_id}`}
                                    checked={selectedSchedules[entry.schedule_id] === true} disabled={!Number.isInteger(entry.schedule_revision) || entry.state === "missing"}
                                    onChange={(event) => selectPlanSchedule(entry, event.target.checked)} />
                                    <span><strong>{entry.title}</strong><span className="mt-1 block text-xs text-slate-500">{clockLabel(entry.schedule)}</span></span>
                                </label>
                                <span className={`rounded-full px-3 py-1 text-xs font-bold ${entry.state === "active" ? "bg-emerald-50 text-emerald-900" : "bg-slate-100 text-slate-700"}`}>{SCHEDULE_STATES[entry.state] || "الجدول غير متاح"}</span>
                            </div>
                            <p className="mr-7 mt-2 text-xs leading-6 text-slate-600">{entry.kind === "saved_inventory_review" ? "النطاق الحالي: جاهزية نسخة المخزون وتاريخها. تفاصيل الكميات والتوريد متاحة من أداة المخزون." : entry.kind === "team_digest" ? "النطاق: حالات المهام المسجلة وقت التنفيذ." : `نطاق النتائج: ${entry.parameters?.period_mode === "yesterday" ? "اليوم السابق" : "اليوم"}.`}</p>
                            {entry.state === "active" && <button type="button" className="mr-7 mt-2 text-xs font-bold text-red-800 underline" data-testid={`amasi-plan-pause-${entry.entry_id}`}
                                disabled={busy[`schedule:${entry.schedule_id}`]} onClick={() => toggleSchedule({ ...entry, revision: entry.schedule_revision })}>إيقاف هذا الجدول</button>}
                        </div>)}
                    </fieldset>
                    <label className="mt-4 flex items-start gap-3 rounded-xl border border-indigo-100 bg-indigo-50 p-4 text-sm">
                        <input type="checkbox" data-testid="amasi-plan-events" className="mt-1 h-4 w-4 accent-indigo-700" checked={eventCatchUp}
                            disabled={!writable || busy.plan || stopped || !canSelectEvents || loading} onChange={(event) => setEventCatchUp(event.target.checked)} />
                        <span><strong>متابعة تغيّر المصادر المحلية أيضًا</strong><span className="mt-1 block text-xs leading-6 text-slate-600">اختيار إضافي لمراجعة مصدر الأرباح أو المخزون المختار عند تغيّره، بحد مراجعة واحدة لكل مصدر خلال 15 دقيقة. استخدم جداول الأرباح أو المخزون لتمكينه.</span></span>
                    </label>
                    <div className="mt-4 flex flex-wrap items-center gap-3"><button type="button" data-testid="amasi-plan-activate" className={buttonClass}
                        disabled={!writable || busy.plan || stopped || loading || !status?.team_worker_enabled || !selectedPlanCount || planGoalsChanged}
                        onClick={activatePlan}>{busy.plan ? "جارٍ الاعتماد…" : `اعتماد الجداول المختارة (${number(selectedPlanCount)})`}</button>
                        {plan.paid_model_calls === false && <p className="text-xs text-slate-600">استدعاءات النماذج المدفوعة غير مفعّلة لهذه الخطة. تفويض الحملات مستقل عنها.</p>}
                    </div>
                    {plan.event_catch_up_enabled === true && <p className="mt-3 text-xs text-emerald-900">متابعة تغيّر المصادر المحلية معتمدة للجداول المختارة في آخر اعتماد.</p>}
                    {Array.isArray(plan.owner_review_items) && plan.owner_review_items.length > 0 && <div className="mt-6 border-t pt-4">
                        <h3 className="font-bold">أعمال تحتاج قرارًا وخطة مستقلة</h3><p className="mt-2 text-xs leading-6 text-slate-600">هذه البنود محفوظة للمراجعة، ولن تُدرج تلقائيًا في طابور التشغيل.</p>
                        <ul data-testid="amasi-plan-owner-reviews" className="mt-3 grid gap-3 md:grid-cols-2">{plan.owner_review_items.map((item) => <li key={item.entry_id} className="rounded-xl border bg-amber-50/50 p-3 text-sm">
                            <strong>{item.title}</strong><span className="mr-2 text-xs text-slate-500">{item.requested_time} — الرياض</span>
                            <p className="mt-1 text-xs leading-6 text-slate-600">{REVIEW_REASONS[item.reason] || "تحتاج مراجعة المالك قبل تحديد أي تشغيل."}</p>
                        </li>)}</ul>
                    </div>}
                </>}
            </>}
        </Panel>

        <Panel id="amasi-tasks" title="المهام والجداول الإضافية">
            {teamError ? <p data-testid="amasi-team-error" role="alert" className="rounded-lg bg-amber-50 p-3 text-sm">تعذّرت قراءة المهام والجداول. أعد تحديث الحالة للحصول على آخر وضع مسجل.</p> : !team ? <p className="text-sm text-slate-500">جارٍ قراءة سجل الفريق…</p> : <div className="grid gap-6 lg:grid-cols-2">
                <div><h3 className="mb-3 font-bold">المهام المسجلة</h3>{tasks.length ? <ul className="space-y-3">{tasks.map((task) => <li key={task.task_id} className="rounded-xl border p-4 text-sm">
                    <div className="flex flex-wrap justify-between gap-2"><strong>{TASK_KINDS[task.kind] || "مهمة متابعة محفوظة"}</strong><span>{TASK_STATES[task.status] || "حالة غير محسومة"}</span></div>
                    {task.next_attempt_at && task.status === "retry_wait" && <p className="mt-2 text-xs text-slate-500">المحاولة التالية: {dateLabel(task.next_attempt_at)}</p>}
                    {task.result?.complete === false && <p className="mt-2 text-xs text-amber-800">المراجعة محفوظة مع بيانات تحتاج استكمالًا.</p>}
                </li>)}</ul> : <p className="text-sm text-slate-500">لا توجد مهام مسجلة في هذه القراءة.</p>}</div>
                <div><h3 className="mb-3 font-bold">الجداول الإضافية</h3>{extraSchedules.length ? <ul className="space-y-3">{extraSchedules.map((schedule) => <li key={schedule.schedule_id} className="rounded-xl border p-4 text-sm">
                    <div className="flex flex-wrap justify-between gap-2"><strong>{schedule.name}</strong><span>{SCHEDULE_STATES[schedule.state] || "حالة غير محسومة"}</span></div>
                    <p className="mt-2 text-xs text-slate-500">{clockLabel(schedule.schedule)}</p>
                    <button type="button" data-testid={`amasi-schedule-${schedule.schedule_id}`} className={`${buttonClass} mt-3`} disabled={!writable || stopped || busy[`schedule:${schedule.schedule_id}`]}
                        onClick={() => toggleSchedule(schedule)}>{schedule.state === "active" ? "إيقاف الجدول" : "اعتماد الجدول"}</button>
                </li>)}</ul> : <p className="text-sm text-slate-500">لا توجد جداول مسجلة. يمكن للفريق اقتراح جدول من أدوات ChatGPT ليظهر هنا للاعتماد.</p>}</div>
            </div>}
        </Panel>

        <Panel title="تعليمات المالك والذاكرة المشتركة">
            <p className="mb-4 text-sm leading-7 text-slate-600">تُحفظ تعليماتك بمصدر معتمد وتاريخها، منفصلة عن حقائق الأنظمة ومقترحات الوكلاء. الصلاحيات التنفيذية تُدار من سياسة التفويض.</p>
            <form onSubmit={saveInstruction} className="space-y-3">
                <label className="block space-y-2 text-sm font-bold"><span>عنوان التعليمات</span><input name="instruction_title" maxLength={200} required className={inputClass} value={instruction.title} disabled={!writable || busy.instruction}
                    onChange={(event) => setInstruction((previous) => ({ ...previous, title: event.target.value }))} /></label>
                <label className="block space-y-2 text-sm font-bold"><span>التعليمات المعتمدة</span><textarea name="instruction_body" rows={3} maxLength={6000} required className={inputClass} value={instruction.body} disabled={!writable || busy.instruction}
                    onChange={(event) => setInstruction((previous) => ({ ...previous, body: event.target.value }))} /></label>
                <button type="submit" data-testid="amasi-instruction-save" className={buttonClass} disabled={!writable || busy.instruction}>{busy.instruction ? "جارٍ الحفظ…" : "حفظ تعليمات المالك"}</button>
            </form>
        </Panel>

        <Panel title="الحسابات المتصلة">
            {status?.accounts_complete === false && <p className="mb-3 rounded-lg bg-amber-50 p-3 text-sm text-amber-950">قائمة الحسابات جزئية؛ راجع إدارة المنصات لاستكمال التغطية قبل اتخاذ قرار إنفاق.</p>}
            {Array.isArray(status?.accounts) && status.accounts.length ? <div className="overflow-x-auto"><table className="w-full text-right text-sm"><thead><tr className="border-b text-slate-500"><th className="p-3">المنصة</th><th className="p-3">العملة</th><th className="p-3">توقيت الحساب</th><th className="p-3">الربط المحفوظ</th></tr></thead><tbody>{status.accounts.map((account, index) => <tr key={`${account.provider}:${account.ad_account_id || index}`} className="border-b last:border-0">
                <td className="p-3 font-bold">{PROVIDERS[account.provider] || "منصة متصلة"}</td><td className="p-3" dir="ltr">{account.currency || "غير متاحة"}</td><td className="p-3" dir="ltr">{account.timezone || "غير متاح"}</td><td className="p-3">{account.connection_status === "connected" ? "متصل — يحتاج تحقق حداثة البيانات" : "تحتاج مراجعة الربط"}</td>
            </tr>)}</tbody></table></div> : <p className="text-sm text-slate-500">بيانات الحسابات غير متاحة في هذه القراءة.</p>}
            <Link to="/ads-manager" className={`${linkClass} mt-4 inline-block text-sm`}>فتح إدارة المنصات</Link>
        </Panel>

        <Panel title="أدوات الفريق في ChatGPT">
            <p className="mb-3 text-sm leading-7 text-slate-600">ابدأ بملخص الإدارة، ثم انتقل إلى أداة الربحية أو المخزون أو الذاكرة المناسبة. التوفر أدناه يعكس إعدادات هذا الإصدار.</p>
            {financialTools.length || teamTools.length ? <details><summary className="cursor-pointer text-sm font-bold text-indigo-700">عرض الأدوات المتاحة ({number(financialTools.length + teamTools.length)})</summary><ul className="mt-4 grid gap-3 md:grid-cols-2">{[...financialTools, ...teamTools].map((tool) => <li key={tool} className="rounded-lg border p-3"><p className="text-sm font-bold">{TOOL_LABELS[tool] || "أداة فريق متاحة"}</p><code dir="ltr" className="mt-1 block break-all text-xs text-slate-500">{tool}</code></li>)}</ul></details> : <p className="text-sm text-slate-500">أدوات الفريق غير مفعّلة أو لم تُقرأ حالتها بعد.</p>}
        </Panel>
    </div>;
}
