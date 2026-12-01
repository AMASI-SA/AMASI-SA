import { act } from "react-dom/test-utils";
import { createRoot } from "react-dom/client";
import { renderToStaticMarkup } from "react-dom/server";

import AdsExecutiveBreakdownTable, {
    buildAdsExecutiveMetricRows,
} from "./AdsExecutiveBreakdownTable";
import { normalizeDashboardAdsSpend } from "../services/dashboardAdsSpend";

const data = {
    providers: {
        snapchat: {
            spend_sar: 375.44,
            salla_sales_sar: 550,
            salla_orders: 2,
            platform_cost_per_order_sar: 37.54,
            actual_roas: 1.46,
        },
        tiktok: {
            spend_sar: 0,
            salla_sales_sar: 0,
            salla_orders: 0,
            platform_cost_per_order_sar: null,
            actual_roas: null,
        },
        meta: {
            spend_sar: 200,
            salla_sales_sar: 400,
            salla_orders: 1,
            platform_cost_per_order_sar: 50,
            actual_roas: 2,
        },
        google: {
            spend_sar: 0,
            salla_sales_sar: 0,
            salla_orders: 0,
            platform_cost_per_order_sar: null,
            actual_roas: null,
        },
    },
    total: {
        spend_sar: 575.44,
        salla_sales_sar: 950,
        salla_orders: 3,
        platform_cost_per_order_sar: 41.1,
        actual_roas: 1.65,
    },
    coverage: { salla_unattributed_orders: 1 },
};

test("calculates cost per order from platform spend and Salla orders", () => {
    const rows = buildAdsExecutiveMetricRows(data);

    expect(rows.find((row) => row.key === "orders")).toMatchObject({
        source: "سلة",
        total: 3,
    });
    expect(rows.find((row) => row.key === "sales")).toMatchObject({
        source: "سلة",
        total: 950,
    });
    expect(rows.find((row) => row.key === "cost_per_order")).toMatchObject({
        source: "صرف المنصة ÷ طلبات سلة",
        total: 575.44 / 3,
    });
    expect(rows.find((row) => row.key === "cost_per_order")?.values).toMatchObject({
        snapchat: 375.44 / 2,
        meta: 200,
        tiktok: null,
        google: null,
    });
});

test("ignores Snapchat platform CPA when it conflicts with Salla orders", () => {
    const rows = buildAdsExecutiveMetricRows({
        providers: {
            snapchat: {
                spend_sar: 1942.94,
                salla_orders: 15,
                platform_cost_per_order_sar: 323.82,
            },
        },
        total: { spend_sar: 1942.94, salla_orders: 15 },
    });
    const costPerOrder = rows.find((row) => row.key === "cost_per_order");

    expect(costPerOrder.values.snapchat).toBeCloseTo(129.53, 2);
    expect(costPerOrder.values.snapchat).not.toBe(323.82);
});

const incompleteGoogleEvidence = {
    connected: true, total_sar: null, status: "incomplete", data_state: "unknown_incomplete",
    amount_available: false, known_total_sar: 96.48, account_count: 3,
    reason_codes: ["google_native_account_day_missing"],
};

function googlePartialTable(evidence = incompleteGoogleEvidence, spend = null, tableProps = {}) {
    const payload = { providers: { google: { spend_sar: spend, salla_sales_sar: 1196.98,
        salla_orders: 5, actual_roas: null, platform_cost_per_order_sar: null } },
        total: { spend_sar: null, salla_sales_sar: 1196.98, salla_orders: 5, actual_roas: null } };
    const before = buildAdsExecutiveMetricRows(payload);
    const host = document.createElement("div");
    host.innerHTML = renderToStaticMarkup(<AdsExecutiveBreakdownTable data={payload} googleSpendEvidence={evidence} {...tableProps} />);
    expect(buildAdsExecutiveMetricRows(payload)).toEqual(before);
    const table = host.querySelector('[data-testid="ads-executive-breakdown-table"]');
    const column = Array.from(table.querySelectorAll("thead th")).findIndex((cell) => cell.textContent === "Google Ads");
    const rows = Array.from(table.querySelectorAll("tbody tr"));
    return { payload, rows, google: rows.map((row) => row.children[column].textContent) };
}

test("Google known evidence changes only the spend display, not total, commerce, CPA or ROAS", () => {
    const { payload, rows, google } = googlePartialTable();
    expect(google).toEqual(["المتاح 96.48 ر.س · غير مكتمل", "1,196.98", "5", "—", "—"]);
    expect(rows[0].lastElementChild.textContent).toBe("—");
    expect(payload.providers.google.spend_sar).toBeNull();
    expect(payload.total.spend_sar).toBeNull();
    expect(payload.providers.google.actual_roas).toBeNull();
    expect(payload.providers.google.platform_cost_per_order_sar).toBeNull();
});

test("available portfolio total annotates only the spend total without inventing final metrics", () => {
    const { payload, rows } = googlePartialTable(incompleteGoogleEvidence, null, {
        fromDate: "2026-08-05", toDate: "2026-08-05",
        platformSpendEvidence: {
            date_from: "2026-08-05", date_to: "2026-08-05", total_sar: null,
            known_total_sar: 1405.65,
            spend_quality: { status: "incomplete", amount_available: false },
        },
    });
    expect(rows.map((row) => row.lastElementChild.textContent)).toEqual([
        "المتاح 1,405.65 ر.س · غير مكتمل", "1,196.98", "5", "—", "—",
    ]);
    expect(payload.total.spend_sar).toBeNull();
    expect(payload.total.actual_roas).toBeNull();
});

test.each([0, "0", false, true, null, "", " ", -1, NaN, Infinity, {}, []])(
    "unknown or invalid Google known amount %p cannot replace a missing full spend", (known_total_sar) => {
        const { google } = googlePartialTable({ ...incompleteGoogleEvidence, known_total_sar });
        expect(google[0]).toBe("—");
    },
);

test.each([
    { connected: false }, { connected: "true" }, { amount_available: true }, { amount_available: "false" },
    { status: undefined, data_state: undefined },
])("Google partial display requires typed unavailable and incomplete evidence %p", (override) => {
    const { google } = googlePartialTable({ ...incompleteGoogleEvidence, ...override });
    expect(google[0]).toBe("—");
});

test.each([0, 12.5])("canonical Google spend %s wins over partial known metadata", (spend) => {
    const { google } = googlePartialTable(incompleteGoogleEvidence, spend);
    expect(google[0]).toBe(spend.toFixed(2));
});

function tiktokPartialTable({ state = {}, snapshot = {}, selected = {} } = {}) {
    const payload = {
        providers: { tiktok: { spend_sar: null, salla_sales_sar: 200, salla_orders: 4, actual_roas: null } },
        total: { spend_sar: null, salla_sales_sar: 200, salla_orders: 4, actual_roas: null },
    };
    const evidence = normalizeDashboardAdsSpend({
        date_from: "2026-11-30", date_to: "2026-11-30", timezone: "Asia/Riyadh",
        total_sar: null, known_total_sar: 100,
        provider_totals_sar: { snapchat: 20, meta: 30, google: 40, tiktok: null },
        providers: { tiktok: {
            connected: true, total_sar: null, daily_source: "native_account_facts",
            data_quality: "incomplete", amount_available: false, known_total_sar: 10,
            amount_complete: false, coverage_complete: false, ...state,
        } },
        spend_quality: { status: "incomplete", amount_available: false, amount_complete: false },
        ...snapshot,
    });
    const before = JSON.parse(JSON.stringify({ payload, evidence }));
    const host = document.createElement("div");
    host.innerHTML = renderToStaticMarkup(<AdsExecutiveBreakdownTable data={payload}
        platformSpendEvidence={evidence} fromDate="2026-11-30" toDate="2026-11-30" {...selected} />);
    expect({ payload, evidence }).toEqual(before);
    const table = host.querySelector('[data-testid="ads-executive-breakdown-table"]');
    const column = Array.from(table.querySelectorAll("thead th")).findIndex((cell) => cell.textContent === "TikTok");
    const rows = Array.from(table.querySelectorAll("tbody tr"));
    return { payload, evidence, rows, tiktok: rows.map((row) => row.children[column].textContent) };
}

test("executive TikTok partial display retains known spend without completing totals or ratios", () => {
    const { payload, evidence, rows, tiktok } = tiktokPartialTable();
    expect(tiktok).toEqual(["المتاح 10.00 ر.س · غير مكتمل", "200.00", "4", "—", "—"]);
    expect(rows[0].lastElementChild.textContent).toBe("المتاح 100.00 ر.س · غير مكتمل");
    expect(payload.providers.tiktok.spend_sar).toBeNull();
    expect(payload.total.spend_sar).toBeNull();
    expect(payload.total.actual_roas).toBeNull();
    expect(evidence.provider_totals_sar.tiktok).toBeNull();
    expect(evidence.total_sar).toBeNull();
    expect(evidence.spend_quality.amount_available).toBe(false);
});

test.each([
    { fromDate: "2026-11-29", toDate: "2026-11-29" },
    { fromDate: undefined, toDate: undefined },
])("executive TikTok partial display rejects an unbound selected period %p", (selected) => {
    const { rows, tiktok } = tiktokPartialTable({ selected });
    expect(tiktok[0]).toBe("—");
    expect(rows[0].lastElementChild.textContent).toBe("—");
});

test.each([
    { known_total_sar: 0 }, { known_total_sar: undefined }, { known_total_sar: false },
    { total_sar: undefined }, { amount_available: undefined },
    { daily_source: "legacy" }, { coverage_complete: true },
])("executive TikTok partial display requires the existing source authority %p", (state) => {
    const { tiktok, evidence } = tiktokPartialTable({ state });
    expect(tiktok[0]).toBe("—");
    expect(evidence.provider_totals_sar.tiktok).toBeNull();
});

test.each([0, 12.5])("executive TikTok full amount %s wins over stale partial metadata", (amount) => {
    const { tiktok } = tiktokPartialTable({
        state: { total_sar: amount, amount_available: true, amount_complete: true, coverage_complete: true },
        snapshot: { provider_totals_sar: { snapchat: 20, meta: 30, google: null, tiktok: amount } },
    });
    expect(tiktok[0]).toBe(amount.toFixed(2));
});


test("renders all approved metric rows", () => {
    globalThis.IS_REACT_ACT_ENVIRONMENT = true;
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    act(() => root.render(<AdsExecutiveBreakdownTable data={data} />));

    expect(
        container.querySelector('[data-testid="ads-executive-breakdown-table"]'),
    ).not.toBeNull();
    expect(container.textContent).toContain("متوسط تكلفة الطلب");
    expect(container.textContent).toContain("المبيعات / العائد");
    expect(container.textContent).toContain("مبيعات سلة ÷ صرف المنصة");

    act(() => root.unmount());
    container.remove();
    globalThis.IS_REACT_ACT_ENVIRONMENT = false;
});


function accountExpenseView(accounts, inspect) {
    globalThis.IS_REACT_ACT_ENVIRONMENT = true;
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);
    try {
        act(() => root.render(<AdsExecutiveBreakdownTable data={data} snapchatAccounts={accounts} />));
        inspect(container);
    } finally {
        act(() => root.unmount());
        container.remove();
        globalThis.IS_REACT_ACT_ENVIRONMENT = false;
    }
}

const accountExpenses = [
    { account_id: "USD.A", display_name: "US storefront", currency: "USD", projection_timezone: "Asia/Riyadh", total_native: 21.685333, total_sar: 81.32,
        quality: { amount_available: true, provisional: true, status: "provisional", observed_at: "2026-10-26T00:00:00Z" } },
    { account_id: "__proto__", display_name: "Saudi storefront", currency: "SAR", projection_timezone: "Asia/Riyadh", total_native: null, total_sar: null,
        quality: { amount_available: false, status: "incomplete" } },
];

test("separates account expenses and retains server totals and other platforms", () => {
    accountExpenseView(accountExpenses, (container) => {
        const accounts = container.querySelector('[data-testid="ads-executive-snapchat-account-table"]');
        expect(accounts.textContent).toContain("سناب الدولار");
        expect(accounts.textContent).toContain("سناب السعودي");
        expect(accounts.textContent).toContain("21.69 USD");
        expect(accounts.textContent).toContain("81.32 ر.س");
        expect(accounts.textContent).toContain("غير مكتمل");
        expect(accounts.textContent).not.toContain("المبيعات");
        expect(accounts.textContent).not.toContain("الطلبات");
        expect(accounts.querySelector("time").dateTime).toBe("2026-10-26T00:00:00Z");
        const providers = container.querySelector('[data-testid="ads-executive-breakdown-table"]');
        expect(providers.textContent).not.toContain("Snapchat");
        expect(providers.textContent).not.toContain("375.44");
        expect(providers.textContent).toContain("Meta");
        expect(providers.textContent).toContain("TikTok");
        expect(providers.textContent).toContain("Google Ads");
        expect(providers.textContent).toContain("575.44");
        expect(buildAdsExecutiveMetricRows(data).find((row) => row.key === "spend").total).toBe(575.44);
    });
});

test("renders observed account zero without copying platform commerce", () => {
    accountExpenseView([accountExpenses[0], { ...accountExpenses[1], total_native: 0, total_sar: 0,
        quality: { amount_available: true, provisional: true, status: "provisional" } }], (container) => {
        const row = container.querySelector('[data-testid="snapchat-expense-__proto__"]');
        expect(row.textContent).toContain("0.00 SAR");
        expect(row.textContent).toContain("0.00 ر.س");
        expect(row.textContent).toContain("أولي");
        expect(row.textContent).not.toContain("550");
    });
});

test.each([false, null, "", -1, Infinity, {}, []])("rejects invalid account expense %p", (total_sar) => {
    accountExpenseView([{ ...accountExpenses[0], total_sar }], (container) => {
        const row = container.querySelector('[data-testid="snapchat-expense-USD.A"]');
        expect(row.textContent).toContain("غير مكتمل");
        expect(row.textContent).not.toContain("21.69");
        expect(row.textContent).not.toContain("0.00 ر.س");
    });
});

test("unknown native currency and amount are not inferred from SAR", () => {
    accountExpenseView([{ ...accountExpenses[0], currency: null, total_native: null, display_name: { bad: "name" } }], (container) => {
        const row = container.querySelector('[data-testid="snapchat-expense-USD.A"]');
        expect(row.textContent).toContain("81.32 ر.س");
        expect(row.textContent).not.toContain("USD");
        expect(row.textContent).not.toContain("[object Object]");
        expect(row.textContent).toContain("—");
    });
});

test("empty accounts and waiting state suppress the aggregate Snapchat fallback", () => {
    for (const accounts of [[], null]) accountExpenseView(accounts, (container) => {
        expect(container.textContent).not.toContain("375.44");
        expect(container.querySelector('[data-testid="ads-executive-snapchat-account-state"]')).not.toBeNull();
    });
});

test("same-currency identities stay separate and repeated identities do not duplicate cost", () => {
    const second = { ...accountExpenses[0], account_id: "USD.B", display_name: "Second storefront", total_sar: 25 };
    accountExpenseView([accountExpenses[0], second, accountExpenses[0], { ...second, account_id: {} }], (container) => {
        const rows = container.querySelectorAll('[data-testid="ads-executive-snapchat-account-table"] tbody tr');
        expect(rows).toHaveLength(2);
        expect(rows[0].textContent).toContain("81.32");
        expect(rows[1].textContent).toContain("25.00");
    });
});


test("mismatched projection timezone does not authorize account expense", () => {
    accountExpenseView([{ ...accountExpenses[0], projection_timezone: "America/Los_Angeles" }], (container) => {
        const row = container.querySelector('[data-testid="snapchat-expense-USD.A"]');
        expect(row.textContent).toContain("غير مكتمل");
        expect(row.textContent).not.toContain("81.32 ر.س");
        expect(row.textContent).not.toContain("21.69");
    });
});


test.each(["matching", "wrong amount", "wrong executive period", "zero", "unknown"])(
    "executive table isolates complete Meta metrics from incomplete TikTok (%s)", (fault) => {
        const day = "2026-11-30";
        const metaSpend = fault === "zero" ? 0 : 30;
        const payload = {
            providers: {
                meta: { spend_sar: metaSpend, salla_sales_sar: 60, salla_orders: 2, actual_roas: metaSpend ? 2 : null },
                tiktok: { spend_sar: null, salla_sales_sar: 200, salla_orders: 4, actual_roas: null },
            },
            total: { spend_sar: null, salla_sales_sar: 260, salla_orders: 6, actual_roas: null },
        };
        const actual = fault === "wrong amount" ? 31 : metaSpend;
        const evidence = normalizeDashboardAdsSpend({
            date_from: day, date_to: day, timezone: "Asia/Riyadh", total_sar: null, known_total_sar: actual + 10,
            provider_totals_sar: { meta: actual, tiktok: null },
            providers: {
                meta: { connected: true, daily_available: fault !== "unknown", total_sar: actual, data_quality: "complete" },
                tiktok: { connected: true, daily_available: false, total_sar: null, daily_source: "native_account_facts",
                    data_quality: "incomplete", amount_available: false, known_total_sar: 10 },
            },
            spend_quality: { status: "incomplete", amount_available: false, amount_complete: false },
        });
        const host = document.createElement("div");
        host.innerHTML = renderToStaticMarkup(<AdsExecutiveBreakdownTable data={payload}
            platformSpendEvidence={evidence} fromDate={day} toDate={day} financialMetricsPending
            executivePeriodMatches={fault !== "wrong executive period"} />);
        const table = host.querySelector('[data-testid="ads-executive-breakdown-table"]');
        const columns = Array.from(table.querySelectorAll("thead th")).map((cell) => cell.textContent);
        const rows = Array.from(table.querySelectorAll("tbody tr"));
        const cells = (key) => rows.map((row) => row.children[columns.indexOf(key)].textContent);
        expect(cells("Meta").slice(-2)).toEqual(fault === "matching" ? ["15.00", "2.00×"] : fault === "zero" ? ["0.00", "—"] : ["—", "—"]);
        expect(cells("TikTok").slice(-2)).toEqual(["—", "—"]);
        expect(rows.slice(-2).map((row) => row.lastElementChild.textContent)).toEqual(["—", "—"]);
    },
);
