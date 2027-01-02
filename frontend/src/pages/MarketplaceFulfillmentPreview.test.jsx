import React, { act } from "react";
import { createRoot } from "react-dom/client";

jest.mock("../lib/api", () => ({ get: jest.fn(), post: jest.fn() }));
import api from "../lib/api";
import MarketplaceFulfillmentPreview from "./MarketplaceFulfillmentPreview";

const zeroEffects = { salla: 0, erp: 0, qoyod: 0, inventory: 0, financial: 0 };
const flags = () => ({ synthetic: true, operational_effect: false, authorization_proven: false, effects: { ...zeroEffects } });
const scope = (id, channel) => ({ channel, seller_id: "synthetic-seller", external_order_id: `SYNTHETIC-${id}`, package_id: `SYNTHETIC-PACKAGE-${id}`, currency: "SAR",
  lines: [{ external_line_id: "SYNTHETIC-LINE", seller_sku: "SYNTHETIC-SKU", variant_id: "synthetic-blue", listing_id: "synthetic-listing",
    options: [{ name: "اللون", value: "أزرق" }], quantity: 2, shipped_quantity: 0, cancelled_quantity: 0, returned_quantity: 0 }],
});
const fulfillment = (context, handoff = "drop_off") => ({ ...flags(), scope: context, status: "proved_synthetic", fulfillment: "merchant",
  handoff: { method: handoff, proof: "proved_synthetic" }, preparation: { known: true, status: "preview_only", remaining_units: 2, lines: [{ external_line_id: "SYNTHETIC-LINE", remaining_units: 2 }] },
  shipping_fee: { known: true, amount: "8.00", currency: "SAR" },
  payment: { method: "prepaid", proof: "proved_synthetic", collectable_amount: null, collected_amount: null, collection_proof: "unproven", currency: "SAR" },
  returns: { status: "none", lines: [], refund_known: true, refund_total: "0.00", currency: "SAR", inventory_restock_proven: false, proposed_restock_units: null },
  label: { proof: "proved_synthetic", reference: "SYNTHETIC-LABEL" }, tracking: { proof: "proved_synthetic", reference: "SYNTHETIC-TRACKING" }, blockers: [],
});
const matchedEffect = (kind, writer, amount) => ({ effect_id: `SYNTHETIC-${kind}`, kind, writer, status: "matched", amount,
  counted_once: true, observed_systems: ["salla", "erp", "qoyod"], duplicate_observations: 2,
});
const settlement = (context) => ({ ...flags(), scope: context, status: "proved_synthetic", known: true, currency: "SAR",
  gross: "100.00", deductions: "8.00", refunds: "0.00", net: "92.00", bank_match: "unproven",
  matched_effects: [matchedEffect("invoice", "erp", "100.00"), matchedEffect("deduction", "qoyod", "8.00")], conflicts: [], blockers: [],
});
function result() {
  const values = [
    ["merchant_drop_off", "amazon_sa"], ["merchant_pickup_cod", "noon_ksa"], ["platform_fulfilled", "trendyol_ksa"],
    ["shipping_unknown", "amazon_sa"], ["partial_return", "noon_ksa"], ["settlement_duplicate", "trendyol_ksa"], ["settlement_conflict", "amazon_sa"],
  ].map(([id, channel]) => { const context = scope(id, channel); return { id, channel, status: "proved_synthetic", evidence: ["exact_server_scope", "single_writer_effects_matched"], blockers: [],
    fulfillment: fulfillment(context), settlement: settlement(context) }; });
  const byId = Object.fromEntries(values.map((scenario) => [scenario.id, scenario]));
  byId.merchant_pickup_cod.fulfillment.handoff.method = "pickup";
  byId.merchant_pickup_cod.fulfillment.payment = { method: "cod", proof: "proved_synthetic", collectable_amount: "100.00", collected_amount: null, collection_proof: "unproven", currency: "SAR" };
  byId.merchant_pickup_cod.status = "held"; byId.merchant_pickup_cod.blockers = ["cod_collection_unproven"];
  byId.merchant_pickup_cod.settlement = { ...settlement(byId.merchant_pickup_cod.fulfillment.scope), known: false, net: null, blockers: ["cod_collection_unproven"] };
  const platform = byId.platform_fulfilled;
  platform.status = "isolated_platform"; platform.blockers = ["platform_execution_not_merchant", "platform_settlement_contract_unproven"];
  platform.fulfillment = { ...platform.fulfillment, fulfillment: "platform", status: "isolated_platform", handoff: { method: "platform", proof: "isolated_platform" },
    preparation: { known: false, status: "excluded_platform", remaining_units: null, lines: [] }, shipping_fee: { known: false, amount: null, currency: "SAR" } };
  platform.settlement = { ...platform.settlement, status: "isolated_platform", known: false, gross: null, deductions: null, refunds: null, net: null, matched_effects: [] };
  const unknown = byId.shipping_unknown;
  unknown.status = "held"; unknown.evidence = ["synthetic_order_lifecycle"];
  unknown.blockers = ["approved_fulfillment_scope_missing", "shipping_fee_unproven", "payment_method_unproven"];
  unknown.fulfillment = { ...unknown.fulfillment, fulfillment: "unknown", status: "held", handoff: { method: null, proof: "unproven" },
    preparation: { known: false, status: "held", remaining_units: null, lines: [] }, shipping_fee: { known: false, amount: null, currency: "SAR" },
    payment: { method: "unknown", proof: "unproven", collectable_amount: null, collected_amount: null, collection_proof: "unproven", currency: "SAR" },
    label: { proof: "unproven", reference: null }, tracking: { proof: "unproven", reference: null } };
  unknown.settlement = { ...unknown.settlement, known: false, gross: null, deductions: null, refunds: null, net: null, matched_effects: [] };
  const partial = byId.partial_return;
  partial.fulfillment.preparation.remaining_units = 0;
  partial.fulfillment.scope.lines[0].shipped_quantity = 2; partial.fulfillment.scope.lines[0].returned_quantity = 1;
  partial.fulfillment.returns = { ...partial.fulfillment.returns, status: "partial", refund_total: "50.00", lines: [{ external_line_id: "SYNTHETIC-LINE", returned_quantity: 1, refund_amount: "50.00" }] };
  partial.settlement.refunds = "50.00"; partial.settlement.net = "42.00";
  partial.settlement.matched_effects.push(matchedEffect("refund", "erp", "50.00"));
  const conflict = byId.settlement_conflict;
  conflict.status = "held"; conflict.blockers = ["effect_multiple_writers"];
  conflict.settlement = { ...conflict.settlement, status: "held", known: false, gross: null, deductions: null, refunds: null, net: null,
    matched_effects: [{ ...matchedEffect("deduction", "qoyod", "8.00"), status: "conflicted", counted_once: false }],
    conflicts: [{ effect_id: "SYNTHETIC-deduction", code: "effect_multiple_writers", systems: ["erp", "qoyod"] }], blockers: ["effect_multiple_writers"] };
  return { mode: "synthetic_fulfillment_preview", contract_version: "synthetic-fulfillment-v1", ...flags(), can_manage: false,
    scenarios: values, paths: values.map(({ id, status, evidence, blockers }) => ({ id, status, evidence, blockers })),
    release_blockers: ["official_shipping_permissions_unproven", "production_writer_contract_unapproved", "native_finance_and_bank_match_unproven", "returns_inspection_and_stock_authority_unproven", "live_operational_approval_required"],
  };
}
let host, root;
beforeEach(() => {
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  jest.clearAllMocks(); api.get.mockReset(); api.post.mockReset(); api.get.mockResolvedValue({ data: result() });
  host = document.createElement("div"); document.body.appendChild(host); root = createRoot(host);
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); globalThis.IS_REACT_ACT_ENVIRONMENT = false; });
const show = () => act(async () => root.render(<MarketplaceFulfillmentPreview />));
const load = () => act(async () => host.querySelector('[data-testid="fulfillment-preview-load"]').click());
const card = (id) => host.querySelector(`[data-testid="fulfillment-scenario-${id}"]`);
const field = (element, name) => element.querySelector(`[data-field="${name}"]`).textContent;

test("uses one explicit authenticated GET even for read-only grants, with no live fields or mutating request", async () => {
  await show();
  expect(api.get).not.toHaveBeenCalled(); expect(api.post).not.toHaveBeenCalled();
  expect(host.querySelector("input,textarea,select")).toBeNull();
  expect(host.querySelector('[data-testid="marketplace-fulfillment-preview"]').getAttribute("dir")).toBe("rtl");
  let finish;
  api.get.mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
  await act(async () => { const button = host.querySelector('[data-testid="fulfillment-preview-load"]'); button.click(); button.click(); });
  expect(api.get).toHaveBeenCalledTimes(1);
  expect(api.get.mock.calls[0][0]).toBe("/marketplace-hub/fulfillment/preview");
  expect(api.get.mock.calls[0][1]).toEqual({ signal: expect.any(AbortSignal), timeout: 20000 });
  await act(async () => finish({ data: result() }));
  expect(card("merchant_drop_off")).not.toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

test("keeps Drop-off, Pickup, platform execution and uncollected COD distinct", async () => {
  await show(); await load();
  expect(field(card("merchant_drop_off"), "handoff")).toBe("Drop-off — يسلّم البائع إلى نقطة التسليم");
  const pickup = card("merchant_pickup_cod"), platform = card("platform_fulfilled");
  expect(field(pickup, "handoff")).toBe("Pickup — يستلم الناقل من مستودع البائع");
  expect(field(pickup, "payment")).toContain("الدفع عند الاستلام COD");
  expect(field(pickup, "cod-collectable")).toBe("100.00 SAR");
  expect(field(pickup, "cod-collected")).toBe("غير معروف");
  expect(field(pickup, "net")).toBe("غير معروف");
  expect(field(platform, "handoff")).toContain("معزول عن تجهيز البائع");
  expect(field(platform, "preparation")).toContain("غير معروف");
  expect(field(platform, "preparation")).not.toContain("0");
  expect(field(platform, "shipping-fee")).toBe("غير معروف");
  expect(field(card("merchant_drop_off"), "label")).toContain("مرجع اصطناعي فقط");
  expect(host.querySelector("a, [download]")).toBeNull();
});

test("unproved native-only shipping, payment and fees stay unknown rather than zero or activated", async () => {
  await show(); await load();
  const unknown = card("shipping_unknown");
  for (const key of ["fulfillment", "handoff", "preparation", "shipping-fee", "payment", "cod-collectable", "cod-collected", "label", "tracking", "gross", "deductions", "refunds", "net"]) {
    expect(field(unknown, key)).toBe("غير معروف");
  }
  const reasons = unknown.querySelector(".marketplace-fulfillment-evidence");
  await act(async () => reasons.querySelector("summary").click());
  expect(reasons.textContent).toContain("رسم الشحن غير مثبت؛ لا يُعامل كصفر");
  expect(host.textContent).toContain("لا تثبت المحاكاة جاهزية حساب أو منح قراءة أو شحن رسمية");
});

test("partial returns retain exact order, package and line evidence without proving stock restocking", async () => {
  await show(); await load();
  const partial = card("partial_return");
  expect(field(partial, "return-status")).toBe("مرتجع جزئي");
  expect(field(partial, "return-refund")).toBe("50.00 SAR");
  expect(field(partial, "refunds")).toBe("50.00 SAR");
  expect(field(partial, "net")).toBe("42.00 SAR");
  expect(partial.textContent).toContain("الكمية المقترحة للإدخال: غير معروفة");
  const scopes = partial.querySelectorAll(".marketplace-fulfillment-scope");
  expect(scopes.length).toBe(2);
  await act(async () => scopes.forEach((value) => value.querySelector("summary").click()));
  for (const value of scopes) {
    expect(value.open).toBe(true); expect(value.textContent).toContain("SYNTHETIC-partial_return");
    expect(value.textContent).toContain("SYNTHETIC-PACKAGE-partial_return");
    expect(value.textContent).toContain("SYNTHETIC-LINE"); expect(value.textContent).toContain("المشحون: 2");
    expect(value.textContent).toContain("المرتجع: 1"); expect(value.textContent).toContain("اللون: أزرق");
  }
});

test("invoice and deduction mirrors in Salla, ERP and Qoyod count once while conflicting writers hold only their path", async () => {
  await show(); await load();
  const duplicate = card("settlement_duplicate");
  const rows = duplicate.querySelectorAll('[data-testid="fulfillment-matched-effect"]');
  expect(rows.length).toBe(2);
  for (const row of rows) {
    expect(row.textContent).toContain("سلة · ERP · قيود"); expect(row.textContent).toContain("محسوب مرة واحدة");
    expect(row.lastElementChild.textContent).toBe("2");
  }
  expect(field(duplicate, "gross")).toBe("100.00 SAR"); expect(field(duplicate, "deductions")).toBe("8.00 SAR");
  expect(field(duplicate, "refunds")).toBe("0.00 SAR"); expect(field(duplicate, "net")).toBe("92.00 SAR");
  const conflict = card("settlement_conflict");
  expect(field(conflict, "net")).toBe("غير معروف"); expect(conflict.textContent).toContain("التسوية معلّقة بسبب تعارض الأدلة");
  expect(conflict.textContent).toContain("أكثر من نظام يدّعي كتابة الأثر نفسه"); expect(conflict.textContent).toContain("غير محتسب؛ متعارض");
  expect(host.querySelector('[data-testid="fulfillment-path-settlement_conflict"]').textContent).toContain("معلّق");
  expect(host.querySelectorAll('[data-testid^="fulfillment-path-"]').length).toBe(7);
  expect(host.querySelector('[data-testid="fulfillment-release-blocked"]').textContent).toContain("عقود التكامل والأدوار ومنح الصلاحيات وموافقة المنصات");
  expect(host.textContent).toContain("عقود الكتابة التشغيلية وتوزيع أدوار سلة وERP وقيود لم تُعتمد");
  for (const key of Object.keys(zeroEffects)) expect(host.querySelector(`[data-testid="fulfillment-effect-${key}"]`).textContent).toContain(": 0");
});

test.each(["mode", "version", "missing_flag", "authorization", "financial", "nested_operational", "nested_inventory", "restock"])("rejects %s contract drift instead of displaying a safe or live result", async (mutation) => {
  const data = result();
  if (mutation === "mode") data.mode = "live";
  if (mutation === "version") data.contract_version = "unknown-v2";
  if (mutation === "missing_flag") delete data.operational_effect;
  if (mutation === "authorization") data.authorization_proven = true;
  if (mutation === "financial") data.effects.financial = 1;
  if (mutation === "nested_operational") data.scenarios[0].fulfillment.operational_effect = true;
  if (mutation === "nested_inventory") data.scenarios[0].settlement.effects.inventory = 1;
  if (mutation === "restock") data.scenarios[0].fulfillment.returns.inventory_restock_proven = true;
  api.get.mockResolvedValue({ data });
  await show(); await load();
  expect(host.querySelector('[role="alert"]').textContent).toContain("تعذر إثبات عزل المعاينة الاصطناعية");
  expect(host.querySelector('[data-testid^="fulfillment-scenario-"]')).toBeNull();
  expect(host.querySelector('[data-testid="fulfillment-effect-financial"]')).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

test.each([401, 403, 503])("%i clears previously displayed results and never echoes private diagnostics", async (status) => {
  await show(); await load(); expect(card("merchant_drop_off")).not.toBeNull();
  api.get.mockRejectedValue({ response: { status, data: { detail: "Bearer SYNTHETIC-PRIVATE-DO-NOT-RENDER" } } });
  await load();
  expect(card("merchant_drop_off")).toBeNull();
  expect(host.querySelector('[data-testid="fulfillment-effect-salla"]')).toBeNull();
  expect(host.querySelector('[role="alert"]').textContent).toContain(status === 503 ? "تعذر تحميل المعاينة الاصطناعية" : "أُزيلت النتيجة السابقة");
  expect(host.textContent).not.toContain("SYNTHETIC-PRIVATE-DO-NOT-RENDER");
  expect(api.get).toHaveBeenCalledTimes(2); expect(api.post).not.toHaveBeenCalled();
});

test("unmount aborts the pending read and ignores a late response", async () => {
  let finish;
  api.get.mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
  await show(); await load();
  const signal = api.get.mock.calls[0][1].signal;
  await act(async () => root.unmount());
  expect(signal.aborted).toBe(true);
  await act(async () => finish({ data: result() }));
  expect(host.textContent).toBe("");
  root = createRoot(host);
});
