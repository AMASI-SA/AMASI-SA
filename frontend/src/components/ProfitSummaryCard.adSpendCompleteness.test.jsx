import { renderToStaticMarkup } from "react-dom/server";

jest.mock("react-router-dom", () => ({
    Link: ({ children }) => children,
}));

import ProfitSummaryCard from "./ProfitSummaryCard";

function renderSummary(overrides = {}, endpoint = "/dashboard-v2/ads-cost-breakdown") {
    const host = document.createElement("div");
    host.innerHTML = renderToStaticMarkup(<ProfitSummaryCard
        adsBreakdownEndpoint={endpoint}
        totals={{ total_sales: 1000, total_product_cost: 100, total_payment_fees: 20,
            payment_fees_complete: true, total_ads_cost: 0, net_profit: null, ...overrides }}
    />);
    return host;
}

test.each([null, undefined])("unknown V2 spend %p suppresses stale or fallback profit", (total_ads_cost) => {
    for (const net_profit of [null, 880]) {
        const host = renderSummary({ total_ads_cost, net_profit });
        expect(host.querySelector('[data-testid="profit-line-ads-cost"]').textContent).toContain("غير مكتمل");
        expect(host.querySelector('[data-testid="profit-summary-net"]').textContent).toBe("غير مكتمل");
        expect(host.querySelector('[data-testid="profit-summary-margin"]')).toBeNull();
        expect(host.querySelector('[data-testid="profit-ads-incomplete-hint"]')).not.toBeNull();
    }
});

test.each([[0, "880.00"], [100, "780.00"]])("confirmed spend %p preserves numeric profit", (total_ads_cost, expected) => {
    const host = renderSummary({ total_ads_cost, net_profit: Number(expected) });
    expect(host.querySelector('[data-testid="profit-line-ads-cost"]').textContent).toContain(total_ads_cost.toFixed(2));
    expect(host.querySelector('[data-testid="profit-summary-net"]').textContent).toBe(expected + " ر.س");
    expect(host.querySelector('[data-testid="profit-ads-incomplete-hint"]')).toBeNull();
});

test("legacy omitted field still uses its compatibility fallback", () => {
    const host = renderSummary({ total_ads_cost: undefined, net_profit: undefined }, "/dashboard/ads-cost-breakdown");
    expect(host.querySelector('[data-testid="profit-summary-net"]').textContent).toBe("880.00 ر.س");
});
