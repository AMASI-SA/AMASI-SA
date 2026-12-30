import React, {act} from 'react';
import {createRoot} from 'react-dom/client';
import CancelledDeliveryReview from './CancelledDeliveryReview';
import {operationalApi as api, requestId} from './api';

jest.mock('./api', () => ({operationalApi: {previewCancelledDelivery: jest.fn(), confirmCancelledDelivery: jest.fn()},
    requestId: jest.fn(), messageFor: () => 'أعد مطابقة مصدر الطلب.'}));
global.IS_REACT_ACT_ENVIRONMENT = true;
const scope = 'a'.repeat(64);
const proposal = () => ({session_scope: scope, preview_hash: 'b'.repeat(64), order_id: '100', order_number: '10',
    can_confirm: true, already_saved: false, financial_effect: 'none', native_history_preserved: true});
const saved = () => ({ok: true, session_scope: scope, order_id: '100', order_number: '10', financial_effect: 'none'});
let host, root;
const render = async (value = scope) => act(async () => root.render(<CancelledDeliveryReview sessionScope={value} />));
const button = text => [...host.querySelectorAll('button')].find(n => n.textContent.includes(text));
const click = async text => act(async () => button(text).click());
const fill = async (label, value) => act(async () => {
    const node = host.querySelector(`[aria-label="${label}"]`);
    Object.getOwnPropertyDescriptor(node.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype, 'value').set.call(node, value);
    node.dispatchEvent(new Event('input', {bubbles: true}));
});
const review = async () => {
    await render(); await click('تصحيح طلب ملغي'); await fill('رقم طلب عدم التوصيل', '10');
    await fill('سبب تصحيح عدم التوصيل', 'تأكيد المالك عدم بدء محاولة التوصيل أو التحصيل'); await click('معاينة عدم التوصيل');
};
const confirm = async () => act(async () => host.querySelector('[type="checkbox"]').click());
beforeEach(() => {
    Object.defineProperty(document, 'visibilityState', {configurable: true, value: 'visible'});
    host = document.createElement('div'); document.body.appendChild(host); root = createRoot(host);
    api.previewCancelledDelivery.mockResolvedValue(proposal()); api.confirmCancelledDelivery.mockResolvedValue(saved());
    requestId.mockReturnValue('one-no-attempt-owner-request');
});
afterEach(async () => {await act(async () => root.unmount()); host.remove(); jest.resetAllMocks(); delete document.visibilityState;});

test('the exact no-attempt facts require a visible matching preview and explicit owner confirmation', async () => {
    await render(); expect(api.previewCancelledDelivery).not.toHaveBeenCalled();
    await review(); expect(button('حفظ تصحيح').disabled).toBe(true);
    expect(host.textContent).toContain('لم يخرج للتوصيل');
    await confirm(); await click('حفظ تصحيح');
    expect(api.confirmCancelledDelivery).toHaveBeenCalledWith(expect.objectContaining({order_number: '10',
        expected_session_scope: scope, expected_preview_hash: 'b'.repeat(64), no_attempt_fee_cash_or_remittance: true}));
    expect(host.textContent).toContain('حُفظ تصحيح عدم التوصيل');
});

test('unknown save outcomes retain the same request and lock the selected order', async () => {
    await review(); await confirm(); api.confirmCancelledDelivery.mockRejectedValueOnce(new Error('unknown transport'));
    await click('حفظ تصحيح');
    expect(host.querySelector('[aria-label="رقم طلب عدم التوصيل"]').disabled).toBe(true);
    await click('تحقق من نتيجة');
    expect(api.confirmCancelledDelivery.mock.calls).toHaveLength(2);
    expect(api.confirmCancelledDelivery.mock.calls[0]).toEqual(api.confirmCancelledDelivery.mock.calls[1]);
    expect(requestId).toHaveBeenCalledTimes(1);
});

test('changing the reason invalidates its previous consent', async () => {
    await review(); await confirm(); await fill('سبب تصحيح عدم التوصيل', 'تغير دليل المراجعة');
    expect(button('حفظ تصحيح')).toBeUndefined(); expect(api.confirmCancelledDelivery).not.toHaveBeenCalled();
});

test.each([{session_scope: 'f'.repeat(64)}, {order_number: '11'}, {financial_effect: 'payment'},
    {native_history_preserved: false}, {can_confirm: true, already_saved: true}])('an inconsistent preview cannot expose a save action: %j', async patch => {
    api.previewCancelledDelivery.mockResolvedValue({...proposal(), ...patch});
    await review(); expect(button('حفظ تصحيح')).toBeUndefined(); expect(host.textContent).toContain('تغير نطاق');
});

test('a previously saved authority is shown without another confirmation action', async () => {
    api.previewCancelledDelivery.mockResolvedValue({...proposal(), can_confirm: false, already_saved: true});
    await review(); expect(host.textContent).toContain('محفوظ سابقًا'); expect(button('حفظ تصحيح')).toBeUndefined();
});

test('late responses from a previous account scope are discarded', async () => {
    let finish; api.previewCancelledDelivery.mockImplementation(() => new Promise(resolve => {finish = resolve;}));
    await review(); await render('f'.repeat(64)); await act(async () => finish(proposal()));
    expect(button('حفظ تصحيح')).toBeUndefined(); expect(api.confirmCancelledDelivery).not.toHaveBeenCalled();
});

test('hidden pages do not start a source review', async () => {
    Object.defineProperty(document, 'visibilityState', {configurable: true, value: 'hidden'});
    await review(); expect(api.previewCancelledDelivery).not.toHaveBeenCalled();
});
