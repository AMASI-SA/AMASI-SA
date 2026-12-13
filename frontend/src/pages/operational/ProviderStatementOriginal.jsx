import { useEffect, useRef, useState } from 'react';
import { operationalApi as api } from './api';
import { canReadOperationalPage, visibleOperationalRead } from './visibleOperationalRead';

const HASH = /^[a-f0-9]{64}$/;
const MAX_BYTES = 10 * 1024 * 1024;
const XLSX = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet';

async function verifiedOriginal(response, statement, scope, signal) {
    const header = name => response?.headers?.get?.(name) ?? response?.headers?.[name];
    const blob = response?.data;
    const type = String(header('content-type') || '').split(';')[0].trim();
    if (!(blob instanceof Blob) || blob.size <= 0 || blob.size > MAX_BYTES
        || header('x-content-sha256') !== statement.file_hash || header('x-mezan-session-scope') !== scope
        || !(type === XLSX || statement.provider === 'paypal' && type === 'text/csv')) {
        throw new Error('invalid_statement_original');
    }
    const bytes = await blob.arrayBuffer();
    const digest = await crypto.subtle.digest('SHA-256', bytes);
    const hash = Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, '0')).join('');
    if (signal.aborted || hash !== statement.file_hash || bytes.byteLength !== blob.size) {
        throw new Error('invalid_statement_original');
    }
    const extension = type === 'text/csv' ? '.csv' : '.xlsx';
    let name = String(statement.filename || '').replace(/\\/g, '/').split('/').pop()
        .replace(/[\u0000-\u001f\u007f]/g, '').slice(0, 240);
    if (!name.toLowerCase().endsWith(extension)) name = 'statement' + extension;
    return { blob, name };
}

function saveOriginal({ blob, name }) {
    const link = document.createElement('a');
    let url;
    try {
        url = URL.createObjectURL(blob);
        link.href = url; link.download = name;
        document.body.appendChild(link); link.click();
    } finally {
        link.remove();
        if (url) setTimeout(() => URL.revokeObjectURL(url), 0);
    }
}

export default function ProviderStatementOriginal({ statement, sessionScope, disabled = false }) {
    const key = JSON.stringify([statement.id, statement.file_hash, sessionScope]);
    const currentKey = useRef(key), cleanup = useRef(null), lane = useRef({}), pending = useRef(false);
    currentKey.current = key;
    const [busy, setBusy] = useState(false), [message, setMessage] = useState('');
    useEffect(() => {
        currentKey.current = key;
        setBusy(false); setMessage(''); pending.current = false;
        return () => { currentKey.current = null; cleanup.current?.(); pending.current = false; };
    }, [key]);

    const download = () => {
        if (disabled || pending.current || !canReadOperationalPage()
            || !HASH.test(statement.id) || !HASH.test(statement.file_hash) || !HASH.test(sessionScope)) return;
        pending.current = true; setBusy(true); setMessage('');
        const expectedKey = key;
        const current = () => currentKey.current === expectedKey;
        cleanup.current?.();
        cleanup.current = visibleOperationalRead(async config => {
            const response = await api.providerStatementOriginal(statement.id,
                { expected_file_hash: statement.file_hash, expected_session_scope: sessionScope }, config);
            return verifiedOriginal(response, statement, sessionScope, config.signal);
        }, {
            onData: value => { if (current()) saveOriginal(value); },
            onError: error => {
                if (current()) setMessage([401, 403].includes(error?.response?.status)
                    ? 'انتهت الجلسة أو تغير الحساب؛ أعد فتح سجل الكشوف.'
                    : 'تعذر تنزيل أصل الكشف؛ أعد قراءة السجل وتحقق من وجود الملف الأصلي.');
            },
            onPaused: () => { if (current()) setMessage('توقف التنزيل عند مغادرة الصفحة أو انقطاع الاتصال؛ أعد المحاولة عند العودة.'); },
            onEnd: () => { if (current()) { pending.current = false; setBusy(false); } },
        }, lane.current, { singleAttemptTimeoutMs: 15000, deferUntilVisible: false });
    };

    return <>
        <button type="button" onClick={download} disabled={disabled || busy
            || !HASH.test(statement.id) || !HASH.test(statement.file_hash) || !HASH.test(sessionScope)}
            aria-label={`تنزيل أصل الكشف ${statement.filename || ''}`}>
            {busy ? 'جارٍ تنزيل الأصل…' : 'تنزيل الأصل'}
        </button>
        {message && <small role="alert">{message}</small>}
    </>;
}
