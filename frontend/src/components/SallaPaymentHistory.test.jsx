import React, { act } from "react";
import { createRoot } from "react-dom/client";
import api from "../lib/api";
import SallaPaymentHistory from "./SallaPaymentHistory";

jest.mock("../lib/api", () => ({ get: jest.fn(), post: jest.fn() }));
const PRIVATE = "synthetic-customer-checkout-do-not-display";
const DIGEST = "a".repeat(64);
function preview() { return { source: "salla_order_history", read_only: true, can_create_order: false,
    currently_active_verified_by_salla: false, complete_catalog: false, history_digest: DIGEST,
    method_candidates: [{ method: "mada", orders_seen: 2 }, { method: "credit_card", orders_seen: 1 }],
    sampled_orders: 3, sample_limit: 500, sample_truncated: false, approved_methods: [] }; }
let host, root;
beforeEach(() => {
    jest.resetAllMocks(); global.IS_REACT_ACT_ENVIRONMENT = true;
    host = document.createElement("div"); document.body.appendChild(host); root = createRoot(host);
    api.get.mockResolvedValue({ data: preview() });
    api.post.mockResolvedValue({ data: { source: "owner_confirmed_salla_order_history", configuration_only: true,
        can_create_order: false, approved_methods: ["credit_card", "mada"] } });
});
afterEach(() => { act(() => root.unmount()); host.remove(); });
function get(name) { return host.querySelector(`[data-testid="salla-payment-history-${name}"]`); }
async function render() { await act(async () => root.render(<SallaPaymentHistory />)); }
async function click(name) { await act(async () => get(name).click()); }
async function read() { await render(); await click("read"); }

test("mount never reads or changes configuration, and an explicit read never approves", async () => {
    await render(); expect(api.get).not.toHaveBeenCalled(); expect(api.post).not.toHaveBeenCalled();
    await click("read");
    expect(api.get).toHaveBeenCalledWith("/salla/payment-history", { signal: expect.any(AbortSignal), timeout: 12000 });
    expect(host.textContent).toContain("مدى · 2 طلب");
    expect(get("approve").disabled).toBe(true);
    expect(api.post).not.toHaveBeenCalled();
});

test("owner confirmation submits only selected codes and the exact preview proof", async () => {
    await read(); await click("confirm"); await click("approve");
    expect(api.post).toHaveBeenCalledTimes(1);
    expect(api.post).toHaveBeenCalledWith("/salla/payment-history/approve", {
        methods: ["credit_card", "mada"], history_digest: DIGEST, confirm_active: true,
    }, { signal: expect.any(AbortSignal), timeout: 12000 });
    expect(host.textContent).toContain("تم اعتماد الطرق المحددة");
    expect(get("confirm").checked).toBe(false);
    expect(get("approve").disabled).toBe(true);
    expect(api.post.mock.calls[0][0]).not.toContain("/orders");
});

test("a selection change resets active confirmation and an empty subset cannot save", async () => {
    await read(); await click("confirm"); await click("credit_card");
    expect(get("confirm").checked).toBe(false); expect(get("approve").disabled).toBe(true);
    await click("mada"); await click("confirm"); await click("approve");
    expect(api.post).not.toHaveBeenCalled();
});

test("existing approval never silently expands to a newly observed method", async () => {
    api.get.mockResolvedValue({ data: { ...preview(), approved_methods: ["mada"] } });
    await read();
    expect(get("mada").checked).toBe(true); expect(get("credit_card").checked).toBe(false);
    expect(host.textContent).toContain("معتمدة من المالك"); expect(api.post).not.toHaveBeenCalled();
});

test("approved methods outside the recent sample remain visible until explicitly changed", async () => {
    api.get.mockResolvedValue({ data: { ...preview(), approved_methods: ["bank"] } });
    await read(); expect(host.textContent).toContain("المعتمدة حاليًا: التحويل البنكي");
    expect(get("mada").checked).toBe(false); expect(get("credit_card").checked).toBe(false);
    expect(get("revoke")).not.toBeNull(); expect(api.post).not.toHaveBeenCalled();
});

test("explicit revocation changes only the history approval", async () => {
    api.get.mockResolvedValue({ data: { ...preview(), approved_methods: ["mada"] } });
    api.post.mockResolvedValue({ data: { revoked: true, configuration_only: true, can_create_order: false } });
    await read(); await click("revoke");
    expect(api.post).toHaveBeenCalledWith("/salla/payment-history/revoke", null,
        { signal: expect.any(AbortSignal), timeout: 12000 });
    expect(get("revoke")).toBeNull(); expect(host.textContent).toContain("أُلغي الاعتماد");
});

test("failed approval requires a fresh read and never echoes private errors", async () => {
    api.post.mockRejectedValue({ response: { status: 409, data: { detail: PRIVATE } } });
    await read(); await click("confirm"); await click("approve");
    expect(get("approve")).toBeNull(); expect(host.textContent).toContain("أعد قراءة الطرق");
    expect(host.textContent).not.toContain("تم اعتماد"); expect(host.textContent).not.toContain(PRIVATE);
});

test.each([[401, "انتهت جلسة ميزان"], [403, "لمالك الحساب فقط"]])("HTTP %s displays a safe owner/session message", async (status, text) => {
    api.get.mockRejectedValue({ response: { status, data: PRIVATE } });
    await read(); expect(host.textContent).toContain(text); expect(host.textContent).not.toContain(PRIVATE);
});

test.each([
    value => { value.source = PRIVATE; }, value => { value.read_only = false; },
    value => { value.can_create_order = true; }, value => { value.currently_active_verified_by_salla = true; },
    value => { value.complete_catalog = true; }, value => { value.history_digest = "invalid"; },
    value => { value.method_candidates[0].method = PRIVATE; },
    value => { value.method_candidates[0].orders_seen = 501; },
    value => { value.method_candidates.push(value.method_candidates[0]); },
    value => { value.approved_methods = [PRIVATE]; },
])("malformed or broadened preview never becomes an approvable form", async corrupt => {
    const data = preview(); corrupt(data); api.get.mockResolvedValue({ data });
    await read(); expect(get("approve")).toBeNull(); expect(host.textContent).not.toContain(PRIVATE);
});

test("an empty sample remains informational and exposes no approval button", async () => {
    api.get.mockResolvedValue({ data: { ...preview(), method_candidates: [], sampled_orders: 0 } });
    await read(); expect(host.textContent).toContain("لم تظهر طرق معروفة"); expect(get("approve")).toBeNull();
});

test("an extra or changed method in the save response cannot claim successful approval", async () => {
    api.post.mockResolvedValue({ data: { source: "owner_confirmed_salla_order_history", configuration_only: true,
        can_create_order: false, approved_methods: ["bank"] } });
    await read(); await click("confirm"); await click("approve");
    expect(get("approve")).toBeNull(); expect(host.textContent).not.toContain("تم اعتماد");
});

test("a pending read cannot repeat and leaving the page cancels a late response", async () => {
    let resolve; api.get.mockImplementation(() => new Promise(done => { resolve = done; }));
    await render(); await click("read"); await click("read");
    expect(api.get).toHaveBeenCalledTimes(1); expect(get("read").disabled).toBe(true);
    const signal = api.get.mock.calls[0][1].signal;
    await act(async () => root.render(null)); expect(signal.aborted).toBe(true);
    await act(async () => resolve({ data: preview() })); expect(host.textContent).toBe("");
});
