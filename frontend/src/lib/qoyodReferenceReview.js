// A bounded review selection is separate from current invoice-absence proof.
// The server repeats current payment, accounting, hold and live reference checks.
const REVIEW_SELECTION_GRACE_MS = 24 * 60 * 60 * 1000;

export function reviewReferences(data, now = Date.now(), interrupted = false) {
  const proof = data?.invoice_presence;
  if (!proof?.complete || data.truncated || data.scan_truncated
      || data.from_date !== "2026-07-01" || data.duplicate_qoyod_reference_count !== 0
      || !(Date.parse(proof.expires_at) + REVIEW_SELECTION_GRACE_MS > now)
      || !Array.isArray(proof.order_numbers)) return [];
  const absent = new Set(proof.order_numbers.map(String));
  const selected = new Set();
  for (const row of data.orders || []) {
    const number = String(row.order_number);
    if (!absent.has(number) || !/^\d+$/.test(number) || row.status !== "لم يُرسل"
        || row.retry_allowed !== true || row.failure_source !== "auto_quarantine"
        || (interrupted ? row.failure_code !== "automatic_run_interrupted"
          : row.failure_code !== "qoyod_http_error" || row.provider_failure?.endpoint !== "GET /invoices"
            || row.provider_failure.status_code !== 404) || row.has_qoyod_reference_match !== false
        || row.qoyod_invoice_id || row.payment_eligibility !== "eligible"
        || !/^(mada|credit_card|bank|bank_transfer|tamara_installment|tabby_installment|stc_pay|apple_pay|emkan_installment|paypal)$/.test(row.payment_method)) continue;
    selected.add(number);
  }
  return [...selected];
}
