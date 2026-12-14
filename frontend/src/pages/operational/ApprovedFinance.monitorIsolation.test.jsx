import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import { MemoryRouter } from 'react-router-dom';
import { useOptionalAuth } from '../../context/AuthContext';
import ApprovedFinance from './ApprovedFinance';
import { simpleBalancesApi as finance } from './simpleBalancesApi';
import { operationalMonitoringApi as monitoring } from './operationalMonitoringApi';
import { balanceFreshnessManager as freshness } from './balanceFreshnessApi';

jest.mock('react-router-dom', () => {
  global.TextEncoder = require('util').TextEncoder;
  return jest.requireActual('react-router');
});
jest.mock('../../context/AuthContext', () => ({ useOptionalAuth: jest.fn() }));
jest.mock('./simpleBalancesApi', () => ({
  simpleBalancesApi: {
    bootstrap: jest.fn(), home: jest.fn(), directory: jest.fn(),
    movements: jest.fn(), parties: jest.fn(), selection: jest.fn(),
  },
  simpleBalanceError: () => 'تعذر تحميل الأرصدة',
}));
jest.mock('./operationalMonitoringApi', () => ({
  operationalMonitoringApi: { overview: jest.fn(), section: jest.fn(), nativeSallaGaps: jest.fn() },
}));
jest.mock('./balanceFreshnessApi', () => ({
  balanceFreshnessManager: { attach: jest.fn() },
}));

global.IS_REACT_ACT_ENVIRONMENT = true;
const flush = async () => { for (let n = 0; n < 30; n += 1) await Promise.resolve(); };
const owner = { actor: { id: 'owner', name: 'مالك المتجر', is_owner: true },
  session_scope: 'scope-owner', permission_version: 1, status: 'active',
  operations: [], capabilities: { create_entries: false }, resources: [],
};
let root, host;
beforeEach(() => {
  jest.clearAllMocks();
  useOptionalAuth.mockReturnValue({ user: { id: 'owner', role: 'owner' }, loading: false });
  finance.bootstrap.mockResolvedValue(owner);
  monitoring.overview.mockResolvedValue({ categories: [], read_only: true });
  monitoring.nativeSallaGaps.mockResolvedValue({
    category: 'orders', coverage: 'not_connected', count: null,
    observed_count: null, items: [],
  });
  monitoring.section.mockResolvedValue({ category: 'orders', coverage: 'not_connected',
    count: null, items: [], next_offset: null });
  window.scrollTo = jest.fn();
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
});
afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
});
async function open(url = '/operational-balances?view=monitor') {
  await act(async () => {
    root.render(<MemoryRouter initialEntries={[url]}><ApprovedFinance/></MemoryRouter>);
    await flush();
  });
  // Lazy import of the monitor page resolves asynchronously in Jest.
  await act(async () => { await flush(); });
}

test('owner monitor opens only compact authenticated bootstrap and saved monitor header', async () => {
  await open();
  expect(finance.bootstrap).toHaveBeenCalledTimes(1);
  expect(finance.home).not.toHaveBeenCalled();
  expect(finance.directory).not.toHaveBeenCalled();
  expect(finance.movements).not.toHaveBeenCalled();
  expect(freshness.attach).not.toHaveBeenCalled();
  expect(monitoring.overview).toHaveBeenCalledTimes(1);
  expect(monitoring.section).not.toHaveBeenCalled();
  expect(host.querySelector('[data-testid="operational-monitor-page"]')).not.toBeNull();
  const nav = [...host.querySelectorAll('nav[aria-label="صفحات الأرصدة"] a')];
  const link = nav.find(row => row.textContent === 'إدارة المراقبة');
  expect(link).toBeDefined();
  expect(link.getAttribute('href')).toBe('/operational-balances?view=monitor');
  expect(link.getAttribute('aria-current')).toBe('page');
});

test('non-owner cannot render monitoring data or invoke any monitor source', async () => {
  useOptionalAuth.mockReturnValue({ user: { id: 'staff', role: 'accountant' }, loading: false });
  finance.bootstrap.mockResolvedValue({
    ...owner, actor: { id: 'staff', name: 'المحاسب', is_owner: false },
    session_scope: 'scope-staff',
  });
  await open();
  expect(finance.bootstrap).toHaveBeenCalledTimes(1);
  expect(host.querySelector('[role="alert"]').textContent).toContain('متاحة للمالك');
  expect(host.querySelector('[data-testid="operational-monitor-page"]')).toBeNull();
  expect(host.textContent).not.toContain('إدارة المراقبة المحاسبية');
  expect(monitoring.overview).not.toHaveBeenCalled();
  expect(monitoring.section).not.toHaveBeenCalled();
  expect(finance.home).not.toHaveBeenCalled();
  expect(freshness.attach).not.toHaveBeenCalled();
});
