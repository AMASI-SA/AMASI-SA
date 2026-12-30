import api from "../lib/api";

const BASE = "/competitor-observatory";
const MAX_EXPORT_ERROR_BYTES = 16_384;
const segment = (value) => encodeURIComponent(String(value));
const data = (request) => request.then((response) => response.data);
let previewSequence = 0;

function previewOptions(key, signal) {
    // Generate once per action so a transport retry keeps the same identity.
    if (!key) {
        if (typeof globalThis.crypto?.randomUUID === "function") key = globalThis.crypto.randomUUID();
        else if (typeof globalThis.crypto?.getRandomValues === "function") {
            const bytes = new Uint8Array(16);
            globalThis.crypto.getRandomValues(bytes);
            key = Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
        } else {
            key = `preview-${Date.now().toString(36)}-${++previewSequence}-${Math.random().toString(36).slice(2)}`;
        }
    }
    return { headers: { "Idempotency-Key": key }, ...(signal ? { signal } : {}) };
}

export function observatoryAccess(user) {
    const permissions = Array.isArray(user?.permissions) ? user.permissions : [];
    const owner = user?.is_owner === true || user?.role === "owner";
    if (!owner && Array.isArray(user?.web_page_access?.pages)) {
        const grant = user.web_page_access.pages.find((page) => page.id === "intelligence.competitor_observatory");
        return { read: ["read", "write"].includes(grant?.mode), manage: grant?.mode === "write" };
    }
    const manage = owner || permissions.includes("competitor_observatory.manage");
    return { read: manage || permissions.includes("competitor_observatory.read"), manage };
}

export function publicLink(value) {
    try {
        const url = new URL(value);
        return url.protocol === "https:" && !url.username && !url.password ? url.href : null;
    } catch { return null; }
}

export function reportParams(values = {}) {
    const keys = ["source_id", "store", "comparison", "baseline_at", "current_at", "filter", "limit", "offset"];
    return Object.fromEntries(keys.filter((key) => values[key] !== "" && values[key] != null)
        .map((key) => [key, values[key]]));
}

export const getSources = (signal) => data(api.get(`${BASE}/sources`, { signal }));
export const previewSource = (url, signal, key) => data(api.post(`${BASE}/sources/preview`, { url }, previewOptions(key, signal)));
export const saveSource = (source, key) => data(api.post(`${BASE}/sources`, source, previewOptions(key)));
export const saveSourceBatch = (sources, key) => data(api.post(`${BASE}/sources/batch`, { sources }, previewOptions(key)));
export const updateSource = (id, patch, key) => data(api.patch(`${BASE}/sources/${segment(id)}`, patch, previewOptions(key)));
export const queueSourceRun = (id, key) => data(api.post(`${BASE}/sources/${segment(id)}/runs`, {}, {
    headers: { "Idempotency-Key": key },
}));
export const getReport = (values, signal) => data(api.get(`${BASE}/report`, { params: reportParams(values), signal }));
export const getRuns = (sourceId, signal) => data(api.get(`${BASE}/runs`, { params: sourceId ? { source_id: sourceId } : {}, signal }));
export const getAlerts = (signal) => data(api.get(`${BASE}/alerts`, { signal }));
export const acknowledgeAlert = (id) => data(api.post(`${BASE}/alerts/${segment(id)}/ack`, {}));
export const getProductHistory = (sourceId, productId, signal) => data(api.get(
    `${BASE}/products/${segment(sourceId)}/${segment(productId)}/history`, { signal },
));
export const setProductFlags = (sourceId, productId, flags) => data(api.patch(
    `${BASE}/products/${segment(sourceId)}/${segment(productId)}/flags`, flags,
));
export const previewArchive = (archive) => data(api.post(`${BASE}/archive/preview`, { archive }));
export const importArchive = (previewToken) => data(api.post(`${BASE}/archive/import`, { preview_token: previewToken }));

async function decodeExportError(error) {
    const response = error?.response;
    const blob = response?.data;
    if (!(blob instanceof Blob) || blob.size > MAX_EXPORT_ERROR_BYTES) return;
    const type = (blob.type || response.headers?.get?.("content-type") || response.headers?.["content-type"] || "")
        .split(";", 1)[0].trim().toLowerCase();
    if (type !== "application/json" && !type.endsWith("+json")) return;
    try {
        const text = typeof blob.text === "function" ? await blob.text() : await new Promise((resolve, reject) => {
            const reader = new FileReader();
            reader.onload = () => resolve(String(reader.result || ""));
            reader.onerror = () => reject(reader.error);
            reader.readAsText(blob);
        });
        const parsed = JSON.parse(text);
        if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) response.data = parsed;
    } catch {
        // Invalid/non-JSON downloads retain the original status and safe message.
    }
}

export async function downloadReport(format, values) {
    if (!["xlsx", "pdf"].includes(format)) throw new Error("unsupported_export");
    let response;
    try {
        response = await api.get(`${BASE}/export.${format}`, { params: reportParams(values), responseType: "blob" });
    } catch (error) {
        await decodeExportError(error);
        throw error;
    }
    const url = URL.createObjectURL(response.data);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = `observatory-report.${format}`;
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function riyadhInputTime(value) {
    if (!value) return "";
    const date = new Date(`${value}:00+03:00`);
    return Number.isNaN(date.getTime()) ? "" : date.toISOString();
}

export function observatoryError(error, fallback = "تعذّر إتمام العملية. حاول مجددًا.") {
    if (error?.response?.status === 403) return "لا تملك الصلاحية اللازمة لهذه العملية.";
    if (error?.response?.status === 409) return "توجد جولة قيد التنفيذ أو أن هذه القائمة محفوظة مسبقًا.";
    if (error?.response?.status === 422) {
        const code = error.response.data?.detail?.code;
        if (code === "export_limit_exceeded") return "التقرير يتجاوز حد التصدير (٥٬٠٠٠ منتج). حدد متجرًا أو قسمًا ثم أعد التصدير.";
        if (code === "report_requires_store_or_section_filter") return "التقرير واسع جدًا. حدد متجرًا أو قسمًا لتقليل النتائج ثم أعد المحاولة.";
        return "تحقق من الرابط والحقول المطلوبة قبل المحاولة مجددًا.";
    }
    if (error?.response?.status === 503) return "خدمة الرصد غير مهيأة أو غير متاحة حاليًا.";
    return fallback;
}
