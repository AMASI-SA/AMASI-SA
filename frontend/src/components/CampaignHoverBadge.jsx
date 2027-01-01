import { useId, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";

const known = (value) => typeof value === "number" && Number.isFinite(value);
const money = (value) => known(value)
    ? value.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + " ر.س"
    : "غير مكتمل";
const count = (value, suffix) => known(value)
    ? value.toLocaleString("en-US", { maximumFractionDigits: 2 }) + " " + suffix : "غير مكتمل";
const percent = (value) => value.toLocaleString("en-US", { style: "percent", maximumFractionDigits: 2 });

function tooltipPosition(anchor, measuredHeight = 0) {
    const width = Math.max(0, Math.min(320, window.innerWidth - 20));
    const maxHeight = Math.max(0, window.innerHeight - 20);
    const height = Math.min(measuredHeight, maxHeight);
    const below = anchor.bottom + 8;
    const preferredTop = below + height <= window.innerHeight - 10 ? below : anchor.top - height - 8;
    return {
        left: Math.max(10, Math.min(anchor.left, window.innerWidth - width - 10)),
        top: Math.max(10, Math.min(preferredTop, window.innerHeight - height - 10)),
        width, maxHeight,
    };
}

function accountTime(value, zone) {
    if (!value || !zone) return null;
    try {
        const point = new Date(value);
        if (!Number.isFinite(point.getTime())) return null;
        return new Intl.DateTimeFormat("en-GB", {
            timeZone: zone, day: "2-digit", month: "2-digit", year: "numeric",
            hour: "2-digit", minute: "2-digit", hourCycle: "h23",
        }).format(point);
    } catch { return null; }
}

function explanation(campaign, report) {
    if (report?.commerce_scope === "salla_utm_label") {
        return "طلبات ومبيعات سلة مجمّعة بحسب اسم التتبع المسجل، وليست مطابقة مؤكدة لحملة إعلانية؛ الصرف وتكلفة الطلب والعائد غير متاحة لهذا التجميع.";
    }
    if (report?.spend_warning === "snapchat_hour_coverage_unverified" && known(report?.spend_sar)) {
        return "الصرف المتوفر من تقرير سناب بيوم الحساب؛ اكتمال كل الساعات غير مثبت، وتكلفة الطلب والعائد أوليان وقابلان للتحديث.";
    }
    if (!campaign?.campaignId && report === undefined) return "لا يوجد معرّف حملة موثوق؛ بيانات مصدر النقر العامة لا تحدد حملة بعينها.";
    if (report === undefined) return "تحميل الإحصاءات...";
    if (report?.spend_warning === "snapchat_hours_incomplete" && known(report?.spend_sar)) {
        return "الصرف وتكلفة الطلب والعائد محسوبة من المبلغ المتوفر؛ بعض ساعات سناب غير مكتملة، والأرقام قابلة للتحديث.";
    }
    const reason = report?.spend_reason || report?.status;
    if (reason === "snapchat_hours_incomplete") return "ساعات الصرف غير مكتملة؛ لم تتوفر قيمة صرف صالحة. طلبات ومبيعات سلة مستقلة.";
    if (reason === "snapchat_hour_evidence_invalid") return "تعذر اعتماد بيانات الصرف أو توقيتها؛ طلبات ومبيعات سلة مستقلة.";
    if (reason === "snapchat_account_day_not_aligned") return "طلبات سلة بتوقيت الحساب؛ صرف سناب المتوفر حسب يوم الرياض لا يطابق يوم هذا الحساب.";
    if (reason === "campaign_spend_not_available") return "طلبات سلة ومبيعاتها مستقلة؛ صرف الحملة غير متوفر للفترة نفسها.";
    if (reason === "ambiguous_account") return "معرّف الحملة يطابق أكثر من حساب؛ يلزم تحديد الحساب الصحيح.";
    if (reason === "account_timezone_unavailable") return "توقيت الحساب غير متاح؛ لم يُفترض توقيت بديل.";
    if (reason === "campaign_identity_missing") return "بيانات مصدر النقر العامة لا تتضمن معرّف الحملة؛ لا يمكن نسبتها إلى حملة محددة.";
    if (reason === "campaign_account_unavailable") return "تعذرت مطابقة معرّف الحملة بالحساب الإعلاني.";
    if (reason === "report_unavailable" || reason === "account_read_incomplete") return "تعذر تحميل التقرير الآن. أعد فتح الصفحة؛ لا توجد أرقام تقديرية.";
    if (report?.status === "available") return "طلبات ومبيعات سلة · الصرف المسجل في ميزان";
    return "بعض بيانات التقرير غير مكتملة؛ القيم غير المعروفة لا تُستبدل بصفر.";
}

function trackedAd(order, report) {
    if (!report?.ads?.length || report.commerce_scope === "salla_utm_label") return null;
    const sources = [order, order?.source, order?.utm, order?.source_details, order?.attribution, order?.marketing];
    if (sources.some(s => s?.match_status === "conflicted")) return null;
    const values = key => [...new Set(sources.map(s => String(s?.[key] ?? "").trim()).filter(Boolean))];
    const ids = values("ad_id"), tags = values("utm_content"), groups = values("ad_squad_id");
    if (ids.length > 1 || groups.length > 1 || (!ids.length && tags.length !== 1)) return null;
    const matches = report.ads.filter(ad => ids.length ? ad.ad_id === ids[0]
        : ad.ad_id === tags[0] || (ad.unique_name && ad.ad_name === tags[0]));
    const ad = matches.length === 1 ? matches[0] : null;
    if (!ad?.orders || !ad.ad_name || ad.ad_name === ad.ad_id || (groups.length && groups[0] !== ad.group_id)) return null;
    return ad;
}

export default function CampaignHoverBadge({ badge, campaign, report, order }) {
    const ref = useRef(null);
    const tooltipRef = useRef(null);
    const tooltipId = useId();
    const [position, setPosition] = useState(null);
    const [pinned, setPinned] = useState(false);
    const isShown = Boolean(position);
    const show = () => {
        const rect = ref.current?.getBoundingClientRect();
        if (!rect) return;
        setPosition(tooltipPosition(rect, tooltipRef.current?.getBoundingClientRect().height));
    };
    const hide = () => { if (!pinned) setPosition(null); };
    const close = () => { setPinned(false); setPosition(null); };
    const hideOnBlur = (event) => {
        if (ref.current?.contains(event.relatedTarget) || tooltipRef.current?.contains(event.relatedTarget)) return;
        close();
    };
    const directCostIncomplete = report?.product_cost_complete === false || report?.costs_complete === false;
    const costsComplete = report?.product_cost_complete === true && report?.costs_complete === true && known(report?.total_cost_sar);
    const operatingComplete = report?.operating_expenses_complete === true
        && known(report?.operating_expenses_sar) && known(report?.operating_expenses_ratio);
    const profitAvailable = costsComplete && operatingComplete && report?.net_profit_available === true
        && known(report?.sales_sar) && known(report?.spend_sar) && known(report?.net_profit_sar);
    const profitProvisional = profitAvailable && (report?.profit_provisional === true
        || report?.spend_warning === "snapchat_hours_incomplete" || report?.spend_warning === "snapchat_hour_coverage_unverified"
        || (known(report?.missing_hours) && report.missing_hours > 0));
    const profitValue = directCostIncomplete ? "ناقص التكلفة" : profitAvailable
        ? money(report.net_profit_sar) + (profitProvisional ? " · تقديري" : "") : "غير مكتمل";
    const rows = [
        ["الصرف المسجل", money(report?.spend_sar)],
        ["عدد الطلبات", count(report?.orders, "طلب")],
        ["عدد القطع", count(report?.pieces, "قطعة")],
        ["إجمالي المبيعات", money(report?.sales_sar)],
        ["إجمالي التكاليف", directCostIncomplete ? "التكلفة غير مكتملة" : costsComplete ? money(report.total_cost_sar) : "غير مكتمل"],
        ["المصروفات التشغيلية", operatingComplete ? `${money(report.operating_expenses_sar)} (${percent(report.operating_expenses_ratio)})` : "غير مكتمل"],
        ["تكلفة الطلب", report?.orders === 0 && known(report?.spend_sar) ? "لا توجد طلبات" : money(report?.cpa_sar)],
        ["العائد الإعلاني", report?.spend_sar === 0 ? "لا يوجد صرف مسجل" : known(report?.roas) ? report.roas.toFixed(2) + "×" : "غير مكتمل"],
        ["صافي الأرباح", profitValue, true],
    ];
    const updated = accountTime(report?.updated_at, report?.timezone);
    const covered = accountTime(report?.spend_as_of, report?.timezone);
    const operatingFrom = report?.operating_basis?.date_from || report?.operating_basis?.date;
    const operatingTo = report?.operating_basis?.date_to || operatingFrom;
    const ad = trackedAd(order, report);
    const nativeName = report?.commerce_scope !== "salla_utm_label" && report?.campaign_name !== report?.campaign_id
        ? report?.campaign_name : null;
    const fallback = campaign?.campaignName || campaign?.campaignDisplay;
    const displayName = nativeName || ((campaign?.campaignId || campaign?.campaignName) && fallback !== campaign.rawCampaign
        && fallback !== campaign.campaignId ? fallback : null) || "اسم الحملة غير متوفر";
    const popupWidth = position?.width;
    useLayoutEffect(() => {
        if (!isShown) return undefined;
        const place = () => {
            const anchor = ref.current?.getBoundingClientRect();
            const tooltip = tooltipRef.current;
            if (!anchor || !tooltip) return;
            const next = tooltipPosition(anchor, tooltip.getBoundingClientRect().height);
            setPosition(current => !current || Object.keys(next).every(key => current[key] === next[key]) ? current : next);
        };
        place();
        window.addEventListener("resize", place);
        window.addEventListener("scroll", place, true);
        const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(place);
        if (tooltipRef.current) observer?.observe(tooltipRef.current);
        return () => {
            window.removeEventListener("resize", place);
            window.removeEventListener("scroll", place, true);
            observer?.disconnect();
        };
    }, [isShown, popupWidth, report, displayName, ad]);
    return <>
        <span
            ref={ref} role="button" tabIndex={0}
            title={displayName}
            aria-label={`مصدر الطلب: ${badge.label}، تقرير الحملة: ${displayName}`}
            aria-expanded={isShown} aria-describedby={isShown ? tooltipId : undefined}
            onMouseEnter={show} onMouseLeave={hide} onFocus={show}
            onBlur={hideOnBlur}
            onClick={(event) => {
                event.preventDefault(); event.stopPropagation();
                if (isShown && pinned) { setPinned(false); setPosition(null); }
                else { setPinned(true); show(); }
            }}
            onKeyDown={(event) => {
                if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); setPinned(false); setPosition(null); }
                if (event.key === "Tab" && pinned && !event.shiftKey) { event.preventDefault(); event.stopPropagation(); tooltipRef.current?.focus(); }
                if (event.key === "Enter" || event.key === " ") {
                    event.preventDefault(); event.stopPropagation();
                    if (pinned) { setPinned(false); setPosition(null); }
                    else { setPinned(true); show(); }
                }
            }}
            className={`inline-flex h-5 w-5 shrink-0 cursor-help items-center justify-center rounded-full border text-[9px] font-black leading-none shadow-sm ${badge.className}`}
        >{badge.mark}</span>
        {isShown && createPortal(
            <div ref={tooltipRef} id={tooltipId} role="tooltip" dir="rtl" tabIndex={pinned ? 0 : undefined}
                onBlur={hideOnBlur}
                onClick={(event) => { event.preventDefault(); event.stopPropagation(); }}
                onKeyDown={(event) => {
                    event.stopPropagation();
                    if (event.key === "Escape") { event.preventDefault(); ref.current?.focus(); close(); }
                    if (event.key === "Tab" && event.shiftKey) { event.preventDefault(); ref.current?.focus(); }
                }}
                className="fixed z-[9999] rounded-xl border border-slate-200 bg-white p-3 text-right text-xs text-slate-900 shadow-xl"
                style={{ ...position, boxSizing: "border-box", overflowY: "auto", pointerEvents: pinned ? "auto" : "none" }}>
                <div className="mb-1 font-black leading-5">{displayName}</div>
                <div className="mb-2 text-[10px] text-slate-500">
                    {report?.period_basis === "salla_store_day" ? "اليوم من 12:00 ص بتوقيت المتجر: " : "اليوم من 12:00 ص بتوقيت الحساب: "}<bdi dir="ltr">{report?.timezone || "غير متاح"}</bdi>
                    {report?.date && <span> · <bdi dir="ltr">{report.date}</bdi></span>}
                </div>
                {report?.commerce_scope === "salla_utm_label" && <div className="mb-2 text-[10px] font-bold text-amber-700">تجميع اسم التتبع في سلة · غير مربوط إعلانياً</div>}
                {report?.commerce_scope === "exact_catalog_label" && <div>مطابقة اسم الحملة في سناب</div>}
                {ad && <div className="mb-2 rounded bg-slate-50 p-2 leading-5">
                    {ad.group_name && <div>المجموعة · <b>{ad.group_name}</b></div>}
                    <div>الإعلان · <b>{ad.ad_name}</b></div>
                    <div>{ad.orders} طلب · الصرف {money(ad.spend_sar)}</div>
                    <div>المبيعات {money(ad.sales_sar)} · تكلفة المنتجات {money(ad.product_cost_sar)}</div>
                    <div>صافي ربح الإعلان {ad.net_profit_available ? money(ad.net_profit_sar) + " · تقديري" : "غير مكتمل"}</div>
                    <div className="mt-2 font-bold">إجمالي الحملة</div>
                </div>}
                <table className="w-full border-collapse"><tbody>{rows.map(([label, value, emphasized]) =>
                    <tr key={label} className={`border-t ${emphasized ? "border-slate-300 bg-slate-50" : "border-slate-100"}`}>
                        <th className={`py-1.5 text-right ${emphasized ? "font-black text-slate-900" : "font-medium text-slate-600"}`}>{label}</th>
                        <td className={`py-1.5 text-left font-bold ${emphasized && profitAvailable && report.net_profit_sar < 0 ? "text-rose-700" : ""}`} dir="ltr">{value}</td>
                    </tr>
                )}</tbody></table>
                <div className="mt-2 text-[10px] text-slate-500">{explanation(campaign, report)}</div>
                <div className="mt-1 text-[10px] text-slate-500">إجمالي التكاليف: المنتجات والشحن ورسوم الدفع وعمولة بنك الإعلان.</div>
                <div className="mt-1 text-[10px] text-slate-500">صافي الأرباح بعد خصم التكاليف والصرف الإعلاني وحصة المصروفات التشغيلية.</div>
                {report?.product_cost_complete === false && <div className="mt-1 text-[10px] text-amber-700">بانتظار حسم خيارات المنتجات وتكاليفها.</div>}
                <div className="mt-1 text-[10px] text-slate-500" data-testid="campaign-operating-basis">
                    {operatingFrom ? <>نسبة التشغيل من مصروفات الملخص التنفيذي إلى مبيعاته للفترة المحددة: <bdi dir="ltr">{operatingFrom}</bdi>
                        {operatingTo !== operatingFrom && <> إلى <bdi dir="ltr">{operatingTo}</bdi></>}</>
                        : "فترة احتساب المصروفات التشغيلية غير متاحة"}
                    {report?.operating_basis?.timezone && <> · <bdi dir="ltr">{report.operating_basis.timezone}</bdi></>}.
                </div>
                {profitProvisional && <div className="mt-1 text-[10px] text-amber-700">صافي الأرباح تقديري حتى اكتمال بيانات الصرف.</div>}
                {known(report?.missing_hours) && report.missing_hours > 0 && <div className="mt-1 text-[10px] text-slate-500">الساعات الناقصة: <bdi dir="ltr">{report.missing_hours}</bdi> · تنبيه لا يمنع احتساب الصرف المتوفر</div>}
                {covered && <div className="mt-1 text-[10px] text-slate-500">بيانات الصرف حتى: <bdi dir="ltr">{covered}</bdi> · قراءة أولية قابلة للتحديث</div>}
                {updated && <div className="mt-1 text-[10px] text-slate-400">آخر تحديث للصرف: <bdi dir="ltr">{updated}</bdi></div>}
            </div>, document.body
        )}
    </>;
}
