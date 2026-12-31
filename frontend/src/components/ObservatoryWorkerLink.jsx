import { useCallback, useEffect, useId, useRef, useState } from "react";
import { DownloadSimple, FileArrowUp, ShieldCheck } from "@phosphor-icons/react";
import { useAuth } from "../context/AuthContext";
import * as service from "../services/competitorObservatory";

const POLICY_LIMIT = 256_000;
const PAIRING_LIMIT = 4096;
const HEX64 = /^[a-f0-9]{64}$/;
const HEX32 = /^[a-f0-9]{32}$/;
const hex64 = (value) => typeof value === "string" && value.length === 64 && HEX64.test(value);
const hex32 = (value) => typeof value === "string" && value.length === 32 && HEX32.test(value);
const PROFILE_KEYS = ["id", "host", "store_name", "allowed_hosts", "list_paths", "entry_paths", "default_list_path", "default_sort", "sources"];
const POLICY_ERROR = "ملف الإعدادات غير صالح. اختر ملف الإعدادات المختصر للعامل دون بيانات الدخول أو الإعدادات الخاصة.";
const PAIRING_ERROR = "ملف الإلحاق غير صالح. اختر ملف إلحاق العامل، ولا ترفع ملف بيانات الدخول.";
const count = (value) => new Intl.NumberFormat("ar-SA").format(value);
const text = (value, max = 2048) => typeof value === "string" && value.length <= max;
const object = (value) => !!value && typeof value === "object" && !Array.isArray(value);
const shape = (value, keys, required = keys) => object(value)
    && Object.keys(value).every((key) => keys.includes(key))
    && required.every((key) => Object.prototype.hasOwnProperty.call(value, key));
const strings = (value, maxItems, maxLength = 2048) => Array.isArray(value) && value.length <= maxItems
    && value.every((item) => text(item, maxLength));

function host(value) {
    try {
        const url = new URL(`https://${value}/`);
        return text(value, 253) && !!value && url.hostname === value && !url.port
            && !url.username && !url.password && url.pathname === "/" && !url.search && !url.hash;
    } catch { return false; }
}

function validPolicy(descriptor) {
    if (!shape(descriptor, ["version", "web_policy", "worker_config_sha256"])
        || descriptor.version !== 1 || !hex64(descriptor.worker_config_sha256)) return false;
    const policy = descriptor.web_policy;
    if (!shape(policy, ["version", "profiles", "timezone", "schedule_times"]) || policy.version !== 1
        || policy.timezone !== "Asia/Riyadh" || !strings(policy.schedule_times, 2, 5)
        || policy.schedule_times.some((slot) => !/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(slot))
        || new Set(policy.schedule_times).size !== policy.schedule_times.length
        || !Array.isArray(policy.profiles) || policy.profiles.length > 30) return false;
    const identifiers = new Set();
    return policy.profiles.every((profile) => {
        if (!shape(profile, PROFILE_KEYS, ["id", "host", "allowed_hosts", "list_paths"])
            || !text(profile.id, 80) || !profile.id || /[^A-Za-z0-9_-]/.test(profile.id) || identifiers.has(profile.id)
            || !host(profile.host) || !strings(profile.allowed_hosts, 30, 253) || !profile.allowed_hosts.length
            || !profile.allowed_hosts.includes(profile.host) || !profile.allowed_hosts.every(host)
            || !strings(profile.list_paths, 200, 500) || !profile.list_paths.length) return false;
        identifiers.add(profile.id);
        if (["store_name", "default_sort", "default_list_path"].some((key) => key in profile && !text(profile[key]))) return false;
        if ("default_list_path" in profile && !profile.default_list_path.startsWith("/")) return false;
        if ("entry_paths" in profile && (!strings(profile.entry_paths, 100) || profile.entry_paths.some((path) => !path.startsWith("/")))) return false;
        if (!("sources" in profile)) return true;
        return Array.isArray(profile.sources) && profile.sources.length <= 200 && profile.sources.every((source) => {
            if (!shape(source, ["url", "scope", "sort"], ["url"]) || !text(source.url)
                || ["scope", "sort"].some((key) => key in source && !text(source[key]))) return false;
            const url = service.publicLink(source.url);
            return !!url && new URL(url).hostname === profile.host;
        });
    });
}

function validPairing(descriptor) {
    return shape(descriptor, ["version", "credential_id", "verifier", "policy_ref"])
        && descriptor.version === 1 && hex32(descriptor.credential_id)
        && hex64(descriptor.verifier) && hex64(descriptor.policy_ref);
}

async function readDescriptor(file, kind) {
    const limit = kind === "policy" ? POLICY_LIMIT : PAIRING_LIMIT;
    const invalid = kind === "policy" ? POLICY_ERROR : PAIRING_ERROR;
    if (!file || !Number.isFinite(file.size) || file.size <= 0 || file.size > limit) throw new Error(invalid);
    let value;
    try {
        const contents = typeof file.text === "function" ? await file.text() : await new Promise((resolve, reject) => {
            const reader = new FileReader();
            reader.onload = () => resolve(String(reader.result || ""));
            reader.onerror = () => reject(new Error(invalid));
            reader.readAsText(file);
        });
        if (new Blob([contents]).size > limit || /obsw_[a-f0-9]{32}\.[A-Za-z0-9_-]{43}/.test(contents)) throw new Error(invalid);
        value = JSON.parse(contents.replace(/^\uFEFF/, ""));
    } catch { throw new Error(invalid); }
    if (!(kind === "policy" ? validPolicy(value) : validPairing(value))) throw new Error(invalid);
    return value;
}

function dateTime(value) {
    const date = new Date(value || "");
    return Number.isNaN(date.getTime()) ? "غير معروف" : new Intl.DateTimeFormat("ar-SA", {
        dateStyle: "long", timeStyle: "short", timeZone: "Asia/Riyadh",
    }).format(date);
}

function identityStatus(identity, policy) {
    if (identity.revoked_at) return ["ملغى", false];
    const expiry = new Date(identity.expires_at || "").getTime();
    if (!Number.isFinite(expiry)) return ["حالة الصلاحية غير معروفة", false];
    if (expiry <= Date.now()) return ["منتهي الصلاحية", false];
    if (!identity.active) return ["غير فعّال", false];
    if (!policy?.configured || !policy?.enabled || policy?.state === "updating"
        || identity.policy_ref !== policy.policy_ref || identity.config_epoch !== policy.config_epoch
        || identity.configuration_sha256 !== policy.configuration_sha256) return ["يحتاج إعادة ربط", false];
    return ["تفويض فعّال", true];
}

export default function ObservatoryWorkerLink({ onChanged }) {
    const { user } = useAuth();
    return service.observatoryOwnerLinkAccess(user)
        ? <OwnerWorkerLink key={user.id} onChanged={onChanged} /> : null;
}

function OwnerWorkerLink({ onChanged }) {
    const id = useId();
    const [policy, setPolicy] = useState(null);
    const [identities, setIdentities] = useState([]);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState("");
    const [notice, setNotice] = useState("");
    const [draft, setDraft] = useState(null);
    const [pairing, setPairing] = useState(null);
    const [policyConsent, setPolicyConsent] = useState(false);
    const [pairingConsent, setPairingConsent] = useState(false);
    const [reading, setReading] = useState("");
    const [busy, setBusy] = useState("");
    const [revoke, setRevoke] = useState(null);
    const mounted = useRef(false);
    const controller = useRef(null);
    const generation = useRef(0);
    const fileSequence = useRef(0);
    const actionLock = useRef(false);
    const updating = policy?.state === "updating";
    const ready = policy?.configured === true && policy?.enabled === true && !updating;
    const knownEpoch = Number.isSafeInteger(policy?.config_epoch) && policy.config_epoch >= 0;

    const load = useCallback(async () => {
        controller.current?.abort();
        const request = new AbortController();
        controller.current = request;
        const current = ++generation.current;
        setLoading(true);
        setError("");
        const results = await Promise.allSettled([
            service.getWorkerPolicy(request.signal), service.getWorkerIdentities(request.signal),
        ]);
        if (!mounted.current || request.signal.aborted || current !== generation.current) return;
        if (results[0].status === "fulfilled") setPolicy(results[0].value);
        if (results[1].status === "fulfilled") setIdentities((Array.isArray(results[1].value?.identities) ? results[1].value.identities : [])
            .filter((identity) => object(identity) && hex32(identity.credential_id)));
        const failure = results.find((result) => result.status === "rejected");
        if (failure) setError(service.workerLinkError(failure.reason, "تعذّر تحميل حالة الربط. حدّثها للمحاولة مجددًا."));
        setLoading(false);
    }, []);

    useEffect(() => {
        mounted.current = true;
        load();
        return () => { mounted.current = false; controller.current?.abort(); fileSequence.current += 1; };
    }, [load]);

    async function selectFile(event, kind) {
        const file = event.target.files?.[0];
        event.target.value = "";
        const sequence = ++fileSequence.current;
        if (kind === "policy") { setDraft(null); setPolicyConsent(false); }
        else { setPairing(null); setPairingConsent(false); }
        setError(""); setNotice(""); setReading("");
        if (!file) return;
        setReading(kind);
        const expectedEpoch = policy?.config_epoch;
        try {
            const descriptor = await readDescriptor(file, kind);
            if (!mounted.current || sequence !== fileSequence.current) return;
            if (kind === "policy") setDraft({ descriptor, expectedEpoch, attempted: false });
            else if (!ready || descriptor.policy_ref !== policy.policy_ref) setError("ملف الإلحاق يخص إعدادات مختلفة. نزّل ملف الموافقة الحالي وأعد إنشاء ملف الإلحاق.");
            else setPairing(descriptor);
        } catch (failure) {
            if (mounted.current && sequence === fileSequence.current) setError(failure.message);
        } finally {
            if (mounted.current && sequence === fileSequence.current) setReading("");
        }
    }

    async function action(name, operation, success, refresh = false) {
        if (actionLock.current || !mounted.current) return;
        actionLock.current = true;
        setBusy(name); setError(""); setNotice("");
        try {
            await operation();
            if (!mounted.current) return;
            setNotice(success);
            if (refresh) { await load(); if (mounted.current) onChanged?.(); }
        } catch (failure) {
            if (mounted.current) setError(service.workerLinkError(failure));
        } finally {
            actionLock.current = false;
            if (mounted.current) setBusy("");
        }
    }

    async function approve() {
        if (!draft || !policyConsent || !Number.isSafeInteger(draft.expectedEpoch) || actionLock.current) return;
        const selected = draft;
        setDraft({ ...selected, attempted: true });
        await action("approve", async () => {
            const result = await service.approveWorkerPolicy(selected.descriptor, selected.expectedEpoch);
            if (!mounted.current) return;
            setPolicy(result);
            if (result.state !== "updating" && result.configured === true && result.enabled === true) {
                setDraft(null); setPolicyConsent(false); setPairing(null); setPairingConsent(false);
                onChanged?.();
            }
        }, "استُلم طلب الاعتماد. راجع حالة الإعدادات في اللوحة قبل إلحاق العامل.");
    }

    async function revokeIdentity(identity) {
        const result = await service.revokeWorker(identity.credential_id);
        if (!mounted.current) return;
        if (result?.credential_id === identity.credential_id) setIdentities((current) => current.map((item) =>
            item.credential_id === identity.credential_id ? { ...item, ...result } : item));
        setRevoke(null);
    }

    const disabled = !!busy || !!reading;
    const preview = draft?.descriptor.web_policy;
    const profiles = preview?.profiles.length ?? (typeof policy?.profiles === "number" ? policy.profiles : 0);
    const sources = preview ? preview.profiles.reduce((total, profile) => total + (profile.sources?.length || 0), 0) : (policy?.sources || 0);
    const times = preview?.schedule_times || policy?.schedule_times || [];

    return <section className="co-panel co-worker-link" aria-labelledby={`${id}-title`}>
        <div className="co-panel-heading"><div className="co-worker-heading"><span className="co-worker-shield"><ShieldCheck size={25} /></span><div><span className="co-eyebrow">إعداد خاص بالمالك</span><h2 id={`${id}-title`}>ربط عامل الرصد</h2><p>اعتمد إعدادات المتاجر، ثم فوّض العامل الخارجي للرصد.</p></div></div><button className="co-text-button" disabled={disabled || loading} onClick={load}>تحديث حالة الربط</button></div>
        <p className={`co-worker-state ${updating ? "co-worker-pending" : ""}`} role="status">{loading ? "جارٍ تحميل حالة الربط…" : updating ? "اعتماد الإعدادات قيد الاستكمال. اختر الملف نفسه واستكمل الاعتماد؛ الإلحاق والتنزيل متوقفان مؤقتًا." : ready ? "الإعدادات معتمدة. يمكنك تنزيل ملف الموافقة وإلحاق العامل." : "الربط غير مفعّل. ابدأ باختيار ملف إعدادات المتاجر المختصر واعتماده."}</p>
        {error && <p className="co-error" role="alert">{error}</p>}
        {notice && <p className="co-notice" role="status">{notice}</p>}
        <div className="co-worker-steps">
            <div className="co-worker-step"><span className="co-worker-step-number">١</span><h3>اعتماد إعدادات المتاجر</h3><p>اختر الملف المختصر المصدّر للعامل، ثم راجع ملخصه.</p><label className={`co-button co-secondary co-worker-file ${disabled || loading || !knownEpoch ? "co-worker-disabled" : ""}`}><FileArrowUp size={17} />اختيار ملف الإعدادات<input aria-label="ملف إعدادات المتاجر المختصر" type="file" accept="application/json,.json" disabled={disabled || loading || !knownEpoch} onChange={(event) => selectFile(event, "policy")} /></label>
                {(preview || ready || updating) && <dl className="co-worker-summary"><div><dt>المتاجر</dt><dd>{count(profiles)}</dd></div><div><dt>القوائم</dt><dd>{count(sources)}</dd></div><div className="co-worker-times"><dt>الرصد بتوقيت الرياض</dt><dd>{times.length ? times.join(" · ") : "دون مواعيد مجدولة"}</dd></div></dl>}
                {draft && <><label className="co-worker-consent"><input type="checkbox" checked={policyConsent} disabled={disabled} onChange={(event) => setPolicyConsent(event.target.checked)} /><span>راجعت الملخص وأوافق على اعتماد هذه الإعدادات للمرصد.</span></label><button className="co-button co-primary" disabled={!policyConsent || disabled} onClick={approve}>{busy === "approve" ? "جارٍ الاعتماد…" : draft.attempted || updating ? "استكمال الاعتماد" : "اعتماد الإعدادات"}</button></>}
            </div>
            <div className="co-worker-step"><span className="co-worker-step-number">٢</span><h3>تسليم موافقة التطبيق</h3><p>نزّل ملف الموافقة الحالي وأضفه إلى العامل لإعداد ملف الإلحاق.</p><button className="co-button co-secondary" disabled={!ready || loading || disabled} onClick={() => action("download", service.downloadWorkerApproval, "نُزّل ملف الموافقة الحالي. استخدمه لإعداد ملف إلحاق العامل.")}><DownloadSimple size={17} />تنزيل ملف الموافقة</button><small>يحتوي الملف على مرجع الموافقة، دون بيانات دخول حسابك.</small></div>
            <div className="co-worker-step"><span className="co-worker-step-number">٣</span><h3>إلحاق عامل الرصد</h3><p>اختر ملف الإلحاق الناتج عن العامل بعد استلام موافقة التطبيق.</p><label className={`co-button co-secondary co-worker-file ${!ready || loading || disabled ? "co-worker-disabled" : ""}`}><FileArrowUp size={17} />اختيار ملف الإلحاق<input aria-label="ملف إلحاق عامل الرصد" type="file" accept="application/json,.json" disabled={!ready || loading || disabled} onChange={(event) => selectFile(event, "pairing")} /></label>
                {pairing && <><p className="co-worker-file-ready">ملف الإلحاق متوافق مع الإعدادات الحالية.</p><label className="co-worker-consent"><input type="checkbox" checked={pairingConsent} disabled={disabled} onChange={(event) => setPairingConsent(event.target.checked)} /><span>أوافق على تفويض هذا العامل للرصد ضمن الإعدادات المعتمدة.</span></label><button className="co-button co-primary" disabled={!pairingConsent || !ready || disabled || pairing.policy_ref !== policy?.policy_ref} onClick={() => action("enroll", async () => { await service.enrollWorker(pairing); if (mounted.current) { setPairing(null); setPairingConsent(false); } }, "تم اعتماد تفويض العامل. راجع سجل الجولات للتحقق من تشغيله.", true)}>اعتماد العامل</button></>}
            </div>
        </div>
        <div className="co-worker-identities"><h3>تفويضات عوامل الرصد</h3><p>التفويض الفعّال لا يؤكد تشغيل العامل. تظهر نتائج التشغيل في سجل جولات الرصد.</p>{!identities.length ? <p className="co-worker-empty">{loading ? "جارٍ تحميل التفويضات…" : "لا توجد عوامل مفوّضة حتى الآن."}</p> : <ul>{identities.map((identity, index) => {
            const [status, active] = identityStatus(identity, policy);
            return <li key={identity.credential_id}><div><h4>عامل الرصد {count(index + 1)} <span className={`co-badge ${active ? "success" : ""}`}>{status}</span></h4><p>تاريخ الاعتماد: {dateTime(identity.created_at)}</p><p>انتهاء الصلاحية: {dateTime(identity.expires_at)} <span className="co-worker-zone">بتوقيت الرياض</span></p></div>{!identity.revoked_at && <div className="co-worker-revoke">{revoke === identity.credential_id ? <><p>إلغاء التفويض يوقف وصول هذا العامل إلى المرصد.</p><button className="co-button co-secondary" disabled={disabled} onClick={() => action("revoke", () => revokeIdentity(identity), "أُلغي تفويض العامل.", true)}>تأكيد إلغاء التفويض</button><button className="co-text-button" disabled={disabled} onClick={() => setRevoke(null)}>تراجع</button></> : <button className="co-text-button" disabled={disabled} onClick={() => setRevoke(identity.credential_id)}>إلغاء التفويض</button>}</div>}</li>;
        })}</ul>}</div>
    </section>;
}
