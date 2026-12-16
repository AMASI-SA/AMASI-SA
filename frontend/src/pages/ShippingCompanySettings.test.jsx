import React, {act} from 'react';
import {createRoot} from 'react-dom/client';
import ShippingCompanySettings from './ShippingCompanySettings';
import api from '../lib/api';
jest.mock('../lib/api',()=>({get:jest.fn(),put:jest.fn(),post:jest.fn()}));
const mockShippingLocation = { search: '' };
jest.mock('react-router-dom',()=>({useLocation:()=>mockShippingLocation,Link:({to,children,...props})=><a href={to} {...props}>{children}</a>}));
jest.mock('sonner',()=>({toast:{success:jest.fn(),error:jest.fn()}}));
test('Mezan 2 reuses existing shipping settings without migrating or saving on mount',async()=>{
  global.IS_REACT_ACT_ENVIRONMENT=true;
  const host=document.createElement('div');document.body.appendChild(host);const root=createRoot(host);
  const settings={shipping_companies:[{name:'SMSA',cost:17.25,is_deferred:true,cod_fee_percent:0.01}]};
  const before=JSON.stringify(settings);
  api.get.mockResolvedValue({data:settings});
  try {
    await act(async()=>root.render(<ShippingCompanySettings mezan2/>));
    expect(api.get).toHaveBeenCalledWith('/settings');
    expect(api.put).not.toHaveBeenCalled();
    expect(JSON.stringify(settings)).toBe(before);
    expect(host.textContent).toContain('SMSA');
    expect(host.textContent).toContain('مشتركة مع تقارير الأرباح');
    expect(host.querySelector('[data-testid="settings-back"]').getAttribute('href')).toBe('/operational-balances');
  } finally {await act(async()=>root.unmount());host.remove();}
});

test('the tariffs link opened from operational tools returns to the same directory without a write',async()=>{
  global.IS_REACT_ACT_ENVIRONMENT=true;
  const host=document.createElement('div');document.body.appendChild(host);const root=createRoot(host);
  mockShippingLocation.search='?from=operational-tools';
  api.get.mockResolvedValue({data:{shipping_companies:[]}});
  try {
    await act(async()=>root.render(<ShippingCompanySettings mezan2/>));
    expect(host.querySelector('[data-testid="settings-back"]').getAttribute('href')).toBe('/operational-balances?view=tools');
    expect(api.put).not.toHaveBeenCalled();
    expect(api.post).not.toHaveBeenCalled();
  } finally {mockShippingLocation.search='';await act(async()=>root.unmount());host.remove();}
});

async function change(input, value) {
  await act(async()=>{
    Object.getOwnPropertyDescriptor(input.tagName === 'SELECT' ? HTMLSelectElement.prototype : HTMLInputElement.prototype,'value').set.call(input,value);
    input.dispatchEvent(new Event(input.tagName === 'SELECT' ? 'change' : 'input',{bubbles:true}));
  });
}

test('city tariffs and deferred recognition are independent drafts and persist without changing another courier',async()=>{
  jest.resetAllMocks(); global.IS_REACT_ACT_ENVIRONMENT=true;
  const host=document.createElement('div');document.body.appendChild(host);const root=createRoot(host);
  const fixed={name:'Flat Carrier',cost_per_order:18,vat_percent:15,is_deferred:true};
  const carrier={name:'City Carrier',cost_per_order:14,vat_percent:15,is_deferred:true,
    cod_fee_percent:.01,cod_fee_fixed_per_order:2};
  api.get.mockImplementation(path=>Promise.resolve({data:path==='/settings'
    ?{shipping_companies:[carrier,fixed],payment_methods:[]}:{unconfigured:[]}}));
  api.put.mockResolvedValue({data:{ok:true}});
  try {
    await act(async()=>root.render(<ShippingCompanySettings mezan2/>));
    expect(host.querySelector('[data-testid="pricing-mode-City Carrier"]').value).toBe('flat');
    expect(host.querySelector('[data-testid="fee-recognition-City Carrier"]').value).toBe('delivered');
    await change(host.querySelector('[data-testid="pricing-mode-City Carrier"]'),'city');
    await change(host.querySelector('[data-testid="city-names-City Carrier-0"]'),'الرياض، Riyadh');
    await change(host.querySelector('[data-testid="city-cost-City Carrier-0"]'),'10');
    await change(host.querySelector('[data-testid="fee-recognition-City Carrier"]'),'out_for_delivery');
    expect(host.textContent).toContain('باقي مدن السعودية');
    expect(api.put).not.toHaveBeenCalled();expect(api.post).not.toHaveBeenCalled();
    await act(async()=>host.querySelector('[data-testid="settings-save"]').click());
    const [city,other]=api.put.mock.calls[0][1].shipping_companies;
    expect(city).toEqual(expect.objectContaining({name:'City Carrier',cost_per_order:14,vat_percent:15,
      pricing_mode:'city',city_rates:[{cities:['الرياض','Riyadh'],cost_per_order:10}],
      fee_recognition_status:'out_for_delivery',is_deferred:true,cod_fee_percent:.01,cod_fee_fixed_per_order:2}));
    expect(other).toEqual(expect.objectContaining(fixed));
    expect(city.city_rates[0].city_names).toBeUndefined();
    expect(api.post).not.toHaveBeenCalled();
  } finally {await act(async()=>root.unmount());host.remove();}
});

test('an incomplete city tariff is not saved and choosing prepaid clears the deferred dispatch trigger',async()=>{
  jest.resetAllMocks(); global.IS_REACT_ACT_ENVIRONMENT=true;
  const host=document.createElement('div');document.body.appendChild(host);const root=createRoot(host);
  api.get.mockResolvedValue({data:{shipping_companies:[{name:'City',cost_per_order:14,is_deferred:true,
    pricing_mode:'city',city_rates:[{cities:[],cost_per_order:10}],fee_recognition_status:'out_for_delivery'}]}});
  api.put.mockResolvedValue({data:{ok:true}});
  try {
    await act(async()=>root.render(<ShippingCompanySettings mezan2/>));
    await act(async()=>host.querySelector('[data-testid="settings-save"]').click());
    expect(api.put).not.toHaveBeenCalled();
    await change(host.querySelector('[data-testid="city-names-City-0"]'),'الرياض');
    await act(async()=>host.querySelector('[data-testid="payment-mode-prepaid-City"]').click());
    expect(host.querySelector('[data-testid="fee-recognition-City"]')).toBeNull();
    await act(async()=>host.querySelector('[data-testid="settings-save"]').click());
    expect(api.put.mock.calls[0][1].shipping_companies[0]).toEqual(expect.objectContaining({
      pricing_mode:'city',is_deferred:false,payment_mode:'prepaid',fee_recognition_status:'delivered',cost_per_order:14,
      city_rates:[{cities:['الرياض'],cost_per_order:10}],
    }));
  } finally {await act(async()=>root.unmount());host.remove();}
});

test('shows a carrier observed in orders and adds a draft without guessing its shipping fee',async()=>{
  jest.resetAllMocks();global.IS_REACT_ACT_ENVIRONMENT=true;
  const host=document.createElement('div');document.body.appendChild(host);const root=createRoot(host);
  const settings={shipping_companies:[{name:'SMSA',cost_per_order:15,is_deferred:true}],payment_methods:[]};
  const before=JSON.stringify(settings);
  api.get.mockImplementation(path=>Promise.resolve({data:path==='/settings'?settings:{unconfigured:[{
    name:'وتين الامداد',orders_count:2,avg_shipping_cost:24.07,salla_carrier_key:'262972013',
  }]}}));
  api.put.mockResolvedValue({data:{ok:true}});
  try {
    await act(async()=>root.render(<ShippingCompanySettings mezan2/>));
    expect(api.get).toHaveBeenCalledWith('/shipping-companies/discover');
    expect(host.textContent).toContain('وتين الامداد');
    expect(api.put).not.toHaveBeenCalled();expect(api.post).not.toHaveBeenCalled();
    await act(async()=>host.querySelector('[data-testid="add-observed-carrier-وتين الامداد"]').click());
    const row=host.querySelector('[data-testid="settings-row-وتين الامداد"]');
    expect(row).not.toBeNull();
    expect(row.querySelector('input[aria-label^="رمز الشركة الأصلي"]').value).toBe('262972013');
    expect(row.querySelector('[data-testid="cost-وتين الامداد"]').value).toBe('0');
    expect(host.querySelector('[data-testid="add-observed-carrier-وتين الامداد"]')).toBeNull();
    expect(JSON.stringify(settings)).toBe(before);
    expect(api.put).not.toHaveBeenCalled();expect(api.post).not.toHaveBeenCalled();
    await change(row.querySelector('[data-testid="cost-وتين الامداد"]'),'18');
    await act(async()=>host.querySelector('[data-testid="settings-save"]').click());
    expect(api.put).toHaveBeenCalledWith('/settings',expect.objectContaining({shipping_companies:[
      expect.objectContaining({name:'SMSA',cost_per_order:15}),
      expect.objectContaining({name:'وتين الامداد',salla_carrier_key:'262972013',cost_per_order:18}),
    ]}));
    expect(api.post).not.toHaveBeenCalled();
  } finally {await act(async()=>root.unmount());host.remove();}
});

test('discovery failure keeps configured fees editable and reports that manual entry is available',async()=>{
  jest.resetAllMocks();global.IS_REACT_ACT_ENVIRONMENT=true;
  const host=document.createElement('div');document.body.appendChild(host);const root=createRoot(host);
  api.get.mockImplementation(path=>path==='/settings'
    ?Promise.resolve({data:{shipping_companies:[{name:'SMSA',cost_per_order:15,is_deferred:true}]}})
    :Promise.reject(new Error('Synthetic discovery unavailable')));
  try {
    await act(async()=>root.render(<ShippingCompanySettings mezan2/>));
    expect(host.querySelector('[data-testid="cost-SMSA"]').value).toBe('15');
    expect(host.textContent).toContain('تعذّر قراءة شركات الشحن من الطلبات');
    expect(host.querySelector('[data-testid="add-shipping-company"]').disabled).toBe(false);
    expect(api.put).not.toHaveBeenCalled();expect(api.post).not.toHaveBeenCalled();
  } finally {await act(async()=>root.unmount());host.remove();}
});

test.each(['TestCarrier QZ','DHL Express'])('a new %s carrier can save its original code and choose prepaid mode from shipping settings',async(name)=>{
  jest.resetAllMocks(); global.IS_REACT_ACT_ENVIRONMENT=true;
  const prompt=jest.spyOn(window,'prompt').mockReturnValue(name);
  const host=document.createElement('div');document.body.appendChild(host);const root=createRoot(host);
  const code=name==='DHL Express'?'dhl':'carrier-qz';
  api.get.mockResolvedValue({data:{shipping_companies:[],payment_methods:[]}});
  api.put.mockResolvedValue({data:{ok:true}});
  try {
    await act(async()=>root.render(<ShippingCompanySettings mezan2/>));
    await act(async()=>[...host.querySelectorAll('button')].find(b=>b.textContent.includes('إضافة شركة جديدة')).click());
    await change(host.querySelector('input[aria-label^="رمز الشركة الأصلي"]'),code);
    await change(host.querySelector(`[data-testid="cost-${name}"]`),'17');
    await act(async()=>host.querySelector(`[data-testid="payment-mode-prepaid-${name}"]`).click());
    expect(api.put).not.toHaveBeenCalled();expect(api.post).not.toHaveBeenCalled();
    await act(async()=>[...host.querySelectorAll('button')].find(b=>b.textContent.includes('حفظ الإعدادات')).click());
    expect(api.put).toHaveBeenCalledWith('/settings',expect.objectContaining({shipping_companies:[expect.objectContaining({
      name,salla_carrier_key:code,payment_mode:'prepaid',is_deferred:false,cost_per_order:17,
    })]}));
    expect(api.post).not.toHaveBeenCalled();
    expect(host.textContent).toContain('راجع التعرفة لاعتماد الربط واختيار صندوق الدفع المقدم');
  } finally {await act(async()=>root.unmount());host.remove();prompt.mockRestore();}
});

test('saving a changed carrier code discards an already open tariff preview',async()=>{
  jest.resetAllMocks();global.IS_REACT_ACT_ENVIRONMENT=true;
  const host=document.createElement('div');document.body.appendChild(host);const root=createRoot(host);
  api.get.mockImplementation(path=>Promise.resolve({data:path==='/settings'?{
    shipping_companies:[{name:'TestCarrier QZ',salla_carrier_key:'carrier-qz',cost_per_order:17,is_deferred:false}],payment_methods:[],
  }:{items:[{id:'fixture-party',name:'TestCarrier QZ',keys:['carrier-qz'],salla_carrier_key:'carrier-qz',
    identity_match:'exact',payment_mode:'prepaid',source_hash:'old-preview',terms:{cost_per_order:'17',vat_percent:'15'}}],cash_accounts:[]}}));
  api.put.mockResolvedValue({data:{ok:true}});
  const press=async text=>act(async()=>[...host.querySelectorAll('button')].find(b=>b.textContent.includes(text)).click());
  try {
    await act(async()=>root.render(<ShippingCompanySettings mezan2/>));
    await press('مراجعة التعرفات');await change(host.querySelector('select'),'fixture-party');
    expect(host.textContent).toContain('يُعتمد هذا الرمز كما هو');
    await change(host.querySelector('input[aria-label^="رمز الشركة الأصلي"]'),'updated-code');
    await press('حفظ الإعدادات');
    expect(host.querySelector('section[aria-label="تعرفة الشحن في المركز المالي"] select')).toBeNull();
    expect(host.textContent).not.toContain('يُعتمد هذا الرمز كما هو');
    expect(api.post).not.toHaveBeenCalled();
  } finally {await act(async()=>root.unmount());host.remove();}
});
