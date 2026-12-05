import { useEffect, useRef, useState } from "react";
import { operationalApi } from "./api";
import { formatPositionCount } from "./financialPositionDisplay";

export default function OrderSourceVerification({ disabled }) {
    const request = useRef(null);
    const [progress, setProgress] = useState(null);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState("");

    useEffect(() => () => {
        request.current?.abort();
        request.current = null;
    }, []);

    async function run(readProgress = false, fullScan = false) {
        if (disabled || request.current || document.visibilityState === "hidden") return;
        const controller = new AbortController();
        request.current = controller;
        setBusy(true);
        setError("");
        try {
            const config = { signal: controller.signal };
            const result = progress && !readProgress ? await operationalApi.verifyNextOrderSourceBatch({
                ...(fullScan ? { full_scan: true } : {}),
                generation: progress.generation,
                step: progress.step,
                expected_session_scope: progress.session_scope,
            }, config) : await operationalApi.orderSourceVerification(config);
            if (!controller.signal.aborted) setProgress(result);
        } catch {
            if (!controller.signal.aborted) setError("تعذّر تأكيد نتيجة الطلب. اقرأ التقدّم المحفوظ للمتابعة.");
        } finally {
            if (request.current === controller) {
                request.current = null;
                setBusy(false);
            }
        }
    }

    const checked = progress?.checked ?? 0;
    const last = progress?.last_batch?.checked;
    const counts = progress?.counts;
    let label = "فتح فحص الطلبات على دفعات";
    if (progress?.status === "idle") label = "بدء الدفعة الأولى";
    if (progress?.status === "pending") label = "فحص الدفعة التالية";
    if (progress?.status === "completed") label = progress.changes_available ? "فحص الطلبات المتغيّرة" : "بدء فحص جديد";
    const changes = progress?.mode === "changes";

    return <section className="ofp-refresh-notice ofp-no-print" aria-label="التحقق من مصادر الطلبات">
        {progress && <p>فحص هوية الطلبات ومصدرها في سلة. يحفظ التقدّم، ولا يرحّل قيودًا.</p>}
        {counts && <div role="status">
            {progress.full_recheck && <p>تعذرت متابعة سجل التغييرات بثقة. بدأ فحص كامل جديد لمصادر الطلبات.</p>}
            {changes && <p>{progress.phase === "collect" ? "جارٍ حصر الطلبات التي تغيّرت منذ الفحص السابق." : "الأعداد أدناه تخص الطلبات المتغيّرة فقط، وكل طلب محسوب مرة واحدة في هذه الجولة."}</p>}
            <p>{progress.status === "completed" ? "اكتمل فحص نطاق الطلبات." : "حُفظ تقدّم الفحص."} فُحص {formatPositionCount(checked)} طلبًا، منها {formatPositionCount(last)} في آخر دفعة.</p>
            <p>هوية مطابقة {formatPositionCount(counts.canonical)} · مصدر مفقود {formatPositionCount(counts.missing_source)} · تعارض هوية {formatPositionCount(counts.identity_mismatch)} · يحتاج تحديث المصدر {formatPositionCount(counts.refresh_required)}</p>
        </div>}
        {error && <p role="alert">{error}</p>}
        <button type="button" className="ofp-button" disabled={disabled || busy || Boolean(error)} onClick={() => run()}>
            {busy ? "جارٍ قراءة تقدّم الفحص…" : label}
        </button>
        {!error && progress?.status === "completed" && progress.changes_available &&
            <button type="button" className="ofp-button" disabled={disabled || busy} onClick={() => run(false, true)}>
                إعادة فحص جميع مصادر الطلبات
            </button>}
        {error && <button type="button" className="ofp-button" onClick={() => run(true)}>إعادة قراءة التقدّم</button>}
    </section>;
}
