import React, { act } from "react";
import { createRoot } from "react-dom/client";

jest.mock("../lib/api", () => ({ get: jest.fn(), put: jest.fn(), post: jest.fn() }));
jest.mock("react-router-dom", () => ({
    Link: ({ to, children, ...props }) => <a href={to} {...props}>{children}</a>,
    NavLink: () => null,
    useLocation: () => ({ pathname: "/ai/amasi-management" }),
}), { virtual: true });
jest.mock("@phosphor-icons/react", () => new Proxy({}, { get: () => () => null }), { virtual: true });
jest.mock("../components/SidebarVisibilityDialog", () => () => null);
jest.mock("../components/MezanLogo", () => ({ LogoIcon: () => null }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { is_owner: true } }) }));
jest.mock("../lib/sidebarVisibility", () => ({ loadHiddenPages: () => new Set(), SIDEBAR_VISIBILITY_EVENT: "test-visibility" }));

import api from "../lib/api";
import { sidebarSectionsForUser } from "../components/Sidebar";
import AMASIManagement from "./AMASIManagement";

function sourceStatus() {
    return { goals: { revision: 3, goals: { daily_ads_cap_sar: 15000, monthly_min_profit_sar: 0,
        ramadan_sales_goal_sar: 2500000, ramadan_selling_days: 18 } },
        finance: null, inventory: { update_state: "failed", last_error_code: "finance_mcp_inventory_source_capacity" },
        roles: ["المدير المالي", "مدير المخزون"], accounts: [{ provider: "google_ads", currency: "USD", timezone: "America/New_York", connection_status: "connected" }],
        team_worker_enabled: false, memory_writes_enabled: true, emergency_stop: false,
        ads_authority: { revision: 0, effective_enabled: false, grants: [], hard_spend_cap_guaranteed: false },
        mcp_financial_tools: ["mezan_product_profitability", "mezan_order_profitability"],
        mcp_team_tools: ["mezan_ai_memory_search"], paid_model_calls_enabled: false,
        generated_at: "2026-12-26T14:00:00+00:00" };
}

function teamStatus() {
    return { worker_enabled: false, emergency_stop: false,
        tasks: [{ task_id: "task-1", kind: "saved_budget_review", status: "retry_wait", attempts: 1,
            error_code: "source_temporarily_unavailable", next_attempt_at: "2026-12-26T14:30:00+00:00" }],
        schedules: [{ schedule_id: "schedule-1", name: "مراجعة السقف", kind: "saved_budget_review", revision: 1,
            state: "pending_owner_activation", schedule: { cadence: "interval", interval_minutes: 15 } }] };
}

async function renderPage() {
    globalThis.IS_REACT_ACT_ENVIRONMENT = true;
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);
    await act(async () => { root.render(<AMASIManagement />); });
    await act(async () => { await Promise.resolve(); });
    return { container, root };
}

async function cleanup(container, root) {
    await act(async () => { root.unmount(); });
    container.remove();
    globalThis.IS_REACT_ACT_ENVIRONMENT = false;
}

async function input(node, value) {
    const prototype = node.tagName === "TEXTAREA" ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
    await act(async () => {
        Object.getOwnPropertyDescriptor(prototype, "value").set.call(node, value);
        node.dispatchEvent(new Event("input", { bubbles: true }));
    });
}

beforeEach(() => {
    jest.clearAllMocks();
    api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/status") ? sourceStatus() : teamStatus() }));
    api.put.mockImplementation((_url, body) => Promise.resolve({ data: { revision: 4, goals: body, advertising_authority_changed: false } }));
    api.post.mockResolvedValue({ data: { state: "active", revision: 2, provider_ads_paused: false, team: { emergency_stop: true } } });
});

test("reads real owner status and team state in RTL without inventing financial totals", async () => {
    const { container, root } = await renderPage();
    try {
        expect(container.querySelector('[data-testid="amasi-management"]').getAttribute("dir")).toBe("rtl");
        expect(api.get.mock.calls.map(([url]) => url).sort()).toEqual(["/ai-management/status", "/ai-management/team"]);
        expect(api.put).not.toHaveBeenCalled();
        expect(api.post).not.toHaveBeenCalled();
        expect(container.querySelector('[data-testid="amasi-finance-state"]').textContent).toContain("غير متاح");
        expect(container.querySelector('[data-testid="amasi-inventory-state"]').textContent).toContain("تعذّر التحديث");
        expect(container.textContent).toContain("بانتظار إعادة المحاولة");
        expect(container.textContent).toContain("USD");
        expect(container.textContent).toContain("America/New_York");
        expect(container.textContent).not.toContain("صافي الربح الفعلي: 0");
    } finally { await cleanup(container, root); }
});

test("goal save sends exact integers and revision without activating advertising permission", async () => {
    const { container, root } = await renderPage();
    try {
        await input(container.querySelector('[name="daily_ads_cap_sar"]'), "14000");
        await act(async () => { container.querySelector('[data-testid="amasi-goals-save"]').click(); });
        expect(api.put).toHaveBeenCalledWith("/ai-management/goals", { expected_revision: 3, daily_ads_cap_sar: 14000,
            monthly_min_profit_sar: 0, ramadan_sales_goal_sar: 2500000, ramadan_selling_days: 18 });
        expect(api.post).not.toHaveBeenCalled();
        expect(container.textContent).toContain("حُفظت الأهداف");
    } finally { await cleanup(container, root); }
});

test("a stale goal revision remains a visible conflict with no implied successful activation", async () => {
    api.put.mockRejectedValue({ response: { status: 409 } });
    const { container, root } = await renderPage();
    try {
        await act(async () => { container.querySelector('[data-testid="amasi-goals-save"]').click(); });
        expect(container.querySelector('[role="alert"]').textContent).toContain("تغيّرت البيانات");
        expect(container.textContent).not.toContain("حُفظت الأهداف");
        expect(api.post).not.toHaveBeenCalled();
    } finally { await cleanup(container, root); }
});

test("owner instructions retain their request identity after an uncertain network response", async () => {
    api.post.mockRejectedValueOnce({ code: "ECONNABORTED" }).mockResolvedValueOnce({ data: { record_id: "approved-owner-note" } });
    const { container, root } = await renderPage();
    try {
        await input(container.querySelector('[name="instruction_title"]'), "مراجعة التجربة");
        await input(container.querySelector('[name="instruction_body"]'), "راجع الربح وتوفر المخزون قبل التوسع.");
        await act(async () => { container.querySelector('[data-testid="amasi-instruction-save"]').click(); });
        await act(async () => { container.querySelector('[data-testid="amasi-instruction-save"]').click(); });
        expect(api.post).toHaveBeenCalledTimes(2);
        expect(api.post.mock.calls[0][0]).toBe("/ai-management/team/owner-instructions");
        expect(api.post.mock.calls[0][1]).toEqual(api.post.mock.calls[1][1]);
        expect(api.post.mock.calls[0][1].body).toBe("راجع الربح وتوفر المخزون قبل التوسع.");
    } finally { await cleanup(container, root); }
});

test("schedule approval uses the saved revision and does not enable the runtime", async () => {
    const { container, root } = await renderPage();
    try {
        await act(async () => { container.querySelector('[data-testid="amasi-schedule-schedule-1"]').click(); });
        expect(api.post).toHaveBeenCalledWith("/ai-management/team/schedules/schedule-1/activation", { active: true, expected_revision: 1 });
        expect(api.post.mock.calls.some(([url]) => url.includes("execute"))).toBe(false);
        expect(container.textContent).toContain("المحرك متوقف");
    } finally { await cleanup(container, root); }
});

test("emergency stop coalesces double clicks and states that provider ads were not paused", async () => {
    let finish;
    api.post.mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
    const { container, root } = await renderPage();
    try {
        const stop = container.querySelector('[data-testid="amasi-emergency-stop"]');
        await act(async () => { stop.click(); stop.click(); });
        expect(api.post).toHaveBeenCalledTimes(1);
        expect(api.post).toHaveBeenCalledWith("/ai-management/emergency-stop", {});
        await act(async () => { finish({ data: { provider_ads_paused: false, team: { emergency_stop: true } } }); });
        expect(container.textContent).toContain("الإعلانات المنشورة");
        expect(container.textContent).toContain("توقف العمل الجديد");
    } finally { await cleanup(container, root); }
});

test("team load failure stays local and never erases available owner goals", async () => {
    api.get.mockImplementation((url) => url.endsWith("/status") ? Promise.resolve({ data: sourceStatus() }) : Promise.reject({ response: { status: 503 } }));
    const { container, root } = await renderPage();
    try {
        expect(container.querySelector('[name="daily_ads_cap_sar"]').value).toBe("15000");
        expect(container.querySelector('[data-testid="amasi-team-error"]').textContent).toContain("تعذّرت قراءة المهام");
        expect(container.querySelector('[data-testid="amasi-schedule-schedule-1"]')).toBeNull();
    } finally { await cleanup(container, root); }
});

test("the independent AMASI section appears only in the owner's sidebar", () => {
    const links = (user) => sidebarSectionsForUser(user).flatMap((section) => section.items || []).filter((item) => item.to === "/ai/amasi-management");
    expect(links({ is_owner: true })).toHaveLength(1);
    expect(links({ is_owner: false, permissions: [] })).toHaveLength(0);
});
