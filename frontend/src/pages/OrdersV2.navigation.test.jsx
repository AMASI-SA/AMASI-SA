import React, { act } from "react";
import { createRoot } from "react-dom/client";
import OrdersV2 from "./OrdersV2";

global.IS_REACT_ACT_ENVIRONMENT = true;
const mockSearch = jest.fn();
const mockNavigate = jest.fn();
let mockPageGrants = null;
let mockAuthUser = null;
jest.mock("react-router-dom", () => ({
    useNavigate: () => mockNavigate,
    useSearchParams: () => [new URLSearchParams("sku=AMS13217&created_from=2026-11-10T00%3A00%3A00%2B03%3A00&created_to=2026-11-11T00%3A00%3A00%2B03%3A00")],
}));
jest.mock("../context/AuthContext", () => ({ useOptionalAuth: () => ({ user: mockPageGrants ? { ...(mockAuthUser || {}), web_page_access: { pages: mockPageGrants } } : mockAuthUser }) }));
jest.mock("../services/orderEngine", () => ({ getOrderFilterSummary: async () => ({ total: 0, statusCards: [], statusCounts: {} }) }));
jest.mock("../hooks/useOrders", () => ({ useOrders: () => ({
    orders: [{ order_number: "123", source: { source: "snapchat", campaign_name: "حملة الشتاء" }, customer: {}, shipping: {}, payment: {}, totals: {}, items: [] }],
    hasMore: false, searchMode: true, searchCombined: mockSearch,
}) }));

test("opens the supplied product period and shows the existing campaign name on hover", async () => {
    const host = document.createElement("div");
    const root = createRoot(host);
    await act(async () => root.render(<OrdersV2 />));
    expect(mockSearch).toHaveBeenCalledWith(expect.objectContaining({ sku: "AMS13217", created_from: "2026-11-10T00:00:00+03:00", created_to: "2026-11-11T00:00:00+03:00" }));
    expect(host.querySelector('[title="حملة الشتاء"]')).not.toBeNull();
    expect(host.querySelector('input[type="datetime-local"]').value).toBe("2026-11-10T00:00");
    await act(async () => root.unmount());
});

test("opening an order from the list requires the separate details grant", async () => {
    const host = document.createElement("div");
    const root = createRoot(host);
    try {
        mockPageGrants = [{ id: "orders.list" }];
        await act(async () => root.render(<OrdersV2 />));
        const detailsButton = () => host.querySelector('[title="حملة الشتاء"]').closest("button");
        expect(detailsButton()).toBeNull();
        mockPageGrants = [...mockPageGrants, { id: "detail.order" }];
        await act(async () => root.render(<OrdersV2 />));
        expect(detailsButton()).not.toBeNull();
        await act(async () => detailsButton().click());
        expect(mockNavigate).toHaveBeenCalledWith("/orders-v2/123");
    } finally {
        mockPageGrants = null;
        await act(async () => root.unmount());
    }
});


test("manual order entry is available only for an unrestricted owner and opens the draft wizard", async () => {
    const host = document.createElement("div");
    const root = createRoot(host);
    const add = () => Array.from(host.querySelectorAll("button")).find(b => b.textContent.includes("إضافة طلب"));
    try {
        mockAuthUser = { id: "staff", role: "employee" };
        await act(async () => root.render(<OrdersV2 />));
        expect(add()).toBeUndefined();
        mockAuthUser = { id: "owner", role: "owner" };
        mockPageGrants = [{ id: "orders.list" }];
        await act(async () => root.render(<OrdersV2 />));
        expect(add()).toBeUndefined();
        mockPageGrants = null;
        await act(async () => root.render(<OrdersV2 />));
        expect(add()).toBeDefined();
        await act(async () => add().click());
        expect(host.querySelector("[data-testid='manual-order-draft']")).not.toBeNull();
        await act(async () => Array.from(host.querySelectorAll("button")).find(b => b.textContent.includes("إغلاق المسودة")).click());
        expect(host.querySelector("[data-testid='orders-v2-page']")).not.toBeNull();
    } finally {
        mockAuthUser = null;
        mockPageGrants = null;
        await act(async () => root.unmount());
    }
});
