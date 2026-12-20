import { act } from "react";
import { createRoot } from "react-dom/client";
import WhatsAppAutomationSettings from "./WhatsAppAutomationSettings";
import api from "../lib/api";
import { toast } from "sonner";

jest.mock("react-router-dom", () => ({ Link: ({ to, children }) => <a href={to}>{children}</a> }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({
    __esModule: true, default: { get: jest.fn(), put: jest.fn(), post: jest.fn() },
    formatApiErrorDetail: jest.requireActual("../lib/api").formatApiErrorDetail,
}));

let host, root;
const state = { version: 2, enabled: false, daily_limit_sar: "10.00", reserved_sar: "0.25", remaining_sar: "9.75",
    has_token: true, callback_verified: true, ingress_configured: true, phone_suffix: "4780",
    phone_number_id: "111111", waba_id: "222222", store_origin: "https://shop.example",
    pricing_valid_until: "2026-12-31T00:00:00+00:00" };

beforeEach(() => {
    global.IS_REACT_ACT_ENVIRONMENT = true;
    jest.clearAllMocks();
    host = document.createElement("div"); document.body.appendChild(host);
    root = createRoot(host);
    api.get.mockResolvedValue({ data: { ...state } });
    api.put.mockResolvedValue({ data: {} }); api.post.mockResolvedValue({ data: {} });
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); });

test("editing the daily cap saves the version and displays the server's remaining allowance", async () => {
    await act(async () => root.render(<WhatsAppAutomationSettings />));
    const input = host.querySelector("#wa-daily-limit");
    expect(input.value).toBe("10.00");
    await act(async () => {
        Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(input, "5.00");
        input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    api.get.mockResolvedValue({ data: { ...state, version: 3, daily_limit_sar: "5.00", remaining_sar: "4.75" } });
    await act(async () => host.querySelector("form").dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));
    expect(api.put).toHaveBeenCalledWith("/whatsapp-outreach/settings", { version: 2, daily_limit_sar: "5.00" }, expect.any(Object));
    expect(host.textContent).toContain("4.75 ريال");
    expect(host.textContent).toContain("0.25 ريال");
    expect(host.querySelector("#wa-daily-limit").value).toBe("5.00");
});

test("sending cannot be enabled without verified opt-out ingress", async () => {
    api.get.mockResolvedValue({ data: { ...state, callback_verified: false } });
    await act(async () => root.render(<WhatsAppAutomationSettings />));
    const enable = Array.from(host.querySelectorAll("button")).find((button) => button.textContent === "تفعيل الإرسال");
    expect(enable.disabled).toBe(true);
    expect(host.textContent).toContain("التحقق من استقبال إشعارات واتساب");
    expect(api.post).not.toHaveBeenCalled();
});

test("a rejected cap save displays the server message and reconciles without retrying the write", async () => {
    const message = "يلزم فتح إعدادات واتساب من موقع ميزان نفسه.";
    api.put.mockRejectedValueOnce({ response: { status: 403, data: {
        detail: { code: "same_origin_required", message },
    } } });
    await act(async () => root.render(<WhatsAppAutomationSettings />));
    await act(async () => host.querySelector("form").dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));

    expect(toast.error).toHaveBeenCalledWith(message);
    expect(api.put).toHaveBeenCalledTimes(1);
    expect(api.get).toHaveBeenCalledTimes(2);
    expect(api.post).not.toHaveBeenCalled();
    expect(host.textContent).toContain("الإرسال متوقف");
    expect(toast.success).not.toHaveBeenCalled();
});

test("pause is available immediately and never sends a message from the page", async () => {
    api.get.mockResolvedValue({ data: { ...state, enabled: true } });
    await act(async () => root.render(<WhatsAppAutomationSettings />));
    const pause = Array.from(host.querySelectorAll("button")).find((button) => button.textContent === "إيقاف الإرسال");
    api.get.mockResolvedValue({ data: { ...state, version: 3, enabled: false } });
    await act(async () => pause.click());
    expect(api.post).toHaveBeenCalledWith("/whatsapp-outreach/activation", { version: 2, enabled: false }, expect.any(Object));
    expect(host.textContent).toContain("الإرسال متوقف");
});
