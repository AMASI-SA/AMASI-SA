import React, {useRef, useState} from 'react';
import {operationalApi as api, requestId, messageFor} from './api';
import {Field} from './OpeningBalances';
import {purchaseToday} from './inventoryPurchaseWorkflow';
import {configurationDescription} from './PurchaseConfiguration';

export default function PurchaseReturn({scope, invoice, refresh}) {
  const [selected,setSelected]=useState('');
  const [qty,setQty]=useState('1');
  const [date,setDate]=useState(purchaseToday);
  const [reference,setReference]=useState('');
  const [preview,setPreview]=useState(null);
  const [accepted,setAccepted]=useState(false);
  const [error,setError]=useState('');
  const [busy,setBusy]=useState(false);
  const lock=useRef(false);
  const history=invoice.return_history || [];
  const pending=history.find(row=>!row.credit_id);
  const lots=(invoice.receipt_history || []).flatMap(r=>r.lines.map(l=>({...l,date:r.receipt_date})))
    .filter(row=>row.returnable_quantity>0);
  const lot=lots.find(row=>row.proof_id===selected);
  const source=pending || lot;
  const line=source && invoice.lines.find(row=>row.line_id===source.invoice_line_id);
  const amounts=pending?.amounts || preview?.amounts;
  if(!history.length&&!lots.length)return null;
  async function act(){
    if(lock.current||!line||!reference.trim()||!date)return;
    lock.current=true;setBusy(true);setError('');
    try{
      if(pending){
        if(!accepted)return;
        const body={request_id:requestId(),expected_session_scope:scope,invoice_id:invoice.id,
          kind:'return',reference:reference.trim(),accepted:true,business_date:date,
          physical_return_id:pending.id,confirmed_values:pending.amounts,
          lines:[{item_id:line.item_id,kind:line.kind,variant_id:line.variant_id||null,
            purchase_line_key:line.purchase_line_key||null,quantity:pending.quantity}]};
        const saved=await api.saveSupplierAdjustment(body);
        if(!saved?.adjustments?.some(a=>a.physical_return_id===pending.id))throw Error('لم يصل تأكيد الدائن.');
        refresh('سُجّل دائن المورد على الفاتورة الأصلية دون حركة بنكية.');
      }else if(!preview){
        const body={request_id:requestId(),expected_session_scope:scope,reference:reference.trim(),
          line_id:lot.line_id,proof_id:lot.proof_id,location_id:lot.location_id,quantity:Number(qty),return_date:date};
        const row=await api.previewPurchaseReturn(invoice.id,lot.receipt_id,body);
        if(!row?.preview_hash||row.proof_id!==lot.proof_id||row.quantity!==body.quantity||!row.amounts)
          throw Error('تعذّر التحقق من مطابقة دفعة الاستلام.');
        setPreview({body:{...body,preview_hash:row.preview_hash},amounts:row.amounts});
      }else{
        const event=await api.savePurchaseReturn(invoice.id,lot.receipt_id,preview.body);
        if(!event?.id||event.proof_id!==lot.proof_id||event.financial_effect!=='none')
          throw Error('لم يصل تأكيد الخروج.');
        refresh('ثبت خروج الكمية. راجع إشعار المورد قبل تسجيل الدائن.');
      }
    }catch(e){
      setError(e.response?messageFor(e):'تعذّر تأكيد النتيجة. حدّث سجل الفاتورة قبل تكرار الإجراء.');
    }finally{lock.current=false;setBusy(false);}
  }
  return <fieldset className="mz-receipt-form" disabled={busy}>
    <legend>{pending?'مطابقة دائن المورد':'إرجاع من دفعة مستلمة'}</legend>
    {history.map(e=><p key={e.id}>مستند خروج {e.reference} · {e.quantity} · {e.return_date} · {e.credit_id?'سُجّل الدائن':'بانتظار الدائن'}</p>)}
    {!pending&&lots.length>0&&<Field label="دفعة الاستلام والموقع">
      <select value={selected} disabled={!!preview} onChange={e=>{setSelected(e.target.value);setQty('1');}}>
        <option value="">اختر الدفعة الأصلية</option>
        {lots.map(l=><option key={l.proof_id} value={l.proof_id}>{l.name} · {l.location_name} · {l.date} · {l.receipt_id.slice(-8)} · سطر {Number(l.source_line_id)+1} · {l.unit_cost} ر.س · المتاح للإرجاع {l.returnable_quantity}</option>)}
      </select></Field>}
    {line&&<>
      <p>{line.name} · {configurationDescription(line)} · {source.receipt_id.slice(-8)}</p>
      <div className="mz-invoice-meta">
        {!pending&&<Field label="الكمية المرتجعة"><input type="number" step="1" min="1" max={lot.returnable_quantity} disabled={!!preview} value={qty} onChange={e=>setQty(e.target.value)}/></Field>}
        <Field label={pending?'رقم إشعار الدائن من المورد':'مرجع مستند الخروج'}><input disabled={!!preview} maxLength={160} value={reference} onChange={e=>{setReference(e.target.value);setAccepted(false);}}/></Field>
        <Field label={pending?'تاريخ الدائن':'تاريخ الإرجاع'}><input type="date" disabled={!!preview} min={pending?.return_date||lot?.date} max={purchaseToday()} value={date} onChange={e=>{setDate(e.target.value);setAccepted(false);}}/></Field>
      </div>
      {amounts&&<p>الصافي {amounts.net} · الضريبة {amounts.tax} · الإجمالي {amounts.gross} ر.س</p>}
      {pending?<label><input type="checkbox" checked={accepted} onChange={e=>setAccepted(e.target.checked)}/> أؤكد قبول المورد للمرتجع ومطابقة المبلغ والضريبة مع إشعاره</label>
        :<p>تأكيد الخروج يخصم الكمية من الموقع فقط. يبقى رصيد المورد حتى اعتماد الدائن.</p>}
      <div className="mz-invoice-actions">
        <button type="button" className="op-primary" disabled={!reference.trim()||!date||date>purchaseToday()||
          (pending?(!accepted||date<pending.return_date):(!Number.isSafeInteger(Number(qty))||Number(qty)<1||Number(qty)>lot.returnable_quantity||date<lot.date))}
          onClick={act}>{pending?'اعتماد دائن المورد':preview?'تأكيد خروج الكمية':'معاينة المرتجع'}</button>
        {preview&&<button type="button" onClick={()=>setPreview(null)}>تعديل</button>}
      </div>
    </>}
    {error&&<p role="alert">{error}</p>}
  </fieldset>;
}
