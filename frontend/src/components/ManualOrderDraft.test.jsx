import React, { act } from "react";
import { createRoot } from "react-dom/client";
import ManualOrderDraft, { manualCartPayload, manualAddressMissingFields, visibleOption } from "./ManualOrderDraft";
import api from "../lib/api";

jest.mock("../lib/api", () => ({ __esModule: true, default: { get: jest.fn(), post: jest.fn() } }));
global.IS_REACT_ACT_ENVIRONMENT = true;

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


test.each([true, false])("five-step wizard only selects carrier identity and never creates an order (carrier available: %s)", async (available) => {
    const host = document.createElement("div");
    document.body.appendChild(host);
    const root = createRoot(host);
    const base = "/orders-v2/assisted-salla/manual-draft";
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
        if (path === base + "/countries") return { data: { source: "salla_metadata", items: [
            { id: 1, code: "SA", name: "السعودية" }, { id: 4, code: "QA", name: "قطر" },
        ] } };
        if (path === base + "/cities") {
            const { country_id, country_code } = config.params;
            return { data: { source: "salla_metadata", country_id, country_code, items: country_id === 1 ?
                [{ id: 2, country_id: 1, name: "الرياض" }] : [{ id: 5, country_id: 4, name: "الدوحة" }] } };
        }
        if (path === base + "/districts") {
            const { country_id, country_code, city_id } = config.params;
            return { data: { source: "salla_metadata", country_id, country_code, city_id, items: [
                { id: 3, city_id: 2, name: "حي تجريبي" },
            ] } };
        }
        if (path === "/products-v2") return { data: { items: [{ salla_product_id: "400", name: "هودي تجريبي", sku: "SYN-1" }] } };
        if (path === base + "/product") return { data: product };
        throw Error("unexpected read");
    });
    api.post.mockReset().mockImplementation(async (path) => {
        if (path === base + "/destination") return { data: { destination, destination_verified: true, order_created: false, full_address_verified: false } };
        if (path === base + "/checkout-options") return { data: { destination,
            shipping_companies: available ? [{ shipping_company_id: 6002, name: "سمسا", source: "salla_destination_carrier_options" }] : [],
            shipping_pricing_mode: "salla_post_create", payment_methods: ["mada"],
            shipping_status: available ? "companies_available" : "provider_denied",
            shipping_provider_read_verified: available, is_final_cart_quote: false, can_create_order: false } };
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
    try {
        await act(async () => root.render(<ManualOrderDraft onClose={jest.fn()} />));
        await fill("اسم العميل", "عميل تجريبي");
        await fill("جوال العميل", "0500000000");
        await click("التالي: عنوان التوصيل");
        expect(control("المدينة").disabled).toBe(true);
        await fill("الدولة", "1");
        await fill("المدينة", "2");
        await fill("الحي", "3");
        expect(button("تحقق من المدينة وتابع").disabled).toBe(true);
        await fill("الشارع", "شارع تجريبي");
        expect(button("تحقق من المدينة وتابع").disabled).toBe(false);
        await fill("رقم الشارع", "12");
        await fill("الدولة", "4");
        expect(control("رقم الشارع").value).toBe("");
        expect(control("المدينة").value).toBe("");
        expect(control("الحي").value).toBe("");
        expect(control("الشارع").value).toBe("");
        expect(Array.from(control("المدينة").options).map(o => o.textContent)).not.toContain("الرياض");
        await fill("الدولة", "1");
        await fill("المدينة", "2");
        await fill("الحي", "3");
        await fill("الشارع", "شارع تجريبي");
        await fill("الرمز البريدي", "12345");
        await click("تحقق من المدينة وتابع");
        await click("جلب خيارات الشحن والدفع");
        expect(host.textContent).toContain("اختر الشركة فقط؛ تكلفة الشحن النهائية من سلة");
        if (available) {
            expect(Array.from(control("شركة الشحن").options).map(o => [o.value, o.textContent])).toEqual([
                ["", "اختر"], ["6002", "سمسا"],
            ]);
            await fill("شركة الشحن", "6002");
        } else {
            expect(host.textContent).toContain("لم تتوفر شركات شحن موثوقة");
            expect(host.textContent).toContain("رفضت سلة قراءة خيارات الناقل بالتفويض الحالي");
        }
        await fill("طريقة الدفع", "mada");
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
        expect(host.querySelector("[data-testid='manual-address-completeness']").textContent).toContain("إحداثيات العنوان الحقيقي");
        expect(host.querySelector("[data-testid='manual-order-save-disabled']").disabled).toBe(true);
        expect(api.post.mock.calls.map(([path, body]) => [path, body])).toEqual([
            [base + "/destination", selection],
            [base + "/checkout-options", { ...selection, postal_code: "12345" }],
            [base + "/cart-check", { products: [{ identifier_type: "id", identifier: 400, quantity: 2, options: [
                { id: 10, value: ["11"] }, { id: 20, value: ["21"] }, { id: 30, value: ["نورة"] },
            ] }] }],
        ]);

        await click("السابق");
        expect(host.querySelector("[data-testid='manual-order-save-disabled']")).toBeNull();
        expect(control("الاسم المطبوع").value).toBe("نورة");
    } finally {
        await act(async () => root.unmount());
        host.remove();
    }
});
