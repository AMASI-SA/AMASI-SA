import React,{act} from 'react';
import {createRoot} from 'react-dom/client';
import InventoryIntegrityView from './InventoryIntegrityView';
import {loadInventoryIntegrity} from '../../services/inventoryIntegrity';

jest.mock('../../services/inventoryIntegrity',()=>({loadInventoryIntegrity:jest.fn()}));
jest.mock('../operational/api',()=>({messageFor:()=> 'تعذر قراءة المراجعة'}));

const response=(number='100')=>({schema_version:'inventory-integrity-v1',read_only:true,stock_write_performed:false,
  window_complete:true,history_window_complete:true,next_cursor:null,observed_at:'2027-01-01T12:00:00+00:00',inventory_revision:7,
  orders:[{order_number:number,state:'partial',source_revision:4,evaluated_revision:3,source_current:false,
    evaluated_at:'2027-01-01T11:59:00+00:00',queue:{state:'retry'},findings:['inventory_source_revision_unverified'],
    shortages:[{line_key:'line',requested_quantity:4,reserved_quantity:2,issued_quantity:1,missing_quantity:1}],
    holds:[{id:'hold',line_key:'line',state:'active',kind:'product',allocations:[{location_id:'loc',lot_id:'lot',product_id:'product',quantity:2}]}]}],
  balances:[{id:'a',unit:'piece',physical:100,reserved:2,held:0,available:98},{id:'b',unit:'gram',physical:10,reserved:0,held:10,available:0}],
  movements:[{id:'event',event_type:'inventory_reserved',occurred_at:'2027-01-01T12:00:00+00:00',order_number:number,reservation_id:'hold',location_id:'loc',quantity:2}],
  correction_preview:[{order_number:number,action:'review_original_issue_history',blocked:true,existing_reservation_ids:['hold'],evidence_hash:'a'.repeat(64)}],
  summary:{orders_observed:1,orders_with_findings:1,shortage_lines:1,queue_pending:1},
  slo:{target_seconds:10,reconciliation_interval_seconds:300,measured_orders:0,over_target_orders:0,unmeasured_orders:1}});

let root,host;
beforeEach(()=>{
  global.IS_REACT_ACT_ENVIRONMENT=true;
  host=document.createElement('div');document.body.appendChild(host);root=createRoot(host);
  loadInventoryIntegrity.mockResolvedValue(response());
});
afterEach(async()=>{await act(async()=>root.unmount());host.remove();jest.clearAllMocks();});
const render=props=>act(async()=>root.render(<InventoryIntegrityView allowed scope="owner" {...props}/>));
const button=label=>[...host.querySelectorAll('button')].find(node=>node.textContent===label);

test('reads on explicit entry and shows source mismatch, quantities by unit, errors and correction preview only',async()=>{
  await render();
  expect(loadInventoryIntegrity).toHaveBeenCalledTimes(1);
  expect(loadInventoryIntegrity.mock.calls[0][0]).toEqual({});
  expect(host.textContent).toContain('يلزم تقييم نسخة الطلب الحالية');
  expect(host.textContent).toContain('الأرصدة حسب وحدة القياس');
  expect(host.textContent).toContain('قطعة');expect(host.textContent).toContain('جرام');
  expect(host.textContent).toContain('لا تغيّر رصيدًا أو حجزًا');
  expect(host.textContent).toContain('الدليل غير كافٍ للتنفيذ');
  expect([...host.querySelectorAll('button')].some(node=>/تطبيق|تنفيذ|ترحيل/.test(node.textContent))).toBe(false);
  await act(async()=>host.querySelector('[aria-label="تفاصيل حجز 100"]').click());
  expect(host.textContent).toContain('الحجوزات الأصلية للطلب');
  expect(host.textContent).toContain('hold');expect(host.textContent).toContain('lot');
  expect(host.textContent).toContain('الناقص');
});

test('denies non-owner display without issuing a request',async()=>{
  await render({allowed:false});
  expect(loadInventoryIntegrity).not.toHaveBeenCalled();
  expect(host.textContent).toContain('متاحة للمالك فقط');
});

test('search is a GET parameter only after form submission and refresh is user-owned',async()=>{
  await render();
  const input=host.querySelector('input');
  await act(async()=>{
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(input,'1234');
    input.dispatchEvent(new Event('input',{bubbles:true}));
  });
  expect(loadInventoryIntegrity).toHaveBeenCalledTimes(1);
  await act(async()=>host.querySelector('form').dispatchEvent(new Event('submit',{bubbles:true,cancelable:true})));
  expect(loadInventoryIntegrity.mock.calls[1][0]).toEqual({order_number:'1234'});
  await act(async()=>button('تحديث المراجعة').click());
  expect(loadInventoryIntegrity.mock.calls[2][0]).toEqual({order_number:'1234'});
});

test('incomplete page and movement window stay explicit and pagination uses the returned cursor',async()=>{
  loadInventoryIntegrity.mockResolvedValueOnce({...response(),window_complete:false,history_window_complete:false,next_cursor:'server-cursor'});
  await render();
  expect(host.textContent).toContain('لا تمثل مراجعة جميع الطلبات');
  expect(host.textContent).toContain('التصحيحات التاريخية تحتاج سجلًا كاملًا');
  await act(async()=>button('الطلبات التالية').click());
  expect(loadInventoryIntegrity.mock.calls[1][0]).toEqual({cursor:'server-cursor'});
});

test('an unknown balance remains unavailable instead of being added as zero',async()=>{
  loadInventoryIntegrity.mockResolvedValue({...response(),balances:[{unit:'piece',physical:100,reserved:null,held:null,available:null}]});
  await render();
  const balances=[...host.querySelectorAll('section')].find(node=>node.querySelector('h2')?.textContent==='الأرصدة حسب وحدة القياس');
  expect(balances.querySelectorAll('td')[1].textContent).toBe('غير متاح');
  expect(balances.querySelectorAll('td')[3].textContent).toBe('غير متاح');
});

test('malformed write-capable response is rejected without rendering a false stock result',async()=>{
  loadInventoryIntegrity.mockResolvedValue({...response(),stock_write_performed:true});
  await render();
  expect(host.textContent).toContain('تعذر قراءة المراجعة');
  expect(host.textContent).not.toContain('معاينة مراجعة التصحيحات السابقة');
});

test('response from an old owner scope cannot replace the new scope',async()=>{
  let finish;
  loadInventoryIntegrity.mockReturnValueOnce(new Promise(resolve=>{finish=resolve;}));
  loadInventoryIntegrity.mockResolvedValueOnce(response('200'));
  await render();
  await render({scope:'other-owner'});
  await act(async()=>finish(response('100')));
  expect(loadInventoryIntegrity).toHaveBeenCalledTimes(2);
  expect(host.querySelector('[aria-label="تفاصيل حجز 100"]')).toBeNull();
  expect(host.querySelector('[aria-label="تفاصيل حجز 200"]')).not.toBeNull();
});

test('commit-based timing stays separate from actual order arrival timing',async()=>{
  const data=response();
  data.slo={...data.slo,canonical_commit_measured_orders:1};
  loadInventoryIntegrity.mockResolvedValue(data);
  await render();
  expect(host.textContent).toContain('قياسات تبدأ من حفظ الطلب؛ لا تثبت زمن الحجز من وصوله');
});

test('stale partial Salla observation displays explicit gaps and has no correction action',async()=>{
  const data=response();
  data.salla_observation={status:'partial',current_at_read:false,scope_complete:false,difference_rows:1,
    comparisons:[{salla_product_id:'11',salla_branch_id:'1',native_available:8,salla_quantity:10,difference:2}],
    issues:[{code:'inventory_observation_kit_parent_coverage_unverified'}]};
  loadInventoryIntegrity.mockResolvedValue(data);
  await render();
  expect(host.textContent).toContain('لا تعتمد هذه المقارنة كرصيد حالي');
  expect(host.textContent).toContain('التغطية جزئية');
  expect(host.textContent).toContain('لا تخصم رصيدًا ولا ترسل تصحيحًا إلى سلة');
});
