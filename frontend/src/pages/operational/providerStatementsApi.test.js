import http from "../../lib/api";
import { operationalApi as api } from "./api";

jest.mock("../../lib/api", () => ({ get: jest.fn(), post: jest.fn() }));
beforeEach(() => { jest.resetAllMocks(); http.get.mockResolvedValue({ data: {} }); http.post.mockResolvedValue({ data: {} }); });

test('original download is a single cancellable hash/session-bound blob GET, never a posting', async () => {
    const params = { expected_file_hash: 'a'.repeat(64), expected_session_scope: 'b'.repeat(64) };
    const config = { signal: new AbortController().signal };
    const response = { data: new Blob(['synthetic']), headers: { 'x-content-sha256': params.expected_file_hash } };
    http.get.mockResolvedValue(response);
    await expect(api.providerStatementOriginal('statement/one', params, config)).resolves.toBe(response);
    expect(http.get).toHaveBeenCalledTimes(1);
    expect(http.get).toHaveBeenCalledWith('/operational-balances/provider-statements/statement%2Fone/original',
        { timeout: 12000, ...config, responseType: 'blob', params });
    expect(http.post).not.toHaveBeenCalled();
});

test("saved statement history and review use bounded cancellable GETs", async () => {
    const config = { signal: new AbortController().signal };
    await api.providerStatements(config);
    expect(http.get).toHaveBeenLastCalledWith("/operational-balances/provider-statements", { timeout: 30000, ...config });
    await api.providerStatementReview("statement/one", config);
    expect(http.get).toHaveBeenLastCalledWith("/operational-balances/provider-statements/statement%2Fone/review", { timeout: 30000, ...config });
    expect(http.post).not.toHaveBeenCalled();
});

test("explicit upload sends the file and stable scoped identity without a provider hint", async () => {
    const file = new File(["synthetic"], "statement.xlsx");
    const config = { signal: new AbortController().signal };
    await api.uploadProviderStatement(file, { request_id: "same-upload", expected_session_scope: "owner-period", expected_started_at: "2026-11-01T00:00:00Z" }, config);
    const [path, form, options] = http.post.mock.calls[0];
    expect(path).toBe("/operational-balances/provider-statements/upload");
    expect([...form.keys()]).toEqual(["file", "request_id", "expected_session_scope", "expected_started_at"]);
    expect(form.get("file")).toBe(file);
    expect(form.get("request_id")).toBe("same-upload");
    expect(form.get("expected_session_scope")).toBe("owner-period");
    expect(form.get("expected_started_at")).toBe("2026-11-01T00:00:00Z");
    expect(options).toEqual({ timeout: 60000, ...config });
    expect(http.get).not.toHaveBeenCalled();
});

test("confirmation forwards only the exact reviewed decision body and never refreshes balances", async () => {
    const body = { request_id: "same-confirm", expected_session_scope: "scope", expected_preview_hash: "preview",
        decisions: [{ row_id: "row-1", action: "accept_statement", existing_id: "record-1" }], confirmed: true };
    const config = { signal: new AbortController().signal };
    await api.confirmProviderStatement("statement/one", body, config);
    expect(http.post).toHaveBeenCalledTimes(1);
    expect(http.post).toHaveBeenCalledWith("/operational-balances/provider-statements/statement%2Fone/confirm", body, { timeout: 30000, ...config });
    expect(http.get).not.toHaveBeenCalled();
});

test("payment-proof approval posts the scoped JSON once without refreshing balances or posting a ledger confirmation", async () => {
    const body = { request_id: "synthetic-request", expected_session_scope: "owner-period",
        expected_started_at: "2026-11-01T00:00:00Z", preview_hash: "synthetic-preview" };
    const config = { signal: new AbortController().signal };
    const review = { payment_proof_approval: { approved: true, required: true } };
    http.post.mockResolvedValue({ data: review });
    await expect(api.approveProviderStatementPaymentProof("statement/one", body, config)).resolves.toBe(review);
    expect(http.post).toHaveBeenCalledTimes(1);
    expect(http.post).toHaveBeenCalledWith("/operational-balances/provider-statements/statement%2Fone/approve-payment-proof",
        body, { timeout: 30000, ...config });
    expect(http.get).not.toHaveBeenCalled();
});

test("saved original list uses one bounded cancellable GET", async () => {
    const config = { signal: new AbortController().signal };
    await api.providerStatementSavedFiles(config);
    expect(http.get).toHaveBeenCalledWith("/operational-balances/provider-statements/saved-files", { timeout: 30000, ...config });
    expect(http.post).not.toHaveBeenCalled();
});

test("explicit saved original use pins hash, session and period without a download or follow-up GET", async () => {
    const body = { request_id: "same-saved-use", expected_session_scope: "scope", expected_started_at: "2026-11-01T00:00:00Z", expected_file_hash: "a".repeat(64) };
    const config = { signal: new AbortController().signal };
    await api.useSavedProviderStatement("saved/one", body, config);
    expect(http.post).toHaveBeenCalledWith("/operational-balances/provider-statements/saved-files/saved%2Fone/use", body, { timeout: 60000, ...config });
    expect(http.get).not.toHaveBeenCalled();
});
