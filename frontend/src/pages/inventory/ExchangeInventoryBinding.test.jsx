import React,{act} from 'react';
import {createRoot} from 'react-dom/client';
import ExchangeInventoryBinding from './ExchangeInventoryBinding';
import {loadExchangeInventoryContext,bindExchangeInventoryReplacement} from '../../services/exchangeInventory';

jest.mock('../../services/exchangeInventory',()=>({loadExchangeInventoryContext:jest.fn(),bindExchangeInventoryReplacement:jest.fn()}));
jest.mock('../operational/api',()=>({messageFor:error=>error.response?.data?.detail?.message||'تعذر طلب مخزون الاستبدال'}));
const scope='a'.repeat(64),caseRevision='b'.repeat(64),caseId='case1';
const candidate={order_number:'200',source_revision:7,items:[{source_line_id:'source-line',quantity:2,product_id:'replacement-product',variant_id:'silver',matching_original_item_ids:['original-line']}]};
const context=(patch={})=>({schema_version:1,read_only:true,enabled:true,session_scope:scope,
  capabilities:{view:true,bind:true},case_revision:caseRevision,
  mapping_limits:{one_original_item_per_source_line:true,requires_equal_case_units:true,supports_many_to_many:false},
  case:{case_id:caseId,original_order_number:'100',items:[{original_item_id:'original-line',quantity:2,product_id:'original-product'}]},
  candidate:null,link:null,inbound:{state:'no_linked_return_case',restocked_quantity:null},outbound:{state:'not_linked',reserved_quantity:null,issued_quantity:null},...patch});
const receipt=body=>({schema_version:1,linked:true,duplicate:false,link:{case_id:caseId,request_id:body.request_id,
  replacement_order_number:body.replacement_order_number,source_revision:body.expected_source_revision,return_case_id:body.return_case_id,
  lines:body.lines.map(row=>({...row,order_item_id:'canonical-line',product_id:'replacement-product',variant_id:'silver'}))}});
let host,root;const originalCrypto=Object.getOwnPropertyDescriptor(globalThis,'crypto');
beforeEach(()=>{
  global.IS_REACT_ACT_ENVIRONMENT=true;localStorage.clear();jest.resetAllMocks();
  Object.defineProperty(globalThis,'crypto',{configurable:true,value:require('crypto').webcrypto});
  Object.defineProperty(document,'visibilityState',{configurable:true,value:'visible'});
  host=document.createElement('div');document.body.appendChild(host);root=createRoot(host);
  loadExchangeInventoryContext.mockImplementation((id,number)=>Promise.resolve(context({candidate:number?candidate:null,capabilities:{view:true,bind:!!number}})));
  bindExchangeInventoryReplacement.mockImplementation((id,body)=>Promise.resolve(receipt(body)));
});
afterEach(async()=>{await act(async()=>root.unmount());host.remove();delete document.visibilityState;if(originalCrypto)Object.defineProperty(globalThis,'crypto',originalCrypto);else delete globalThis.crypto;});
const render=(props={})=>act(async()=>root.render(<ExchangeInventoryBinding caseId={caseId} sessionScope={scope} onClose={()=>{}} {...props}/>));
const input=async(label,value)=>act(async()=>{const field=[...host.querySelectorAll('.op-field')].find(node=>node.querySelector('span')?.textContent===label).querySelector('input,select');Object.getOwnPropertyDescriptor(field.tagName==='SELECT'?HTMLSelectElement.prototype:HTMLInputElement.prototype,'value').set.call(field,value);field.dispatchEvent(new Event(field.tagName==='SELECT'?'change':'input',{bubbles:true}));});
const button=label=>[...host.querySelectorAll('button')].find(node=>node.textContent===label);
const click=label=>act(async()=>button(label).click());
async function choose(){
  await input('رقم طلب البدل القائم','200');
  await act(async()=>host.querySelector('form').dispatchEvent(new Event('submit',{bubbles:true,cancelable:true})));
  await act(async()=>host.querySelector('[aria-label="اختيار سطر البدل source-line"]').click());
}

test('GET entry separates inventory evidence from financial purchase or shipping status',async()=>{
  await render();
  expect(loadExchangeInventoryContext).toHaveBeenCalledTimes(1);
  expect(bindExchangeInventoryReplacement).not.toHaveBeenCalled();
  expect(host.textContent).toContain('شراء البديل أو تأكيد الشحنة في السجل المالي لا يثبت');
  expect(host.textContent).toContain('لا توجد حالة مرتجع مربوطة');
  expect(host.textContent).toContain('خروج البدل');
});

test('default-off and view-only contexts expose no binding write controls',async()=>{
  loadExchangeInventoryContext.mockResolvedValue(context({enabled:false,capabilities:{view:true,bind:false}}));
  await render();
  expect(button('قراءة طلب البدل القائم')).toBeUndefined();
  expect(button('ربط طلب البدل القائم')).toBeUndefined();
  expect(bindExchangeInventoryReplacement).not.toHaveBeenCalled();
});

test('owner explicitly reads existing source lines then binds their exact revision, IDs and quantity',async()=>{
  await render();await choose();
  expect(bindExchangeInventoryReplacement).not.toHaveBeenCalled();
  await input('معرف حالة المرتجع القائمة إن وجدت','existing-return');
  await click('ربط طلب البدل القائم');
  expect(bindExchangeInventoryReplacement).toHaveBeenCalledTimes(1);
  const [id,body]=bindExchangeInventoryReplacement.mock.calls[0];
  expect(id).toBe(caseId);expect(body).toEqual({request_id:expect.stringMatching(/^[a-f0-9-]{36}$/),expected_session_scope:scope,
    expected_case_revision:caseRevision,replacement_order_number:'200',expected_source_revision:7,
    lines:[{original_item_id:'original-line',source_line_id:'source-line',quantity:2}],return_case_id:'existing-return'});
  expect(localStorage.length).toBe(0);
});

test('source quantities are read-only and missing explicit line selection cannot send a binding',async()=>{
  await render();await input('رقم طلب البدل القائم','200');await act(async()=>host.querySelector('form').dispatchEvent(new Event('submit',{bubbles:true,cancelable:true})));
  await click('ربط طلب البدل القائم');expect(bindExchangeInventoryReplacement).not.toHaveBeenCalled();
  await act(async()=>host.querySelector('[aria-label="اختيار سطر البدل source-line"]').click());
  const quantity=[...host.querySelectorAll('.op-field')].find(node=>node.querySelector('span')?.textContent==='كمية البدل source-line').querySelector('input');
  expect(quantity.readOnly).toBe(true);expect(quantity.value).toBe('2');
});

test('unknown response preserves one immutable UUID and retries the same body after remount',async()=>{
  await render();await choose();bindExchangeInventoryReplacement.mockRejectedValueOnce(new Error('connection lost'));
  await click('ربط طلب البدل القائم');const original=bindExchangeInventoryReplacement.mock.calls[0][1];
  expect(localStorage.length).toBe(1);
  await act(async()=>root.render(<div/>));await render();
  await click('إعادة محاولة الربط المحفوظ');
  expect(bindExchangeInventoryReplacement.mock.calls[1][1]).toEqual(original);expect(localStorage.length).toBe(0);
});

test('definite not-applied source rejection allows a fresh reviewed attempt',async()=>{
  await render();await choose();bindExchangeInventoryReplacement.mockRejectedValueOnce({response:{status:409,data:{detail:{not_applied:true,message:'تغيرت نسخة طلب البدل'}}}});
  await click('ربط طلب البدل القائم');expect(localStorage.length).toBe(0);
  expect(host.textContent).toContain('تغيرت نسخة طلب البدل');
  const first=bindExchangeInventoryReplacement.mock.calls[0][1];expect(button('ربط طلب البدل القائم')).toBeUndefined();
  await click('إعادة قراءة حالة المخزون');await act(async()=>host.querySelector('[aria-label="اختيار سطر البدل source-line"]').click());await click('ربط طلب البدل القائم');
  expect(bindExchangeInventoryReplacement.mock.calls[1][1].request_id).not.toBe(first.request_id);
});

test('readback of the exact persisted link reconciles a lost acknowledgement without another POST',async()=>{
  await render();await choose();bindExchangeInventoryReplacement.mockRejectedValueOnce(new Error('lost ack'));
  await click('ربط طلب البدل القائم');const body=bindExchangeInventoryReplacement.mock.calls[0][1];
  loadExchangeInventoryContext.mockResolvedValue(context({link:receipt(body).link,capabilities:{view:true,bind:false}}));
  await click('التحقق من نتيجة الربط');
  expect(bindExchangeInventoryReplacement).toHaveBeenCalledTimes(1);expect(localStorage.length).toBe(0);
  expect(host.textContent).toContain('ثبت الربط من قراءة أصله المحفوظ');
});

test('malformed success is kept pending and never relabelled linked',async()=>{
  await render();await choose();bindExchangeInventoryReplacement.mockResolvedValueOnce({schema_version:1,linked:true,link:{replacement_order_number:'other'}});
  await click('ربط طلب البدل القائم');
  expect(localStorage.length).toBe(1);expect(host.textContent).toContain('وصل رد غير كافٍ لإثبات الربط');
});

test('scope mismatch cannot expose candidate or binding form',async()=>{
  loadExchangeInventoryContext.mockResolvedValue(context({session_scope:'c'.repeat(64),candidate}));
  await render();
  expect(host.textContent).toContain('تعذر التحقق من حالة مخزون الاستبدال');
  expect(button('ربط طلب البدل القائم')).toBeUndefined();expect(bindExchangeInventoryReplacement).not.toHaveBeenCalled();
});

test('a hidden page does not begin a source read or any binding',async()=>{
  Object.defineProperty(document,'visibilityState',{configurable:true,value:'hidden'});
  await render();expect(loadExchangeInventoryContext).not.toHaveBeenCalled();expect(bindExchangeInventoryReplacement).not.toHaveBeenCalled();
});

test('unavailable browser UUID support stops before persistence or POST',async()=>{
  Object.defineProperty(globalThis,'crypto',{configurable:true,value:undefined});
  await render();await choose();await click('ربط طلب البدل القائم');
  expect(bindExchangeInventoryReplacement).not.toHaveBeenCalled();expect(localStorage.length).toBe(0);
  expect(host.textContent).toContain('تعذر إنشاء معرف الربط');
});

test('an aggregate mismatch requires changing the actual source order, not local quantity substitution',async()=>{
  loadExchangeInventoryContext.mockImplementation((id,number)=>Promise.resolve(context({candidate:number?{...candidate,items:[{...candidate.items[0],quantity:3}]}:null})));
  await render();await choose();await click('ربط طلب البدل القائم');
  expect(bindExchangeInventoryReplacement).not.toHaveBeenCalled();expect(localStorage.length).toBe(0);
  expect(host.textContent).toContain('إجمالي البدل يتجاوز كمية السطر الأصلي');
});

test('StrictMode setup still completes a binding and releases its busy state',async()=>{
  await act(async()=>root.render(<React.StrictMode><ExchangeInventoryBinding caseId={caseId} sessionScope={scope} onClose={()=>{}}/></React.StrictMode>));
  await choose();await click('ربط طلب البدل القائم');
  expect(bindExchangeInventoryReplacement).toHaveBeenCalledTimes(1);
  expect(host.textContent).toContain('ثبت ربط طلب البدل القائم');
  expect(button('إغلاق متابعة المخزون').disabled).toBe(false);
});

test('component consumption stays distinct from shipment and unknown inbound is not shown as zero',async()=>{
  loadExchangeInventoryContext.mockResolvedValue(context({outbound:{state:'components_consumed',reserved_quantity:null,issued_quantity:null,component_reserved_units:0,component_consumed_units:2},
    inbound:{state:'no_linked_return_case',restocked_quantity:0}}));
  await render();
  expect(host.textContent).toContain('استهلاك المكونات لا يثبت تسليم الطرد للشحن');
  const inbound=[...host.querySelectorAll('dl div')].find(node=>node.querySelector('dt').textContent==='دخول المرتجع');
  expect(inbound.textContent).toContain('إعادة التخزين غير مثبت');
});

test('malformed stored link is rejected before rendering a false existing binding',async()=>{
  loadExchangeInventoryContext.mockResolvedValue(context({link:{case_id:caseId,replacement_order_number:'200',lines:{bad:'shape'}}}));
  await render();
  expect(host.textContent).toContain('تعذر التحقق من أصل الربط المحفوظ');
  expect(host.textContent).not.toContain('طلب البدل المربوط:');
});

test('mapping limits are clear before linking and do not claim different-count or many-to-many support',async()=>{
  await render();
  expect(host.textContent).toContain('يشمل الربط كامل وحدات الحالة، ويرتبط كل بند بديل ببند أصلي واحد');
  expect(host.textContent).toContain('اختلاف عدد الوحدات أو دمج عدة بنود أصلية في بند بديل واحد يحتاج مراجعة مستقلة');
  expect(bindExchangeInventoryReplacement).not.toHaveBeenCalled();
});

test('pending current source reconciliation renders unknown quantities instead of zero or old hold proof',async()=>{
  loadExchangeInventoryContext.mockResolvedValue(context({outbound:{state:'awaiting_source_reconciliation',reserved_quantity:null,issued_quantity:null}}));
  await render();
  const outbound=[...host.querySelectorAll('dl div')].find(node=>node.querySelector('dt').textContent==='خروج البدل');
  expect(outbound.textContent).toContain('بانتظار مطابقة بيانات الطلب الحالية');
  expect(outbound.textContent).toContain('المحجوز غير مثبت · المصروف غير مثبت');
  expect(outbound.textContent).not.toContain('0');
});

test('an unsupported mapping contract cannot expose a binding action',async()=>{
  loadExchangeInventoryContext.mockResolvedValue(context({mapping_limits:{supports_many_to_many:true}}));
  await render();
  expect(host.textContent).toContain('تعذر التحقق من حدود ربط أسطر الاستبدال');
  expect(button('ربط طلب البدل القائم')).toBeUndefined();expect(bindExchangeInventoryReplacement).not.toHaveBeenCalled();
});
