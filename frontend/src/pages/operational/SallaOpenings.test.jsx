import React,{act} from 'react';
import {createRoot} from 'react-dom/client';
import SallaOpenings from './SallaOpenings';
import {operationalApi as api} from './api';

jest.mock('react-router-dom',()=>({Link:({children,to})=><a href={to}>{children}</a>}));
jest.mock('../../services/mezanProductsV2',()=>({syncProductsV2:jest.fn()}));
jest.mock('./api',()=>({messageFor:()=> 'تعذر التحقق',operationalApi:{
  sallaReview:jest.fn(),inventoryAvailability:jest.fn(),sallaDecision:jest.fn(),sallaCheck:jest.fn(),
  inventoryOptionRoles:jest.fn(),saveInventoryOptionRoles:jest.fn(),previewStandaloneInventory:jest.fn(),saveStandaloneInventory:jest.fn()
}}));

const initialRoles={name:'customization',engraving:'physical',gift:'customization',card:'customization',notes:'customization'};
const updatedRoles={name:'customization',engraving:'customization',gift:'informational',card:'informational',notes:'informational'};
const token='salla-opening-'+ 'a'.repeat(64);
const roleFields=[
  {id:'name',name:'الاسم',type:'text',required:false,values:[]},
  {id:'engraving',name:'لون حفر',type:'radio',required:true,values:[{id:'black',name:'أسود'},{id:'white',name:'أبيض'}]},
  {id:'gift',name:'كرت الإهداء',type:'radio',required:true,values:[{id:'yes',name:'نعم'},{id:'no',name:'لا'}]},
  {id:'card',name:'نص الكرت',type:'text',required:false,values:[],visibility_rules:[{option_id:'gift',value_id:'yes',operator:'='}]},
  {id:'notes',name:'ملاحظات',type:'text',required:false,values:[]}
];
const definition=(roles=initialRoles,revision=0)=>({id:'mpv2_1501842963',kind:'product',sku:'AMS10002',name:'سلسال الأقحوان',
  configuration_contract_version:2,inventory_option_policy_revision:revision,configuration_issues:[],selection_combinations:[],
  options:roleFields.map(o=>({...o,inventory_role:roles[o.id],defer_allowed:roles[o.id]==='customization',stock_identity:false})),
  salla_counts:[{opening:token,variant:'',label:'إجمالي المنتج',quantity:135,initial:135,choices:{},cost:'10'}]});
const product=(physical=false,roles,revision)=>({...definition(roles,revision),
  classification:{physical,provider_id:'1501842963',revision:physical?1:0}});
const catalog=p=>({products:[p],locations:[{id:'test-location',warehouse_name:'مختبر',name:'خانة تجريبية'}],writer_disabled:false});
const policy=(roles=initialRoles,revision=0)=>({product_id:'mpv2_1501842963',revision,catalog_fingerprint:'catalog-key',
  roles,options:definition(roles,revision).options,product:definition(roles,revision)});

let host,root;
const findButton=(label,scope=host)=>[...scope.querySelectorAll('button')].find(b=>b.textContent===label);
const click=async label=>act(async()=>{findButton(label).click()});
const select=async(element,value)=>act(async()=>{
  Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype,'value').set.call(element,value);
  element.dispatchEvent(new Event('change',{bubbles:true}));
});
const render=async()=>act(async()=>root.render(<SallaOpenings/>));
const dialog=()=>host.querySelector('dialog');
beforeEach(()=>{
  global.IS_REACT_ACT_ENVIRONMENT=true;jest.resetAllMocks();
  HTMLDialogElement.prototype.showModal=function(){this.setAttribute('open','');};
  HTMLDialogElement.prototype.close=function(){this.removeAttribute('open');};
  host=document.createElement('div');document.body.appendChild(host);root=createRoot(host);
  api.sallaReview.mockResolvedValue(catalog(product()));
  api.inventoryAvailability.mockResolvedValue({items:[],source:'warehouse_locations',read_only:true});
  api.sallaDecision.mockImplementation(async()=>{api.sallaReview.mockResolvedValue(catalog(product(true)));return {ok:true,physical:true,revision:1};});
  api.sallaCheck.mockResolvedValue({initial:135,cost:'10'});
  api.inventoryOptionRoles.mockResolvedValue(policy());
  api.saveInventoryOptionRoles.mockResolvedValue(policy(updatedRoles,1));
  api.previewStandaloneInventory.mockResolvedValue({preview_hash:'tested-hash',writer_disabled:false,fulfillment_eligible:false});
  api.saveStandaloneInventory.mockResolvedValue({status:'approved'});
});
afterEach(async()=>{await act(async()=>root.unmount());host.remove();});

test('explicitly classify physical, then use existing owner role editor for engraving and gifts before approving exact stock',async()=>{
  await render();await click('تصنيف كسلعة فعلية ومراجعة');
  expect(api.sallaDecision).not.toHaveBeenCalled();
  expect(api.sallaCheck).not.toHaveBeenCalled();
  await click('تأكيد التصنيف كسلعة فعلية');
  expect(api.sallaDecision).toHaveBeenCalledWith({product:'mpv2_1501842963',provider_id:'1501842963',physical:true,revision:0});
  expect(api.sallaCheck).toHaveBeenCalledWith({product:'mpv2_1501842963',opening:token});
  expect(dialog().textContent).toContain('مراجعة الرصيد الافتتاحي');
  expect(api.saveStandaloneInventory).not.toHaveBeenCalled();
  expect(dialog().textContent).toContain('1350.00');
  expect(dialog().querySelector('[aria-label="الاسم: يُحدد لاحقًا"]').checked).toBe(true);
  await select(dialog().querySelector('select'),'test-location');
  // The selected shelf alone cannot substitute a required engraving color.
  await click('معاينة الاعتماد');
  expect(api.previewStandaloneInventory).not.toHaveBeenCalled();
  await click('تصنيف الخيارات');
  expect(findButton('معاينة الاعتماد').disabled).toBe(true);
  for(const [name,role] of [['لون حفر','customization'],['كرت الإهداء','informational'],['نص الكرت','informational'],['ملاحظات','informational']])
    await select(dialog().querySelector('[aria-label="تصنيف '+name+'"]'),role);
  await click('حفظ التصنيف');
  expect(api.saveInventoryOptionRoles).toHaveBeenCalledWith('mpv2_1501842963',{
    expected_revision:0,catalog_fingerprint:'catalog-key',roles:updatedRoles});
  expect(dialog().textContent).toContain('بقي الموقع والتكلفة');
  expect(dialog().querySelector('[aria-label="لون حفر: يُحدد عند طلب العميل"]').checked).toBe(true);
  await click('معاينة الاعتماد');
  expect(api.previewStandaloneInventory).toHaveBeenCalledWith({request_id:token,lines:[{
    kind:'product',item_id:'mpv2_1501842963',location_id:'test-location',quantity:135,unit_cost:'10.00',
    inventory_option_policy_revision:1,purchase_configuration:{state:'raw',selections:[],inputs:[],deferred_option_ids:['name','engraving']}
  }]});
  expect(api.saveStandaloneInventory).not.toHaveBeenCalled();
  await click('تأكيد اعتماد الرصيد');
  expect(api.sallaCheck).toHaveBeenCalledTimes(2);
  expect(api.saveStandaloneInventory).toHaveBeenCalledTimes(1);
  expect(api.saveStandaloneInventory.mock.calls[0][0]).toEqual({...api.previewStandaloneInventory.mock.calls[0][0],preview_hash:'tested-hash'});
});

test('classification failure does not start a receipt',async()=>{
  api.sallaDecision.mockRejectedValueOnce(new Error('no confirmation'));
  await render();await click('تصنيف كسلعة فعلية ومراجعة');await click('تأكيد التصنيف كسلعة فعلية');
  expect(dialog().textContent).toContain('no confirmation');
  expect(api.sallaCheck).not.toHaveBeenCalled();
  expect(api.previewStandaloneInventory).not.toHaveBeenCalled();
  expect(api.saveStandaloneInventory).not.toHaveBeenCalled();
});

test('missing storage location cannot approve after classification',async()=>{
  api.sallaDecision.mockImplementation(async()=>{api.sallaReview.mockResolvedValue({...catalog(product(true)),locations:[]});return {ok:true,physical:true};});
  await render();await click('تصنيف كسلعة فعلية ومراجعة');await click('تأكيد التصنيف كسلعة فعلية');
  expect(findButton('معاينة الاعتماد').disabled).toBe(true);
  expect(api.saveStandaloneInventory).not.toHaveBeenCalled();
});


test('a failed live count check after successful classification keeps the catalogue and never prepares a receipt',async()=>{
  api.sallaCheck.mockRejectedValueOnce(new Error('provider changed'));
  await render();await click('تصنيف كسلعة فعلية ومراجعة');await click('تأكيد التصنيف كسلعة فعلية');
  expect(dialog()).toBeNull();
  expect(host.textContent).toContain('تعذر التحقق');
  expect(host.textContent).toContain('سلعة فعلية في ميزان');
  expect(findButton('مراجعة')).toBeTruthy();
  expect(api.previewStandaloneInventory).not.toHaveBeenCalled();
  expect(api.saveStandaloneInventory).not.toHaveBeenCalled();
});
