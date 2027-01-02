import { useEffect, useMemo, useRef, useState } from "react";
import {
    ArrowClockwise, ArrowDown, ArrowUp, Bell, ChartLineUp, CheckCircle,
    ClockCounterClockwise, DownloadSimple, Flag, GlobeHemisphereWest,
    LinkSimple, MagnifyingGlass, Pause, Play, Plus, ShieldCheck, Star,
    Storefront, WarningCircle, X,
} from "@phosphor-icons/react";
import { CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { useAuth } from "../context/AuthContext";
import ObservatoryWorkerLink from "../components/ObservatoryWorkerLink";
import * as service from "../services/competitorObservatory";
import "./CompetitorObservatory.css";

const FILTERS = [
    ["all", "كل المنتجات"], ["strong_risers", "الصاعدة بقوة"], ["consistent", "المستمرة في الصعود"], ["steady", "المستقرة"],
    ["falling", "المتراجعة"], ["top100", "أول 100"], ["new", "أول ظهور"],
    ["returning", "العائدة"], ["price_changed", "تغير السعر"], ["availability_changed", "تغير التوفر"],
    ["favorites", "المفضلة"], ["candidates", "المرشحة"],
];
const STATUS = { queued: "في الانتظار", running: "قيد التنفيذ", complete: "مكتملة", succeeded: "مكتملة", quarantined: "معزولة للمراجعة", failed: "فشلت", skipped: "تم تجاوزها", skipped_paused: "تم تجاوزها لإيقاف القائمة", superseded: "استُبدل تعريف القائمة", lease_lost: "أُعيدت جدولة الجولة" };
const ALERT_TITLES = { collection_failure: "تعذّر اكتمال جولة الرصد", strong_risers: "منتجات صاعدة بقوة", new_observations: "أول ظهور في المرصد", returned_products: "منتجات عادت للقائمة", price_changes: "تغيرات في السعر", availability_changes: "تغيرات في التوفر" };
const RUN_ERRORS = {
    remote_provider_rate_limited: "المزود حدّ الطلبات مؤقتًا (429)",
    remote_capture_incomplete: "لم يثبت اكتمال الالتقاط",
    remote_evidence_missing: "دليل الالتقاط غير متوفر",
    collection_timeout: "انتهت مهلة الالتقاط",
};
const runErrorText = (run, sources) => {
    const reason = Object.hasOwn(RUN_ERRORS, run.error_code) ? RUN_ERRORS[run.error_code] : "تعذّر اكتمال الجولة";
    const previous = sources.find((source) => source.id === run.source_id)?.last_success_at;
    return `${reason}. ${previous ? "آخر لقطة ناجحة محفوظة" : "لم تُحفظ لقطة مؤهلة لهذه الجولة"}.`;
};
const MISSING_REASONS = { yesterday_slot_missing: "لقطة نفس فترة أمس مفقودة", current_capture_has_no_scheduled_slot: "اللقطة الحالية يدوية ولا تمثل فترة مجدولة", no_current_snapshot: "لا توجد لقطة حالية مؤهلة", no_previous_snapshot: "لا توجد لقطة سابقة مؤهلة", custom_baseline_missing: "لا توجد لقطة أساس في الفترة المحددة" };
const ARCHIVE_ISSUES = { unsupported_archive_schema: "صيغة الأرشيف غير مدعومة", invalid_archive_snapshot_count: "عدد اللقطات غير صالح", invalid_or_oversized_archive: "حجم الأرشيف أو تنسيقه غير صالح", invalid_snapshot: "لقطة غير صالحة", source_not_in_account: "القائمة غير موجودة في حسابك", archive_sort_mismatch: "فرز الأرشيف لا يطابق القائمة", archive_source_definition_mismatch: "تعريف قائمة الأرشيف لا يطابق القائمة الحالية", archive_unqualified_snapshot: "لقطة غير كاملة أو فرز غير مثبت", archive_missing_exhaustion_proof: "دليل الوصول إلى نهاية القائمة مفقود", archive_invalid_timestamp: "توقيت اللقطة غير صالح", archive_product_limit: "تجاوز الأرشيف حد المنتجات", missing_stable_identity: "هوية منتج ثابتة مفقودة", duplicate_product_identity: "يوجد تكرار في هوية المنتجات", invalid_product_rank: "ترتيب منتج غير صالح", noncontiguous_product_ranks: "توجد فجوات في ترتيب المنتجات" };
const TABS = [["products", "نظرة على المنتجات"], ["sources", "المتاجر والقوائم"], ["runs", "سجل الرصد"], ["alerts", "التنبيهات"], ["archive", "الأرشيف"]];
const number = (value) => value == null ? "غير معروف" : Number(value).toLocaleString("ar-SA");
const signed = (value) => value == null ? "—" : `${value > 0 ? "+" : ""}${Number(value).toLocaleString("en-US")}`;
const dateTime = (value) => {
    if (!value || Number.isNaN(new Date(value).getTime())) return "لم تسجل بعد";
    return new Intl.DateTimeFormat("ar-SA", { dateStyle: "medium", timeStyle: "short", timeZone: "Asia/Riyadh" }).format(new Date(value));
};
const money = (value, currency) => value == null ? "السعر غير معروف" : `${number(value)} ${currency || ""}`;
const availabilityText = (value) => value === true || ["available", "in_stock"].includes(value) ? "متوفر" : value === false || ["unavailable", "out_of_stock"].includes(value) ? "غير متوفر" : "غير معروف";
const sourcePayload = (source) => ({ url: source.url, profile_id: source.profile_id });
const productKey = (product) => `${product.source_id}:${product.product_id}`;

function Thumbnail({ src, title }) {
    const safe = service.publicLink(src);
    const [failed, setFailed] = useState(false);
    useEffect(() => setFailed(false), [src]);
    return safe && !failed ? <img src={safe} alt={title || "صورة المنتج"} loading="lazy" referrerPolicy="no-referrer" onError={() => setFailed(true)} />
        : <div className="co-image-placeholder" role="img" aria-label="صورة غير متوفرة"><Storefront size={30} /></div>;
}

function ExternalLink({ href, children, ...props }) {
    const safe = service.publicLink(href);
    return safe ? <a href={safe} target="_blank" rel="noopener noreferrer" {...props}>{children}</a> : <span {...props}>{children}</span>;
}

function ProductCard({ product, canManage, busy, onFlag, onHistory }) {
    const rising = product.delta_rank > 0;
    const falling = product.delta_rank < 0;
    return <article className="co-product" data-testid="observatory-product">
        <div className="co-product-visual">
            <ExternalLink href={product.url} aria-label={`فتح ${product.title} في المتجر`}><Thumbnail src={product.image_url} title={product.title} /></ExternalLink>
            <span className="co-rank">#{number(product.rank)}</span>
            {product.status === "new" && <span className="co-new">أول ظهور</span>}
            {product.status === "returning" && <span className="co-new">عاد للقائمة</span>}
            {canManage && <div className="co-product-flags">
                <button aria-label={`تفضيل ${product.title}`} aria-pressed={!!product.favorite} className={product.favorite ? "active" : ""} disabled={busy} onClick={() => onFlag(product, "favorite")}><Star weight={product.favorite ? "fill" : "regular"} size={18} /></button>
                <button aria-label={`ترشيح ${product.title}`} aria-pressed={!!product.candidate} className={product.candidate ? "active" : ""} disabled={busy} onClick={() => onFlag(product, "candidate")}><Flag weight={product.candidate ? "fill" : "regular"} size={18} /></button>
            </div>}
        </div>
        <div className="co-product-body">
            <div className="co-eyebrow">{product.store_name || "متجر"} <span>·</span> {product.scope || "قائمة مرصودة"}</div>
            <h3><ExternalLink href={product.url}>{product.title}</ExternalLink></h3>
            <div className="co-price">{money(product.price, product.currency)}<span>{product.price_delta == null ? "" : `تغير ${signed(product.price_delta)}`}</span></div>
            <div className={`co-movement ${rising ? "up" : falling ? "down" : "neutral"}`}>
                {rising ? <ArrowUp size={18} /> : falling ? <ArrowDown size={18} /> : <ChartLineUp size={18} />}
                <strong dir="ltr">{product.delta_rank == null ? "—" : `${signed(product.delta_rank)}`}</strong>
                <span>{product.delta_rank == null ? "لقطة أساس / لا توجد مقارنة" : "مركز"}</span>
                <small>السابق {product.previous_rank == null ? "—" : `#${number(product.previous_rank)}`}</small>
            </div>
            <dl className="co-product-details">
                <div><dt>التقييم</dt><dd>{product.rating == null ? "غير معروف" : <><Star size={12} weight="fill" /> {number(product.rating)}</>}<small> ({number(product.rating_count)})</small></dd></div>
                <div><dt>التوفر</dt><dd>{availabilityText(product.availability)}</dd></div>
                {(product.rating_delta != null || product.rating_count_delta != null) && <div><dt>تغير التقييم / العدد</dt><dd dir="ltr">{signed(product.rating_delta)} / {signed(product.rating_count_delta)}</dd></div>}
                {product.first_seen_at && <div><dt>أول رصد</dt><dd>{dateTime(product.first_seen_at)}</dd></div>}
            </dl>
            <button className="co-history-button" onClick={() => onHistory(product)}><ClockCounterClockwise size={16} /> السجل التاريخي</button>
        </div>
    </article>;
}

function HistoryPanel({ product, onClose }) {
    const [points, setPoints] = useState(null);
    const [series, setSeries] = useState([]);
    const [definitionKey, setDefinitionKey] = useState("");
    const [error, setError] = useState("");
    useEffect(() => {
        const controller = new AbortController();
        service.getProductHistory(product.source_id, product.product_id, controller.signal)
            .then((result) => {
                if (controller.signal.aborted) return;
                setPoints(result.points || []); setSeries(result.series || []);
                setDefinitionKey(product.definition_key || result.definition_key || "");
            })
            .catch((failure) => { if (!controller.signal.aborted) setError(service.observatoryError(failure)); });
        return () => controller.abort();
    }, [product.source_id, product.product_id, product.definition_key]);
    const visiblePoints = points?.filter((point) => definitionKey ? point.definition_key === definitionKey : point.current_series !== false);
    return <section className="co-history-panel co-panel" aria-label={`السجل التاريخي: ${product.title}`}>
        <div className="co-panel-heading"><div><span className="co-eyebrow">تاريخ المنتج في القائمة نفسها</span><h2>{product.title}</h2></div><button className="co-icon-button" onClick={onClose} aria-label="إغلاق السجل"><X size={20} /></button></div>
        {series.length > 1 && <label className="co-history-series">تعريف القائمة<select value={definitionKey} onChange={(event) => setDefinitionKey(event.target.value)}>{series.map((item, index) => <option key={item.definition_key} value={item.definition_key}>{item.scope || `القائمة ${number(index + 1)}`} · {item.current_series ? "التعريف الحالي" : `تعريف سابق حتى ${dateTime(item.last_at)}`}</option>)}</select><small>لكل تعريف سلسلة مستقلة؛ لا نربط الحركة عبر تغيير الرابط أو النطاق.</small></label>}
        {error ? <p role="alert" className="co-error">{error}</p> : !points ? <p role="status">جارٍ تحميل السجل…</p> : !visiblePoints.length ? <p>لا توجد نقاط تاريخية لهذا المنتج في تعريف القائمة المختار.</p> : <>
            <div className="co-chart" role="img" aria-label="رسم تاريخ الرتبة، الرتبة الأصغر أفضل">
                <ResponsiveContainer width="100%" height={220}><LineChart data={visiblePoints} margin={{ left: 0, right: 16, top: 15, bottom: 4 }}>
                    <CartesianGrid strokeDasharray="4 4" vertical={false} stroke="#e7ebe7" />
                    <XAxis dataKey="captured_at" tickFormatter={(value) => new Intl.DateTimeFormat("ar-SA", { day: "numeric", month: "short", timeZone: "Asia/Riyadh" }).format(new Date(value))} minTickGap={35} />
                    <YAxis reversed allowDecimals={false} width={42} />
                    <Tooltip labelFormatter={dateTime} /><Line type="monotone" name="الرتبة" dataKey="rank" stroke="#16624d" strokeWidth={2.5} dot={{ r: 3 }} connectNulls={false} />
                </LineChart></ResponsiveContainer>
            </div>
            <div className="co-table-wrap"><table><caption>نقاط الرصد بتوقيت الرياض</caption><thead><tr><th>الوقت</th><th>الرتبة</th><th>السعر</th><th>التقييم</th><th>عدد التقييمات</th><th>التوفر</th></tr></thead><tbody>{visiblePoints.map((point, index) => <tr key={`${point.captured_at}:${index}`}><td>{dateTime(point.captured_at)}</td><td>{point.present === false ? "غائب عن القائمة" : number(point.rank)}</td><td>{money(point.price, point.currency || product.currency)}</td><td>{number(point.rating)}</td><td>{number(point.rating_count)}</td><td>{availabilityText(point.availability)}</td></tr>)}</tbody></table></div>
        </>}
    </section>;
}

export default function CompetitorObservatory() {
    const { user } = useAuth();
    const access = service.observatoryAccess(user);
    return access.read ? <ObservatoryWorkspace key={user?.id || "session"} canManage={access.manage} showOwnerLink={service.observatoryOwnerLinkAccess(user)} />
        : <section dir="rtl" className="co-workspace co-denied"><ShieldCheck size={40} /><h1>لا تملك صلاحية فتح مرصد المنافسين</h1><p>اطلب من مدير ميزان منحك صلاحية قراءة المرصد.</p></section>;
}

export function ObservatoryWorkspace({ canManage = false, showOwnerLink = false }) {
    const [tab, setTab] = useState("products");
    const [sources, setSources] = useState([]);
    const [schedule, setSchedule] = useState(null);
    const [report, setReport] = useState(null);
    const [runs, setRuns] = useState([]);
    const [alerts, setAlerts] = useState([]);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState("");
    const [notice, setNotice] = useState("");
    const [revision, setRevision] = useState(0);
    const [sourceId, setSourceId] = useState("");
    const [store, setStore] = useState("");
    const [comparison, setComparison] = useState("previous");
    const [baselineInput, setBaselineInput] = useState("");
    const [currentInput, setCurrentInput] = useState("");
    const [filter, setFilter] = useState("all");
    const [offset, setOffset] = useState(0);
    const [showAdd, setShowAdd] = useState(false);
    const [url, setUrl] = useState("");
    const [preview, setPreview] = useState(null);
    const [suggestions, setSuggestions] = useState(new Set());
    const [savedPreviewUrls, setSavedPreviewUrls] = useState(new Set());
    const [editId, setEditId] = useState(null);
    const [history, setHistory] = useState(null);
    const [busy, setBusy] = useState("");
    const [archiveText, setArchiveText] = useState("");
    const [archive, setArchive] = useState(null);
    const [confirmImport, setConfirmImport] = useState(false);
    const actionLock = useRef(false);
    const previewController = useRef(null);
    const previewSequence = useRef(0);
    const mounted = useRef(true);
    const values = useMemo(() => ({ source_id: sourceId, store, comparison,
        baseline_at: comparison === "custom" ? service.riyadhInputTime(baselineInput) : "",
        current_at: comparison === "custom" ? service.riyadhInputTime(currentInput) : "",
        filter, offset, limit: 24 }), [sourceId, store, comparison, baselineInput, currentInput, filter, offset]);
    const customReady = comparison !== "custom" || (values.baseline_at && values.current_at && values.baseline_at < values.current_at);
    useEffect(() => { mounted.current = true; return () => { mounted.current = false; previewController.current?.abort(); }; }, []);

    useEffect(() => {
        const controller = new AbortController();
        setLoading(true); setError(""); setReport(null); setHistory(null);
        const load = async () => {
            try {
                const [sourceResult, reportResult, runResult, alertResult] = await Promise.all([
                    service.getSources(controller.signal),
                    customReady ? service.getReport(values, controller.signal) : Promise.resolve(null),
                    service.getRuns(sourceId, controller.signal), service.getAlerts(controller.signal),
                ]);
                if (controller.signal.aborted) return;
                setSources(sourceResult.sources || []); setSchedule(sourceResult.schedule || null);
                setReport(reportResult); setRuns(runResult.runs || []); setAlerts(alertResult.alerts || []);
            } catch (failure) { if (!controller.signal.aborted) setError(service.observatoryError(failure, "تعذّر تحميل المرصد. أعد المحاولة للاطلاع على أحدث رصد.")); }
            finally { if (!controller.signal.aborted) setLoading(false); }
        };
        load();
        return () => controller.abort();
    }, [values, sourceId, revision, customReady]);

    useEffect(() => {
        if (!runs.some((run) => ["queued", "running"].includes(run.status))) return undefined;
        const timer = setTimeout(() => setRevision((value) => value + 1), 6000);
        return () => clearTimeout(timer);
    }, [runs]);

    const act = async (key, task, message, refresh = true) => {
        if (actionLock.current) return;
        actionLock.current = true; setBusy(key); setError(""); setNotice("");
        try {
            const result = await task();
            if (!mounted.current) return;
            if (message !== null) setNotice(message || "تم حفظ التغيير.");
            if (refresh) setRevision((value) => value + 1);
            return result;
        } catch (failure) { if (mounted.current) setError(service.observatoryError(failure)); }
        finally { actionLock.current = false; if (mounted.current) setBusy(""); }
    };
    const resetPreview = (value) => {
        setUrl(value); setPreview(null); setSuggestions(new Set()); setSavedPreviewUrls(new Set());
        previewSequence.current += 1; previewController.current?.abort();
        if (busy === "preview") setBusy("");
    };
    const doPreview = async (event) => {
        event.preventDefault();
        if (!service.publicLink(url)) { setError("أدخل رابط HTTPS عامًّا وصحيحًا للقائمة."); return; }
        const sequence = ++previewSequence.current;
        previewController.current?.abort();
        const controller = new AbortController(); previewController.current = controller;
        setBusy("preview"); setError(""); setPreview(null);
        try {
            const result = await service.previewSource(url, controller.signal);
            if (sequence === previewSequence.current && !controller.signal.aborted) { setPreview(result); setSuggestions(new Set()); setSavedPreviewUrls(new Set()); }
        } catch (failure) { if (!controller.signal.aborted) setError(service.observatoryError(failure, "تعذّر التحقق من القائمة. راجع الرابط وأعد المعاينة.")); }
        finally { if (sequence === previewSequence.current && mounted.current) setBusy(""); }
    };
    const doSave = async () => {
        const selected = [preview, ...(preview.suggested_sources || []).filter((item) => suggestions.has(item.url))]
            .filter((item) => !savedPreviewUrls.has(item.url));
        const batch = !editId && (suggestions.size > 0 || savedPreviewUrls.size > 0);
        if (!selected.length) return;
        const result = await act("save", async () => {
            if (editId) return service.updateSource(editId, sourcePayload(preview));
            if (batch) return service.saveSourceBatch(selected.map(sourcePayload));
            return service.saveSource(sourcePayload(preview));
        }, null, false);
        if (!result) return;
        if (batch && result.errors?.length) {
            const failedIndices = new Set(result.errors.map((failure) => failure.index));
            const savedCount = (result.sources || []).length;
            setSavedPreviewUrls((current) => new Set([...current, ...selected.filter((item, index) => !failedIndices.has(index)).map((item) => item.url)]));
            setSuggestions(new Set(selected.filter((item, index) => item.url !== preview.url && failedIndices.has(index)).map((item) => item.url)));
            if (savedCount) {
                setNotice(`حُفظت ${number(savedCount)} قائمة، وتعذّر حفظ ${number(result.errors.length)} قائمة. احتُفظ بالقوائم المتبقية لإعادة المحاولة.`);
                setRevision((value) => value + 1);
            } else {
                setError("لم تُحفظ أي قائمة. احتُفظ بالقوائم المختارة؛ راجعها وأعد المحاولة.");
            }
            return;
        }
        setNotice("حُفظت القائمة. ستبدأ المقارنات بعد اكتمال أول جولتين.");
        setRevision((value) => value + 1);
        setShowAdd(false); setPreview(null); setUrl(""); setEditId(null); setSavedPreviewUrls(new Set());
    };
    const doArchivePreview = () => act("archive-preview", async () => {
        let parsed;
        try { parsed = JSON.parse(archiveText); } catch { setArchive({ compatible: false, errors: ["تعذّر قراءة JSON. تحقق من تنسيق الملف."] }); return {}; }
        const result = await service.previewArchive(parsed); setArchive(result); setConfirmImport(false); return result;
    }, "اكتملت معاينة توافق الأرشيف.", false);

    const products = report?.products || [];
    const stores = [...new Set(sources.map((source) => source.store_name).filter(Boolean))];
    const unread = alerts.filter((alert) => !alert.acknowledged_at && !alert.acknowledged).length;
    const summary = report?.summary || {};
    const compared = report?.comparison || {};
    const schedules = schedule?.times || schedule?.slots || [];
    return <div className="co-workspace" dir="rtl" data-testid="competitor-observatory">
        <header className="co-header">
            <div><span className="co-eyebrow co-brand">AMASI / ذكاء السوق</span><h1><span className="co-header-icon"><GlobeHemisphereWest size={28} weight="duotone" /></span> مرصد المنافسين</h1><p>من ترتيب اليوم إلى قرارات أفضل للغد.</p></div>
            <div className="co-header-actions"><button className="co-button co-secondary" disabled={loading} onClick={() => setRevision((value) => value + 1)} aria-label="تحديث التقرير"><ArrowClockwise size={18} /> تحديث</button>{canManage && <button className="co-button co-primary" onClick={() => { setShowAdd(!showAdd); setEditId(null); resetPreview(""); }}><Plus size={18} /> إضافة متجر بالرابط</button>}</div>
        </header>
        <div className="co-schedule"><span className="co-status-dot" /><strong>{schedule?.enabled ? "الرصد المجدول مفعّل" : "الرصد المجدول غير مفعّل"}</strong><span>{schedules.length ? schedules.map((slot) => typeof slot === "string" ? slot : slot.time).join(" · ") : "لم يضبط جدول الرصد بعد"}</span><span className="co-schedule-zone">بتوقيت الرياض</span></div>
        {error && <div role="alert" className="co-error"><WarningCircle size={18} /><span>{error}</span><button onClick={() => setError("")} aria-label="إغلاق رسالة الخطأ"><X size={16} /></button></div>}
        {notice && <div role="status" className="co-notice"><CheckCircle size={18} />{notice}</div>}
        {showOwnerLink && <ObservatoryWorkerLink onChanged={() => setRevision((value) => value + 1)} />}

        {showAdd && canManage && <section className="co-panel co-source-form" aria-label={editId ? "تعديل القائمة" : "إضافة قائمة جديدة"}>
            <div className="co-panel-heading"><div><h2>{editId ? "تعديل القائمة المرصودة" : "ابدأ برابط واحد"}</h2><p>سنراجع المتجر ونطاق القائمة وفرز الأكثر مبيعًا قبل الحفظ.</p></div><button className="co-icon-button" onClick={() => { setShowAdd(false); resetPreview(""); }} aria-label="إغلاق إضافة المتجر"><X size={20} /></button></div>
            <form onSubmit={doPreview} className="co-url-form"><label htmlFor="co-source-url">رابط المتجر أو القائمة</label><div><LinkSimple size={20} /><input id="co-source-url" type="url" dir="ltr" value={url} onChange={(event) => resetPreview(event.target.value)} placeholder="https://…" required autoComplete="off" /><button className="co-button co-primary" disabled={busy === "preview" || !url}>{busy === "preview" ? "جارٍ التحقق…" : "معاينة الرابط"}</button></div></form>
            {preview && <div className="co-source-preview" data-testid="source-preview">
                <div className="co-preview-meta"><h3><Storefront size={20} />{preview.store_name || "مصدر غير معروف"}</h3><p>{preview.scope || "نطاق القائمة غير معروف"}</p><span className={`co-badge ${preview.supported && preview.sort_verified ? "success" : "warning"}`}>{!preview.supported ? "هذا المصدر غير مدعوم" : preview.sort_verified ? "تم إثبات تطبيق الأكثر مبيعًا" : "لم يثبت فرز الأكثر مبيعًا"}</span><p className="co-muted">ترتيب كل قائمة مستقل. تحفظ معلمات الفرز وتحذف معلمات التتبع فقط.</p></div>
                {!!preview.sample?.length && <div className="co-preview-sample">{preview.sample.slice(0, 5).map((product, index) => <div key={product.product_id || index}><Thumbnail src={product.image_url} title={product.title} /><span>{product.title}</span></div>)}</div>}
                {savedPreviewUrls.has(preview.url) && <p className="co-positive">حُفظت القائمة الأساسية؛ بقيت الأقسام المحددة أدناه.</p>}
                {!!preview.suggested_sources?.length && <fieldset className="co-suggestions"><legend>أقسام مكتشفة — أضف ما يناسبك دفعة واحدة</legend>{preview.suggested_sources.map((source) => <label key={source.url}><input type="checkbox" checked={suggestions.has(source.url)} disabled={savedPreviewUrls.has(source.url)} onChange={(event) => setSuggestions((current) => { const next = new Set(current); if (event.target.checked) next.add(source.url); else next.delete(source.url); return next; })} />{source.scope || source.store_name || source.url}{savedPreviewUrls.has(source.url) && " — حُفظت"}</label>)}</fieldset>}
                <button className="co-button co-primary" disabled={!!busy || !preview.supported || !preview.sort_verified || (savedPreviewUrls.has(preview.url) && !suggestions.size)} onClick={doSave}><CheckCircle size={18} />{editId ? "حفظ التعديل" : savedPreviewUrls.size ? "إعادة محاولة القوائم المتبقية" : `حفظ ${suggestions.size ? `القوائم (${suggestions.size + 1})` : "القائمة"}`}</button>
            </div>}
        </section>}

        <div className="co-metrics" aria-label="ملخص المرصد">
            <div><span>القوائم المرصودة</span><strong>{number(sources.length)}</strong><small>{number(sources.filter((source) => source.enabled).length)} مفعّلة</small><Storefront size={22} /></div>
            <div><span>المنتجات في التقرير</span><strong>{report ? number(report.total ?? summary.total ?? products.length) : "—"}</strong><small>ضمن القوائم المختارة</small><MagnifyingGlass size={22} /></div>
            <div className="co-metric-growth"><span>الصاعدة في الترتيب</span><strong>{report ? number(summary.rising ?? summary.strong_risers) : "—"}</strong><small>حركة ترتيب، وليست عدد مبيعات</small><ChartLineUp size={22} /></div>
            <div><span>تنبيهات تحتاج متابعة</span><strong>{number(unread)}</strong><small>تنبيهات داخل المرصد</small><Bell size={22} /></div>
        </div>
        <nav className="co-tabs" aria-label="أقسام المرصد">{TABS.map(([id, label]) => <button key={id} className={tab === id ? "selected" : ""} aria-current={tab === id ? "page" : undefined} onClick={() => setTab(id)}>{label}{id === "alerts" && unread > 0 && <span>{number(unread)}</span>}</button>)}</nav>

        {tab === "products" && <>
            <section className="co-panel co-filters" aria-label="تصفية ومقارنة المنتجات">
                <label>المتجر<select value={store} onChange={(event) => { setStore(event.target.value); setSourceId(""); setOffset(0); }}><option value="">كل المتاجر</option>{stores.map((name) => <option key={name}>{name}</option>)}</select></label>
                <label>القائمة / القسم<select value={sourceId} onChange={(event) => { setSourceId(event.target.value); setOffset(0); }}><option value="">كل القوائم</option>{sources.filter((source) => !store || source.store_name === store).map((source) => <option key={source.id} value={source.id}>{source.store_name} · {source.scope}</option>)}</select></label>
                <label>المقارنة<select value={comparison} onChange={(event) => { setComparison(event.target.value); setOffset(0); }}><option value="previous">آخر لقطة كاملة سابقة</option><option value="yesterday_slot">نفس فترة أمس</option><option value="custom">تواريخ محددة</option></select></label>
                <div className="co-export-actions"><button className="co-button co-secondary" disabled={!!busy || !report} onClick={() => act("xlsx", () => service.downloadReport("xlsx", values), "تم تنزيل تقرير Excel.", false)}><DownloadSimple size={16} /> Excel</button><button className="co-button co-secondary" disabled={!!busy || !report} onClick={() => act("pdf", () => service.downloadReport("pdf", values), "تم تنزيل تقرير PDF.", false)}><DownloadSimple size={16} /> PDF</button></div>
                {comparison === "custom" && <div className="co-date-fields"><label>لقطة الأساس بتوقيت الرياض<input type="datetime-local" value={baselineInput} onChange={(event) => { setBaselineInput(event.target.value); setOffset(0); }} /></label><label>اللقطة الحالية بتوقيت الرياض<input type="datetime-local" value={currentInput} onChange={(event) => { setCurrentInput(event.target.value); setOffset(0); }} /></label>{!customReady && <p>حدد وقتين صحيحين، على أن تكون لقطة الأساس أقدم من اللقطة الحالية.</p>}</div>}
                <div className="co-filter-chips" aria-label="حركة المنتجات">{FILTERS.map(([id, label]) => <button key={id} className={filter === id ? "selected" : ""} aria-pressed={filter === id} onClick={() => { setFilter(id); setOffset(0); }}>{label}</button>)}</div>
            </section>
            <div className="co-report-heading"><div><h2>المنتجات تحت المجهر <span>{report ? number(report.total ?? products.length) : "—"}</span></h2><p>{comparison === "yesterday_slot" ? "المقارنة مع نفس فترة أمس، دون تعويض الفترة المفقودة." : comparison === "custom" ? "المقارنة ضمن التواريخ المحددة لنفس القائمة والفرز." : "كل قائمة تقارن بآخر لقطة كاملة سابقة من الفرز نفسه."}</p></div><span className="co-badge"><ShieldCheck size={14} />لقطات كاملة وموثقة</span></div>
            {report && (compared.independent_lists ? <div className="co-comparison-lists">{(report.comparisons || []).map((entry) => <div key={entry.source_id} className="co-comparison-note"><strong>{sources.find((source) => source.id === entry.source_id)?.scope || "قائمة مرصودة"}</strong><span>الحالية: {dateTime(entry.current_at)}</span><span>الأساس: {entry.baseline_at ? dateTime(entry.baseline_at) : "لا توجد لقطة أساس مؤهلة"}</span>{entry.gap_hours != null && <span>الفاصل: {number(entry.gap_hours)} ساعة</span>}{entry.baseline_only && <strong>أول لقطة: أساس فقط</strong>}{entry.missing_reason && <strong>{MISSING_REASONS[entry.missing_reason] || "توجد فجوة في المقارنة"}</strong>}</div>)}</div> : <div className="co-comparison-note"><span>الحالية: {dateTime(compared.current_at)}</span><span>الأساس: {compared.baseline_at ? dateTime(compared.baseline_at) : "لا توجد لقطة أساس مؤهلة"}</span>{compared.gap_hours != null && <span>الفاصل: {number(compared.gap_hours)} ساعة</span>}{compared.baseline_only && <strong>أول لقطة: أساس فقط</strong>}{(compared.gap || compared.missing_baseline || compared.missing_reason) && <strong>{MISSING_REASONS[compared.missing_reason] || "توجد فجوة في المقارنة"}</strong>}</div>)}
            {loading ? <div className="co-empty" role="status"><ArrowClockwise size={28} className="co-spin" /><h3>جارٍ تجهيز صورة السوق…</h3></div> : !customReady ? <div className="co-empty"><ClockCounterClockwise size={36} /><h3>اختر فترة المقارنة</h3><p>حدد تاريخي الأساس والرصد لعرض مقارنة موثقة.</p></div> : error && !report ? <div className="co-empty"><WarningCircle size={38} /><h3>تعذّر تحميل التقرير</h3><button className="co-button co-secondary" onClick={() => setRevision((value) => value + 1)}>إعادة المحاولة</button></div> : !products.length ? <div className="co-empty"><GlobeHemisphereWest size={44} weight="duotone" /><h3>{sources.length ? "لا توجد منتجات مطابقة بعد" : "ابنِ نافذتك على السوق"}</h3><p>{sources.length ? "جرّب فئة أخرى أو انتظر اكتمال جولة رصد. لا تعني القائمة الفارغة نفاد المنتجات." : "أضف رابط متجر أو قائمة لبدء رصد ترتيب المنتجات وتاريخها."}</p>{canManage && !sources.length && <button className="co-button co-primary" onClick={() => setShowAdd(true)}><Plus size={17} />إضافة أول متجر</button>}</div> : <>
                <div className="co-product-grid">{products.map((product) => <ProductCard key={productKey(product)} product={product} canManage={canManage} busy={!!busy} onHistory={setHistory} onFlag={(item, flag) => act(productKey(item), () => service.setProductFlags(item.source_id, item.product_id, { [flag]: !item[flag] }), "حُفظ اختيار المنتج.")} />)}</div>
                <div className="co-pagination"><button className="co-button co-secondary" disabled={offset === 0 || loading} onClick={() => setOffset(Math.max(0, offset - 24))}>السابق</button><span>صفحة {number(Math.floor(offset / 24) + 1)}</span><button className="co-button co-secondary" disabled={offset + products.length >= (report.total ?? products.length) || products.length < 24 || loading} onClick={() => setOffset(offset + 24)}>التالي</button></div>
            </>}
            {history && <HistoryPanel key={productKey(history)} product={history} onClose={() => setHistory(null)} />}
            <aside className="co-method-note"><ShieldCheck size={21} /><div><strong>اقرأ الحركة في سياقها</strong><p>فرق المراكز = الرتبة السابقة − الحالية. حركة الترتيب ليست عدد مبيعات، وغياب المنتج لا يثبت نفاده. «أول ظهور» يعني أول رصد لدينا، ولا يعني أنه جديد في السوق. القيم غير الظاهرة في المصدر تبقى غير معروفة.</p></div></aside>
        </>}

        {tab === "sources" && <section className="co-panel"><div className="co-panel-heading"><div><h2>المتاجر والقوائم المرصودة</h2><p>لكل قائمة ترتيب مستقل وسجل نجاح خاص بها.</p></div></div>{!sources.length ? <div className="co-empty"><Storefront size={36} /><h3>لم تضف قوائم بعد</h3></div> : <div className="co-source-list">{sources.map((source) => <article key={source.id} className="co-source-row"><div className="co-source-avatar"><Storefront size={23} /></div><div className="co-source-info"><h3>{source.store_name}<span className={`co-badge ${source.enabled ? "success" : ""}`}>{source.enabled ? "مفعّلة" : "متوقفة"}</span></h3><p>{source.scope} · الأكثر مبيعًا</p><ExternalLink href={source.url} className="co-source-url">{source.url}</ExternalLink><small>آخر نجاح: {dateTime(source.last_success_at)}</small>{source.last_error && <span className="co-source-failure">فشلت آخر محاولة؛ احتُفظ بآخر لقطة ناجحة.</span>}</div>{canManage && <div className="co-source-actions"><button className="co-button co-secondary" disabled={!!busy || !source.enabled} onClick={() => act(`run:${source.id}`, () => service.queueSourceRun(source.id, globalThis.crypto?.randomUUID?.() || `manual-${Date.now()}-${source.id}`), "أضيفت جولة التحديث إلى الانتظار.")}><ArrowClockwise size={16} />رصد الآن</button><button className="co-button co-secondary" disabled={!!busy} onClick={() => act(`pause:${source.id}`, () => service.updateSource(source.id, { enabled: !source.enabled }), source.enabled ? "أُوقف الرصد لهذه القائمة." : "استُؤنف الرصد لهذه القائمة.")}>{source.enabled ? <Pause size={16} /> : <Play size={16} />}{source.enabled ? "إيقاف" : "استئناف"}</button><button className="co-text-button" onClick={() => { setEditId(source.id); setShowAdd(true); resetPreview(source.url); }}>تعديل الرابط</button></div>}</article>)}</div>}</section>}

        {tab === "runs" && <section className="co-panel"><div className="co-panel-heading"><div><h2>سجل جولات الرصد</h2><p>اللقطات الناقصة والمشكوك فيها معزولة عن المقارنات.</p></div></div>{!runs.length ? <div className="co-empty"><ClockCounterClockwise size={36} /><h3>لا توجد جولات مسجلة بعد</h3></div> : <div className="co-table-wrap"><table><caption>أوقات التنفيذ بتوقيت الرياض</caption><thead><tr><th>القائمة</th><th>الحالة</th><th>بداية الجولة</th><th>اكتمال الجولة</th><th>المنتجات</th><th>دليل التحميل</th></tr></thead><tbody>{runs.map((run) => <tr key={run.id || run.run_id}><td>{run.store_name || sources.find((source) => source.id === run.source_id)?.store_name || "قائمة مرصودة"}<small>{run.scope || sources.find((source) => source.id === run.source_id)?.scope}</small></td><td><span className={`co-badge ${["complete", "succeeded"].includes(run.status) ? "success" : ["failed", "quarantined"].includes(run.status) ? "warning" : ""}`}>{STATUS[run.status] || run.status}</span>{run.error_code && <small>{runErrorText(run, sources)}</small>}</td><td>{dateTime(run.started_at || run.created_at)}</td><td>{dateTime(run.completed_at || run.finished_at)}</td><td>{number(run.product_count ?? run.count)}</td><td>{run.evidence?.exhausted || run.evidence?.end_of_list || run.evidence?.load_more_disappeared ? "ثبت الوصول إلى نهاية القائمة" : "اكتمال التحميل غير مثبت"}{(run.evidence?.pages_loaded ?? run.evidence?.batches) != null && <small>{number(run.evidence.pages_loaded ?? run.evidence.batches)} دفعة</small>}</td></tr>)}</tbody></table></div>}</section>}

        {tab === "alerts" && <section className="co-panel"><div className="co-panel-heading"><div><h2>صندوق المتابعة</h2><p>تغيرات الترتيب والأسعار وحالات فشل الرصد.</p></div></div>{!alerts.length ? <div className="co-empty"><Bell size={36} /><h3>لا توجد تنبيهات حتى الآن</h3><p>ستظهر التنبيهات هنا بعد اكتمال الجولات.</p></div> : <div className="co-alert-list">{alerts.map((alert) => <article key={alert.id || alert.alert_id} className="co-alert"><span className="co-alert-icon"><Bell size={21} /></span><div><h3>{alert.title || ALERT_TITLES[alert.type] || "تغير يستحق المتابعة"}</h3><p>{alert.message || alert.description || (alert.count != null ? `${number(alert.count)} منتج في ${sources.find((source) => source.id === alert.source_id)?.scope || "القائمة المرصودة"}` : "راجع سجل الجولة وتفاصيل المنتج.")}</p><small>{dateTime(alert.created_at)}</small></div>{canManage && !alert.acknowledged_at && !alert.acknowledged && <button className="co-button co-secondary" disabled={!!busy} onClick={() => act(`ack:${alert.id}`, () => service.acknowledgeAlert(alert.id || alert.alert_id), "وُسم التنبيه بأنه مقروء.")}>تمت المتابعة</button>}</article>)}</div>}</section>}

        {tab === "archive" && <section className="co-panel co-archive"><div className="co-panel-heading"><div><h2>تحقق من الأرشيف القديم</h2><p>تُفحص هوية القائمة والفرز والتوقيت والتكرار قبل أي استيراد.</p></div></div>{canManage ? <><label htmlFor="co-archive-data">بيانات الأرشيف بصيغة JSON</label><textarea id="co-archive-data" dir="ltr" value={archiveText} onChange={(event) => { setArchiveText(event.target.value); setArchive(null); setConfirmImport(false); }} rows={8} placeholder="{ … }" spellCheck={false} /><button className="co-button co-secondary" disabled={!archiveText.trim() || !!busy} onClick={doArchivePreview}>معاينة التوافق دون استيراد</button>{archive && <div className="co-archive-result"><h3 className={archive.compatible ? "co-positive" : "co-negative"}>{archive.compatible ? "الأرشيف متوافق" : "الأرشيف غير متوافق"}</h3>{(archive.issues || archive.errors || []).map((issue, index) => <p key={index}>{ARCHIVE_ISSUES[typeof issue === "string" ? issue : issue.code] || (typeof issue === "string" && !/^[a-z_]+$/.test(issue) ? issue : "بيانات لقطة غير متوافقة")}{issue.index != null && ` — اللقطة ${number(issue.index + 1)}`}</p>)}<p>اللقطات المكررة: {number(archive.duplicate_count ?? (Array.isArray(archive.duplicates) ? archive.duplicates.length : archive.duplicates ?? 0))}</p><p>اللقطات المتوافقة: {number(archive.snapshot_count ?? archive.summary?.snapshots ?? archive.summary?.total)} · المنتجات: {number(archive.product_count)}</p>{archive.compatible && archive.preview_token && <><label className="co-import-consent"><input type="checkbox" checked={confirmImport} onChange={(event) => setConfirmImport(event.target.checked)} />راجعت معاينة الأرشيف وأوافق على استيراد اللقطات المتوافقة فقط.</label><button className="co-button co-primary" disabled={!confirmImport || !!busy} onClick={() => act("archive-import", async () => { const result = await service.importArchive(archive.preview_token); setArchive(null); setConfirmImport(false); setArchiveText(""); return result; }, "اكتمل استيراد اللقطات المتوافقة مع منع التكرار.")}>استيراد بعد المعاينة</button></>}</div>}</> : <p>معاينة الأرشيف واستيراده متاحان لمن يملك صلاحية إدارة المرصد.</p>}</section>}
        <footer className="co-footer"><span>ميزان AMASI</span><span>ذكاء سوق يستند إلى الرصد العام</span><span>جميع الأوقات بتوقيت الرياض</span></footer>
    </div>;
}
