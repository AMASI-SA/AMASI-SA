import React, {useEffect, useRef, useState} from 'react';
import {operationalApi as api, requestId, messageFor} from './api';
import {Field, Notice} from './OpeningBalances';
import {inventoryIdentity, inventoryVariant} from './inventoryIdentity';
import {inventoryPersonalizations, assignedQuantity} from './inventoryPersonalizations';
import PurchaseConfiguration, {purchaseConfigurationPayload, configurationDescription} from './PurchaseConfiguration';
import {visibleOperationalRead} from './visibleOperationalRead';
import InventoryPurchaseDraft, {readPurchaseDraft} from './InventoryPurchaseDraft';
import {resumePurchase,purchaseToday,validatePurchaseCommand} from './inventoryPurchaseWorkflow';
import {PurchaseReceiptStatus,PurchaseReceiptHistory} from './InventoryPurchaseReceipts';
import {readInventoryCommands,persistInventoryCommand,removeInventoryCommand} from './inventoryCommandStorage';

const today = purchaseToday;
const cents = value => { if(!/^\d+(\.\d{1,2})?$/.test(String(value))) throw Error('أدخل مبلغًا صحيحًا بمنزلتين عشريتين كحد أقصى.'); const [a,b='']=String(value).split('.'); const n=Number(a)*100+Number(b.padEnd(2,'0')); if(!Number.isSafeInteger(n))throw Error('المبلغ أكبر من الحد المسموح.'); return n; };
const money = n => (n/100).toFixed(2);
const unitLabel = unit => unit === 'piece' ? 'قطعة' : unit;
const fresh = () => ({supplier_id:'',invoice_number:'',invoice_date:today(),lines:[],note:''});

export default function InventoryPurchases({context,source='mezan2',mode='purchase',supplierId='',fixedSource=null}) {
  const scope=context.session_scope, storageKey=`mezan.operational.inventory.v1:${scope}`;
  const validateRecovery=command=>{if(!['purchase','payment'].includes(command.type)||command.body?.expected_session_scope!==scope||!command.body?.request_id)throw Error();if(command.workflow_version!==undefined)validatePurchaseCommand(command,scope);};
  const [recovery]=useState(()=>{try{const commands=readInventoryCommands(storageKey,validateRecovery);return {command:commands[0]};}catch{return {error:'تعذر قراءة العملية المحفوظة؛ تحقق من التخزين قبل المتابعة.'};}});
  const [pending,setPending]=useState(recovery.command),[error,setError]=useState(recovery.error||''),[message,setMessage]=useState('');
  const [initialDraft]=useState(()=>readPurchaseDraft(storageKey+':draft'));
  const [draftVersion,setDraftVersion]=useState(0),[lastInvoice,setLastInvoice]=useState(null);
  const [form,setForm]=useState(()=>initialDraft?.form||fresh()),[catalog,setCatalog]=useState([]),[suppliers,setSuppliers]=useState([]),[accounts,setAccounts]=useState([]);
  const [rows,setRows]=useState([]),[stock,setStock]=useState([]),[loading,setLoading]=useState(true),[busy,setBusy]=useState(false),[loadVersion,setLoadVersion]=useState(0),[loadFailed,setLoadFailed]=useState(false);
  const [locations,setLocations]=useState([]),[reportSearch,setReportSearch]=useState(''),[reportDate,setReportDate]=useState('');
  const [payment,setPayment]=useState(null),[lookup,setLookup]=useState({supplier_id:supplierId,invoice_number:''}),[invoiceRead,setInvoiceRead]=useState(null),lock=useRef(false),readLane=useRef({});
  const writable=context.status==='active'&&!!context.permissions?.move, readable=mode!=='purchase'&&!!context.permissions?.reports;
  const entry=mode==='purchase'&&writable, paying=mode==='payment'&&writable;
  const disabled=!writable||loading||loadFailed||busy||!!pending||!!recovery.error;
  useEffect(()=>{
    if(mode==='reports') return visibleOperationalRead(config => readable ? api.inventoryPurchases(config) : Promise.resolve({items:[],stock:[]}), {
      onStart:()=>{setLoading(true);setLoadFailed(false);setError(recovery.error||'');},
      onData:result=>{setRows(result.items);setStock(result.stock);},
      onError:error=>{setError(messageFor(error));setLoadFailed(true);},
      onEnd:()=>setLoading(false),
    },readLane.current);
    setRows([]);setStock([]);setCatalog([]);setSuppliers([]);setAccounts([]);
    return visibleOperationalRead(async config=>{
      const results=await Promise.allSettled([readable?api.inventoryPurchases(config):Promise.resolve({items:[],stock:[]}),entry?api.inventoryCatalog(true,config):Promise.resolve({items:[]}),(entry||paying)?api.entities('supplier',{...config,params:{...config.params,entry_only:true}}):Promise.resolve({items:[]}),...(paying?['bank','cash','employee_custody'].map(kind=>api.entities(kind,{...config,params:{...config.params,entry_only:true}}).then(r=>r.items.map(a=>({...a,kind})))):[])]);
      const failed=results.find(result=>result.status==='rejected');
      if(failed)throw failed.reason;
      return results.map(result=>result.value);
    },{
      onStart:()=>{setLoading(true);setLoadFailed(false);setError(recovery.error||'');},
      onData:([result,products,entities,...sources])=>{setRows(result.items);setStock(result.stock);setCatalog(products.products?[...products.products,...products.items.filter(i=>i.kind==='component').map(i=>({...i,options:[]}))]:products.items);setLocations(products.locations||[]);setSuppliers(entities.items.filter(a=>a.ready!==false&&a.settings_complete!==false));setAccounts(sources.flat().filter(a=>a.ready!==false&&a.settings_complete!==false).filter(a=>!fixedSource||`${a.kind}:${a.id}`===fixedSource));},
      onError:e=>{setError(messageFor(e));setLoadFailed(true);},onEnd:()=>setLoading(false),
    },readLane.current);
  },[readable,writable,entry,paying,loadVersion,recovery.error,fixedSource,mode,scope]);
  useEffect(()=>{
    if(!paying||!invoiceRead||invoiceRead.scope!==scope)return;
    return visibleOperationalRead(config=>api.inventoryPurchaseEntry(invoiceRead.supplier_id,invoiceRead.invoice_number,config),{
      onStart:()=>{setLoading(true);setError('');setRows([]);setPayment(null);},
      onData:row=>setRows([row]),onError:e=>setError(messageFor(e)),onEnd:()=>setLoading(false),
    },readLane.current);
  },[invoiceRead,paying,scope]);
  const totals=()=>form.lines.reduce((sum,line)=>{const q=Number(line.quantity);if(!Number.isSafeInteger(q)||q<=0)throw Error('الكمية يجب أن تكون عددًا صحيحًا موجبًا.'); const n=q*cents(line.unit_price),t=cents(line.tax);if(!Number.isSafeInteger(n+t+sum.gross))throw Error('الإجمالي أكبر من الحد المسموح.');return {net:sum.net+n,tax:sum.tax+t,gross:sum.gross+n+t};},{net:0,tax:0,gross:0});
    async function saveWorkflow(prepared,usePrepared=false){
    if(lock.current||!entry||!writable||recovery.error)return;
    lock.current=true;setBusy(true);setError('');setMessage('');
    let current=usePrepared?prepared:(pending||prepared);
    const persist=command=>{current=command;persistInventoryCommand(storageKey,command);setPending(command);};
    try{
      validatePurchaseCommand(current,scope);
      if(!pending)persist(current);
      const freshContext=await api.context();
      if(freshContext.session_scope!==scope||!freshContext.permissions?.move||freshContext.status!=='active')throw Error('تغيرت الجلسة أو الصلاحية؛ احتفظنا بالعملية للتحقق.');
      current=await resumePurchase(current,api,persist);
      removeInventoryCommand(storageKey,current);
      setPending(readInventoryCommands(storageKey,validateRecovery)[0]||null);setForm(fresh());setDraftVersion(value=>value+1);setLastInvoice(current.invoice);
      setMessage('تم اعتماد الفاتورة '+current.invoice.invoice_number+' · '+(current.receipt?'تم تسجيل الاستلام المحدد':'بانتظار الاستلام')+' · '+(current.payment?'تم تسجيل السداد المحدد':'آجلة غير مسددة'));
    }catch(reason){
      const definitive=reason.notApplied||reason.response?.data?.detail?.not_applied||[400,422].includes(reason.response?.status);
      if(current?.phase==='invoice'&&!current.invoice&&definitive){removeInventoryCommand(storageKey,current);setPending(readInventoryCommands(storageKey,validateRecovery)[0]||null);}
      else if(current?.invoice&&definitive){try{persist({...current,correctable_step:current.phase});}catch{setPending({...current,correctable_step:current.phase});}}
      const detail=reason.response?messageFor(reason):reason.message;
      setError((current?.invoice?'الفاتورة محفوظة؛ لم تكتمل مرحلة '+(current.phase==='receipt'?'الاستلام':'السداد')+'. ':'')+detail);
    }finally{lock.current=false;setBusy(false);}
  }
  function correctPending(action){
    if(lock.current||!pending?.invoice||pending.correctable_step!==pending.phase)return;
    let corrected={...pending,correctable_step:null};
    if(pending.phase==='receipt'){
      if(action==='preview'){delete corrected.receipt_body;}
      else corrected={...corrected,receipt:null,receipt_body:null,phase:'payment'};
    }else if(pending.phase==='payment'&&action==='later')corrected={...corrected,payment:null,phase:'complete'};
    else return;
    try{validatePurchaseCommand(corrected,scope);persistInventoryCommand(storageKey,corrected);setPending(corrected);}
    catch(reason){setError(reason.message);return;}
    saveWorkflow(corrected,true);
  }
  async function save(type){
    if(lock.current||!writable||recovery.error||mode==='reports'||(pending&&pending.type!==(paying?'payment':'purchase')))return;lock.current=true;setBusy(true);setError('');setMessage('');
    let command=pending;
    try{
      if(!command){let body;
        if(type==='purchase'){
          if(!form.supplier_id||!form.invoice_number.trim()||!form.invoice_date||!form.lines.length)throw Error('اختر المورد والمنتجات وأكمل بيانات الفاتورة.');totals();
          body={...form,invoice_number:form.invoice_number.trim(),lines:form.lines.map(line=>({item_id:line.item_id,kind:line.kind,...inventoryVariant(line),...inventoryPersonalizations(line),...purchaseConfigurationPayload(line),quantity:Number(line.quantity),unit_price:line.unit_price,tax:line.tax}))};
        }else{
          const account=accounts.find(a=>`${a.kind}:${a.id}`===payment?.account);if(!payment||!account||cents(payment.amount)<=0||cents(payment.amount)>cents(payment.row.outstanding))throw Error('اختر مصدر الدفع ومبلغًا لا يتجاوز المتبقي.');
          body={party_type:'supplier',party_id:payment.row.supplier_id,kind:'payment',direction:'outgoing',currency:'SAR',source_account_type:account.kind,bank_id:account.id,amount:payment.amount,allocations:[{obligation_id:payment.row.obligation_id,amount:payment.amount}],reference:payment.reference||'',source,receipt_id:null,business_date:today()};
        }
        command={type,...(type==='payment'?{lookup:{supplier_id:payment.row.supplier_id,invoice_number:payment.row.invoice_number}}:{}),body:{...body,request_id:requestId(),expected_session_scope:scope}};persistInventoryCommand(storageKey,command);setPending(command);
      }
      const current=await api.context();if(current.session_scope!==scope||!current.permissions?.move||current.status!=='active')throw Error('تغيرت الجلسة أو الصلاحية؛ احتفظنا بالعملية للتحقق.');
      const result=command.type==='purchase'?await api.saveInventoryPurchase(command.body):await api.movement(command.body);
      removeInventoryCommand(storageKey,command);setPending(readInventoryCommands(storageKey,validateRecovery)[0]||null);setForm(fresh());setPayment(null);setMessage('تم حفظ العملية التشغيلية');
      // The write response may show the author's invoice without granting report access.
      if(!readable&&command.type==='purchase'&&result?.id){setRows([result]);setMessage(`تم حفظ الفاتورة ${result.invoice_number} · الإجمالي ${result.gross} ريال`);}
      if(!readable&&command.type==='payment'&&command.lookup)setInvoiceRead({...command.lookup,scope});
      if(readable)setLoadVersion(v=>v+1);
    }catch(e){if(command&&(e.response?.data?.detail?.not_applied||[400,422].includes(e.response?.status))){removeInventoryCommand(storageKey,command);setPending(readInventoryCommands(storageKey,validateRecovery)[0]||null);}setError(e.response?messageFor(e):e.message);}
    finally{lock.current=false;setBusy(false);}
  }
  return <section dir="rtl" className="op-inventory mz-operational-purchase"><h2>{mode==='reports'?'فواتير وكميات المشتريات':mode==='payment'?'سداد فاتورة مورد':'شراء المخزون'}</h2>{entry&&<p>أكمل صنفًا واحدًا وأضفه إلى المسودة، ثم احفظ مسودة مستقلة أو راجع الاستلام والسداد واعتمد الفاتورة.</p>}<Notice error={error} message={message}/>
    {mode==='reports'&&readable&&<button type="button" disabled={loading||busy} onClick={()=>setLoadVersion(v=>v+1)}>تحديث المشتريات</button>}
    {(entry||paying)&&<button type="button" disabled={loading||busy||!!pending} onClick={()=>{setInvoiceRead(null);setLoadVersion(v=>v+1);}}>تحديث بيانات المشتريات</button>}
    {loading&&<p role="status">جارٍ تحميل المشتريات…</p>}{loadFailed&&<button disabled={loading||busy} onClick={()=>setLoadVersion(v=>v+1)}>إعادة تحميل بيانات المشتريات</button>}
    {pending&&<div className="op-card"><p>{pending.invoice?'حُفظت الفاتورة '+pending.invoice.invoice_number+'؛ نتابع المرحلة المتبقية دون تكرار الفاتورة أو الاستلام أو الخصم.':'عملية محفوظة بانتظار تأكيد النتيجة؛ أعد المحاولة بالبيانات نفسها.'}</p>{((entry&&pending.type==='purchase')||(paying&&pending.type==='payment'))?<button disabled={busy||!writable} onClick={()=>pending.workflow_version===1?saveWorkflow(pending):save(pending.type)}>إعادة محاولة الحفظ</button>:<p>{pending.type==='purchase'?'تابع العملية من صفحة شراء المخزون.':'تابع العملية من الموردين ← سداد فاتورة مخزون.'}</p>}</div>}
    {entry&&pending?.correctable_step===pending?.phase&&pending?.invoice&&<section className="mz-invoice-guard" aria-label="متابعة المرحلة المتبقية"><p>لم تُطبق المرحلة المتبقية؛ الفاتورة المحفوظة لن تتكرر.</p><div className="mz-invoice-actions">{pending.phase==='receipt'&&<button type="button" disabled={busy} onClick={()=>correctPending('preview')}>تحديث مراجعة الاستلام والمحاولة</button>}<button type="button" disabled={busy} onClick={()=>correctPending('later')}>{pending.phase==='receipt'?'متابعة الاستلام لاحقًا':'متابعة السداد لاحقًا'}</button></div></section>}
    {entry&&<InventoryPurchaseDraft key={draftVersion} form={form} onChange={setForm} catalog={catalog} locations={locations} suppliers={suppliers} disabled={disabled} context={context} draftKey={storageKey+':draft'} initialDraft={draftVersion===0?initialDraft:null} onApprove={saveWorkflow}/>}
    {entry&&lastInvoice&&<section className="op-card" aria-label="الفاتورة المحفوظة"><h3>تم حفظ الفاتورة {lastInvoice.invoice_number}</h3><p>يمكن متابعة استلامها وسدادها من فواتير شراء المخزون.</p><div className="mz-invoice-actions"><a className="mz-inventory-button" href={'/inventory-v2?tab=receipts&invoice='+encodeURIComponent(lastInvoice.id)}>تسجيل استلام / مراجعة الاستلام</a><a className="mz-inventory-button" href="/inventory-v2?tab=purchases">عرض فواتير الشراء</a></div></section>}
    {paying&&<fieldset disabled={disabled} className="op-card"><legend>سداد فاتورة معروفة</legend><Field label="مورد الفاتورة للسداد"><select disabled={!!supplierId} value={lookup.supplier_id} onChange={e=>{setLookup({...lookup,supplier_id:e.target.value});setInvoiceRead(null);setRows([]);setPayment(null);}}><option value="">اختر المورد</option>{suppliers.map(s=><option key={s.id} value={s.id}>{s.name}</option>)}</select></Field><Field label="رقم الفاتورة للسداد"><input value={lookup.invoice_number} onChange={e=>{setLookup({...lookup,invoice_number:e.target.value});setInvoiceRead(null);setRows([]);setPayment(null);}}/></Field><button disabled={!lookup.supplier_id||!lookup.invoice_number.trim()} onClick={()=>setInvoiceRead({supplier_id:lookup.supplier_id,invoice_number:lookup.invoice_number.trim(),scope})}>عرض الفاتورة للسداد</button></fieldset>}
    {mode==='reports'&&<><p>توضح الفواتير الكميات المشتراة. المخزون الفعلي غير مثبت إلا بدفعات الاستلام المسجلة؛ سداد المورد مستقل عن الاستلام.</p><Field label="بحث في فواتير المشتريات"><input value={reportSearch} onChange={e=>setReportSearch(e.target.value)}/></Field><Field label="تاريخ المشتريات"><input type="date" value={reportDate} onChange={e=>setReportDate(e.target.value)}/></Field></>}{(readable||(paying&&rows.length>0))&&<><h3>{readable?'المشتريات المسجلة':'الفاتورة المحددة للسداد'}</h3>{!loading&&!loadFailed&&!rows.length&&<p>لا توجد مشتريات مسجلة حتى الآن.</p>}{rows.filter(row=>(!supplierId||row.supplier_id===supplierId)&&(!reportDate||row.invoice_date===reportDate)&&(!reportSearch||[row.supplier_name,row.invoice_number,...row.lines.map(l=>l.name+' '+configurationDescription(l))].join(' ').toLowerCase().includes(reportSearch.trim().toLowerCase()))).map(row=><article className="op-card" key={row.id}><h4>{row.supplier_name} · {row.invoice_number}</h4><PurchaseReceiptStatus invoice={row}/><p>{row.invoice_date} · الصافي {row.net} · الضريبة {row.tax} · الإجمالي {row.gross} ر.س</p>{row.invoice_currency==='USD'&&<p>عملة المورد USD · سعر الصرف الفعلي {row.exchange_rate} ريال لكل دولار</p>}{row.lines.map(l=><div key={inventoryIdentity(l)}><p>{l.image_url&&<img src={l.image_url} alt={l.name} width="48" height="48"/>}{l.name} · المشتراة {l.quantity} {unitLabel(l.unit)} · المرتجعة {l.returned_quantity??0} · المتبقية {l.remaining_quantity??l.quantity}</p><p>{configurationDescription(l)} {l.location_name?' · الموقع '+l.location_name:''}</p>{row.receipt_tracking_version===1&&<p>المستلمة {l.received_quantity} · المتبقية للاستلام {l.pending_receipt_quantity}</p>}<p>تكلفة الوحدة {l.unit_price??'غير مثبت'}{l.landed_unit_cost? ' · التكلفة بعد التوزيع '+l.landed_unit_cost:''} · الصافي {l.net??'غير مثبت'} · الضريبة {l.tax??'غير مثبت'} · الإجمالي {l.gross??'غير مثبت'}</p>{l.price_basis&&<p>{l.price_basis==='line_total'?'إجمالي البند المدخل '+l.source_line_total:'سعر الوحدة المدخل '+l.source_unit_price} {row.invoice_currency==='USD'?'USD':'ر.س'} · إجمالي البند الأصلي {l.source_line_total}</p>}{l.supplier_product_url&&<p>رابط المنتج لدى المورد <span dir="ltr">{l.supplier_product_url}</span></p>}{!!l.personalizations?.length&&<div><strong>توزيع الكمية المشتراة الأصلي حسب الخيارات</strong>{l.personalizations.map((p,i)=><p key={i}>{p.values?.length?p.values.map(v=>`${v.option_name}: ${v.value}`).join(' · '):p.name} · {p.quantity} {unitLabel(l.unit)}</p>)}<p>بدون تخصيص · {l.unallocated_quantity??(Number(l.quantity)-assignedQuantity(l))} {unitLabel(l.unit)}</p></div>}</div>)}<PurchaseReceiptHistory invoice={row}/>{mode==='reports'&&context.can_manage_inventory_opening===true&&row.receipt_tracking_version===1&&<a className="mz-inventory-button" href={'/inventory-v2?tab=receipts&invoice='+encodeURIComponent(row.id)}>{row.can_receive?'تسجيل استلام':'عرض سجل الاستلام'}</a>}<p>المسدد {row.settled} · المتبقي {row.outstanding}</p>{paying&&Number(row.outstanding)>0&&<button disabled={disabled} onClick={()=>setPayment({row,amount:row.outstanding,account:fixedSource?(accounts.some(a=>`${a.kind}:${a.id}`===fixedSource)?fixedSource:''):accounts.some(a=>a.kind==='bank'&&a.id===context.operational_banks?.default_bank_id)?`bank:${context.operational_banks.default_bank_id}`:'',reference:''})}>سداد الفاتورة {row.invoice_number}</button>}</article>)}
      {mode==='reports'&&<><h3>إجمالي الكميات المشتراة</h3>{!loading&&!loadFailed&&!stock.length&&<p>لا توجد كميات مشتراة مسجلة حتى الآن.</p>}</>}{(mode==='reports'?stock:[]).map(l=><p key={inventoryIdentity(l)}>{l.name} · المشتراة {l.quantity} {unitLabel(l.unit)} · المرتجعة {l.returned_quantity??0} · المتبقية {l.remaining_quantity??l.quantity}</p>)}
    </>}
    {payment&&paying&&<fieldset className="op-card" disabled={disabled}><legend>سداد فاتورة {payment.row.invoice_number}</legend><Field label="مصدر السداد"><select disabled={!!fixedSource} value={payment.account} onChange={e=>setPayment({...payment,account:e.target.value})}><option value="">اختر بنكًا أو صندوقًا أو عهدة</option>{accounts.map(a=><option key={`${a.kind}:${a.id}`} value={`${a.kind}:${a.id}`}>{a.name}</option>)}</select></Field><Field label="مبلغ السداد"><input inputMode="decimal" value={payment.amount} onChange={e=>setPayment({...payment,amount:e.target.value})}/></Field><Field label="مرجع السداد الاختياري"><input value={payment.reference} onChange={e=>setPayment({...payment,reference:e.target.value})}/></Field><button onClick={()=>save('payment')}>حفظ السداد</button></fieldset>}
    {!writable&&!readable&&<p role="alert">{!context.permissions?.move ? 'لا تتوفر صلاحية للمشتريات التشغيلية.' : context.status==='draft' ? 'شراء المخزون متاح بعد إنهاء الأرصدة الافتتاحية؛ لم يبدأ النظام التشغيلي بعد.' : 'المشتريات متوقفة لأن النظام للقراءة فقط.'}</p>}
  </section>;
}
