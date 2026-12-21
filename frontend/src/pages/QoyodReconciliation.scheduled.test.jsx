import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import QoyodReconciliation from './QoyodReconciliation';
import api from '../lib/api';

jest.mock('../lib/api', () => ({ get: jest.fn(), post: jest.fn() }));
let root, container;
const saved = { ok: true, rows_complete: true, filtered_row_count: 1, page: 1, page_size: 15, counts: { 'مطابق': 1 }, rows: [
  { order_number: 'saved-order', salla_date: '2026-10-01', match: 'مطابق' },
], scan: { updated_at: '2026-11-05T12:00:00Z', running: false, stale: false } };

beforeEach(() => {
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  jest.clearAllMocks(); jest.useFakeTimers();
  api.get.mockResolvedValue({ data: saved });
  container = document.createElement('div'); document.body.appendChild(container);
  root = createRoot(container);
});
afterEach(async () => { await act(async () => root.unmount()); container.remove(); jest.useRealTimers(); });

test('opening the page only displays the saved generation; a failed manual request retains it', async () => {
  await act(async () => root.render(<QoyodReconciliation />));
  expect(api.get).toHaveBeenCalledWith('/integrations/qoyod/reconciliation-report', { params: expect.objectContaining({ page: 1, page_size: 15, from_date: '2026-07-01' }) });
  expect(api.post).not.toHaveBeenCalled();
  expect(container.textContent).toContain('saved-order');
  api.post.mockRejectedValueOnce(new Error('offline'));
  await act(async () => container.querySelector('[data-testid="recon-run-btn"]').click());
  expect(container.textContent).toContain('saved-order');
  expect(container.querySelector('[data-testid="recon-error"]').textContent).toContain('offline');
  await act(async () => jest.advanceTimersByTime(60000));
  expect(api.get).toHaveBeenCalledTimes(1);
  expect(container.querySelector('[data-testid="recon-run-btn"]').disabled).toBe(false);
});

test('an active shared scan disables manual restart and polls display status only', async () => {
  await act(async () => root.render(<QoyodReconciliation />));
  api.post.mockResolvedValueOnce({ data: { ...saved, accepted: true,
    scan: { ...saved.scan, running: true } } });
  api.get.mockResolvedValueOnce({ data: { ...saved, scan: { ...saved.scan, running: true } } });
  await act(async () => container.querySelector('[data-testid="recon-run-btn"]').click());
  expect(container.querySelector('[data-testid="recon-run-btn"]').disabled).toBe(true);
  Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
  await act(async () => jest.advanceTimersByTime(5000));
  expect(api.get).toHaveBeenCalledTimes(3);
  expect(api.post).toHaveBeenCalledTimes(1);
});

test('owner denial is actionable and does not create a polling loop or false empty success', async () => {
  api.get.mockRejectedValueOnce({ response: { data: { detail: 'qoyod_security_owner_required' } } });
  await act(async () => root.render(<QoyodReconciliation />));
  expect(container.querySelector('[data-testid="recon-error"]').textContent).toContain('ربط مالك التكامل');
  expect(container.querySelector('[data-testid="recon-empty-state"]').textContent).toContain('غير معروف');
  expect(container.querySelector('[data-testid="recon-verdict"]')).toBeNull();
  api.post.mockRejectedValueOnce({ response: { data: { detail: 'qoyod_security_owner_required' } } });
  await act(async () => container.querySelector('[data-testid="recon-run-btn"]').click());
  await act(async () => jest.advanceTimersByTime(60000));
  expect(api.get).toHaveBeenCalledTimes(1);
  expect(container.querySelector('[data-testid="recon-run-btn"]').disabled).toBe(false);
});

test('empty unpublished report does not display a verdict or zero counts', async () => {
  api.get.mockResolvedValueOnce({ data: { ok: true, rows: [], counts: {}, scan: { running: false } } });
  await act(async () => root.render(<QoyodReconciliation />));
  expect(container.querySelector('[data-testid="recon-empty-state"]').textContent).toContain('غير معروف');
  expect(container.querySelector('[data-testid="recon-verdict"]')).toBeNull();
});


test('category filter is sent to the complete saved report, and incomplete rows are never a confirmed empty category', async () => {
  await act(async () => root.render(<QoyodReconciliation />));
  api.get.mockResolvedValueOnce({ data: { ...saved, rows: [], rows_complete: false, filtered_row_count: null } });
  await act(async () => container.querySelector('[data-testid="recon-tab-موجود في قيود فقط"]').click());
  expect(api.get).toHaveBeenLastCalledWith('/integrations/qoyod/reconciliation-report', {
    params: expect.objectContaining({ match: 'موجود في قيود فقط', page: 1 }),
  });
  expect(container.querySelector('[data-testid="recon-empty-rows"]').textContent).toContain('لا يمكن تأكيد خلو');
  expect(api.post).not.toHaveBeenCalled();
});

test('next page requests the saved generation and keeps the selected page', async () => {
  api.get.mockResolvedValueOnce({ data: { ...saved, filtered_row_count: 31 } });
  await act(async () => root.render(<QoyodReconciliation />));
  api.get.mockResolvedValueOnce({ data: { ...saved, page: 2, filtered_row_count: 31,
    rows: [{ order_number: 'page-two-order', salla_date: '2026-10-01', match: 'مطابق' }] } });
  await act(async () => container.querySelector('[data-testid="recon-next-page"]').click());
  expect(api.get).toHaveBeenLastCalledWith('/integrations/qoyod/reconciliation-report', {
    params: expect.objectContaining({ page: 2, page_size: 15 }),
  });
  expect(container.textContent).toContain('page-two-order');
  expect(container.querySelector('[data-testid="recon-page-indicator"]').textContent).toContain('2 / 3');
  expect(api.post).not.toHaveBeenCalled();
});
