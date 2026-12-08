import React, { act } from "react";
import { createRoot } from "react-dom/client";
import WhatsAppSalesOutcomePanel from "./WhatsAppSalesOutcomePanel";

let host, root;
beforeEach(() => {
    global.IS_REACT_ACT_ENVIRONMENT = true;
    host = document.createElement("div");
    root = createRoot(host);
});
afterEach(async () => act(async () => root.unmount()));

const preview = {
    status: "available", review_status: "awaiting_review", evidence_digest: "a".repeat(64),
    can_certify: true, payment_observation: "paid", financial_state: "pending",
    realized_contribution_sar: null, candidate_contribution_sar: "44.25", reasons: [],
    components: { gross_sales_sar: "115.00", refunded_gross_sar: "0.00", net_revenue_sar: "100.00",
        product_cost_sar: "40.00", shipping_cost_sar: "10.00", payment_fees_sar: "5.75" },
};
const render = async (props = {}) => act(async () => root.render(
    <WhatsAppSalesOutcomePanel preview={preview} onRefresh={jest.fn()} onCertify={jest.fn()} {...props} />));

test("review requires both declarations and sends only the evidence digest and declarations", async () => {
    const onCertify = jest.fn();
    await render({ onCertify });
    const approve = [...host.querySelectorAll("button")].find(button => button.textContent === "اعتماد نتيجة الطلب");
    expect(approve.disabled).toBe(true);
    const boxes = host.querySelectorAll('input[type="checkbox"]');
    await act(async () => boxes[0].click());
    expect(approve.disabled).toBe(true);
    await act(async () => boxes[1].click());
    expect(approve.disabled).toBe(false);
    await act(async () => approve.click());
    expect(onCertify).toHaveBeenCalledWith({ evidence_digest: "a".repeat(64), finality_confirmed: true, costs_complete_confirmed: true });
    expect(host.querySelector('input[type="number"]')).toBeNull();
    expect(host.textContent).toContain("قبل الإعلانات والرواتب والإيجارات والمصاريف المشتركة");
});

test("new evidence clears both declarations before another approval", async () => {
    await render();
    for (const box of host.querySelectorAll('input[type="checkbox"]')) await act(async () => box.click());
    await render({ preview: { ...preview, evidence_digest: "b".repeat(64) } });
    expect([...host.querySelectorAll('input[type="checkbox"]')].every(box => !box.checked)).toBe(true);
    expect([...host.querySelectorAll("button")].find(button => button.textContent === "اعتماد نتيجة الطلب").disabled).toBe(true);
});

test("a changed or refunded result has no stale realized profit and explains the missing proof", async () => {
    await render({ preview: { ...preview, review_status: "invalidated", can_certify: false,
        candidate_contribution_sar: null, reasons: ["refund_inventory_recovery_unverified"],
        components: { ...preview.components, refunded_gross_sar: "57.50", net_revenue_sar: "50.00" } } });
    expect(host.textContent).toContain("أُوقف عرض هامشه المحقق");
    expect(host.textContent).toContain("تكلفة المخزون المستعاد بعد المرتجع غير مثبتة");
    expect(host.textContent).not.toContain("44.25");
    expect(host.querySelector('input[type="checkbox"]')).toBeNull();
});

test("a reviewed negative contribution remains negative and has no approval button", async () => {
    await render({ preview: { ...preview, review_status: "verified", can_certify: false,
        financial_state: "paid_retained", realized_contribution_sar: "-15.75" } });
    expect(host.textContent).toContain("-15.75 ر.س");
    expect(host.textContent).toContain("بيع مكتمل وفق الأدلة المعتمدة");
    expect(host.textContent).not.toContain("اعتماد نتيجة الطلب");
});

test("a failed or pending refresh cannot keep showing an old realized profit", async () => {
    const reviewed = { ...preview, review_status: "verified", can_certify: false, realized_contribution_sar: "44.25" };
    await render({ preview: reviewed, loading: true });
    expect(host.textContent).not.toContain("44.25");
    await render({ preview: reviewed, error: "تعذر التحقق من الأدلة الحالية" });
    expect(host.textContent).not.toContain("44.25");
    expect(host.querySelector('[role="alert"]')).not.toBeNull();
});
