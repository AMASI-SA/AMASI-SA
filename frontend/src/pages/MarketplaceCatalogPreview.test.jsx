import React, { act } from "react";
import { createRoot } from "react-dom/client";

jest.mock("../lib/api", () => ({ get: jest.fn(), post: jest.fn() }));
import api from "../lib/api";
import MarketplaceCatalogPreview from "./MarketplaceCatalogPreview";

const CHANNELS = ["amazon_sa", "noon_ksa", "trendyol_ksa"];
const SOURCES = {
  amazon_sa: "https://developer-docs.amazon/sp-api/docs/store-identifiers",
  noon_ksa: "https://noon-docs.noonpartners.dev/docs/content/content-api.md",
  trendyol_ksa: "https://developers.trendyol.com/v3.0/docs/5-regions-and-store-front-codes",
};
function plan(channel, product, action) {
  const bundle = product === "synthetic-bundle";
  const desired = { sku: `SYNTHETIC-${product}-${channel}`, variant_id: "synthetic-blue", options: [{ name: "اللون", value: "أزرق" }], category_id: "synthetic-category", brand: "synthetic-brand",
    title: bundle ? "طقم اصطناعي بمكوّن مشترك" : "منتج منفرد اصطناعي", description: "وصف تجريبي خاص بهذه القناة.", images: ["https://synthetic.invalid/catalog/blue-front.jpg", "https://synthetic.invalid/catalog/blue-back.jpg"],
    price: { amount: bundle ? "45.00" : channel === "noon_ksa" ? "26.00" : channel === "trendyol_ksa" ? "28.00" : "24.00", currency: "SAR" }, identifier: { type: channel === "trendyol_ksa" ? "barcode" : bundle && channel === "amazon_sa" ? "exemption" : "gtin", value: bundle && channel === "amazon_sa" ? null : "SYNTHETIC-IDENTIFIER", evidence_id: "SYNTHETIC-IDENTIFIER-EVIDENCE" },
    attributes: { color: "أزرق" }, provider_fields: { storefront: "SA" }, quantity: 1 };
  const requirements = ["sku_variant", "category", "title", "description", "brand", "images", "price", "identifier", "category_attributes", "availability", "existing_listing", "provider_fields"].map((field) => ({ field, status: "proved_synthetic", evidence: ["synthetic_scoped_evidence"] }));
  const before = { ...desired, price: { amount: "20.00", currency: "SAR" } };
  const value = { identity: { channel, seller_id: "synthetic-seller", product_id: product, sku: desired.sku, variant_id: desired.variant_id, options: desired.options }, action, intended_action: action, status: action === "held" ? "held" : "proved_synthetic",
    desired, existing: action === "create" || action === "held" ? null : action === "unchanged" ? { ...desired } : before,
    diff: action === "unchanged" ? [] : action === "create" ? [{ field: "title", before: null, after: desired.title }, { field: "price", before: null, after: desired.price }]
      : [{ field: "price", before: before.price, after: desired.price }],
    requirements, evidence: [], blockers: [], synthetic: true, operational_effect: false, authorization_proven: false, sendable: false,
    contract: { version: "synthetic-public-reference", country: "SA", schema_status: "unproven", authorization_status: "unproven", sources: [{ url: SOURCES[channel], title: "مرجع رسمي لنطاق السعودية", version: "public_reference", country_evidence: "official_sa_reference" }], unproven_fields: ["seller_category_attributes"] },
  };
  if (action === "held") {
    value.intended_action = "update"; value.desired = { ...desired, category_id: null, images: null, price: null, quantity: null };
    value.blockers = ["catalog_category_unknown", "catalog_images_unproven", "catalog_price_unproven", "catalog_existing_listing_unproven"];
    value.requirements = requirements.map((requirement) => ["category", "images", "price", "availability", "existing_listing"].includes(requirement.field) ? { ...requirement, status: "unknown", evidence: [] } : requirement);
  }
  return value;
}
function result() {
  return { mode: "synthetic_catalog_preview", contract_version: "synthetic-catalog-v1", synthetic: true, operational_effect: false, authorization_proven: false,
    effects: { salla: 0, erp: 0, qoyod: 0, inventory: 0, financial: 0 }, can_manage: false,
    cases: ["create", "update", "unchanged", "held", "channel_failure"].map((id) => ({ id, title: "عنوان العينة", source_unchanged: true,
      source: { source: "synthetic_shared_net_atp", generation: "synthetic-one-net-source", already_net: true, safety_stock_applied: true, read_count: 1, allocation_effect: false,
        products: [{ product_id: "synthetic-single", kind: "single", components: [{ component_sku: "SYNTHETIC-SHARED", units_per_product: 1 }] },
          { product_id: "synthetic-bundle", kind: "bundle", components: [{ component_sku: "SYNTHETIC-SHARED", units_per_product: 1 }, { component_sku: "SYNTHETIC-EXTRA", units_per_product: 1 }] }],
        resources: [{ component_sku: "SYNTHETIC-SHARED", net_available_after_safety: 1, proposed_offer_units: id === "held" ? 0 : 1, remaining_units: id === "held" ? 1 : 0 },
          { component_sku: "SYNTHETIC-UNKNOWN", net_available_after_safety: null, proposed_offer_units: 0, remaining_units: null }] },
      channels: CHANNELS.map((channel) => id === "channel_failure" && channel === "noon_ksa" ? { channel, status: "error", error_code: "Bearer SYNTHETIC-PRIVATE-CHANNEL-DETAIL", blockers: ["catalog_channel_unavailable"], drafts: [] }
        : { channel, status: "ok", error_code: null, blockers: [], drafts: [plan(channel, "synthetic-single", id === "channel_failure" ? "create" : id), plan(channel, "synthetic-bundle", id === "channel_failure" ? "create" : id)] }),
      replay: { same_identities: true, no_duplicate_drafts: true, applied_drafts_before: id === "held" ? 0 : id === "channel_failure" ? 4 : 6, applied_drafts_after: id === "held" ? 0 : id === "channel_failure" ? 4 : 6 },
    })), release_blockers: ["catalog_native_schema_and_grants_unproven", "seller_category_attributes"],
  };
}
const noonCost = (amount) => ({ known: amount !== null, amount, currency: "SAR" });
function noonDemo() {
  const flags = () => ({ synthetic: true, operational_effect: false, authorization_proven: false, effects: { salla: 0, erp: 0, qoyod: 0, inventory: 0, financial: 0 } });
  const shipment = (shipment_id, method, default_revision, fee, fulfillment = "merchant") => ({ shipment_id, fulfillment, method_snapshot: { method, default_revision }, shipment_fee: noonCost(fee), duplicate_records: 0 });
  const batch = (transport, fees, total, isolated = false) => ({ batch_id: "SYNTHETIC-BATCH", status: isolated ? "isolated_platform" : total === null ? "held" : "proved_synthetic",
    transport_cost: { ...noonCost(transport), counted_once: transport !== null }, shipment_fees: noonCost(fees), total_cost: noonCost(total), duplicate_batch_records: 1, excluded_platform_shipments: isolated ? ["SYNTHETIC-PLATFORM"] : [] });
  const scenarios = ["visible_only", "saved_not_eligible", "eligible_without_fbpi", "default_snapshot", "batch_cost_once", "unknown_trip_cost", "platform_isolated"].map((id) => {
    const preview = { mode: "synthetic_noon_handover_preview", contract_version: "synthetic-noon-handover-v1", ...flags(),
      stages: { handover_visibility: { proof: "proved_synthetic", visible_methods: ["drop_off", "pickup"] }, saved_default: { proof: "proved_synthetic", method: "drop_off", revision: 1 },
        selling_eligibility: { proof: "proved_synthetic", eligible: true }, fbpi_authorization: { proof: "proved_synthetic", authorized: true } },
      shipments: [], batches: [], summary: { trip_count: null, total_cost: null, shipment_fee_total: null, transport_total: null, currency: "SAR", excluded_platform_shipments: 0 }, blockers: [] };
    if (id === "visible_only") {
      preview.stages.saved_default = { proof: "unproven", method: null, revision: null };
      preview.stages.selling_eligibility = { proof: "unproven", eligible: null };
    }
    if (id === "saved_not_eligible") preview.stages.selling_eligibility.eligible = false;
    if (["visible_only", "saved_not_eligible", "eligible_without_fbpi"].includes(id)) preview.stages.fbpi_authorization = { proof: "unproven", authorized: null };
    if (id === "default_snapshot") {
      preview.stages.saved_default = { proof: "proved_synthetic", method: "pickup", revision: 2 };
      preview.shipments = [shipment("SYNTHETIC-OLD", "drop_off", 1, "2.50"), shipment("SYNTHETIC-NEW", "pickup", 2, null)];
      preview.batches = [batch("10.00", "2.50", "12.50"), batch(null, null, null)];
    }
    if (id === "batch_cost_once") {
      preview.shipments = [shipment("SYNTHETIC-ONE", "drop_off", 1, "2.50"), shipment("SYNTHETIC-TWO", "drop_off", 1, "3.50")];
      preview.batches = [batch("10.00", "6.00", "16.00")];
      preview.summary = { trip_count: 1, total_cost: "16.00", shipment_fee_total: "6.00", transport_total: "10.00", currency: "SAR", excluded_platform_shipments: 0 };
    }
    if (id === "unknown_trip_cost") {
      preview.shipments = [shipment("SYNTHETIC-ONE", "drop_off", 1, "2.50")]; preview.batches = [batch(null, "2.50", null)];
      preview.summary.shipment_fee_total = "2.50"; preview.summary.trip_count = 1;
    }
    if (id === "platform_isolated") {
      preview.shipments = [shipment("SYNTHETIC-PLATFORM", "platform", null, null, "platform")]; preview.batches = [batch(null, null, null, true)]; preview.summary.excluded_platform_shipments = 1;
    }
    return { id, title: "SYNTHETIC-PRIVATE-TITLE-DO-NOT-RENDER", preview };
  });
  return { mode: "synthetic_noon_handover_demo", contract_version: "synthetic-noon-handover-v1", ...flags(), scenarios, release_blockers: ["real_fbpi_permission_unproven"] };
}
let host, root;
beforeEach(() => {
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  jest.clearAllMocks(); api.get.mockReset(); api.post.mockReset(); api.get.mockResolvedValue({ data: result() });
  host = document.createElement("div"); document.body.appendChild(host); root = createRoot(host);
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); globalThis.IS_REACT_ACT_ENVIRONMENT = false; });
const show = () => act(async () => root.render(<MarketplaceCatalogPreview />));
const load = () => act(async () => host.querySelector('[data-testid="catalog-preview-load"]').click());

test("read-only viewers explicitly load one fixed GET without inputs, image requests or POST", async () => {
  await show();
  expect(api.get).not.toHaveBeenCalled(); expect(api.post).not.toHaveBeenCalled();
  expect(host.querySelector("input,textarea,select,img,iframe,video,audio,source")).toBeNull();
  expect(host.querySelector('[data-testid="marketplace-catalog-preview"]').getAttribute("dir")).toBe("rtl");
  let finish;
  api.get.mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
  await act(async () => { const button = host.querySelector('[data-testid="catalog-preview-load"]'); button.click(); button.click(); });
  expect(api.get).toHaveBeenCalledTimes(1); expect(api.get.mock.calls[0][0]).toBe("/marketplace-hub/catalog/preview");
  expect(api.get.mock.calls[0][1]).toEqual({ signal: expect.any(AbortSignal), timeout: 20000 });
  await act(async () => finish({ data: result() }));
  expect(host.querySelector('[data-testid="catalog-preview-result"]')).not.toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

test("one already-net source and its unknown quantities stay separate from six channel drafts and text-only images", async () => {
  await show(); await load();
  expect(host.querySelectorAll('[data-testid="catalog-shared-source"]').length).toBe(1);
  expect(host.querySelector('[data-testid="catalog-source-product-synthetic-single"]').textContent).toContain("منتج منفرد");
  expect(host.querySelector('[data-testid="catalog-source-product-synthetic-bundle"]').textContent).toContain("طقم");
  for (const product of ["synthetic-single", "synthetic-bundle"]) expect(host.querySelector(`[data-testid="catalog-source-product-${product}"]`).textContent).toContain("SYNTHETIC-SHARED × 1");
  const shared = host.querySelector('[data-testid="catalog-resource-SYNTHETIC-SHARED"]');
  expect(shared.querySelector('[data-field="net-available"]').textContent).toBe("1");
  expect(shared.querySelector('[data-field="proposed"]').textContent).toBe("1"); expect(shared.querySelector('[data-field="remaining"]').textContent).toBe("0");
  const unknown = host.querySelector('[data-testid="catalog-resource-SYNTHETIC-UNKNOWN"]');
  expect(unknown.querySelector('[data-field="net-available"]').textContent).toBe("غير معروف");
  expect(unknown.querySelector('[data-field="remaining"]').textContent).toBe("غير معروف");
  expect(host.textContent).toContain("لا يُخصم الأمان ثانية"); expect(host.textContent).toContain("لا تُجمع أرصدة سلة وERP");
  expect(host.textContent).toContain("اقتراحات داخل الحالة؛ ليست حجوزات");
  expect(host.querySelectorAll('[data-testid^="catalog-draft-"]').length).toBe(6);
  expect(host.querySelector('[data-testid="catalog-channel-noon_ksa"] [data-field="price"]').textContent).toBe("26.00 SAR");
  expect(host.querySelector('[data-testid="catalog-channel-trendyol_ksa"] [data-field="price"]').textContent).toBe("28.00 SAR");
  const amazon = host.querySelector('[data-testid="catalog-channel-amazon_sa"]');
  expect(amazon.querySelector('[data-testid="catalog-draft-synthetic-single"] [data-field="identifier-type"]').textContent).toBe("GTIN");
  expect(amazon.querySelector('[data-testid="catalog-draft-synthetic-bundle"] [data-field="identifier-type"]').textContent).toBe("إعفاء من المعرّف");
  expect(amazon.querySelector('[data-testid="catalog-draft-synthetic-bundle"] [data-field="identifier-value"]').textContent).toBe("لا ينطبق؛ إعفاء اصطناعي");
  expect(host.querySelector('[data-testid="catalog-channel-trendyol_ksa"] [data-field="identifier-type"]').textContent).toContain("لا يُفترض أنه GTIN");
  const content = amazon.querySelector(".marketplace-catalog-content");
  await act(async () => content.querySelector("summary").click());
  expect(content.textContent).toContain("https://synthetic.invalid/catalog/blue-front.jpg");
  expect(host.querySelector("img, [src], [srcset], [style*='url(']")).toBeNull();
  const contract = amazon.querySelector(".marketplace-catalog-contract");
  await act(async () => contract.querySelector("summary").click());
  expect(contract.querySelector("a").getAttribute("href")).toBe(SOURCES.amazon_sa);
  expect(contract.textContent).toContain("مخطط الحساب السعودي وصلاحية النشر غير مثبتين");
  expect(api.get).toHaveBeenCalledTimes(1); expect(api.post).not.toHaveBeenCalled();
});

test("case comparison is local, distinguishes create/update/unchanged diffs and replaces replayed drafts", async () => {
  await show(); await load();
  const initial = host.querySelector('[data-testid="catalog-channel-amazon_sa"]');
  expect(initial.querySelector('[data-field="action"]').textContent).toContain("إنشاء مقترح");
  expect(initial.querySelector('[data-field="existing"]').textContent).toBe("ثبت عدم وجودها في العينة");
  expect(initial.querySelector(".marketplace-catalog-diffs").textContent).toContain("غير موجود في العينة");
  await act(async () => host.querySelector('[data-testid="catalog-case-update"]').click());
  const update = host.querySelector('[data-testid="catalog-channel-amazon_sa"]');
  expect(update.querySelector('[data-field="action"]').textContent).toContain("تحديث مقترح");
  expect(update.querySelector(".marketplace-catalog-diffs").textContent).toContain("20.00 SAR");
  expect(update.querySelector(".marketplace-catalog-diffs").textContent).toContain("24.00 SAR");
  await act(async () => host.querySelector('[data-testid="catalog-case-unchanged"]').click());
  expect(host.querySelector('[data-testid="catalog-channel-amazon_sa"] .marketplace-catalog-diffs').textContent).toContain("لا فروق في الحقول المثبتة بالعينة");
  expect(api.get).toHaveBeenCalledTimes(1);
  await load();
  expect(host.querySelectorAll('[data-testid^="catalog-draft-"]').length).toBe(6); expect(api.get).toHaveBeenCalledTimes(2);
  expect(host.textContent).toContain("هويات المسودات ثابتة دون قوائم مكررة"); expect(api.post).not.toHaveBeenCalled();
});

test("held category, images, price, quantity and existing listing remain unknown with explicit reasons", async () => {
  await show(); await load(); await act(async () => host.querySelector('[data-testid="catalog-case-held"]').click());
  const draft = host.querySelector('[data-testid="catalog-channel-amazon_sa"] [data-testid="catalog-draft-synthetic-single"]');
  expect(draft.querySelector('[data-field="action"]').textContent).toContain("معلّقة");
  for (const field of ["category", "price", "quantity", "existing"]) expect(draft.querySelector(`[data-field="${field}"]`).textContent).toBe("غير معروف");
  expect(draft.querySelector('[data-field="images"]').textContent).toBe("غير معروف");
  expect(draft.textContent).toContain("فئة المنتج غير معروفة"); expect(draft.textContent).toContain("السعر أو العملة غير مثبتين");
  const requirements = draft.querySelector(".marketplace-catalog-requirements");
  await act(async () => requirements.querySelector("summary").click());
  expect(requirements.textContent).toContain("الفئة: غير معروف"); expect(requirements.textContent).toContain("المتاح الصافي: غير معروف");
  expect(host.textContent).toContain("الإرسال والنشر الفعلي محجوبان"); expect(api.post).not.toHaveBeenCalled();
});

test("failure of one channel preserves independent drafts and hides raw channel diagnostics", async () => {
  await show(); await load(); await act(async () => host.querySelector('[data-testid="catalog-case-channel_failure"]').click());
  const noon = host.querySelector('[data-testid="catalog-channel-noon_ksa"]');
  expect(noon.textContent).toContain("مسودة هذه القناة غير متاحة");
  expect(noon.querySelector('[data-testid^="catalog-draft-"]')).toBeNull();
  expect(host.querySelectorAll('[data-testid="catalog-channel-amazon_sa"] [data-testid^="catalog-draft-"]').length).toBe(2);
  expect(host.querySelectorAll('[data-testid="catalog-channel-trendyol_ksa"] [data-testid^="catalog-draft-"]').length).toBe(2);
  expect(host.textContent).not.toContain("SYNTHETIC-PRIVATE-CHANNEL-DETAIL"); expect(api.get).toHaveBeenCalledTimes(1);
});

test("existing offers consume the shared net source in unchanged while create alone proposes additional exposure", async () => {
  const data = result();
  for (const id of ["create", "unchanged"]) {
    const item = data.cases.find((candidate) => candidate.id === id), unchanged = id === "unchanged";
    item.source.products[1].components[0].units_per_product = 2;
    item.source.resources = [
      { component_sku: "SYNTHETIC-SHARED", net_available_after_safety: 9, proposed_offer_units: unchanged ? 0 : 9, existing_offer_units: unchanged ? 9 : 0, additional_offer_units: unchanged ? 0 : 9, total_offer_units: 9, remaining_units: 0 },
      { component_sku: "SYNTHETIC-EXTRA", net_available_after_safety: 3, proposed_offer_units: unchanged ? 0 : 3, existing_offer_units: unchanged ? 3 : 0, additional_offer_units: unchanged ? 0 : 3, total_offer_units: 3, remaining_units: 0 },
    ];
    for (const channel of item.channels) for (const draft of channel.drafts) draft.quantity_exposure = {
      theoretical_limit: draft.identity.product_id === "synthetic-bundle" ? 3 : 9, existing_quantity: unchanged ? 1 : 0, requested_quantity: 1, allowed_ceiling: 1, blockers: [],
    };
  }
  api.get.mockResolvedValue({ data }); await show(); await load();
  const shared = () => host.querySelector('[data-testid="catalog-resource-SYNTHETIC-SHARED"]');
  expect(shared().querySelector('[data-field="existing-offers"]').textContent).toBe("0");
  expect(shared().querySelector('[data-field="additional-offers"]').textContent).toBe("9");
  expect(shared().querySelector('[data-field="total-offers"]').textContent).toBe("9");
  await act(async () => host.querySelector('[data-testid="catalog-case-unchanged"]').click());
  expect(shared().querySelector('[data-field="net-available"]').textContent).toBe("9");
  expect(shared().querySelector('[data-field="existing-offers"]').textContent).toBe("9");
  expect(shared().querySelector('[data-field="additional-offers"]').textContent).toBe("0");
  expect(shared().querySelector('[data-field="total-offers"]').textContent).toBe("9");
  expect(shared().querySelector('[data-field="remaining"]').textContent).toBe("0");
  const draft = host.querySelector('[data-testid="catalog-channel-amazon_sa"] [data-testid="catalog-draft-synthetic-single"]');
  expect(draft.querySelector('[data-field="theoretical-limit"]').textContent).toBe("9");
  expect(draft.querySelector('[data-field="existing-quantity"]').textContent).toBe("1");
  expect(draft.querySelector('[data-field="allowed-ceiling"]').textContent).toBe("1");
  expect(draft.textContent).toContain("الحد النظري لكل خيار ليس كمية إضافية لكل قائمة");
  expect(api.get).toHaveBeenCalledTimes(1); expect(api.post).not.toHaveBeenCalled();
});

test("unknown exposure holds the affected increase while price and image differences and independent drafts remain visible", async () => {
  const data = result(), item = data.cases.find((candidate) => candidate.id === "update");
  item.source.resources[0] = { component_sku: "SYNTHETIC-SHARED", net_available_after_safety: 1, proposed_offer_units: 0, existing_offer_units: null, additional_offer_units: 0, total_offer_units: null, remaining_units: null };
  const affected = item.channels[0].drafts[0];
  affected.action = "held"; affected.intended_action = "update"; affected.desired.quantity = null;
  affected.quantity_exposure = { theoretical_limit: 1, existing_quantity: null, requested_quantity: 2, allowed_ceiling: null, blockers: ["catalog_distribution_policy_unproven"] };
  affected.diff.push({ field: "images", before: ["https://synthetic.invalid/catalog/old.jpg"], after: ["https://synthetic.invalid/catalog/new.jpg"] });
  api.get.mockResolvedValue({ data }); await show(); await load(); await act(async () => host.querySelector('[data-testid="catalog-case-update"]').click());
  const shared = host.querySelector('[data-testid="catalog-resource-SYNTHETIC-SHARED"]');
  for (const field of ["existing-offers", "total-offers", "remaining"]) expect(shared.querySelector(`[data-field="${field}"]`).textContent).toBe("غير معروف");
  const draft = host.querySelector('[data-testid="catalog-channel-amazon_sa"] [data-testid="catalog-draft-synthetic-single"]');
  expect(draft.querySelector('[data-field="existing-quantity"]').textContent).toBe("غير معروف");
  expect(draft.querySelector('[data-field="allowed-ceiling"]').textContent).toBe("غير معروف");
  expect(draft.querySelector('[data-field="requested-quantity"]').textContent).toBe("2");
  expect(draft.textContent).toContain("زيادة كمية العرض معلّقة");
  expect(draft.textContent).toContain("سياسة توزيع كميات العروض غير مثبتة؛ لا تُفترض حصص");
  expect(draft.querySelector(".marketplace-catalog-diffs").textContent).toContain("20.00 SAR");
  expect(draft.querySelector(".marketplace-catalog-diffs").textContent).toContain("24.00 SAR");
  expect(draft.querySelector(".marketplace-catalog-diffs").textContent).toContain("https://synthetic.invalid/catalog/new.jpg");
  expect(host.querySelector('[data-testid="catalog-channel-noon_ksa"] [data-field="action"]').textContent).toContain("تحديث مقترح");
  expect(host.querySelector('[data-testid="catalog-channel-trendyol_ksa"] [data-field="action"]').textContent).toContain("تحديث مقترح");
  expect(host.querySelector("img, [src], [srcset]")).toBeNull(); expect(api.get).toHaveBeenCalledTimes(1); expect(api.post).not.toHaveBeenCalled();
});

test("known existing exposure deficit remains signed while missing or invalid remaining amounts stay unknown", async () => {
  const data = result(), shared = data.cases[0].source.resources[0];
  Object.assign(shared, { net_available_after_safety: 1, existing_offer_units: 2, additional_offer_units: 0, proposed_offer_units: 0, total_offer_units: 2, remaining_units: -1 });
  api.get.mockResolvedValue({ data }); await show(); await load();
  const row = () => host.querySelector('[data-testid="catalog-resource-SYNTHETIC-SHARED"]');
  expect(row().querySelector('[data-field="existing-offers"]').textContent).toBe("2");
  expect(row().querySelector('[data-field="total-offers"]').textContent).toBe("2");
  expect(row().querySelector('[data-field="additional-offers"]').textContent).toBe("0");
  expect(row().querySelector('[data-field="remaining"]').textContent).toBe("-1 · عجز معلوم");
  for (const value of [null, "-1", 1.5, Number.MAX_SAFE_INTEGER + 1]) {
    shared.remaining_units = value; await load();
    expect(row().querySelector('[data-field="remaining"]').textContent).toBe("غير معروف");
  }
  expect(api.post).not.toHaveBeenCalled();
});

test("Noon separates method visibility, saved default, selling eligibility and synthetic FBPI proof", async () => {
  api.get.mockResolvedValue({ data: { ...result(), noon_handover: noonDemo() } }); await show(); await load();
  const details = host.querySelector('[data-testid="catalog-noon-handover"]');
  expect(details.open).toBe(false); await act(async () => details.querySelector("summary").click());
  const visible = details.querySelector('[data-testid="catalog-noon-visible_only"]');
  expect(visible.querySelector('[data-field="noon-visibility"]').textContent).toContain("Drop-off");
  expect(visible.querySelector('[data-field="noon-visibility"]').textContent).toContain("Pickup");
  for (const field of ["noon-default", "noon-selling", "noon-fbpi"]) expect(visible.querySelector(`[data-field="${field}"]`).textContent).toBe("غير معروف");
  const saved = details.querySelector('[data-testid="catalog-noon-saved_not_eligible"]');
  expect(saved.querySelector('[data-field="noon-default"]').textContent).toContain("Drop-off");
  expect(saved.querySelector('[data-field="noon-selling"]').textContent).toBe("غير مؤهل في العينة");
  const eligible = details.querySelector('[data-testid="catalog-noon-eligible_without_fbpi"]');
  expect(eligible.querySelector('[data-field="noon-selling"]').textContent).toBe("مؤهل في العينة فقط");
  expect(eligible.querySelector('[data-field="noon-fbpi"]').textContent).toBe("غير معروف");
  expect(details.textContent).toContain("التفويض الفعلي غير مثبت"); expect(details.textContent).not.toContain("SYNTHETIC-PRIVATE-TITLE-DO-NOT-RENDER");
  expect(api.get).toHaveBeenCalledTimes(1); expect(api.post).not.toHaveBeenCalled();
});

test("Noon existing shipment keeps Drop-off revision one after the saved default becomes Pickup revision two", async () => {
  api.get.mockResolvedValue({ data: { ...result(), noon_handover: noonDemo() } }); await show(); await load();
  const snapshot = host.querySelector('[data-testid="catalog-noon-default_snapshot"]');
  expect(snapshot.querySelector('[data-field="noon-default"]').textContent).toContain("Pickup");
  expect(snapshot.querySelector('[data-field="noon-default"]').textContent).toContain("المراجعة 2");
  const old = snapshot.querySelector('[data-testid="catalog-noon-shipment-SYNTHETIC-OLD"]');
  expect(old.textContent).toContain("Drop-off"); expect(old.textContent).toContain("المراجعة 1"); expect(old.textContent).not.toContain("Pickup");
  expect(snapshot.querySelector('[data-testid="catalog-noon-shipment-SYNTHETIC-NEW"]').textContent).toContain("Pickup");
});

test("Noon shows one batch trip, separate parcel fees, unknown total and platform exclusion without recalculating costs", async () => {
  api.get.mockResolvedValue({ data: { ...result(), noon_handover: noonDemo() } }); await show(); await load();
  const once = host.querySelector('[data-testid="catalog-noon-batch_cost_once"]');
  expect(once.querySelectorAll('[data-field="noon-transport"]').length).toBe(1);
  expect(once.querySelector('[data-field="noon-transport"]').textContent).toBe("10.00 SAR");
  expect(once.querySelector('[data-field="noon-shipment-fees"]').textContent).toBe("6.00 SAR");
  expect(once.querySelector('[data-field="noon-batch-total"]').textContent).toBe("16.00 SAR");
  expect(once.querySelector('[data-field="noon-total"]').textContent).toBe("16.00 SAR"); expect(once.textContent).toContain("الرحلة محتسبة مرة واحدة للدفعة");
  expect(once.querySelector('[data-testid="catalog-noon-shipment-SYNTHETIC-ONE"]').textContent).toContain("2.50 SAR");
  expect(once.querySelector('[data-testid="catalog-noon-shipment-SYNTHETIC-TWO"]').textContent).toContain("3.50 SAR");
  const unknown = host.querySelector('[data-testid="catalog-noon-unknown_trip_cost"]');
  for (const field of ["noon-transport", "noon-batch-total", "noon-total"]) expect(unknown.querySelector(`[data-field="${field}"]`).textContent).toBe("غير معروف");
  expect(unknown.querySelector('[data-field="noon-shipment-fees"]').textContent).toBe("2.50 SAR");
  const platform = host.querySelector('[data-testid="catalog-noon-platform_isolated"]');
  expect(platform.textContent).toContain("دفعة المنصة معزولة عن تكاليف البائع"); expect(platform.querySelector('[data-field="noon-total"]').textContent).toBe("غير معروف");
  expect(platform.textContent).toContain("شحنات المنصة المعزولة: 1");
});

test.each(["mode", "missing_flag", "authorization", "financial", "extra_effect", "version", "source", "replay", "nested_operational", "sendable", "noon_operational"])("rejects %s instead of displaying an operational or unproved result", async (mutation) => {
  const data = result();
  if (mutation === "mode") data.mode = "live_catalog";
  if (mutation === "missing_flag") delete data.operational_effect;
  if (mutation === "authorization") data.authorization_proven = true;
  if (mutation === "financial") data.effects.financial = 1;
  if (mutation === "extra_effect") data.effects.external_publish = 1;
  if (mutation === "version") data.contract_version = "unknown-v2";
  if (mutation === "source") data.cases[0].source.already_net = false;
  if (mutation === "replay") data.cases[0].replay.no_duplicate_drafts = false;
  if (mutation === "nested_operational") data.cases[0].channels[0].drafts[0].operational_effect = true;
  if (mutation === "sendable") data.cases[0].channels[0].drafts[0].sendable = true;
  if (mutation === "noon_operational") { data.noon_handover = noonDemo(); data.noon_handover.scenarios[0].preview.operational_effect = true; }
  api.get.mockResolvedValue({ data });
  await show(); await load();
  expect(host.querySelector('[role="alert"]').textContent).toContain("تعذر إثبات عزل معاينة الكتالوج الاصطناعية");
  expect(host.querySelector('[data-testid="catalog-preview-result"]')).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

test.each([401, 403, 503])("%i removes cached results and keeps raw service diagnostics private", async (status) => {
  await show(); await load(); expect(host.querySelector('[data-testid="catalog-preview-result"]')).not.toBeNull();
  api.get.mockRejectedValue({ response: { status, data: { detail: "Bearer SYNTHETIC-PRIVATE-DO-NOT-RENDER" } } });
  await load();
  expect(host.querySelector('[data-testid="catalog-preview-result"]')).toBeNull();
  expect(host.querySelector('[role="alert"]').textContent).toContain(status === 503 ? "تعذر تحميل معاينة الكتالوج الاصطناعية" : "أُزيلت النتيجة السابقة");
  expect(host.textContent).not.toContain("SYNTHETIC-PRIVATE-DO-NOT-RENDER");
  expect(api.get).toHaveBeenCalledTimes(2); expect(api.post).not.toHaveBeenCalled();
});

test("unmount cancels the pending read and discards its late response", async () => {
  let finish;
  api.get.mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
  await show(); await load(); const signal = api.get.mock.calls[0][1].signal;
  await act(async () => root.unmount()); expect(signal.aborted).toBe(true);
  await act(async () => finish({ data: result() })); expect(host.textContent).toBe("");
  root = createRoot(host);
});
