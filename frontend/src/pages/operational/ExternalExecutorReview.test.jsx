import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import ExternalExecutorReview from './ExternalExecutorReview';
import { operationalApi as api, requestId } from './api';

jest.mock('./api', () => ({ operationalApi: { previewExecutorReview: jest.fn(), confirmExecutorReview: jest.fn() },
    requestId: jest.fn(), messageFor: () => 'أعد مطابقة مصدر الطلب.' }));
global.IS_REACT_ACT_ENVIRONMENT = true;
const scope = 'a'.repeat(64);
const plan = () => ({ session_scope: scope, preview_hash: 'b'.repeat(64), order_id: '100', order_number: '10',
    can_confirm: true, financial_effect: 'no_fee_cash_or_posting', before: { assignment_id: 'original', driver_id: 'driver' },
    after: { courier_party_id: 'external', courier_name: 'شركة اختبار' } });
const saved = () => ({ ok: true, session_scope: scope, order_id: '100', order_number: '10', assignment_id: 'original',
    confirmation_id: 'c'.repeat(64), financial_effect: 'no_fee_cash_or_posting' });
let host, root;
const render = async (value = scope) => act(async () => root.render(<ExternalExecutorReview sessionScope={value} />));
const button = text => [...host.querySelectorAll('button')].find(n => n.textContent.includes(text));
const click = async text => act(async () => button(text).click());
const fill = async (label, value) => act(async () => {
    const node = host.querySelector(`[aria-label="${label}"]`);
    Object.getOwnPropertyDescriptor(node.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype, 'value').set.call(node, value);
    node.dispatchEvent(new Event('input', { bubbles: true }));
});
const review = async () => {
    await render(); await click('مراجعة شركة'); await fill('رقم طلب تصحيح الإسناد', '10');
    await fill('سبب تصحيح الإسناد', 'مراجعة المالك للتوصيل الفعلي'); await click('معاينة تصحيح');
};
const check = async () => act(async () => host.querySelector('[type="checkbox"]').click());
beforeEach(() => {
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
    host = document.createElement('div'); document.body.appendChild(host); root = createRoot(host);
    api.previewExecutorReview.mockResolvedValue(plan()); api.confirmExecutorReview.mockResolvedValue(saved());
    requestId.mockReturnValue('one-owner-executor-request');
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); jest.resetAllMocks(); delete document.visibilityState; });

test('actual owner review requires a matching preview and explicit physical executor confirmation', async () => {
    await render(); expect(api.previewExecutorReview).not.toHaveBeenCalled();
    await click('مراجعة شركة'); await fill('رقم طلب تصحيح الإسناد', '10');
    await fill('سبب تصحيح الإسناد', 'مراجعة المالك للتوصيل الفعلي'); await click('معاينة تصحيح');
    expect(host.textContent).toContain('شركة اختبار'); expect(button('حفظ تصحيح').disabled).toBe(true);
    await check(); await click('حفظ تصحيح');
    expect(api.confirmExecutorReview).toHaveBeenCalledWith(expect.objectContaining({ order_number: '10',
        expected_session_scope: scope, expected_preview_hash: 'b'.repeat(64), physical_external_delivery_confirmed: true }));
    expect(host.textContent).toContain('حُفظ تصحيح الإسناد');
});

test('unknown commit outcome retains the same exact request and locks input until reconciled', async () => {
    await review(); await check(); api.confirmExecutorReview.mockRejectedValueOnce(new Error('unknown transport'));
    await click('حفظ تصحيح');
    expect(host.querySelector('[aria-label="رقم طلب تصحيح الإسناد"]').disabled).toBe(true);
    expect(host.textContent).toContain('غير مؤكدة'); await click('تحقق من نتيجة');
    const calls = api.confirmExecutorReview.mock.calls.map(args => args[0]);
    expect(calls).toHaveLength(2); expect(calls[0]).toEqual(calls[1]); expect(requestId).toHaveBeenCalledTimes(1);
});

test('changing a reason clears the previous preview and its approval', async () => {
    await review(); await check(); await fill('سبب تصحيح الإسناد', 'سبب مختلف بعد المطابقة');
    expect(button('حفظ تصحيح')).toBeUndefined(); expect(api.confirmExecutorReview).not.toHaveBeenCalled();
});

test('a response from another owner scope cannot expose the confirmation action', async () => {
    api.previewExecutorReview.mockResolvedValue({ ...plan(), session_scope: 'f'.repeat(64) });
    await review(); expect(button('حفظ تصحيح')).toBeUndefined(); expect(host.textContent).toContain('تغير نطاق');
});

test('an old owner response after scope change is ignored', async () => {
    let finish; api.previewExecutorReview.mockImplementation(() => new Promise(resolve => { finish = resolve; }));
    await review(); await render('f'.repeat(64)); await act(async () => finish(plan()));
    expect(host.textContent).not.toContain('شركة اختبار'); expect(api.confirmExecutorReview).not.toHaveBeenCalled();
});
