import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import { MemoryRouter } from 'react-router-dom';
import ApprovedMonitoringCenter, { MONITOR_SECTIONS } from './ApprovedMonitoringCenter';
import { operationalMonitoringApi as api } from './operationalMonitoringApi';

jest.mock('react-router-dom', () => {
  global.TextEncoder = require('util').TextEncoder;
  return jest.requireActual('react-router');
});
jest.mock('./operationalMonitoringApi', () => ({
  operationalMonitoringApi: { overview: jest.fn(), section: jest.fn() },
}));

global.IS_REACT_ACT_ENVIRONMENT = true;
const flush = async () => { for (let i = 0; i < 12; i++) await Promise.resolve(); };
let host, root;
beforeEach(() => {
  jest.clearAllMocks();
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
  api.overview.mockResolvedValue({ categories: [] });
  api.section.mockResolvedValue({
    category: 'pos_receipts', coverage: 'not_connected', count: null,
    scanned_at: null, items: [], next_offset: null,
  });
});
afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
});
const open = () => act(async () => {
  root.render(<MemoryRouter initialEntries={['/operational-balances?view=monitor']}>
    <ApprovedMonitoringCenter />
  </MemoryRouter>);
  await flush();
});

test('the monitor shows distinct business categories but no fabricated zero', async () => {
  await open();
  expect(api.overview).toHaveBeenCalledTimes(1);
  expect(api.section).not.toHaveBeenCalled();
  expect(host.querySelectorAll('[data-testid^="monitor-category-"]')).toHaveLength(MONITOR_SECTIONS.length);
  expect(host.textContent).toContain('الطلبات');
  expect(host.textContent).toContain('إيصالات الشبكة');
  expect(host.textContent).toContain('«—»');
  expect(host.textContent).not.toContain('لا توجد قيود مفقودة');
});

test('opens selected category lazily and clearly distinguishes pending approval', async () => {
  api.section.mockResolvedValueOnce({
    category: 'pos_receipts', coverage: 'complete', count: 1,
    generation: 'a'.repeat(64), scanned_at: '2026-12-13T01:00:00Z',
    items: [{ reference: 'POS-123', source_id: '123', status: 'awaiting_approval',
      reason_label: 'لم يعتمد الموصل الإيصال', source_type: 'إيصال شبكة' }],
    next_offset: null,
  });
  await open();
  const target = host.querySelector('[data-testid="monitor-category-pos_receipts"]');
  await act(async () => { target.click(); await flush(); });
  expect(api.section).toHaveBeenCalledWith('pos_receipts', 0, expect.anything());
  expect(host.textContent).toContain('POS-123');
  expect(host.textContent).toContain('بانتظار الاعتماد');
  expect(host.textContent).not.toContain('فشل الترحيل');
});

test('unavailable source is unknown, not a zero count or successful reconciliation', async () => {
  await open();
  await act(async () => {
    host.querySelector('[data-testid="monitor-category-shipping"]').click();
    await flush();
  });
  expect(host.textContent).toContain('لم تجهز بيانات هذا المصدر للمراقبة بعد');
  expect(host.textContent).not.toContain('لم تُكتشف قيود معلقة ضمن نطاق الفحص');
});
