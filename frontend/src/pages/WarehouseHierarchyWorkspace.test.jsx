import React,{act} from 'react';
import {createRoot} from 'react-dom/client';
import WarehouseHierarchyWorkspace,{cabinetLocationLabel,compactWarehouseLocation} from './WarehouseHierarchyWorkspace';
import api from '../lib/api';
import {toast} from 'sonner';

jest.mock('../lib/api',()=>({__esModule:true,default:{get:jest.fn(),post:jest.fn()}}));
jest.mock('sonner',()=>({toast:{error:jest.fn(),success:jest.fn(),warning:jest.fn()}}));
jest.mock('../components/inventory/suite/InventorySuiteFrame',()=>({
  __esModule:true,default:({children})=><div>{children}</div>,
  InventoryPageHeader:({title,description,children})=><header><h1>{title}</h1><p>{description}</p>{children}</header>,
  InventorySheet:({open,title,description,children,footer,onClose})=>open?<section role="dialog" aria-label={title}><h2>{title}</h2><p>{description}</p><button type="button" aria-label="إغلاق" onClick={onClose}>إغلاق</button>{children}{footer}</section>:null,
}));

let host,root,branches,sections,locationRows,downloaded,anchorClick,open;
const PDF_PATH='/warehouse-locations-v2/cabinets/cab-1/labels.pdf';
const pdfBlob=()=>new Blob(['%PDF-1.4\nsynthetic cabinet pack'],{type:'application/pdf'});
async function preparePack(){await act(async()=>{button('تحميل ملصقات الدولاب PDF').click();await new Promise(resolve=>setTimeout(resolve,25));});}
function defineNavigator(name,value){Object.defineProperty(navigator,name,{configurable:true,value});}
const cabinet={id:'cab-1',name:'دولاب الملابس',cabinet_number:1,code:'S01-C01',length:4,width:6,total_locations:24,purpose:'permanent_storage',location_numbering:'cabinet-row-slot'};
const catalog={default_country:'السعودية',default_city:'الرياض',countries:[{name:'السعودية',default_city:'الرياض',cities:['الرياض','جدة']},{name:'الإمارات',default_city:'دبي',cities:['دبي','أبوظبي']}]};
const buttons=(text,scope=host)=>[...scope.querySelectorAll('button')].filter(button=>button.textContent.includes(text));
const button=(text,scope=host)=>buttons(text,scope)[0];
const field=(label,scope=host)=>[...scope.querySelectorAll('label')].find(node=>node.firstElementChild?.textContent===label)?.querySelector('input,select');
async function change(node,value){await act(async()=>{const prototype=node.tagName==='SELECT'?HTMLSelectElement.prototype:HTMLInputElement.prototype;Object.getOwnPropertyDescriptor(prototype,'value').set.call(node,value);node.dispatchEvent(new Event(node.tagName==='SELECT'?'change':'input',{bubbles:true}));});}
async function click(node){await act(async()=>node.click());}
async function submit(id){await act(async()=>host.querySelector('#'+id).dispatchEvent(new Event('submit',{bubbles:true,cancelable:true})));}
async function render(mode=null){await act(async()=>root.render(<WarehouseHierarchyWorkspace accessMode={mode}/>));}

beforeEach(()=>{
  downloaded=[];
  Object.defineProperty(URL,'createObjectURL',{configurable:true,value:jest.fn(()=> 'blob:pack')});
  Object.defineProperty(URL,'revokeObjectURL',{configurable:true,value:jest.fn()});
  anchorClick=jest.spyOn(HTMLAnchorElement.prototype,'click').mockImplementation(function(){downloaded.push({name:this.download,href:this.href});});
  open=jest.spyOn(window,'open').mockImplementation(()=>{throw Error('popup not allowed');});
  defineNavigator('canShare',undefined);defineNavigator('share',undefined);
  global.IS_REACT_ACT_ENVIRONMENT=true;host=document.createElement('div');document.body.appendChild(host);root=createRoot(host);
  branches=[{id:'wh-1',name:'فرع الرياض',code:'WH01',city:'الرياض',country:'السعودية',location_numbering:'cabinet-row-slot'}];
  sections=[{id:'sec-1',warehouse_id:'wh-1',name:'قسم التخزين',code:'S01',section_number:1,capabilities:['cabinets'],cabinet_count:1,cabinets:[{...cabinet}]}];
  locationRows=Array.from({length:24},(_,index)=>({id:'loc-'+index,number:index+1,row:Math.floor(index/6)+1,column:index%6+1,code:'WH01-S01-C01-'+String(index+1).padStart(3,'0'),barcode_value:'WH01-S01-C01-'+String(index+1).padStart(3,'0'),state:index===16?'disabled':index===8?'occupied':'empty',occupancy:index===8?{items:[{product_id:'product-real-1',product_name:'بلوفر من الخدمة',sku:'NATIVE-SKU-14',quantity:2,unit:'piece',preparation_state:'ready_complete'}]}:null}));
  api.get.mockImplementation(async(path)=>({data:path===PDF_PATH?pdfBlob():path==='/warehouse-locations/warehouses'?{items:branches}:path==='/warehouse-locations-v2/catalog'?catalog:path==='/warehouse-locations-v2/section-capabilities'?{items:[{value:'cabinets',label:'دواليب وخانات'},{value:'quality_control',label:'فحص جودة'}],recommended:{storage:['cabinets'],shipping:['cabinets','packing','shipping_labeling']}}:path==='/warehouse-locations/locations'?{items:locationRows}:path.endsWith('/sections')?{items:sections}:{} }));
  api.post.mockReset();
});
afterEach(async()=>{await act(async()=>root.unmount());host.remove();anchorClick.mockRestore();open.mockRestore();delete navigator.share;delete navigator.canShare;jest.clearAllMocks();});

test('compact shelf/bin presentation does not alter native location and scanner identity',()=>{
  expect(cabinetLocationLabel(cabinet,8)).toBe('1-2-3');expect(compactWarehouseLocation(cabinet,8)).toBe('د1 / ر2 / خ3');
  expect(cabinetLocationLabel({...cabinet,location_numbering:'legacy'},8)).toBe('009');expect(compactWarehouseLocation({...cabinet,location_numbering:'legacy'},8)).toBe('009');
});

test('real hierarchy and occupancy readers drive selectable compact map, search, list and details',async()=>{
  await render();expect(api.get).toHaveBeenCalledWith('/warehouse-locations-v2/warehouses/wh-1/sections');expect(api.get).toHaveBeenCalledWith('/warehouse-locations/locations',{params:{cabinet_id:'cab-1',limit:1000}});
  expect(host.querySelectorAll('.mz-wh-bin')).toHaveLength(24);expect(host.querySelectorAll('.mz-wh-shelf')).toHaveLength(4);
  await change(host.querySelector('[aria-label="بحث خانات المستودع"]'),'NATIVE-SKU-14');expect(host.querySelectorAll('.mz-wh-bin')).toHaveLength(1);await click(host.querySelector('.mz-wh-bin'));
  expect(host.querySelector('[aria-label="تفاصيل الخانة المحددة"]').textContent).toContain('د1 / ر2 / خ3');expect(host.textContent).toContain('بلوفر من الخدمة');expect(host.textContent).toContain('WH01-S01-C01-009');
  await click(button('قائمة'));expect(host.querySelectorAll('.mz-wh-bin-list button')).toHaveLength(1);expect(api.post).not.toHaveBeenCalled();
});

test('one bin shows independent products and quantities and is searchable by their SKU or specification',async()=>{
  locationRows[8]={...locationRows[8],occupancy_known:true,distinct_product_count:2,product_piece_count:86,
    occupancy:{total_quantity:86,items:[
      {receipt_id:'lot-a',product_id:'p-a',product_name:'سلسال',sku:'AMS10012',quantity:41,unit:'piece'},
      {receipt_id:'lot-b',product_id:'p-b',product_name:'إسوارة',sku:'AMS10015',quantity:45,unit:'piece',specifications:{اللون:'فضي'}}
    ]}};
  await render();
  await change(host.querySelector('[aria-label="بحث خانات المستودع"]'),'AMS10015');
  expect(host.querySelectorAll('.mz-wh-bin')).toHaveLength(1);
  await click(host.querySelector('.mz-wh-bin'));
  const details=host.querySelector('[aria-label="تفاصيل الخانة المحددة"]');
  expect(details.textContent).toContain('المنتجات: 2 · القطع: 86');
  expect(details.textContent).toContain('41 قطعة');
  expect(details.textContent).toContain('45 قطعة');
  await change(host.querySelector('[aria-label="بحث خانات المستودع"]'),'فضي');
  expect(host.querySelectorAll('.mz-wh-bin')).toHaveLength(1);
  expect(api.post).not.toHaveBeenCalled();
});

test('read-only delegate does not request manager occupancy or expose native writers and never marks unknown bins empty',async()=>{
  await render('read');expect(api.get.mock.calls.some(([path])=>path==='/warehouse-locations/locations')).toBe(false);expect(host.querySelectorAll('.mz-wh-bin.is-unknown')).toHaveLength(24);expect(host.querySelectorAll('.mz-wh-bin.is-empty')).toHaveLength(0);expect(buttons('إضافة')).toHaveLength(0);expect(buttons('فرع جديد')).toHaveLength(0);expect(host.textContent).toContain('الإشغال غير مثبت');expect(api.post).not.toHaveBeenCalled();
});

test('country/city dependency and native branch creation payload remain intact',async()=>{
  await render();await click(button('فرع جديد'));await change(field('اسم الفرع'),'فرع الإمارات');await change(field('الدولة'),'الإمارات');expect(field('المدينة').value).toBe('دبي');await change(field('الحي'),'الحي');await change(field('الشارع'),'الشارع');
  api.post.mockImplementation(async(path,payload)=>{branches=[...branches,{...payload,id:'wh-new',code:'WH02'}];sections=[];return {data:{id:'wh-new'}};});await submit('warehouse-branch-form');expect(api.post).toHaveBeenCalledWith('/warehouse-locations-v2/warehouses',{name:'فرع الإمارات',country:'الإمارات',city:'دبي',district:'الحي',street:'الشارع',is_primary:false,location_numbering:'cabinet-column-row',inventory_scope:'standalone'});expect(host.querySelector('[role="dialog"]')).toBeNull();
});

test('section templates preserve mandatory cabinets and canonical capability payload',async()=>{
  await render();await click(button('قسم جديد'));await change(field('اسم القسم'),'قسم شحن');await change(field('قالب سريع'),'shipping');const fixed=[...host.querySelectorAll('.mz-wh-capability-options input')][0];expect(fixed.disabled).toBe(true);expect(fixed.checked).toBe(true);
  api.post.mockResolvedValue({data:{id:'sec-1'}});await submit('warehouse-section-form');expect(api.post).toHaveBeenCalledWith('/warehouse-locations-v2/sections',{warehouse_id:'wh-1',name:'قسم شحن',capabilities:['cabinets','packing','shipping_labeling'],notes:null});
});

test('cabinet creation in a legacy warehouse opts into short numbering and preserves chosen dimensions, purpose and limits',async()=>{
  branches=[{...branches[0],location_numbering:'legacy'}];sections=[{...sections[0],cabinets:[{...cabinet,location_numbering:'legacy'}]}];
  await render();await click(button('إضافة دولاب'));expect(field('عدد الصفوف').value).toBe('4');expect(field('عدد الأعمدة').value).toBe('6');expect(api.post).not.toHaveBeenCalled();await change(field('عدد الصفوف'),'2');await change(field('عدد الأعمدة'),'3');await change(field('سعة كل خانة (اختياري)'),'1.5');await submit('warehouse-cabinet-form');expect(api.post).not.toHaveBeenCalled();expect(host.querySelector('[role="alert"]').textContent).toContain('عدد صحيح');await change(field('سعة كل خانة (اختياري)'),'12');await change(field('اسم الدولاب (اختياري)'),'دولاب جديد');
  api.post.mockImplementation(async()=>{sections=[{...sections[0],cabinets:[...sections[0].cabinets,{...cabinet,id:'cab-new',name:'دولاب جديد',cabinet_number:2,length:2,width:3,total_locations:6,location_numbering:'cabinet-column-row'}]}];locationRows=[];return {data:{cabinet:{id:'cab-new'},locations_created:6}};});await submit('warehouse-cabinet-form');expect(api.post).toHaveBeenCalledWith('/warehouse-locations-v2/sections/sec-1/cabinets',{cabinet_name:'دولاب جديد',location_numbering:'cabinet-column-row',length:2,width:3,purpose:'permanent_storage',max_items_per_location:12});expect(host.querySelectorAll('.mz-wh-bin')).toHaveLength(6);expect(host.querySelector('[aria-label="تفاصيل الخانة المحددة"]').textContent).toContain('211');
});

test('native label pack is downloaded as PDF without a popup or writer',async()=>{
  await render('read');expect(button('مشاركة الملف').disabled).toBe(true);await preparePack();
  expect(api.get).toHaveBeenCalledWith(PDF_PATH,{responseType:'blob',timeout:120000});
  expect(URL.createObjectURL).toHaveBeenCalledWith(expect.any(File));
  expect(downloaded).toEqual([{name:'warehouse-cabinet-WH01-S01-C01.pdf',href:'blob:pack'}]);
  expect(button('مشاركة الملف').disabled).toBe(false);
  expect(open).not.toHaveBeenCalled();expect(api.post).not.toHaveBeenCalled();
});

test('share uses the prepared PDF file, not a URL, and only on the explicit share click',async()=>{
  const share=jest.fn().mockResolvedValue(undefined),canShare=jest.fn().mockReturnValue(true);defineNavigator('share',share);defineNavigator('canShare',canShare);
  await render('read');await preparePack();expect(share).not.toHaveBeenCalled();
  await click(button('مشاركة الملف'));
  const file=URL.createObjectURL.mock.calls[0][0];
  expect(canShare).toHaveBeenCalledWith({files:[file]});
  expect(share).toHaveBeenCalledWith({files:[file],title:'ملصقات الدولاب'});
  expect(downloaded).toHaveLength(1);expect(open).not.toHaveBeenCalled();expect(api.post).not.toHaveBeenCalled();
});

test('unsupported share downloads the prepared file for manual WhatsApp attachment',async()=>{
  await render();await preparePack();await click(button('مشاركة الملف'));
  expect(downloaded).toHaveLength(2);expect(toast.warning).toHaveBeenCalledWith(expect.stringContaining('واتساب'));
  expect(open).not.toHaveBeenCalled();expect(api.post).not.toHaveBeenCalled();
});

test('cancelled native share does not download again or send a message',async()=>{
  defineNavigator('canShare',jest.fn().mockReturnValue(true));
  defineNavigator('share',jest.fn().mockRejectedValue(new DOMException('cancelled','AbortError')));
  await render();await preparePack();await click(button('مشاركة الملف'));
  expect(downloaded).toHaveLength(1);expect(toast.warning).not.toHaveBeenCalled();expect(open).not.toHaveBeenCalled();
});

test('bad or incomplete PDF remains an error, with share disabled and no download',async()=>{
  const original=api.get.getMockImplementation();
  api.get.mockImplementation((path,...args)=>path===PDF_PATH?Promise.resolve({data:new Blob(['<html>login</html>'],{type:'application/pdf'})}):original(path,...args));
  await render();await preparePack();expect(toast.error).toHaveBeenCalled();expect(downloaded).toHaveLength(0);expect(button('مشاركة الملف').disabled).toBe(true);
  api.get.mockImplementation((path,...args)=>path===PDF_PATH?Promise.reject(Error('incomplete cabinet')):original(path,...args));
  await preparePack();expect(toast.error).toHaveBeenCalledTimes(2);expect(downloaded).toHaveLength(0);expect(open).not.toHaveBeenCalled();
});

test('failed occupancy reader leaves unknown bins and visible error rather than inventing empty stock',async()=>{
  const original=api.get.getMockImplementation();api.get.mockImplementation((path,...args)=>path==='/warehouse-locations/locations'?Promise.reject(Error('offline')):original(path,...args));await render();expect(host.querySelectorAll('.mz-wh-bin.is-unknown')).toHaveLength(24);expect(host.querySelectorAll('.mz-wh-bin.is-empty')).toHaveLength(0);expect(host.textContent).toContain('تعذر قراءة إشغال الخانات');expect(api.post).not.toHaveBeenCalled();
});

test('hierarchy failure remains an error, offers retry and does not suggest an empty warehouse',async()=>{
  const original=api.get.getMockImplementation();api.get.mockImplementation((path,...args)=>path==='/warehouse-locations/warehouses'?Promise.reject(Error('offline')):original(path,...args));await render();expect(host.textContent).toContain('تعذر تحميل الفروع');expect(host.textContent).toContain('أعد القراءة قبل إنشاء');expect(button('إضافة فرع').disabled).toBe(true);api.get.mockImplementation(original);await click(button('إعادة المحاولة'));expect(host.querySelectorAll('.mz-wh-bin')).toHaveLength(24);expect(api.post).not.toHaveBeenCalled();
});

test('new codes use cabinet then column then row, with separators for multi-digit coordinates',()=>{
  const single={...cabinet,length:1,width:3,location_numbering:'cabinet-column-row'};
  expect([0,1,2].map(index=>cabinetLocationLabel(single,index))).toEqual(['111','121','131']);
  expect(cabinetLocationLabel({...single,length:3},7)).toBe('123');
  expect(cabinetLocationLabel({...single,cabinet_number:12},1)).toBe('12-2-1');
  expect(cabinetLocationLabel({...single,width:12},9)).toBe('1-10-1');
  expect(cabinetLocationLabel({...single,length:12},30)).toBe('1-1-11');
  expect(compactWarehouseLocation(single,1)).toBe('121');
  expect(cabinetLocationLabel({...single,length:3},0,{row:3,column:2})).toBe('123');
  expect(cabinetLocationLabel(single,0,{row:1,column:2,display_code:'121'})).toBe('121');
});

test('new map, search, details and list use short labels and actual barcode records',async()=>{
  sections=[{...sections[0],cabinets:[{...cabinet,length:1,width:3,total_locations:3,location_numbering:'cabinet-column-row'}]}];
  locationRows=[0,1,2].map(index=>({id:'new-'+index,number:index+1,row:1,column:index+1,display_code:['111','121','131'][index],
    code:'ACTUAL-LOCATION-'+index,barcode_value:'ACTUAL-BARCODE-'+index,state:'empty',occupancy:null}));
  await render();expect([...host.querySelectorAll('.mz-wh-bin strong')].map(n=>n.textContent)).toEqual(['111','121','131']);
  await change(host.querySelector('[aria-label="بحث خانات المستودع"]'),'121');expect(host.querySelectorAll('.mz-wh-bin')).toHaveLength(1);
  await click(host.querySelector('.mz-wh-bin'));expect(host.querySelector('[aria-label="تفاصيل الخانة المحددة"] h3').textContent).toBe('121');
  await click(button('قائمة'));expect(host.querySelector('.mz-wh-bin-list strong').textContent).toBe('121');
  expect(api.post).not.toHaveBeenCalled();
});

test('delegate PDF download does not fetch manager occupancy or construct scanner codes locally',async()=>{
  sections=[{...sections[0],cabinets:[{...cabinet,length:1,width:3,total_locations:3,location_numbering:'cabinet-column-row'}]}];
  await render('read');await preparePack();
  expect(api.get).toHaveBeenCalledWith(PDF_PATH,{responseType:'blob',timeout:120000});
  expect(downloaded).toHaveLength(1);
  expect(api.get.mock.calls.some(([path])=>path==='/warehouse-locations/locations')).toBe(false);expect(api.post).not.toHaveBeenCalled();
});

test('opening and cancelling the numbering form does not create or remove a cabinet',async()=>{
  await render();await click(button('إضافة دولاب'));const dialog=host.querySelector('[role="dialog"]');expect(dialog.textContent).toContain('دولاب، عمود، صف');expect(dialog.textContent).toContain('121');await change(field('عدد الصفوف'),'1');await change(field('عدد الأعمدة'),'3');await click(dialog.querySelector('[aria-label="إغلاق"]'));expect(host.querySelector('[role="dialog"]')).toBeNull();expect(host.querySelectorAll('.mz-wh-bin')).toHaveLength(24);expect(api.post).not.toHaveBeenCalled();
});
