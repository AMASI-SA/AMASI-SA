import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import { MemoryRouter } from 'react-router-dom';
import ApprovedMonitoringCenter, { MONITOR_SECTIONS } from './ApprovedMonitoringCenter';
import { operationalMonitoringApi as api } from './operationalMonitoringApi';
import http from '../../lib/api';

jest.mock('../../lib/api', () => ({ __esModule: true, default: { get: jest.fn() } }));

jest.mock('react-router-dom', () => {
  global.TextEncoder = require('util').TextEncoder;
  return jest.requireActual('react-router');
});
jest.mock('./operationalMonitoringApi', () => ({
  operationalMonitoringApi: {
    overview: jest.fn(), section: jest.fn(), nativeSallaGaps: jest.fn(),
    receiptPreview: jest.fn(), partyGroups: jest.fn(),
  },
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
  api.partyGroups.mockImplementation(async category => ({ category, session_scope: 'a'.repeat(64),
    coverage: 'not_connected', parties: [], documents: [], document_count: null, note_count: null,
    unattributed_note_count: null, source_reads_performed: false, financial_posting_performed: false }));
  Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
  Object.defineProperty(navigator, 'onLine', { configurable: true, value: true });
  http.get.mockImplementation(async url => ({ data: { category: url.split('/').at(-2),
    session_scope: 'a'.repeat(64), permission_version: 1,
    available: 0, parties: [], as_of: '2026-12-19T00:00:00Z' } }));
  api.nativeSallaGaps.mockResolvedValue({
    category: 'orders', origin: 'original_salla_source',
    coverage: 'not_connected', count: null, items: [], observed_count: null,
    source_full_inventory_verified: false, financial_effects_checked: false,
  });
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
    <ApprovedMonitoringCenter sessionScope={'a'.repeat(64)} permissionVersion={1}/>
  </MemoryRouter>);
  await flush();
});

const savedPage = (reference, extra = {}) => ({
  category: 'pos_receipts', coverage: 'complete', count: 26,
  generation: 'a'.repeat(64), scanned_at: '2026-12-15T12:00:00Z',
  items: [{ source_id: reference, reference, amount: '10.00', status: 'needs_review' }],
  next_offset: 25, ...extra,
});
const clickText = async text => act(async () => {
  [...host.querySelectorAll('button')].find(button => button.textContent === text).click();
  await flush();
});
const selectSaved = async category => {
  await act(async () => { host.querySelector('[data-testid="monitor-category-' + category + '"]').click(); await flush(); });
  await act(async () => { host.querySelector('[data-testid="monitor-tab-saved"]').click(); await flush(); });
};

test('next and previous pages retain the saved generation, while retry starts fresh', async () => {
  api.section.mockResolvedValueOnce(savedPage('FIRST-PAGE'))
    .mockResolvedValueOnce(savedPage('SECOND-PAGE', { next_offset: null }))
    .mockResolvedValueOnce(savedPage('FIRST-PAGE'))
    .mockResolvedValueOnce(savedPage('NEW-SCAN', { generation: 'b'.repeat(64) }));
  await open();
  await selectSaved('pos_receipts');
  await clickText('التالي');
  expect(api.section).toHaveBeenLastCalledWith('pos_receipts', 25, expect.anything(), 'a'.repeat(64));
  expect(host.textContent).toContain('SECOND-PAGE');
  expect(host.textContent).not.toContain('FIRST-PAGE');
  await clickText('السابق');
  expect(api.section).toHaveBeenLastCalledWith('pos_receipts', 0, expect.anything(), 'a'.repeat(64));
  await clickText('إعادة قراءة النتائج المحفوظة');
  expect(api.section).toHaveBeenLastCalledWith('pos_receipts', 0, expect.anything());
  expect(host.textContent).toContain('NEW-SCAN');
});

test('changed generation clears old rows and retry opens the latest first page', async () => {
  api.section.mockResolvedValueOnce(savedPage('OLD-SCAN'))
    .mockResolvedValueOnce({ category: 'pos_receipts', coverage: 'generation_changed',
      count: null, generation: null, items: [], next_offset: null })
    .mockResolvedValueOnce(savedPage('LATEST-SCAN', { generation: 'c'.repeat(64) }));
  await open();
  await selectSaved('pos_receipts');
  await clickText('التالي');
  expect(host.textContent).not.toContain('OLD-SCAN');
  expect(host.textContent).not.toContain('لم تُكتشف قيود معلقة ضمن نطاق الفحص');
  expect(host.textContent).toContain('للبدء من الصفحة الأولى');
  await clickText('إعادة قراءة النتائج المحفوظة');
  expect(api.section).toHaveBeenLastCalledWith('pos_receipts', 0, expect.anything());
  expect(host.textContent).toContain('LATEST-SCAN');
});

test('switching category clears a pinned page and ignores a late response', async () => {
  let resolveOld;
  api.section.mockResolvedValueOnce(savedPage('OWNED-FIRST'))
    .mockImplementationOnce(() => new Promise(resolve => { resolveOld = resolve; }))
    .mockResolvedValueOnce(savedPage('SUPPLIER-ONLY', { category: 'suppliers' }));
  await open();
  await selectSaved('pos_receipts');
  await clickText('التالي');
  expect(host.textContent).not.toContain('OWNED-FIRST');
  const oldSignal = api.section.mock.calls[1][2];
  await selectSaved('suppliers');
  expect(oldSignal.aborted).toBe(true);
  expect(api.section).toHaveBeenCalledTimes(3);
  expect(api.section).toHaveBeenLastCalledWith('suppliers', 0, expect.anything());
  await act(async () => { resolveOld(savedPage('STALE-RESPONSE')); await flush(); });
  expect(host.textContent).toContain('SUPPLIER-ONLY');
  expect(host.textContent).not.toContain('STALE-RESPONSE');
});

test.each([null, 'invalid-generation'])('unbound saved result cannot paginate (%s)', async generation => {
  api.section.mockResolvedValueOnce(savedPage('UNBOUND', { generation }));
  await open();
  await selectSaved('pos_receipts');
  const next = [...host.querySelectorAll('button')].find(button => button.textContent === 'التالي');
  expect(next.disabled).toBe(true);
  expect(api.section).toHaveBeenCalledTimes(1);
});

test('HTTP continuation sends the generation and first-page refresh omits it', async () => {
  const actual = jest.requireActual('./operationalMonitoringApi').operationalMonitoringApi;
  const controller = new AbortController();
  http.get.mockResolvedValue({ data: { coverage: 'generation_changed' } });
  await expect(actual.section('orders', 25, controller.signal, 'a'.repeat(64)))
    .resolves.toEqual({ coverage: 'generation_changed' });
  expect(http.get).toHaveBeenLastCalledWith('/operational-balances/workspace/monitoring/orders', {
    params: { offset: 25, limit: 25, generation: 'a'.repeat(64) }, signal: controller.signal, timeout: 15000,
  });
  await actual.section('orders', 0, controller.signal);
  expect(http.get).toHaveBeenLastCalledWith('/operational-balances/workspace/monitoring/orders', {
    params: { offset: 0, limit: 25 }, signal: controller.signal, timeout: 15000,
  });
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
  await selectSaved('pos_receipts');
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
  await act(async () => {
    host.querySelector('[data-testid="monitor-tab-saved"]').click();
    await flush();
  });
  expect(host.textContent).toContain('لا توجد نتيجة فحص محفوظة متاحة لهذا القسم');
  expect(host.textContent).toContain('لا يوجد فحص محفوظ');
  expect(host.textContent).not.toMatch(/لم يُربط المصدر|لم يُفحص بعد|المصدر غير مربوط/);
  expect(host.textContent).not.toContain('لم تُكتشف قيود معلقة ضمن نطاق الفحص');
});


test('all 25 monitor paths include dedicated partial refunds and missing payout account', async () => {
  await open();
  expect(MONITOR_SECTIONS).toHaveLength(25);
  expect(host.querySelectorAll('[data-testid^="monitor-category-"]')).toHaveLength(25);
  expect(host.querySelector('[data-testid="monitor-category-returns"]')).not.toBeNull();
  expect(host.querySelector('[data-testid="monitor-category-refund_sources"]')).not.toBeNull();
  expect(host.textContent).toContain('استرجاعات دون حساب صرف');
  expect(host.textContent).toContain('إيصالات الموصلين غير المعتمدة');
  expect(api.section).not.toHaveBeenCalled();
});

test('partial refund missing payout account is explicit and the existing refund route is linked', async () => {
  api.section.mockResolvedValueOnce({
    category: 'refund_sources', coverage: 'partial', count: null,
    generation: 'b'.repeat(64), scanned_at: '2026-12-13T01:00:00Z',
    items: [{ source_id: 'salla:123', reference: '123', case_id: 'r-1',
      refund_reference: 'REF80', refund_scope: 'partial', amount: '80.00',
      currency: 'SAR', status: 'awaiting_account_source',
      reason_label: 'لم يحدد المحاسب الحساب الذي صرف منه الاسترجاع' }], next_offset: null,
  });
  await open();
  await act(async () => {
    host.querySelector('[data-testid="monitor-category-refund_sources"]').click();
    await flush();
  });
  await act(async () => { host.querySelector('[data-testid="monitor-tab-saved"]').click(); await flush(); });
  expect(api.section).toHaveBeenCalledWith('refund_sources', 0, expect.anything());
  expect(host.textContent).toContain('جزئي');
  expect(host.textContent).toContain('80.00');
  expect(host.textContent).toContain('لم يُحدد بعد');
  expect(host.textContent).toContain('حدد حساب الصرف');
  expect(host.querySelector('a[href="/operational-balances?view=refund"]')).not.toBeNull();
  expect(host.textContent).not.toContain('لا توجد قيود مفقودة');
});

test('overview raw incident counts never substitute for distinct document verification', async () => {
  api.overview.mockResolvedValueOnce({ categories: [
    { category: 'refund_sources', coverage: 'partial', count: null,
      observed_count: 3, scanned_at: '2026-12-13T01:00:00Z' },
    { category: 'driver_receipts', coverage: 'partial', count: null,
      observed_count: 0, scanned_at: '2026-12-13T01:00:00Z' },
  ] });
  await open();
  const refund = host.querySelector('[data-testid="monitor-category-refund_sources"]');
  const driver = host.querySelector('[data-testid="monitor-category-driver_receipts"]');
  expect(refund.textContent).not.toContain('مرصود جزئيًا');
  expect(refund.querySelector('.monitor-category-count').getAttribute('aria-label'))
    .toContain('غير معروف');
  expect(refund.querySelector('.monitor-category-count b').textContent).toBe('—');
  expect(driver.textContent).not.toContain('مرصود جزئيًا');
  expect(driver.querySelector('.monitor-category-count').getAttribute('aria-label'))
    .toContain('غير معروف');
  expect(driver.querySelector('.monitor-category-count b').textContent).toBe('—');
  expect(api.section).not.toHaveBeenCalled();
});


test('orders shows the original Salla never-imported source separately from payment inbox and not as posted money', async () => {
  api.nativeSallaGaps.mockResolvedValueOnce({
    category: 'orders', origin: 'original_salla_source', coverage: 'partial',
    count: null, observed_count: 1, as_of: '2026-12-13T13:00:00Z',
    items: [{
      source_id: 'salla-source:123', reference: '451',
      status: 'needs_review', reason_code: 'salla_order_absent_from_mezan_source',
      reason_label: 'الطلب موجود في سلة ولم يصل إلى ميزان',
    }],
    more_items: false, more_audits: false,
    source_full_inventory_verified: false, financial_effects_checked: false,
  });
  await open();
  expect(api.nativeSallaGaps).not.toHaveBeenCalled();
  await act(async () => {
    host.querySelector('[data-testid="monitor-category-orders"]').click();
    await flush();
  });
  expect(api.section).not.toHaveBeenCalled();
  expect(host.querySelector('[data-testid="monitor-order-parties"]')).not.toBeNull();
  expect(api.nativeSallaGaps).not.toHaveBeenCalled();
  expect(host.querySelector('[data-testid="monitor-original-salla-source-gaps"]')).toBeNull();
  await act(async () => {
    host.querySelector('[data-testid="monitor-tab-source"]').click();
    await flush();
  });
  expect(api.nativeSallaGaps).toHaveBeenCalledTimes(1);
  expect(host.querySelector('[data-testid="monitor-results"]')).toBeNull();
  const native = host.querySelector('[data-testid="monitor-original-salla-source-gaps"]');
  expect(native).not.toBeNull();
  expect(native.textContent).toContain('طلبات سلة التي لم تصل إلى ميزان');
  expect(native.textContent).toContain('451');
  expect(native.textContent).toContain('الطلب موجود في سلة ولم يصل إلى ميزان');
  expect(native.textContent).toContain('الإجمالي غير معروف');
  expect(native.textContent).toContain('ليس دليلًا كافيًا أنه مدفوع');
  expect(native.textContent).not.toContain('مكتمل 100%');
  expect(native.textContent).not.toContain('تم تسجيل القيد');
});

test('other finance monitor categories do not read native Salla source audits', async () => {
  await open();
  await act(async () => {
    host.querySelector('[data-testid="monitor-category-suppliers"]').click();
    await flush();
  });
  expect(api.section).not.toHaveBeenCalled();
  expect(api.partyGroups).toHaveBeenCalledWith('suppliers', undefined, 0, undefined, expect.anything());
  expect(api.nativeSallaGaps).not.toHaveBeenCalled();
});

test('invalid or missing original Salla scan never produces a fake zero source count', async () => {
  api.nativeSallaGaps.mockResolvedValueOnce({
    category: 'orders', origin: 'original_salla_source',
    coverage: 'invalid_projection', count: null, observed_count: null,
    items: [], source_full_inventory_verified: false,
  });
  await open();
  await act(async () => {
    host.querySelector('[data-testid="monitor-category-orders"]').click();
    await flush();
  });
  await act(async () => {
    host.querySelector('[data-testid="monitor-tab-source"]').click();
    await flush();
  });
  const native = host.querySelector('[data-testid="monitor-original-salla-source-gaps"]');
  expect(native.textContent).toContain('نتيجة مصدر سلة المحفوظة غير صالحة');
  expect(native.textContent).not.toContain('لا توجد قيود مفقودة');
});


test('settlements preview is mounted only in settlements and never reads until owner clicks', async () => {
  api.receiptPreview.mockResolvedValueOnce({
    enabled: false, status: 'source_unavailable', coverage: 'unavailable',
    count: null, observed_count: null, findings: [],
  });
  await open();
  expect(host.querySelector('[data-testid="monitor-receipt-preview"]')).toBeNull();
  expect(api.receiptPreview).not.toHaveBeenCalled();
  await act(async () => {
    host.querySelector('[data-testid="monitor-category-settlements"]').click();
    await flush();
  });
  expect(api.section).not.toHaveBeenCalled();
  expect(api.partyGroups).toHaveBeenCalledWith('settlements', undefined, 0, undefined, expect.anything());
  expect(api.receiptPreview).not.toHaveBeenCalled();
  expect(host.querySelector('[data-testid="monitor-receipt-preview"]')).toBeNull();
  expect(host.querySelector('[data-testid="monitor-saved-parties"]')).not.toBeNull();
  await act(async () => {
    host.querySelector('[data-testid="monitor-tab-source"]').click();
    await flush();
  });
  expect(host.querySelector('[data-testid="monitor-results"]')).toBeNull();
  expect(host.querySelector('[data-testid="monitor-receipt-preview"]')).not.toBeNull();
  expect(host.textContent).toContain('لن تبدأ قراءة سندات القبض');
  await act(async () => {
    host.querySelector('[data-testid="monitor-receipt-preview-start"]').click();
    await flush();
  });
  expect(api.receiptPreview).toHaveBeenCalledTimes(1);
  expect(api.receiptPreview).toHaveBeenCalledWith(0, null, expect.anything());
  expect(host.textContent).toContain('معاينة سندات القبض غير مفعّلة');
});

test('categories are in one scrollable desktop sidebar, never a 25-card results page', async () => {
  await open();
  const sidebar = host.querySelector('[data-testid="monitor-sections"]');
  expect(sidebar).not.toBeNull();
  expect(sidebar.querySelectorAll('[data-testid^="monitor-category-"]')).toHaveLength(25);
  expect(host.querySelector('[data-testid="monitor-empty-category"]')).not.toBeNull();
  expect(host.querySelector('[data-testid="monitor-results"]')).toBeNull();
  expect(host.querySelectorAll('.monitor-workspace .monitor-nav-group')).toHaveLength(6);
  expect(host.querySelectorAll('.monitor-groups')).toHaveLength(0);
  expect(api.section).not.toHaveBeenCalled();
});

test('mobile top selector contains every category and offers one section at a time', async () => {
  await open();
  const picker = host.querySelector('[data-testid="monitor-mobile-select"]');
  expect(picker).not.toBeNull();
  expect(picker.querySelectorAll('optgroup')).toHaveLength(6);
  expect(picker.querySelectorAll('option')).toHaveLength(26); // 25 + prompt
  expect(picker.value).toBe('');
  await act(async () => {
    host.querySelector('[data-testid="monitor-category-drivers"]').click();
    await flush();
  });
  expect(picker.value).toBe('drivers');
  expect(host.querySelector('[data-testid="monitor-empty-category"]')).toBeNull();
  expect(host.querySelector('[data-testid="monitor-order-parties"]')).not.toBeNull();
  expect(api.section).not.toHaveBeenCalled();
  expect(http.get).toHaveBeenCalledWith('/operational-balances/workspace/monitoring/drivers/parties',
    expect.objectContaining({ signal: expect.any(AbortSignal) }));
});

test('native party verification replaces raw source-row counts and source incidents remain separately accessible', async () => {
  api.overview.mockResolvedValue({ categories: [{ category: 'orders', coverage: 'partial', observed_count: 10730 }] });
  http.get.mockResolvedValue({ data: { category: 'orders', session_scope: 'a'.repeat(64), permission_version: 1, available: 79,
    parties: [{ kind: 'provider', id: 'salla', name: 'سلة', identified_count: 78, unidentified_count: 0 },
      { kind: 'provider', id: 'paypal', name: 'باي بال', identified_count: 1, unidentified_count: 0 }] } });
  api.section.mockResolvedValue(savedPage('SOURCE-CASE', { category: 'orders' }));
  await open();
  const orders = host.querySelector('[data-testid="monitor-category-orders"]');
  expect(orders.textContent).not.toContain((10730).toLocaleString('ar-SA'));
  await act(async () => { orders.click(); await flush(); });
  expect(host.querySelector('[data-testid="monitor-party-provider-salla"]').textContent).toContain((78).toLocaleString('ar-SA'));
  expect(host.querySelector('[data-testid="monitor-party-provider-paypal"]').textContent).toContain((1).toLocaleString('ar-SA'));
  expect(orders.textContent).toContain((79).toLocaleString('ar-SA'));
  expect(api.section).not.toHaveBeenCalled();
  await act(async () => { host.querySelector('[data-testid="monitor-tab-saved"]').click(); await flush(); });
  expect(host.textContent).toContain('SOURCE-CASE');
  expect(host.querySelector('[data-testid="monitor-order-parties"]')).toBeNull();
  expect(api.section).toHaveBeenCalledWith('orders', 0, expect.anything());
});

test('settlements and orders never stack saved results with source previews', async () => {
  await open();
  await act(async () => {
    host.querySelector('[data-testid="monitor-category-settlements"]').click();
    await flush();
  });
  expect(host.querySelector('[data-testid="monitor-saved-parties"]')).not.toBeNull();
  expect(host.querySelector('[data-testid="monitor-receipt-preview"]')).toBeNull();
  await act(async () => {
    host.querySelector('[data-testid="monitor-tab-source"]').click();
    await flush();
  });
  expect(host.querySelector('[data-testid="monitor-results"]')).toBeNull();
  expect(host.querySelector('[data-testid="monitor-receipt-preview"]')).not.toBeNull();
  expect(api.receiptPreview).not.toHaveBeenCalled();
  await act(async () => {
    host.querySelector('[data-testid="monitor-tab-saved"]').click();
    await flush();
  });
  expect(host.querySelector('[data-testid="monitor-results"]')).not.toBeNull();
  expect(host.querySelector('[data-testid="monitor-receipt-preview"]')).toBeNull();
});

test('fee comparison reads only on demand and shows the signed difference separately', async () => {
  await act(async () => {
    root.render(<MemoryRouter initialEntries={['/operational-balances?view=monitor&section=gateway_fees&from=2026-11-21&to=2026-11-22']}>
      <ApprovedMonitoringCenter/>
    </MemoryRouter>);
    await flush();
  });
  expect(http.get).not.toHaveBeenCalled();
  http.get.mockResolvedValueOnce({status: 200, data: {
    range: {from_date: '2026-11-21', to_date: '2026-11-22'},
    payment_fee_authority: {complete: true, observation_count: 1, observations: [{
      order_number: 'order-example', method: 'mada', reason: 'paid_difference', paid_sar: 99.94,
      order_sar: 100, difference_sar: -0.06, estimated_fee_sar: 1.23, actual_fee_sar: null,
    }]},
  }});
  await act(async () => {
    host.querySelector('[data-testid="fee-comparison"] form').dispatchEvent(new Event('submit', {bubbles:true,cancelable:true}));
    await flush();
  });
  expect(http.get).toHaveBeenCalledWith('/dashboard-v2/cards/executive?from_date=2026-11-21&to_date=2026-11-22',
    expect.objectContaining({params: {demand: true}}));
  const line = host.querySelector('[data-testid="fee-comparison"] tbody tr');
  expect(line.textContent).toContain('order-example');
  expect(line.textContent).toContain('-0.06');
  expect(line.lastElementChild.previousElementSibling.textContent).toBe('—');
});

test('old summaries display review reasons and never assume a zero amount', async () => {
  await act(async () => {
    root.render(<MemoryRouter initialEntries={['/operational-balances?view=monitor&section=gateway_fees&from=2026-11-22']}>
      <ApprovedMonitoringCenter/>
    </MemoryRouter>);
    await flush();
  });
  http.get.mockResolvedValueOnce({status: 200, data: {
    range: {from_date: '2026-11-22', to_date: '2026-11-22'},
    payment_fee_authority: {complete: false, review_orders: [{
      order_number: 'legacy-example', payment_method: 'mada', reason_code: 'provider_payment_amount_conflict',
    }]},
  }});
  await act(async () => {
    host.querySelector('[data-testid="fee-comparison"] form').dispatchEvent(new Event('submit', {bubbles:true,cancelable:true}));
    await flush();
  });
  const line = host.querySelector('[data-testid="fee-comparison"] tbody tr');
  expect(line.textContent).toContain('legacy-example');
  expect(line.textContent).toContain('مبلغ الدفع لا يطابق الطلب');
  expect(line.textContent).not.toContain('0.00');
});
