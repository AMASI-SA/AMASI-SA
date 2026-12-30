import api from "./api";

const BASE = "/integrations/qoyod/manual";
export const QOYOD_MANUAL_BATCH_LIMIT = 100;
const ACTIVE_BATCH_JOBS = 3;
const pendingRequests = new Map();
const keyFor = (order) => `qoyod-manual-job:${order}`;

function requestKey(order) {
  const key = keyFor(order);
  let saved;
  try { saved = window.sessionStorage.getItem(key); } catch (_) { /* memory fallback */ }
  saved ||= pendingRequests.get(key);
  if (!saved) saved = globalThis.crypto?.randomUUID?.()
    || `manual-${Date.now()}-${Math.random().toString(36).slice(2)}`;
  pendingRequests.set(key, saved);
  try { window.sessionStorage.setItem(key, saved); } catch (_) { /* memory fallback */ }
  return saved;
}

function clearKey(order) {
  pendingRequests.delete(keyFor(order));
  try { window.sessionStorage.removeItem(keyFor(order)); } catch (_) { /* memory fallback */ }
}

function abortError() {
  const error = new Error("متابعة المهمة متوقفة؛ تستمر المهمة المحفوظة في الخلفية");
  error.name = "AbortError";
  return error;
}

function wait(ms, signal) {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) { reject(abortError()); return; }
    const onAbort = () => { clearTimeout(timer); reject(abortError()); };
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

function failure(detail) {
  const error = new Error(detail.message);
  error.response = { data: { detail } };
  return error;
}

function checkedJob(job, expectedId, scope) {
  if (!job || typeof job.id !== "string" || !job.id
      || (expectedId && job.id !== expectedId)
      || !["queued", "running", "succeeded", "refused", "needs_review"].includes(job.status)
      || (job.status === "succeeded" && (!job.result || typeof job.result !== "object"))) {
    throw failure({ code: "manual_job_status_unavailable",
      message: "تعذّر التحقق من نتيجة المهمة. تابع نفس الطلب قبل أي إعادة إرسال." });
  }
  if (scope && (job.operation !== scope.operation
      || String(job.order_number) !== String(scope.order))) {
    throw failure({ code: "manual_job_scope_mismatch",
      message: "المهمة المحفوظة تخص إجراءً أو طلبًا مختلفًا. راجع نتيجتها قبل أي إعادة إرسال." });
  }
  return job;
}

function pendingFailure() {
  return failure({ code: "manual_job_status_pending",
    message: "المهمة محفوظة وما زالت معلّقة. تابع نتيجتها قبل أي إعادة إرسال." });
}

export async function sendQoyodManualJob(order, {
  reviewReference = false, prepaidOnly = false, retry = false, signal, onProgress, maxWaitMs = 16 * 60 * 1000,
} = {}) {
  if (signal?.aborted) throw abortError();
  if (reviewReference && (!prepaidOnly || retry)) throw new Error("يلزم مسار مراجعة الدفع المسبق");
  const scope = reviewReference ? { operation: "review_reference", order }
    : prepaidOnly ? { operation: "send_prepaid", order } : undefined;
  let data;
  try {
    ({ data } = await api.post(
      `${BASE}/${prepaidOnly ? "send-prepaid" : retry ? "retry-failed" : "send"}/${encodeURIComponent(order)}${reviewReference ? "/review-reference" : ""}`,
      undefined,
      { headers: { "Idempotency-Key": requestKey(order) }, signal, timeout: 15000 },
    ));
  } catch (error) {
    if (signal?.aborted) throw abortError();
    if (!error?.response || error.response.status >= 500) {
      // A timeout is not proof that enqueue failed. Keep the original key so
      // the next explicit attempt can only observe the same durable request.
      throw failure({ code: "manual_job_submission_unknown",
        message: "تعذّر تأكيد استلام طلب الإرسال. قد يكون محفوظًا؛ إعادة فتح نفس الإجراء تتابع الطلب نفسه." });
    }
    throw error;
  }
  if (signal?.aborted) throw abortError();
  if (reviewReference && (data?.job?.operation !== "review_reference"
      || String(data.job.order_number) !== String(order))) throw pendingFailure();
  // Accept a completed response from the prior backend during a rolling update.
  if (!data?.job && data && (data.ok === true || data.invoice_id || data.invoice_number)) {
    clearKey(order);
    return data;
  }
  let job = checkedJob(data?.job, undefined, scope);
  const deadline = Date.now() + maxWaitMs;
  while (true) {
    if (signal?.aborted) throw abortError();
    onProgress?.(job);
    if (job.status === "succeeded") { clearKey(order); return job.result; }
    if (["refused", "needs_review"].includes(job.status)) {
      if (job.status === "refused") clearKey(order);
      throw failure(job.error || { code: "manual_job_needs_review",
        message: "تحتاج نتيجة الإرسال إلى مراجعة قبل إعادة المحاولة" });
    }
    if (Date.now() >= deadline) throw pendingFailure();
    await wait(Math.min(Math.max(5, Math.min(30, job.poll_after_seconds || 5)) * 1000,
      deadline - Date.now()), signal);
    if (Date.now() >= deadline) throw pendingFailure();
    try {
      const next = await api.get(`${BASE}/jobs/${encodeURIComponent(job.id)}`,
        { signal, timeout: 10000 });
      job = checkedJob(next.data?.job, job.id, scope);
    } catch (error) {
      if (signal?.aborted) throw abortError();
      throw failure({ code: "manual_job_status_unavailable",
        message: "حُفظت مهمة الإرسال، لكن تعذرت متابعة نتيجتها. إعادة فتح نفس الإجراء تتابع المهمة المحفوظة." });
    }
  }
}

// Keep a small queue ahead of the server's sequential accounting worker. The
// next submission need not wait for the browser to observe every prior result.
// Each order retains the same durable job, refusal and unknown-outcome rules.
export async function sendQoyodManualBatch(orderNumbers, {
  signal, onProgress, onResult, maxWaitMs, reviewReference = false, retryOrderNumbers = [], prepaidOnly = false,
} = {}) {
  if (signal?.aborted) throw abortError();
  const orders = Array.from(new Set(orderNumbers
    .map((order) => String(order || "").trim())
    .filter((order) => /^\d+$/.test(order))))
    .slice(0, QOYOD_MANUAL_BATCH_LIMIT);
  const results = new Array(orders.length);
  const retryOrders = new Set(retryOrderNumbers.map((order) => String(order).trim()));
  let nextIndex = 0;
  async function observeNext() {
    while (!signal?.aborted && nextIndex < orders.length) {
      const index = nextIndex++;
      const orderNumber = orders[index];
      let result;
      try {
        const value = await sendQoyodManualJob(orderNumber, {
          ...(reviewReference ? { reviewReference: true } : {}), prepaidOnly, retry: retryOrders.has(orderNumber), signal, onProgress, maxWaitMs,
        });
        result = { orderNumber, status: "fulfilled", value };
      } catch (reason) {
        if (signal?.aborted) return;
        result = { orderNumber, status: "rejected", reason };
      }
      if (signal?.aborted) return;
      results[index] = result;
      onResult?.(result, results.filter(Boolean));
    }
  }
  await Promise.all(Array.from({ length: Math.min(ACTIVE_BATCH_JOBS, orders.length) }, observeNext));
  if (signal?.aborted) throw abortError();
  return results;
}

// Submit bounded groups sequentially. The leased worker serializes the
// financial work, rechecks the live reference and never replays an attempt.
export async function queueReferenceGroups(numbers, { signal, eligible, progress, interrupted = false }) {
  const scope = [...new Set(numbers)];
  const allowed = new Set(eligible());
  if (!scope.length || scope.length > 300 || scope.length !== numbers.length
      || scope.some(n => typeof n !== "string" || !/^\d+$/.test(n) || !allowed.has(n))) {
    throw new Error("نطاق المراجعة غير صالح");
  }
  let saved = 0;
  for (let i = 0; i < scope.length; i += 10) {
    if (signal.aborted) throw abortError();
    const group = scope.slice(i, i + 10);
    const current = new Set(eligible());
    if (!group.every(n => current.has(n))) throw pendingFailure();
    const { data } = await api.post(
      `${BASE}/send-prepaid/review-group/${interrupted ? "interrupted" : "lookup"}`, group,
      { headers: { "Idempotency-Key": requestKey(group[0]) }, signal, timeout: 30000 },
    );
    if (data?.ok !== true || !Array.isArray(data.jobs) || data.jobs.length !== group.length)
      throw pendingFailure();
    data.jobs.forEach((ack, j) => {
      const job = checkedJob(ack);
      if (job.operation !== "review_reference" || job.order_number !== group[j]
          || job.status !== "queued") throw pendingFailure();
    });
    saved += group.length;
    progress(saved, scope.length);
  }
}
