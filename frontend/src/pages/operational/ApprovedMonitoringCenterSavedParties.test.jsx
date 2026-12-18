import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import MonitoringSavedParties from './ApprovedMonitoringCenterSavedParties';
import { operationalMonitoringApi as api } from './operationalMonitoringApi';

jest.mock('./operationalMonitoringApi', () => ({ operationalMonitoringApi: { partyGroups: jest.fn() } }));
global.IS_REACT_ACT_ENVIRONMENT = true;
const scope = 'a'.repeat(64), party = 'b'.repeat(64), generation = 'c'.repeat(64);
const response = (extra = {}) => ({ category: 'suppliers', session_scope: scope, coverage: 'partial',
  generation, document_count: 78, note_count: 80, unattributed_note_count: 1,
  scanned_at: '2026-12-19T00:00:00Z', source_reads_performed: false, financial_posting_performed: false,
  parties: [{ key: party, name: 'مورد أصلي', kind: 'supplier', document_count: 78, note_count: 79 }],
  documents: [], selected_party: null, next_offset: null, ...extra });
let host, root;
beforeEach(() => {
  jest.clearAllMocks(); host = document.createElement('div'); document.body.appendChild(host); root = createRoot(host);
  Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
  Object.defineProperty(navigator, 'onLine', { configurable: true, value: true });
  api.partyGroups.mockResolvedValue(response());
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); });
const render = (props = {}) => act(async () => root.render(<MonitoringSavedParties category="suppliers"
  sessionScope={scope} permissionVersion={1} {...props}/>));

test('saved party shows distinct invoices and keeps unattributed notes separate', async () => {
  await render();
  expect(host.querySelector('[data-testid="monitor-saved-party-' + party + '"]').textContent).toContain('٧٨');
  expect(host.querySelector('[data-testid="monitor-unattributed"]').textContent).toContain('١ ملاحظة');
  expect(host.textContent).toContain('فحص جزئي');
  expect(host.textContent).not.toContain('٨٠ مستندًا');
});

test('party drill-down pins generation, groups invoice reasons and paginates documents', async () => {
  await render();
  api.partyGroups.mockResolvedValueOnce(response({ selected_party: { name: 'مورد أصلي' }, next_offset: 25,
    documents: [{ key: 'd'.repeat(64), kind: 'invoice', reference: 'INV-123', note_count: 2,
      notes: [{ reason_code: 'amount', reason_label: 'مطابقة المبلغ' },
              { reason_code: 'tax', reason_label: 'مطابقة الضريبة' }] }] }));
  await act(async () => host.querySelector('[data-testid="monitor-saved-party-' + party + '"]').click());
  expect(api.partyGroups).toHaveBeenLastCalledWith('suppliers', party, 0, generation, expect.anything());
  expect(host.querySelectorAll('.monitor-document')).toHaveLength(1);
  expect(host.textContent).toContain('مطابقة المبلغ'); expect(host.textContent).toContain('مطابقة الضريبة');
  api.partyGroups.mockResolvedValueOnce(response({ selected_party: { name: 'مورد أصلي' } }));
  await act(async () => [...host.querySelectorAll('button')].find(b => b.textContent === 'التالي').click());
  expect(api.partyGroups).toHaveBeenLastCalledWith('suppliers', party, 25, generation, expect.anything());
  expect(host.textContent).not.toContain('INV-123');
});

test('missing projection or wrong owner never yields fake zero or disclosed names', async () => {
  api.partyGroups.mockResolvedValueOnce(response({ session_scope: 'e'.repeat(64) }));
  await render(); expect(host.querySelector('[role="alert"]')).not.toBeNull();
  expect(host.textContent).not.toContain('مورد أصلي');
});

test('generation changes clear previous evidence and source cases stay labeled', async () => {
  await render();
  api.partyGroups.mockResolvedValueOnce(response({ coverage: 'generation_changed', generation: null,
    parties: [], document_count: null, note_count: null, unattributed_note_count: null }));
  await act(async () => host.querySelector('[data-testid="monitor-unattributed"]').click());
  expect(host.textContent).toContain('تغيرت نتيجة الفحص');
  expect(host.textContent).not.toContain('مورد أصلي');
});

test('switching session ignores late data from a prior owner', async () => {
  let finish;
  api.partyGroups.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
  await render(); await render({ sessionScope: 'e'.repeat(64) });
  await act(async () => finish(response()));
  expect(host.textContent).not.toContain('مورد أصلي');
});

test('saved party data must match the current authenticated actor', async () => {
  api.partyGroups.mockResolvedValueOnce(response({ actor_id: 'owner-old' }));
  await render({ actorId: 'owner-current', sessionScope: undefined });
  expect(host.textContent).not.toContain('مورد أصلي');
  expect(host.querySelector('[role="alert"]')).not.toBeNull();
});
