import React, { act, useState } from "react";
import { createRoot } from "react-dom/client";
import ManualSalesHandoff, { bindManualSalesHandoff, ManualSalesHandoffRecovery, readySalesHandoff } from "./ManualSalesHandoff";
import api from "../lib/api";

jest.mock("../lib/api", () => ({ __esModule: true, default: { get: jest.fn(), post: jest.fn() } }));
global.IS_REACT_ACT_ENVIRONMENT = true;
const BASE = "/orders-v2/assisted-salla/manual-draft";
const REF = "a".repeat(64);
const INTENT = "manual-" + "b".repeat(32);
const PREPARED = { intent_id: INTENT, quote_ref: "quote." + "c".repeat(32), quote_digest: "d".repeat(64), quote_version: 1 };

beforeEach(() => { api.get.mockReset(); api.post.mockReset(); });

test("private fields require explicit human review and the full reference is sent with the server quote", async () => {
    const choice = { handoff_ref: REF, private_options_required: true, source_summary_reviewed: true, private_options_reviewed: false };
    expect(readySalesHandoff(null)).toBe(true);
    expect(readySalesHandoff(choice)).toBe(false);
    await expect(bindManualSalesHandoff(PREPARED, choice, {})).rejects.toThrow();
    expect(api.post).not.toHaveBeenCalled();
    choice.private_options_reviewed = true;
    api.post.mockResolvedValue({ data: { status: "selected", handoff_ref: REF, intent_id: INTENT,
        catalog_choices_verified: true, handoff_private_text_machine_verified: false } });
    await bindManualSalesHandoff(PREPARED, choice, {});
    expect(api.post.mock.calls[0][0]).toBe(BASE + "/handoffs/" + REF + "/select");
    expect(api.post.mock.calls[0][1]).toEqual({ ...PREPARED, source_summary_reviewed: true, private_options_reviewed: true });
    api.post.mockResolvedValue({ data: { status: "selected", handoff_ref: "f".repeat(64), intent_id: INTENT,
        catalog_choices_verified: true, handoff_private_text_machine_verified: false } });
    await expect(bindManualSalesHandoff(PREPARED, choice, {})).rejects.toThrow("selection_unverified");
});

test("owner selects full references even when two displayed prefixes collide, and reviews reset on selection", async () => {
    const other = "a".repeat(12) + "e".repeat(52);
    const rows = [REF, other].map(handoff_ref => ({ handoff_ref, display_ref: handoff_ref.slice(0, 12), status: "pending",
        observed_at: 1796731200, lines: [{ product_id: "400", quantity: 1 }], private_options_required: true }));
    api.get.mockImplementation(async path => path.endsWith("/capability") ?
        { data: { sales_handoff_enabled: true } } : { data: { enabled: true, handoffs: rows } });
    let current;
    function Wrapper() {
        const [value, setValue] = useState(null); current = value;
        return <ManualSalesHandoff value={value} onChange={setValue} />;
    }
    const host = document.createElement("div"), root = createRoot(host);
    await act(async () => root.render(<Wrapper />));
    await act(async () => Array.from(host.querySelectorAll("button")).find(b => b.textContent === "عرض ملخصات واتساب").click());
    const select = host.querySelector("select");
    expect(Array.from(select.options).slice(1).map(o => o.value)).toEqual([REF, other]);
    await act(async () => { select.value = REF; select.dispatchEvent(new Event("change", { bubbles: true })); });
    expect(current.handoff_ref).toBe(REF);
    expect(readySalesHandoff(current)).toBe(false);
    for (let i = 0; i < 2; i++) await act(async () => host.querySelectorAll("input[type=checkbox]")[i].click());
    expect(readySalesHandoff(current)).toBe(true);
    await act(async () => { select.value = other; select.dispatchEvent(new Event("change", { bubbles: true })); });
    expect(current.handoff_ref).toBe(other);
    expect(current.source_summary_reviewed).toBe(false);
    expect(current.private_options_reviewed).toBe(false);
    expect(api.post).not.toHaveBeenCalled();
    await act(async () => root.unmount());
});

test("recovery only checks the same intent and keeps pending synchronization separate from a verified link", async () => {
    const host = document.createElement("div"), root = createRoot(host);
    api.post.mockResolvedValueOnce({ data: { status: "waiting_for_order_sync", handoff_ref: REF, display_ref: REF.slice(0, 12), intent_id: INTENT } })
        .mockResolvedValueOnce({ data: { status: "linked", handoff_ref: REF, display_ref: REF.slice(0, 12), intent_id: INTENT,
            order_number: "80001", basis: "owner_attested_private_options" } });
    await act(async () => root.render(<ManualSalesHandoffRecovery intentId={INTENT} handoffRef={REF} />));
    const linkButton = () => Array.from(host.querySelectorAll("button")).find(b => b.textContent.includes("تثبيت ربط"));
    await act(async () => linkButton().click());
    expect(host.textContent).toContain("بانتظار اكتمال بيانات الطلب نفسه");
    expect(host.textContent).not.toContain("ثبت ربط الملخص");
    await act(async () => linkButton().click());
    expect(host.textContent).toContain("ثبت ربط الملخص بالطلب 80001");
    expect(api.post.mock.calls.map(call => call[0])).toEqual([BASE + "/intent/" + INTENT + "/handoff/link", BASE + "/intent/" + INTENT + "/handoff/link"]);
    expect(api.post.mock.calls.every(call => JSON.stringify(call[1]) === "{}")).toBe(true);
    api.get.mockResolvedValue({ data: { review_status: "unreviewed", can_certify: false, payment_observation: "unknown", components: {} } });
    await act(async () => Array.from(host.querySelectorAll("button")).find(b => b.textContent === "تحديث أدلة النتائج").click());
    expect(api.get.mock.calls[0][0]).toBe(BASE + "/handoffs/" + REF + "/outcome");
    expect(api.post.mock.calls.some(call => call[0].endsWith("/confirm"))).toBe(false);
    await act(async () => root.unmount());
});

test("only a verified pre-dispatch abort enables starting a new draft", async () => {
    const host = document.createElement("div"), root = createRoot(host), restart = jest.fn();
    api.post.mockRejectedValueOnce({ response: { data: { detail: { code: "sales_handoff_dispatch_already_reserved" } } } })
        .mockResolvedValueOnce({ data: { status: "aborted_before_dispatch", intent_id: INTENT, handoff_ref: REF,
            display_ref: REF.slice(0, 12), selection_released: true, order_created: false } });
    await act(async () => root.render(<ManualSalesHandoffRecovery intentId={INTENT} handoffRef={REF} onReleased={restart} />));
    const releaseButton = () => Array.from(host.querySelectorAll("button")).find(b => b.textContent === "ترك المحاولة إذا لم يبدأ إرسالها");
    await act(async () => releaseButton().click());
    expect(host.textContent).toContain("بدأ إرسال هذه المحاولة");
    expect(restart).not.toHaveBeenCalled();
    await act(async () => releaseButton().click());
    expect(host.textContent).toContain("أُغلقت المحاولة قبل إرسالها إلى سلة");
    expect(api.post.mock.calls[1][0]).toBe(BASE + "/intent/" + INTENT + "/handoff/release");
    expect(api.post.mock.calls[1][1]).toEqual({ release_unsubmitted_selection: true });
    expect(restart).not.toHaveBeenCalled();
    await act(async () => Array.from(host.querySelectorAll("button")).find(b => b.textContent === "بدء مسودة جديدة").click());
    expect(restart).toHaveBeenCalledTimes(1);
    await act(async () => root.unmount());
});
