import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import { MemoryRouter } from 'react-router-dom';
import http from '../../lib/api';
import MonitoringOrderParties from './ApprovedMonitoringCenterOrderParties';
jest.mock('react-router-dom', () => {
  global.TextEncoder = require('util').TextEncoder;
  return jest.requireActual('react-router');
});
jest.mock('../../lib/api', () => ({ __esModule: true, default: { get: jest.fn() } }));
global.IS_REACT_ACT_ENVIRONMENT = true;
const scope = 'a'.repeat(64);
const response = (extra = {}) => ({ category: 'orders', session_scope: scope, permission_version: 1, available: 79,
  as_of: '2026-12-19T00:00:00Z', parties: [
    { kind: 'provider', id: 'salla', name: 'سلة', identified_count: 78, unidentified_count: 2 },
    { kind: 'provider', id: 'paypal', name: 'باي بال', identified_count: 1, unidentified_count: 0 },
  ], ...extra });
let host, root;
beforeEach(() => {
  jest.clearAllMocks(); host = document.createElement('div'); document.body.appendChild(host); root = createRoot(host);
  Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
  Object.defineProperty(navigator, 'onLine', { configurable: true, value: true });
  http.get.mockResolvedValue({ data: response() });
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); });
const render = (props = {}) => act(async () => root.render(<MemoryRouter><MonitoringOrderParties
  sessionScope={scope} permissionVersion={1} {...props}/></MemoryRouter>));
test('Salla78 and PayPal1 use native verification counts and existing scoped review links', async () => {
  await render();
  const salla = host.querySelector('[data-testid="monitor-party-provider-salla"]');
  const paypal = host.querySelector('[data-testid="monitor-party-provider-paypal"]');
  expect(salla.textContent).toContain('٧٨'); expect(paypal.textContent).toContain('١');
  expect(salla.textContent).toContain('٢ مراجع');
  const url = new URL(salla.href);
  expect(url.searchParams.get('view')).toBe('monitor');
  expect(url.searchParams.get('kind')).toBe('provider'); expect(url.searchParams.get('id')).toBe('salla');
  expect(http.get).toHaveBeenCalledTimes(1);
  expect(http.get).toHaveBeenCalledWith('/operational-balances/workspace/monitoring/orders/parties',
    expect.objectContaining({ signal: expect.any(AbortSignal) }));
});
test('invalid or mismatched owner proof never becomes a zero or discloses party names', async () => {
  http.get.mockResolvedValue({ data: response({ session_scope: 'b'.repeat(64) }) });
  await render(); expect(host.querySelector('[role="alert"]')).not.toBeNull();
  expect(host.textContent).not.toContain('باي بال');
  expect(host.querySelectorAll('.monitor-party-card')).toHaveLength(0);
});
test('provider monitor requests a provider-only native snapshot', async () => {
  http.get.mockResolvedValue({ data: response({ category: 'providers' }) });
  await render({ reviewKind: 'provider', category: 'providers' });
  expect(http.get.mock.calls[0][0]).toBe('/operational-balances/workspace/monitoring/providers/parties');
});
test('switching session clears old parties and ignores the late previous owner response', async () => {
  let finish;
  http.get.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
  await render(); await render({ sessionScope: 'b'.repeat(64) });
  await act(async () => finish({ data: response() }));
  expect(host.textContent).not.toContain('باي بال');
});

test('the existing authenticated actor is checked without a second finance bootstrap', async () => {
  http.get.mockResolvedValueOnce({ data: response({ actor_id: 'owner-current' }) });
  await render({ actorId: 'owner-current', sessionScope: undefined, permissionVersion: undefined });
  expect(host.textContent).toContain('باي بال');
  expect(http.get).toHaveBeenCalledTimes(1);
  expect(http.get.mock.calls[0][0]).toBe('/operational-balances/workspace/monitoring/orders/parties');
});

test('an actor mismatch is rejected even if no prior session digest was supplied', async () => {
  http.get.mockResolvedValueOnce({ data: response({ actor_id: 'owner-old' }) });
  await render({ actorId: 'owner-current', sessionScope: undefined, permissionVersion: undefined });
  expect(host.textContent).not.toContain('باي بال');
  expect(host.querySelector('[role="alert"]')).not.toBeNull();
});
