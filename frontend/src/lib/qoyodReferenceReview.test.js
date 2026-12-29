import { reviewReferences } from "./qoyodReferenceReview";

const row = {
  order_number: "123", status: "لم يُرسل", retry_allowed: true,
  failure_source: "auto_quarantine", failure_code: "qoyod_http_error",
  provider_failure: { endpoint: "GET /invoices", status_code: 404 },
  payment_method: "mada", payment_eligibility: "eligible", has_qoyod_reference_match: false,
};
const data = {
  orders: [row], from_date: "2026-07-01", duplicate_qoyod_reference_count: 0,
  invoice_presence: { complete: true, expires_at: "2026-12-22T00:00:00Z", order_numbers: ["123"] },
};

test("only verified absent references can be selected once", () => {
  expect(reviewReferences({ ...data, orders: [row, row] }, 1)).toEqual(["123"]);
  expect(reviewReferences(data, Date.parse(data.invoice_presence.expires_at) + 24 * 60 * 60 * 1000)).toEqual([]);
  expect(reviewReferences({ ...data, truncated: true }, 1)).toEqual([]);
  expect(reviewReferences({ ...data, duplicate_qoyod_reference_count: 1 }, 1)).toEqual([]);
});

test("a recent completed scan selects review candidates after its absence proof expires", () => {
  const oneHourAfterExpiry = Date.parse(data.invoice_presence.expires_at) + 60 * 60 * 1000;
  expect(reviewReferences(data, oneHourAfterExpiry)).toEqual(["123"]);
  expect(reviewReferences({ ...data, invoice_presence: { ...data.invoice_presence, complete: false } }, oneHourAfterExpiry)).toEqual([]);
  expect(reviewReferences({ ...data, invoice_presence: { ...data.invoice_presence, expires_at: "invalid" } }, oneHourAfterExpiry)).toEqual([]);
});

test.each([
  { payment_method: "cod" }, { payment_method: "" }, { payment_method: "other" },
  { payment_eligibility: "unknown" }, { failure_code: "automatic_run_interrupted" },
  { failure_code: "manual_job_outcome_unknown" }, { order_number: "234" },
  { provider_failure: { endpoint: "GET /products", status_code: 404 } },
  { has_qoyod_reference_match: true }, { qoyod_invoice_id: 13 },
])("excludes unsafe row %o", patch => {
  expect(reviewReferences({ ...data, orders: [{ ...row, ...patch }] }, 1)).toEqual([]);
});

test("interruptions require separate preview and still exclude unknown or deferred payments", () => {
  const interrupted = { ...row, failure_code: "automatic_run_interrupted", provider_failure: null };
  expect(reviewReferences({ ...data, orders: [interrupted] }, 1)).toEqual([]);
  expect(reviewReferences({ ...data, orders: [interrupted] }, 1, true)).toEqual(["123"]);
  for (const payment_method of ["cod", "", "unknown"]) {
    expect(reviewReferences({ ...data, orders: [{ ...interrupted, payment_method }] }, 1, true)).toEqual([]);
  }
});
