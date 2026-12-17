import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import { MemoryRouter } from 'react-router-dom';
import { useOptionalAuth } from '../../context/AuthContext';
import ApprovedFinance from './ApprovedFinance';
import { simpleBalancesApi as finance } from './simpleBalancesApi';
import { operationalMonitoringApi as monitoring } from './operationalMonitoringApi';
import { balanceFreshnessManager as freshness } from './balanceFreshnessApi';
import http from '../../lib/api';
import { ProviderReviewEvidence } from './ApprovedMonitoringReviews';

jest.mock('react-router-dom', () => {
  global.TextEncoder = require('util').TextEncoder;
  return jest.requireActual('react-router');
});
jest.mock('../../context/AuthContext', () => ({ useOptionalAuth: jest.fn() }));
jest.mock('../../lib/api', () => ({ __esModule: true, default: { get: jest.fn() } }));
jest.mock('./simpleBalancesApi', () => ({
  simpleBalancesApi: {
    bootstrap: jest.fn(), home: jest.fn(), directory: jest.fn(),
    movements: jest.fn(), parties: jest.fn(), selection: jest.fn(), options: jest.fn(),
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
  finance.selection.mockReset();
  http.get.mockReset();
  useOptionalAuth.mockReturnValue({ user: { id: 'owner', role: 'owner' }, loading: false });
  finance.bootstrap.mockResolvedValue(owner);
  http.get.mockResolvedValue({ data: { items: [{ order_id: 'synthetic-order', order_number: 'TEST-17',
    groups: [{ kind: 'provider', id: 'tabby', name: 'منصة الاختبار', reasons: [{ code: 'provider_fee_unknown', message: 'عمولة تجريبية تحتاج مطابقة' }] }] }],
    total: 1, available: 1, page: 1, page_size: 8, total_pages: 1, unidentified: [] } });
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
  expect(nav.some(row => row.textContent === 'تحتاج مراجعة')).toBe(false);
  expect(http.get).not.toHaveBeenCalled();
  expect(finance.selection).not.toHaveBeenCalled();
  expect(finance.options).not.toHaveBeenCalled();
});

test.each(['', '&review=all', '&review=orders&kind=provider&id=tabby'])('non-owner cannot render monitoring data or invoke any monitor source (%s)', async suffix => {
  useOptionalAuth.mockReturnValue({ user: { id: 'staff', role: 'accountant' }, loading: false });
  finance.bootstrap.mockResolvedValue({
    ...owner, actor: { id: 'staff', name: 'المحاسب', is_owner: false },
    session_scope: 'scope-staff',
  });
  await open('/operational-balances?view=monitor' + suffix);
  expect(finance.bootstrap).toHaveBeenCalledTimes(1);
  expect(host.querySelector('[role="alert"]').textContent).toContain('متاحة للمالك');
  expect(host.querySelector('[data-testid="operational-monitor-page"]')).toBeNull();
  expect(host.textContent).not.toContain('إدارة المراقبة المحاسبية');
  expect(monitoring.overview).not.toHaveBeenCalled();
  expect(monitoring.section).not.toHaveBeenCalled();
  expect(finance.home).not.toHaveBeenCalled();
  expect(freshness.attach).not.toHaveBeenCalled();
  expect(http.get).not.toHaveBeenCalled();
  expect(finance.selection).not.toHaveBeenCalled();
});

const clickLink = async href => act(async () => {
  host.querySelector('a[href="' + href + '"]').click();
  await flush();
});

test('order review remains accessible inside Monitoring only after explicit queue navigation', async () => {
  finance.bootstrap.mockResolvedValue({ ...owner, operations: ['customer.refund_read', 'customer.collection'], capabilities: { review_orders: true } });
  await open();
  await clickLink('/operational-balances?view=monitor&review=all');
  expect(host.querySelector('h1').textContent).toBe('مراجعة الطلبات والتحصيلات');
  expect(host.querySelector('a[href="/operational-balances?view=refund"]')).not.toBeNull();
  expect(host.querySelector('a[href="/operational-balances?view=customer-collections"]')).not.toBeNull();
  expect(http.get).not.toHaveBeenCalled();
  await clickLink('/operational-balances?view=monitor&review=orders');
  expect(host.textContent).toContain('TEST-17');
  expect(host.textContent).toContain('عمولة تجريبية تحتاج مطابقة');
  expect(host.querySelector('nav.nav [aria-current="page"]').textContent).toBe('إدارة المراقبة');
  expect(http.get).toHaveBeenCalledTimes(1);
  expect(http.get).toHaveBeenCalledWith('/operational-balances/workspace/order-issues', expect.objectContaining({ params: { page: 1 } }));
  expect(finance.bootstrap).toHaveBeenCalledTimes(1);
  expect(finance.home).not.toHaveBeenCalled();
  expect(finance.directory).not.toHaveBeenCalled();
  expect(finance.movements).not.toHaveBeenCalled();
  expect(finance.selection).not.toHaveBeenCalled();
  expect(finance.options).not.toHaveBeenCalled();
  expect(freshness.attach).not.toHaveBeenCalled();
});

const provider = { kind: 'provider', id: 'tabby', name: 'منصة الاختبار', currency: 'SAR',
  session_scope: 'scope-owner', permission_version: 1,
  access: { balance: true, movements: 'all', report: true }, balance: { visible: true, amount: '40.00' },
  order_issues_count: 3, provider_position: { complete: false, known_net: '40.00', currency: 'SAR',
    uncomputed_principal: '120.00', uncomputed_principal_complete: false, uncomputed_orders: 2,
    customer_adjustments: { currency: 'SAR', refund_pending_count: 1, refund_pending_amount: '20.00', collection_pending_count: 2, collection_pending_amount: '7.00' } } };

test('old scoped owner review bookmarks retain filters and move amounts and reasons into Monitoring', async () => {
  finance.selection.mockResolvedValue(provider);
  await open('/operational-balances?view=issues&kind=provider&id=tabby&issue_page=2&issue_q=fee');
  expect(host.querySelector('nav.nav [aria-current="page"]').textContent).toBe('إدارة المراقبة');
  expect(host.querySelector('nav.nav a[href*="view=reviews"]')).toBeNull();
  expect(host.textContent).toContain('TEST-17');
  const evidence = host.querySelector('[aria-label="تفاصيل مطابقة منصة الاختبار"]');
  expect(evidence.textContent).toContain('120.00');
  expect(evidence.textContent).toContain('القيمة المعروفة فقط');
  expect(evidence.textContent).toContain('غير مشمولة في الصافي المحتسب');
  expect(evidence.querySelector('.issue-badge').textContent).toContain('3 طلبات');
  expect(evidence.querySelector('.adjustment-badge.refund').textContent).toContain('20.00');
  expect(evidence.querySelector('.adjustment-badge.collection').textContent).toContain('7.00');
  expect(finance.selection).toHaveBeenCalledTimes(1);
  expect(http.get).toHaveBeenCalledWith('/operational-balances/workspace/order-issues', expect.objectContaining({ params: { kind: 'provider', id: 'tabby', page: 2, q: 'fee' } }));
  expect(monitoring.overview).not.toHaveBeenCalled();
  expect(monitoring.section).not.toHaveBeenCalled();
  expect(finance.home).not.toHaveBeenCalled();
  expect(finance.directory).not.toHaveBeenCalled();
  expect(freshness.attach).not.toHaveBeenCalled();
});

test.each([
  { session_scope: 'another-owner' }, { permission_version: 2 }, { id: 'another-provider' },
])('a mismatched review resource cannot expose amounts or start an issue read (%j)', async change => {
  finance.selection.mockResolvedValue({ ...provider, ...change });
  await open('/operational-balances?view=monitor&review=orders&kind=provider&id=tabby');
  expect(host.querySelector('[role="alert"]')).not.toBeNull();
  expect(host.textContent).not.toMatch(/120.00|20.00|TEST-17|منصة الاختبار/);
  expect(http.get).not.toHaveBeenCalled();
  expect(freshness.attach).not.toHaveBeenCalled();
});

test('review presentation honors amount visibility and full movement access', async () => {
  await act(async () => root.render(<ProviderReviewEvidence resource={{ ...provider, access: { ...provider.access, balance: false } }}/>));
  expect(host.textContent).not.toMatch(/120.00|20.00|7.00/);
  expect(host.querySelector('.issue-badge')).not.toBeNull();
  await act(async () => root.render(<ProviderReviewEvidence resource={{ ...provider, balance: { visible: false } }}/>));
  expect(host.querySelector('.adjustment-badge')).toBeNull();
  await act(async () => root.render(<ProviderReviewEvidence resource={{ ...provider, access: { ...provider.access, movements: 'own' } }}/>));
  expect(host.textContent).toBe('');
});

test('staff keep authorized review routes without receiving owner Monitoring', async () => {
  useOptionalAuth.mockReturnValue({ user: { id: 'staff', role: 'accountant' }, loading: false });
  finance.bootstrap.mockResolvedValue({ ...owner, actor: { id: 'staff', name: 'المحاسب', is_owner: false },
    operations: ['courier.review'], capabilities: { review_orders: true, review_collections: true } });
  await open('/operational-balances?view=reviews');
  expect(host.querySelector('a[href="/operational-balances?view=issues"]')).not.toBeNull();
  expect(host.querySelector('a[href="/operational-balances?view=collections"]')).not.toBeNull();
  expect(host.querySelector('nav.nav a[href*="view=monitor"]')).toBeNull();
  expect(host.querySelector('nav.nav [aria-current="page"]').textContent).toBe('تحتاج مراجعة');
  expect(monitoring.overview).not.toHaveBeenCalled();
  expect(http.get).not.toHaveBeenCalled();
  expect(finance.home).not.toHaveBeenCalled();
});
