import React, { act } from "react";
import { createRoot } from "react-dom/client";

jest.mock("../lib/api", () => ({ get: jest.fn(), post: jest.fn() }));
import api from "../lib/api";
import MarketplaceHub from "./MarketplaceHub";

const CHANNELS = ["amazon_sa", "noon_ksa", "trendyol_ksa"];
const nativeState = (extras = {}) => ({ can_manage: true, live_network_enabled: false,
  connections: CHANNELS.map((channel) => ({ channel, status: "not_configured", enabled: false,
    secret_configured: false, config: {}, gaps: [], revision: 0, last_read_at: null,
    connection_verified: false, preview_available: false, preferred_limit: channel === "noon_ksa" ? 50 : 20,
  })), ...extras,
});
const qualified = (channel = "amazon_sa") => ({ channel, status: "ready", enabled: true,
  secret_configured: true, connection_verified: false, preview_available: true, revision: 3,
  preferred_limit: channel === "noon_ksa" ? 50 : 20, gaps: [], last_read_at: null,
  config: { seller_id: "synthetic-private-seller", secret_ref: "synthetic-private-ref",
    last_updated_after: "2026-12-01T07:00:00+00:00", last_updated_before: "2026-12-01T08:00:00+00:00" },
});
const preview = (channel = "amazon_sa", extras = {}) => ({ channel, observed_at: "2026-12-30T11:00:00+00:00",
  records: [{ external_order_id: "SYNTHETIC-OFFICIAL-ORDER", package_id: "synthetic-package", status: "confirmed", currency: "SAR",
    occurred_at: "2026-12-01T07:30:00+00:00", fulfillment: "merchant", customer_name: "MUST-NOT-RENDER-PII",
    lines: [{ external_line_id: "synthetic-official-line", seller_sku: "SYNTHETIC-OFFICIAL-SKU", quantity: null }] }],
  gaps: [], complete: null, next_cursor: null, duplicate_records: 2,
  impact_preview: { operational_effect: false, inventory: { known: false, requirements: [], unknown_lines: 1 }, shipping: { known: false }, settlement: { known: false } }, ...extras,
});
const staging = { mode: "synthetic_staging", live_enabled: false, can_manage: true,
  channels: CHANNELS.map((channel) => ({ channel, products_count: null, orders_count: null, staged_orders_count: 0 })),
  accounts: [], orders: [], mappings: [],
};
const nativeGet = jest.fn();
let host, root;
beforeEach(() => {
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  jest.clearAllMocks(); nativeGet.mockReset().mockResolvedValue({ data: nativeState() });
  api.get.mockImplementation((path) => path === "/marketplace-hub/readonly/connections" ? nativeGet() : Promise.resolve({ data: staging }));
  api.post.mockResolvedValue({ data: {} });
  host = document.createElement("div"); document.body.appendChild(host); root = createRoot(host);
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); globalThis.IS_REACT_ACT_ENVIRONMENT = false; });
const show = () => act(async () => root.render(<MarketplaceHub />));
const click = (selector) => act(async () => host.querySelector(selector).click());
const change = (selector, value) => act(async () => {
  const input = host.querySelector(selector);
  const type = input.tagName === "TEXTAREA" ? HTMLTextAreaElement : HTMLInputElement;
  Object.getOwnPropertyDescriptor(type.prototype, "value").set.call(input, value);
  input.dispatchEvent(new Event("input", { bubbles: true }));
});

test("official reading has a separate disabled workspace with three channels and no enable or credential-value inputs", async () => {
  await show();
  const official = host.querySelector('[data-testid="official-read-workspace"]');
  expect(official.textContent).toContain("القراءة الرسمية — غير مفعّلة");
  for (const channel of CHANNELS) expect(host.querySelector(`[data-testid="readonly-channel-${channel}"]`)).not.toBeNull();
  expect(official.textContent).toContain("مرجع إعداد خاص، وليس قيمة المفتاح");
  expect(official.querySelector('input[type="password"]')).toBeNull();
  expect(official.querySelector('[data-testid="readonly-enable"]')).toBeNull();
  expect(host.querySelector('[data-testid="readonly-preview-amazon_sa"]').disabled).toBe(true);
  expect(host.querySelector('[data-testid="channel-amazon_sa"]')).not.toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

test("a native owner denial leaves synthetic staging available without substituting examples into official records", async () => {
  nativeGet.mockRejectedValue({ response: { status: 403, data: { detail: "synthetic-private-token" } } });
  await show();
  const official = host.querySelector('[data-testid="official-read-workspace"]');
  expect(official.textContent).toContain("القراءة الرسمية خاصة بالمالك حاليًا");
  expect(official.querySelector('[data-testid="readonly-config-amazon_sa"]')).toBeNull();
  expect(official.querySelector('[data-testid="readonly-record"]')).toBeNull();
  expect(host.querySelector('[data-testid="account-form"]')).not.toBeNull();
  expect(host.textContent).not.toContain("synthetic-private-token");
});

test("a staging write grant cannot expose official private configuration when native management is false", async () => {
  nativeGet.mockResolvedValue({ data: nativeState({ can_manage: false, connections: [{ ...qualified(), readiness: provedReadiness() }] }) });
  await show();
  const official = host.querySelector('[data-testid="official-read-workspace"]');
  expect(official.textContent).toContain("خاصة بالمالك");
  expect(official.querySelector("form")).toBeNull();
  expect(official.textContent).not.toContain("synthetic-private-seller");
  expect(official.textContent).not.toContain("synthetic-private-ref");
  expect(official.querySelector('[data-testid="readiness-orders-amazon_sa"]')).toBeNull();
  expect(official.textContent).not.toContain("توجد قراءة طلبات محددة النطاق");
  expect(host.querySelector('[data-testid="account-form"] button').disabled).toBe(false);
});

test("configuration saves only a private alias and aware Riyadh window, leaving activation to separate approval", async () => {
  await show();
  const form = '[data-testid="readonly-config-amazon_sa"]';
  await change(`${form} [name="seller_id"]`, "synthetic-private-seller");
  await change(`${form} [name="secret_ref"]`, "synthetic-private-ref");
  await change(`${form} [name="last_updated_after"]`, "2026-12-01T10:00");
  await change(`${form} [name="last_updated_before"]`, "2026-12-01T11:00");
  await act(async () => host.querySelector(form).dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post.mock.calls[0][0]).toBe("/marketplace-hub/readonly/connections");
  expect(api.post.mock.calls[0][1]).toEqual({ channel: "amazon_sa", seller_id: "synthetic-private-seller", secret_ref: "synthetic-private-ref",
    last_updated_after: "2026-12-01T10:00:00+03:00", last_updated_before: "2026-12-01T11:00:00+03:00" });
  expect(host.textContent).toContain("بقيت القراءة موقوفة");
});

test.each(["authorization_expired", "permission_missing"])("%s remains an explicit channel error and cannot preview", async (status) => {
  nativeGet.mockResolvedValue({ data: nativeState({ live_network_enabled: true, connections: [{ ...qualified(), status }] }) });
  await show();
  const card = host.querySelector('[data-testid="readonly-channel-amazon_sa"]');
  expect(card.textContent).toContain(status === "authorization_expired" ? "انتهى التفويض" : "صلاحية القراءة ناقصة");
  expect(card.querySelector('[data-testid="readonly-preview-amazon_sa"]').disabled).toBe(true);
  expect(card.textContent).not.toContain("متصل بنجاح");
});

test.each(CHANNELS)("%s qualified preview uses its documented bound and keeps unknown effects and private fields separate", async (channel) => {
  nativeGet.mockResolvedValue({ data: nativeState({ live_network_enabled: true, connections: [qualified(channel)] }) });
  api.post.mockResolvedValue({ data: preview(channel) });
  await show();
  await click(`[data-testid="readonly-preview-${channel}"]`);
  expect(api.post.mock.calls[0][1]).toEqual({ channel, cursor: null, limit: channel === "noon_ksa" ? 50 : 20 });
  const record = host.querySelector('[data-testid="readonly-record"]');
  expect(record.textContent).toContain("SYNTHETIC-OFFICIAL-ORDER");
  expect(record.textContent).toContain("SYNTHETIC-OFFICIAL-SKU");
  expect(record.textContent).toContain("الكمية: غير معروف");
  const impact = host.querySelector(`[data-testid="readonly-impact-${channel}"]`);
  expect(impact.textContent).toContain("المكونات: غير معروف");
  expect(impact.textContent).toContain("الشحن: غير معروف");
  expect(impact.textContent).toContain("التسوية: غير معروف");
  expect(host.textContent).not.toContain("MUST-NOT-RENDER-PII");
  expect(host.querySelector(`[data-testid="readonly-preview-result-${channel}"]`).textContent).toContain("السجلات المكررة المستبعدة: 2");
  expect(host.querySelector('[data-testid="staged-order"]')).toBeNull();
});

test("next-page cursors remain scoped to their official channel and never trigger synthetic import", async () => {
  nativeGet.mockResolvedValue({ data: nativeState({ live_network_enabled: true, connections: [qualified()] }) });
  api.post.mockResolvedValueOnce({ data: preview("amazon_sa", { next_cursor: "synthetic-next-page", complete: false }) })
    .mockResolvedValue({ data: preview("amazon_sa", { records: [], complete: true }) });
  await show();
  await click('[data-testid="readonly-preview-amazon_sa"]');
  await click('[data-testid="readonly-next-amazon_sa"]');
  expect(api.post.mock.calls[1][0]).toBe("/marketplace-hub/readonly/preview");
  expect(api.post.mock.calls[1][1]).toEqual({ channel: "amazon_sa", cursor: "synthetic-next-page", limit: 20 });
  expect(api.post.mock.calls.every(([path]) => path.startsWith("/marketplace-hub/readonly/"))).toBe(true);
});

test("a channel stop persists without a publish or preview and includes its known revision", async () => {
  nativeGet.mockResolvedValue({ data: nativeState({ connections: [qualified()] }) });
  await show();
  await click('[data-testid="readonly-stop-amazon_sa"]');
  expect(api.post.mock.calls[0][0]).toBe("/marketplace-hub/readonly/stop");
  expect(api.post.mock.calls[0][1]).toEqual({ channel: "amazon_sa", expected_revision: 3 });
  expect(host.textContent).toContain("سُجّل إيقاف هذه القناة");
});

test("a provider preview failure clears official results and never falls back to synthetic data", async () => {
  nativeGet.mockResolvedValue({ data: nativeState({ live_network_enabled: true, connections: [qualified()] }) });
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "authorization_expired", message: "MUST-NOT-RENDER-TOKEN" } } } });
  await show();
  await click('[data-testid="readonly-preview-amazon_sa"]');
  const card = host.querySelector('[data-testid="readonly-channel-amazon_sa"]');
  expect(card.textContent).toContain("انتهى التفويض");
  expect(card.querySelector('[data-testid="readonly-record"]')).toBeNull();
  expect(host.textContent).not.toContain("MUST-NOT-RENDER-TOKEN");
  expect(host.querySelector('[data-testid="account-form"]')).not.toBeNull();
});

test("a ready channel cannot preview while the independent global network gate is closed", async () => {
  nativeGet.mockResolvedValue({ data: nativeState({ live_network_enabled: false, connections: [qualified()] }) });
  await show();
  expect(host.querySelector('[data-testid="readonly-preview-amazon_sa"]').disabled).toBe(true);
  expect(host.querySelector('[data-testid="readonly-channel-amazon_sa"]').textContent).toContain("لم تُثبت قراءة رسمية بعد");
  expect(api.post).not.toHaveBeenCalled();
});

test("opaque alias validation refuses a pasted credential-shaped string before any configuration request", async () => {
  await show();
  const form = '[data-testid="readonly-config-amazon_sa"]';
  await change(`${form} [name="seller_id"]`, "synthetic-private-seller");
  await change(`${form} [name="secret_ref"]`, "Bearer synthetic-not-a-reference");
  await change(`${form} [name="last_updated_after"]`, "2026-12-01T10:00");
  await act(async () => host.querySelector(form).dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));
  expect(api.post).not.toHaveBeenCalled();
  expect(host.querySelector('[data-testid="readonly-channel-amazon_sa"]').textContent).toContain("مرجع الإعداد المختصر");
});

test("an over-bound provider response is refused visibly rather than silently truncated", async () => {
  nativeGet.mockResolvedValue({ data: nativeState({ live_network_enabled: true, connections: [qualified()] }) });
  api.post.mockResolvedValue({ data: preview("amazon_sa", { records: Array.from({ length: 21 }, () => preview().records[0]) }) });
  await show();
  await click('[data-testid="readonly-preview-amazon_sa"]');
  const card = host.querySelector('[data-testid="readonly-channel-amazon_sa"]');
  expect(card.textContent).toContain("تعذر تأكيد حدود القراءة");
  expect(card.querySelector('[data-testid="readonly-record"]')).toBeNull();
});

test("stop interrupts a pending preview and a late response cannot repopulate official records", async () => {
  const ready = qualified();
  nativeGet.mockResolvedValueOnce({ data: nativeState({ live_network_enabled: true, connections: [ready] }) })
    .mockResolvedValue({ data: nativeState({ live_network_enabled: true, connections: [{ ...ready, status: "disabled", enabled: false, preview_available: false, revision: 4 }] }) });
  let finishPreview, previewSignal;
  api.post.mockImplementation((path, _body, options) => {
    if (path.endsWith("/preview")) {
      previewSignal = options.signal;
      return new Promise((resolve) => { finishPreview = resolve; });
    }
    return Promise.resolve({ data: {} });
  });
  await show();
  await act(async () => {
    const button = host.querySelector('[data-testid="readonly-preview-amazon_sa"]'); button.click(); button.click();
  });
  expect(api.post).toHaveBeenCalledTimes(1);
  const stop = host.querySelector('[data-testid="readonly-stop-amazon_sa"]');
  expect(stop.disabled).toBe(false);
  await act(async () => stop.click());
  expect(previewSignal.aborted).toBe(true);
  expect(api.post.mock.calls[1][0]).toBe("/marketplace-hub/readonly/stop");
  await act(async () => finishPreview({ data: preview() }));
  const card = host.querySelector('[data-testid="readonly-channel-amazon_sa"]');
  expect(card.textContent).toContain("موقوفة");
  expect(card.querySelector('[data-testid="readonly-record"]')).toBeNull();
});

test("a connection workspace outage is a separate error and leaves the synthetic account flow usable", async () => {
  nativeGet.mockRejectedValue({ response: { status: 503, data: { detail: "synthetic-private-server-detail" } } });
  await show();
  expect(host.querySelector('[data-testid="official-read-workspace"]').textContent).toContain("تعذر تحميل حالة القراءة الرسمية");
  expect(host.querySelector('[data-testid="account-form"] button').disabled).toBe(false);
  expect(host.textContent).not.toContain("synthetic-private-server-detail");
});

test("refreshing a revoked native owner capability removes private configuration and prior preview records", async () => {
  nativeGet.mockResolvedValueOnce({ data: nativeState({ live_network_enabled: true, connections: [qualified()] }) })
    .mockRejectedValue({ response: { status: 403 } });
  api.post.mockResolvedValue({ data: preview() });
  await show();
  await click('[data-testid="readonly-preview-amazon_sa"]');
  expect(host.querySelector('[data-testid="readonly-record"]')).not.toBeNull();
  await act(async () => Array.from(host.querySelectorAll('[data-testid="official-read-workspace"] button')).find((button) => button.textContent === "تحديث حالة القراءة").click());
  expect(host.querySelector('[data-testid="readonly-record"]')).toBeNull();
  expect(host.querySelector('[data-testid="readonly-config-amazon_sa"]')).toBeNull();
  expect(host.textContent).not.toContain("synthetic-private-seller");
});

test("saving a configured Riyadh window preserves its source seconds", async () => {
  const configured = qualified();
  configured.config.last_updated_after = "2026-12-01T07:00:30+00:00";
  configured.config.last_updated_before = "2026-12-01T08:00:45+00:00";
  nativeGet.mockResolvedValue({ data: nativeState({ connections: [configured] }) });
  await show();
  const form = host.querySelector('[data-testid="readonly-config-amazon_sa"]');
  expect(form.querySelector('[name="last_updated_after"]').value).toMatch(/^2026-12-01T10:00:30(?:\.0+)?$/);
  await act(async () => form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));
  expect(api.post.mock.calls[0][1].last_updated_after).toBe(configured.config.last_updated_after);
  expect(api.post.mock.calls[0][1].last_updated_before).toBe(configured.config.last_updated_before);
});

test("configured millisecond bounds satisfy native input and form validity", async () => {
  const configured = qualified();
  configured.config.last_updated_after = "2026-12-01T07:00:30.125+00:00";
  configured.config.last_updated_before = "2026-12-01T08:00:45.625+00:00";
  nativeGet.mockResolvedValue({ data: nativeState({ connections: [configured] }) });
  await show();
  const form = host.querySelector('[data-testid="readonly-config-amazon_sa"]');
  for (const name of ["last_updated_after", "last_updated_before"]) {
    const input = form.querySelector(`[name="${name}"]`);
    // JSDOM does not reliably reject fractional datetime-local steps; inspect
    // the public native constraint as well as its validity result.
    expect(input.step === "any" ? 0 : Number(input.step) * 1000).toBeLessThanOrEqual(1);
    expect(input.validity.stepMismatch).toBe(false);
    expect(input.checkValidity()).toBe(true);
  }
  expect(form.checkValidity()).toBe(true);
  expect(api.post).not.toHaveBeenCalled();
});

test("an untouched server window keeps its exact microsecond bounds despite the browser's millisecond display", async () => {
  const configured = qualified();
  configured.config.last_updated_after = "2026-12-01T07:00:30.123456+00:00";
  configured.config.last_updated_before = "2026-12-01T08:00:45.654321+00:00";
  nativeGet.mockResolvedValue({ data: nativeState({ connections: [configured] }) });
  await show();
  const form = host.querySelector('[data-testid="readonly-config-amazon_sa"]');
  // Native validity has its own check above. Dispatch here isolates request
  // precision from browser-specific submission mechanics.
  await act(async () => form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post.mock.calls[0][1].last_updated_after).toBe(configured.config.last_updated_after);
  expect(api.post.mock.calls[0][1].last_updated_before).toBe(configured.config.last_updated_before);
});

test("actual authorization and live-network approval gap codes have distinct actionable Arabic guidance", async () => {
  const data = nativeState();
  data.connections[0].gaps = ["seller_registration_is_not_app_authorization", "live_network_approval_required"];
  nativeGet.mockResolvedValue({ data });
  await show();
  const gaps = Array.from(host.querySelectorAll('[data-testid="readonly-channel-amazon_sa"] .marketplace-native-gaps li')).map((row) => row.textContent);
  expect(gaps[0]).toContain("تسجيل البائع لا يثبت تفويض التطبيق");
  expect(gaps[1]).toContain("اعتماد منفصل");
  expect(gaps[0]).not.toBe(gaps[1]);
});

const unprovenReadiness = (extras = {}) => ({
  store_setup: { state: "unverified" }, secret_reference: { state: "missing", credentials_available: false },
  orders_read_permission: { state: "unproven", proved_at: null }, last_successful_read: null,
  other_capabilities: { inventory: "unproven", shipping: "unproven", settlement: "unproven" }, ...extras,
});
const provedReadiness = (channel = "amazon_sa", extras = {}) => unprovenReadiness({
  store_setup: { state: "verified" }, secret_reference: { state: "saved", credentials_available: true },
  orders_read_permission: { state: "proven", proved_at: "2026-12-30T11:00:00+00:00" },
  last_successful_read: { observed_at: "2026-12-30T11:00:00+00:00", current: true, scope: {
    resource: "orders", country: "SA", channel, seller_id: "synthetic-private-seller",
    last_updated_after: "2026-12-01T07:00:00+00:00", last_updated_before: "2026-12-01T08:00:00+00:00",
    source_version: "synthetic-official-contract-v1", record_count: 1, complete: false,
  } }, ...extras,
});

test("each channel distinguishes store evidence, saved reference, proved order permission and its historical scope", async () => {
  const amazon = { ...qualified(), readiness: provedReadiness() };
  amazon.readiness.last_successful_read.scope.record_count = 0;
  const noon = { ...qualified("noon_ksa"), connection_verified: true, readiness: unprovenReadiness({ secret_reference: { state: "saved", credentials_available: true } }) };
  const trendyol = { ...qualified("trendyol_ksa"), enabled: false, readiness: unprovenReadiness({ store_setup: { state: "incomplete" }, orders_read_permission: { state: "unreachable", proved_at: null } }) };
  nativeGet.mockResolvedValue({ data: nativeState({ connections: [amazon, noon, trendyol] }) });
  await show();
  expect(host.querySelector('[data-testid="readiness-store-amazon_sa"]').textContent).toContain("مثبت");
  expect(host.querySelector('[data-testid="readiness-store-noon_ksa"]').textContent).toContain("لم يُثبت");
  expect(host.querySelector('[data-testid="readiness-store-trendyol_ksa"]').textContent).toContain("غير مكتمل");
  expect(host.querySelector('[data-testid="readiness-secret-noon_ksa"]').textContent).toContain("محفوظ");
  expect(host.querySelector('[data-testid="readiness-orders-noon_ksa"]').textContent).toContain("غير مثبت");
  expect(host.querySelector('[data-testid="readiness-orders-trendyol_ksa"]').textContent).toContain("تعذر الوصول");
  expect(host.querySelector('[data-testid="readiness-orders-amazon_sa"]').textContent).toContain("قراءة الطلبات فقط");
  const scope = host.querySelector('[data-testid="readiness-scope-amazon_sa"]');
  expect(scope.textContent).toContain("2026-12-01T07:00:00+00:00");
  expect(scope.textContent).toContain("synthetic-official-contract-v1");
  expect(scope.textContent).toContain("السجلات: 0");
  expect(scope.textContent).toContain("قراءة جزئية");
  expect(host.querySelector('[data-testid="readiness-other-amazon_sa"]').textContent).toContain("المخزون: غير مثبت");
  expect(host.querySelector('[data-testid="readiness-other-amazon_sa"]').textContent).toContain("الشحن: غير مثبت");
});

test("legacy flags and incomplete channel entries never substitute for readiness evidence", async () => {
  nativeGet.mockResolvedValue({ data: nativeState({ connections: [{ ...qualified(), connection_verified: true }] }) });
  await show();
  expect(host.querySelector('[data-testid="readiness-orders-amazon_sa"]').textContent).toContain("غير مثبت");
  expect(host.querySelector('[data-testid="readiness-store-amazon_sa"]').textContent).toContain("غير معروفة");
  const missing = host.querySelector('[data-testid="readonly-channel-noon_ksa"]');
  expect(missing.textContent).toContain("بيانات القناة غير مكتملة");
  expect(missing.querySelector('[data-testid="readonly-preview-noon_ksa"]').disabled).toBe(true);
});

test("persisted readiness returned with an official preview updates only its proved orders scope", async () => {
  nativeGet.mockResolvedValue({ data: nativeState({ live_network_enabled: true, connections: [{ ...qualified(), readiness: unprovenReadiness() }] }) });
  api.post.mockResolvedValue({ data: preview("amazon_sa", { readiness: provedReadiness() }) });
  await show();
  expect(host.querySelector('[data-testid="readiness-orders-amazon_sa"]').textContent).toContain("غير مثبت");
  await click('[data-testid="readonly-preview-amazon_sa"]');
  expect(host.querySelector('[data-testid="readiness-orders-amazon_sa"]').textContent).toContain("قراءة الطلبات فقط");
  expect(host.querySelector('[data-testid="readiness-last-read-amazon_sa"]').textContent).toContain("2026-12-30T11:00:00+00:00");
  expect(host.querySelector('[data-testid="readiness-other-amazon_sa"]').textContent).toContain("التسوية: غير مثبت");
  expect(nativeGet).toHaveBeenCalledTimes(1);
});

test("records returned without explicit readiness cannot prove orders authorization", async () => {
  nativeGet.mockResolvedValue({ data: nativeState({ live_network_enabled: true, connections: [{ ...qualified(), connection_verified: true }] }) });
  api.post.mockResolvedValue({ data: preview() });
  await show();
  await click('[data-testid="readonly-preview-amazon_sa"]');
  expect(host.querySelector('[data-testid="readonly-record"]')).not.toBeNull();
  expect(host.querySelector('[data-testid="readiness-orders-amazon_sa"]').textContent).toContain("غير مثبت");
});

test.each(["full_connection_response", "scoped_legacy_refresh"])("stopping Amazon preserves the Noon preview and eligibility through %s", async (mode) => {
  const amazon = { ...qualified(), readiness: provedReadiness() };
  const noon = { ...qualified("noon_ksa"), readiness: provedReadiness("noon_ksa") };
  const stopped = { ...amazon, enabled: false, status: "disabled", preview_available: false, revision: 4,
    readiness: provedReadiness("amazon_sa", { orders_read_permission: { state: "unproven", proved_at: null },
      last_successful_read: { ...provedReadiness().last_successful_read, current: false } }) };
  nativeGet.mockResolvedValueOnce({ data: nativeState({ live_network_enabled: true, connections: [amazon, noon] }) })
    .mockResolvedValue({ data: nativeState({ live_network_enabled: true, connections: [stopped, noon] }) });
  let finishStop;
  api.post.mockImplementation((path, body) => path.endsWith("/preview")
    ? Promise.resolve({ data: preview(body.channel, { readiness: provedReadiness(body.channel) }) })
    : new Promise((resolve) => { finishStop = resolve; }));
  await show();
  await click('[data-testid="readonly-preview-noon_ksa"]');
  await click('[data-testid="readonly-stop-amazon_sa"]');
  expect(host.querySelector('[data-testid="readonly-preview-noon_ksa"]').disabled).toBe(false);
  expect(host.querySelector('[data-testid="readonly-preview-result-noon_ksa"]')).not.toBeNull();
  await act(async () => finishStop({ data: mode === "full_connection_response" ? stopped : {} }));
  expect(host.querySelector('[data-testid="readonly-preview-noon_ksa"]').disabled).toBe(false);
  expect(host.querySelector('[data-testid="readonly-preview-result-noon_ksa"]')).not.toBeNull();
  expect(host.querySelector('[data-testid="readiness-orders-amazon_sa"]').textContent).toContain("غير مثبت");
  expect(host.querySelector('[data-testid="readiness-last-read-amazon_sa"]').textContent).toContain("سابقة");
  expect(nativeGet).toHaveBeenCalledTimes(mode === "full_connection_response" ? 1 : 2);
});

test("a provider permission failure downgrades only its channel and leaves another channel usable", async () => {
  nativeGet.mockResolvedValue({ data: nativeState({ live_network_enabled: true, connections: [
    { ...qualified("noon_ksa"), readiness: provedReadiness("noon_ksa") },
    { ...qualified("trendyol_ksa"), readiness: provedReadiness("trendyol_ksa") },
  ] }) });
  api.post.mockImplementation((_path, body) => body.channel === "noon_ksa"
    ? Promise.reject({ response: { status: 403, data: { detail: { code: "permission_missing" } } } })
    : Promise.resolve({ data: preview(body.channel, { readiness: provedReadiness(body.channel) }) }));
  await show();
  await click('[data-testid="readonly-preview-noon_ksa"]');
  expect(host.querySelector('[data-testid="readiness-orders-noon_ksa"]').textContent).toContain("صلاحية القراءة ناقصة");
  expect(host.querySelector('[data-testid="readonly-preview-trendyol_ksa"]').disabled).toBe(false);
  await click('[data-testid="readonly-preview-trendyol_ksa"]');
  expect(host.querySelector('[data-testid="readonly-preview-result-trendyol_ksa"]')).not.toBeNull();
});

test.each([
  [403, "marketplace_readonly_owner_required"], [401, null],
])("native capability revocation (%s) clears every private channel view", async (status, code) => {
  nativeGet.mockResolvedValue({ data: nativeState({ live_network_enabled: true, connections: [qualified(), qualified("noon_ksa")] }) });
  api.post.mockResolvedValueOnce({ data: preview("noon_ksa") })
    .mockRejectedValue({ response: { status, data: { detail: code ? { code } : "not-public" } } });
  await show();
  await click('[data-testid="readonly-preview-noon_ksa"]');
  expect(host.querySelector('[data-testid="readonly-preview-result-noon_ksa"]')).not.toBeNull();
  await click('[data-testid="readonly-preview-amazon_sa"]');
  expect(host.querySelector('[data-testid="readonly-record"]')).toBeNull();
  expect(host.querySelector('[data-testid="readonly-config-amazon_sa"]')).toBeNull();
  expect(host.querySelector('[data-testid="readonly-config-noon_ksa"]')).toBeNull();
  expect(host.textContent).not.toContain("not-public");
});
