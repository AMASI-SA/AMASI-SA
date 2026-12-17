import React, {act} from 'react';
import {createRoot} from 'react-dom/client';
import {ResourceCard} from './ApprovedDirectory';
import {CustomerReceiptUpload} from './CustomerAdjustmentReceipt';
import {simpleBalancesApi as api} from './simpleBalancesApi';
jest.mock('react-router-dom',()=>{globalThis.TextEncoder=require('util').TextEncoder;globalThis.TextDecoder=require('util').TextDecoder;return jest.requireActual('react-router');});
jest.mock('./simpleBalancesApi',()=>({simpleBalancesApi:{uploadCustomerReceipt:jest.fn()},simpleBalanceError:error=>error?.localMessage || 'تعذر رفع الإيصال'}));
global.IS_REACT_ACT_ENVIRONMENT=true;
let host,root;
beforeEach(()=>{jest.clearAllMocks();host=document.createElement('div');document.body.appendChild(host);root=createRoot(host);});
afterEach(()=>{act(()=>root.unmount());host.remove();});
const render=async element=>act(async()=>root.render(element));
test('balance cards retain their amount without exposing review or adjustment exceptions',async()=>{
  const resource={kind:'provider',id:'salla',name:'سلة',currency:'SAR',access:{balance:true,movements:'all',report:true},balance:{visible:true,amount:'390.00'},order_issues_count:3,
    provider_position:{complete:true,net:'390.00',currency:'SAR',paid_orders:4,uncomputed_principal:'0.00',
      customer_adjustments:{refund_pending_count:1,refund_pending_amount:'100.00',collection_pending_count:2,collection_pending_amount:'30.00',currency:'SAR'}}};
  await render(<ResourceCard resource={resource}/>);
  expect(host.querySelector('.number').textContent).toContain('390.00');
  expect(host.querySelector('.issue-badge, .adjustment-badge')).toBeNull();
  expect(host.textContent).not.toMatch(/تحتاج مراجعة|ينتظر التأكيد/);
  await render(<ResourceCard resource={{...resource,provider_position:{...resource.provider_position,
    complete:false,net:null,known_net:'37.12',uncomputed_principal:'351.00',uncomputed_orders:3}}}/>);
  expect(host.querySelector('.number').textContent).toContain('37.12');
  expect(host.textContent).toContain('الصافي المحتسب');
  expect(host.textContent).not.toMatch(/390.00|351.00|يحتاج مطابقة|غير المحتسبة|مكتمل/);
  await render(<ResourceCard resource={{...resource,access:{...resource.access,movements:'own'}}}/>);
  expect(host.querySelector('.adjustment-badge')).toBeNull();
});
test('unsupported or oversized receipt files never call the scoped upload endpoint',async()=>{
  const changed=jest.fn();
  await render(<CustomerReceiptUpload context={{actor:{id:'staff'},session_scope:'scope'}} orderNumber="245" value="" onChange={changed}/>);
  const input=host.querySelector('input[type="file"]');
  for(const file of [new File(['<script>'],'proof.html',{type:'text/html'}),new File([new Uint8Array(5*1024*1024+1)],'large.pdf',{type:'application/pdf'})]){
    await act(async()=>{Object.defineProperty(input,'files',{configurable:true,value:[file]});input.dispatchEvent(new Event('change',{bubbles:true}));});
  }
  expect(api.uploadCustomerReceipt).not.toHaveBeenCalled();expect(changed).not.toHaveBeenCalled();expect(host.querySelector('[role="alert"]').textContent).toContain('5 ميغابايت');
});
