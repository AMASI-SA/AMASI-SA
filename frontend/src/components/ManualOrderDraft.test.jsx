import React, { act } from "react";
import { createRoot } from "react-dom/client";
import ManualOrderDraft, { manualCartPayload, visibleOption } from "./ManualOrderDraft";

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
