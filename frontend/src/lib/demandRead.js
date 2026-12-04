import { useEffect, useMemo } from 'react';
import http from './api';

const visible = () => document.visibilityState !== 'hidden' && document.hidden !== true && navigator.onLine !== false;
const aborted = () => new DOMException('Read is no longer visible', 'AbortError');
const consumerId = () => globalThis.crypto?.randomUUID?.()
  || `read-${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
const releasePath = value => typeof value === 'string'
  && /^\/(?:operational-balances\/workspace|dashboard-v2|preparation-work-v1\/assembly)\/read-demand\/[^/?#]+$/.test(value);

function createAttempt(id) {
  let claim = null, active = true;
  const release = () => {
    if (!claim) return;
    const current = claim;
    claim = null;
    Promise.resolve().then(() => http.delete(current, {
      params: { consumer_id: id }, timeout: 5000,
    })).catch(() => {});
  };
  return {
    consumerId: id,
    get active() { return active; },
    claim(path) {
      if (!releasePath(path)) throw new Error('Invalid read demand release path');
      if (claim && claim !== path) release();
      claim = path;
      if (!active || !visible()) release();
    },
    release,
    dispose() { active = false; release(); },
  };
}

// A mounted query owns its attempts. Each resumed attempt gets a new consumer
// so a delayed release from its predecessor cannot cancel the new lease.
export function createReadDemand() {
  let active = true, latestId = consumerId(), first = true;
  const attempts = new Set();
  const release = () => { for (const attempt of attempts) attempt.dispose(); };
  return {
    get consumerId() { return latestId; },
    get active() { return active; },
    activate() { active = true; },
    begin() {
      if (!first) latestId = consumerId();
      first = false;
      const attempt = createAttempt(latestId);
      attempts.add(attempt);
      if (!active) attempt.dispose();
      return attempt;
    },
    finish(attempt) { attempt.dispose(); attempts.delete(attempt); },
    release,
    dispose() { active = false; release(); },
  };
}

export function useReadDemand(key, enabled = true) {
  const demand = useMemo(() => createReadDemand(), [key]);
  useEffect(() => {
    demand.activate();
    if (!enabled) { demand.dispose(); return undefined; }
    const pause = () => { if (!visible()) demand.release(); };
    document.addEventListener('visibilitychange', pause);
    window.addEventListener('offline', pause);
    return () => {
      demand.dispose();
      document.removeEventListener('visibilitychange', pause);
      window.removeEventListener('offline', pause);
    };
  }, [demand, enabled]);
  return demand;
}

function wait(ms, signal) {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) { reject(aborted()); return; }
    const cancel = () => { clearTimeout(timer); signal?.removeEventListener('abort', cancel); reject(aborted()); };
    const timer = setTimeout(() => { signal?.removeEventListener('abort', cancel); resolve(); }, ms);
    signal?.addEventListener('abort', cancel, { once: true });
  });
}

// request returns the HTTP response, not only its body. Only an explicit 202
// preparation response can poll; a completed or failed read never refreshes.
export async function demandRead(request, config = {}, options = {}) {
  const { readDemand, signal: parentSignal, ...network } = config;
  const owner = readDemand || createReadDemand();
  const demand = owner.begin();
  const controller = new AbortController();
  const signal = controller.signal;
  const cancel = () => controller.abort(parentSignal.reason);
  if (parentSignal?.aborted) cancel();
  else parentSignal?.addEventListener('abort', cancel, { once: true });
  let timedOut = false;
  const timeout = Number.isFinite(options.maxWaitMs) && options.maxWaitMs > 0
    ? setTimeout(() => {
      if (signal.aborted) return;
      timedOut = true;
      controller.abort();
    }, options.maxWaitMs) : null;
  let polling = false, preparingResponses = 0;
  const release = () => demand.release();
  signal?.addEventListener('abort', release, { once: true });
  const assertActive = () => {
    if (signal?.aborted || !demand.active || !visible()) throw aborted();
  };
  try {
    for (;;) {
      assertActive();
      const response = await request({ ...network, signal,
        headers: { ...network.headers, 'X-Mezan-Read-Consumer': demand.consumerId, ...(polling && { 'X-Mezan-Read-Poll': '1' }) },
      });
      const value = response?.data;
      if (response?.status === 202) {
        if (value?.status !== 'preparing' || typeof value.key !== 'string' || !value.key
          || !Number.isSafeInteger(value.retry_after_ms) || value.retry_after_ms < 0
          || value.retry_after_ms > 2147483647) {
          throw new Error('Invalid read preparation response');
        }
        demand.claim(value.release_url || `${options.releasePath || '/operational-balances/workspace/read-demand'}/${encodeURIComponent(value.key)}`);
        polling = true;
        assertActive();
        // Add only two early checks before returning to the steady cadence.
        // A slower server hint is backpressure and must never be shortened.
        const cadence = [500, 1000, 500, 500, 1000][preparingResponses] ?? 2000;
        preparingResponses += 1;
        await wait(value.retry_after_ms > 2000 ? value.retry_after_ms : cadence, signal);
        continue;
      }
      assertActive();
      if (value?.status === 'failed') {
        throw Object.assign(new Error('Read preparation failed'), {
          response: { status: 503, data: { detail: value.detail || { message: 'تعذر تجهيز البيانات. أعد المحاولة.' } } },
        });
      }
      return value;
    }
  } catch (error) {
    demand.release();
    if (timedOut) throw Object.assign(new Error('Operational read timed out'), {
      code: 'OPERATIONAL_VISIBLE_READ_TIMEOUT',
    });
    throw error;
  } finally {
    if (timeout !== null) clearTimeout(timeout);
    parentSignal?.removeEventListener('abort', cancel);
    signal.removeEventListener('abort', release);
    owner.finish(demand);
    if (!readDemand) owner.dispose();
  }
}
