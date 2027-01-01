import React, { act } from "react";
import { createRoot } from "react-dom/client";

jest.mock("../lib/api", () => ({ get: jest.fn(), post: jest.fn() }));
import api from "../lib/api";
import MarketplaceProposalLab from "./MarketplaceProposalLab";

const effects = { salla: 0, erp: 0, qoyod: 0, inventory: 0, financial: 0 };
const baseOrders = [
  { channel: "amazon_sa", seller_id: "synthetic-seller", external_order_id: "SYNTHETIC-SINGLE", match_status: "matched", proposal_status: "allocated", hold_reasons: [], claim_demands: [{ component_sku: "SYNTHETIC-SHARED", required_units: 1 }] },
  { channel: "noon_ksa", seller_id: "synthetic-seller", external_order_id: "SYNTHETIC-KIT", match_status: "matched", proposal_status: "held", hold_reasons: ["insufficient_proposal_capacity"], claim_demands: [] },
];
const pool = (proposed, orders = baseOrders) => ({ mode: "synthetic_proposal", operational_effect: false, effects,
  pool_id: "synthetic_shared_last_piece_v1", source_generation: "synthetic-shared-balance-v1", orders,
  resources: [{ component_sku: "SYNTHETIC-SHARED", source_available: 1, proposed_units: proposed, remaining_units: 1 - proposed },
    { component_sku: "SYNTHETIC-UNPROVEN", source_available: null, proposed_units: 0, remaining_units: null }],
});
const result = () => ({ mode: "synthetic_proposal_lab", synthetic: true, operational_effect: false, effects, can_manage: true,
  initial: pool(1), after_duplicate: pool(1), after_partial_cancel: pool(0), after_retry: pool(1), readonly_evidence_unchanged: true,
  journeys: [
    { channel: "amazon_sa", operational_effect: false, orders: [{ external_order_id: "SYNTHETIC-SINGLE", match_status: "matched", hold_reasons: [], matching: [{ mezan_product_id: "synthetic-single", mezan_variant_id: "synthetic-blue" }], impact: { shipping: { known: false }, settlement: { known: false } } }] },
    { channel: "noon_ksa", operational_effect: false, orders: [{ external_order_id: "SYNTHETIC-KIT", match_status: "matched", hold_reasons: [], matching: [{ mezan_product_id: "synthetic-kit", mezan_variant_id: "synthetic-blue" }, { mezan_product_id: "synthetic-kit", mezan_variant_id: "synthetic-red" }], impact: { shipping: { known: true }, settlement: { known: false } } }] },
    { channel: "trendyol_ksa", operational_effect: false, orders: [{ external_order_id: "SYNTHETIC-PLATFORM", match_status: "excluded_platform", hold_reasons: ["platform_inventory_excluded"], matching: [], impact: { shipping: { known: false }, settlement: { known: false } } }] },
  ],
});
let host, root;
beforeEach(() => {
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  jest.clearAllMocks(); api.post.mockReset(); api.get.mockReset();
  api.post.mockResolvedValue({ data: result() });
  api.get.mockResolvedValue({ data: { mode: "synthetic_proposal_lab", result: null, can_manage: false } });
  host = document.createElement("div"); document.body.appendChild(host); root = createRoot(host);
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); globalThis.IS_REACT_ACT_ENVIRONMENT = false; });
const show = (writable = true) => act(async () => root.render(<MarketplaceProposalLab writable={writable} />));
const click = (selector) => act(async () => host.querySelector(selector).click());

test("journey shows deduplicated listed units and money together without calling them an allocation or settlement", async () => {
  const data = result();
  data.journeys[0].summary = { order_count: 1, duplicate_records: 2, units: 2, listed_gross: "24.00", currency: "SAR",
    known_units_subtotal: 2, known_listed_gross_subtotal: "24.00", unknown_orders: 0, held_orders: 0 };
  api.post.mockResolvedValue({ data });
  await show(); await click('[data-testid="proposal-lab-run"]');
  const summary = host.querySelector('[data-testid="proposal-journey-amazon_sa-summary"]');
  expect(summary.textContent).toContain("إجمالي الوحدات المدرجة: 2");
  expect(summary.textContent).toContain("إجمالي المبلغ المدرج: 24.00 SAR");
  expect(summary.textContent).toContain("السجلات المكررة المستبعدة: 2");
  expect(summary.textContent).toContain("لا يمثل رصيدًا أو تسوية");
});

test("ambiguous journey totals stay unknown while independent proved subtotals remain labelled partial", async () => {
  const data = result();
  data.journeys[0].summary = { order_count: 2, duplicate_records: 1, units: null, listed_gross: null, currency: "SAR",
    known_units_subtotal: 1, known_listed_gross_subtotal: "12.00", unknown_orders: 1, held_orders: 1 };
  data.journeys[0].orders[0].match_status = "held";
  data.journeys[0].orders[0].hold_reasons = ["native_identity_conflict"];
  api.post.mockResolvedValue({ data });
  await show(); await click('[data-testid="proposal-lab-run"]');
  const summary = host.querySelector('[data-testid="proposal-journey-amazon_sa-summary"]');
  expect(summary.textContent).toContain("إجمالي الوحدات المدرجة: غير معروف");
  expect(summary.textContent).toContain("إجمالي المبلغ المدرج: غير معروف");
  expect(summary.textContent).toContain("الجزء المثبت فقط: 1 وحدة · 12.00 SAR");
  expect(summary.textContent).not.toContain("إجمالي المبلغ المدرج: 0");
  expect(host.textContent).toContain("تعارض بين لقطات الصفحات لنفس الطلب");
});

test("runs only the fixed synthetic fixture once and renders resource, journey and step evidence", async () => {
  await show();
  expect(api.get).not.toHaveBeenCalled();
  expect(api.post).not.toHaveBeenCalled();
  expect(host.querySelector("input,textarea,select")).toBeNull();
  let finish;
  api.post.mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
  await act(async () => { const button = host.querySelector('[data-testid="proposal-lab-run"]'); button.click(); button.click(); });
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post.mock.calls[0][0]).toBe("/marketplace-hub/proposals/demo");
  expect(api.post.mock.calls[0][1]).toEqual({});
  await act(async () => finish({ data: result() }));
  expect(host.textContent).toContain("رصيد اصطناعي واحد");
  const initial = host.querySelector('[data-testid="proposal-step-initial"]');
  const resource = initial.querySelector('[data-testid="proposal-resource-SYNTHETIC-SHARED"]');
  expect(resource.querySelector('[data-field="available"]').textContent).toBe("1");
  expect(resource.querySelector('[data-field="proposed"]').textContent).toBe("1");
  expect(resource.querySelector('[data-field="remaining"]').textContent).toBe("0");
  expect(initial.querySelector('[data-testid="proposal-resource-SYNTHETIC-UNPROVEN"] [data-field="available"]').textContent).toBe("غير معروف");
  expect(host.querySelector('[data-testid="proposal-step-after_duplicate"]')).not.toBeNull();
  expect(host.querySelector('[data-testid="proposal-step-after_partial_cancel"] [data-field="remaining"]').textContent).toBe("1");
  expect(host.querySelector('[data-testid="proposal-step-after_retry"] [data-field="remaining"]').textContent).toBe("0");
  expect(initial.textContent).toContain("الرصيد الاصطناعي لا يكفي");
  const noon = host.querySelector('[data-testid="proposal-journey-noon_ksa"]');
  expect(noon.textContent).toContain("synthetic-blue");
  expect(noon.textContent).toContain("synthetic-red");
  expect(noon.textContent).toContain("الشحن: معروف");
  expect(noon.textContent).toContain("التسوية: غير معروف");
  expect(host.querySelector('[data-testid="proposal-journey-trendyol_ksa"]').textContent).toContain("مستودع المنصة");
  expect(host.querySelector('[data-testid="proposal-effect-inventory"]').textContent).toContain("0");
});

test("read-only staging grants can load the saved summary without issuing a proposal POST", async () => {
  api.get.mockResolvedValue({ data: { mode: "synthetic_proposal_lab", result: result(), can_manage: false } });
  await show(false);
  expect(host.querySelector('[data-testid="proposal-lab-run"]').disabled).toBe(true);
  await click('[data-testid="proposal-lab-run"]');
  expect(api.post).not.toHaveBeenCalled();
  await click('[data-testid="proposal-lab-load"]');
  expect(api.get.mock.calls[0][0]).toBe("/marketplace-hub/proposals/overview");
  expect(host.querySelector('[data-testid="proposal-step-initial"]')).not.toBeNull();
  expect(host.querySelector('[data-testid="proposal-lab-run"]').disabled).toBe(true);
  expect(api.post).not.toHaveBeenCalled();
});

test("an explicitly empty saved overview remains empty without inventing resource zeroes", async () => {
  await show(false);
  await click('[data-testid="proposal-lab-load"]');
  expect(host.textContent).toContain("لا توجد نتيجة محفوظة بعد");
  expect(host.querySelector('[data-testid="proposal-step-initial"]')).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

test.each(["wrong_mode", "operational_effect", "inventory_effect", "readonly_changed"])("%s blocks the result instead of making a safe-operation claim", async (failure) => {
  const data = result();
  if (failure === "wrong_mode") data.mode = "live";
  if (failure === "operational_effect") data.operational_effect = true;
  if (failure === "inventory_effect") data.effects = { ...effects, inventory: 1 };
  if (failure === "readonly_changed") data.readonly_evidence_unchanged = false;
  api.post.mockResolvedValue({ data });
  await show();
  await click('[data-testid="proposal-lab-run"]');
  expect(host.querySelector('[role="alert"]').textContent).toContain("تعذر إثبات عزل نتيجة التجربة");
  expect(host.querySelector('[data-testid="proposal-step-initial"]')).toBeNull();
});

test("errors show a local message without provider diagnostics or credential text", async () => {
  api.post.mockRejectedValue({ response: { status: 503, data: { detail: "Bearer DO-NOT-RENDER-PROVIDER-DETAIL" } } });
  await show();
  await click('[data-testid="proposal-lab-run"]');
  expect(host.querySelector('[role="alert"]').textContent).toContain("تعذر تشغيل التجربة");
  expect(host.textContent).not.toContain("DO-NOT-RENDER-PROVIDER-DETAIL");
  expect(host.querySelector('[data-testid="proposal-step-initial"]')).toBeNull();
});

test("native holds and partial-cancellation evidence stay separate and require explicit isolated journeys", async () => {
  const unproved = result(); delete unproved.journeys[0].operational_effect;
  const data = result();
  data.journeys[0].orders[0].impact.settlement.known = true;
  data.native_only = [{ channel: "noon_ksa", operational_effect: false, orders: [{ external_order_id: "SYNTHETIC-NATIVE-ONLY",
    match_status: "held", hold_reasons: ["lifecycle_unknown", "quantities_incomplete", "status_unproven"],
    impact: { shipping: { known: false }, settlement: { known: false } },
  }] }];
  data.partial_cancellation = { channel: "amazon_sa", operational_effect: false, orders: [{ external_order_id: "SYNTHETIC-PARTIAL-CANCEL",
    match_status: "matched", hold_reasons: [], impact: { shipping: { known: true }, settlement: { known: false } },
  }] };
  api.post.mockResolvedValueOnce({ data: unproved }).mockResolvedValue({ data });
  await show();
  await click('[data-testid="proposal-lab-run"]');
  expect(host.querySelector('[role="alert"]').textContent).toContain("تعذر إثبات عزل نتيجة التجربة");
  expect(host.querySelector('[data-testid="proposal-step-initial"]')).toBeNull();
  await click('[data-testid="proposal-lab-run"]');
  expect(host.querySelector('[data-testid="proposal-journey-amazon_sa"]').textContent).toContain("التسوية: معروف");
  const native = host.querySelector('[data-testid="proposal-native-only"]');
  const cancelled = host.querySelector('[data-testid="proposal-partial-cancellation"]');
  expect(native.open).toBe(false); expect(cancelled.open).toBe(false);
  await act(async () => { native.querySelector("summary").click(); cancelled.querySelector("summary").click(); });
  expect(native.textContent).toContain("كميات السطور غير مكتملة");
  expect(native.textContent).toContain("حالة الطلب غير مثبتة");
  expect(cancelled.textContent).toContain("الأثر المقترح بعد الإلغاء الجزئي");
  expect(cancelled.textContent).toContain("التسوية: غير معروف");
  expect(api.post).toHaveBeenCalledTimes(2);
  expect(api.get).not.toHaveBeenCalled();
});
