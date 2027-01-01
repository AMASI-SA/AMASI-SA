import React, { act, Suspense } from "react";
import { createRoot } from "react-dom/client";

jest.mock("react-router/dom", () => {
  const { TextEncoder, TextDecoder } = require("util");
  if (!global.TextEncoder) global.TextEncoder = TextEncoder;
  if (!global.TextDecoder) global.TextDecoder = TextDecoder;
  const path = require("path");
  const packagePath = require.resolve("react-router/package.json");
  let target = require(packagePath).exports["./dom"];
  while (target && typeof target === "object") target = target.require || target.node || target.default;
  if (typeof target !== "string") throw new Error("react-router/dom CommonJS export missing");
  return require(path.resolve(path.dirname(packagePath), target));
}, { virtual: true });
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn(), useOptionalAuth: jest.fn(), AuthProvider: ({ children }) => children }));
jest.mock("../lib/api", () => ({ get: jest.fn(), post: jest.fn() }));
// Keep route/permission guards and MarketplaceHub real while excluding the
// global layout's unrelated operational polling from this bounded test.
jest.mock("../components/Layout", () => ({ children }) => <div data-testid="hub-layout">{children}</div>);
jest.mock("./Login", () => () => <div data-testid="login-page" />);
jest.mock("./Register", () => () => null);
jest.mock("./AmasiDeliveryApp", () => () => <div data-testid="driver-workspace" />);
jest.mock("../components/ui/sonner", () => ({ Toaster: () => null }));

import { MemoryRouter } from "react-router-dom";
import { AppRoutes } from "../App";
import { useAuth, useOptionalAuth } from "../context/AuthContext";
import api from "../lib/api";
import MarketplaceHub from "./MarketplaceHub";
import NavigationShell, { isMezanV2Route, activeNavigationSection } from "../components/MezanV2NavigationShellLegacy";
import EmployeeWebLayout from "../components/EmployeeWebLayout";

const grant = (mode) => ({ id: "marketplace.hub", section: "marketplace", section_label: "قنوات البيع", label: "قنوات البيع التجريبية", to: "/marketplace-hub", mode });
const overview = (extras = {}) => ({
  mode: "synthetic_staging", live_enabled: false, can_manage: true, synthetic: true, truncated: false,
  accounts: [], orders: [], mappings: [],
  channels: ["amazon_sa", "noon_ksa", "trendyol_ksa", "salla"].map((channel) => ({
    channel, connection_status: channel === "salla" ? "not_inspected" : "disconnected",
    products_count: null, orders_count: null, staged_orders_count: 0,
  })), ...extras,
});
const overviewGet = jest.fn();
let host, root;
const auth = (user) => {
  const value = { user, loading: false, authStatus: user ? "authenticated" : "anonymous" };
  useAuth.mockReturnValue(value); useOptionalAuth.mockReturnValue(value);
};
beforeEach(() => {
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  jest.clearAllMocks();
  overviewGet.mockReset();
  api.get.mockImplementation((path, options) => path === "/marketplace-hub/readonly/connections"
    ? Promise.resolve({ data: { can_manage: false, live_network_enabled: false, connections: [] } })
    : overviewGet(path, options));
  auth({ id: "synthetic-owner", role: "owner", is_owner: true });
  overviewGet.mockResolvedValue({ data: overview() }); api.post.mockResolvedValue({ data: {} });
  host = document.createElement("div"); document.body.appendChild(host); root = createRoot(host);
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); globalThis.IS_REACT_ACT_ENVIRONMENT = false; });
const showRoute = () => act(async () => root.render(<MemoryRouter initialEntries={["/marketplace-hub"]}><Suspense fallback={<p>جارٍ فتح الصفحة</p>}><AppRoutes /></Suspense></MemoryRouter>));
const showPage = () => act(async () => root.render(<MarketplaceHub />));

test("the registered App route mounts the real isolated hub for an authenticated owner", async () => {
  await showRoute();
  expect(host.querySelector('[data-testid="hub-layout"] .marketplace-hub')).not.toBeNull();
  expect(host.textContent).toContain("بيانات اصطناعية");
  expect(overviewGet).toHaveBeenCalledTimes(1);
  expect(overviewGet.mock.calls[0][0]).toBe("/marketplace-hub/overview");
  expect(api.post).not.toHaveBeenCalled();
});

test.each(["read", "write"])("an explicit %s page grant reaches the hub and follows authoritative API management capability", async (mode) => {
  auth({ id: "synthetic-employee", role: "user", created_by: "synthetic-owner", web_page_access: { pages: [grant(mode)] } });
  overviewGet.mockResolvedValue({ data: overview({ can_manage: mode === "write" }) });
  await showRoute();
  const form = host.querySelector('[data-testid="account-form"]');
  expect(form).not.toBeNull();
  expect(form.querySelector("button").disabled).toBe(mode === "read");
  await act(async () => form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));
  if (mode === "read") expect(api.post).not.toHaveBeenCalled();
  else expect(api.post.mock.calls[0][0]).toBe("/marketplace-hub/accounts");
});

test("an employee without the marketplace page grant cannot mount the page or start its API requests", async () => {
  auth({ id: "synthetic-employee", role: "user", web_page_access: { pages: [] } });
  await showRoute();
  expect(host.querySelector(".marketplace-hub")).toBeNull();
  expect(host.textContent).toContain("لم تُمنح صفحات");
  expect(api.get).not.toHaveBeenCalled();
});

test("a legacy employee with broad permissions still needs an explicit marketplace page grant", async () => {
  auth({ id: "synthetic-employee", role: "admin", permissions: ["marketplace.manage", "all"] });
  await showRoute();
  expect(host.querySelector(".marketplace-hub")).toBeNull();
  expect(host.querySelector('[data-testid="orders-v2-owner-denied"]')).not.toBeNull();
  expect(api.get).not.toHaveBeenCalled();
});

test("the owner navigation exposes the new section and identifies it as a Mezan V2 route", async () => {
  expect(isMezanV2Route("/marketplace-hub")).toBe(true);
  expect(activeNavigationSection({ pathname: "/marketplace-hub", search: "" })?.id).toBe("marketplace");
  await act(async () => root.render(<MemoryRouter initialEntries={["/marketplace-hub"]}><NavigationShell location={{ pathname: "/marketplace-hub", search: "" }} /></MemoryRouter>));
  const entry = host.querySelector('[data-testid="mezan-v2-primary-marketplace"]');
  expect(entry.textContent).toContain("قنوات البيع");
  expect(entry.getAttribute("href")).toBe("/marketplace-hub");
});

test("the employee navigation shows only the granted section and its exact marketplace link", async () => {
  await act(async () => root.render(<MemoryRouter initialEntries={["/marketplace-hub"]}><EmployeeWebLayout pages={[grant("read")]}><p>تجربة الموظف</p></EmployeeWebLayout></MemoryRouter>));
  const entry = host.querySelector('[data-testid="mezan-v2-primary-marketplace"]');
  expect(entry).not.toBeNull();
  expect(host.querySelector('[data-testid="mezan-v2-primary-orders"]')).toBeNull();
  await act(async () => entry.click());
  const link = host.querySelector('[data-testid="mezan-v2-secondary-link-marketplace"]');
  expect(link.getAttribute("href")).toBe("/marketplace-hub");
});

test("Salla remains uninspected rather than falsely reporting its current live connection as disconnected", async () => {
  await showPage();
  const status = host.querySelector('[data-testid="channel-salla"] .marketplace-connection');
  expect(status.textContent).toContain("غير مفحوص");
  expect(status.textContent).not.toContain("غير متصل");
});

test("truncated staging results disclose the subset and excluded platform or unproven fulfillment lines", async () => {
  overviewGet.mockResolvedValue({ data: overview({ truncated: true, component_preview: {
    requirements: [{ component_sku: "SYNTHETIC-COMPONENT", required_units: 3 }],
    unknown_lines: 1, excluded_platform_lines: 2, unproven_fulfillment_lines: 4, synthetic: true, stock_effect: false,
  } }) });
  await showPage();
  expect(host.querySelector('[data-testid="overview-truncated"]')).not.toBeNull();
  const preview = host.querySelector('[data-testid="component-preview"]');
  expect(preview.textContent).not.toContain("لجميع الطلبات التجريبية");
  expect(preview.querySelector('[data-testid="excluded-platform-lines"]').textContent).toContain("2");
  expect(preview.querySelector('[data-testid="unproven-fulfillment-lines"]').textContent).toContain("4");
});

test("missing management capability cannot enable writes when the API omits its grant result", async () => {
  const data = overview(); delete data.can_manage;
  overviewGet.mockResolvedValue({ data });
  await showPage();
  const form = host.querySelector('[data-testid="account-form"]');
  expect(form.querySelector("button").disabled).toBe(true);
  await act(async () => form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));
  expect(api.post).not.toHaveBeenCalled();
});

test.each(["read", "write"])("the real employee route keeps persisted conflict resolution restricted to an explicit %s management capability", async (mode) => {
  auth({ id: "synthetic-employee", role: "user", created_by: "synthetic-owner", web_page_access: { pages: [grant(mode)] } });
  const pendingConflict = {
    channel: "amazon_sa", seller_id: "synthetic-seller-a", external_order_id: "synthetic-order-conflict",
    status: "confirmed", currency: "SAR", fulfillment: "merchant", occurred_at: "2026-12-30T10:00:00+00:00", revision: 7,
    review_status: "conflicted", review_required: true, lines: [],
    conflicts: [{ event_id: "synthetic-conflict-event", reason: "state_regression", status: "open", candidate: {
      status: "pending", occurred_at: "2026-12-30T10:00:01+00:00", lines: [],
    } }],
  };
  overviewGet.mockResolvedValue({ data: overview({ can_manage: mode === "write", orders: [pendingConflict] }) });
  await showRoute();
  const note = host.querySelector('[data-testid="review-note"]');
  const button = host.querySelector('[data-testid="review-resolve"]');
  expect(button.disabled).toBe(true);
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value").set.call(note, "قرار اصطناعي بإبقاء الحالة المثبتة");
    note.dispatchEvent(new Event("input", { bubbles: true }));
  });
  expect(button.disabled).toBe(mode === "read");
  await act(async () => host.querySelector('[data-testid="review-form"]').dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));
  if (mode === "read") expect(api.post).not.toHaveBeenCalled();
  else {
    expect(api.post.mock.calls[0][0]).toBe("/marketplace-hub/reviews/resolve");
    expect(api.post.mock.calls[0][1]).toMatchObject({ event_id: "synthetic-conflict-event", expected_revision: 7, decision: "retain_confirmed" });
    // The mocked server still returns an open conflict: the page must retain it.
    expect(host.querySelector('[data-testid="order-review-required"]')).not.toBeNull();
  }
});
