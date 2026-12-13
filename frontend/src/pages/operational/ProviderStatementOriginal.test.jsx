import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import { Blob as NodeBlob } from 'buffer';
import { createHash } from 'crypto';
import ProviderStatementOriginal from './ProviderStatementOriginal';
import { operationalApi as api } from './api';

jest.mock('./api', () => ({ operationalApi: { providerStatementOriginal: jest.fn() } }));

const bytes = Buffer.from('PK\x03\x04synthetic-original');
const hash = createHash('sha256').update(bytes).digest('hex');
const scope = 'b'.repeat(64), statement = { id: 'a'.repeat(64), file_hash: hash, provider: 'emkan', filename: 'original.xlsx' };
const mime = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet';
const deferred = () => { let resolve; const promise = new Promise(yes => { resolve = yes; }); return { promise, resolve }; };
const digestBytes = value => {
    const result = createHash('sha256').update(Buffer.from(value)).digest();
    return result.buffer.slice(result.byteOffset, result.byteOffset + result.byteLength);
};
const response = (patch = {}) => ({ data: new NodeBlob([bytes], { type: mime }), headers: {
    'content-type': mime, 'x-content-sha256': hash, 'x-mezan-session-scope': scope,
}, ...patch });
let root, host, mounted, anchorClick, originalBlob, originalCrypto, originalCreate, originalRevoke;
const render = async (props = {}) => act(async () => { root.render(<ProviderStatementOriginal statement={statement} sessionScope={scope} {...props} />); mounted = true; });
const click = async () => act(async () => host.querySelector('button').click());
const visibility = async value => act(async () => {
    Object.defineProperty(document, 'visibilityState', { configurable: true, value });
    document.dispatchEvent(new Event('visibilitychange'));
});

beforeEach(() => {
    global.IS_REACT_ACT_ENVIRONMENT = true;
    jest.resetAllMocks();
    originalBlob = global.Blob; global.Blob = NodeBlob;
    originalCrypto = Object.getOwnPropertyDescriptor(global, 'crypto');
    Object.defineProperty(global, 'crypto', { configurable: true, value: { subtle: {
        digest: jest.fn(async (algorithm, value) => {
            expect(algorithm).toBe('SHA-256'); return digestBytes(value);
        }),
    } } });
    originalCreate = URL.createObjectURL; originalRevoke = URL.revokeObjectURL;
    URL.createObjectURL = jest.fn(() => 'blob:private-original'); URL.revokeObjectURL = jest.fn();
    anchorClick = jest.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
    Object.defineProperty(navigator, 'onLine', { configurable: true, value: true });
    api.providerStatementOriginal.mockResolvedValue(response());
    host = document.createElement('div'); document.body.appendChild(host); root = createRoot(host); mounted = false;
});

afterEach(async () => {
    if (mounted) await act(async () => root.unmount());
    host.remove(); anchorClick.mockRestore(); global.Blob = originalBlob;
    if (originalCrypto) Object.defineProperty(global, 'crypto', originalCrypto); else delete global.crypto;
    URL.createObjectURL = originalCreate; URL.revokeObjectURL = originalRevoke;
    delete document.visibilityState; delete navigator.onLine;
});

test('download starts only on an explicit click and verifies actual bytes before saving', async () => {
    await render(); expect(api.providerStatementOriginal).not.toHaveBeenCalled();
    await click();
    expect(api.providerStatementOriginal).toHaveBeenCalledTimes(1);
    expect(api.providerStatementOriginal).toHaveBeenCalledWith(statement.id,
        { expected_file_hash: hash, expected_session_scope: scope }, expect.objectContaining({ signal: expect.any(Object) }));
    expect(crypto.subtle.digest).toHaveBeenCalledTimes(1);
    expect(anchorClick).toHaveBeenCalledTimes(1);
    expect(anchorClick.mock.instances[0].download).toBe('original.xlsx');
    expect(URL.createObjectURL).toHaveBeenCalledWith(expect.any(NodeBlob));
});

test.each(['scope', 'hash', 'bytes', 'mime', 'empty'])('unproved original %s cannot download', async kind => {
    const result = response();
    if (kind === 'scope') result.headers['x-mezan-session-scope'] = 'c'.repeat(64);
    if (kind === 'hash') result.headers['x-content-sha256'] = 'c'.repeat(64);
    if (kind === 'bytes') result.data = new NodeBlob(['different'], { type: mime });
    if (kind === 'mime') result.headers['content-type'] = 'text/html';
    if (kind === 'empty') result.data = new NodeBlob([]);
    api.providerStatementOriginal.mockResolvedValue(result);
    await render(); await click();
    expect(anchorClick).not.toHaveBeenCalled();
    expect(URL.createObjectURL).not.toHaveBeenCalled();
    expect(host.textContent).toContain('تعذر تنزيل أصل الكشف');
});

test('two clicks share one owned read and a hidden page never automatically resumes it', async () => {
    const pending = deferred(); api.providerStatementOriginal.mockReturnValue(pending.promise);
    await render();
    await act(async () => { host.querySelector('button').click(); host.querySelector('button').click(); });
    const signal = api.providerStatementOriginal.mock.calls[0][2].signal;
    expect(api.providerStatementOriginal).toHaveBeenCalledTimes(1);
    await visibility('hidden'); expect(signal.aborted).toBe(true);
    await visibility('visible');
    await act(async () => pending.resolve(response()));
    expect(api.providerStatementOriginal).toHaveBeenCalledTimes(1);
    expect(anchorClick).not.toHaveBeenCalled();
});

test('late response cannot download into a changed owner session', async () => {
    const pending = deferred(); api.providerStatementOriginal.mockReturnValue(pending.promise);
    await render(); await click(); await render({ sessionScope: 'c'.repeat(64) });
    await act(async () => pending.resolve(response()));
    expect(anchorClick).not.toHaveBeenCalled();
    api.providerStatementOriginal.mockResolvedValue(response({ headers: { ...response().headers, 'x-mezan-session-scope': 'c'.repeat(64) } }));
    await click();
    expect(anchorClick).toHaveBeenCalledTimes(1);
    expect(api.providerStatementOriginal.mock.calls[1][1].expected_session_scope).toBe('c'.repeat(64));
});

test('unmount while verification is pending cannot create a download', async () => {
    const pending = deferred(); crypto.subtle.digest.mockReturnValue(pending.promise);
    await render(); await click(); expect(crypto.subtle.digest).toHaveBeenCalledTimes(1);
    await act(async () => root.unmount()); mounted = false;
    await act(async () => pending.resolve(digestBytes(bytes)));
    expect(anchorClick).not.toHaveBeenCalled(); expect(URL.createObjectURL).not.toHaveBeenCalled();
});

test('unsafe file names retain an attachment extension and cannot become HTML', async () => {
    await render({ statement: { ...statement, filename: '../folder/page.html' } }); await click();
    expect(anchorClick).toHaveBeenCalledTimes(1);
    expect(anchorClick.mock.instances[0].download).toBe('statement.xlsx');
});

test('missing owner hash or session leaves the original action unavailable', async () => {
    await render({ sessionScope: 'missing' }); await click();
    expect(api.providerStatementOriginal).not.toHaveBeenCalled(); expect(anchorClick).not.toHaveBeenCalled();
});
