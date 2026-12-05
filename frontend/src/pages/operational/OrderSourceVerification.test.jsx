import React, { act } from "react";
import { createRoot } from "react-dom/client";
import OrderSourceVerification from "./OrderSourceVerification";
import { operationalApi } from "./api";

jest.mock("./api", () => ({ operationalApi: {
    orderSourceVerification: jest.fn(), verifyNextOrderSourceBatch: jest.fn(),
} }));

let host, root;
let visibility;
const idle = { status: "idle", generation: null, step: 0, session_scope: "scope" };
const pending = {
    status: "pending", generation: "run", step: 1, session_scope: "scope",
    checked: 100, last_batch: { checked: 100 },
    counts: { canonical: 99, missing_source: 1, identity_mismatch: 0, refresh_required: 0 },
};

beforeEach(async () => {
    global.IS_REACT_ACT_ENVIRONMENT = true;
    visibility = jest.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
    jest.clearAllMocks();
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root.render(<OrderSourceVerification />));
});

afterEach(async () => {
    await act(async () => root.unmount());
    host.remove();
    visibility.mockRestore();
});

function button(label) {
    return Array.from(host.querySelectorAll("button")).find(item => item.textContent === label);
}

test("reads saved progress and requests exactly one batch per explicit action", async () => {
    operationalApi.orderSourceVerification.mockResolvedValue(idle);
    operationalApi.verifyNextOrderSourceBatch.mockResolvedValue(pending);
    expect(operationalApi.orderSourceVerification).not.toHaveBeenCalled();
    await act(async () => button("فتح فحص الطلبات على دفعات").click());
    expect(operationalApi.verifyNextOrderSourceBatch).not.toHaveBeenCalled();
    await act(async () => {
        button("بدء الدفعة الأولى").click();
        button("بدء الدفعة الأولى").click();
    });
    expect(operationalApi.verifyNextOrderSourceBatch).toHaveBeenCalledTimes(1);
    expect(operationalApi.verifyNextOrderSourceBatch.mock.calls[0][0]).toEqual({
        generation: null, step: 0, expected_session_scope: "scope",
    });
    expect(button("فحص الدفعة التالية")).toBeTruthy();
    expect(host.querySelector('[role="status"]').textContent).toContain("حُفظ تقدّم الفحص");
});

test("checks saved progress after a lost response without repeating the write", async () => {
    operationalApi.orderSourceVerification.mockResolvedValueOnce(idle).mockResolvedValueOnce(pending);
    operationalApi.verifyNextOrderSourceBatch.mockRejectedValueOnce(new Error("network"));
    await act(async () => button("فتح فحص الطلبات على دفعات").click());
    await act(async () => button("بدء الدفعة الأولى").click());
    expect(host.querySelector('[role="alert"]')).toBeTruthy();
    await act(async () => button("إعادة قراءة التقدّم").click());
    expect(operationalApi.verifyNextOrderSourceBatch).toHaveBeenCalledTimes(1);
    expect(operationalApi.orderSourceVerification).toHaveBeenCalledTimes(2);
    expect(button("فحص الدفعة التالية")).toBeTruthy();
});

test("distinguishes unique changed orders from the previous full scan", async () => {
    operationalApi.orderSourceVerification.mockResolvedValue({...pending, status: "completed", changes_available: true});
    operationalApi.verifyNextOrderSourceBatch.mockResolvedValue({...pending, mode: "changes", phase: "verify", status: "completed", changes_available: true});
    await act(async () => button("فتح فحص الطلبات على دفعات").click());
    await act(async () => button("فحص الطلبات المتغيّرة").click());
    expect(host.querySelector('[role="status"]').textContent).toContain("تخص الطلبات المتغيّرة فقط");
});

test("can explicitly repeat a full verification after a completed run", async () => {
    const complete = {...pending, status: "completed", changes_available: true};
    operationalApi.orderSourceVerification.mockResolvedValue(complete);
    operationalApi.verifyNextOrderSourceBatch.mockResolvedValue(pending);
    await act(async () => button("فتح فحص الطلبات على دفعات").click());
    await act(async () => button("إعادة فحص جميع مصادر الطلبات").click());
    expect(operationalApi.verifyNextOrderSourceBatch.mock.calls[0][0]).toEqual({
        generation: complete.generation, step: complete.step, expected_session_scope: complete.session_scope,
        full_scan: true,
    });
});
