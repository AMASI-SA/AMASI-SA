import React, { act } from "react";
import { createRoot } from "react-dom/client";
import ManualOrderDraft, { manualCartPayload, manualAddressMissingFields, manualRecoveryKey, newManualIntent, validManualReceipt, visibleOption } from "./ManualOrderDraft";
import api from "../lib/api";

jest.mock("../lib/api", () => ({ __esModule: true, default: { get: jest.fn(), post: jest.fn() } }));
global.IS_REACT_ACT_ENVIRONMENT = true;

// Older jsdom does not expose Web Crypto. Supply deterministic bytes ONLY in
// this synthetic test environment; production uses the browser CSPRNG.
const originalCrypto = Object.getOwnPropertyDescriptor(globalThis, "crypto");
beforeEach(() => {
    Object.defineProperty(globalThis, "crypto", {
        configurable: true, value: {
            getRandomValues: bytes => {
                bytes.forEach((_, index) => { bytes[index] = index + 1; });
                return bytes;
            },
        },
    });
});
afterEach(() => {
    if (originalCrypto) Object.defineProperty(globalThis, "crypto", originalCrypto);
    else delete globalThis.crypto;
});

test("secure manual attempt generation fails closed without a CSPRNG", () => {
    expect(() => newManualIntent(null)).toThrow("secure_manual_intent_unavailable");
    expect(() => newManualIntent({})).toThrow("secure_manual_intent_unavailable");
    expect(newManualIntent()).toBe("manual-0102030405060708090a0b0c0d0e0f10");
});

test("only selected active options become canonical per-product values, with exact private text", () => {
    const opt = { option_id: 2, visibility: "on_condition", visibility_condition_type: "=", visibility_condition_option: 1, visibility_condition_value: 11 };
    expect(visibleOption(opt, {1: ["11"]})).toBe(true);
    expect(visibleOption(opt, {1: ["12"]})).toBe(false);
    const product = { product_id: 400, options: [{ option_id: 1 }, opt] };
    expect(manualCartPayload([{ product, quantity: "2", selected: { 1: ["11"], 2: ["نورة"] } }])).toEqual({
        products: [{ identifier_type: "id", identifier: 400, quantity: 2, options: [{ id: 1, value: ["11"] }, { id: 2, value: ["نورة"] }] }],
    });
    expect(manualCartPayload([{ product, quantity: "1", selected: { 1: ["12"], 2: ["stale"] } }]).products[0].options).toEqual([{id: 1, value: ["12"]}]);
});

test("national address completeness never treats empty or invented coordinates as complete", () => {
    const address = { address_line: "شارع تجريبي", street_number: "12", postal_code: "12345",
        short_address: "ABCD1234", building_number: "1234", additional_number: "4321" };
    expect(manualAddressMissingFields(address, "SA")).toEqual(["إحداثيات العنوان الحقيقي"]);
    expect(manualAddressMissingFields({ ...address, geo_lat: "0", geo_lng: "0" }, "SA")).toContain("إحداثيات العنوان الحقيقي");
    expect(manualAddressMissingFields({ ...address, geo_lat: "91", geo_lng: "44" }, "SA")).toContain("إحداثيات العنوان الحقيقي");
    expect(manualAddressMissingFields({ ...address, geo_lat: "24.6", geo_lng: "46.7" }, "SA")).toEqual([]);
    expect(manualAddressMissingFields(address, "QA")).toEqual([]);
});

test("manual wizard starts with local customer fields, five steps and no create action", async () => {
    const host = document.createElement("div");
    const root = createRoot(host);
    const close = jest.fn();
    await act(async () => root.render(<ManualOrderDraft onClose={close} />));
    expect(host.querySelector("[data-testid='manual-order-draft']")).not.toBeNull();
    expect(host.querySelectorAll("ol li")).toHaveLength(5);
    expect(host.textContent).toContain("لا ترسل طلبًا إلى سلة");
    expect(Array.from(host.querySelectorAll("button")).find(b => b.textContent.includes("التالي")).disabled).toBe(true);
    expect(host.querySelector("[data-testid='manual-order-save-disabled']")).toBeNull();
    await act(async () => Array.from(host.querySelectorAll("button")).find(b => b.textContent.includes("إغلاق المسودة")).click());
    expect(close).toHaveBeenCalledTimes(1);
    await act(async () => root.unmount());
});


test("manual bank receipt requires only a supported file and positive displayed amount", () => {
    const file = new File(["synthetic"], "receipt.png", { type: "image/png" });
    expect(validManualReceipt(file, "165.50", "SAR")).toBe(true);
    expect(validManualReceipt(file, "165.50", "")).toBe(true);
    expect(validManualReceipt(file, "0", "SAR")).toBe(false);
    expect(validManualReceipt(null, "165.50", "SAR")).toBe(false);
    expect(validManualReceipt(new File(["x"], "x.svg", { type: "image/svg+xml" }), "165", "SAR")).toBe(false);
});

test.each([
    [true, false, false, undefined, false], [false, false, false, undefined, false],
    [true, true, false, undefined, false], [true, true, true, undefined, false],
    [true, true, false, "Am_5", false], [true, true, false, "Am_5", true],
])("five-step wizard carrier available: %s, owner creation pilot: %s, bank: %s, coupon: %s, omitted binding: %s", async (available, pilot, bank, coupon, dropCoupon) => {
    const host = document.createElement("div");
    document.body.appendChild(host);
    const root = createRoot(host);
    const base = "/orders-v2/assisted-salla/manual-draft";
    const recoveryKey = manualRecoveryKey("synthetic-owner");
    localStorage.removeItem(recoveryKey);
    const selection = { country_code: "SA", country_id: 1, city_id: 2, district_id: 3 };
    const destination = { receiver_country_code: "SA", country_id: 1, city_id: 2, district_id: 3 };
    const product = {
        product_id: 400, name: "هودي تجريبي", source: "salla_product_details",
        can_use_as_final_quote: false, taxed_base_price_sar: "100.00",
        available_quantity: 3,
        options: [
            { option_id: 10, name: "المقاس", type: "select", required: true,
              values: [{ value_id: 11, name: "L", price_delta_sar: "0.00" }] },
            { option_id: 20, name: "اللون", type: "select", required: true,
              values: [{ value_id: 21, name: "أسود", price_delta_sar: "0.00" }] },
            { option_id: 30, name: "الاسم المطبوع", type: "text", required: true, characters_limit: 20, values: [] },
        ],
    };
    api.get.mockReset().mockImplementation(async (path, config) => {
        if (path === base + "/creation-capability") return { data: { manual_creation_enabled: pilot, online_only: true, pricing_mode: "salla_post_create", bank_creation_enabled: bank } };
        if (path.startsWith(base + "/intent/") && path.endsWith("/checkout")) return { data: {
            state: "ready", amount_verified: true, salla_order_id: 90001, reference_id: 80001,
            total_sar: "220.00", checkout_url: "https://checkout.salla.sa/pay/synthetic",
        } };
        if (path.startsWith(base + "/intent/")) return { data: {
            state: bank ? "created_bank_review_pending" : "created_amount_unverified", salla_order_id: 90001, reference_id: 80001, amount_verified: false,
            ...(bank ? { pricing_mode: "salla_bank_review", staff_review_required: true, bank_credit_confirmed: false } : {}),
        } };
        if (path === base + "/countries") return { data: { source: "salla_metadata", items: [
            { id: 1, code: "SA", name: "السعودية" }, { id: 4, code: "QA", name: "قطر" },
        ] } };
        if (path === base + "/cities") {
            const { country_id, country_code } = config.params;
            return { data: { source: "salla_metadata", country_id, country_code, items: country_id === 1 ?
                [{ id: 2, country_id: 1, name: "الرياض" }, { id: 6, country_id: 1, name: "جدة" }] : [{ id: 5, country_id: 4, name: "الدوحة" }] } };
        }
        if (path === base + "/districts") {
            const { country_id, country_code, city_id } = config.params;
            return { data: { source: "salla_metadata", country_id, country_code, city_id, items: [
                { id: 3, city_id: 2, name: "حي تجريبي" }, { id: 7, city_id: 2, name: "حي آخر" },
            ] } };
        }
        if (path === "/products-v2") return { data: { items: [{ salla_product_id: "400", name: "هودي تجريبي", sku: "SYN-1" }] } };
        if (path === base + "/product") return { data: product };
        throw Error("unexpected read");
    });
    api.post.mockReset().mockImplementation(async (path, body) => {
        if (bank && path.endsWith("/receipt")) return { data: {
            state: "receipt_saved_for_review", receipt_ref: "receipt." + "d".repeat(32),
            paid: false, bank_credit_confirmed: false, order_created: false,
        } };
        if (path === base + "/prepare" && pilot) return { data: {
            state: "ready_for_owner_confirmation", intent_id: body.intent_id,
            ...(body.order.discount_code && !dropCoupon ? { discount_code: body.order.discount_code,
                discount_state: "bound_pending_provider_verification" } : {}),
            quote_ref: "quote." + "a".repeat(32), quote_digest: "b".repeat(64), quote_version: 1,
            pricing_mode: bank ? "salla_bank_review" : "salla_post_create", verified_total_sar: null, checkout_url: null,
            ...(bank ? { bank_review_required: true } : {}),
        } };
        if (path === base + "/confirm" && pilot) return { data: {
            state: bank ? "created_bank_review_pending" : "created_amount_unverified", salla_order_id: 90001, reference_id: 80001, amount_confirmed: false,
            ...(bank ? { pricing_mode: "salla_bank_review", bank_credit_confirmed: false } : {}),
        } };
        if (path === base + "/destination") return { data: { destination, destination_verified: true, order_created: false, full_address_verified: false } };
        if (path === base + "/checkout-options") return { data: { destination,
            shipping_companies: available ? [{ shipping_company_id: 6002, name: "سمسا", source: "salla_shipment_history" }] : [],
            shipping_pricing_mode: "salla_post_create", payment_methods: bank ? ["mada", "bank"] : ["mada"],
            shipping_status: available ? "companies_available" : "no_companies",
            shipping_history_verified: true, shipping_provider_read_verified: false, is_final_cart_quote: false, can_create_order: false } };
        if (path === base + "/cart-check") return { data: { catalog_validated: true, can_create_order: false, order_created: false, is_final_cart_quote: false } };
        throw Error("unexpected write");
    });
    const button = (name) => Array.from(host.querySelectorAll("button")).find(b => b.textContent.includes(name));
    const click = async (name) => {
        const b = button(name);
        expect(b).toBeDefined();
        expect(b.disabled).toBe(false);
        await act(async () => b.click());
    };
    const control = (name, scope = host) => {
        const label = Array.from(scope.querySelectorAll("label")).find(l => l.querySelector("span")?.textContent.startsWith(name));
        expect(label).toBeDefined();
        return label.querySelector("input,select");
    };
    const fill = async (name, value, scope = host) => {
        const field = control(name, scope);
        expect(field).not.toBeNull();
        const proto = field.tagName === "SELECT" ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
        await act(async () => {
            Object.getOwnPropertyDescriptor(proto, "value").set.call(field, value);
            field.dispatchEvent(new Event(field.tagName === "SELECT" ? "change" : "input", { bubbles: true }));
        });
    };
    const locationOptions = () => Array.from(host.querySelectorAll("[role=option]"));
    const selectRiyadh = async (withKeyboard = false) => {
        await fill("المدينة", "الر");
        expect(locationOptions().map(item => item.textContent)).toEqual(["الرياض"]);
        if (withKeyboard) {
            for (const key of ["ArrowDown", "Enter"]) {
                await act(async () => control("المدينة").dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true })));
            }
        } else {
            await act(async () => locationOptions()[0].click());
        }
        expect(control("المدينة").value).toBe("الرياض");
    };
    const selectDistrict = async () => {
        await fill("الحي", "تجري");
        expect(locationOptions().map(item => item.textContent)).toEqual(["حي تجريبي"]);
        await act(async () => locationOptions()[0].click());
        expect(control("الحي").value).toBe("حي تجريبي");
    };
    try {
        await act(async () => root.render(<ManualOrderDraft ownerId={pilot ? "synthetic-owner" : undefined} onClose={jest.fn()} />));
        await fill("اسم العميل", "عميل تجريبي");
        await fill("جوال العميل", "0500000000");
        if (pilot) await fill("البريد الإلكتروني", "buyer@example.invalid");
        await click("التالي: عنوان التوصيل");
        expect(control("المدينة").disabled).toBe(true);
        await fill("الدولة", "1");
        await fill("المدينة", "غير مطابقة");
        expect(locationOptions()).toHaveLength(0);
        expect(control("الحي").disabled).toBe(true);
        await selectRiyadh();
        await selectDistrict();
        expect(button("تحقق من المدينة وتابع").disabled).toBe(true);
        await fill("الشارع", "شارع تجريبي");
        expect(button("تحقق من المدينة وتابع").disabled).toBe(false);
        await fill("رقم الشارع", "12");
        await fill("الدولة", "4");
        expect(control("رقم الشارع").value).toBe("");
        expect(control("المدينة").value).toBe("");
        expect(control("الحي").value).toBe("");
        expect(control("الشارع").value).toBe("");
        await fill("المدينة", "الرياض");
        expect(locationOptions()).toHaveLength(0);
        await fill("الدولة", "1");
        await selectRiyadh(true);
        await selectDistrict();
        await fill("الشارع", "شارع تجريبي");
        await fill("الرمز البريدي", "12345");
        if (pilot) {
            await fill("رقم الشارع", "12");
            await fill("العنوان الوطني المختصر", "ABCD1234");
            await fill("رقم المبنى", "1234");
            await fill("الرقم الإضافي", "4321");
            await fill("خط العرض", "24.7");
            await fill("خط الطول", "46.7");
        }
        await click("تحقق من المدينة وتابع");
        await click("جلب خيارات الشحن والدفع");
        expect(host.textContent).toContain("اختر الشركة فقط؛ تكلفة الشحن النهائية من سلة");
        if (available) {
            expect(Array.from(control("شركة الشحن").options).map(o => [o.value, o.textContent])).toEqual([
                ["", "اختر"], ["6002", "سمسا"],
            ]);
            await fill("شركة الشحن", "6002");
        } else {
            expect(host.textContent).toContain("لا توجد شركات شحن محفوظة في الطلبات السابقة لهذه الدولة.");
        }
        await fill("طريقة الدفع", bank ? "bank" : "mada");
        await click("تابع لمعاينة المنتجات");
        await fill("ابحث بالاسم أو SKU", "هودي");
        await click("بحث");
        await click("SYN-1");
        const article = host.querySelector("article");
        await fill("المقاس", "11", article);
        await fill("اللون", "21", article);
        await fill("الاسم المطبوع", "نورة", article);
        await fill("الكمية", "2", article);
        await click("تحقق من الخيارات والمخزون");

        expect(host.textContent).toContain("مراجعة المسودة");
        expect(host.textContent).toContain("الاسم المطبوع: نورة");
        expect(host.textContent).toContain("المقاس: L");
        expect(host.textContent).toContain(available ? "شركة الشحن: سمسا — التكلفة تحددها سلة" : "شركة الشحن غير مختارة");
        expect(host.textContent).toContain("حي تجريبي");
        expect(host.textContent).toContain("الشارع: شارع تجريبي");
        if (pilot) {
            expect(host.querySelector("[data-testid='manual-address-completeness']").textContent).toContain("الحقول الأولية مكتملة");
            if (bank) {
                expect(button("تجهيز الطلب للإنشاء").disabled).toBe(true);
                const file = new File(["synthetic receipt"], "receipt.png", { type: "image/png" });
                const input = control("إرفاق إيصال التحويل");
                await act(async () => {
                    Object.defineProperty(input, "files", { configurable: true, value: [file] });
                    input.dispatchEvent(new Event("change", { bubbles: true }));
                });
                await fill("المبلغ الظاهر في الإيصال", "165.00");
            }
            expect(button("تجهيز الطلب للإنشاء").disabled).toBe(false);
        } else {
            expect(host.querySelector("[data-testid='manual-address-completeness']").textContent).toContain("إحداثيات العنوان الحقيقي");
            expect(host.querySelector("[data-testid='manual-order-save-disabled']").disabled).toBe(true);
        }
        expect(api.post.mock.calls.map(([path, body]) => [path, body])).toEqual([
            [base + "/destination", selection],
            [base + "/checkout-options", { ...selection, postal_code: "12345" }],
            [base + "/cart-check", { products: [{ identifier_type: "id", identifier: 400, quantity: 2, options: [
                { id: 10, value: ["11"] }, { id: 20, value: ["21"] }, { id: 30, value: ["نورة"] },
            ] }] }],
        ]);

        if (pilot) {
            if (coupon) await fill("كود الخصم", coupon);
            await click("تجهيز الطلب للإنشاء");
            if (dropCoupon) {
                expect(host.querySelector("[role='alert']")).not.toBeNull();
                expect(host.querySelector("input[type=checkbox]")).toBeNull();
                expect(api.post.mock.calls.filter(([path]) => path === base + "/confirm")).toHaveLength(0);
                return;
            }
            expect(host.querySelector("[role='alert']")).toBeNull();
            const prepareCall = api.post.mock.calls.find(([path]) => path === base + "/prepare");
            expect(prepareCall).toBeDefined();
            const sentPrepare = prepareCall[1];
            expect(sentPrepare.intent_id).toMatch(/^manual-[0-9a-f]{32}$/);
            expect(sentPrepare.order.discount_code).toBe(coupon);
            expect(sentPrepare.order.courier_id).toBe(6002);
            expect(sentPrepare.order.ship_to.geo_coordinates).toEqual({ lat: 24.7, lng: 46.7 });
            expect(sentPrepare.order.products[0].options[2]).toEqual({ id: 30, value: ["نورة"] });
            expect(sentPrepare.order.shipping_price).toBeUndefined();
            expect(sentPrepare.order.accepted_methods).toEqual([bank ? "bank" : "mada"]);
            if (bank) {
                const upload = api.post.mock.calls.find(([path]) => path.endsWith("/receipt"));
                expect(upload[0]).toBe(base + "/" + sentPrepare.intent_id + "/receipt");
                expect(upload[1]).toBeInstanceOf(File);
                expect(upload[2].headers["X-Mezan-Receipt-Amount"]).toBe("165.00");
            }
            expect(button("حفظ وإنشاء الطلب في سلة").disabled).toBe(true);
            expect(api.post.mock.calls.filter(([path]) => path === base + "/confirm")).toHaveLength(0);
            await act(async () => host.querySelector("input[type=checkbox]").click());
            await click("حفظ وإنشاء الطلب في سلة");
            expect(host.querySelector("[data-testid='manual-order-recovery']")).not.toBeNull();
            expect(localStorage.getItem(recoveryKey)).toBe(sentPrepare.intent_id);
            const confirmed = api.post.mock.calls.filter(([path]) => path === base + "/confirm");
            expect(confirmed).toHaveLength(1);
            expect(confirmed[0][1]).toEqual({
                intent_id: sentPrepare.intent_id, quote_ref: "quote." + "a".repeat(32),
                quote_digest: "b".repeat(64), quote_version: 1, authorize_unpaid_creation: true,
            });
            if (bank) {
                expect(button("قراءة الإجمالي ورابط الدفع")).toBeUndefined();
                expect(host.textContent).toContain("التحويل البنكي بانتظار مراجعة الموظف");
            } else {
                await click("قراءة الإجمالي ورابط الدفع");
                expect(host.querySelector("[data-testid='manual-checkout-ready']").textContent).toContain("220.00");
                expect(host.querySelector("[data-testid='manual-checkout-ready'] a").getAttribute("href")).toBe("https://checkout.salla.sa/pay/synthetic");
            }
            await click("التحقق من حالة المحاولة");
            expect(api.post.mock.calls.filter(([path]) => path === base + "/confirm")).toHaveLength(1);
        } else {
            await click("السابق");
            expect(host.querySelector("[data-testid='manual-order-save-disabled']")).toBeNull();
            expect(control("الاسم المطبوع").value).toBe("نورة");
        }
    } finally {
        await act(async () => root.unmount());
        localStorage.removeItem(recoveryKey);
        host.remove();
    }
});


test("a stored attempt ID resumes recovery instead of opening a new order", async () => {
    const key = manualRecoveryKey("synthetic-owner");
    const id = "manual-" + "e".repeat(32);
    localStorage.setItem(key, id);
    const host = document.createElement("div");
    const root = createRoot(host);
    try {
        api.get.mockReset().mockResolvedValue({ data: { state: "unknown", needs_reconciliation: true } });
        api.post.mockReset();
        await act(async () => root.render(<ManualOrderDraft ownerId="synthetic-owner" onClose={jest.fn()} />));
        expect(host.querySelector("[data-testid='manual-order-recovery']")).not.toBeNull();
        expect(host.querySelector("[data-testid='manual-order-draft']")).toBeNull();
        await act(async () => Array.from(host.querySelectorAll("button")).find(b => b.textContent.includes("التحقق من حالة المحاولة")).click());
        expect(api.get.mock.calls[0][0]).toBe("/orders-v2/assisted-salla/manual-draft/intent/" + id);
        expect(api.post).not.toHaveBeenCalled();
        expect(Array.from(host.querySelectorAll("button")).find(b => b.textContent.includes("إنهاء والعودة")).disabled).toBe(true);
        expect(localStorage.getItem(key)).toBe(id);
    } finally {
        await act(async () => root.unmount());
        localStorage.removeItem(key);
    }
});
