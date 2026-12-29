import {inventoryLocationLabel} from './inventoryLocationLabel';
import React,{useEffect,useMemo,useRef,useState} from 'react';
import {Link} from 'react-router-dom';
import {ArrowsClockwise,Cube,Clock,Check,WarningCircle} from '@phosphor-icons/react';
import {operationalApi as api,messageFor} from './api';
import {syncProductsV2} from '../../services/mezanProductsV2';
import {InventoryProductOptions} from '../../components/inventory/suite/InventoryProductFields';
import {inventoryConfiguration,pruneInventoryConfiguration,validateInventoryConfiguration} from '../../lib/inventoryProductConfiguration';
import {applyInventoryOptionDefinition,inventoryOptionPolicyRevision} from '../../lib/inventoryOptionPolicy';
import InventoryOptionRoles from '../../components/inventory/suite/InventoryOptionRoles';
import {OptionPreparationRules} from '../../components/inventory/suite/OptionPreparationRules';
import './sallaOpenings.css';

const states=['بانتظار الاعتماد','متطابق','مستبعد','غير محدود','فرق في الكمية','ميزان فقط','تحتاج مراجعة','موقوف للتقييم'];
const tabs=['جميع الوحدات',states[0],'الأرصدة الافتتاحية','مستبعد من التأسيس','فروقات المخزون',states[5],states[3]];
const types=['كل الأنواع','حسب الخيار','إجمالي المنتج','مخزون ميزان فقط'];
const money=x=>x==null||x===''||!Number.isFinite(+x)?'—':Number(x).toFixed(2);
const spec=x=>Object.entries(x.specifications||{}).sort(([a],[b])=>a.localeCompare(b)).map(([k,v])=>k+' '+v).join(' · ');
const belongs=(r,n)=>[true,r.state===0,r.approved,r.state===2,r.state===4||r.state===7,r.state===5,r.state===3][n];

export function reviewRows(products,items){
  const catalog=new Map(products.map(p=>[String(p.id),p]));
  const groups=new Map(),rows=[],used=new Set();
  for(const item of items.filter(x=>x.kind==='product')){
    const id=String(item.product_id);
    if(!groups.has(id))groups.set(id,[]);
    groups.get(id).push(item);
  }
  function add(p,c,lots,type){
    const sum=k=>lots.length&&lots.every(l=>l[k]!=null&&typeof l[k]!=='boolean'&&Number.isFinite(Number(l[k]))&&Number(l[k])>=0)
      ?lots.reduce((a,l)=>a+Number(l[k]),0):null;
    const available=sum('available');
    const held=sum('held'),reserved=sum('reserved'),physical=sum('physical');
    const valuationHold=lots.some(l=>l.held>0&&l.availability_issues?.includes('inventory_valuation_reconciliation_required'));
    // A hold blocks fulfillment, not the existence of the pieces. Compare
    // Salla's selling count with unreserved physical stock, keeping the hold
    // independent from any remaining quantity discrepancy.
    const balanced=[physical,reserved,held,available].every(n=>n!=null)&&lots.every(l=>
      Number(l.physical)===Number(l.reserved)+Number(l.available)+Number(l.held));
    const comparisonQuantity=balanced?physical-reserved:null;
    const quantityDifference=!c.unlimited&&c.quantity!=null&&comparisonQuantity!=null?c.quantity-comparisonQuantity:null;
    const valuationOnly=valuationHold&&lots.every(l=>!l.held||(l.availability_issues?.length===1&&
      l.availability_issues[0]==='inventory_valuation_reconciliation_required'));
    const state=type===3?5:c.excluded?2:c.unlimited?3:p.display_only?6:c.quantity==null?6:
      quantityDifference!=null?(quantityDifference!==0?4:held>0?(valuationOnly?7:6):1):
        lots.length||c.approved||!c.quantity||c.initial>c.quantity?6:0;
    const costs=new Set(lots.map(l=>l.unit_cost==null?null:money(l.unit_cost)));

    rows.push({...c,p,lots,type,state,valuationHold,comparisonQuantity,quantityDifference,image:p.image_url||lots.find(l=>l.image_url)?.image_url,physical,reserved,held,available,
      openingCost:c.approved?c.approved_cost:null,
      unit:costs.size===1?(lots[0].unit_cost??null):null});
  }
  for(const p of products){
    const lots=groups.get(String(p.id))||[];
    for(const c of p.salla_counts||[]){
      const matched=lots.filter(l=>!c.variant||String(l.variant_id||'')===c.variant);
      // Reserved or held stock is still physical even when available is zero.
      if(c.unlimited && !matched.some(l=>Number(l.physical)>0)){
        matched.forEach(l=>used.add(l));
        continue;
      }
      if(!c.quantity&&!c.initial&&!c.excluded&&!c.unlimited&&!c.approved&&!matched.length)continue;
      add(p,c,matched,c.variant?1:2);
      matched.forEach(l=>{used.add(l);});
    }
  }
  for(const list of groups.values()){
    const sets=new Map();
    for(const l of list.filter(x=>!used.has(x))){
      const key=JSON.stringify([l.variant_id, Object.entries(l.specifications||{}).sort()]);
      if(!sets.has(key))sets.set(key,[]);
      sets.get(key).push(l);
    }
    for(const [key,lots] of sets){
      const l=lots[0];
      add({id:l.product_id,name:l.name,sku:l.sku,image_url:catalog.get(String(l.product_id))?.image_url},{opening:'local:'+l.product_id+key,
        label:spec(l)||(l.variant_id?'خيار '+l.variant_id:'إجمالي المنتج')},lots,3);
    }
  }
  return rows;
}

function ProductThumb({src}){
  const [failed,setFailed]=useState(false);
  const style={width:44,height:44,borderRadius:8,flexShrink:0,background:'#f2f6f4'};
  return src&&!failed
    ? <img alt="" src={src} loading="lazy" referrerPolicy="no-referrer" style={{...style,objectFit:'cover'}} onError={()=>setFailed(true)}/>
    : <span title="الصورة غير متوفرة" style={{...style,display:'grid',placeItems:'center'}}><Cube size={22}/></span>;
}

function Preparation({product,close,done}){
  const ref=useRef(null),lock=useRef(false);
  const [form,setForm]=useState(null),[error,notify]=useState(''),[busy,working]=useState(false);
  useEffect(()=>{
    const dialog=ref.current;
    let active=true;
    dialog.showModal();
    api.preparationRules(product.id).then(data=>{if(active)setForm(data);})
      .catch(e=>{if(active)notify(messageFor(e));});
    return ()=>{active=false;dialog.close();};
  },[product.id]);
  async function save(){
    if(lock.current||!form)return;
    lock.current=true;working(true);notify('');
    try{
      const {token,revision,default_route,rules}=form;
      const result=await api.savePreparation(product.id,{token,revision,default_route,rules});
      if(result.ok)done();else notify('تعذر تأكيد الحفظ');
    }catch(e){notify(messageFor(e));}
    finally{lock.current=false;working(false);}
  }
  return <dialog ref={ref} onCancel={e=>{e.preventDefault();if(!busy)close();}}>
    <h2>طريقة التجهيز · {product.name}</h2>
    <p>تسري على كل ألوان ومقاسات المنتج في ميزان. لا تغيّر مخزون سلة أو الرصيد الافتتاحي.</p>
    {form?.stale&&<p role="alert">تغيّرت خيارات المنتج. راجع جميع الخيارات قبل الحفظ.</p>}
    {form?<OptionPreparationRules product={form} value={form} onChange={setForm} disabled={busy}/>:!error&&<p>جارٍ التحميل…</p>}
    {error&&<p role="alert">{error}</p>}
    <div className="bar"><button disabled={busy} onClick={close}>إلغاء</button>
      <button className="primary" disabled={!form||busy} onClick={save}>حفظ في ميزان</button></div>
  </dialog>;
}

function Classification({row:r,close,done}){
  const ref=useRef(null),lock=useRef(false);
  const [busy,working]=useState(false),[error,notify]=useState('');
  const {physical,revision,provider_id}=r.p.classification;
  useEffect(()=>{const el=ref.current;el.showModal();return ()=>el.close();},[]);
  async function save(){
    if(lock.current)return;
    lock.current=true;working(true);notify('');
    try{
      const result=await api.sallaDecision({product:r.p.id,provider_id,physical:!physical,revision});
      if(!result.ok||result.physical!==!physical)throw Error('تعذر تأكيد التصنيف. أعد قراءة المخزون.');
      done(physical?'عاد التصنيف إلى خدمة في ميزان.':'تم التصنيف كسلعة فعلية. راجع موقع التخزين والكمية وتكلفة القطعة.', !physical&&r.state===0 ? r.opening : null);
    }catch(e){notify(e.response?messageFor(e):e.message);}
    finally{lock.current=false;working(false);}
  }
  return <dialog ref={ref} onCancel={e=>{e.preventDefault();if(!busy)close();}}>
    <h2>تصنيف المنتج في ميزان</h2>
    <h3>{r.p.name} · {r.p.sku}</h3>
    <p>التصنيف في سلة «خدمة». لن يتغير نوع المنتج أو ظهوره في سلة.</p>
    <p>هذا التصنيف واحد للمنتج ويشمل جميع ألوانه وخياراته.</p>
    <p>{physical?'الرجوع إلى تصنيف سلة يمنع اعتماد أرصدة افتتاحية جديدة لهذا المنتج. تبقى الأرصدة المسجلة كما هي.':'إذا كانت لديك قطع فعلية من هذا المنتج، يمكنك تصنيفه كسلعة فعلية لجميع خياراته. لن يُعتمد أي رصيد من هذا التصنيف؛ راجع الكمية والموقع والتكلفة في الخطوة التالية.'}</p>
    {physical&&r.p.salla_counts?.some(c=>c.approved)&&<p role="alert">الرجوع إلى خدمة يوقف إتاحة الأرصدة الافتتاحية المعتمدة لجميع ألوان المنتج في ميزان. تبقى الكميات مسجلة.</p>}
    <div className="line">
      <button className="primary" disabled={busy} onClick={save}>{physical?'تأكيد إعادة التصنيف كخدمة':'تأكيد التصنيف كسلعة فعلية'}</button>
      <button disabled={busy} onClick={close}>إلغاء</button>
    </div>
    {error&&<p role="alert">{error}</p>}
  </dialog>;
}

// A locally classified service can be stock that is not yet personalized.
function reviewConfiguration(product,choices={}){
  const base=inventoryConfiguration(product);
  const selections=Object.entries(choices).map(([option_id,value_id])=>({option_id,value_id}));
  const deferred=product.classification?.physical ? (product.options||[]).filter(o=>o.defer_allowed).map(o=>o.id)
    : base.deferred_option_ids||[];
  return pruneInventoryConfiguration(product,{...base,selections,deferred_option_ids:deferred.filter(id=>!(id in choices))});
}

function Review({row:r,catalog,close,done,onPolicy}){
  const ref=useRef(null),lock=useRef(false);
  const [busy,setBusy]=useState(false),[error,setError]=useState(''),[why,reason]=useState('');
  const [cost,setCost]=useState(Number(r.cost)>0?money(r.cost):''),[location,place]=useState('');
  const [product,setProduct]=useState(r.p);
  const [config,configure]=useState(()=>reviewConfiguration(r.p,r.choices||{}));
  const [policyBusy,setPolicyBusy]=useState(false),[policyOpen,setPolicyOpen]=useState(false);
  const [policyNote,setPolicyNote]=useState('');
  function applyPolicy(result){
    const updated=applyInventoryOptionDefinition(product,result.product);
    // Re-review the newly classified options instead of silently keeping
    // old fixed values. Keep Salla's exact count identity and entered amounts.
    setProduct(updated);configure(reviewConfiguration(updated,r.choices||{}));
    preview(null);setError('');setPolicyNote('حُفظ التصنيف. راجع مواصفات القطعة من جديد؛ بقي الموقع والتكلفة كما هما.');
    onPolicy(result);
  }
  const [stage,change]=useState(r.excludeOnly?'exclude':r.state===0?'review':'details'),[command,preview]=useState(null);
  useEffect(()=>{const el=ref.current;el.showModal();return ()=>el.close();},[]);
  async function submit(){
    if(lock.current||policyBusy||policyOpen)return;
    lock.current=true;setBusy(true);setError('');
    try{
      if(stage==='exclude'||r.excluded){
        if(!why.trim())throw Error('اكتب سبب القرار.');
        await api.sallaDecision({opening:r.opening,product:r.p.id,revision:r.revision||0,excluded:!r.excluded,reason:why.trim()});
        done('حُفظ القرار دون تغيير الكميات.');return;
      }
      if(stage==='review'){
        if(!location||!/^\d+(\.\d{1,2})?$/.test(cost)||+cost<=0)throw Error('اختر موقع التخزين وأدخل تكلفة موجبة.');
        if(r.variant&&(!Object.keys(r.choices||{}).length||Object.entries(r.choices).some(([option_id,value_id])=>!config.selections.some(s=>s.option_id===option_id&&s.value_id===value_id))))throw Error('تعذر تأكيد مواصفات خيار سلة؛ حدّث بيانات المنتج.');
        validateInventoryConfiguration(product,config);
        const body={request_id:r.opening,lines:[{kind:'product',item_id:r.p.id,location_id:location,
          quantity:r.initial,unit_cost:cost,inventory_option_policy_revision:inventoryOptionPolicyRevision(product),purchase_configuration:config}]};
        const result=await api.previewStandaloneInventory(body);
        if(!result.preview_hash||result.writer_disabled||result.fulfillment_eligible!==false)throw Error('الإدخال متوقف أو تعذر إعداد المعاينة.');
        preview({...body,preview_hash:result.preview_hash});change('confirm');return;
      }
      if(stage==='confirm'&&command){
        const live=await api.sallaCheck({product:r.p.id,opening:r.opening});
        if(live.initial!==r.initial||money(live.cost)!==money(r.cost))throw Error('تغيرت بيانات سلة، أغلق النافذة وأعد المراجعة.');
        const saved=await api.saveStandaloneInventory(command);
        if(saved.status!=='approved')throw Error('لم يصل تأكيد الحفظ. حدّث الصفحة قبل المحاولة مجددًا.');
        done('تم تثبيت الرصيد والتكلفة في ميزان.');
      }
    }catch(e){setError(e.response?messageFor(e):e.message);}
    finally{lock.current=false;setBusy(false);}
  }
  return <dialog ref={ref} onCancel={e=>{e.preventDefault();if(!busy&&!policyBusy&&!policyOpen)close();}}>
    <div className="bar"><h2>{stage==='exclude'?'استبعاد من الافتتاحي':r.state===0?'مراجعة الرصيد الافتتاحي':'تفاصيل المخزون'}</h2><button disabled={busy||policyBusy||policyOpen} onClick={close}>إغلاق</button></div>
    <h3>{r.p.name} · {r.label}</h3>
    <p>سلة {r.unlimited?'غير محدود':r.quantity??'—'}　 •　 الافتتاحي {(r.approved?r.approved_quantity:r.initial)??'—'}　 •　 المتاح {r.available??'—'}</p>
    {r.comparisonQuantity!=null&&!r.unlimited&&<p>رصيد ميزان غير المحجوز {r.comparisonQuantity} قطعة، ويشمل القطع الموقوفة.
      {r.quantityDifference!=null&&<> الفرق في الكمية <bdi>{r.quantityDifference>0?'+':''}{r.quantityDifference}</bdi> قطعة.</>}</p>}
    <p>تكلفة سلة {money(r.cost)}　 •　 افتتاحية ميزان {money(r.openingCost)}　 •　 متوسط التكلفة الحالي {money(r.unit)} ر.س</p>
    {r.p.classification?.physical&&<p>سلعة فعلية في ميزان · خدمة في سلة</p>}
    {r.p.salla_hidden&&<p>المنتج مخفي في سلة. اعتماد الرصيد والتكلفة في ميزان لا يغيّر ظهوره في المتجر.</p>}
    {r.p.display_only&&<p>منتج غير نشط في ميزان. الكميات للعرض فقط ولا يمكن اعتمادها من هنا.</p>}
    {r.captured&&<small>تاريخ الالتقاط {r.captured.slice(0,10)}</small>}
    {r.lots.map(l=><p key={l.id}>{l.warehouse_name} · {l.location_code} · {spec(l)} — الفعلي {l.physical}، المحجوز {l.reserved??'—'}، الموقوف {l.held??'—'}، المتاح {l.available??'—'}
      {l.fulfillment_eligible&&l.financially_pending>0&&l.available>0&&" · متاح تشغيليًا – بانتظار الترحيل المحاسبي"}
      {l.held>0&&l.availability_issues?.includes('inventory_valuation_reconciliation_required')&&' · بانتظار مطابقة التقييم المحاسبي'}</p>)}
    {r.approved&&<p>قيمة الافتتاحي التشغيلي المعتمد في ميزان {money(r.approved_total)} ر.س</p>}
    {r.valuationHold&&<p>القطع الموقوفة مسجلة بالفعل. راجع مطابقة التقييم المحاسبي قبل تنفيذ الطلبات ولا تضف الرصيد مرة أخرى.</p>}
    {r.state===7&&<p>فرق الإتاحة بين سلة وميزان يساوي عدد القطع الموقوفة ({r.held}).</p>}
    {r.excluded&&<p>سبب الاستبعاد · {r.reason}</p>}
    <fieldset disabled={busy}>
      {stage==='review'&&<>
        <p>يثبت الاعتماد الكمية والتكلفة التشغيلية. تتاح القطع المطابقة بعد التحقق من الإيصال والمواصفات وسجل الصرف. يظل الترحيل المحاسبي مستقلًا.</p>
        <label>موقع التخزين<select value={location} onChange={e=>place(e.target.value)}><option value="">اختر المستودع والخانة</option>{catalog.locations.map(l=><option key={l.id} value={l.id}>{inventoryLocationLabel(l)}</option>)}</select></label>
        {product.classification?.physical&&<p>افتراضيًا يُترك التخصيص الممكن لطلب العميل. حدّد فقط ما نُفِّذ فعليًا على القطع قبل الاعتماد.</p>}
        {/* Salla's shared product quantity can have engraving, gifts or
            notes which are not fixed physical variants. Reuse the existing
            revision-checked owner policy, not a separate stock writer. */}
        {!r.variant&&(!!product.options?.length||!!product.configuration_issues?.length)&&<InventoryOptionRoles
          product={product} disabled={busy||catalog.writer_disabled}
          loadPolicy={api.inventoryOptionRoles} savePolicy={api.saveInventoryOptionRoles}
          onApply={applyPolicy} onBusyChange={setPolicyBusy} onEditingChange={setPolicyOpen}/>}
        {policyNote&&<p role="status">{policyNote}</p>}
        <InventoryProductOptions product={product} config={config} onChange={configure} fixedChoices={r.choices||{}} disabled={policyBusy||policyOpen}/>
        <label>تكلفة القطعة المعتمدة في ميزان (ر.س)<input inputMode="decimal" value={cost} onChange={e=>setCost(e.target.value)}/></label>
        <p>تعديل التكلفة لا يغيّر سلة. إجمالي التكلفة {money(+cost*r.initial)} ر.س</p>
        {(catalog.writer_disabled||!catalog.locations.length)&&<Link to="/inventory-v2?tab=opening">راجع تفعيل الإدخال ومواقع التخزين</Link>}
        <div className="line"><button className="primary" disabled={policyBusy||policyOpen||catalog.writer_disabled||!catalog.locations.length} onClick={submit}>معاينة الاعتماد</button><button disabled={policyBusy||policyOpen} onClick={()=>change('exclude')}>استبعاد</button></div>
      </>}
      {stage==='confirm'&&<><p>تأكد أن القطع موجودة ولم تُسجل سابقًا. تثبيت {r.initial} × {cost} ر.س في {catalog.locations.filter(l=>l.id===location).map(l=>[l.warehouse_name,l.name||l.code].join(' · '))}. لا يُنشأ قيد مالي.</p>
        <button className="primary" onClick={submit}>تأكيد اعتماد الرصيد</button> <button onClick={()=>change('review')}>تعديل</button></>}
      {!r.p.display_only&&(stage==='exclude'||r.excluded)&&<><label>سبب القرار<input maxLength={240} value={why} onChange={e=>reason(e.target.value)}/></label><button className="primary" onClick={submit}>{r.excluded?'إعادة للمراجعة':'تأكيد الاستبعاد'}</button></>}
    </fieldset>
    {busy&&<p role="status">جارٍ التحقق…</p>}{error&&<p role="alert">{error}</p>}
  </dialog>;
}

export default function SallaOpenings(){
  const [data,setData]=useState(null),[busy,working]=useState(true),[note,notify]=useState(''),[row,select]=useState(null);
  const [q,search]=useState(''),[tab,go]=useState(0),[type,kind]=useState(0),[status,filter]=useState(-1),[limit,more]=useState(60);
  const serial=useRef(0);
  async function load(sync=false,message='',reviewOpening=null){
    const id=++serial.current;
    working(true);notify(sync?'جارٍ تحديث المنتجات من سلة…':message);
    try{
      if(sync){
        const result=await syncProductsV2();
        message=result.errors_count||result.ok!==true?'لم يكتمل تحديث جميع المنتجات. راجع سجل المزامنة.':'اكتمل تحديث المنتجات من سلة.';
      }
      const [catalog,stock]=await Promise.all([api.sallaReview(),api.inventoryAvailability()]);
      if(!Array.isArray(stock.items)||stock.source!=='warehouse_locations'||stock.read_only!==true)throw Error();
      if(id===serial.current){
        setData({catalog,stock});notify(message);
        const next=reviewOpening&&reviewRows(catalog.products,stock.items).find(r=>r.opening===reviewOpening);
        if(next?.state===0&&next.p.classification?.physical){
          try{
            const live=await api.sallaCheck({product:next.p.id,opening:next.opening});
            if(id===serial.current)select({...next,initial:live.initial,cost:live.cost});
          }catch(e){if(id===serial.current)notify(messageFor(e));}
        }
      }
    }catch(e){if(id===serial.current){setData(null);notify(messageFor(e));}}
    finally{if(id===serial.current)working(false);}
  }
  useEffect(()=>{load();return ()=>{serial.current++;};},[]); // eslint-disable-line react-hooks/exhaustive-deps
  const rows=useMemo(()=>data?reviewRows(data.catalog.products,data.stock.items):[],[data]);
  const found=rows.filter(r=>(!type||r.type===type)&&(status===-1||r.state===status||(status===7&&r.valuationHold))&&belongs(r,tab)&&
    [r.p.name,r.p.sku,r.label,...r.lots.map(spec)].join(' ').toLowerCase().includes(q.trim().toLowerCase()));
  const [editing,edit]=useState(null);
  const [classifying,classify]=useState(null);
  const pick=n=>{go(n);filter(-1);more(60);};
  async function open(r){
    if(r.state!==0){select(r);return;}
    working(true);notify('');
    try{
      const live=await api.sallaCheck({product:r.p.id,opening:r.opening});
      select({...r,initial:live.initial,cost:live.cost});
    }catch(e){notify(messageFor(e));}
    finally{working(false);}
  }
  return <div dir="rtl" className="mz-salla-v3">
    <div className="bar"><div><h1>مخزون سلة</h1><p className="muted">راجع كميات سلة وحدّد ما يدخل في الرصيد الافتتاحي لميزان.</p></div>
      <div className="line"><button disabled={busy} onClick={()=>load()}>إعادة القراءة</button>
      <button className="primary" disabled={busy} onClick={()=>load(true)}><ArrowsClockwise size={19}/> تحديث المخزون من سلة إلى ميزان</button></div></div>
    <p style={{background:'#e5f3ec',padding:14,borderRadius:12,marginTop:16}}>جميع المستودعات · التحديث يقرأ بيانات المنتجات ولا يضيف الكميات للمستودع. الاعتماد مرة واحدة لكل منتج أو خيار.</p>
    <div role="status">{note||(busy?'جارٍ قراءة المخزون…':'')}</div>
    {data&&<>
      <div className="cards">{[0,1,2,4].map((n,i)=>{
        const Icon=[Cube,Clock,Check,WarningCircle][i];
        return <button key={n} className={'card '+(tab===n?'selected':'')} onClick={()=>pick(n)}>
          <i className={'c'+[3,0,1,4][i]}><Icon size={22}/></i>{tabs[n]}<strong>{rows.filter(r=>belongs(r,n)).length}</strong>
          <small>{['المنتجات وخياراتها','تحتاج مراجعة الكمية والتكلفة','المعتمدة من سلة','بين سلة والرصيد غير المحجوز في ميزان'][i]}</small></button>;
      })}</div>
      <section><nav>{tabs.map((t,i)=><button className={tab===i?'active':''} key={t} onClick={()=>pick(i)}>{t}<em>{rows.filter(r=>belongs(r,i)).length}</em></button>)}</nav>
        <div className="bar filters"><div className="line"><input type="search" aria-label="بحث المخزون" placeholder="ابحث باسم المنتج أو رقمه أو الخيار" value={q} onChange={e=>search(e.target.value)}/>
        <select aria-label="نوع المخزون" value={type} onChange={e=>kind(+e.target.value)}>{types.map((t,i)=><option key={t} value={i}>{t}</option>)}</select>
        <select aria-label="حالة المخزون" value={status} onChange={e=>{go(0);filter(+e.target.value);}}><option value="-1">كل الحالات</option>{states.map((t,i)=><option key={t} value={i}>{t}</option>)}</select></div><small>التكاليف بالريال للقطعة</small></div>
        <div className="scroll"><table><thead><tr>{['المنتج','الخيار','كمية سلة','تكلفة سلة','تكلفة الافتتاحي','متوسط تكلفة ميزان','الافتتاحي المعتمد','الفعلي','المحجوز','الموقوف','المتاح','الحالة','الإجراء'].map(h=><th key={h}>{h}</th>)}</tr></thead>
        <tbody>{found.slice(0,limit).map(r=><tr key={r.opening} className={r.p.salla_hidden?'salla-hidden':undefined}>
          <td><div className="name">
            <ProductThumb key={r.image||'empty'} src={r.image}/>
            <div><b>{r.p.name}</b><small>{r.p.sku}</small>{r.p.classification&&<small>{r.p.classification.physical?'سلعة فعلية في ميزان':'خدمة في سلة'}</small>}{r.p.salla_hidden&&<small className="visibility-label">مخفي في سلة</small>}{r.p.display_only&&<small>غير نشط · للعرض فقط</small>}</div></div></td>
          <td>{r.label}{r.type===2&&r.lots.some(l=>spec(l))&&<details><summary>تفصيل ميزان</summary>{Array.from(r.lots.reduce((map,l)=>{
            const key=spec(l)||'دون خيارات';
            return map.set(key,(map.get(key)||0)+l.physical);
          },new Map()),([name,n])=><div key={name}>{name} · {n}</div>)}</details>}</td><td>{r.unlimited?'غير محدود':r.quantity??'—'}</td><td>{money(r.cost)}</td><td>{money(r.openingCost)}</td><td>{money(r.unit)}</td>
          <td>{r.approved?(r.approved_quantity??'—'):'—'}</td>{['physical','reserved','held','available'].map(k=><td key={k}>{r[k]??'—'}</td>)}
          <td><span className={'badge c'+(r.state>4?2:r.state)}>{states[r.state]} {r.state===4&&<bdi>{r.quantityDifference>0?'+':''}{r.quantityDifference}</bdi>}</span>
          {r.valuationHold&&r.state!==7&&<small><span className="badge c2">{states[7]}</span></small>}
          {r.lots.some(l=>l.fulfillment_eligible&&l.financially_pending>0&&l.available>0)&&<small>متاح تشغيليًا – بانتظار الترحيل المحاسبي</small>}</td>
          <td>{r.p.id&&<button disabled={busy} onClick={()=>edit(r.p)}>طريقة التجهيز</button>}{r.p.classification&&<button disabled={busy} onClick={()=>classify(r)}>{r.p.classification.physical?'إعادة تصنيف كخدمة':r.state===0?'تصنيف كسلعة فعلية ومراجعة':'تصنيف كسلعة فعلية'}</button>}
          {(r.state!==0||!r.p.classification||r.p.classification.physical)&&<button disabled={busy} onClick={()=>open(r)}>{r.state===0?'مراجعة':r.state===7?'سبب الإيقاف':r.state===4?'فحص الفرق':'التفاصيل'}</button>}{r.state===0&&<button disabled={busy} onClick={()=>select({...r,excludeOnly:true})}>استبعاد</button>}</td>
        </tr>)}</tbody></table></div>
        <footer className="bar"><span>عرض {Math.min(found.length,limit)} من {found.length}</span>{found.length>limit&&<button onClick={()=>more(limit+60)}>عرض المزيد</button>}<span>— رصيد غير مثبت　 •　 0 كمية مؤكدة تساوي صفرًا</span></footer>
      </section>
      {editing&&<Preparation product={editing} close={()=>edit(null)} done={()=>{edit(null);notify("حُفظت طريقة التجهيز في ميزان");}}/>}
      {classifying&&<Classification row={classifying} close={()=>classify(null)} done={(msg,opening)=>{classify(null);load(false,msg,opening);}}/>}
      {row&&<Review row={row} catalog={data.catalog} close={()=>select(null)} onPolicy={result=>setData(current=>({...current,catalog:{...current.catalog,products:current.catalog.products.map(p=>p.id===result.product_id?applyInventoryOptionDefinition(p,result.product):p)}}))} done={msg=>{select(null);load(false,msg);}}/>}
    </>}
  </div>;
}

