import React, { act } from "react";
import { createRoot } from "react-dom/client";
import api from "../lib/api";
import SallaOptionReadiness from "./SallaOptionReadiness";

jest.mock("../lib/api", () => ({ get: jest.fn() }));
const PRIVATE = "synthetic-private-value-never-display";
function result() {
    return { read_only: true, order_creation_authorized: false, connected: true,
        checks: [["payment_methods", "payments.read"], ["shipping_companies", "shipping.read"], ["countries", "metadata.read"]]
            .map(([operation, scope]) => ({ operation, required_read_scope: scope, scope_claimed: false,
                state: "available", http_status: 200, item_count: 1, complete_catalog: false })) };
}
let host, root;
beforeEach(() => {
    jest.resetAllMocks();
    global.IS_REACT_ACT_ENVIRONMENT = true;
    host = document.createElement("div");
    document.body.appendChild(host);
    root = createRoot(host);
});
afterEach(() => { act(() => root.unmount()); host.remove(); });
async function render() { await act(async () => root.render(<SallaOptionReadiness />)); }
function button() { return host.querySelector("button"); }
async function inspect() { await act(async () => button().click()); }
function row(operation) { return host.querySelector(`[data-testid="salla-options-${operation}"]`); }

test("only an explicit click reads the existing connection and never creates an order", async () => {
    api.get.mockResolvedValue({ data: result() });
    await render();
    expect(api.get).not.toHaveBeenCalled();
    await inspect();
    expect(api.get).toHaveBeenCalledTimes(1);
    expect(api.get).toHaveBeenCalledWith("/salla/options-readiness", { signal: expect.any(AbortSignal), timeout: 35000 });
    expect(row("payment_methods").textContent).toContain("نجحت القراءة");
    expect(row("payment_methods").textContent).toContain("غير مذكورة");
    expect(host.textContent).not.toContain("جاهز لإنشاء");
});

test("each provider result is independent and untrusted details are never displayed", async () => {
    const data = result();
    Object.assign(data.checks[1], { state: "permission_denied", http_status: 403, item_count: null, error: PRIVATE });
    data.checks[2].scope_claimed = true;
    data.records = [{ name: PRIVATE }];
    api.get.mockResolvedValue({ data });
    await render(); await inspect();
    expect(row("shipping_companies").textContent).toContain("سلة رفضت الصلاحية");
    expect(row("payment_methods").textContent).toContain("نجحت القراءة");
    expect(row("countries").textContent).toContain("مذكورة");
    expect(host.textContent).not.toContain(PRIVATE);
});

test("an empty first page does not claim eligible options or a complete catalog", async () => {
    const data = result(); data.checks[0].item_count = 0;
    api.get.mockResolvedValue({ data });
    await render(); await inspect();
    expect(row("payment_methods").textContent).toContain("0 نتيجة في الصفحة المقروءة");
    expect(host.textContent).not.toContain("جميع الخيارات");
});

test("pending clicks cannot duplicate a read and a failed retry clears the old success", async () => {
    api.get.mockResolvedValueOnce({ data: result() });
    await render(); await inspect();
    let reject;
    api.get.mockImplementationOnce(() => new Promise((_, fail) => { reject = fail; }));
    await inspect();
    expect(button().disabled).toBe(true);
    expect(row("payment_methods")).toBeNull();
    await inspect();
    expect(api.get).toHaveBeenCalledTimes(2);
    await act(async () => reject({ response: { status: 500, data: { detail: PRIVATE } } }));
    expect(button().disabled).toBe(false);
    expect(host.textContent).toContain("تعذر إتمام الفحص");
    expect(host.textContent).not.toContain(PRIVATE);
});

test.each([[401, "انتهت جلسة ميزان"], [403, "لمالك الحساب فقط"]])("HTTP %s has a specific safe message", async (status, message) => {
    api.get.mockRejectedValue({ response: { status, data: PRIVATE } });
    await render(); await inspect();
    expect(host.textContent).toContain(message);
    expect(host.textContent).not.toContain(PRIVATE);
});

test.each(["reauthorization_required", "not_connected", "not_checked", "unavailable", "timeout", "invalid_response"])("%s is never shown as a successful read", async state => {
    const data = result(); Object.assign(data.checks[0], { state, item_count: null, scope_claimed: null });
    api.get.mockResolvedValue({ data });
    await render(); await inspect();
    expect(row("payment_methods").textContent).not.toContain("نجحت القراءة");
    expect(row("payment_methods").textContent).toContain("تعذر التحقق");
});

test.each([
    value => { value.order_creation_authorized = true; },
    value => { value.read_only = false; },
    value => { value.checks.pop(); },
    value => { value.checks[2] = value.checks[0]; },
    value => { value.checks[0].state = PRIVATE; },
    value => { value.checks[0].complete_catalog = true; },
    value => { value.checks[0].item_count = 101; },
    value => { value.checks[0].http_status = 403; },
    value => { value.checks[0].scope_claimed = PRIVATE; },
])("malformed readiness never leaves a misleading success", async corrupt => {
    const data = result(); corrupt(data);
    api.get.mockResolvedValue({ data });
    await render(); await inspect();
    expect(row("payment_methods")).toBeNull();
    expect(host.textContent).toContain("تعذر التحقق من نتيجة الفحص");
    expect(host.textContent).not.toContain(PRIVATE);
});

test("leaving the page cancels its request and a late reply cannot update it", async () => {
    let resolve;
    api.get.mockImplementation(() => new Promise(done => { resolve = done; }));
    await render(); await inspect();
    const signal = api.get.mock.calls[0][1].signal;
    await act(async () => root.render(null));
    expect(signal.aborted).toBe(true);
    await act(async () => resolve({ data: result() }));
    expect(host.textContent).toBe("");
});
