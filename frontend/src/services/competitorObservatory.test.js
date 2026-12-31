import api from "../lib/api";
import * as service from "./competitorObservatory";

jest.mock("../lib/api", () => ({ __esModule: true, default: { get: jest.fn(), post: jest.fn(), patch: jest.fn(), put: jest.fn() } }));
beforeEach(() => { for (const method of [api.get, api.post, api.patch, api.put]) { method.mockReset(); method.mockResolvedValue({ data: { ok: true } }); } });

test("worker linking requires an active native owner rather than a page grant", () => {
    const owner = { id: "native-owner", role: "owner" };
    expect(service.observatoryOwnerLinkAccess(owner)).toBe(true);
    expect(service.observatoryOwnerLinkAccess({ ...owner, is_active: true, disabled: false })).toBe(true);
    expect(service.observatoryOwnerLinkAccess({ ...owner, is_active: null, disabled: null })).toBe(true);
    for (const user of [null, { is_owner: true }, { ...owner, id: "" }, { ...owner, role: "staff", is_owner: true },
        { ...owner, disabled: true }, { ...owner, disabled: 0 }, { ...owner, disabled: 1 },
        { ...owner, disabled: "false" }, { ...owner, is_active: false }, { ...owner, is_active: 0 },
        { ...owner, is_active: 1 }, { ...owner, is_active: "true" }, { ...owner, deleted_at: "2026-01-01" },
        { ...owner, _session_client: "amasi_mobile" }, { ...owner, _mobile_actor_id: "mobile" },
        { ...owner, _delegated_actor_id: "staff" }, { ...owner, delegated: true },
        { ...owner, _mcp_subject: "client" }, { ...owner, _service_principal: "worker" },
        { ...owner, created_by: "different-owner" },
        { id: "staff", web_page_access: { pages: [{ id: "intelligence.competitor_observatory", mode: "write" }] } },
    ]) expect(service.observatoryOwnerLinkAccess(user)).toBe(false);
});

test("owner policy and identity operations use native scoped request semantics", async () => {
    const signal = new AbortController().signal;
    const descriptor = { version: 1, web_policy: { version: 1, profiles: [], timezone: "Asia/Riyadh", schedule_times: [] }, worker_config_sha256: "a".repeat(64) };
    const pairing = { version: 1, credential_id: "b".repeat(32), verifier: "c".repeat(64), policy_ref: "d".repeat(64) };
    await service.getWorkerPolicy(signal);
    await service.approveWorkerPolicy(descriptor, 0);
    await service.getWorkerIdentities(signal);
    await service.enrollWorker(pairing);
    await service.revokeWorker("worker/one");
    expect(api.get).toHaveBeenCalledWith("/competitor-observatory/service-policy", { signal });
    expect(api.put).toHaveBeenCalledWith("/competitor-observatory/service-policy", {
        descriptor, expected_epoch: 0, confirmation: "APPROVE_OBSERVATORY_POLICY",
    });
    expect(api.get).toHaveBeenCalledWith("/competitor-observatory/service-identities", { signal });
    expect(api.post).toHaveBeenCalledWith("/competitor-observatory/service-identities/enroll", {
        descriptor: pairing, confirmation: "ENROLL_OBSERVATORY_WORKER",
    });
    expect(api.post).toHaveBeenCalledWith("/competitor-observatory/service-identities/worker%2Fone/revoke", {
        confirmation: "REVOKE_OBSERVATORY_WORKER",
    });
});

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

test("preview actions have independent request identities and preserve cancellation", async () => {
    const signal = new AbortController().signal;
    await service.previewSource("https://catalog.example/list", signal);
    await service.previewSource("https://catalog.example/list", signal);
    const [first, second] = api.post.mock.calls;
    expect(first.slice(0, 2)).toEqual(["/competitor-observatory/sources/preview", { url: "https://catalog.example/list" }]);
    expect(first[2].signal).toBe(signal);
    expect(first[2].headers["Idempotency-Key"]).toEqual(expect.any(String));
    expect(first[2].headers["Idempotency-Key"].length).toBeGreaterThanOrEqual(16);
    expect(second[2].headers["Idempotency-Key"]).not.toBe(first[2].headers["Idempotency-Key"]);
});

test("a caller can retry a logical preview with its original request identity", async () => {
    await service.previewSource("https://catalog.example/list", undefined, "same-preview");
    await service.previewSource("https://catalog.example/list", undefined, "same-preview");
    expect(api.post.mock.calls[0]).toEqual(api.post.mock.calls[1]);
    expect(api.post.mock.calls[0][2]).toEqual({ headers: { "Idempotency-Key": "same-preview" } });
});

test("source mutations carry scoped preview identities without adding private payload fields", async () => {
    const source = { url: "https://catalog.example/list" };
    await service.saveSource(source, "create-one");
    await service.saveSourceBatch([source], "batch-one");
    await service.updateSource("source/one", { scope: "Synthetic list" }, "update-one");
    expect(api.post).toHaveBeenNthCalledWith(1, "/competitor-observatory/sources", source,
        { headers: { "Idempotency-Key": "create-one" } });
    expect(api.post).toHaveBeenNthCalledWith(2, "/competitor-observatory/sources/batch", { sources: [source] },
        { headers: { "Idempotency-Key": "batch-one" } });
    expect(api.patch).toHaveBeenCalledWith("/competitor-observatory/sources/source%2Fone", { scope: "Synthetic list" },
        { headers: { "Idempotency-Key": "update-one" } });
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

test("export limit JSON error blob explains how to narrow the export", async () => {
    const failure = { response: { status: 422, data: new Blob([JSON.stringify({ detail: { code: "export_limit_exceeded" } })], { type: "application/json" }) } };
    api.get.mockRejectedValue(failure);
    await expect(service.downloadReport("xlsx", { filter: "all" })).rejects.toBe(failure);
    expect(failure.response.data.detail?.code).toBe("export_limit_exceeded");
    expect(service.observatoryError(failure)).toContain("حدد متجرًا أو قسمًا");
    expect(service.observatoryError(failure)).not.toContain("الرابط");
});

test("wide report JSON errors request a store or section filter", () => {
    expect(service.observatoryError({ response: { status: 422, data: { detail: { code: "report_requires_store_or_section_filter" } } } })).toContain("حدد متجرًا أو قسمًا");
});

test.each([
    ["text/html", '<img src=x onerror="window.privateExecution=true">'],
    ["application/json", "{invalid JSON"],
    ["application/json", JSON.stringify({ detail: { code: "export_limit_exceeded" }, padding: "x".repeat(17000) })],
])("non-JSON, invalid or oversized export error %s stays generic", async (type, text) => {
    const blob = new Blob([text], { type });
    const failure = { response: { status: 422, data: blob } };
    api.get.mockRejectedValue(failure);
    await expect(service.downloadReport("pdf", {})).rejects.toBe(failure);
    expect(failure.response.data).toBe(blob);
    expect(service.observatoryError(failure)).toBe("تحقق من الرابط والحقول المطلوبة قبل المحاولة مجددًا.");
    expect(window.privateExecution).toBeUndefined();
});

test("export blob decoding preserves permission and availability status messages", async () => {
    for (const status of [403, 409, 503]) {
        const before = service.observatoryError({ response: { status } });
        const failure = { response: { status, data: new Blob([JSON.stringify({ detail: { code: "export_limit_exceeded" } })], { type: "application/json" }) } };
        api.get.mockRejectedValue(failure);
        await expect(service.downloadReport("pdf", {})).rejects.toBe(failure);
        expect(service.observatoryError(failure)).toBe(before);
    }
});
