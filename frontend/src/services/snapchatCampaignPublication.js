import api from "../lib/api";

const BASE = "/integrations-v2/snapchat_ads/management/publications";

export function publicationAmountToMicro(value) {
    const text = String(value || "").trim();
    if (!/^\d{1,9}(?:\.\d{1,6})?$/.test(text)) {
        throw new Error("أدخل الميزانية بعملة الحساب وبحد أقصى ست منازل عشرية.");
    }
    const [whole, fraction = ""] = text.split(".");
    const micro = Number(whole) * 1_000_000 + Number(fraction.padEnd(6, "0"));
    if (!Number.isSafeInteger(micro) || micro <= 0) throw new Error("الميزانية غير صالحة.");
    return micro;
}

export function publicationDateTimeInAccount(value, timeZone) {
    if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(String(value || "")) || !timeZone) {
        throw new Error("أدخل الوقت بتوقيت الحساب الإعلاني الموثق.");
    }
    const [year, month, day, hour, minute] = value.split(/[-T:]/).map(Number);
    const target = Date.UTC(year, month - 1, day, hour, minute);
    if (new Date(target).toISOString().slice(0, 16) !== value) throw new Error("التاريخ أو الوقت غير صالح.");
    const formatter = new Intl.DateTimeFormat("en-CA", { timeZone, year: "numeric", month: "2-digit",
        day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" });
    const wallTime = (instant) => {
        const parts = Object.fromEntries(formatter.formatToParts(new Date(instant))
            .filter((part) => part.type !== "literal").map((part) => [part.type, Number(part.value)]));
        return Date.UTC(parts.year, parts.month - 1, parts.day, parts.hour, parts.minute, parts.second);
    };
    const offsets = new Set([-86400000, 0, 86400000].map((delta) => wallTime(target + delta) - target - delta));
    const candidates = [...offsets].map((offset) => target - offset).filter((instant) => wallTime(instant) === target);
    if (candidates.length !== 1) throw new Error("وقت الحساب غير موجود أو يتكرر بسبب التوقيت الصيفي؛ اختر وقتًا آخر.");
    return new Date(candidates[0]).toISOString();
}

export function publicationError(error) {
    return error?.response?.data?.detail?.message
        || error?.response?.data?.detail?.code || error?.message || "تعذّرت متابعة نشر الحملة.";
}

export async function previewSnapchatPublication(request) {
    return (await api.post(BASE + "/preview", request)).data;
}
export async function saveSnapchatPublicationDraft(request) {
    return (await api.post(BASE + "/draft", request)).data;
}
export async function listSnapchatPublications() {
    return (await api.get(BASE)).data.publications || [];
}
export async function getSnapchatPublication(id) {
    return (await api.get(BASE + "/" + encodeURIComponent(id))).data;
}
export async function getSnapchatPublicationByKey(key) {
    return (await api.get(BASE + "/current", { params: { idempotency_key: key } })).data;
}
export async function approveSnapchatPublication(job) {
    if (!job?.confirm_token) throw new Error("استعد المعاينة نفسها للحصول على رمز الاعتماد.");
    return (await api.post(BASE + "/" + encodeURIComponent(job.publication_id) + "/approve", {
        confirm_token: job.confirm_token, expected_revision: job.revision,
    })).data;
}
export async function executeSnapchatPublication(id) {
    return (await api.post(BASE + "/" + encodeURIComponent(id) + "/execute")).data;
}
export async function reconcileSnapchatPublication(id) {
    return (await api.post(BASE + "/" + encodeURIComponent(id) + "/reconcile")).data;
}
export async function reviewSnapchatPublication(id) {
    return (await api.post(BASE + "/" + encodeURIComponent(id) + "/review")).data;
}

