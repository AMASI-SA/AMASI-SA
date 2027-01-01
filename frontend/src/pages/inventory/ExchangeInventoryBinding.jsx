import React,{useEffect,useRef,useState} from 'react';
import {loadExchangeInventoryContext,bindExchangeInventoryReplacement} from '../../services/exchangeInventory';
import {visibleOperationalRead} from '../operational/visibleOperationalRead';
import {messageFor} from '../operational/api';
import {Field,Notice} from '../operational/OpeningBalances';
import {readInventoryCommands,persistInventoryCommand,removeInventoryCommand} from '../operational/inventoryCommandStorage';

const hash=value=>typeof value==='string'&&/^[a-f0-9]{64}$/.test(value);
const uuid=value=>typeof value==='string'&&/^[a-f0-9]{8}-[a-f0-9]{4}-[1-5][a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/i.test(value);
const identifier=value=>typeof value==='string'&&value.length>0&&value.length<=256;
const positive=value=>Number.isInteger(value)&&value>0;
const amount=value=>value===null||value===undefined?'غير مثبت':String(value);
const statuses={not_linked:'لا يوجد ربط مثبت',no_linked_return_case:'لا توجد حالة مرتجع مربوطة',customer_keeps_item:'المعتمد إبقاء القطعة لدى العميل',unverified:'غير مثبت',not_reserved:'غير محجوز',reserved:'محجوز',active:'محجوز',components_reserved:'مكونات البدل محجوزة',components_consumed:'استهلاك المكونات مثبت',requires_reconciliation:'حركة البدل تحتاج مطابقة',awaiting_source_reconciliation:'بانتظار مطابقة بيانات الطلب الحالية',source_changed:'تغير طلب البدل بعد الربط',return_evidence_requires_review:'دليل إعادة التخزين يحتاج مراجعة',partial:'حجز أو صرف جزئي',partially_reserved:'حجز جزئي',partially_issued:'صرف جزئي',issued:'مصروف',consumed:'مصروف',cancelled:'ملغي',pending:'بالانتظار',pending_inspection:'بانتظار الفحص',awaiting_inspection:'بانتظار الفحص',inspected:'الفحص مثبت',restocked:'إعادة التخزين مثبتة',received:'استلام مثبت',not_received:'لا يوجد استلام مثبت'};
const state=value=>statuses[value]||'يحتاج تحققًا من أصل الحركة';
const sameLines=(first,second)=>JSON.stringify((first||[]).map(row=>({original_item_id:row.original_item_id,source_line_id:row.source_line_id,quantity:row.quantity})).sort((a,b)=>JSON.stringify(a).localeCompare(JSON.stringify(b))))===JSON.stringify((second||[]).map(row=>({original_item_id:row.original_item_id,source_line_id:row.source_line_id,quantity:row.quantity})).sort((a,b)=>JSON.stringify(a).localeCompare(JSON.stringify(b))));

function requestId(){
  if(globalThis.crypto?.randomUUID)return globalThis.crypto.randomUUID();
  if(!globalThis.crypto?.getRandomValues)throw Error('تعذر إنشاء معرف الربط؛ أعد فتح الصفحة.');
  const bytes=globalThis.crypto.getRandomValues(new Uint8Array(16));bytes[6]=(bytes[6]&15)|64;bytes[8]=(bytes[8]&63)|128;
  const hex=[...bytes].map(value=>value.toString(16).padStart(2,'0')).join('');
  return [hex.slice(0,8),hex.slice(8,12),hex.slice(12,16),hex.slice(16,20),hex.slice(20)].join('-');
}

function validCommand(command,caseId,sessionScope){
  const body=command?.body;
  if(command?.case_id!==caseId||command?.session_scope!==sessionScope||!uuid(body?.request_id)
      ||body.expected_session_scope!==sessionScope||!hash(body.expected_case_revision)
      ||!identifier(body.replacement_order_number)||!positive(body.expected_source_revision)
      ||!Array.isArray(body.lines)||!body.lines.length||body.lines.length>100||body.lines.some(row=>!identifier(row.original_item_id)||!identifier(row.source_line_id)||!positive(row.quantity))
      ||(body.return_case_id!==null&&body.return_case_id!==undefined&&!identifier(body.return_case_id)))throw Error('تعذر التحقق من طلب الربط المحفوظ؛ يلزم مراجعة حالته قبل إنشاء طلب آخر.');
}

function validContext(value,caseId,sessionScope,number){
  if(value?.schema_version!==1||value.read_only!==true||typeof value.enabled!=='boolean'
      ||value.session_scope!==sessionScope||value.capabilities?.view!==true||typeof value.capabilities?.bind!=='boolean'
      ||!hash(value.case_revision)||value.case?.case_id!==caseId||!identifier(value.case.original_order_number)
      ||!Array.isArray(value.case.items)||!value.case.items.length||value.case.items.length>100
      ||value.case.items.some(row=>!identifier(row.original_item_id)||!positive(row.quantity))
      ||!value.inbound||!value.outbound)throw Error('تعذر التحقق من حالة مخزون الاستبدال.');
  if(value.mapping_limits?.one_original_item_per_source_line!==true||value.mapping_limits?.requires_equal_case_units!==true
      ||value.mapping_limits?.supports_many_to_many!==false)throw Error('تعذر التحقق من حدود ربط أسطر الاستبدال.');
  if(value.candidate&&(value.candidate.order_number!==number||!positive(value.candidate.source_revision)
      ||!Array.isArray(value.candidate.items)||!value.candidate.items.length||value.candidate.items.length>100
      ||value.candidate.items.some(row=>!identifier(row.source_line_id)||!positive(row.quantity)||!Array.isArray(row.matching_original_item_ids))))throw Error('تعذر التحقق من أسطر طلب البدل.');
  if(value.link&&(value.link.case_id!==caseId||!identifier(value.link.replacement_order_number)||!Array.isArray(value.link.lines)
      ||!value.link.lines.length||value.link.lines.length>100||value.link.lines.some(row=>!identifier(row.original_item_id)||!identifier(row.source_line_id)||!positive(row.quantity))))throw Error('تعذر التحقق من أصل الربط المحفوظ.');
  return value;
}

function acknowledged(result,command){
  const link=result?.link,body=command.body;
  return result?.schema_version===1&&result.linked===true&&link?.case_id===command.case_id
    &&link.request_id===body.request_id&&link.replacement_order_number===body.replacement_order_number
    &&link.source_revision===body.expected_source_revision&&(link.return_case_id||null)===(body.return_case_id||null)
    &&sameLines(link.lines,body.lines);
}

export default function ExchangeInventoryBinding({caseId,sessionScope,onClose}){
  const base='mezan.inventory.exchange-link.v1:'+sessionScope+':'+encodeURIComponent(caseId);
  const [restored]=useState(()=>{try{return {commands:readInventoryCommands(base,command=>validCommand(command,caseId,sessionScope))};}catch(error){return {commands:[],error:error.message};}});
  const [pending,setPending]=useState(restored.commands),[storageError]=useState(restored.error||'');
  const [context,setContext]=useState(null),[error,setError]=useState(''),[message,setMessage]=useState('');
  const initialNumber=restored.commands[0]?.body.replacement_order_number||'';
  const [number,setNumber]=useState(initialNumber),[lookup,setLookup]=useState(initialNumber),[returnCase,setReturnCase]=useState(''),[selection,setSelection]=useState({});
  const [loading,setLoading]=useState(false),[busy,setBusy]=useState(false),[revision,setRevision]=useState(0);
  const [needsReview,setNeedsReview]=useState(false);
  const lane=useRef({}),lock=useRef(false),mounted=useRef(true);
  useEffect(()=>{mounted.current=true;return()=>{mounted.current=false;};},[]);
  useEffect(()=>{
    setContext(null);setError('');setSelection({});
    return visibleOperationalRead(async config=>validContext(await loadExchangeInventoryContext(caseId,lookup,config),caseId,sessionScope,lookup),{
      onStart:()=>setLoading(true),onData:value=>{
        setContext(value);setNeedsReview(false);
        const confirmed=pending.filter(command=>acknowledged({schema_version:1,linked:true,link:value.link},command));
        for(const command of confirmed)removeInventoryCommand(base,command);
        if(confirmed.length){setPending(current=>current.filter(command=>!confirmed.some(row=>row.body.request_id===command.body.request_id)));setMessage('ثبت الربط من قراءة أصله المحفوظ دون إعادة إرسال.');}
      },onError:e=>setError(e.response?messageFor(e):e.message),onEnd:()=>setLoading(false),
    },lane.current);
  },[caseId,sessionScope,lookup,revision]);
  const writable=context?.enabled===true&&context?.capabilities?.bind===true&&!context?.link&&!needsReview;
  const canLookUp=context?.enabled===true&&context?.capabilities?.view===true&&!context?.link;
  const disabled=busy||loading||pending.length>0||!!storageError;
  const change=(id,patch)=>setSelection(current=>({...current,[id]:{...(current[id]||{}),...patch}}));

  async function save(existing=null){
    if(lock.current||storageError||loading||!context?.enabled||context.capabilities?.bind!==true)return;
    if(!existing&&!writable)return;
    lock.current=true;setBusy(true);setError('');setMessage('');
    let command=existing;
    try{
      if(!command){
        if(pending.length||!context.candidate)throw Error('اقرأ طلب البدل الحالي وطابق أسطره أولًا.');
        const totals={};
        const lines=context.candidate.items.filter(item=>selection[item.source_line_id]?.selected).map(item=>{
          const selected=selection[item.source_line_id],quantity=Number(selected.quantity),original=context.case.items.find(row=>row.original_item_id===selected.original_item_id);
          if(!original||!item.matching_original_item_ids.includes(original.original_item_id)||!positive(quantity)||quantity!==item.quantity)throw Error('طابق كل سطر محدد مع السطر الأصلي والكمية الفعلية في طلب البدل.');
          totals[original.original_item_id]=(totals[original.original_item_id]||0)+quantity;
          if(totals[original.original_item_id]>original.quantity)throw Error('إجمالي البدل يتجاوز كمية السطر الأصلي في حالة الاستبدال.');
          return {original_item_id:original.original_item_id,source_line_id:item.source_line_id,quantity};
        });
        if(!lines.length)throw Error('اختر أسطر طلب البدل المراد ربطها.');
        if(lines.length!==context.candidate.items.length||context.case.items.some(item=>totals[item.original_item_id]!==item.quantity))throw Error('يلزم مطابقة جميع أسطر طلب البدل مع كميات حالة الاستبدال كاملة؛ صحح الطلب من مساره الأصلي عند وجود فرق.');
        command={case_id:caseId,session_scope:sessionScope,body:{request_id:requestId(),expected_session_scope:sessionScope,
          expected_case_revision:context.case_revision,replacement_order_number:context.candidate.order_number,
          expected_source_revision:context.candidate.source_revision,lines,return_case_id:returnCase.trim()||null}};
        validCommand(command,caseId,sessionScope);
        persistInventoryCommand(base,command);setPending([command]);
      }
      const result=await bindExchangeInventoryReplacement(caseId,command.body);
      if(!acknowledged(result,command))throw Error('وصل رد غير كافٍ لإثبات الربط؛ احتفظنا بالطلب للتحقق وإعادة المحاولة بالمعرف نفسه.');
      removeInventoryCommand(base,command);
      if(mounted.current){setPending(current=>current.filter(row=>row.body.request_id!==command.body.request_id));setMessage('ثبت ربط طلب البدل القائم. تبقى حركة المخزون في مسار الطلب الأصلي.');setRevision(value=>value+1);}
    }catch(error){
      if(command&&(error.response?.data?.detail?.not_applied===true||[400,422].includes(error.response?.status))){
        try{removeInventoryCommand(base,command);if(mounted.current){setPending(current=>current.filter(row=>row.body.request_id!==command.body.request_id));setNeedsReview(true);}}catch{}
      }
      if(mounted.current)setError(error.response?messageFor(error):error.message||'تعذر إثبات نتيجة الربط؛ أعد المحاولة بالطلب المحفوظ نفسه.');
    }finally{lock.current=false;if(mounted.current)setBusy(false);}
  }

  return <section className="op-card" dir="rtl" aria-label="مخزون الاستبدال">
    <header><h3>متابعة مخزون البدل</h3><button type="button" disabled={busy} onClick={onClose}>إغلاق متابعة المخزون</button></header>
    <p>شراء البديل أو تأكيد الشحنة في السجل المالي لا يثبت حجزًا أو صرفًا أو استلامًا مخزنيًا.</p>
    <Notice error={storageError||error} message={message}/>
    {needsReview&&<p role="alert">اقرأ الحالة وطلب البدل من جديد، ثم راجع المطابقة قبل أي محاولة جديدة.</p>}
    {loading&&<p role="status">جارٍ التحقق من الحالة الأصلية للاستبدال…</p>}
    {!!pending.length&&<section aria-label="طلبات ربط معلقة"><p>طلب ربط محفوظ بانتظار إثبات النتيجة. إعادة المحاولة تستخدم المعرف والبيانات نفسيهما.</p>{pending.map(command=><button type="button" key={command.body.request_id} disabled={busy||loading||!context?.enabled||context?.capabilities?.bind!==true} onClick={()=>save(command)}>إعادة محاولة الربط المحفوظ</button>)}</section>}
    {context&&<>
      <p>الحالة <bdi>{context.case.case_id}</bdi> · الطلب الأصلي <bdi>{context.case.original_order_number}</bdi></p>
      <dl><div><dt>خروج البدل</dt><dd>{state(context.outbound.state)} · المحجوز {amount(context.outbound.state==='not_linked'?null:context.outbound.reserved_quantity)} · المصروف {amount(context.outbound.state==='not_linked'?null:context.outbound.issued_quantity)}</dd></div>
        <div><dt>دخول المرتجع</dt><dd>{state(context.inbound.state)} · إعادة التخزين {amount(context.inbound.state==='no_linked_return_case'?null:context.inbound.restocked_quantity)}</dd></div></dl>
      {(context.outbound.component_reserved_units>0||context.outbound.component_consumed_units>0)&&<p>وحدات التجهيز: محجوزة {amount(context.outbound.component_reserved_units)}، مستهلكة {amount(context.outbound.component_consumed_units)}. استهلاك المكونات لا يثبت تسليم الطرد للشحن.</p>}
      {(context.outbound.shortages?.length>0||context.outbound.exceptions?.length>0)&&<p role="alert">يوجد نقص أو استثناء في مخزون طلب البدل؛ راجع حالته الأصلية قبل التجهيز أو الشحن.</p>}
      <p>الصرف يثبت من حركة طلب البدل، وإعادة التخزين تثبت من الاستلام والفحص وحركته المرتبطة. كل منهما مستقل.</p>
      {context.link?<><p>طلب البدل المربوط: <bdi>{context.link.replacement_order_number}</bdi></p><ul>{(context.link.lines||[]).map((line,index)=><li key={index}><bdi>{line.original_item_id}</bdi> ← <bdi>{line.source_line_id}</bdi> · الكمية {line.quantity}</li>)}</ul></>:!canLookUp?<p>ربط طلب البدل غير متاح ضمن الإعدادات أو الصلاحيات الحالية.</p>:<>
        <p>يشمل الربط كامل وحدات الحالة، ويرتبط كل بند بديل ببند أصلي واحد. اختلاف عدد الوحدات أو دمج عدة بنود أصلية في بند بديل واحد يحتاج مراجعة مستقلة.</p>
        <form onSubmit={event=>{event.preventDefault();if(!disabled&&number.trim()){setLookup(number.trim());setRevision(value=>value+1);}}}>
          <p>حدّد طلب البدل القائم من مسار الطلبات المعتاد، ثم راجع الأسطر والكميات قبل ربطه بهذه الحالة.</p>
          <Field label="رقم طلب البدل القائم"><input value={number} disabled={disabled} maxLength={180} onChange={event=>setNumber(event.target.value)}/></Field>
          <button type="submit" disabled={disabled||!number.trim()}>قراءة طلب البدل القائم</button>
        </form>
        {context.candidate&&<section aria-label="مطابقة أسطر البدل"><h4>مطابقة أسطر الطلب <bdi>{context.candidate.order_number}</bdi></h4><p>نسخة المصدر <bdi>{context.candidate.source_revision}</bdi>. طابق جميع الأسطر والكميات الفعلية مع حالة الاستبدال قبل الربط.</p>
          {!writable&&<p role="alert">هذا الطلب غير متاح للربط حاليًا؛ يلزم التحقق من أهليته وضوابط المخزون.</p>}
          <fieldset disabled={disabled||!writable}>{context.candidate.items.map(item=>{const chosen=selection[item.source_line_id]||{},originals=context.case.items.filter(row=>item.matching_original_item_ids.includes(row.original_item_id));return <div key={item.source_line_id} className="op-card">
            <label><input type="checkbox" aria-label={'اختيار سطر البدل '+item.source_line_id} checked={!!chosen.selected} onChange={event=>change(item.source_line_id,{selected:event.target.checked,original_item_id:chosen.original_item_id||(originals.length===1?originals[0].original_item_id:''),quantity:String(item.quantity)})}/>السطر <bdi>{item.source_line_id}</bdi> · المنتج <bdi>{item.product_id}</bdi> · الخيار <bdi>{item.variant_id||'—'}</bdi></label>
            <Field label={'السطر الأصلي المقابل '+item.source_line_id}><select value={chosen.original_item_id||''} onChange={event=>change(item.source_line_id,{original_item_id:event.target.value})}><option value="">اختر السطر الأصلي</option>{originals.map(row=><option key={row.original_item_id} value={row.original_item_id}>{row.original_item_id} · الكمية {row.quantity} · المنتج {row.product_id}</option>)}</select></Field>
            <Field label={'كمية البدل '+item.source_line_id}><input type="number" readOnly value={item.quantity}/></Field>
          </div>;})}
            <Field label="معرف حالة المرتجع القائمة إن وجدت"><input value={returnCase} maxLength={256} onChange={event=>setReturnCase(event.target.value)}/></Field>
          </fieldset><p>ربط حالة مرتجع قائمة لا يثبت دخول المخزون دون أصل الاستلام والفحص وحركة إعادة التخزين. توثّق هذه الخطوة العلاقة بالطلب؛ الحجز والصرف يبقيان في مساره المعتاد.</p>
          {writable&&<button type="button" disabled={disabled} onClick={()=>save()}>ربط طلب البدل القائم</button>}
        </section>}
      </>}
    </>}
    <button type="button" disabled={busy||loading} onClick={()=>setRevision(value=>value+1)}>{pending.length?'التحقق من نتيجة الربط':'إعادة قراءة حالة المخزون'}</button>
  </section>;
}
