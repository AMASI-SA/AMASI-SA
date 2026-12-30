import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import DriverDeliveryAdoption from './DriverDeliveryAdoption';
import { operationalApi as api, requestId } from './api';

jest.mock('./api', () => ({ operationalApi: { entities: jest.fn(), previewDriverAdoption: jest.fn(), confirmDriverAdoption: jest.fn() },
    requestId: jest.fn(), messageFor: () => 'تعذرت العملية؛ أعد المحاولة.' }));
global.IS_REACT_ACT_ENVIRONMENT = true;
const scope = 'a'.repeat(64);
const proposal = () => ({ session_scope: scope, preview_hash: 'b'.repeat(64), driver_id: 'driver', driver_name: 'موصل اختبار',
    new_count: 1, fee_total: '20.00', cash_effect: '0.00', opening_change: '0.00', can_confirm: true,
    items: [{ order_id: '100', order_number: '10', amount: '20.00', state: 'available' }],
    openings: [], payouts: [], issues: [], collection_note: 'تحصيل العميل وتوريده مستقلان عن أجرة التوصيل.' });
let host, root;
const render = async next => { await act(async () => root.render(<DriverDeliveryAdoption sessionScope={next || scope} />)); };
const button = text => [...host.querySelectorAll('button')].find(n => n.textContent.includes(text));
const click = async text => { await act(async () => button(text).click()); };
const fill = async (label, value) => {
    const node = host.querySelector(`[aria-label="${label}"]`);
    await act(async () => {
        const type = node.tagName === 'TEXTAREA' ? HTMLTextAreaElement : node.tagName === 'SELECT' ? HTMLSelectElement : HTMLInputElement;
        Object.getOwnPropertyDescriptor(type.prototype, 'value').set.call(node, value);
        node.dispatchEvent(new Event(node.tagName === 'SELECT' ? 'change' : 'input', { bubbles: true }));
    });
};
const select = async () => {
    await click('اعتماد توصيلات'); await fill('الموصل الفعلي', 'driver'); await fill('أرقام الطلبات', '10');
    await fill('أجرة التوصيلة', '20.00'); await fill('بداية إنشاء الطلبات', '2026-11-01');
};
beforeEach(() => {
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
    host = document.createElement('div'); document.body.appendChild(host); root = createRoot(host);
    api.entities.mockResolvedValue({ items: [{ id: 'driver', name: 'موصل اختبار', ready: true }] });
    api.previewDriverAdoption.mockResolvedValue(proposal());
    api.confirmDriverAdoption.mockResolvedValue({ ok: true, session_scope: scope, saved_count: 1, pending_reconciliation: true });
    requestId.mockReturnValue('idempotent-owner-request');
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); jest.resetAllMocks(); delete document.visibilityState; });

test('an older noncash balance credit is disclosed with its note before fee consent', async () => {
    api.previewDriverAdoption.mockResolvedValue({...proposal(), openings: [{id: 'old-balance', kind: 'correction',
        amount: '35.00', currency: 'SAR', direction: 'for_party', note: 'رصيد قديم مستقل عن أجرة هذه التوصيلة',
        reference: 'SYNTH-OLDER-BALANCE'}]});
    await render(); await select(); await click('معاينة التوصيلات');
    expect(host.textContent).toContain('تسوية رصيد موثقة');
    expect(host.textContent).toContain('رصيد قديم مستقل عن أجرة هذه التوصيلة');
    expect(host.textContent).toContain('SYNTH-OLDER-BALANCE');
    expect(button('حفظ اعتماد').disabled).toBe(true);
    expect(api.confirmDriverAdoption).not.toHaveBeenCalled();
});

test('explicit owner review saves only the displayed driver fee and retains the request identity after an unknown result', async () => {
    await render(); expect(api.entities).not.toHaveBeenCalled(); expect(api.previewDriverAdoption).not.toHaveBeenCalled();
    await select(); await click('معاينة التوصيلات');
    expect(host.textContent).toContain('20.00 ريال');
    expect(host.textContent).toContain('تحصيل العميل وتوريده مستقلان');
    expect(button('حفظ اعتماد').disabled).toBe(true);
    await fill('مرجع المراجعة', 'مراجعة المالك للتوصيل والسداد');
    await act(async () => host.querySelector('[type="checkbox"]').click());
    api.confirmDriverAdoption.mockRejectedValueOnce(new Error('unknown transport result'));
    await click('حفظ اعتماد'); await click('حفظ اعتماد');
    expect(api.confirmDriverAdoption).toHaveBeenCalledTimes(2);
    const saved = api.confirmDriverAdoption.mock.calls.map(args => args[0]);
    expect(saved[0]).toEqual(saved[1]);
    expect(saved[0]).toEqual(expect.objectContaining({ request_id: 'idempotent-owner-request', driver_id: 'driver',
        order_numbers: ['10'], amount: '20.00', expected_preview_hash: 'b'.repeat(64),
        confirm_delivery_fee_and_previous_payments: true, expected_session_scope: scope }));
    expect(host.textContent).toContain('حُفظ اعتماد التوصيلات والأجرة');
    expect(requestId).toHaveBeenCalledTimes(1);
});

test('duplicate order selection is rejected before any preview', async () => {
    await render(); await select(); await fill('أرقام الطلبات', '10، 10'); await click('معاينة التوصيلات');
    expect(api.previewDriverAdoption).not.toHaveBeenCalled();
    expect(host.textContent).toContain('دون تكرار');
});

test('original assignment review requires its own matching preview and clears a cash draft', async () => {
    await render(); await select(); await click('إضافة تحصيل نقدي');
    await fill('رقم طلب التحصيل 1', '10'); await fill('المبلغ المحصل 1', '300.00');
    await fill('نوع مراجعة التوصيل', 'existing_assignment');
    expect(host.querySelector('[aria-label="رقم طلب التحصيل 1"]')).toBeNull();
    expect(button('إضافة تحصيل نقدي')).toBeUndefined();
    api.previewDriverAdoption.mockResolvedValueOnce(proposal());
    await click('معاينة التوصيلات');
    expect(button('حفظ اعتماد')).toBeUndefined();
    api.previewDriverAdoption.mockResolvedValueOnce({...proposal(), adoption_kind: 'existing_assignment'});
    await click('معاينة التوصيلات');
    expect(host.textContent).toContain('الأجور الجديدة');
    await fill('مرجع المراجعة', 'تأكيد المالك للتوصيل ومطابقة الإسناد والأجرة الأصليين');
    await act(async () => host.querySelector('[aria-label="تأكيد التوصيل والأجرة"]').click());
    await click('حفظ اعتماد');
    expect(api.confirmDriverAdoption.mock.calls[0][0]).toEqual(expect.objectContaining({adoption_kind: 'existing_assignment'}));
    expect(api.confirmDriverAdoption.mock.calls[0][0].cash_collections).toBeUndefined();
});

test('a response from a previous owner scope cannot expose or authorize a new review', async () => {
    let finish;
    api.previewDriverAdoption.mockImplementation(() => new Promise(resolve => { finish = resolve; }));
    await render(); await select(); await click('معاينة التوصيلات');
    await render('c'.repeat(64));
    await act(async () => finish(proposal()));
    expect(host.textContent).not.toContain('إجمالي الأجرة:');
    expect(api.confirmDriverAdoption).not.toHaveBeenCalled();
});

test('explicit original cash is reviewed separately from the fee and an unknown save retries the identical request', async () => {
    api.previewDriverAdoption.mockResolvedValue({ ...proposal(), cash_effect: '300.00', cashbox_effect: '0.00',
        cash_count: 1, cash_items: [{order_id: '100', order_number: '10', amount: '300.00', state: 'available'}] });
    await render(); await select();
    expect(button('إضافة تحصيل نقدي')).toBeDefined();
    await click('إضافة تحصيل نقدي');
    await fill('رقم طلب التحصيل 1', '10'); await fill('المبلغ المحصل 1', '300');
    await click('معاينة التوصيلات');
    expect(api.previewDriverAdoption).not.toHaveBeenCalled();
    await act(async () => host.querySelector('[aria-label="تأكيد التحصيل وعدم التوريد"]').click());
    await click('معاينة التوصيلات');
    expect(host.textContent).toContain('300.00 ريال');
    expect(api.previewDriverAdoption.mock.calls[0][0].cash_collections).toEqual([
        {order_number: '10', amount: '300.00', physical_collection_confirmed: true, not_remitted: true}]);
    await fill('مرجع المراجعة', 'تأكيد المالك للتحصيل الفعلي وعدم التوريد');
    await act(async () => host.querySelector('[aria-label="تأكيد التوصيل والأجرة"]').click());
    api.confirmDriverAdoption.mockRejectedValueOnce(new Error('uncertain save'));
    await click('حفظ اعتماد'); await click('حفظ اعتماد');
    const calls = api.confirmDriverAdoption.mock.calls.map(args => args[0]);
    expect(calls).toHaveLength(2); expect(calls[0]).toEqual(calls[1]);
    expect(calls[0].cash_collections[0].amount).toBe('300.00');
    expect(requestId).toHaveBeenCalledTimes(1);
});

test('cash outside the selected orders is rejected before reading or saving authority', async () => {
    await render(); await select(); await click('إضافة تحصيل نقدي');
    await fill('رقم طلب التحصيل 1', '999'); await fill('المبلغ المحصل 1', '300.00');
    await act(async () => host.querySelector('[aria-label="تأكيد التحصيل وعدم التوريد"]').click());
    await click('معاينة التوصيلات');
    expect(api.previewDriverAdoption).not.toHaveBeenCalled();
    expect(api.confirmDriverAdoption).not.toHaveBeenCalled();
    expect(host.textContent).toContain('دون تكرار');
});

test('a cash amount edited after preview clears both authority confirmations and the displayed preview', async () => {
    api.previewDriverAdoption.mockResolvedValue({ ...proposal(), cash_effect: '300.00', cashbox_effect: '0.00',
        cash_count: 1, cash_items: [{order_id: '100', order_number: '10', amount: '300.00', state: 'available'}] });
    await render(); await select(); await click('إضافة تحصيل نقدي');
    await fill('رقم طلب التحصيل 1', '10'); await fill('المبلغ المحصل 1', '300.00');
    await act(async () => host.querySelector('[aria-label="تأكيد التحصيل وعدم التوريد"]').click());
    await click('معاينة التوصيلات');
    expect(host.textContent).toContain('300.00 ريال');
    await fill('المبلغ المحصل 1', '299.00');
    expect(host.textContent).not.toContain('إجمالي الأجرة:');
    expect(host.querySelector('[aria-label="تأكيد التحصيل وعدم التوريد"]').checked).toBe(false);
    expect(button('حفظ اعتماد')).toBeUndefined();
    expect(api.confirmDriverAdoption).not.toHaveBeenCalled();
});

test('changing the physical driver clears the earlier cash collection authority', async () => {
    api.entities.mockResolvedValue({items: [{id: 'driver', name: 'موصل اختبار', ready: true},
        {id: 'other', name: 'موصل آخر', ready: true}]});
    await render(); await select(); await click('إضافة تحصيل نقدي');
    await fill('رقم طلب التحصيل 1', '10'); await fill('المبلغ المحصل 1', '300.00');
    await act(async () => host.querySelector('[aria-label="تأكيد التحصيل وعدم التوريد"]').click());
    await fill('الموصل الفعلي', 'other');
    expect(host.querySelector('[aria-label="تأكيد التحصيل وعدم التوريد"]').checked).toBe(false);
    await click('معاينة التوصيلات');
    expect(api.previewDriverAdoption).not.toHaveBeenCalled();
    expect(api.confirmDriverAdoption).not.toHaveBeenCalled();
});

test('a changed cash amount in the preview response cannot authorize saving', async () => {
    api.previewDriverAdoption.mockResolvedValue({ ...proposal(), cash_effect: '301.00', cashbox_effect: '0.00',
        cash_count: 1, cash_items: [{order_id: '100', order_number: '10', amount: '300.00', state: 'available'}] });
    await render(); await select(); await click('إضافة تحصيل نقدي');
    await fill('رقم طلب التحصيل 1', '10'); await fill('المبلغ المحصل 1', '300.00');
    await act(async () => host.querySelector('[aria-label="تأكيد التحصيل وعدم التوريد"]').click());
    await click('معاينة التوصيلات');
    expect(button('حفظ اعتماد')).toBeUndefined();
    expect(api.confirmDriverAdoption).not.toHaveBeenCalled();
});
