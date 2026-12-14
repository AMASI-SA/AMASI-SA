import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import SettlementReceiptPreview from './SettlementReceiptPreview';
import { operationalMonitoringApi as api } from './operationalMonitoringApi';

jest.mock('./operationalMonitoringApi', () => ({
  operationalMonitoringApi: { receiptPreview: jest.fn() },
}));

global.IS_REACT_ACT_ENVIRONMENT = true;
const flush = async () => { for (let i = 0; i < 12; i++) await Promise.resolve(); };
const DIGEST = 'a'.repeat(64);
let host;
let root;

const finding = (id, amount = '9500.00') => ({
  source_id: 'provider-bank-receipt:' + id, reference: id,
  amount, currency: 'SAR', status: 'needs_review',
  reason_code: 'receipt_duplicate', reason_label: 'احتمال تكرار سند قبض',
});
const response = (offset = 0, more = false, changes = {}) => ({
  enabled: true, status: 'page_inspected', category: 'settlements',
  coverage: 'partial', count: null, source_reads_performed: true,
  financial_posting_performed: false, source_full_inventory_verified: false,
  eligible_for_independent_category_publication: false,
  manifest_digest: DIGEST, page_offset: offset,
  inspected_receipts: more ? 25 : 1, observed_count: 1,
  findings: [finding('R-' + offset)],
  has_more: more, next_offset: more ? offset + 25 : null,
  ...changes,
});

beforeEach(() => {
  jest.clearAllMocks();
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(async () => {
  if (root) await act(async () => { root.unmount(); });
  host.remove();
});

const open = () => act(async () => {
  root.render(<SettlementReceiptPreview />);
  await flush();
});

const start = () => act(async () => {
  host.querySelector('[data-testid="monitor-receipt-preview-start"]').click();
  await flush();
});

const buttons = () => [...host.querySelectorAll('.monitor-pagination button')];

test('mount and saved category display do not read any bank or voucher source', async () => {
  await open();
  expect(api.receiptPreview).not.toHaveBeenCalled();
  expect(host.textContent).toContain('لن تبدأ قراءة سندات القبض');
  expect(host.textContent).not.toContain('لا توجد استثناءات مرصودة في هذه الصفحة');
});

test('explicit owner action reads one safe partial page and navigates by manifest', async () => {
  api.receiptPreview
    .mockResolvedValueOnce(response(0, true))
    .mockResolvedValueOnce(response(25, false))
    .mockResolvedValueOnce(response(0, true));
  await open();
  await start();
  expect(api.receiptPreview).toHaveBeenCalledTimes(1);
  expect(api.receiptPreview).toHaveBeenCalledWith(0, null, expect.anything());
  expect(host.textContent).toContain('R-0');
  expect(host.textContent).toContain('فحص جزئي فقط');
  expect(host.textContent).toContain('الصفحة 1');
  expect(host.textContent).not.toContain('جميع السندات مطابقة');
  expect(buttons()[0].disabled).toBe(true);
  await act(async () => { buttons()[1].click(); await flush(); });
  expect(api.receiptPreview).toHaveBeenNthCalledWith(2, 25, DIGEST, expect.anything());
  expect(host.textContent).toContain('R-25');
  expect(host.textContent).toContain('الصفحة 2');
  expect(buttons()[1].disabled).toBe(true);
  await act(async () => { buttons()[0].click(); await flush(); });
  expect(api.receiptPreview).toHaveBeenNthCalledWith(3, 0, DIGEST, expect.anything());
  expect(host.textContent).toContain('R-0');
});

test('restarting the preview drops the prior manifest and starts again at offset zero', async () => {
  api.receiptPreview.mockResolvedValue(response(0, false));
  await open();
  await start();
  await start();
  expect(api.receiptPreview).toHaveBeenCalledTimes(2);
  expect(api.receiptPreview).toHaveBeenNthCalledWith(2, 0, null, expect.anything());
});

test.each([
  ['financial writer claimed', { financial_posting_performed: true }],
  ['complete source wrongly claimed', { source_full_inventory_verified: true }],
  ['publication wrongly authorized', { eligible_for_independent_category_publication: true }],
  ['source reads not proven', { source_reads_performed: false }],
  ['wrong page', { page_offset: 25 }],
  ['missing manifest', { manifest_digest: null }],
  ['misreported finding count', { observed_count: 0 }],
  ['receipt count above page bound', { inspected_receipts: 26 }],
  ['invalid continuation', { next_offset: 1 }],
  ['invalid has more flag', { has_more: false, next_offset: 25 }],
  ['fake complete coverage', { coverage: 'complete' }],
])('invalid %s cannot appear as a verified receipt preview', async (_name, change) => {
  api.receiptPreview.mockResolvedValueOnce(response(0, true, change));
  await open();
  await start();
  expect(host.textContent).toContain('مصدر السندات غير مكتمل');
  expect(host.textContent).not.toContain('R-0');
  expect(host.querySelector('.monitor-table')).toBeNull();
});

test('disabled source and HTTP denial never show healthy zero', async () => {
  api.receiptPreview.mockResolvedValueOnce({
    enabled: false, status: 'source_unavailable', coverage: 'unavailable',
    count: null, observed_count: null, findings: [],
  });
  await open();
  await start();
  expect(host.textContent).toContain('معاينة سندات القبض غير مفعّلة');
  expect(host.querySelector('.monitor-table')).toBeNull();
  expect(host.textContent).not.toContain('لا توجد استثناءات مرصودة');
});

test('403 is an explicit owner-only denial and does not display bank data', async () => {
  api.receiptPreview.mockRejectedValueOnce({ response: { status: 403 } });
  await open();
  await start();
  expect(host.textContent).toContain('مخصصة للمالك المخوّل فقط');
  expect(host.querySelector('.monitor-table')).toBeNull();
});

test('unmounting an in-flight owner preview cancels its source GET', async () => {
  api.receiptPreview.mockImplementation(() => new Promise(() => {}));
  await open();
  await start();
  const signal = api.receiptPreview.mock.calls[0][2];
  expect(signal.aborted).toBe(false);
  await act(async () => { root.unmount(); });
  root = null;
  expect(signal.aborted).toBe(true);
});
