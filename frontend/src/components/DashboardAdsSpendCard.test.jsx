import React, { act } from "react";
import { createRoot } from "react-dom/client";
import { renderToStaticMarkup } from "react-dom/server";
import { addDaysISO, todaySA } from "../lib/dates";
import * as accountResults from "../lib/dashboardAdsAccountResults";
import {
    DashboardAdsSpendCardContent,
    selectedPeriodLabel,
    default as DashboardAdsSpendCard,
} from "./DashboardAdsSpendCard";
import { getDashboardAdsSpend, normalizeDashboardAdsSpend } from "../services/dashboardAdsSpend";

jest.mock("../services/dashboardAdsSpend", () => ({
    ...jest.requireActual("../services/dashboardAdsSpend"), getDashboardAdsSpend: jest.fn(),
}));

let mockAccountChartPoints = [];
let mockAccountChartLines = [];
beforeEach(() => { mockAccountChartPoints = []; mockAccountChartLines = []; });

jest.mock("recharts", () => ({
    ResponsiveContainer: ({ children }) => <div>{children}</div>,
    LineChart: ({ children, data }) => { mockAccountChartPoints = data; return <div>{children}</div>; },
    Line: ({ name, dataKey, connectNulls, dot, stroke, strokeWidth }) => { mockAccountChartLines.push({ name, dataKey, connectNulls, dot, stroke, strokeWidth }); return <div>{`line:${name}`}</div>; },
    CartesianGrid: () => null,
    Legend: () => null,
    Tooltip: () => null,
    XAxis: ({ dataKey }) => <div>{`axis:${dataKey}`}</div>,
    YAxis: () => null,
}));


function providers({ hourly = true } = {}) {
    return {
        snapchat: {
            connected: true,
            daily_available: true,
            hourly_available: hourly,
        },
        meta: {
            connected: true,
            daily_available: true,
            hourly_available: hourly,
        },
        tiktok: {
            connected: true,
            daily_available: true,
            hourly_available: hourly,
        },
        google: {
            connected: true,
            daily_available: true,
            hourly_available: hourly,
        },
    };
}

test("mounted card reloads saved Google spend without a page refresh and stops polling on unmount", async () => {
    jest.useFakeTimers(); globalThis.IS_REACT_ACT_ENVIRONMENT = true;
    const previousVisibility = Object.getOwnPropertyDescriptor(document, "visibilityState");
    Object.defineProperty(document, "visibilityState", { configurable: true, value: "visible" });
    let google = 7.5;
    getDashboardAdsSpend.mockImplementation(async () => ({ provider_totals_sar: { snapchat: 0, meta: 0, tiktok: 0, google }, providers: providers(), daily_spend: [], hourly_spend: [], total_spend_sar: google, currency: "SAR" }));
    const host = document.createElement("div"); document.body.appendChild(host); const root = createRoot(host);
    try {
        await act(async () => root.render(<DashboardAdsSpendCard fromDate="2026-10-13" toDate="2026-10-13" />));
        expect(host.textContent).toContain("7.5");
        google = 14.25;
        await act(async () => jest.advanceTimersByTime(5 * 60_000));
        expect(host.textContent).toContain("14.25");
        expect(getDashboardAdsSpend.mock.calls.some(([input]) => input.dateFrom === "2026-10-13" && input.dateTo === "2026-10-13" && input.refresh === false)).toBe(true);
        await act(async () => root.unmount());
        const completed = getDashboardAdsSpend.mock.calls.length;
        await act(async () => jest.advanceTimersByTime(10 * 60_000));
        expect(getDashboardAdsSpend).toHaveBeenCalledTimes(completed);
    } finally {
        host.remove(); jest.useRealTimers();
        if (previousVisibility) Object.defineProperty(document, "visibilityState", previousVisibility); else delete document.visibilityState;
    }
});


test("renders four original hourly provider lines for one selected day", () => {
    const html = renderToStaticMarkup(
        <DashboardAdsSpendCardContent
            fromDate="2026-07-15"
            toDate="2026-07-15"
            data={{
                total_sar: 8873.97,
                provider_totals_sar: {
                    snapchat: 8188.42,
                    meta: 668.05,
                    tiktok: 10,
                    google: 7.5,
                },
                providers: providers(),
                daily_spend: [
                    {
                        date: "2026-07-15",
                        snapchat: 8188.42,
                        meta: 668.05,
                        tiktok: 10,
                        google: 7.5,
                        booked_ad_expense_sar: 999999,
                    },
                ],
                hourly_spend: Array.from({ length: 24 }, (_, hourIndex) => ({
                    date: "2026-07-15",
                    hour_index: hourIndex,
                    hour: `${String(hourIndex).padStart(2, "0")}:00`,
                    snapchat: hourIndex === 10 ? 350.25 : 0,
                    meta: hourIndex === 10 ? 25 : 0,
                    tiktok: hourIndex === 10 ? 5 : 0,
                    google: hourIndex === 10 ? 7.5 : 0,
                })),
            }}
            onRefresh={() => {}}
        />,
    );

    expect(html).toContain("صرفيات منصات الإعلانات");
    expect(html).toContain("صرفيات يوم 2026-07-15");
    expect(html).toContain('data-chart-granularity="hour"');
    expect(html).toContain("8,873.97 ر.س");
    expect(html).toContain("axis:hour");
    expect(html).toContain("line:سناب شات");
    expect(html).toContain("line:ميتا");
    expect(html).toContain("line:تيك توك");
    expect(html).toContain("line:Google Ads");
    expect(html).toContain("dashboard-ads-provider-google");
    expect(html).toContain("بيانات ساعية أصلية");
    expect(html).not.toContain("المصروف المحاسبي");
    expect(html).not.toContain("999,999.00 ر.س");
    expect(html).toContain("dashboard-ads-spend-hourly-chart");
});


test("renders four platform lines by day for a multi-day range", () => {
    const html = renderToStaticMarkup(
        <DashboardAdsSpendCardContent
            fromDate="2026-07-14"
            toDate="2026-07-15"
            data={{
                total_sar: 220,
                provider_totals_sar: {
                    snapchat: 50,
                    meta: 70,
                    tiktok: 90,
                    google: 10,
                },
                providers: providers({ hourly: false }),
                daily_spend: [
                    { date: "2026-07-14", snapchat: 10, meta: 20, tiktok: 30, google: 4 },
                    { date: "2026-07-15", snapchat: 40, meta: 50, tiktok: 60, google: 6 },
                ],
            }}
            onRefresh={() => {}}
        />,
    );

    expect(html).toContain('data-chart-granularity="day"');
    expect(html).toContain("axis:date");
    expect(html).toContain("line:سناب شات");
    expect(html).toContain("line:ميتا");
    expect(html).toContain("line:تيك توك");
    expect(html).toContain("line:Google Ads");
    expect(html).not.toContain("المصروف المحاسبي");
    expect(html).toContain("220.00 ر.س");
    expect(html).toContain("بيانات يومية أصلية");
});


test("shows a truthful state for a connected platform without hourly facts", () => {
    const html = renderToStaticMarkup(
        <DashboardAdsSpendCardContent
            fromDate="2026-07-15"
            toDate="2026-07-15"
            data={{
                total_sar: 100,
                provider_totals_sar: {
                    snapchat: 100,
                    meta: null,
                    tiktok: null,
                    google: null,
                },
                providers: {
                    ...providers(),
                    google: {
                        connected: true,
                        daily_available: false,
                        hourly_available: false,
                    },
                },
                hourly_spend: Array.from({ length: 24 }, (_, hourIndex) => ({
                    date: "2026-07-15",
                    hour_index: hourIndex,
                    hour: `${String(hourIndex).padStart(2, "0")}:00`,
                    snapchat: 1,
                    meta: null,
                    tiktok: null,
                    google: null,
                })),
            }}
            onRefresh={() => {}}
        />,
    );

    expect(html).toContain("بانتظار البيانات");
    expect(html).toContain("لا بيانات");
    expect(html).not.toContain("line:Google Ads");
});


test("labels the temporary TikTok Make daily-total marker truthfully", () => {
    const html = renderToStaticMarkup(
        <DashboardAdsSpendCardContent
            fromDate="2026-08-26"
            toDate="2026-08-26"
            data={{
                total_sar: 308.17,
                provider_totals_sar: {
                    snapchat: null,
                    meta: null,
                    tiktok: 308.17,
                    google: null,
                },
                providers: {
                    ...providers({ hourly: false }),
                    tiktok: {
                        connected: true,
                        daily_available: true,
                        hourly_available: true,
                        hourly_source: "make_daily_total_marker",
                    },
                },
                hourly_spend: Array.from({ length: 24 }, (_, hourIndex) => ({
                    date: "2026-08-26",
                    hour_index: hourIndex,
                    hour: `${String(hourIndex).padStart(2, "0")}:00`,
                    snapchat: null,
                    meta: null,
                    tiktok: hourIndex === 16 ? 308.17 : null,
                    google: null,
                })),
            }}
            onRefresh={() => {}}
        />,
    );

    expect(html).toContain("line:تيك توك");
    expect(html).toContain("إجمالي Make عند آخر تحديث");
    expect(html).toContain("line:تيك توك · إجمالي اليوم عند آخر تحديث");
    expect(html).not.toContain("بيانات ساعية أصلية");
});


test("uses Riyadh today and yesterday labels", () => {
    const today = todaySA();
    const yesterday = addDaysISO(today, -1);

    expect(selectedPeriodLabel(today, today)).toContain("صرفيات اليوم");
    expect(selectedPeriodLabel(yesterday, yesterday)).toContain("صرفيات أمس");
    expect(selectedPeriodLabel("2026-08-01", "2026-08-04"))
        .toBe("من 2026-08-01 إلى 2026-08-04");
});


function midnightSpend({ amount = null, available = false, provisional = false, connected = true, hour = null,
    knownTotal = null, knownAllTotal = null } = {}) {
    return normalizeDashboardAdsSpend({
        date_from: "2026-10-26", date_to: "2026-10-26", chart_granularity: "hour",
        provider_totals_sar: { snapchat: amount, meta: 20, tiktok: 5, google: 7.5 },
        total_sar: amount === null ? null : amount + 32.5,
        known_total_sar: knownAllTotal,
        providers: {
            ...providers(),
            snapchat: { ...providers().snapchat, connected,
                amount_available: available, amount_complete: available && !provisional,
                provisional, data_quality: available ? provisional ? "provisional" : "complete" : "incomplete",
                known_total_sar: knownTotal, known_account_count: knownTotal === null ? 0 : 1,
                incomplete_account_count: available ? 0 : 1,
                data_state: available ? provisional ? "provisional_data" : "confirmed_zero" : "unknown_incomplete",
                reason_codes: available ? ["open_riyadh_day_reconciliation_pending"]
                    : ["unified_projection_financial_reconciliation_or_fx_incomplete"] },
        },
        spend_quality: { status: available ? provisional ? "provisional" : "complete" : "incomplete",
            amount_available: available, amount_complete: available && !provisional, provisional },
        daily_spend: [{ date: "2026-10-26", snapchat: 81.32, meta: 20, tiktok: 5, google: 7.5 }],
        hourly_spend: [{ date: "2026-10-26", hour_index: 0, hour: "00:00", snapchat: hour, meta: 20, tiktok: 5, google: 7.5 }],
    });
}


function midnightMarkup(data) {
    const host = document.createElement("div");
    host.innerHTML = renderToStaticMarkup(<DashboardAdsSpendCardContent
        fromDate="2026-10-26" toDate="2026-10-26" data={data} onRefresh={() => {}} />);
    return host;
}


function googlePartialCard({ known = 96.48, complete = false, selected = "2026-11-11" } = {}) {
    const amount = complete ? 0 : null;
    const data = normalizeDashboardAdsSpend({
        date_from: "2026-11-11", date_to: "2026-11-11", total_sar: amount,
        provider_totals_sar: { google: amount },
        providers: { google: { connected: true, total_sar: amount,
            status: complete ? "complete" : "incomplete", data_quality: complete ? "complete" : "incomplete",
            data_state: complete ? "confirmed_data" : "unknown_incomplete",
            amount_available: complete, amount_complete: complete, known_total_sar: known,
            account_count: 3, reason_codes: complete ? [] : ["google_native_account_day_missing"] } },
        spend_quality: { status: complete ? "complete" : "incomplete", amount_available: complete },
    });
    const before = JSON.parse(JSON.stringify(data));
    const host = document.createElement("div");
    host.innerHTML = renderToStaticMarkup(<DashboardAdsSpendCardContent
        data={data} fromDate={selected} toDate={selected} />);
    expect(data).toEqual(before);
    return { data, host, google: host.querySelector('[data-testid="dashboard-ads-provider-google"]') };
}

test("shows known Google partial spend while canonical Google and total amounts stay unknown", () => {
    const { data, host, google } = googlePartialCard();
    expect(google.textContent).toContain("المتاح 96.48 ر.س · غير مكتمل");
    expect(google.textContent).not.toContain("لا بيانات");
    expect(data.provider_totals_sar.google).toBeNull();
    expect(data.total_sar).toBeNull();
    expect(host.querySelector('[data-testid="dashboard-ads-spend-total"]').textContent).toContain("بيانات غير مكتملة");
    expect(host.textContent).not.toContain("line:Google Ads");
});

test.each([0, false, null, " "])("unknown Google amount %p does not become an observed zero", (known) => {
    const { google } = googlePartialCard({ known });
    expect(google.textContent).not.toContain("المتاح");
    expect(google.textContent).not.toContain("0.00 ر.س");
});

test("Google partial card excludes evidence from another selected period", () => {
    const { google } = googlePartialCard({ selected: "2026-11-12" });
    expect(google.textContent).not.toContain("96.48");
});

test("complete Google zero uses the ordinary numeric path despite stale known metadata", () => {
    const { google } = googlePartialCard({ complete: true });
    expect(google.textContent).toContain("0.00 ر.س");
    expect(google.textContent).not.toContain("المتاح");
    expect(google.textContent).not.toContain("96.48");
});

function tiktokPartialCard({ state = {}, snapshot = {}, fromDate = "2026-11-30", toDate = fromDate } = {}) {
    const data = normalizeDashboardAdsSpend({
        date_from: "2026-11-30", date_to: "2026-11-30", timezone: "Asia/Riyadh",
        total_sar: null, known_total_sar: 100,
        provider_totals_sar: { snapchat: 20, meta: 30, google: 40, tiktok: null },
        providers: { tiktok: {
            connected: true, connection_status: "connected", total_sar: null,
            daily_source: "native_account_facts", data_quality: "incomplete",
            amount_available: false, known_total_sar: 10,
            daily_available: false, hourly_available: true, hourly_source: "provider_native",
            reason_codes: ["tiktok_saved_account_days_incomplete"], ...state,
        } },
        daily_spend: [{ date: "2026-11-30", tiktok: null }],
        hourly_spend: [{ date: "2026-11-30", hour_index: 12, hour: "12:00", tiktok: 10 }],
        spend_quality: { status: "incomplete", amount_available: false, amount_complete: false },
        ...snapshot,
    });
    const before = JSON.parse(JSON.stringify(data));
    const host = document.createElement("div");
    host.innerHTML = renderToStaticMarkup(<DashboardAdsSpendCardContent data={data}
        fromDate={fromDate} toDate={toDate} />);
    expect(data).toEqual(before);
    return { data, host, tiktok: host.querySelector('[data-testid="dashboard-ads-provider-tiktok"]') };
}

test("shows certified positive TikTok partial spend alongside its hourly point without completing provider or portfolio totals", () => {
    const { data, host, tiktok } = tiktokPartialCard();
    expect(tiktok.textContent).toContain("المتاح 10.00 ر.س · غير مكتمل");
    expect(tiktok.textContent).not.toContain("لا بيانات");
    expect(host.querySelector('[data-testid="dashboard-ads-spend-total"]').textContent)
        .toBe("غير مكتمل، المتاح 100.00 ر.س");
    expect(data.provider_totals_sar.tiktok).toBeNull();
    expect(data.providers.tiktok.total_sar).toBeNull();
    expect(data.total_sar).toBeNull();
    expect(data.spend_quality.amount_available).toBe(false);
    expect(data.daily_spend[0].tiktok).toBeNull();
    expect(data.hourly_spend[0].tiktok).toBe(10);
    expect(host.textContent).toContain("line:تيك توك");
});

test.each([0, null, undefined, false, true, "", " ", -1, NaN, Infinity, {}, []])(
    "TikTok partial row rejects unknown or malformed known amount %p without using its hourly point", (known_total_sar) => {
        const { data, tiktok } = tiktokPartialCard({ state: { known_total_sar } });
        expect(tiktok.textContent).not.toContain("المتاح");
        expect(tiktok.textContent).toContain("لا بيانات");
        expect(tiktok.textContent).not.toContain("0.00 ر.س");
        expect(data.hourly_spend[0].tiktok).toBe(10);
        expect(data.provider_totals_sar.tiktok).toBeNull();
    },
);

test.each([
    { connected: false }, { connected: "true" },
    { daily_source: undefined }, { daily_source: "make_daily_total_marker" },
    { data_quality: undefined }, { data_quality: "complete" },
    { amount_available: undefined }, { amount_available: null },
    { amount_available: true }, { amount_available: "false" },
    { amount_complete: true }, { amount_complete: null }, { amount_complete: "false" },
    { coverage_complete: true }, { coverage_complete: null }, { coverage_complete: "false" },
])("TikTok partial row requires compatible native source and coverage evidence %p", (state) => {
    const { data, tiktok } = tiktokPartialCard({ state });
    expect(tiktok.textContent).not.toContain("المتاح");
    expect(data.provider_totals_sar.tiktok).toBeNull();
    expect(data.total_sar).toBeNull();
});

test.each([undefined, "invalid", false, -1, Infinity])(
    "TikTok partial row rejects a non-null raw provider total %p after normalization", (total_sar) => {
        const { data, tiktok } = tiktokPartialCard({ state: {
            total_sar, full_total_explicitly_unknown: true,
        } });
        expect(data.providers.tiktok.full_total_explicitly_unknown).toBe(false);
        expect(tiktok.textContent).not.toContain("المتاح");
    },
);

test.each([undefined, "invalid", false, -1, Infinity])(
    "TikTok partial row rejects a non-null raw portfolio provider total %p after normalization", (total) => {
        const { data, tiktok } = tiktokPartialCard({ snapshot: {
            provider_totals_sar: { tiktok: total },
        } });
        expect(data.providers.tiktok.full_total_explicitly_unknown).toBe(false);
        expect(tiktok.textContent).not.toContain("المتاح");
    },
);

test.each([
    { fromDate: "2026-11-29" }, { toDate: "2026-12-01" },
    { fromDate: null, toDate: null },
    { snapshot: { date_from: undefined } }, { snapshot: { date_to: undefined } },
    { snapshot: { date_from: "2026-11-29" } },
    { snapshot: { date_to: "2026-12-01" } },
])("TikTok partial row requires evidence for the selected period %p", (options) => {
    const { tiktok } = tiktokPartialCard(options);
    expect(tiktok.textContent).not.toContain("المتاح");
    expect(tiktok.textContent).not.toContain("10.00 ر.س");
});

test("complete TikTok zero remains numeric despite stale partial metadata", () => {
    const { data, tiktok } = tiktokPartialCard({
        state: { total_sar: 0, amount_available: true, amount_complete: true,
            coverage_complete: true, data_quality: "complete" },
        snapshot: { provider_totals_sar: { tiktok: 0 } },
    });
    expect(tiktok.textContent).toContain("0.00 ر.س");
    expect(tiktok.textContent).not.toContain("المتاح");
    expect(tiktok.textContent).not.toContain("10.00 ر.س");
    expect(data.providers.tiktok.known_total_sar).toBe(10);
    expect(data.provider_totals_sar.tiktok).toBe(0);
});

test("available portfolio total uses the saved subtotal once across all providers", () => {
    // Synthetic accounts: two Snapchat amounts plus Meta, TikTok and known Google.
    expect((1100.11 + 44.44 + 222.22 + 33.33 + 5.55).toFixed(2)).toBe("1405.65");
    const data = midnightSpend({ knownAllTotal: 1405.65 });
    Object.assign(data.provider_totals_sar, { snapchat: 1144.55, meta: 222.22, tiktok: 33.33, google: null });
    data.providers.google = { connected: true, amount_available: false,
        status: "incomplete", data_state: "unknown_incomplete", known_total_sar: 5.55 };
    const before = JSON.parse(JSON.stringify(data));
    const host = midnightMarkup(data);
    expect(host.querySelector('[data-testid="dashboard-ads-spend-total"]').textContent)
        .toBe("غير مكتمل، المتاح 1,405.65 ر.س");
    expect(data).toEqual(before);
});

test("available portfolio total cannot leak a saved subtotal from another period", () => {
    const data = midnightSpend({ knownAllTotal: 1405.65 });
    data.date_from = "2026-10-25";
    const host = midnightMarkup(data);
    expect(host.querySelector('[data-testid="dashboard-ads-spend-total"]').textContent)
        .toBe("بيانات غير مكتملة");
});

test("available portfolio total does not label default zero as known when every provider is unknown", () => {
    const data = midnightSpend({ knownAllTotal: 0 });
    data.provider_totals_sar = { snapchat: null, meta: null, tiktok: null, google: null };
    const host = midnightMarkup(data);
    expect(host.querySelector('[data-testid="dashboard-ads-spend-total"]').textContent)
        .toBe("بيانات غير مكتملة");
});


test.each([null, 0, 81.32])("connected incomplete Snapchat never presents %s as a full amount or no data", (amount) => {
    const host = midnightMarkup(midnightSpend({ amount }));
    const snapchat = host.querySelector('[data-testid="dashboard-ads-provider-snapchat"]');
    expect(snapchat.textContent).toContain("بيانات غير مكتملة");
    expect(snapchat.textContent).toContain("بانتظار اكتمال بيانات سناب");
    expect(snapchat.textContent).not.toContain("لا بيانات");
    expect(snapchat.textContent).not.toContain("81.32");
    expect(snapchat.textContent).not.toContain("0.00 ر.س");
    expect(host.querySelector('[data-testid="dashboard-ads-spend-total"]').textContent)
        .toBe("بيانات غير مكتملة");
    expect(host.querySelector('[data-testid="dashboard-ads-provider-meta"]').textContent).toContain("20.00 ر.س");
    expect(host.querySelector('[data-testid="dashboard-ads-provider-tiktok"]').textContent).toContain("5.00 ر.س");
    expect(host.querySelector('[data-testid="dashboard-ads-provider-google"]').textContent).toContain("7.50 ر.س");
    expect(host.textContent).not.toContain("line:سناب شات");
    expect(host.textContent).toContain("line:Google Ads");
});


test.each([81.32, 0])("labels available Snapchat amount %s as provisional without inventing hour zero", (amount) => {
    const data = midnightSpend({ amount, available: true, provisional: true });
    const host = midnightMarkup(data);
    const snapchat = host.querySelector('[data-testid="dashboard-ads-provider-snapchat"]');
    expect(snapchat.textContent).toContain(`${amount.toFixed(2)} ر.س · أولي`);
    expect(snapchat.textContent).toContain("تفصيل سناب الساعي غير مكتمل");
    expect(snapchat.textContent).not.toContain("لا بيانات");
    expect(host.querySelector('[data-testid="dashboard-ads-spend-total"]').textContent)
        .toContain(`${(amount + 32.5).toFixed(2)} ر.س · أولي`);
    expect(data.hourly_spend[0].snapchat).toBeNull();
    expect(host.textContent).not.toContain("line:سناب شات");
});


test("preserves confirmed Snapchat zero and disconnected status", () => {
    const zero = midnightMarkup(midnightSpend({ amount: 0, available: true, hour: 0 }));
    const zeroCard = zero.querySelector('[data-testid="dashboard-ads-provider-snapchat"]');
    expect(zeroCard.textContent).toContain("0.00 ر.س");
    expect(zeroCard.textContent).not.toContain("أولي");
    expect(zeroCard.textContent).not.toContain("غير مكتمل");
    expect(zero.textContent).toContain("line:سناب شات");
    const disconnected = midnightMarkup(midnightSpend({ connected: false }));
    const disconnectedCard = disconnected.querySelector('[data-testid="dashboard-ads-provider-snapchat"]');
    expect(disconnectedCard.textContent).toContain("غير مربوط");
    expect(disconnectedCard.textContent).not.toContain("بيانات غير مكتملة");
});


test.each([[81.32, 99.71, 18.39], [0, 0, 0]])(
    "shows only explicit known Snapchat %s and platform %s amounts as incomplete", (known, knownAll, meta) => {
        const data = midnightSpend({ knownTotal: known, knownAllTotal: knownAll });
        // Match the known all-platform amount supplied by the backend; no
        // missing Snapchat account or hour is counted as an observed zero.
        Object.assign(data.provider_totals_sar, { meta, tiktok: 0, google: 0 });
        Object.assign(data.daily_spend[0], { meta, tiktok: 0, google: 0 });
        Object.assign(data.hourly_spend[0], { meta, tiktok: 0, google: 0 });
        const host = midnightMarkup(data);
        const snapchat = host.querySelector('[data-testid="dashboard-ads-provider-snapchat"]');
        expect(snapchat.textContent).toContain(`المتاح ${known.toFixed(2)} ر.س · غير مكتمل`);
        expect(snapchat.textContent).toContain("بيانات الحسابات غير مكتملة");
        expect(snapchat.textContent).not.toContain("لا بيانات");
        expect(snapchat.textContent).not.toContain("أولي");
        expect(host.querySelector('[data-testid="dashboard-ads-spend-total"]').textContent)
            .toBe(`غير مكتمل، المتاح ${knownAll.toFixed(2)} ر.س`);
        expect(data.total_sar).toBeNull();
        expect(data.provider_totals_sar.snapchat).toBeNull();
        expect(data.hourly_spend[0].snapchat).toBeNull();
        expect(host.textContent).not.toContain("line:سناب شات");
    },
);


test("known other-platform spend never supplies a missing Snapchat known amount", () => {
    const host = midnightMarkup(midnightSpend({ knownAllTotal: 32.5 }));
    const snapchat = host.querySelector('[data-testid="dashboard-ads-provider-snapchat"]');
    expect(snapchat.textContent).toContain("بيانات غير مكتملة");
    expect(snapchat.textContent).not.toContain("المتاح");
    expect(snapchat.textContent).not.toContain("0.00 ر.س");
    expect(host.querySelector('[data-testid="dashboard-ads-spend-total"]').textContent)
        .toBe("غير مكتمل، المتاح 32.50 ر.س");
});


test("available provisional Snapchat shows the no-activity origin and reporting-lag hint", () => {
    const data = midnightSpend({ amount: 307.11, available: true, provisional: true });
    data.providers.snapchat.reason_codes = ["snapchat_operational_no_activity_observed"];
    const host = midnightMarkup(data);
    const hint = host.querySelector('[data-testid="dashboard-snapchat-no-activity-hint"]');
    expect(hint.textContent).toBe("لم يُرصد نشاط في أحد الحسابات حتى آخر فحص. الأرقام أولية وقد تتأخر تقارير سناب.");
    expect(host.querySelector('[data-testid="dashboard-ads-provider-snapchat"]').textContent)
        .toContain("307.11 ر.س · أولي");
    expect(data.hourly_spend[0].snapchat).toBeNull();
    expect(host.textContent).not.toContain("line:سناب شات");
});


test.each(["unavailable", "missing_amount", "confirmed", "hour_only", "absent"])(
    "no-activity hint cannot supply proof for %s spend", (scenario) => {
        const data = midnightSpend({ amount: scenario === "missing_amount" ? null : 307.11,
            available: scenario !== "unavailable", provisional: scenario !== "confirmed", knownTotal: 307.11 });
        data.providers.snapchat.reason_codes = scenario === "hour_only"
            ? ["snapchat_operational_hour_observation"] : scenario === "absent" ? []
            : ["snapchat_operational_no_activity_observed"];
        const before = { total: data.total_sar, amountAvailable: data.providers.snapchat.amount_available,
            hour: data.hourly_spend[0].snapchat };
        const host = midnightMarkup(data);
        expect(host.querySelector('[data-testid="dashboard-snapchat-no-activity-hint"]')).toBeNull();
        expect({ total: data.total_sar, amountAvailable: data.providers.snapchat.amount_available,
            hour: data.hourly_spend[0].snapchat }).toEqual(before);
    },
);


function independentAccountData(sarAvailable = false) {
    const day = "2026-10-26";
    const account = (account_id, currency, native, sar, available) => ({ account_id, currency,
        display_name: account_id, timezone: currency === "USD" ? "America/Los_Angeles" : "Asia/Riyadh",
        projection_timezone: "Asia/Riyadh", total_native: native, total_sar: sar,
        daily_sar: { [day]: sar }, daily_state: { [day]: sar === 0 ? "provisional_zero" : "provisional_data" },
        hourly_sar: { [day]: [
            { date: day, hour_index: 0, hour: "00:00", spend_sar: sar, status: "provisional" },
            { date: day, hour_index: 1, hour: "01:00", spend_sar: null, status: "future" },
        ] }, quality: { amount_available: available, status: available ? "provisional" : "incomplete",
            connected: true, provisional: available, data_state: available ? "provisional_data" : "unknown_incomplete",
            observed_at: "2026-10-25T21:00:00Z", reason_codes: [] } });
    return { date_from: day, date_to: day, chart_granularity: "hour", total_sar: null, known_total_sar: 81.32,
        provider_totals_sar: { snapchat: 999, meta: 0, tiktok: 0, google: 0 },
        spend_quality: { status: "incomplete", amount_available: false },
        providers: { ...providers(), snapchat: { connected: true, amount_available: false, data_quality: "incomplete",
            accounts: [account("USD.A", "USD", 21.685333, 81.32, true),
                account("__proto__", "SAR", sarAvailable ? 0 : null, sarAvailable ? 0 : null, sarAvailable)] } },
        hourly_spend: [
            { date: day, hour_index: 0, hour: "00:00", snapchat: 999, meta: null, tiktok: null, google: null },
            { date: day, hour_index: 1, hour: "01:00", snapchat: null, meta: null, tiktok: null, google: null },
        ], daily_spend: [] };
}

function independentAccountMarkup(data, fromDate = "2026-10-26", toDate = fromDate) {
    const host = document.createElement("div");
    host.innerHTML = renderToStaticMarkup(<DashboardAdsSpendCardContent data={data} fromDate={fromDate} toDate={toDate} />);
    return host;
}

test("independent USD card and curve remain when Saudi evidence is unknown", () => {
    const host = independentAccountMarkup(independentAccountData());
    expect(host.querySelector('[data-testid="dashboard-ads-provider-snapchat"]')).toBeNull();
    expect(host.querySelector('[data-testid="dashboard-snapchat-account-USD.A"]').textContent).toContain("USD 21.69");
    expect(host.querySelector('[data-testid="dashboard-snapchat-account-USD.A"]').textContent).toContain("81.32 ر.س");
    expect(host.querySelector('[data-testid="dashboard-snapchat-account-__proto__"]').textContent).toContain("غير مكتملة");
    expect(host.textContent).not.toContain("999");
    const lines = mockAccountChartLines.filter((line) => typeof line.dataKey === "function");
    expect(lines).toHaveLength(1);
    expect(lines[0].name).toContain("سناب الدولار");
    expect(lines[0].dataKey(mockAccountChartPoints[0])).toBe(81.32);
    expect(lines[0].dataKey(mockAccountChartPoints[1])).toBeNull();
    expect(lines[0].connectNulls).toBe(false);
    expect(mockAccountChartLines.some((line) => line.name === "سناب شات")).toBe(false);
});

test("Saudi observed zero has its own curve, native currency and source hint", () => {
    const data = independentAccountData(true);
    data.providers.snapchat.accounts[1].quality.reason_codes = ["snapchat_operational_no_activity_observed"];
    const host = independentAccountMarkup(data);
    const row = host.querySelector('[data-testid="dashboard-snapchat-account-__proto__"]');
    expect(row.textContent).toContain("0.00 ر.س");
    expect(row.textContent).not.toContain("0.00 SAR");
    expect(row.querySelector('[data-testid="dashboard-snapchat-account-no-activity-hint"]')).not.toBeNull();
    expect(host.querySelector('[data-testid="dashboard-snapchat-account-USD.A"] time').dateTime).toBe("2026-10-25T21:00:00Z");
    const lines = mockAccountChartLines.filter((line) => typeof line.dataKey === "function");
    expect(lines).toHaveLength(2);
    expect(lines[1].dataKey(mockAccountChartPoints[0])).toBe(0);
    expect(lines[1].dataKey(mockAccountChartPoints[1])).toBeNull();
    expect(mockAccountChartPoints).toHaveLength(2);
});

test("selected-range changes suppress old account values and curves", () => {
    const host = independentAccountMarkup(independentAccountData(true), "2026-10-27");
    expect(host.querySelector('[data-testid="dashboard-snapchat-account-USD.A"]').textContent).toContain("بانتظار بيانات الفترة");
    expect(host.textContent).not.toContain("21.69");
    expect(mockAccountChartLines.some((line) => typeof line.dataKey === "function")).toBe(false);
});

test("explicit empty account list omits the combined Snapchat tile and curve", () => {
    const data = independentAccountData();
    data.providers.snapchat.accounts = [];
    const host = independentAccountMarkup(data);
    expect(host.querySelector('[data-testid="dashboard-ads-provider-snapchat"]')).toBeNull();
    expect(host.querySelector('[data-testid="dashboard-snapchat-accounts-empty"]')).not.toBeNull();
    expect(mockAccountChartLines.some((line) => line.name === "سناب شات")).toBe(false);
});

test("two USD identities and object-safe labels remain independent", () => {
    const data = independentAccountData();
    const first = data.providers.snapchat.accounts[0];
    data.providers.snapchat.accounts = [first, { ...first, account_id: "USD.B", display_name: {} }];
    const host = independentAccountMarkup(data);
    expect(host.querySelector('[data-testid="dashboard-snapchat-account-USD.A"]')).not.toBeNull();
    expect(host.querySelector('[data-testid="dashboard-snapchat-account-USD.B"]')).not.toBeNull();
    expect(host.textContent).not.toContain("[object Object]");
    expect(mockAccountChartLines.filter((line) => typeof line.dataKey === "function")).toHaveLength(2);
});

test("account daily curves preserve actual null gaps on the common SAR axis", () => {
    const data = independentAccountData();
    data.date_to = "2026-10-27";
    const usd = data.providers.snapchat.accounts[0];
    usd.daily_sar = { "2026-10-26": 81.32, "2026-10-27": null };
    usd.daily_state = { "2026-10-26": "provisional_data", "2026-10-27": "unknown_incomplete" };
    data.providers.snapchat.accounts = [usd];
    data.daily_spend = [{ date: "2026-10-26", snapchat: 999 }, { date: "2026-10-27", snapchat: null }];
    independentAccountMarkup(data, "2026-10-26", "2026-10-27");
    const line = mockAccountChartLines.find((item) => typeof item.dataKey === "function");
    expect(line.dataKey(mockAccountChartPoints[0])).toBe(81.32);
    expect(line.dataKey(mockAccountChartPoints[1])).toBeNull();
    expect(line.connectNulls).toBe(false);
});

test("unknown native total does not relabel converted SAR as USD", () => {
    const data = independentAccountData();
    data.providers.snapchat.accounts[0].total_native = null;
    const host = independentAccountMarkup(data);
    const row = host.querySelector('[data-testid="dashboard-snapchat-account-USD.A"]');
    expect(row.textContent).toContain("81.32 ر.س");
    expect(row.textContent).not.toContain("81.32 USD");
    expect(row.textContent).not.toContain("0.00 USD");
});


test.each([["USD.A", 81.32], ["__proto__", 0]])("real chart renders a lone observed point for %s without future points", (accountId, expected) => {
    independentAccountMarkup(independentAccountData(true));
    const line = mockAccountChartLines.find((item) => typeof item.dataKey === "function"
        && item.dataKey(mockAccountChartPoints[0]) === expected);
    expect(line).toBeDefined();
    const { LineChart: RealLineChart, Line: RealLine } = jest.requireActual("recharts");
    globalThis.IS_REACT_ACT_ENVIRONMENT = true;
    const host = document.createElement("div");
    document.body.appendChild(host);
    const root = createRoot(host);
    try {
        act(() => root.render(<RealLineChart width={500} height={300} data={mockAccountChartPoints}>
            <RealLine {...line} isAnimationActive={false} />
        </RealLineChart>));
        const dots = host.querySelectorAll("circle.recharts-line-dot");
        expect(dots).toHaveLength(1);
        expect(Number(dots[0].getAttribute("cx"))).toBeGreaterThanOrEqual(0);
        expect(Number(dots[0].getAttribute("cy"))).toBeGreaterThanOrEqual(0);
        expect(line.dataKey(mockAccountChartPoints[1])).toBeNull();
        expect(line.connectNulls).toBe(false);
    } finally {
        act(() => root.unmount());
        host.remove();
        globalThis.IS_REACT_ACT_ENVIRONMENT = false;
    }
});

describe("net profit column and footer period overview", () => {
    let metricsSpy;
    const day = "2026-10-26";
    function stats(netProfit, overrides = {}) {
        const profit = { complete: true, netProfit, provisional: false, spendSar: 50, roas: 8,
            totalCost: 100, pieces: 3, ...overrides };
        const row = { orders: 2, sales: 400, cpa: 25, partial: false, profit };
        return { ...row, segments: [
            { ...row, id: "morning", status: "completed", startAt: `${day}T00:00:00+03:00`,
                endAt: `${day}T12:00:00+03:00`, cutoffAt: `${day}T12:00:00+03:00` },
            { ...row, id: "afternoon", status: "active", startAt: `${day}T12:00:00+03:00`,
                endAt: "2026-10-27T00:00:00+03:00", cutoffAt: `${day}T15:30:00+03:00` },
        ] };
    }
    function metrics() {
        return { accounts: new Map([["USD.A", stats(1234.56, { provisional: true })],
            ["__proto__", stats(-123.45)]]),
        providers: { google: stats(0), tiktok: stats(75), meta: stats(125) },
        direct: stats(300, { adSpendApplicable: false, spendSar: null }),
        total: stats(1611.11, { provisional: true, roas: 4.2 }), pending: false, unrepresentedOrders: 0 };
    }
    beforeEach(() => { metricsSpy = jest.spyOn(accountResults, "buildDashboardAdsTableMetrics").mockReturnValue(metrics()); });
    afterEach(() => { metricsSpy.mockRestore(); });
    const profitCell = (host, id) => host.querySelector(`[data-testid="${id}"]`).lastElementChild;
    const roasCell = (host, id) => host.querySelector(`[data-testid="${id}"] [data-metric="roas"]`);

    test("seven compact columns show canonical ROAS, signed profit and the supplied scoped aggregate", () => {
        const host = independentAccountMarkup(independentAccountData(true));
        const table = host.querySelector('[data-testid="dashboard-ads-account-table"]');
        expect(table.querySelectorAll("thead th")).toHaveLength(7);
        expect(table.querySelector("thead").textContent).toContain("العائد×");
        expect(table.querySelector("thead th:last-child").textContent).toBe("الأرباحر.س");
        [...table.rows].forEach((row) => expect([...row.cells].reduce((count, cell) => count + cell.colSpan, 0)).toBe(7));
        expect(roasCell(host, "dashboard-snapchat-account-USD.A").textContent).toBe("8.00 ×");
        expect(roasCell(host, "dashboard-ads-provider-direct").textContent).toBe("—");
        expect(roasCell(host, "dashboard-ads-account-total").textContent).toBe("4.20 ×");
        expect(profitCell(host, "dashboard-snapchat-account-USD.A").textContent).toBe("1,234.56تقديري");
        expect(profitCell(host, "dashboard-snapchat-account-USD.A").querySelector("bdi").dir).toBe("ltr");
        expect(profitCell(host, "dashboard-snapchat-account-__proto__").textContent).toBe("-123.45");
        expect(profitCell(host, "dashboard-snapchat-account-__proto__").querySelector("bdi").className).toContain("text-rose-700");
        expect(profitCell(host, "dashboard-ads-provider-google").textContent).toBe("0.00");
        expect(profitCell(host, "dashboard-ads-provider-google").querySelector("bdi").className).toContain("text-emerald-700");
        expect(profitCell(host, "dashboard-ads-provider-tiktok").textContent).toBe("75.00");
        expect(profitCell(host, "dashboard-ads-provider-meta").textContent).toBe("125.00");
        expect(profitCell(host, "dashboard-ads-provider-direct").textContent).toBe("300.00");
        expect(host.querySelector('[data-testid="dashboard-ads-provider-direct"]').children[1].textContent).toBe("—");
        expect(profitCell(host, "dashboard-ads-account-total").textContent).toBe("1,611.11تقديري");
    });

    test("unassigned Snapchat follows the account rows without inventing spend or changing the supplied total", () => {
        const result = metrics();
        result.unassignedOrders = result.unrepresentedOrders = 4;
        result.unassigned = { ...stats(null, { complete: false, spendSar: null, roas: null, bankFees: null }),
            orders: 4, sales: 1626.01, knownOrders: 4, knownSales: 1626.01, cpa: null, accountUnassigned: true };
        metricsSpy.mockReturnValue(result);
        const host = independentAccountMarkup(independentAccountData(true));
        const row = host.querySelector('[data-testid="dashboard-snapchat-unassigned"]');
        expect(row).not.toBeNull();
        expect([...row.cells].map((cell) => cell.textContent)).toEqual([
            "سناب غير محدد", "—", "1,626.01", "4", "—", "—", "—بيانات الربح غير مكتملة",
        ]);
        expect(row.previousElementSibling.dataset.testid).toBe("dashboard-snapchat-account-__proto__");
        expect(row.nextElementSibling.dataset.testid).toBe("dashboard-ads-provider-google");
        expect(host.querySelector('[data-testid="dashboard-ads-unassigned-orders"]')).toBeNull();
        expect(host.querySelector('[data-testid="dashboard-ads-unassigned-note"]').textContent).toContain("محتسبة مرة واحدة");
        expect(host.querySelector('[data-testid="dashboard-ads-profit-basis"]').textContent)
            .toBe("أرباح الحسابات والإجمالي بعد عمولات البنك وقبل التشغيل؛ الصافي في السطر الأخير بعد المصروفات التشغيلية.");
        expect(profitCell(host, "dashboard-ads-account-total").textContent).toBe("1,611.11تقديري");
        [...host.querySelector('[data-testid="dashboard-ads-account-table"]').rows]
            .forEach((entry) => expect([...entry.cells].reduce((count, cell) => count + cell.colSpan, 0)).toBe(7));
    });

    test("mapped-order partial profit is visible and labelled without promoting or recounting the account total", () => {
        const result = metrics();
        Object.assign(result.accounts.get("USD.A").profit, { complete: false, netProfit: null,
            assignedOrdersProfitAvailable: true, assignedOrdersProfit: -25.15 });
        metricsSpy.mockReturnValue(result);
        const host = independentAccountMarkup(independentAccountData(true));
        expect(profitCell(host, "dashboard-snapchat-account-USD.A").textContent).toBe("-25.15جزئي: الطلبات المسندة");
        expect(profitCell(host, "dashboard-snapchat-account-USD.A").querySelector("bdi").className).toContain("text-rose-700");
        expect(host.querySelector('[data-testid="dashboard-ads-assigned-profit-note"]').textContent)
            .toContain("بعد خصم كامل صرفه وعمولة البنك");
        expect(profitCell(host, "dashboard-ads-account-total").textContent).toBe("1,611.11تقديري");
        expect(result.accounts.get("USD.A").profit.complete).toBe(false);
    });

    test.each([120.25, 0, -44.5])("unassigned order contribution %s is visible without allocating spend or recounting totals", (value) => {
        const result = metrics();
        result.unassignedOrders = result.unrepresentedOrders = 2;
        result.unassigned = { ...stats(null, { complete: false, spendSar: null, roas: null, bankFees: null,
            unassignedOrdersContributionAvailable: true, unassignedOrdersContribution: value }),
        orders: 2, sales: 200, knownOrders: 2, knownSales: 200, cpa: null, accountUnassigned: true };
        metricsSpy.mockReturnValue(result);
        const host = independentAccountMarkup(independentAccountData(true));
        const row = host.querySelector('[data-testid="dashboard-snapchat-unassigned"]');
        const profit = profitCell(host, "dashboard-snapchat-unassigned");
        expect(profit.textContent).toBe(`${value.toFixed(2)}مساهمة الطلبات`);
        expect(profit.querySelector("bdi").className).toContain(value < 0 ? "text-rose-700" : "text-emerald-700");
        expect([row.cells[1], row.cells[4], row.cells[5]].map((cell) => cell.textContent)).toEqual(["—", "—", "—"]);
        expect(row.textContent).not.toContain("بانتظار توزيع الصرف");
        expect(host.querySelector('[data-testid="dashboard-ads-unassigned-note"]').textContent).toContain("محتسبة مرة واحدة");
        expect(profitCell(host, "dashboard-ads-account-total").textContent).toBe("1,611.11تقديري");
        expect(result.unassigned.profit).toMatchObject({ complete: false, netProfit: null, spendSar: null, bankFees: null });
        expect(host.querySelector('[data-testid="dashboard-ads-operating-expenses"]')).not.toBeNull();
        expect(host.querySelector('[data-testid="dashboard-ads-final-net-profit"]')).not.toBeNull();
    });

    test("an absent unknown cohort stays hidden and a proven outside account remains in the warning", () => {
        let host = independentAccountMarkup(independentAccountData(true));
        expect(host.querySelector('[data-testid="dashboard-snapchat-unassigned"]')).toBeNull();
        const result = metrics();
        result.unrepresentedOrders = 5;
        result.unassignedOrders = 4;
        result.unassigned = { ...stats(null, { complete: false, spendSar: null, roas: null }),
            orders: 4, knownOrders: 4, sales: 1626.01, cpa: null };
        metricsSpy.mockReturnValue(result);
        host = independentAccountMarkup(independentAccountData(true));
        expect(host.querySelector('[data-testid="dashboard-ads-unassigned-orders"]').textContent)
            .toMatch(/^1 طلبات ضمن الإجمالي/);
    });

    test("unassigned hover and the half-day overview reuse the supplied cohort without a network read", () => {
        const result = metrics();
        result.unassignedOrders = result.unrepresentedOrders = 4;
        result.unassigned = { ...stats(null, { complete: false, spendSar: null, roas: null, bankFees: null }),
            orders: 4, sales: 1626.01, knownOrders: 4, cpa: null, accountUnassigned: true };
        metricsSpy.mockReturnValue(result);
        globalThis.IS_REACT_ACT_ENVIRONMENT = true;
        const host = document.createElement("div"); document.body.appendChild(host);
        const root = createRoot(host);
        const reads = getDashboardAdsSpend.mock.calls.length;
        const hover = (element) => act(() => element.dispatchEvent(new MouseEvent("mouseover", { bubbles: true })));
        try {
            act(() => root.render(<DashboardAdsSpendCardContent data={independentAccountData(true)}
                fromDate={day} toDate={day} />));
            hover(host.querySelector('[data-testid="dashboard-snapchat-unassigned"]'));
            const detail = document.querySelector('[data-testid="dashboard-ads-account-tooltip"]');
            expect(detail).not.toBeNull();
            expect(detail.textContent).toContain("سناب غير محدد");
            expect(detail.querySelector('[data-testid="dashboard-ads-daily-summary"]').textContent).toContain("1,626.01");
            hover(host.querySelector('[data-testid="dashboard-ads-account-total"]'));
            const overview = document.querySelector('[data-testid="dashboard-ads-periods-overview"]');
            expect(overview.querySelectorAll("tbody tr")).toHaveLength(14);
            expect([...overview.querySelectorAll("tbody th")].filter((cell) => cell.textContent === "سناب غير محدد")).toHaveLength(2);
            expect(getDashboardAdsSpend.mock.calls.length).toBe(reads);
        } finally {
            act(() => root.unmount()); host.remove(); globalThis.IS_REACT_ACT_ENVIRONMENT = false;
        }
    });

    test.each([
        ["known ROAS without complete costs", 2.75, false, "2.75 ×"],
        ["verified zero", 0, true, "0.00 ×"],
        ["missing", null, true, "—"],
        ["nonfinite", Infinity, true, "—"],
        ["NaN", NaN, true, "—"],
        ["negative", -1, true, "—"],
        ["untyped", "2.75", true, "—"],
    ])("%s ROAS is displayed without a local fallback calculation", (_label, roas, complete, expected) => {
        const result = metrics();
        Object.assign(result.accounts.get("USD.A").profit, { roas, complete });
        Object.assign(result.total.profit, { roas, complete });
        metricsSpy.mockReturnValue(result);
        const host = independentAccountMarkup(independentAccountData(true));
        expect(roasCell(host, "dashboard-snapchat-account-USD.A").textContent).toBe(expected);
        expect(roasCell(host, "dashboard-ads-account-total").textContent).toBe(expected);
    });

    test.each([
        ["incomplete evidence", { complete: false, netProfit: 42, provisional: true }],
        ["missing amount", { complete: true, netProfit: null }],
        ["nonfinite amount", { complete: true, netProfit: Infinity }],
        ["NaN amount", { complete: true, netProfit: NaN }],
        ["untyped amount", { complete: true, netProfit: "42" }],
    ])("%s cannot become a displayed profit or zero", (_label, profit) => {
        const result = metrics();
        result.accounts.get("USD.A").profit = profit;
        result.total.profit = profit;
        metricsSpy.mockReturnValue(result);
        const host = independentAccountMarkup(independentAccountData(true));
        expect(profitCell(host, "dashboard-snapchat-account-USD.A").textContent).toBe("—");
        expect(profitCell(host, "dashboard-ads-account-total").textContent).toBe("—");
        expect(profitCell(host, "dashboard-ads-provider-direct").textContent).toBe("300.00");
    });

    test("only the footer opens the all-platform overview, and account hover replaces it", () => {
        globalThis.IS_REACT_ACT_ENVIRONMENT = true;
        const host = document.createElement("div"); document.body.appendChild(host);
        const root = createRoot(host);
        const hover = (element) => act(() => element.dispatchEvent(new MouseEvent("mouseover", { bubbles: true })));
        const overview = () => document.querySelector('[data-testid="dashboard-ads-periods-overview"]');
        try {
            act(() => root.render(<DashboardAdsSpendCardContent data={independentAccountData(true)}
                fromDate={day} toDate={day} />));
            hover(host.querySelector("thead th"));
            expect(overview()).toBeNull();
            hover(profitCell(host, "dashboard-ads-account-total"));
            expect(overview()).not.toBeNull();
            expect(overview().querySelectorAll("tbody tr")).toHaveLength(12);
            expect(overview().textContent).toContain("الفترة الصباحية");
            expect(overview().textContent).toContain("الفترة المسائية");
            expect(document.querySelector('[data-testid="dashboard-ads-account-tooltip"]')).toBeNull();
            hover(profitCell(host, "dashboard-snapchat-account-USD.A"));
            expect(overview()).toBeNull();
            const rowPopup = document.querySelector('[data-testid="dashboard-ads-account-tooltip"]');
            expect(rowPopup).not.toBeNull();
            expect(rowPopup.querySelector('[data-testid="dashboard-ads-daily-summary"]').textContent).toContain("1,234.56 ر.س");
        } finally {
            act(() => root.unmount()); host.remove(); globalThis.IS_REACT_ACT_ENVIRONMENT = false;
        }
    });
});
