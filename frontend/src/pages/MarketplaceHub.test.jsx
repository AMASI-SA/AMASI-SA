import React, { act } from "react";
import { createRoot } from "react-dom/client";

jest.mock("../lib/api", () => ({ get: jest.fn(), post: jest.fn() }));
import api from "../lib/api";
import MarketplaceHub from "./MarketplaceHub";

const channels = [
  ["amazon_sa", "Amazon.sa"], ["noon_ksa", "Noon KSA"],
  ["trendyol_ksa", "Trendyol KSA"], ["salla", "سلة"],
];
const account = { channel: "amazon_sa", seller_id: "synthetic-seller-a", display_name: "بائع اصطناعي", connection_status: "disconnected" };
const makeOverview = (extras = {}) => ({
  mode: "synthetic_staging", live_enabled: false, can_manage: true,
  channels: channels.map(([channel, label]) => ({ channel, label, connection_status: channel === "salla" ? "not_inspected" : "disconnected", products_count: null, orders_count: null, staged_orders_count: 0, accounts: [] })),
  accounts: [], orders: [], mappings: [], ...extras,
});
const order = {
  channel: "amazon_sa", seller_id: "synthetic-seller-a", external_order_id: "synthetic-order-a",
  occurred_at: "2026-12-30T10:00:00+00:00", status: "partially_shipped", currency: "SAR", fulfillment: "merchant",
  lines: [{ external_line_id: "synthetic-line-a", seller_sku: "SYNTHETIC-SKU-A", variant_id: "synthetic-red", title: "منتج اختبار", quantity: 3, shipped_quantity: 1, cancelled_quantity: 0, returned_quantity: 0, unit_price: null, options: [{ name: "اللون", value: "أحمر" }], mapping_status: "unmatched" }],
};
const overviewGet = jest.fn();
let host, root;
beforeEach(() => {
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  jest.clearAllMocks();
  overviewGet.mockReset();
  api.get.mockImplementation((path, options) => path === "/marketplace-hub/readonly/connections"
    ? Promise.resolve({ data: { can_manage: false, live_network_enabled: false, connections: [] } })
    : overviewGet(path, options));
  overviewGet.mockResolvedValue({ data: makeOverview() });
  api.post.mockResolvedValue({ data: {} });
  host = document.createElement("div"); document.body.appendChild(host); root = createRoot(host);
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); globalThis.IS_REACT_ACT_ENVIRONMENT = false; });
const render = () => act(async () => root.render(<MarketplaceHub />));
const click = (selector) => act(async () => host.querySelector(selector).click());
const setValue = (selector, value) => act(async () => {
  const input = host.querySelector(selector);
  const prototype = input.tagName === "SELECT" ? HTMLSelectElement.prototype : input.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
  Object.getOwnPropertyDescriptor(prototype, "value").set.call(input, value);
  input.dispatchEvent(new Event(input.tagName === "SELECT" ? "change" : "input", { bubbles: true }));
});

test("shows all four independent channels, RTL and unknown live counts without claiming a connection", async () => {
  await render();
  expect(host.querySelector("main").dir).toBe("rtl");
  for (const [channel, label] of channels) {
    const card = host.querySelector(`[data-testid="channel-${channel}"]`);
    expect(card.textContent).toContain(label);
    expect(card.textContent).toContain(channel === "salla" ? "غير مفحوص" : "غير متصل");
    expect(card.querySelector('[data-testid="live-products"]').textContent).toBe("غير معروف");
    expect(card.querySelector('[data-testid="live-orders"]').textContent).toBe("غير معروف");
    expect(card.querySelector('[data-testid="staged-orders"]').textContent).toBe("0");
  }
  expect(host.textContent).toContain("المحاكاة لا تعني نجاح الاتصال");
  expect(host.querySelector('input[type="password"]')).toBeNull();
  expect(overviewGet.mock.calls[0][0]).toBe("/marketplace-hub/overview");
});

test("keeps a genuine zero distinct from unknown and ignores unproved connection-success flags", async () => {
  const data = makeOverview();
  data.channels[0] = { ...data.channels[0], products_count: 0, connection_status: "connected" };
  overviewGet.mockResolvedValue({ data });
  await render();
  const card = host.querySelector('[data-testid="channel-amazon_sa"]');
  expect(card.querySelector('[data-testid="live-products"]').textContent).toBe("0");
  expect(card.textContent).not.toContain("متصل بنجاح");
  expect(host.textContent).toContain("الربط الحي معطّل");
});

test("renders staged order identity, quantities, option and unmatched variant separately from real orders", async () => {
  overviewGet.mockResolvedValue({ data: makeOverview({ accounts: [account], orders: [order] }) });
  await render();
  const card = host.querySelector('[data-testid="staged-order"]');
  expect(card.textContent).toContain("synthetic-order-a");
  expect(card.textContent).toContain("synthetic-seller-a");
  expect(card.textContent).toContain("SYNTHETIC-SKU-A");
  expect(card.textContent).toContain("synthetic-red");
  expect(card.textContent).toContain("اللون: أحمر");
  expect(card.textContent).toContain("غير مطابق");
  expect(card.textContent).toContain("شحن جزئي");
  expect(card.textContent).toContain("السعر غير معروف");
  expect(host.textContent).toContain("لا تُنشئ طلبًا تشغيليًا أو حجزًا أو قيدًا محاسبيًا");
});

test("registers only a disconnected synthetic account and refreshes the authoritative overview", async () => {
  await render();
  await setValue('#marketplace-seller-id', "synthetic-seller-b");
  await setValue('#marketplace-display-name', "بائع تجريبي ب");
  await act(async () => host.querySelector('[data-testid="account-form"]').dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));
  expect(api.post).toHaveBeenCalledWith("/marketplace-hub/accounts", {
    channel: "amazon_sa", seller_id: "synthetic-seller-b", display_name: "بائع تجريبي ب",
  }, expect.objectContaining({ signal: expect.any(AbortSignal), timeout: 15000 }));
  expect(overviewGet).toHaveBeenCalledTimes(2);
  expect(host.textContent).toContain("حساب تجريبي غير متصل");
});

test("requires a registered account and prevents same-tick duplicate scenario requests", async () => {
  overviewGet.mockResolvedValue({ data: makeOverview({ accounts: [account] }) });
  await render();
  let complete;
  api.post.mockImplementation(() => new Promise((resolve) => { complete = resolve; }));
  await act(async () => {
    const button = host.querySelector('[data-testid="demo-baseline"]'); button.click(); button.click();
  });
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post.mock.calls[0][0]).toBe("/marketplace-hub/demo");
  expect(api.post.mock.calls[0][1]).toEqual({ channel: "amazon_sa", seller_id: account.seller_id, scenario: "baseline" });
  await act(async () => complete({ data: { outcomes: [{ outcome: "duplicate" }] } }));
  expect(host.textContent).toContain("اكتملت المحاكاة");
});

test("shows safe actionable errors while provider payloads and credential strings never render", async () => {
  overviewGet.mockRejectedValue({ response: { status: 502, data: { detail: "token=secret-provider-token Bearer secret-key" } } });
  await render();
  expect(host.querySelector('[role="alert"]').textContent).toContain("تعذر تحميل قنوات البيع");
  expect(host.textContent).not.toContain("secret-provider-token");
  expect(host.textContent).not.toContain("secret-key");
  expect(host.textContent).not.toContain("لا توجد طلبات تجريبية");
  expect(host.querySelector('[data-testid="demo-baseline"]').disabled).toBe(true);
});

test("maps an explicit variant and a shared component within the synthetic account only", async () => {
  overviewGet.mockResolvedValue({ data: makeOverview({ accounts: [account] }) });
  await render();
  await setValue('#marketplace-map-sku', "SYNTHETIC-KIT");
  await setValue('#marketplace-map-variant', "synthetic-large");
  await setValue('#marketplace-map-product', "synthetic-product-kit");
  await setValue('#marketplace-map-component', "SYNTHETIC-COMPONENT");
  await setValue('#marketplace-map-component-units', "2");
  await act(async () => host.querySelector('[data-testid="mapping-form"]').dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));
  expect(api.post.mock.calls[0][0]).toBe("/marketplace-hub/mappings");
  expect(api.post.mock.calls[0][1]).toEqual({
    channel: "amazon_sa", seller_id: account.seller_id, seller_sku: "SYNTHETIC-KIT", variant_id: "synthetic-large", listing_id: null,
    mezan_product_id: "synthetic-product-kit", mezan_variant_id: null, components: [{ component_sku: "SYNTHETIC-COMPONENT", units: 2 }],
  });
});

test("changing channel filters seller accounts and staged orders without making Salla requests", async () => {
  overviewGet.mockResolvedValue({ data: makeOverview({ accounts: [account], orders: [order] }) });
  await render();
  await click('[data-testid="select-noon_ksa"]');
  expect(host.querySelector('[data-testid="demo-baseline"]').disabled).toBe(true);
  expect(host.querySelector('[data-testid="staged-order"]')).toBeNull();
  expect(host.textContent).toContain("لا يوجد حساب تجريبي لهذه القناة");
  expect(api.post).not.toHaveBeenCalled();
  expect(overviewGet).toHaveBeenCalledTimes(1);
});

test("read-only grants disable every mutation even when a synthetic account exists", async () => {
  overviewGet.mockResolvedValue({ data: makeOverview({ can_manage: false, accounts: [account], orders: [order] }) });
  await render();
  expect(host.textContent).toContain("صلاحيتك للعرض فقط");
  expect(host.querySelector('[data-testid="demo-baseline"]').disabled).toBe(true);
  expect(host.querySelector('[data-testid="account-form"] button').disabled).toBe(true);
  expect(host.querySelector('[data-testid="mapping-form"] button').disabled).toBe(true);
  await act(async () => host.querySelector('[data-testid="account-form"]').dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));
  expect(api.post).not.toHaveBeenCalled();
});

test("shows shared-component requirements as a synthetic preview without claiming available stock", async () => {
  overviewGet.mockResolvedValue({ data: makeOverview({ accounts: [account], orders: [order], component_preview: {
    requirements: [{ component_sku: "SYNTHETIC-COMPONENT", required_units: 7 }], unknown_lines: 1, synthetic: true, stock_effect: false,
  } }) });
  await render();
  const preview = host.querySelector('[data-testid="component-preview"]');
  expect(preview).not.toBeNull();
  expect(preview.textContent).toContain("SYNTHETIC-COMPONENT");
  expect(preview.textContent).toContain("7");
  expect(preview.textContent).toContain("غير محسوبة: 1");
  expect(preview.textContent).toContain("لا تمثل رصيدًا متاحًا");
});

test("the same external order number in two seller accounts stays visible as two scoped orders", async () => {
  overviewGet.mockResolvedValue({ data: makeOverview({ accounts: [account], orders: [order, { ...order, seller_id: "synthetic-seller-b" }] }) });
  await render();
  const cards = Array.from(host.querySelectorAll('[data-testid="staged-order"]'));
  expect(cards).toHaveLength(2);
  expect(cards[0].textContent).toContain("synthetic-seller-a");
  expect(cards[1].textContent).toContain("synthetic-seller-b");
});

test("an unexpected live mode cannot enable synthetic mutations", async () => {
  overviewGet.mockResolvedValue({ data: makeOverview({ live_enabled: true, accounts: [account] }) });
  await render();
  expect(host.querySelector('[role="alert"]').textContent).toContain("تعذر تأكيد وضع المحاكاة المعزول");
  expect(host.querySelector('[data-testid="demo-baseline"]').disabled).toBe(true);
  await act(async () => host.querySelector('[data-testid="account-form"]').dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));
  expect(api.post).not.toHaveBeenCalled();
});

test("201 mappings with one order disclose the 200-row mapping subset independently of orders", async () => {
  const mappings = Array.from({ length: 200 }, (_, index) => ({
    channel: "amazon_sa", seller_id: account.seller_id, seller_sku: `SYNTHETIC-SKU-${index}`, mezan_product_id: `synthetic-product-${index}`,
  }));
  overviewGet.mockResolvedValue({ data: makeOverview({ accounts: [account], orders: [order], mappings,
    mappings_truncated: true, accounts_truncated: false, orders_truncated: false, truncated: false,
  }) });
  await render();
  expect(host.querySelector('[data-testid="mappings-truncated"]').textContent).toContain("قائمة المطابقات محدودة");
  expect(host.querySelectorAll('.marketplace-saved-mappings li')).toHaveLength(200);
  expect(host.querySelectorAll('[data-testid="staged-order"]')).toHaveLength(1);
  expect(host.querySelector('[data-testid="overview-truncated"]')).toBeNull();
  expect(host.querySelector('[data-testid="accounts-truncated"]')).toBeNull();
});

test("account overflow is distinct and cannot imply that a channel with no loaded account has none", async () => {
  const accounts = Array.from({ length: 200 }, (_, index) => ({ ...account, channel: "noon_ksa", seller_id: `synthetic-seller-${index}` }));
  overviewGet.mockResolvedValue({ data: makeOverview({ accounts, accounts_truncated: true, mappings_truncated: false, orders_truncated: false, truncated: false }) });
  await render();
  expect(host.querySelector('[data-testid="accounts-truncated"]').textContent).toContain("قائمة الحسابات محدودة");
  expect(host.querySelector('#marketplace-active-account').textContent).toContain("الجزء المحمّل");
  expect(host.querySelector('#marketplace-active-account').textContent).not.toContain("لا يوجد حساب");
  expect(host.querySelector('[data-testid="mappings-truncated"]')).toBeNull();
  expect(host.querySelector('[data-testid="overview-truncated"]')).toBeNull();
});

const conflictedOrder = () => ({ ...order, status: "confirmed", revision: 4, order_key: "synthetic-order-key",
  review_status: "conflicted", review_required: true,
  conflicts: [{ event_id: "synthetic-event-regression", reason: "state_regression", status: "open", candidate: {
    status: "pending", occurred_at: "2026-12-30T10:00:01+00:00",
    lines: [{ ...order.lines[0], shipped_quantity: 0, returned_quantity: 0, cancelled_quantity: 0 }],
  } }],
});

test("quarantines an unresolved conflict visibly with proved and candidate data and component exclusion", async () => {
  overviewGet.mockResolvedValue({ data: makeOverview({ accounts: [account], orders: [conflictedOrder()], component_preview: {
    requirements: [], excluded_conflicted_orders: 1, unknown_lines: 0, excluded_platform_lines: 0, unproven_fulfillment_lines: 0, synthetic: true, stock_effect: false,
  } }) });
  await render();
  const warning = host.querySelector('[data-testid="order-review-required"]');
  expect(warning.textContent).toContain("يتطلب المراجعة");
  expect(warning.textContent).toContain("مستبعد من معاينة المكونات");
  const candidate = host.querySelector('[data-testid="conflict-candidate"]');
  expect(candidate.textContent).toContain("قيد الانتظار");
  expect(candidate.textContent).toContain("synthetic-event-regression");
  expect(candidate.textContent).toContain("SYNTHETIC-SKU-A");
  expect(candidate.textContent).toContain("اللون: أحمر");
  expect(host.querySelector('[data-testid="excluded-conflicted-orders"]').textContent).toContain("1");
  expect(host.querySelector('[data-testid="review-resolve"]').disabled).toBe(true);
  expect(host.querySelector('[data-testid="conflict-accept"]')).toBeNull();
});

test("a required reviewer reason records only retaining the proved snapshot with the displayed CAS revision", async () => {
  const conflicted = conflictedOrder();
  const resolved = { ...conflicted, revision: 5, review_status: "clear", review_required: false,
    conflicts: conflicted.conflicts.map((entry) => ({ ...entry, status: "resolved" })),
  };
  overviewGet.mockResolvedValueOnce({ data: makeOverview({ accounts: [account], orders: [conflicted] }) })
    .mockResolvedValue({ data: makeOverview({ accounts: [account], orders: [resolved] }) });
  await render();
  await setValue('[data-testid="review-note"]', "رفض التراجع دون دليل مع إبقاء الحالة المثبتة");
  await act(async () => { const button = host.querySelector('[data-testid="review-resolve"]'); button.click(); button.click(); });
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post.mock.calls[0][0]).toBe("/marketplace-hub/reviews/resolve");
  expect(api.post.mock.calls[0][1]).toEqual({
    channel: "amazon_sa", seller_id: account.seller_id, external_order_id: order.external_order_id,
    event_id: "synthetic-event-regression", expected_revision: 4, decision: "retain_confirmed", note: "رفض التراجع دون دليل مع إبقاء الحالة المثبتة",
  });
  expect(host.querySelector('[data-testid="order-review-required"]')).toBeNull();
  expect(host.querySelector('[data-testid="resolved-conflicts"]').textContent).toContain("تمت مراجعتها");
  expect(host.querySelector('[data-testid="staged-order"]').textContent).toContain("مؤكد");
  await act(async () => root.unmount());
  root = createRoot(host);
  await render();
  expect(host.querySelector('[data-testid="order-review-required"]')).toBeNull();
  expect(host.querySelector('[data-testid="resolved-conflicts"]').textContent).toContain("synthetic-event-regression");
});

test("read-only users can inspect a conflict but cannot resolve it or submit a forged review form", async () => {
  overviewGet.mockResolvedValue({ data: makeOverview({ can_manage: false, accounts: [account], orders: [conflictedOrder()] }) });
  await render();
  expect(host.querySelector('[data-testid="conflict-candidate"]')).not.toBeNull();
  expect(host.querySelector('[data-testid="review-resolve"]').disabled).toBe(true);
  await setValue('[data-testid="review-note"]', "سبب مراجعة اصطناعي");
  await act(async () => host.querySelector('[data-testid="review-form"]').dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));
  expect(api.post).not.toHaveBeenCalled();
});

test("a stale review CAS refusal keeps the conflict visible and never optimistically clears it", async () => {
  overviewGet.mockResolvedValue({ data: makeOverview({ accounts: [account], orders: [conflictedOrder()] }) });
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: "secret-provider-token" } } });
  await render();
  await setValue('[data-testid="review-note"]', "إبقاء الحالة المثبتة إلى حين دليل جديد");
  await click('[data-testid="review-resolve"]');
  expect(host.querySelector('[data-testid="order-review-required"]')).not.toBeNull();
  expect(host.querySelector('[role="alert"]').textContent).toContain("تعارض");
  expect(host.textContent).not.toContain("secret-provider-token");
  expect(host.querySelector('[data-testid="resolved-conflicts"]')).toBeNull();
});

test("a visible state-conflict scenario uses the same isolated demo endpoint", async () => {
  overviewGet.mockResolvedValue({ data: makeOverview({ accounts: [account] }) });
  await render();
  await click('[data-testid="demo-state_conflict"]');
  expect(api.post.mock.calls[0][0]).toBe("/marketplace-hub/demo");
  expect(api.post.mock.calls[0][1]).toEqual({ channel: "amazon_sa", seller_id: account.seller_id, scenario: "state_conflict" });
});

test("persisted event history exposes ignored events rather than hiding their disposition", async () => {
  overviewGet.mockResolvedValue({ data: makeOverview({ orders: [{ ...order, event_history: [
    { event_id: "synthetic-older-event", status: "pending", occurred_at: "2026-12-30T09:00:00+00:00", outcome: "stale" },
  ] }] }) });
  await render();
  const history = host.querySelector('[data-testid="event-history"]');
  expect(history.textContent).toContain("سجل الأحداث");
  expect(history.textContent).toContain("synthetic-older-event");
  expect(history.textContent).toContain("تحديث قديم متجاهل");
  expect(history.textContent).toContain("قيد الانتظار");
});

test("legacy event receipts awaiting replay disable review decisions even for a manager", async () => {
  overviewGet.mockResolvedValue({ data: makeOverview({ accounts: [account], orders: [{ ...conflictedOrder(), legacy_receipts_pending: 2 }] }) });
  await render();
  const pending = host.querySelector('[data-testid="legacy-receipts-pending"]');
  expect(pending.textContent).toContain("إعادة المعالجة");
  expect(pending.textContent).toContain("2");
  await setValue('[data-testid="review-note"]', "لا يمكن إخفاء سجل حدث غير معالج");
  expect(host.querySelector('[data-testid="review-resolve"]').disabled).toBe(true);
  await act(async () => host.querySelector('[data-testid="review-form"]').dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));
  expect(api.post).not.toHaveBeenCalled();
});

test.each([
  ["full cancellation", "confirmed", 0, 0, "cancelled", 0, 2, 0],
  ["full return", "shipped", 2, 0, "returned", 2, 0, 2],
  ["mixed terminal labels", "shipped", 1, 1, "cancelled", 1, 1, 0],
].flatMap((scenario) => [
  [...scenario, "new_terminal_reason"], [...scenario, "legacy_reason_blocked_flag"],
]))("%s stays quarantined with %s evidence (%s,%s,%s,%s,%s,%s) when %s arrives", async (
  _scenario, provedStatus, provedShipped, provedCancelled, candidateStatus, candidateShipped, candidateCancelled, candidateReturned, guard,
) => {
  const source = conflictedOrder();
  const line = { ...source.lines[0], quantity: 2, shipped_quantity: provedShipped, cancelled_quantity: provedCancelled, returned_quantity: 0 };
  const candidateLine = { ...line, shipped_quantity: candidateShipped, cancelled_quantity: candidateCancelled, returned_quantity: candidateReturned };
  const legacyConflict = { ...source.conflicts[0], reason: "conflict_source_time_regression", candidate: {
    status: candidateStatus, occurred_at: "2026-12-30T10:00:00+00:00", lines: [candidateLine],
  } };
  const earlierView = { ...source, status: provedStatus, occurred_at: "2026-12-30T10:00:01+00:00", lines: [line], conflicts: [legacyConflict] };
  const guardedConflict = guard === "new_terminal_reason"
    ? { ...legacyConflict, reason: "conflict_terminal_evidence" }
    : { ...legacyConflict, can_retain_confirmed: false, resolution_blocked_reason: "terminal_evidence_requires_reconciliation" };
  const guardedView = { ...earlierView, conflicts: [guardedConflict] };
  const makeData = (snapshot) => makeOverview({ can_manage: true, accounts: [account], orders: [snapshot], component_preview: {
    requirements: [], excluded_conflicted_orders: 1, unknown_lines: 0, excluded_platform_lines: 0,
    unproven_fulfillment_lines: 0, synthetic: true, stock_effect: false,
  } });
  overviewGet.mockResolvedValueOnce({ data: makeData(earlierView) }).mockResolvedValue({ data: makeData(guardedView) });
  await render();
  const reviewerNote = "سبب مكتوب سابقًا لا يبيح إسقاط دليل الإلغاء أو المرتجع";
  await setValue('[data-testid="review-note"]', reviewerNote);
  expect(host.querySelector('[data-testid="review-resolve"]').disabled).toBe(false);
  await click('.marketplace-header button');
  const warning = host.querySelector('[data-testid="terminal-reconciliation-required"]');
  expect(warning.textContent).toContain("يلزم دليل مطابقة معتمد");
  expect(warning.textContent).toContain("استبعاد الطلب من احتياج المكونات");
  expect(host.querySelector('[data-testid="review-note"]').value).toBe(reviewerNote);
  expect(host.querySelector('[data-testid="review-note"]').disabled).toBe(true);
  expect(host.querySelector('[data-testid="review-resolve"]').disabled).toBe(true);
  const evidence = host.querySelector('[data-testid="conflict-candidate"]');
  expect(evidence.textContent).toContain("synthetic-event-regression");
  expect(evidence.textContent).toContain("SYNTHETIC-SKU-A");
  expect(evidence.textContent).toContain(`الملغي: ${candidateCancelled}`);
  expect(evidence.textContent).toContain(`المرتجع: ${candidateReturned}`);
  expect(evidence.textContent).toContain(`المشحون: ${candidateShipped}`);
  expect(host.querySelector('[data-testid="order-review-required"]')).not.toBeNull();
  expect(host.querySelector('[data-testid="excluded-conflicted-orders"]').textContent).toContain("1");
  expect(host.querySelectorAll('.marketplace-component-requirements li')).toHaveLength(0);
  await act(async () => host.querySelector('[data-testid="review-form"]').dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));
  expect(api.post).not.toHaveBeenCalled();
  expect(host.querySelector('[data-testid="resolved-conflicts"]')).toBeNull();
});
