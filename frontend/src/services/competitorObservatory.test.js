import api from "../lib/api";
import * as service from "./competitorObservatory";

jest.mock("../lib/api", () => ({ __esModule: true, default: { get: jest.fn(), post: jest.fn(), patch: jest.fn() } }));
beforeEach(() => { for (const method of [api.get, api.post, api.patch]) { method.mockReset(); method.mockResolvedValue({ data: { ok: true } }); } });

test("owner and independent read/write page grants control the observatory", () => {
    expect(service.observatoryAccess(null)).toEqual({ read: false, manage: false });
    expect(service.observatoryAccess({ is_owner: true })).toEqual({ read: true, manage: true });
    expect(service.observatoryAccess({ permissions: ["competitor_observatory.read"] })).toEqual({ read: true, manage: false });
    expect(service.observatoryAccess({ permissions: ["competitor_observatory.manage"] })).toEqual({ read: true, manage: true });
    expect(service.observatoryAccess({ web_page_access: { pages: [{ id: "intelligence.competitor_observatory", mode: "read" }] } })).toEqual({ read: true, manage: false });
    expect(service.observatoryAccess({ web_page_access: { pages: [{ id: "intelligence.competitor_observatory", mode: "write" }] } })).toEqual({ read: true, manage: true });
    expect(service.observatoryAccess({ permissions: ["competitor_observatory.manage"], web_page_access: { pages: [] } })).toEqual({ read: false, manage: false });
});

test.each(["javascript:alert(1)", "http://example.test/x", "data:image/svg+xml,x", "https://person:password@example.test/x", "", null])("unsafe external link is withheld: %s", (value) => {
    expect(service.publicLink(value)).toBeNull();
});

test("HTTPS links retain product identity and tracking query without script execution", () => {
    expect(service.publicLink("https://example.test/product/1?sort=best" )).toBe("https://example.test/product/1?sort=best");
});

test("report sends only scoped filters and preserves pagination zero", async () => {
    const signal = new AbortController().signal;
    await service.getReport({ source_id: "list", comparison: "previous", filter: "top100", offset: 0, limit: 24, store: "", user_id: "forged" }, signal);
    expect(api.get).toHaveBeenCalledWith("/competitor-observatory/report", { signal, params: { source_id: "list", comparison: "previous", filter: "top100", offset: 0, limit: 24 } });
});

test("manual run keeps the caller's idempotency key and encodes source identifier", async () => {
    await service.queueSourceRun("source/one", "round-one");
    expect(api.post).toHaveBeenCalledWith("/competitor-observatory/sources/source%2Fone/runs", {}, { headers: { "Idempotency-Key": "round-one" } });
});

test("product flags and history preserve list identity independently of the product", async () => {
    await service.setProductFlags("list-a", "same-product", { favorite: true });
    await service.getProductHistory("list-b", "same-product", undefined);
    expect(api.patch).toHaveBeenCalledWith("/competitor-observatory/products/list-a/same-product/flags", { favorite: true });
    expect(api.get).toHaveBeenCalledWith("/competitor-observatory/products/list-b/same-product/history", { signal: undefined });
});

test("Riyadh date inputs do not depend on browser timezone", () => {
    expect(service.riyadhInputTime("2026-12-30T15:00")).toBe("2026-12-30T12:00:00.000Z");
    expect(service.riyadhInputTime("")).toBe("");
    expect(service.riyadhInputTime("bad")).toBe("");
});

test("archive import requires the returned preview token", async () => {
    await service.previewArchive({ schema_version: 1, snapshots: [] });
    await service.importArchive("compatible-token");
    expect(api.post).toHaveBeenNthCalledWith(1, "/competitor-observatory/archive/preview", { archive: { schema_version: 1, snapshots: [] } });
    expect(api.post).toHaveBeenNthCalledWith(2, "/competitor-observatory/archive/import", { preview_token: "compatible-token" });
});

test("failure messages never repeat private upstream response bodies", () => {
    expect(service.observatoryError({ response: { status: 500, data: { detail: "private-config-content" } } })).not.toContain("private-config-content");
    expect(service.observatoryError({ response: { status: 403 } })).toContain("الصلاحية");
});
