import React, {act} from 'react';
import {createRoot} from 'react-dom/client';
import ReceivingCurrencyRepair from './ReceivingCurrencyRepair';
import {operationalApi as api} from './api';

jest.mock('./api',()=>({operationalApi:{repairReceivingCurrency:jest.fn()},
  messageFor:()=> 'تغيرت المطابقة',requestId:()=> 'synthetic-currency-operation'}));
const plan={schema:'supplier_receipt_currency_repair_v1',invoice_id:'invoice',can_correct:true,reasons:[],
  bank_movements_created:0,allocations_changed:false,openings_changed:false,
  source_hash:'a'.repeat(64),preview_hash:'b'.repeat(64),legs:[{obligation_id:'obligation',receipt_id:'receipt',
    piece_id:'piece',component:'product',amount:'12.50',before_currency:'QAR',after_currency:'SAR'}]};
const props={plan,invoiceId:'invoice',asOf:'2030-01-01T00:00:00Z',revision:7,sessionScope:'owner-scope'};
const ok={ok:true,invoice_id:'invoice',bank_movements_created:0,allocations_changed:false,openings_changed:false};
let host,root;
beforeEach(async()=>{global.IS_REACT_ACT_ENVIRONMENT=true;api.repairReceivingCurrency.mockReset();
  host=document.createElement('div');document.body.appendChild(host);root=createRoot(host);
  await act(async()=>root.render(<ReceivingCurrencyRepair {...props}/>));});
afterEach(async()=>{await act(async()=>root.unmount());host.remove();});
const click=()=>act(async()=>host.querySelector('button').click());

test('shows exact currency legs and submits only the source-bound correction once',async()=>{
  api.repairReceivingCurrency.mockResolvedValue(ok);
  expect(host.textContent).toContain('12.50 QAR');expect(host.textContent).toContain('12.50 SAR');
  await click();
  expect(api.repairReceivingCurrency).toHaveBeenCalledWith({invoice_id:'invoice',expected_as_of:props.asOf,
    expected_revision:7,expected_session_scope:'owner-scope',expected_preview_hash:'b'.repeat(64),
    request_id:'synthetic-currency-operation'});
  expect(host.querySelector('button').disabled).toBe(true);
  expect(host.querySelector('[role="status"]').textContent).toContain('تم التصحيح');
});

test('unknown response retries the same immutable request without claiming completion',async()=>{
  api.repairReceivingCurrency.mockRejectedValueOnce(new Error()).mockResolvedValueOnce(ok);
  await click();expect(host.querySelector('[role="alert"]')).not.toBeNull();
  expect(host.querySelector('[role="status"]')).toBeNull();
  await click();
  expect(api.repairReceivingCurrency.mock.calls[1][0]).toBe(api.repairReceivingCurrency.mock.calls[0][0]);
  expect(host.querySelector('[role="status"]')).not.toBeNull();
});

test('repeated click while pending and a stale response cannot repair a different invoice',async()=>{
  let finish;
  api.repairReceivingCurrency.mockReturnValue(new Promise(resolve=>{finish=resolve;}));
  await click();await click();expect(api.repairReceivingCurrency).toHaveBeenCalledTimes(1);
  await act(async()=>root.render(<ReceivingCurrencyRepair {...props} invoiceId="another"/>));
  await act(async()=>finish(ok));
  expect(host.textContent).toBe('');
});

test.each([{invoice_id:'other'},{can_correct:false},{bank_movements_created:1},{allocations_changed:true},
  {openings_changed:true},{preview_hash:'invalid'},{legs:[{...plan.legs[0],after_currency:'USD'}]}])(
  'unbound or incompatible repair data has no write control: %p',async change=>{
    await act(async()=>root.render(<ReceivingCurrencyRepair {...props} plan={{...plan,...change}}/>));
    expect(host.querySelector('button')).toBeNull();expect(api.repairReceivingCurrency).not.toHaveBeenCalled();
  });
