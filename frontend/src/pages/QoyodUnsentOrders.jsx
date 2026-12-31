import { useCallback, useEffect, useRef, useState } from "react";
import { reviewReferences } from "../lib/qoyodReferenceReview";
import api from "../lib/api";
import {
  queueReferenceGroups, QOYOD_MANUAL_BATCH_LIMIT, sendQoyodManualBatch, sendQoyodManualJob,
} from "../lib/qoyodManualSendJobs";
import QoyodTotalsDiagnosis from "../components/qoyod/QoyodTotalsDiagnosis";
import Qoyod404Recovery from "../components/qoyod/Qoyod404Recovery";
import {
  isQoyodRequestAbort,
  loadQoyodUnsentOrders,
} from "../lib/qoyodUnsentOrdersClient";

const QOYOD_BASE = "/integrations/qoyod";
const PAYMENT_RECHECK_CHUNK_SIZE = 10;
const AMOUNT_FAILURE = "qoyod_preflight_total_mismatch";
const INITIAL_REFRESH_FAILURE = "salla_status_refresh_failed";
const knownPrepaidMethod = (order) => /^(mada|credit_card|bank|bank_transfer|tamara_installment|tabby_installment|stc_pay|apple_pay|emkan_installment|paypal)$/.test(String(order.payment_method || "").trim().toLowerCase());

const STATUS_STYLE = {
  "أُرسل":    "bg-emerald-100 text-emerald-800 border-emerald-300",
  "لم يُرسل": "bg-amber-100 text-amber-800 border-amber-300",
  "فشل":      "bg-red-100 text-red-700 border-red-300",
  "مكرر":     "bg-slate-200 text-slate-700 border-slate-300",
};
const TABS = ["الكل", "لم يُرسل", "فشل", "مكرر", "أُرسل"];

function CountCard({ label, value, active, onClick }) {
  return (
    <button onClick={onClick} data-testid={`unsent-count-${label}`}
      className={`rounded-xl border px-4 py-3 text-right transition-colors ${
        active ? "border-slate-800 bg-slate-900 text-white"
               : "border-slate-200 bg-white hover:bg-slate-50"}`}>
      <div className="text-xs opacity-70">{label}</div>
      <div className="text-2xl font-bold">{value ?? "—"}</div>
    </button>
  );
}

export default function QoyodUnsentOrders() {
  const verifiedMode = new URLSearchParams(window.location.search).get("verified_absent") === "1";
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [tab, setTab] = useState(verifiedMode ? "الكل" : "لم يُرسل");
  const [prepaidOnly, setPrepaidOnly] = useState(false);
  const [reviewInput, setReviewInput] = useState("");
  const [reviewPlan, setReviewPlan] = useState(null);
  const [reviewLog, setReviewLog] = useState([]);
  const reviewed = useRef(new Set());
  const [days, setDays] = useState(30);
  const [error, setError] = useState(null);
  const [sallaStatus, setSallaStatus] = useState("");
  const [search, setSearch] = useState("");
  const [recoveryRunning, setRecoveryRunning] = useState(false);
  const [recoveryResults, setRecoveryResults] = useState([]);
  const [recoveryTotal, setRecoveryTotal] = useState(0);
  const [recoveryOpen, setRecoveryOpen] = useState(
    () => new URLSearchParams(window.location.search).get("recovery") === "1",
  );
  const [retryConfirmOrder, setRetryConfirmOrder] = useState(null);
  const [retryingOrder, setRetryingOrder] = useState(null);
  const [retryNotice, setRetryNotice] = useState(null);
  const [orderSendResults, setOrderSendResults] = useState({});
  const prepaidAmountAttemptsRef = useRef(new Map());
  const sendControllersRef = useRef(new Set());
  const sendFlowRef = useRef(null);
  useEffect(() => () => {
    for (const controller of sendControllersRef.current) controller.abort();
    sendControllersRef.current.clear();
    sendFlowRef.current = null;
  }, []);
  const beginSendFlow = () => {
    // State updates become visible on the next render. This synchronous gate
    // also covers rapid clicks and a bulk/single overlap in the same event.
    if (sendFlowRef.current) return null;
    const controller = new AbortController();
    sendFlowRef.current = controller;
    sendControllersRef.current.add(controller);
    return controller;
  };
  const finishSendFlow = (controller) => {
    sendControllersRef.current.delete(controller);
    if (sendFlowRef.current === controller) sendFlowRef.current = null;
  };
  const sendFlowBusy = recoveryRunning || retryingOrder !== null;
  const showSendProgress = (job, showNotice = true) => {
    if (!["queued", "running"].includes(job.status)) return;
    const message = job.status === "queued"
      ? "مهمة الإرسال محفوظة بانتظار التنفيذ" : "جارٍ التحقق والإرسال في الخلفية";
    const orderNumber = String(job.order_number);
    setOrderSendResults((previous) => {
      const current = previous[orderNumber];
      // Unchanged polling results must not redraw the entire order table.
      if (current?.outcome === job.status && current.message === message) return previous;
      return { ...previous, [orderNumber]: { outcome: job.status, message } };
    });
    if (showNotice) {
      const noticeMessage = `الطلب ${job.order_number}: ${message}. لا تكرر الإرسال.`;
      setRetryNotice((previous) => previous?.type === "pending" && previous.message === noticeMessage
        ? previous : { type: "pending", message: noticeMessage });
    }
  };
  const [diagnosisOrder, setDiagnosisOrder] = useState(null);
  const [paymentCheckRunning, setPaymentCheckRunning] = useState(false);
  const [paymentCheckOrder, setPaymentCheckOrder] = useState(null);
  const [paymentCheckResults, setPaymentCheckResults] = useState([]);
  const unifiedReadModel = data?.source_authority === "unified_orders";
  const scopedOrders = (data?.orders || []).filter((o) => !prepaidOnly ||
    (o.status === "لم يُرسل" && !o.retry_allowed && o.failure_code !== AMOUNT_FAILURE && knownPrepaidMethod(o)));
  const prepaidAmountRetryOrders = prepaidOnly ? (data?.orders || []).filter((order) =>
    ["لم يُرسل", "فشل"].includes(order.status)
    && [AMOUNT_FAILURE, INITIAL_REFRESH_FAILURE].includes(order.failure_code) && order.retry_allowed === true
    && knownPrepaidMethod(order) && /^\d+$/.test(String(order.order_number || ""))
    && !/^\s*POST(?:\s|\/)/i.test(String(order.provider_failure?.endpoint || ""))) : [];
  // Keep an explicitly attempted row's result visible after the refreshed
  // backlog removes it. Historical rows never become new send candidates.
  const prepaidAmountOrderNumbers = new Set(prepaidAmountRetryOrders.map((order) => String(order.order_number)));
  const prepaidAmountDisplayedOrders = prepaidOnly ? [...prepaidAmountRetryOrders,
    ...Array.from(prepaidAmountAttemptsRef.current.values()).filter((order) =>
      !prepaidAmountOrderNumbers.has(String(order.order_number))
      && (orderSendResults[String(order.order_number)] || retryingOrder === order.order_number)),
  ] : [];
  const allUnsentOrderNumbers = Array.from(new Set(
    scopedOrders
      .filter((order) => order.status === "لم يُرسل"
        && order.failure_code !== "automatic_run_interrupted"
        && !["sent", "review"].includes(orderSendResults[String(order.order_number)]?.outcome))
      .map((order) => String(order.order_number || "").trim())
      .filter((value) => /^\d+$/.test(value)),
  ));
  const recoveryOrderNumbers = allUnsentOrderNumbers.slice(0, QOYOD_MANUAL_BATCH_LIMIT);
  const recoverySelectionCount = recoveryRunning ? recoveryTotal : recoveryOrderNumbers.length;
  const bulkRecoveryAvailable = Boolean(data);
  const paymentCheckOrderNumbers = Array.from(new Set(
    scopedOrders
      .filter((order) => ["لم يُرسل", "فشل"].includes(order.status))
      .map((order) => String(order.order_number || "").trim())
      .filter((value) => /^\d+$/.test(value)),
  )).slice(0, 100);

  const runPaymentCheck = async (orderNumber) => {
    setPaymentCheckOrder(orderNumber);
    setRetryNotice(null);
    try {
      const { data: result } = await api.post(
        `${QOYOD_BASE}/manual/recheck-payment/${encodeURIComponent(orderNumber)}`,
      );
      if (prepaidOnly) {
        const attempt = await api.get(
          `${QOYOD_BASE}/manual/attempt/${encodeURIComponent(orderNumber)}`,
        ).then((response) => response.data).catch(() => ({ status: "unavailable" }));
        setPaymentCheckResults([{ ...result, attempt }]);
      } else {
        setPaymentCheckResults([result]);
      }
    } catch (requestError) {
      const detail = requestError?.response?.data?.detail;
      setPaymentCheckResults([{
        order_number: orderNumber,
        outcome: "error",
        message: typeof detail === "string"
          ? detail : (detail?.message || "تعذر فحص الدفع من سلة"),
      }]);
    } finally {
      setPaymentCheckOrder(null);
    }
  };

  const runPaymentCheckBatch = async () => {
    if (!paymentCheckOrderNumbers.length) return;
    setPaymentCheckRunning(true);
    setPaymentCheckResults([]);
    setRetryNotice(null);
    setError(null);
    const collected = [];
    for (let offset = 0; offset < paymentCheckOrderNumbers.length;
      offset += PAYMENT_RECHECK_CHUNK_SIZE) {
      const orderNumbers = paymentCheckOrderNumbers.slice(
        offset,
        offset + PAYMENT_RECHECK_CHUNK_SIZE,
      );
      try {
        const { data: result } = await api.post(
          `${QOYOD_BASE}/manual/recheck-payment-bulk`,
          { order_numbers: orderNumbers },
        );
        collected.push(...(result?.results || []));
      } catch (requestError) {
        const detail = requestError?.response?.data?.detail;
        const message = typeof detail === "string"
          ? detail : (detail?.message || "تعذر فحص هذه الدفعة من سلة");
        collected.push(...orderNumbers.map((orderNumber) => ({
          order_number: orderNumber,
          outcome: "error",
          message,
        })));
      }
      setPaymentCheckResults([...collected]);
    }
    setPaymentCheckRunning(false);
  };

  const [interruptionPreview, setInterruptionPreview] = useState(null);
  const interruptions = prepaidOnly ? reviewReferences(data, Date.now(), true) : [];
  const interrupted = interruptionPreview?.source === data && !!data;
  const currentReview = () => interrupted
    ? reviewReferences(data, Date.now(), true).filter(n => interruptionPreview.numbers.includes(n))
    : reviewReferences(data);
  const references = prepaidOnly ? currentReview() : [];
  const previewInterruptions = async () => {
    setReviewInput("");
    setReviewPlan(null);
    try {
      const { data: preview } = await api.post(
        `${QOYOD_BASE}/manual/review-interruptions-preview`, interruptions);
      if (preview?.read_only !== true || !Array.isArray(preview.numbers)) throw new Error();
      setInterruptionPreview({ source: data, numbers: preview.numbers, blocked: preview.blocked || {} });
    } catch {
      setError("تعذرت مراجعة الانقطاعات. تحقق من حالة الدورة وصلاحية المطابقة.");
    }
  };
  const requested = [...new Set(reviewInput.trim().split(/[\s,،]+/).filter(Boolean))];
  const canReview = requested.length > 0 && requested.length <= 300
    && requested.every(n => references.includes(n) && !reviewed.current.has(n));
  const confirmReferences = async () => {
    if (!canReview || reviewPlan?.source !== data || !prepaidOnly
        || reviewPlan.numbers.join() !== requested.join()
        || !requested.every(n => currentReview().includes(n))) return;
    const controller = beginSendFlow();
    if (!controller) return;
    setRecoveryRunning(true);
    setReviewPlan(null);
    setReviewInput("");
    requested.forEach(n => reviewed.current.add(n));
    try {
      if (interrupted || requested.length > 3) {
        await queueReferenceGroups(requested, {
          signal: controller.signal,
          eligible: currentReview, interrupted,
          progress: (saved, total) => setReviewLog(old => [...old,
            `حُفظ للمراجعة ${saved} من ${total} — تحقق من سجل المهام قبل أي إجراء آخر`]),
        });
        return;
      }
      await sendQoyodManualBatch(requested, {
        prepaidOnly: true, reviewReference: true, signal: controller.signal,
        onProgress: job => showSendProgress(job, false),
        onResult: ({ orderNumber, status, value }) => {
          const paid = status === "fulfilled" && value?.invoice_id && value?.payment_id;
          setReviewLog(old => [...old, paid
            ? `${orderNumber} — فاتورة ${value.invoice_id} وسند ${value.payment_id}`
            : `${orderNumber} — يلزم فحص السجل قبل أي إجراء آخر`]);
        },
      });
    } catch {
      setError("تعذرت متابعة المراجعة. تحقق من السجل ولا تكرر المحاولة.");
    } finally {
      finishSendFlow(controller);
      if (!controller.signal.aborted) setRecoveryRunning(false);
    }
  };

  const runRecoveryBatch = async () => {
    if (sendFlowRef.current) return;
    if (!recoveryOrderNumbers.length) {
      setError("لا توجد طلبات مصنفة «لم يُرسل» ضمن الفترة والفلاتر الحالية");
      return;
    }
    const controller = beginSendFlow();
    if (!controller) return;

    setRecoveryRunning(true);
    setRecoveryResults([]);
    setRecoveryTotal(recoveryOrderNumbers.length);
    setRetryNotice(null);
    setError(null);
    try {
      await sendQoyodManualBatch(recoveryOrderNumbers, {
        prepaidOnly,
        signal: controller.signal,
        retryOrderNumbers: (data?.orders || []).filter((order) => order.retry_allowed === true)
          .map((order) => order.order_number),
        onProgress: (job) => showSendProgress(job, false),
        onResult: (result, completed) => {
          const outcomes = completed.map(({ orderNumber, status, value: sent, reason }) => {
            if (status === "fulfilled") return { orderNumber,
              outcome: "sent",
              invoiceId: sent?.invoice_id || sent?.invoice_number || "—",
              paymentId: sent?.payment_id || null,
              invoiceOnly: !!sent?.invoice_only,
              alreadySent: sent?.retry_outcome === "already_sent",
            };
            const detail = reason?.response?.data?.detail;
            return { orderNumber, outcome: "review", code: detail?.code || "unexpected_error",
              message: typeof detail === "string" ? detail : detail?.message || "تعذر تأكيد نتيجة الإرسال",
            };
          });
          setRecoveryResults(outcomes);
          const outcome = outcomes.find((item) => item.orderNumber === result.orderNumber);
          setOrderSendResults((previous) => ({ ...previous,
            [result.orderNumber]: { ...outcome, message: outcome.outcome === "sent"
              ? (outcome.alreadySent ? "الفاتورة موجودة مسبقًا في قيود" : "تم الإرسال إلى قيود")
              : outcome.message },
          }));
        },
      });

      if (controller.signal.aborted) return;
      setRetryNotice(null);
      await fetchAll(days, sallaStatus, search, { force: true });
    } catch (requestError) {
      if (!controller.signal.aborted) setError(requestError?.message || "تعذرت متابعة الدفعة");
    } finally {
      finishSendFlow(controller);
      if (!controller.signal.aborted) setRecoveryRunning(false);
    }
  };

  const sendOrder = async (orderNumber, { retry = false, initialRefresh = false } = {}) => {
    const controller = beginSendFlow();
    if (!controller) return;
    setRetryingOrder(orderNumber);
    setRetryNotice(null);
    setError(null);
    try {
      if (initialRefresh) {
        const { data: proof } = await api.get(
          `${QOYOD_BASE}/manual/prepaid-initial-refresh/${encodeURIComponent(orderNumber)}`,
          { signal: controller.signal },
        );
        if (controller.signal.aborted) return;
        if (!prepaidOnly || proof?.ok !== true || proof.read_only !== true
            || proof.eligible !== true || String(proof.order_number) !== String(orderNumber)) {
          const detail = { code: "prepaid_existing_hold_blocked",
            message: "يلزم التحقق من سجل المحاولة السابقة قبل جدولة الإرسال" };
          throw Object.assign(new Error(detail.message), { response: { data: { detail } } });
        }
      }
      const result = await sendQoyodManualJob(orderNumber, {
        prepaidOnly, retry, signal: controller.signal, onProgress: showSendProgress,
      });
      if (controller.signal.aborted) return;
      const alreadySent = result?.retry_outcome === "already_sent";
      setOrderSendResults((previous) => ({ ...previous, [String(orderNumber)]: {
        outcome: "sent", message: alreadySent ? "الفاتورة موجودة مسبقًا في قيود" : "تم الإرسال إلى قيود",
        invoiceId: result?.invoice_id || result?.invoice_number,
      } }));
      setRetryNotice({
        type: "success",
        message: alreadySent
          ? `تم التحقق من الطلب ${orderNumber}: الفاتورة موجودة مسبقاً في قيود، ولم تُنشأ فاتورة مكررة.`
          : `تم فحص الطلب ${orderNumber} من سلة وإرساله إلى قيود بنجاح.`,
      });
      setRetryConfirmOrder(null);
      await fetchAll(days, sallaStatus, search, { force: true });
    } catch (requestError) {
      if (controller.signal.aborted) return;
      const detail = requestError?.response?.data?.detail;
      const message = typeof detail === "string"
        ? detail
        : (detail?.message || "تعذر إعادة فحص الطلب وإرساله");
      setOrderSendResults((previous) => ({ ...previous,
        [String(orderNumber)]: { outcome: "review", message, code: detail?.code },
      }));
      setRetryNotice({ type: "error", message });
    } finally {
      finishSendFlow(controller);
      if (!controller.signal.aborted) setRetryingOrder(null);
    }
  };

  const fetchControllerRef = useRef(null);
  const fetchAll = useCallback(async (
    d,
    ss,
    q,
    { force = false } = {},
  ) => {
    fetchControllerRef.current?.abort();
    const controller = new AbortController();
    fetchControllerRef.current = controller;
    setLoading(true);
    try {
      const params = verifiedMode
        ? { from_date: "2026-07-01", status: "verified_absent", limit: 5000 }
        : prepaidOnly
          ? { from_date: "2026-07-01", status: "لم يُرسل", limit: 5000 }
          : { days: d, limit: 1000 };
      if (ss) params.salla_status = ss;
      if (q && q.trim()) params.search = q.trim();
      const result = await loadQoyodUnsentOrders(
        params,
        { signal: controller.signal, force },
      );
      if (controller.signal.aborted) return;
      setData(result);
      setError(null);
    } catch (requestError) {
      if (isQoyodRequestAbort(requestError)) return;
      const detail = requestError?.response?.data?.detail;
      setError(detail === "qoyod_security_owner_required" || detail?.code === "qoyod_security_owner_required"
        ? "تعذر التحقق من تفويض حسابك لإدارة ربط قيود. يلزم مراجعة ربط مالك التكامل قبل إعادة المحاولة؛ لم يبدأ التحديث." : (typeof detail === "string" ? detail : detail?.message || "تعذر تحميل البيانات"));
    } finally {
      if (fetchControllerRef.current === controller) {
        fetchControllerRef.current = null;
        setLoading(false);
      }
    }
  }, [verifiedMode, prepaidOnly]);

  useEffect(() => {
    fetchAll(days, sallaStatus, search);
    return () => fetchControllerRef.current?.abort();
    // Search is submitted explicitly; changing days/status refreshes immediately.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [days, sallaStatus, fetchAll]);

  const orders = scopedOrders.filter(
    (o) => tab === "الكل" || o.status === tab);
  const snapshotAvailable = Boolean(data && data.snapshot_available !== false
    && (!verifiedMode || data.invoice_presence?.complete));
  const counts = snapshotAvailable ? data.counts || {} : {};

  return (
    <div className="space-y-6" dir="rtl" data-testid="qoyod-unsent-orders-page">
      {!verifiedMode && <Qoyod404Recovery />}
      {verifiedMode && <p role="status">{data?.invoice_presence?.complete
        ? `طلبات ثبت عدم وجود فاتورة مطابقة لها في آخر تحقق: ${data.invoice_presence.count}`
        : "يلزم تحديث المطابقة؛ لا يوجد عدد مؤكد للطلبات غير المرسلة."}
        <a className="mr-2 underline" href="/integrations-v2/qoyod?tab=reconciliation">تحديث المطابقة</a>
      </p>}
      <div className="flex items-center justify-between flex-wrap gap-3">
        <div>
          <h1 className="text-2xl font-bold text-slate-900">
            طلبات لم تُرسل إلى قيود
          </h1>
          <p className="text-sm text-slate-500 mt-1">
            يعرض فقط الطلبات المؤهلة للفوترة في قيود. حالات انتظار المراجعة
            أو الدفع والطلبات الملغاة لا تُحتسب ضمن «لم يُرسل».
            {data?.from_date && data?.to_date && (
              <span className="mr-2 text-xs text-slate-400" data-testid="unsent-sync-start-note">
                (الفترة الفعلية: {data.from_date} إلى {data.to_date})
              </span>
            )}
            {unifiedReadModel && (
              <span className="mr-2 text-xs text-slate-500" data-testid="unsent-unified-source-note">
                (المصدر: الطلبات الموحدة؛ يُفحص كل طلب من سلة عند الإرسال)
              </span>
            )}
            {(data?.excluded_not_eligible ?? 0) > 0 && (
              <span className="mr-2 text-xs text-slate-400" data-testid="unsent-noneligible-note">
                (مستبعد غير مؤهل: {data.excluded_not_eligible})
              </span>
            )}
          </p>
        </div>
        <div className="flex items-center gap-2 flex-wrap">
          <input value={search} dir="ltr"
            onChange={(e) => setSearch(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter") fetchAll(days, sallaStatus, search, { force: true }); }}
            placeholder="بحث برقم الطلب…"
            data-testid="unsent-search-input"
            className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm w-40" />
          <button onClick={() => fetchAll(days, sallaStatus, search)}
            data-testid="unsent-search-btn"
            className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm hover:bg-slate-50">
            بحث
          </button>
          <select value={sallaStatus}
            onChange={(e) => setSallaStatus(e.target.value)}
            data-testid="unsent-salla-status-select"
            className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm">
            <option value="">حالة سلة: الكل</option>
            {Object.entries(data?.salla_status_counts || {}).map(([s, n]) => (
              <option key={s} value={s}>{s} ({n})</option>
            ))}
          </select>
          {!verifiedMode && <label className="flex items-center gap-2 text-sm">
            <input type="checkbox" checked={prepaidOnly} disabled={sendFlowBusy || loading || paymentCheckRunning}
              onChange={(event) => {
                setReviewPlan(null);
                setReviewInput("");
                setPrepaidOnly(event.target.checked);
                setTab("لم يُرسل");
                setData(null);
                setRecoveryOpen(false);
                setSearch("");
                setSallaStatus("");
                setPaymentCheckResults([]);
              }} />
            غير المرسل منذ 1 يوليو 2026 بطرق دفع معروفة باستثناء الدفع عند الاستلام
          </label>}
          <select disabled={verifiedMode || prepaidOnly} value={days} onChange={(e) => setDays(Number(e.target.value))}
            data-testid="unsent-days-select"
            className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm">
            <option value={7}>آخر 7 أيام</option>
            <option value={30}>آخر 30 يوم</option>
            <option value={90}>آخر 90 يوم</option>
          </select>
          <button onClick={() => fetchAll(days, sallaStatus, search, { force: true })} data-testid="unsent-refresh-btn"
            className="rounded-lg bg-slate-900 px-4 py-2 text-sm text-white hover:bg-slate-700">
            تحديث
          </button>
          <button
            type="button"
            onClick={runPaymentCheckBatch}
            disabled={paymentCheckRunning || !paymentCheckOrderNumbers.length}
            data-testid="qoyod-payment-recheck-bulk"
            className="rounded-lg border border-sky-300 bg-sky-50 px-4 py-2 text-sm font-bold text-sky-800 hover:bg-sky-100 disabled:opacity-50">
            {paymentCheckRunning
              ? "جاري فحص الدفع فقط…"
              : `فحص الدفع فقط (${paymentCheckOrderNumbers.length})`}
          </button>
          {bulkRecoveryAvailable && (
            <button
              type="button"
              onClick={() => setRecoveryOpen((open) => !open)}
              aria-expanded={recoveryOpen}
              aria-controls="qoyod-recovery-panel"
              data-testid="qoyod-recovery-toggle"
              className="rounded-lg border border-rose-300 bg-rose-50 px-4 py-2 text-sm font-bold text-rose-800 hover:bg-rose-100">
              {recoveryOpen
                ? "إغلاق الإرسال الجماعي"
                : `إرسال جماعي (${recoverySelectionCount})`}
            </button>
          )}
        </div>
      </div>

      {diagnosisOrder && <QoyodTotalsDiagnosis key={diagnosisOrder}
        orderNumber={diagnosisOrder} onClose={() => setDiagnosisOrder(null)} />}

      {prepaidOnly && interruptions.length > 0 && <div className="border p-3">
        <button type="button" disabled={sendFlowBusy || loading || paymentCheckRunning || interruptions.length > 300}
          onClick={interrupted ? () => {
            setInterruptionPreview(null); setReviewInput(""); setReviewPlan(null);
          } : previewInterruptions}>
          {interrupted ? "العودة لمراجعة 404" : "فحص الانقطاعات دون إرسال"}
        </button>
        {interrupted && <p>اجتاز فحص السجل {references.length} من {interruptions.length}. تبقى الحجوزات الأخرى دون معالجة.</p>}
        {interrupted && Object.entries({
          prior_job: "توجد مهمة سابقة للطلب",
          missing_hold: "سجل الحجز غير متاح أو تغيّر",
          open_lock: "القفل ما زال قيد التنفيذ",
          lock_evidence: "سجل القفل لا يثبت توقف الإرسال قبل الكتابة",
          missing_start_evidence: "لا يوجد إثبات كافٍ أن المحاولة لم تبدأ",
          run_evidence: "سجل الدورة لا يؤكد نتيجة المحاولة",
        }).map(([reason, label]) => {
          const numbers = interruptions.filter(n => interruptionPreview.blocked?.[n] === reason);
          return numbers.length ? <details key={reason}>
            <summary>{label} ({numbers.length})</summary>
            <p dir="ltr">{numbers.join(" ")}</p>
          </details> : null;
        })}
      </div>}
      {prepaidOnly && references.length > 0 && <section className="rounded-lg border p-4 space-y-2">
        <h2 className="font-bold">{interrupted ? "انقطاعات ثبت توقفها قبل الكتابة" : "مراجعة فشل البحث عن مرجع الفاتورة (404)"}</h2>
        <p>مرشحة للمراجعة فقط ({references.length}). اختر حتى 300 رقم من آخر مطابقة مكتملة محفوظة. هذه القائمة ليست إثباتًا حاليًا لغياب الفاتورة. عند اختيار أكثر من ثلاثة، تحفظ الطلبات على دفعات متتابعة في طابور المراجعة. الحفظ لا يؤكد الإرسال. اترك الصفحة مفتوحة حتى انتهاء الحفظ. سيُفحص الدفع والمرجع مباشرة لكل طلب، ويبقى الحجز حتى ثبوت الفاتورة والسداد.</p>
        <details><summary>عرض الأرقام</summary><p dir="ltr">{references.join(", ")}</p></details>
        <input dir="ltr" className="border p-2" aria-label="أرقام مراجعة المرجع" value={reviewInput}
          disabled={sendFlowBusy} onChange={event => { setReviewInput(event.target.value); setReviewPlan(null); }} />
        {reviewPlan?.source === data
          ? <button disabled={!canReview || sendFlowBusy || loading || paymentCheckRunning}
              onClick={confirmReferences}>{interrupted || requested.length > 3 ? `تأكيد جدولة فحص ${requested.length} طلبًا وإرسال المؤهل فقط` : `تأكيد فحص وإرسال المؤهل فقط من ${reviewPlan.numbers.join("، ")}`}</button>
          : <button disabled={!canReview || sendFlowBusy || loading || paymentCheckRunning}
              onClick={() => setReviewPlan({ source: data, numbers: requested })}>مراجعة الأرقام دون إرسال</button>}
      </section>}
      {reviewLog.map(line => <p key={line} role="status">{line}</p>)}
      {prepaidOnly && data && <div className="text-sm font-bold">
        الطلبات المعروضة بعد استبعاد الدفع عند الاستلام وطرق الدفع غير المعروفة والمحاولات التي تتطلب إعادة منفصلة {scopedOrders.length}
        {data.truncated && " · الفحص المعروض جزئي"}
      </div>}
      {prepaidAmountDisplayedOrders.length > 0 && <section
        className="rounded-xl border border-amber-300 bg-amber-50 p-4 space-y-3"
        data-testid="qoyod-prepaid-amount-retries">
        <h2 className="font-bold text-amber-950">إعادة فحص الطلبات المتوقفة قبل الإرسال ({prepaidAmountDisplayedOrders.length})</h2>
        <p className="text-sm text-amber-900">
          تتطلب هذه الطلبات إجراءً منفصلًا لكل طلب. يعيد الخادم فحص المبلغ والسداد الكامل من سلة قبل الإرسال إلى قيود.
          لا تدخل هذه الطلبات في الإرسال الجماعي.
        </p>
        {prepaidAmountDisplayedOrders.map((order) => {
          const number = String(order.order_number);
          const result = orderSendResults[number];
          return <div key={number} className="rounded-lg border border-amber-200 bg-white p-3 space-y-2">
            <p><bdi dir="ltr">{number}</bdi> · {order.status} · {order.payment_method}
              {order.total_amount != null && ` · ${order.total_amount} ر.س`}</p>
            <button type="button" onClick={() => {
              if (sendFlowRef.current || result) return;
              prepaidAmountAttemptsRef.current.set(number, order);
              sendOrder(order.order_number, { retry: true,
                initialRefresh: order.failure_code === INITIAL_REFRESH_FAILURE });
            }}
              disabled={sendFlowBusy || Boolean(result)}
              data-testid={`qoyod-prepaid-retry-${number}`}
              className="rounded-lg bg-emerald-700 px-3 py-1.5 text-sm font-bold text-white disabled:opacity-50">
              {result?.outcome === "sent" ? "تم الإرسال"
                : retryingOrder === order.order_number ? "جاري فحص السداد والإرسال…"
                  : result ? "نتيجة المحاولة محفوظة" : "فحص السداد الكامل وإعادة الإرسال"}
            </button>
            {result && <div role="status" data-testid={`qoyod-send-result-${number}`}
              className={`text-sm ${result.outcome === "sent" ? "text-emerald-800" : "text-amber-800"}`}>
              {result.message}
              {result.code && <span dir="ltr"> · {result.code}</span>}
              {result.invoiceId && ` — فاتورة ${result.invoiceId}`}
            </div>}
          </div>;
        })}
      </section>}
      {bulkRecoveryAvailable && recoveryOpen && (
        <div id="qoyod-recovery-panel"
             className="rounded-xl border border-rose-300 bg-rose-50 p-4 space-y-3"
             data-testid="qoyod-recovery-panel">
          <div>
            <h2 className="font-bold text-rose-950">
              إرسال الطلبات غير المرسلة — حتى 100 طلب في المحاولة
            </h2>
            <p className="mt-1 text-xs leading-5 text-rose-800">
              {`اختير ${recoverySelectionCount} طلبًا من الطلبات المصنفة «لم يُرسل» ضمن الفترة والفلاتر الحالية. `}
              لا تحتاج
              إلى إدخال أرقام الطلبات. يعيد الخادم قراءة كل طلب من سلة، ولا يقبل
              إلا «تم التنفيذ» أو «جاري التوصيل» أو «تم التوصيل»، ثم يطبق حواجز
              التكرار والمبلغ والدفع وبيانات العميل. «تم التجهيز» يُقبل فقط عندما تصنّفه سلة بالحالة
              الموثوقة completed. إذا تعذر تأكيد نتيجة طلب، تظهر تفاصيله للمراجعة
              ويواصل النظام بقية الطلبات.
              {" "}الطلبات التي تحتاج مراجعة تُتابَع من زر الطلب، ولا تدخل الدفعة التالية تلقائيًا.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <div className="min-w-72 flex-1 rounded-lg border border-rose-200 bg-white px-3 py-2 text-sm text-rose-900"
                 data-testid="qoyod-recovery-selection-count">
              سيتم إرسال {recoverySelectionCount} طلب إلى قيود تلقائيًا
              {allUnsentOrderNumbers.length > QOYOD_MANUAL_BATCH_LIMIT && (
                <span className="mr-1 text-xs text-rose-700">
                  (الحد 100 في المحاولة؛ بعد الانتهاء يمكنك إرسال الدفعة التالية)
                </span>
              )}
            </div>
            <button
              onClick={runRecoveryBatch}
              disabled={loading || sendFlowBusy || !recoveryOrderNumbers.length}
              data-testid="qoyod-recovery-send"
              className="rounded-lg bg-rose-700 px-4 py-2 text-sm font-bold text-white disabled:opacity-50">
              {recoveryRunning
                ? `جاري الإرسال ${recoveryResults.length} من ${recoveryTotal}…`
                : `تأكيد وإرسال ${recoveryOrderNumbers.length} طلب`}
            </button>
          </div>
          {recoveryRunning && (
            <div className="text-xs font-medium text-rose-800"
                 data-testid="qoyod-recovery-progress">
              تمت معالجة {recoveryResults.length} من {recoveryTotal}. يمكنك متابعة
              النتيجة لكل طلب في الجدول أدناه.
            </div>
          )}
          {recoveryResults.length > 0 && (
            <div className="overflow-x-auto rounded-lg border border-rose-200 bg-white">
              <table className="w-full text-xs" data-testid="qoyod-recovery-results">
                <thead className="bg-rose-100 text-rose-950">
                  <tr>
                    <th className="px-2 py-2 text-right">الطلب</th>
                    <th className="px-2 py-2 text-right">النتيجة</th>
                    <th className="px-2 py-2 text-right">فاتورة قيود</th>
                    <th className="px-2 py-2 text-right">سند القبض / السبب</th>
                  </tr>
                </thead>
                <tbody>
                  {recoveryResults.map((result) => (
                    <tr key={result.orderNumber} className="border-t border-rose-100">
                      <td className="px-2 py-2 font-mono">{result.orderNumber}</td>
                      <td className="px-2 py-2">
                        {result.outcome === "sent" ? (result.alreadySent ? "موجودة مسبقًا" : "تم الإرسال")
                          : "نتيجة الإرسال تحتاج مراجعة"}
                      </td>
                      <td className="px-2 py-2 font-mono">{result.invoiceId || "—"}</td>
                      <td className="px-2 py-2">
                        {result.outcome === "sent"
                          ? (result.invoiceOnly ? "فاتورة فقط (COD)"
                            : (result.paymentId || "سند قبض غير ظاهر"))
                          : `${result.code}: ${result.message}`}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {!verifiedMode && !prepaidOnly && <>
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
        {["لم يُرسل", "فشل", "مكرر", "أُرسل"].map((s) => (
          <CountCard key={s} label={s} value={counts[s]}
            active={tab === s} onClick={() => setTab(s)} />
        ))}
      </div>

      <div className="flex gap-2 flex-wrap">
        {TABS.map((t) => (
          <button key={t} onClick={() => setTab(t)}
            data-testid={`unsent-tab-${t}`}
            className={`rounded-full border px-4 py-1.5 text-sm ${
              tab === t ? "border-slate-900 bg-slate-900 text-white"
                        : "border-slate-300 bg-white text-slate-600 hover:bg-slate-50"}`}>
            {t}
          </button>
        ))}
      </div>

      </>}

      <div className="rounded-lg border p-3 text-sm" data-testid="unsent-snapshot-status">
        الفحص الشامل والعدادات تُحدّث يدويًا من صفحة المطابقة. {" "}
        {!snapshotAvailable ? "لم يكتمل فحص شامل بعد؛ لا تعني القائمة الفارغة عدم وجود طلبات." : <>
          آخر فحص ناجح: {data?.updated_at ? new Date(data.updated_at).toLocaleString("ar-SA", { timeZone: "Asia/Riyadh" }) : "—"}.
          {(error || data?.scan?.stale || data?.scan?.last_error) && " النتيجة قديمة؛ احتُفظ بآخر فحص ناجح."}
          {data?.counts_complete === false && " القائمة والعدادات المعروضة محدودة؛ لا تمثل كل النتائج."}
        </>}
      </div>
      {error && (
        <div className="rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-700"
             data-testid="unsent-error">{String(error)}</div>
      )}

      {retryNotice && (
        <div
          className={`rounded-lg border p-3 text-sm ${
            retryNotice.type === "success"
              ? "border-emerald-200 bg-emerald-50 text-emerald-800"
              : retryNotice.type === "pending"
                ? "border-sky-200 bg-sky-50 text-sky-800"
                : "border-red-200 bg-red-50 text-red-700"
          }`}
          role={retryNotice.type === "error" ? "alert" : "status"}
          data-testid="qoyod-failed-retry-notice">
          {retryNotice.message}
        </div>
      )}

      {paymentCheckResults.length > 0 && (
        <div className="rounded-xl border border-sky-200 bg-sky-50 p-4"
             data-testid="qoyod-payment-recheck-results">
          <div className="mb-2 text-sm font-bold text-sky-950">
            نتيجة قراءة سلة فقط — لم تُرسل أي فاتورة ولم تُحفظ تغييرات
          </div>
          <div className="max-h-64 overflow-auto space-y-1 text-xs">
            {paymentCheckResults.map((result) => (
              <div key={result.order_number}
                   className="rounded border border-sky-100 bg-white px-3 py-2">
                <span className="font-mono">{result.order_number}</span>
                <span className="mx-2 font-bold">{result.outcome}</span>
                <span>{result.message}</span>
                {result.attempt && <span>حالة المحاولة اليدوية في ميزان فقط
                  <bdi dir="ltr"> {result.attempt.status} {result.attempt.code}</bdi>
                </span>}
              </div>
            ))}
          </div>
        </div>
      )}

      <div className="rounded-xl border border-slate-200 bg-white overflow-x-auto"
           data-testid="unsent-orders-table">
        {loading ? (
          <div className="p-6 text-sm text-slate-500">جاري التحميل…</div>
        ) : orders.length === 0 ? (
          <div className="p-6 text-sm text-slate-500" data-testid="unsent-empty">
            {!snapshotAvailable || error || data?.counts_complete === false
              ? "لا يمكن تأكيد خلو الفترة من الطلبات؛ يلزم فحص مكتمل وناجح."
              : prepaidAmountDisplayedOrders.length > 0
              ? "طلبات فرق المبلغ معروضة في قسم إعادة الفحص أعلاه."
              : tab === "لم يُرسل"
              ? "✅ لا توجد طلبات بانتظار الإرسال في هذه الفترة."
              : "لا توجد طلبات بهذه الحالة في الفترة المحددة."}
          </div>
        ) : (
          <table className="w-full text-sm">
            <thead className="bg-slate-50 text-slate-600">
              <tr>
                <th className="px-3 py-2 text-right">رقم الطلب</th>
                <th className="px-3 py-2 text-right">التاريخ</th>
                <th className="px-3 py-2 text-right">المبلغ</th>
                <th className="px-3 py-2 text-right">طريقة الدفع</th>
                <th className="px-3 py-2 text-right">حالة سلة</th>
                <th className="px-3 py-2 text-right">الحالة</th>
                <th className="px-3 py-2 text-right">السبب</th>
                <th className="px-3 py-2 text-right">فاتورة قيود</th>
                <th className="px-3 py-2 text-right">الإجراء</th>
              </tr>
            </thead>
            <tbody>
              {orders.map((o, i) => (
                <tr key={`${o.trace_id}-${i}`}
                    className="border-t border-slate-100 hover:bg-slate-50"
                    data-testid={`unsent-row-${o.order_number}`}>
                  <td className="px-3 py-2 font-medium">{o.order_number || "—"}</td>
                  <td className="px-3 py-2 text-slate-500" dir="ltr">
                    {(o.order_date || o.received_at)
                      ? String(o.order_date || o.received_at).slice(0, 16).replace("T", " ")
                      : "—"}
                  </td>
                  <td className="px-3 py-2">{o.total_amount != null ? `${o.total_amount} ر.س` : "—"}</td>
                  <td className="px-3 py-2">{o.payment_method || "—"}</td>
                  <td className="px-3 py-2" data-testid={`unsent-salla-status-${o.order_number}`}>
                    {o.salla_status || o.salla_status_slug ? (
                      <span className="inline-block rounded-full border border-sky-200 bg-sky-50 px-2.5 py-0.5 text-xs text-sky-800">
                        {o.salla_status || o.salla_status_slug}
                      </span>
                    ) : "—"}
                  </td>
                  <td className="px-3 py-2">
                    <span className={`inline-block rounded-full border px-2.5 py-0.5 text-xs font-medium ${STATUS_STYLE[o.status] || ""}`}>
                      {o.status}
                    </span>
                  </td>
                  <td className="px-3 py-2 text-slate-600 max-w-md">
                    {o.reason}
                    {o.provider_failure && (
                      <details className="mt-1 text-xs" data-testid={`qoyod-provider-failure-${o.order_number}`}>
                        <summary className="cursor-pointer">تفاصيل آخر فشل محفوظ</summary>
                        <p>{o.provider_failure.operation}</p>
                        <p dir="ltr">{o.provider_failure.endpoint}</p>
                        <p>{o.provider_failure.status_code === 0
                          ? "تعذر الاتصال بقيود"
                          : `HTTP ${o.provider_failure.status_code}`}</p>
                        <p>وقت الفشل: {o.provider_failure.observed_at || "غير مسجل"}</p>
                        <p>هذه نتيجة محفوظة؛ عرضها لا يعيد الإرسال ولا يفحص قيود مجددًا.</p>
                      </details>
                    )}
                  </td>
                  <td className="px-3 py-2" dir="ltr">{o.qoyod_invoice_id || "—"}</td>
                  <td className="px-3 py-2 min-w-48">
                    <button type="button"
                      onClick={() => setDiagnosisOrder(String(o.order_number))}
                      data-testid={`qoyod-totals-diagnose-${o.order_number}`}
                      className="mb-1 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-bold">
                      فحص المبلغ فقط
                    </button>
                    <button
                      type="button"
                      onClick={() => runPaymentCheck(o.order_number)}
                      disabled={paymentCheckOrder === o.order_number}
                      data-testid={`qoyod-payment-recheck-${o.order_number}`}
                      className="mb-1 rounded-lg border border-sky-300 bg-sky-50 px-3 py-1.5 text-xs font-bold text-sky-800 hover:bg-sky-100 disabled:opacity-50">
                      {paymentCheckOrder === o.order_number
                        ? "جاري الفحص فقط…" : "فحص الدفع فقط"}
                    </button>
                    {o.failure_code === "automatic_run_interrupted" ? (
                      <span className="text-amber-800">محجوز حتى فحص الانقطاع ومراجعة المرجع</span>
                    ) : o.status === "لم يُرسل" && o.order_number ? (
                      <button type="button"
                        onClick={() => sendOrder(o.order_number, { retry: o.retry_allowed === true })}
                        disabled={sendFlowBusy || orderSendResults[String(o.order_number)]?.outcome === "sent"}
                        data-testid={`qoyod-manual-send-${o.order_number}`}
                        className="mb-1 rounded-lg bg-emerald-700 px-3 py-1.5 text-xs font-bold text-white hover:bg-emerald-800 disabled:opacity-50">
                        {orderSendResults[String(o.order_number)]?.outcome === "sent"
                          ? "تم الإرسال"
                          : retryingOrder === o.order_number ? "جاري الفحص والإرسال…"
                            : orderSendResults[String(o.order_number)]?.code?.startsWith("manual_job_")
                              ? "متابعة نتيجة الإرسال" : "إرسال إلى قيود"}
                      </button>
                    ) : o.status === "فشل" && o.retry_allowed === true ? (
                      retryConfirmOrder === o.order_number ? (
                        <div className="flex items-center gap-2">
                          <button
                            onClick={() => sendOrder(o.order_number, { retry: true })}
                            disabled={sendFlowBusy}
                            data-testid={`qoyod-failed-retry-confirm-${o.order_number}`}
                            className="rounded-lg bg-red-700 px-3 py-1.5 text-xs font-bold text-white hover:bg-red-800 disabled:opacity-50">
                            {retryingOrder === o.order_number
                              ? "جاري الفحص والإرسال…"
                              : "تأكيد الإرسال"}
                          </button>
                          <button
                            onClick={() => setRetryConfirmOrder(null)}
                            disabled={sendFlowBusy}
                            data-testid={`qoyod-failed-retry-cancel-${o.order_number}`}
                            className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs text-slate-700 disabled:opacity-50">
                            إلغاء
                          </button>
                        </div>
                      ) : (
                        <button
                          disabled={sendFlowBusy}
                          onClick={() => {
                            setRetryConfirmOrder(o.order_number);
                            setRetryNotice(null);
                          }}
                          data-testid={`qoyod-failed-retry-${o.order_number}`}
                          className="rounded-lg border border-red-300 bg-red-50 px-3 py-1.5 text-xs font-bold text-red-800 hover:bg-red-100">
                          إعادة الفحص والإرسال
                        </button>
                      )
                    ) : "—"}
                    {orderSendResults[String(o.order_number)] && (
                      <div role="status"
                        data-testid={`qoyod-send-result-${o.order_number}`}
                        className={`mt-1 text-xs ${orderSendResults[String(o.order_number)].outcome === "sent"
                          ? "text-emerald-800" : orderSendResults[String(o.order_number)].outcome === "review"
                            ? "text-amber-800" : "text-sky-800"}`}>
                        {orderSendResults[String(o.order_number)].message}
                        {orderSendResults[String(o.order_number)].code && (
                          <span dir="ltr"> · {orderSendResults[String(o.order_number)].code}</span>
                        )}
                        {orderSendResults[String(o.order_number)].invoiceId
                          && ` — فاتورة ${orderSendResults[String(o.order_number)].invoiceId}`}
                      </div>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}
