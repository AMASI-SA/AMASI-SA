import { act } from "react";
import { createRoot } from "react-dom/client";
import api from "../lib/api";
import { useAuth } from "../context/AuthContext";
import CompetitorObservatory from "./CompetitorObservatory";

jest.mock("../lib/api", () => ({ __esModule: true, default: { get: jest.fn(), post: jest.fn(), patch: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("recharts", () => ({
    ResponsiveContainer: ({ children }) => <div>{children}</div>, LineChart: ({ children }) => <div>{children}</div>,
    Line: () => null, XAxis: () => null, YAxis: () => null, CartesianGrid: () => null, Tooltip: () => null,
}));

const source = { id: "list-a", store_name: "المتجر التجريبي", scope: "قائمة تجريبية", url: "https://example.test/category/a?sort=sales", enabled: true, last_success_at: "2026-12-30T12:00:00Z" };
const product = { source_id: "list-a", product_id: "p-1", title: "قطعة تجريبية", store_name: source.store_name, scope: source.scope, url: "https://example.test/product/p-1", image_url: "https://example.test/image/p-1.png", rank: 64, previous_rank: 863, delta_rank: 799, price: 99, currency: "SAR", rating: null, rating_count: null, availability: null, status: "rising" };
let container, root;
let report;
let responseSources;
beforeEach(() => {
    globalThis.IS_REACT_ACT_ENVIRONMENT = true;
    useAuth.mockReturnValue({ user: { id: "owner", is_owner: true } });
    api.get.mockReset(); api.post.mockReset(); api.patch.mockReset();
    report = { products: [product], total: 1, summary: { rising: 1 }, comparison: { current_at: "2026-12-30T12:00:00Z", baseline_at: "2026-12-29T20:00:00Z", gap_hours: 16 } };
    responseSources = [source];
    api.get.mockImplementation(async (url) => {
        if (url.endsWith("/sources")) return { data: { sources: responseSources, schedule: { enabled: true, times: ["15:00", "23:00"] } } };
        if (url.endsWith("/report")) return { data: report };
        if (url.endsWith("/runs")) return { data: { runs: [] } };
        if (url.endsWith("/alerts")) return { data: { alerts: [] } };
        if (url.endsWith("/history")) return { data: { points: [{ captured_at: "2026-12-29T20:00:00Z", rank: 863 }, { captured_at: "2026-12-30T12:00:00Z", rank: 64 }] } };
        return { data: {} };
    });
    api.post.mockResolvedValue({ data: { id: "new-list" } }); api.patch.mockResolvedValue({ data: {} });
    container = document.createElement("div"); document.body.appendChild(container); root = createRoot(container);
});
afterEach(async () => { await act(async () => root.unmount()); container.remove(); });
async function render() { await act(async () => root.render(<CompetitorObservatory />)); }
const button = (text) => [...container.querySelectorAll("button")].find((node) => node.textContent.includes(text));
async function click(text) { await act(async () => button(text).click()); }
async function input(selector, value) {
    const node = container.querySelector(selector);
    await act(async () => {
        const proto = node.tagName === "SELECT" ? HTMLSelectElement.prototype : node.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
        Object.getOwnPropertyDescriptor(proto, "value").set.call(node, value);
        node.dispatchEvent(new Event(node.tagName === "SELECT" ? "change" : "input", { bubbles: true }));
    });
}

test("rank 863 to 64 displays +799 and the evidence context without inferred sales", async () => {
    await render();
    expect(container.textContent).toContain("+799");
    expect(container.textContent).toContain("حركة الترتيب ليست عدد مبيعات");
    expect(container.textContent).toContain("لا يعني أنه جديد في السوق");
    expect(container.textContent).toContain("التقييم");
    expect(container.textContent).toContain("غير معروف");
    expect(container.textContent).toContain("15:00 · 23:00");
    expect(container.querySelector('[data-testid="competitor-observatory"]').getAttribute("dir")).toBe("rtl");
});

test("ungranted user performs no requests and sees permission denial", async () => {
    useAuth.mockReturnValue({ user: { id: "employee", permissions: [], web_page_access: { pages: [] } } });
    await render(); expect(api.get).not.toHaveBeenCalled(); expect(container.textContent).toContain("لا تملك صلاحية");
});

test("native owner can configure worker linking while reports remain unavailable before setup", async () => {
    useAuth.mockReturnValue({ user: { id: "native-owner", role: "owner" } });
    api.get.mockImplementation(async (url) => {
        if (url.endsWith("/service-policy")) return { data: { configured: false, enabled: false, config_epoch: 0, approved_sources: [] } };
        if (url.endsWith("/service-identities")) return { data: { identities: [] } };
        throw { response: { status: 503 } };
    });
    await render();
    expect(container.textContent).toContain("خدمة الرصد غير مهيأة");
    expect(container.textContent).toContain("ربط عامل الرصد");
    expect(container.querySelector('[aria-label="ملف إعدادات المتاجر المختصر"]').disabled).toBe(false);
});

test("read-only page grant opens reports and withholds write controls", async () => {
    useAuth.mockReturnValue({ user: { id: "employee", web_page_access: { pages: [{ id: "intelligence.competitor_observatory", mode: "read" }] } } });
    await render(); expect(container.textContent).toContain("+799"); expect(button("إضافة متجر بالرابط")).toBeUndefined();
    expect(container.querySelector('[aria-label="تفضيل قطعة تجريبية"]')).toBeNull();
    await click("المتاجر والقوائم"); expect(button("رصد الآن")).toBeUndefined();
});

test("source preview precedes save and sends only trusted source input", async () => {
    api.post.mockImplementation(async (url) => ({ data: url.endsWith("/preview") ? { supported: true, sort_verified: true, profile_id: "generic", store_name: "متجر اختباري", scope: "كل المنتجات", url: source.url, sample: [] } : { id: "new-list" } }));
    await render(); await click("إضافة متجر بالرابط"); await input("#co-source-url", source.url);
    await act(async () => container.querySelector(".co-url-form").dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));
    expect(container.textContent).toContain("تم إثبات تطبيق الأكثر مبيعًا");
    expect(api.post).toHaveBeenCalledWith("/competitor-observatory/sources/preview", { url: source.url }, expect.objectContaining({ signal: expect.anything() }));
    await click("حفظ القائمة");
    expect(api.post).toHaveBeenCalledWith("/competitor-observatory/sources", { url: source.url, profile_id: "generic" },
        { headers: { "Idempotency-Key": expect.any(String) } });
});

test("unsupported or unverified sorting prevents saving", async () => {
    api.post.mockResolvedValue({ data: { supported: true, sort_verified: false, store_name: "متجر اختباري", url: source.url } });
    await render(); await click("إضافة متجر بالرابط"); await input("#co-source-url", source.url);
    await act(async () => container.querySelector(".co-url-form").dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));
    expect(container.textContent).toContain("لم يثبت فرز الأكثر مبيعًا"); expect(button("حفظ القائمة").disabled).toBe(true);
    api.post.mockResolvedValue({ data: { supported: false, sort_verified: false } });
    await act(async () => container.querySelector(".co-url-form").dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));
    expect(container.textContent).toContain("هذا المصدر غير مدعوم"); expect(button("حفظ القائمة").disabled).toBe(true);
});

test("filter changes query and an aborted older response cannot replace current report", async () => {
    await render();
    let resolveOld;
    api.get.mockImplementation((url) => url.endsWith("/report") ? new Promise((resolve) => { resolveOld = resolve; }) : Promise.resolve({ data: url.endsWith("/sources") ? { sources: responseSources } : {} }));
    await click("الصاعدة بقوة");
    const oldSignal = api.get.mock.calls.find(([url, options]) => url.endsWith("/report") && options.params.filter === "strong_risers")[1].signal;
    api.get.mockImplementation(async (url) => ({ data: url.endsWith("/report") ? { ...report, products: [{ ...product, title: "النتيجة الحالية" }] } : url.endsWith("/sources") ? { sources: responseSources } : {} }));
    await click("المتراجعة"); expect(oldSignal.aborted).toBe(true);
    await act(async () => resolveOld({ data: { ...report, products: [{ ...product, title: "النتيجة القديمة" }] } }));
    expect(container.textContent).toContain("النتيجة الحالية"); expect(container.textContent).not.toContain("النتيجة القديمة");
});

test("loading failure is explicit and empty sources offer a start action", async () => {
    api.get.mockRejectedValue(new Error("private upstream text"));
    await render(); expect(container.querySelector('[role="alert"]')).not.toBeNull(); expect(container.textContent).toContain("تعذّر تحميل التقرير"); expect(container.textContent).not.toContain("private upstream text");
    responseSources = []; report = { products: [], total: 0, comparison: {} };
    api.get.mockImplementation(async (url) => ({ data: url.endsWith("/report") ? report : url.endsWith("/sources") ? { sources: [] } : {} }));
    await click("إعادة المحاولة"); expect(container.textContent).toContain("ابنِ نافذتك على السوق"); expect(button("إضافة أول متجر")).toBeDefined();
});

test("history requests the product within its list and exposes chart plus a readable table", async () => {
    await render(); await click("السجل التاريخي");
    expect(api.get).toHaveBeenCalledWith("/competitor-observatory/products/list-a/p-1/history", expect.objectContaining({ signal: expect.anything() }));
    expect(container.querySelector('.co-history-panel [role="img"]')).not.toBeNull();
    expect(container.querySelector(".co-history-panel tbody").textContent).toContain("٨٦٣");
});

test("scheduled polling keeps cards and an in-flight history request mounted", async () => {
    jest.useFakeTimers();
    try {
        const normal = api.get.getMockImplementation();
        let resolveHistory, historySignal, resolveReport;
        api.get.mockImplementation((url, options) => {
            if (url.endsWith("/runs")) return Promise.resolve({ data: { runs: [{ id: "run-a", status: "running" }] } });
            if (url.endsWith("/history")) {
                historySignal = options.signal;
                return new Promise((resolve) => { resolveHistory = resolve; });
            }
            return normal(url, options);
        });
        await render(); await click("السجل التاريخي");
        const image = container.querySelector(".co-product-grid img");
        const panel = container.querySelector(".co-history-panel");
        expect(image).not.toBeNull(); expect(panel).not.toBeNull();
        const initial = api.get.getMockImplementation();
        api.get.mockImplementation((url, options) => url.endsWith("/report")
            ? new Promise((resolve) => { resolveReport = resolve; }) : initial(url, options));
        await act(async () => jest.advanceTimersByTime(6000));
        expect(container.querySelector(".co-product-grid img")).toBe(image);
        expect(container.querySelector(".co-history-panel")).toBe(panel);
        expect(historySignal.aborted).toBe(false);
        expect(container.textContent).not.toContain("جارٍ تجهيز صورة السوق");
        await act(async () => resolveHistory({ data: { points: [
            { captured_at: "2026-12-29T20:00:00Z", rank: 863 },
            { captured_at: "2026-12-30T12:00:00Z", rank: 64 },
        ] } }));
        expect(container.querySelector(".co-history-panel tbody").textContent).toContain("٨٦٣");
        await act(async () => resolveReport({ data: { ...report, products: [{ ...product, rank: 63, delta_rank: 800 }] } }));
        expect(container.querySelector(".co-product-grid img")).toBe(image);
        expect(container.querySelector(".co-product-grid").textContent).toContain("+800");
        expect(container.querySelector(".co-history-panel")).toBe(panel);
    } finally { jest.useRealTimers(); }
});

test("a failed background poll retains the dated report and history with a sanitized alert", async () => {
    jest.useFakeTimers();
    try {
        const normal = api.get.getMockImplementation();
        api.get.mockImplementation((url, options) => url.endsWith("/runs")
            ? Promise.resolve({ data: { runs: [{ id: "run-a", status: "queued" }] } }) : normal(url, options));
        await render(); await click("السجل التاريخي");
        const image = container.querySelector(".co-product-grid img");
        const panel = container.querySelector(".co-history-panel");
        const initial = api.get.getMockImplementation();
        api.get.mockImplementation((url, options) => url.endsWith("/report")
            ? Promise.reject(new Error("private upstream detail")) : initial(url, options));
        await act(async () => jest.advanceTimersByTime(6000));
        expect(container.querySelector(".co-product-grid img")).toBe(image);
        expect(container.querySelector(".co-history-panel")).toBe(panel);
        expect(container.querySelector('[role="alert"]')).not.toBeNull();
        expect(container.textContent).not.toContain("private upstream detail");
    } finally { jest.useRealTimers(); }
});

test("a changed list query clears the prior cards and aborts its history request", async () => {
    const normal = api.get.getMockImplementation();
    let historySignal;
    api.get.mockImplementation((url, options) => {
        if (url.endsWith("/history")) {
            historySignal = options.signal;
            return new Promise(() => {});
        }
        return normal(url, options);
    });
    await render(); await click("السجل التاريخي");
    expect(container.querySelector(".co-history-panel")).not.toBeNull();
    api.get.mockImplementation((url, options) => url.endsWith("/report") ? new Promise(() => {}) : normal(url, options));
    await click("المتراجعة");
    expect(historySignal.aborted).toBe(true);
    expect(container.querySelector(".co-history-panel")).toBeNull();
    expect(container.querySelector(".co-product-grid")).toBeNull();
    expect(container.textContent).toContain("جارٍ تجهيز صورة السوق");
});

test("source pause and manual observation are distinct actions with idempotency key", async () => {
    await render(); await click("المتاجر والقوائم"); await click("رصد الآن");
    expect(api.post).toHaveBeenCalledWith("/competitor-observatory/sources/list-a/runs", {}, { headers: { "Idempotency-Key": expect.any(String) } });
    await click("إيقاف"); expect(api.patch).toHaveBeenCalledWith("/competitor-observatory/sources/list-a", { enabled: false },
        { headers: { "Idempotency-Key": expect.any(String) } });
});

test("archive import stays disabled until preview and explicit acknowledgement", async () => {
    api.post.mockResolvedValue({ data: { compatible: true, preview_token: "preview-one", duplicates: 1, summary: { snapshots: 2 } } });
    await render(); await click("الأرشيف"); await input("#co-archive-data", '{"snapshots":[]}'); await click("معاينة التوافق");
    expect(button("استيراد بعد المعاينة").disabled).toBe(true);
    await act(async () => container.querySelector('.co-import-consent input').click());
    await click("استيراد بعد المعاينة"); expect(api.post).toHaveBeenCalledWith("/competitor-observatory/archive/import", { preview_token: "preview-one" });
});

test("unsafe product links and images are not placed in DOM", async () => {
    report.products = [{ ...product, url: "javascript:alert(1)", image_url: "data:text/html,unsafe" }];
    await render(); expect(container.querySelector('a[href^="javascript:"]')).toBeNull(); expect(container.querySelector('img[src^="data:"]')).toBeNull();
    expect(container.querySelector('.co-image-placeholder')).not.toBeNull();
});

test("unmount aborts all outstanding initial reads", async () => {
    api.get.mockReturnValue(new Promise(() => {})); await render();
    const signals = api.get.mock.calls.map(([, options]) => options.signal);
    await act(async () => root.render(null)); expect(signals.every((signal) => signal.aborted)).toBe(true);
});

test("independent list comparisons show their own dates and missing scheduled baseline", async () => {
    report.comparison = { independent_lists: true };
    report.comparisons = [{ source_id: "list-a", current_at: "2026-12-30T12:00:00Z", baseline_at: null, missing_reason: "yesterday_slot_missing", comparison_available: false }];
    await render(); expect(container.querySelector(".co-comparison-lists").textContent).toContain("قائمة تجريبية");
    expect(container.textContent).toContain("لقطة نفس فترة أمس مفقودة");
});

test("archive reports normalized incompatibility issues and duplicate count", async () => {
    api.post.mockResolvedValue({ data: { compatible: false, issues: [{ index: 0, code: "archive_missing_exhaustion_proof" }], duplicate_count: 3, snapshot_count: 0, product_count: 0 } });
    await render(); await click("الأرشيف"); await input("#co-archive-data", '{"schema_version":1}'); await click("معاينة التوافق");
    expect(container.textContent).toContain("دليل الوصول إلى نهاية القائمة مفقود"); expect(container.textContent).toContain("اللقطات المكررة: ٣");
    expect(button("استيراد بعد المعاينة")).toBeUndefined();
});

test("round success status and exhaustion evidence match the worker response", async () => {
    const normalGet = api.get.getMockImplementation();
    api.get.mockImplementation((url, options) => url.endsWith("/runs") ? Promise.resolve({ data: { runs: [{ id: "run-one", source_id: "list-a", status: "succeeded", product_count: 481, evidence: { exhausted: true, batches: 12 } }] } }) : normalGet(url, options));
    await render(); await click("سجل الرصد"); expect(container.textContent).toContain("مكتملة"); expect(container.textContent).toContain("ثبت الوصول إلى نهاية القائمة");
});

test("known availability aliases and source image context are preserved", async () => {
    report.products = [{ ...product, availability: "available" }, { ...product, product_id: "p-2", title: "قطعة أخرى", availability: "unavailable" }];
    await render();
    const cards = container.querySelectorAll('[data-testid="observatory-product"]');
    expect(cards[0].textContent).toContain("التوفرمتوفر"); expect(cards[1].textContent).toContain("التوفرغير متوفر");
    expect(cards[0].querySelector("img").getAttribute("alt")).toBe("قطعة تجريبية");
    expect(cards[0].textContent).toContain("قائمة تجريبية");
});

test("product chart never joins different list definitions and allows an explicit series choice", async () => {
    const normalGet = api.get.getMockImplementation();
    api.get.mockImplementation((url, options) => url.endsWith("/history") ? Promise.resolve({ data: {
        definition_key: "current", points: [{ definition_key: "old", current_series: false, captured_at: "2026-12-28T12:00:00Z", rank: 900 }, { definition_key: "current", current_series: true, captured_at: "2026-12-30T12:00:00Z", rank: 64 }],
        series: [{ definition_key: "old", scope: "النطاق السابق", current_series: false, last_at: "2026-12-28T12:00:00Z" }, { definition_key: "current", scope: "النطاق الحالي", current_series: true }],
    } }) : normalGet(url, options));
    await render(); await click("السجل التاريخي");
    expect(container.querySelector(".co-history-panel tbody").textContent).toContain("٦٤");
    expect(container.querySelector(".co-history-panel tbody").textContent).not.toContain("٩٠٠");
    await input(".co-history-series select", "old");
    expect(container.querySelector(".co-history-panel tbody").textContent).toContain("٩٠٠");
    expect(container.querySelector(".co-history-panel tbody").textContent).not.toContain("٦٤");
});

async function previewBatch() {
    const suggested = [{ url: "https://example.test/category/one", profile_id: "generic", scope: "قسم أول" }, { url: "https://example.test/category/two", profile_id: "generic", scope: "قسم ثان" }];
    api.post.mockImplementation(async (url) => ({ data: url.endsWith("/preview") ? { supported: true, sort_verified: true, profile_id: "generic", store_name: "متجر اختباري", scope: "كل المنتجات", url: source.url, sample: [], suggested_sources: suggested } : {
        sources: [{ id: "base", url: source.url }, { id: "one", url: suggested[0].url }], errors: [{ index: 2, code: "unsupported_source" }],
    } }));
    await render(); await click("إضافة متجر بالرابط"); await input("#co-source-url", source.url);
    await act(async () => container.querySelector(".co-url-form").dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));
    await act(async () => { container.querySelectorAll(".co-suggestions input").forEach((node) => node.click()); });
    return suggested;
}

test("partial batch save keeps failed selections and retries only unsaved lists", async () => {
    const suggested = await previewBatch(); await click("حفظ القوائم");
    expect(container.querySelector('[data-testid="source-preview"]')).not.toBeNull();
    expect(container.textContent).toContain("تعذّر حفظ ١ قائمة");
    const options = container.querySelectorAll(".co-suggestions input");
    expect(options[0].disabled).toBe(true); expect(options[0].checked).toBe(false); expect(options[1].checked).toBe(true);
    api.post.mockResolvedValue({ data: { sources: [{ id: "two", url: suggested[1].url }], errors: [] } });
    await click("إعادة محاولة القوائم المتبقية");
    expect(api.post).toHaveBeenLastCalledWith("/competitor-observatory/sources/batch", { sources: [{ url: suggested[1].url, profile_id: "generic" }] },
        { headers: { "Idempotency-Key": expect.any(String) } });
    expect(container.querySelector('[data-testid="source-preview"]')).toBeNull();
});

test("all-failed batch stays open with selected lists and an explicit failure", async () => {
    await previewBatch();
    api.post.mockResolvedValue({ data: { sources: [], errors: [0, 1, 2].map((index) => ({ index, code: "unsupported_source" })) } });
    await click("حفظ القوائم");
    expect(container.querySelector('[data-testid="source-preview"]')).not.toBeNull();
    expect(container.querySelector('[role="alert"]').textContent).toContain("لم تُحفظ أي قائمة");
    expect(container.querySelector(".co-notice")).toBeNull();
    expect([...container.querySelectorAll(".co-suggestions input")].every((node) => node.checked && !node.disabled)).toBe(true);
});

test("paused scheduled rounds have an explicit Arabic status", async () => {
    const normalGet = api.get.getMockImplementation();
    api.get.mockImplementation((url, options) => url.endsWith("/runs") ? Promise.resolve({ data: { runs: [{ id: "paused-run", source_id: "list-a", status: "skipped_paused" }] } }) : normalGet(url, options));
    await render(); await click("سجل الرصد"); expect(container.textContent).toContain("تم تجاوزها لإيقاف القائمة");
});
