import { renderToStaticMarkup } from "react-dom/server";
import { AdsCostBreakdownView } from "./AdsCostBreakdownModal";

function render(data) {
    const host = document.createElement("div");
    host.innerHTML = renderToStaticMarkup(<AdsCostBreakdownView data={data} loading={false} />);
    return host;
}
const sourceRow = { id: "tiktok", ad_provider: "tiktok", amount: 50,
    covered_from_balance: 0, created_debt: 0, source: "source_reporting" };

test("source-only partial spend is not a ledger or balance proof", () => {
    const host = render({ source_only: true, total_amount: null, total_entries: 1,
        items: [sourceRow], by_provider: { tiktok: 50 }, by_account: {} });
    expect(host.querySelector('[data-testid="ads-total-amount"]').textContent).toContain("غير مكتمل");
    expect(host.querySelector('[data-testid="ads-by-provider-tiktok"]').textContent).toContain("50.00");
    expect(host.querySelector('[data-testid="ads-source-only-notice"]')).not.toBeNull();
    const cells = host.querySelector('[data-testid="ads-cost-row-tiktok"]').querySelectorAll("td");
    expect(cells[4].textContent).toBe("—");
    expect(cells[5].textContent).toBe("—");
    expect(host.querySelector('[data-testid="ads-total-entries"]').textContent).toContain("عدد صفوف المصدر");
});

test("confirmed zero and empty source observations are distinct from missing totals", () => {
    const host = render({ source_only: true, total_amount: 0, items: [], by_provider: {} });
    expect(host.querySelector('[data-testid="ads-total-amount"]').textContent).toContain("0.00");
    expect(host.querySelector('[data-testid="ads-cost-items-table"]').textContent).toContain("لا يثبت ذلك صفراً");
    const unknown = render({ source_only: true, total_amount: null, items: [], by_provider: {} });
    expect(unknown.querySelector('[data-testid="ads-total-amount"]').textContent).toContain("غير مكتمل");
});

test("legacy ledger continues to show actual funding and debt values", () => {
    const host = render({ total_amount: 50, total_entries: 1, by_provider: { tiktok: 50 },
        items: [{ ...sourceRow, covered_from_balance: 30, created_debt: 20 }] });
    const cells = host.querySelector('[data-testid="ads-cost-row-tiktok"]').querySelectorAll("td");
    expect(cells[4].textContent).toBe("30.00");
    expect(cells[5].textContent).toBe("20.00");
    expect(host.querySelector('[data-testid="ads-source-only-notice"]')).toBeNull();
});
