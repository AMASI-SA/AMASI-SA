import { act } from "react";
import { createRoot } from "react-dom/client";
import api from "../lib/api";
import { useAuth } from "../context/AuthContext";
import ObservatoryWorkerLink from "./ObservatoryWorkerLink";

jest.mock("../lib/api", () => ({ __esModule: true, default: { get: jest.fn(), put: jest.fn(), post: jest.fn(), patch: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));

const descriptor = {
    version: 1,
    web_policy: { version: 1, timezone: "Asia/Riyadh", schedule_times: ["15:00", "23:00"], profiles: [{
        id: "synthetic", host: "catalog.example", store_name: "متجر تجريبي", allowed_hosts: ["catalog.example"],
        list_paths: ["^/list$"], entry_paths: ["/"], default_list_path: "/list", default_sort: "best_selling",
        sources: [{ url: "https://catalog.example/list", scope: "قائمة تجريبية", sort: "best_selling" }],
    }] },
    worker_config_sha256: "a".repeat(64),
};
const pairing = { version: 1, credential_id: "b".repeat(32), verifier: "c".repeat(64), policy_ref: "d".repeat(64) };
const readyPolicy = { configured: true, enabled: true, state: "ready", config_epoch: 1,
    configuration_sha256: "e".repeat(64), policy_ref: pairing.policy_ref, profiles: 1, sources: 1,
    timezone: "Asia/Riyadh", schedule_times: ["15:00", "23:00"], approved_sources: [] };
const identity = { ...pairing, verifier: undefined, active: true, config_epoch: 1,
    configuration_sha256: readyPolicy.configuration_sha256,
    created_at: "2026-12-30T12:00:00Z", expires_at: "2099-12-30T12:00:00Z", revoked_at: null };
const clone = (value) => JSON.parse(JSON.stringify(value));
let container, root, policy, identities, changed;

beforeEach(() => {
    globalThis.IS_REACT_ACT_ENVIRONMENT = true;
    useAuth.mockReturnValue({ user: { id: "native-owner", role: "owner", is_active: true, disabled: false } });
    for (const method of [api.get, api.put, api.post, api.patch]) method.mockReset();
    policy = { configured: false, enabled: false, config_epoch: 0, approved_sources: [] };
    identities = [];
    api.get.mockImplementation(async (url) => {
        if (url.endsWith("/service-policy")) return { data: policy };
        if (url.endsWith("/service-identities")) return { data: { identities } };
        if (url.endsWith("/descriptor")) return { data: { version: 1, api_origin: "https://application.example", policy_ref: readyPolicy.policy_ref,
            configuration_sha256: readyPolicy.configuration_sha256, config_epoch: 1 } };
        throw new Error("unexpected request");
    });
    api.put.mockImplementation(async () => { policy = clone(readyPolicy); return { data: policy }; });
    api.post.mockImplementation(async (url) => {
        if (url.endsWith("/enroll")) identities = [clone(identity)];
        if (url.endsWith("/revoke")) identities = [{ ...identity, active: false, revoked_at: "2026-12-30T15:00:00Z" }];
        return { data: identities[0] };
    });
    changed = jest.fn();
    container = document.createElement("div"); document.body.appendChild(container); root = createRoot(container);
});
afterEach(async () => { await act(async () => root.unmount()); container.remove(); jest.restoreAllMocks(); });
async function render() { await act(async () => root.render(<ObservatoryWorkerLink onChanged={changed} />)); }
const button = (label) => [...container.querySelectorAll("button")].find((node) => node.textContent.includes(label));
const fileInput = (kind) => container.querySelector(`[aria-label="${kind === "policy" ? "ملف إعدادات المتاجر المختصر" : "ملف إلحاق عامل الرصد"}"]`);
async function click(label) { await act(async () => button(label).click()); }
async function consent(index = 0) { await act(async () => container.querySelectorAll('input[type="checkbox"]')[index].click()); }
async function upload(kind, contents, properties = {}) {
    const file = new File([typeof contents === "string" ? contents : JSON.stringify(contents)], "configuration.json", { type: "application/json" });
    Object.defineProperty(file, "text", { value: jest.fn().mockResolvedValue(typeof contents === "string" ? contents : JSON.stringify(contents)), configurable: true });
    for (const [key, value] of Object.entries(properties)) Object.defineProperty(file, key, { value, configurable: true });
    await act(async () => {
        const input = fileInput(kind);
        Object.defineProperty(input, "files", { value: [file], configurable: true });
        input.dispatchEvent(new Event("change", { bubbles: true }));
    });
    return file;
}
function expectNoRawIdentity() {
    for (const value of [pairing.credential_id, pairing.verifier, pairing.policy_ref, descriptor.worker_config_sha256,
        readyPolicy.configuration_sha256]) expect(container.innerHTML).not.toContain(value);
    expect(container.querySelector('textarea,input[type="text"],input[type="password"]')).toBeNull();
}

test.each([
    null, { id: "staff", role: "staff", is_owner: true }, { id: "owner", is_owner: true },
    { id: "owner", role: "owner", _session_client: "amasi_mobile" },
    { id: "owner", role: "owner", _delegated_actor_id: "staff" },
    { id: "staff", web_page_access: { pages: [{ id: "intelligence.competitor_observatory", mode: "write" }] } },
])("non-native-owner session cannot read or manage worker linking: %j", async (user) => {
    useAuth.mockReturnValue({ user }); await render();
    expect(container.textContent).toBe(""); expect(api.get).not.toHaveBeenCalled();
    expect(api.put).not.toHaveBeenCalled(); expect(api.post).not.toHaveBeenCalled();
});

test("default disabled setup offers a bounded policy file without requiring an existing worker", async () => {
    await render();
    expect(container.textContent).toContain("الربط غير مفعّل");
    expect(fileInput("policy").disabled).toBe(false);
    expect(fileInput("pairing").disabled).toBe(true);
    expect(button("تنزيل ملف الموافقة").disabled).toBe(true);
    await upload("policy", descriptor);
    expect(container.textContent).toContain("15:00 · 23:00");
    expect(container.querySelectorAll(".co-worker-summary dd")[0].textContent).toBe("١");
    expect(button("اعتماد الإعدادات").disabled).toBe(true);
    expect(api.put).not.toHaveBeenCalled(); expectNoRawIdentity();
});

test.each([
    ["private worker file", { version: 1, profiles: [], user_ids: ["private-owner"], browser: { channel: "chrome" } }],
    ["raw credential file", { version: 1, credential_id: pairing.credential_id, token: `obsw_${pairing.credential_id}.${"x".repeat(43)}` }],
    ["token added to policy", { ...descriptor, token: "private-value" }],
    ["browser selectors in policy", { ...descriptor, web_policy: { ...descriptor.web_policy, profiles: [{ ...descriptor.web_policy.profiles[0], selectors: { card: ".private" } }] } }],
    ["credentials in source", { ...descriptor, web_policy: { ...descriptor.web_policy, profiles: [{ ...descriptor.web_policy.profiles[0], sources: [{ url: "https://catalog.example/list", credentials: "private-value" }] }] } }],
    ["array instead of fingerprint", { ...descriptor, worker_config_sha256: [descriptor.worker_config_sha256] }],
    ["noncanonical fingerprint", { ...descriptor, worker_config_sha256: `${descriptor.worker_config_sha256}\n` }],
    ["invalid JSON", "<script>private-value</script>"],
])("rejects %s locally and clears the previous approval draft", async (_label, invalid) => {
    await render(); await upload("policy", descriptor); await consent();
    await upload("policy", invalid);
    expect(container.textContent).toContain("ملف الإعدادات غير صالح");
    expect(button("اعتماد الإعدادات")).toBeUndefined();
    expect(container.innerHTML).not.toContain("private-value");
    expect(api.put).not.toHaveBeenCalled(); expect(api.post).not.toHaveBeenCalled();
    expectNoRawIdentity();
});

test("file size is checked before reading at the 256000-byte policy and 4KiB pairing limits", async () => {
    policy = clone(readyPolicy); await render();
    const oversizedPolicy = await upload("policy", descriptor, { size: 256001 });
    const oversizedPairing = await upload("pairing", pairing, { size: 4097 });
    expect(oversizedPolicy.text).not.toHaveBeenCalled(); expect(oversizedPairing.text).not.toHaveBeenCalled();
    expect(container.textContent).toContain("ملف الإلحاق غير صالح");
    expect(api.put).not.toHaveBeenCalled(); expect(api.post).not.toHaveBeenCalled();
});

test("native file-reader selection validates a JSON file without showing its contents", async () => {
    await render();
    const file = new File([JSON.stringify(descriptor)], "minimal-policy.json", { type: "application/json" });
    const completed = new Promise((resolve) => {
        const original = FileReader.prototype.readAsText;
        jest.spyOn(FileReader.prototype, "readAsText").mockImplementation(function read(blob) {
            this.addEventListener("loadend", resolve, { once: true });
            return original.call(this, blob);
        });
    });
    await act(async () => {
        const input = fileInput("policy");
        Object.defineProperty(input, "files", { value: [file], configurable: true });
        input.dispatchEvent(new Event("change", { bubbles: true }));
        await completed;
    });
    expect(button("اعتماد الإعدادات")).toBeDefined();
    expect(api.put).not.toHaveBeenCalled(); expectNoRawIdentity();
});

test("raw worker credential and a pairing for another policy never reach the enrollment API", async () => {
    policy = clone(readyPolicy); await render();
    const storage = jest.spyOn(Storage.prototype, "setItem");
    const log = jest.spyOn(console, "log");
    const raw = `obsw_${pairing.credential_id}.${"x".repeat(43)}`;
    await upload("pairing", { version: 1, credential_id: pairing.credential_id, token: raw });
    expect(container.textContent).toContain("لا ترفع ملف بيانات الدخول");
    expect(container.innerHTML).not.toContain(raw);
    await upload("pairing", { ...pairing, policy_ref: "f".repeat(64) });
    expect(container.textContent).toContain("يخص إعدادات مختلفة");
    expect(button("اعتماد العامل")).toBeUndefined();
    expect(api.post).not.toHaveBeenCalled(); expect(storage).not.toHaveBeenCalled(); expect(log).not.toHaveBeenCalled();
    expectNoRawIdentity();
});

test("owner approves, downloads only the application approval, enrolls and explicitly revokes a worker", async () => {
    await render(); await upload("policy", descriptor); await consent(); await click("اعتماد الإعدادات");
    expect(api.put).toHaveBeenCalledWith("/competitor-observatory/service-policy", {
        descriptor, expected_epoch: 0, confirmation: "APPROVE_OBSERVATORY_POLICY",
    });
    expect(container.textContent).toContain("الإعدادات معتمدة");
    expect(fileInput("pairing").disabled).toBe(false);
    const createUrl = URL.createObjectURL; const revokeUrl = URL.revokeObjectURL;
    URL.createObjectURL = jest.fn(() => "blob:synthetic-approval"); URL.revokeObjectURL = jest.fn();
    const anchorClick = jest.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    let approvalFile;
    try {
        jest.useFakeTimers();
        await click("تنزيل ملف الموافقة");
        expect(api.get).toHaveBeenCalledWith("/competitor-observatory/service-policy/descriptor");
        expect(URL.createObjectURL).toHaveBeenCalledTimes(1);
        expect(URL.createObjectURL.mock.calls[0][0].type).toBe("application/json");
        approvalFile = URL.createObjectURL.mock.calls[0][0];
        expect(anchorClick).toHaveBeenCalledTimes(1);
        expect(anchorClick.mock.instances[0].download).toBe("mezan-observatory-approval.json");
        expect(container.querySelector('a[download]')).toBeNull();
        jest.runOnlyPendingTimers(); expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:synthetic-approval");
    } finally { jest.useRealTimers(); URL.createObjectURL = createUrl; URL.revokeObjectURL = revokeUrl; }
    const approvalContents = await new Promise((resolve) => {
        const reader = new FileReader(); reader.onload = () => resolve(JSON.parse(reader.result)); reader.readAsText(approvalFile);
    });
    expect(approvalContents).toEqual({ version: 1, api_origin: "https://application.example", policy_ref: pairing.policy_ref,
        configuration_sha256: readyPolicy.configuration_sha256, config_epoch: 1 });
    await upload("pairing", pairing); await consent(); await click("اعتماد العامل");
    expect(api.post).toHaveBeenCalledWith("/competitor-observatory/service-identities/enroll", {
        descriptor: pairing, confirmation: "ENROLL_OBSERVATORY_WORKER",
    });
    expect(container.textContent).toContain("تفويض فعّال");
    expect(container.textContent).toContain("لا يؤكد تشغيل العامل");
    expect(container.textContent).toContain("بتوقيت الرياض");
    expect(container.textContent).not.toContain("متصل");
    expectNoRawIdentity();
    await click("إلغاء التفويض"); expect(api.post).toHaveBeenCalledTimes(1);
    await click("تأكيد إلغاء التفويض");
    expect(api.post).toHaveBeenLastCalledWith(`/competitor-observatory/service-identities/${pairing.credential_id}/revoke`, {
        confirmation: "REVOKE_OBSERVATORY_WORKER",
    });
    expect(container.textContent).toContain("ملغى"); expect(button("إلغاء التفويض")).toBeUndefined();
    expect(changed).toHaveBeenCalledTimes(3); expectNoRawIdentity();
});

test("pending approval is resumable with the same file and its original expected epoch", async () => {
    api.put.mockImplementationOnce(async () => {
        policy = { ...readyPolicy, configured: false, enabled: false, state: "updating" };
        return { data: policy };
    });
    await render(); await upload("policy", descriptor); await consent(); await click("اعتماد الإعدادات");
    expect(container.textContent).toContain("قيد الاستكمال");
    expect(button("تنزيل ملف الموافقة").disabled).toBe(true);
    expect(fileInput("pairing").disabled).toBe(true);
    expect(button("استكمال الاعتماد").disabled).toBe(false);
    await click("تحديث حالة الربط"); await click("استكمال الاعتماد");
    expect(api.put.mock.calls[0]).toEqual(api.put.mock.calls[1]);
    expect(api.put.mock.calls[1][1].expected_epoch).toBe(0);
    expect(container.textContent).toContain("الإعدادات معتمدة");
});

test("a failed approval preserves the consented draft and hides private error data", async () => {
    api.put.mockRejectedValueOnce({ response: { status: 503, data: { detail: "private-error-and-token" } } });
    await render(); await upload("policy", descriptor); await consent(); await click("اعتماد الإعدادات");
    expect(container.textContent).toContain("احتُفظ باختيارك");
    expect(container.textContent).not.toContain("private-error-and-token");
    await click("استكمال الاعتماد");
    expect(api.put.mock.calls[0]).toEqual(api.put.mock.calls[1]);
    expect(container.textContent).toContain("الإعدادات معتمدة");
});

test("policy disabled or changed still permits revocation without showing a false current authorization", async () => {
    policy = { ...readyPolicy, enabled: false, configured: false }; identities = [clone(identity)];
    await render();
    expect(container.textContent).toContain("يحتاج إعادة ربط");
    expect(container.textContent).not.toContain("تفويض فعّال");
    expect(button("إلغاء التفويض").disabled).toBe(false);
    await click("إلغاء التفويض"); await click("تأكيد إلغاء التفويض");
    expect(api.post).toHaveBeenCalledTimes(1); expect(container.textContent).toContain("ملغى");
});

test("confirmed revocation remains visible if the following metadata refresh disconnects", async () => {
    policy = clone(readyPolicy); identities = [clone(identity)]; await render();
    api.get.mockRejectedValueOnce({ response: { status: 503 } }).mockRejectedValueOnce({ response: { status: 503 } });
    await click("إلغاء التفويض"); await click("تأكيد إلغاء التفويض");
    expect(container.textContent).toContain("أُلغي تفويض العامل");
    expect(container.textContent).toContain("ملغى"); expect(container.textContent).not.toContain("تفويض فعّال");
    expect(button("إلغاء التفويض")).toBeUndefined();
    expect(container.querySelector('[role="alert"]')).not.toBeNull();
});

test("approval download rejects additional private fields before creating a downloadable blob", async () => {
    policy = clone(readyPolicy); await render();
    api.get.mockResolvedValueOnce({ data: { version: 1, api_origin: "https://application.example", policy_ref: pairing.policy_ref,
        configuration_sha256: readyPolicy.configuration_sha256, config_epoch: 1, token: "private-download" } });
    const createUrl = URL.createObjectURL; URL.createObjectURL = jest.fn();
    try {
        await click("تنزيل ملف الموافقة");
        expect(URL.createObjectURL).not.toHaveBeenCalled();
        expect(container.textContent).toContain("تعذّر تحديث الربط");
        expect(container.innerHTML).not.toContain("private-download");
    } finally { URL.createObjectURL = createUrl; }
});

test("owner-session loss aborts metadata and drops an unfinished file selection", async () => {
    await render();
    let finish;
    await upload("policy", descriptor, { text: () => new Promise((resolve) => { finish = resolve; }) });
    const signals = api.get.mock.calls.map(([, options]) => options.signal);
    useAuth.mockReturnValue({ user: { id: "staff", role: "staff" } });
    await render();
    expect(signals.every((signal) => signal.aborted)).toBe(true);
    await act(async () => finish(JSON.stringify(descriptor)));
    expect(container.textContent).toBe(""); expect(api.put).not.toHaveBeenCalled(); expect(api.post).not.toHaveBeenCalled();
});
