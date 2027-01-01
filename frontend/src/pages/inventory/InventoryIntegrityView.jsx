import React,{useEffect,useRef,useState} from 'react';
import {ArrowsClockwise,WarningCircle} from '@phosphor-icons/react';
import {loadInventoryIntegrity} from '../../services/inventoryIntegrity';
import {visibleOperationalRead} from '../operational/visibleOperationalRead';
import {messageFor} from '../operational/api';
import {inventoryDisplay,inventoryUnit} from '../../components/inventory/suite/InventoryProjectionViews';

const states={active:'محجوز',partial:'حجز جزئي',partially_reserved:'حجز جزئي',exceptions:'يحتاج مراجعة',not_reserved:'غير محجوز',cancelled:'ملغي',blocked:'يحتاج مراجعة',unverified:'غير مثبت',pending:'بالانتظار',queued:'بالانتظار',retry:'بانتظار إعادة المحاولة',processing:'قيد المعالجة',done:'اكتملت المراجعة',reserved:'محجوز',consumed:'مصروف',released:'محرر'};
const movements={inventory_reserved:'حجز',inventory_released:'تحرير حجز',inventory_issue:'صرف فعلي',inventory_reservation_delta:'تعديل حجز',inventory_partial_issue:'صرف جزئي'};
const observerStates={matched:'متطابق ضمن النطاق',differences:'توجد فروقات',partial:'تغطية جزئية',unverified:'غير مثبتة'};
const findings={inventory_source_fence_missing:'لا يوجد تقييم مخزون مثبت لهذا المصدر',inventory_source_revision_unverified:'يلزم تقييم نسخة الطلب الحالية',inventory_shortage:'كمية غير محجوزة تحتاج معالجة',cancelled_order_active_reservation:'حجز نشط على طلب ملغي',inventory_history_window_incomplete:'نافذة سجل الحركات غير مكتملة',duplicate_inventory_decision:'أكثر من تقييم مخزون لنفس الطلب',inventory_intake_retry:'المعالجة تنتظر إعادة المحاولة',inventory_intake_pending:'الحجز في قائمة الانتظار',inventory_intake_processing:'الحجز قيد المعالجة'};
const actions={review_original_issue_history:'مراجعة الصرف الأصلي قبل اقتراح التصحيح',review_cancellation_release:'مراجعة تحرير المتبقي من الحجز',evaluate_current_source_and_reservations:'مراجعة الطلب الحالي والحجوزات قبل اقتراح التصحيح'};
const stamp=value=>{const date=value?new Date(value):null;return date&&!Number.isNaN(date.getTime())?date.toLocaleString('ar-SA-u-ca-gregory',{timeZone:'Asia/Riyadh'}):'غير متاح';};
const state=value=>states[value]||'غير مثبت';
function totalsByUnit(rows){
  const groups=new Map();
  for(const row of rows){
    const unit=row.unit||'unknown';
    if(!groups.has(unit))groups.set(unit,{unit,physical:0,reserved:0,held:0,available:0});
    const group=groups.get(unit);
    for(const field of ['physical','reserved','held','available']){
      if(group[field]===null)continue;
      if(typeof row[field]!=='number'||!Number.isFinite(row[field]))group[field]=null;
      else group[field]+=row[field];
    }
  }
  return [...groups.values()];
}

export default function InventoryIntegrityView({allowed=false,scope}){
  const [result,setResult]=useState(null),[error,setError]=useState(''),[loading,setLoading]=useState(false),[version,setVersion]=useState(0);
  const [search,setSearch]=useState(''),[order,setOrder]=useState(''),[cursor,setCursor]=useState(null),[selected,setSelected]=useState('');
  const lane=useRef({});
  useEffect(()=>{
    setResult(null);setError('');setSelected('');
    if(!allowed){setLoading(false);return;}
    return visibleOperationalRead(async config=>{
      const data=await loadInventoryIntegrity({...(order?{order_number:order}:{}),...(cursor?{cursor}:{})},config);
      if(data?.schema_version!=='inventory-integrity-v1'||data.read_only!==true||data.stock_write_performed!==false
          ||!Array.isArray(data.orders)||!Array.isArray(data.balances)||!Array.isArray(data.movements)
          ||!Array.isArray(data.correction_preview)||typeof data.window_complete!=='boolean')throw Error('invalid_inventory_integrity');
      return data;
    },{onStart:()=>setLoading(true),onData:setResult,onError:e=>setError(messageFor(e)),onEnd:()=>setLoading(false)},lane.current);
  },[allowed,scope,version,order,cursor]);
  if(!allowed)return <p role="alert">لوحة سلامة المخزون متاحة للمالك فقط.</p>;
  const inspected=(result?.orders||[]).find(row=>row.order_number===selected);
  return <section className="mz-stock-workspace" dir="rtl" aria-label="سلامة المخزون">
    <header className="mz-stock-header"><div><span>ميزان 2 · المخزون</span><h1>سلامة المخزون والحجوزات</h1><p>متابعة الحجز والنقص والأخطاء من الطلب والحركة الأصليين.</p></div>
      <button type="button" disabled={loading} onClick={()=>setVersion(value=>value+1)}><ArrowsClockwise size={18} className={loading?'animate-spin':''}/>تحديث المراجعة</button></header>
    <form className="mz-stock-filters" onSubmit={event=>{event.preventDefault();setOrder(search.trim());setCursor(null);}}>
      <label>رقم الطلب<input aria-label="رقم طلب مراجعة المخزون" value={search} onChange={event=>setSearch(event.target.value)} maxLength={180}/></label>
      <button type="submit" disabled={loading}>مراجعة الطلب</button>
      {order&&<button type="button" onClick={()=>{setOrder('');setSearch('');setCursor(null);}}>عرض كل الطلبات</button>}
    </form>
    {loading&&<p role="status">جارٍ قراءة الحجوزات والحركات…</p>}
    {error&&<p role="alert" className="mz-stock-notice is-error"><WarningCircle size={20}/>{error}</p>}
    {!loading&&!error&&result&&<>
      <p>آخر قراءة: {stamp(result.observed_at)} · نسخة المخزون: <bdi>{result.inventory_revision??'غير مثبتة'}</bdi></p>
      <section className="mz-stock-surface" style={{padding:16}}><h2>نطاق هذه القراءة</h2><dl>
        <div><dt>طلبات معروضة</dt><dd>{inventoryDisplay(result.summary?.orders_observed)}</dd></div>
        <div><dt>طلبات تحتاج مراجعة</dt><dd>{inventoryDisplay(result.summary?.orders_with_findings)}</dd></div>
        <div><dt>أسطر بها نقص</dt><dd>{inventoryDisplay(result.summary?.shortage_lines)}</dd></div>
        <div><dt>طلبات في انتظار المعالجة</dt><dd>{inventoryDisplay(result.summary?.queue_pending)}</dd></div></dl>
        {!result.window_complete&&<p role="alert">توجد طلبات أخرى. هذه الصفحة لا تمثل مراجعة جميع الطلبات.</p>}
        {!result.history_window_complete&&<p role="alert">يعرض السجل أحدث الحركات ضمن حد القراءة؛ التصحيحات التاريخية تحتاج سجلًا كاملًا.</p>}
        <p>هدف الحجز {result.slo?.target_seconds??10} ثوانٍ، والمراجعة كل {Math.floor((result.slo?.reconciliation_interval_seconds??300)/60)} دقائق.
          {' '}قيس الحجز في {inventoryDisplay(result.slo?.measured_orders)} طلب؛ تجاوز الهدف في {inventoryDisplay(result.slo?.over_target_orders)}؛ لم يثبت قياس {inventoryDisplay(result.slo?.unmeasured_orders)}.</p>
        {!!result.slo?.canonical_commit_measured_orders&&<p>توجد {inventoryDisplay(result.slo.canonical_commit_measured_orders)} قياسات تبدأ من حفظ الطلب؛ لا تثبت زمن الحجز من وصوله.</p>}
      </section>
      <section className="mz-stock-surface" style={{padding:16}}><h2>الأرصدة حسب وحدة القياس</h2><div className="mz-stock-table-wrap"><table className="mz-stock-table"><thead><tr><th>الوحدة</th><th>الفعلي</th><th>المحجوز</th><th>الموقوف</th><th>المتاح للبيع</th></tr></thead><tbody>
        {totalsByUnit(result.balances).map(row=><tr key={row.unit}><th>{inventoryUnit(row.unit)}</th>{['physical','reserved','held','available'].map(field=><td key={field}>{inventoryDisplay(row[field])}</td>)}</tr>)}</tbody></table></div>
        <p>المتاح = الفعلي − المحجوز − الموقوف. الكمية غير المثبتة تبقى غير متاحة.</p></section>
      <section className="mz-stock-surface" style={{padding:16}} aria-label="مطابقة سلة"><h2>آخر مطابقة مخزون مع سلة</h2>
        {!result.salla_observation?<p>لا توجد ملاحظة مستقلة مثبتة لمطابقة سلة حتى الآن.</p>:<>
          <p>{observerStates[result.salla_observation.status]||'غير مثبتة'} · {stamp(result.salla_observation.completed_at)} · الفروقات: {inventoryDisplay(result.salla_observation.difference_rows)}</p>
          {!result.salla_observation.current_at_read&&<p role="alert">المصدر أو الربط تغير، أو الملاحظة قديمة؛ لا تعتمد هذه المقارنة كرصيد حالي.</p>}
          {!result.salla_observation.scope_complete&&<p role="alert">التغطية جزئية؛ ربط بعض الخيارات أو المكونات أو البكجات مع سلة غير مثبت.</p>}
          <div className="mz-stock-table-wrap"><table className="mz-stock-table"><thead><tr><th>فرع سلة</th><th>المنتج</th><th>الخيار</th><th>متاح ميزان</th><th>كمية سلة</th><th>الفارق</th></tr></thead><tbody>{result.salla_observation.comparisons.map((row,index)=><tr key={index}><td><bdi>{row.salla_branch_id}</bdi></td><td><bdi>{row.salla_product_id}</bdi></td><td><bdi>{row.variant_id||'—'}</bdi></td><td>{inventoryDisplay(row.native_available)}</td><td>{row.salla_unlimited?'غير محدود':inventoryDisplay(row.salla_quantity)}</td><td>{inventoryDisplay(row.difference)}</td></tr>)}</tbody></table></div>
          {result.salla_observation.issues.length>0&&<details><summary>أسباب عدم اكتمال المطابقة</summary><ul>{result.salla_observation.issues.map((row,index)=><li key={index}><bdi>{row.code}</bdi></li>)}</ul></details>}
        </>}
        <p>الملاحظة تقارن المتاح في مواقع المنتجات المرتبطة بالفروع. لا تخصم رصيدًا ولا ترسل تصحيحًا إلى سلة.</p>
      </section>
      <section className="mz-stock-surface" style={{padding:16}}><h2>حالة الطلبات</h2><div className="mz-stock-table-wrap"><table className="mz-stock-table"><thead><tr><th>الطلب</th><th>الحجز</th><th>قائمة المعالجة</th><th>نسخة الطلب / التقييم</th><th>آخر تقييم</th><th>الملاحظات</th></tr></thead><tbody>
        {result.orders.map(row=><tr key={row.order_number}><th><button type="button" onClick={()=>setSelected(row.order_number)} aria-label={'تفاصيل حجز '+row.order_number}><bdi>{row.order_number}</bdi></button></th><td>{state(row.state)}</td><td>{state(row.queue?.state)}</td><td><bdi>{row.source_revision??'—'} / {row.evaluated_revision??'—'}</bdi>{!row.source_current&&<small>تحتاج مطابقة</small>}</td><td>{stamp(row.evaluated_at)}</td><td>{row.findings.length?<ul>{row.findings.map(code=><li key={code}>{findings[code]||'استثناء مخزون يحتاج مراجعة'} <small><bdi>{code}</bdi></small></li>)}</ul>:'لا توجد ملاحظات في هذا النطاق'}</td></tr>)}</tbody></table></div>
        {!result.orders.length&&<p>لا توجد طلبات في نطاق القراءة.</p>}
        {cursor&&<button type="button" onClick={()=>setCursor(null)}>العودة لأول صفحة</button>}
        {result.next_cursor&&<button type="button" onClick={()=>setCursor(result.next_cursor)}>الطلبات التالية</button>}
      </section>
      {inspected&&<section className="mz-stock-surface" style={{padding:16}} aria-label={'تفاصيل الحجز '+inspected.order_number}><h2>الحجوزات الأصلية للطلب <bdi>{inspected.order_number}</bdi></h2>
        {!inspected.holds.length&&<p>لا يوجد حجز مثبت في السجل المقروء.</p>}
        {inspected.holds.map((hold,index)=><details key={hold.id||index}><summary><bdi>{hold.line_key||'سطر غير مثبت'}</bdi> · {state(hold.state)} · {hold.kind==='component_unit'?'مكوّن أو قطعة بكج':'منتج'}</summary><p>مرجع الحجز: <bdi>{hold.id||'غير مثبت'}</bdi></p>
          <div className="mz-stock-table-wrap"><table className="mz-stock-table"><thead><tr><th>الموقع</th><th>الدفعة</th><th>الصنف / المكون</th><th>الخيار</th><th>الكمية</th></tr></thead><tbody>{hold.allocations.map((allocation,i)=><tr key={allocation.allocation_id||i}><td><bdi>{allocation.location_id||'غير مثبت'}</bdi></td><td><bdi>{allocation.lot_id||allocation.inventory_row_key||'غير مثبت'}</bdi></td><td><bdi>{allocation.resource_id||allocation.product_id||'غير مثبت'}</bdi></td><td><bdi>{allocation.variant_id||'—'}</bdi></td><td>{inventoryDisplay(allocation.quantity)}</td></tr>)}</tbody></table></div></details>)}
        {inspected.shortages.map((line,index)=><p key={[line.line_key,line.component_id,line.unit_index,index].join(':')}>السطر <bdi>{line.line_key||'غير مثبت'}</bdi>{line.component_id&&<> · المكوّن <bdi>{line.component_id}</bdi></>}: المطلوب {inventoryDisplay(line.requested_quantity)}، المحجوز {inventoryDisplay(line.reserved_quantity)}، المصروف {inventoryDisplay(line.issued_quantity)}، الناقص {inventoryDisplay(line.missing_quantity)}.</p>)}
        {(inspected.line_exceptions||[]).map((line,index)=><p key={index}>السطر <bdi>{line.line_key||'غير مثبت'}</bdi>: {findings[line.code]||'هوية أو إعداد مخزون يحتاج مراجعة'} <small><bdi>{line.code}</bdi></small></p>)}
      </section>}
      <section className="mz-stock-surface" style={{padding:16}}><h2>معاينة مراجعة التصحيحات السابقة</h2><p>هذه معاينة للطلبات المتأثرة، ولا تغيّر رصيدًا أو حجزًا. يلزم تدقيق الحركة الأصلية واعتماد خطة التصحيح منفصلًا.</p>
        {!result.correction_preview.length?<p>لا توجد مقترحات مراجعة في هذه الصفحة.</p>:<ul>{result.correction_preview.map(row=><li key={row.order_number}><bdi>{row.order_number}</bdi> · {actions[row.action]||'مراجعة أصل الحركة'}{row.blocked&&' · الدليل غير كافٍ للتنفيذ'}<details><summary>دليل المعاينة</summary><p><bdi>{row.evidence_hash}</bdi></p><p>الحجوزات القائمة: {row.existing_reservation_ids.length}؛ لا يعاد خصم كمية سبق صرفها.</p></details></li>)}</ul>}
      </section>
      <section className="mz-stock-surface" style={{padding:16}}><h2>آخر حركات المخزون المسجلة</h2><div className="mz-stock-table-wrap"><table className="mz-stock-table"><thead><tr><th>التاريخ</th><th>الحركة</th><th>الطلب</th><th>الحجز</th><th>الموقع</th><th>الكمية</th></tr></thead><tbody>{result.movements.map((row,index)=><tr key={row.id||index}><td>{stamp(row.occurred_at)}</td><td>{movements[row.event_type]||'حركة مخزون'}<small><bdi>{row.event_type||'غير مثبت'}</bdi></small></td><td><bdi>{row.order_number||'—'}</bdi></td><td><bdi>{row.reservation_id||'—'}</bdi></td><td><bdi>{row.location_id||row.location_ids?.join('، ')||'—'}</bdi></td><td>{inventoryDisplay(row.quantity)}</td></tr>)}</tbody></table></div></section>
      <p className="mz-stock-notice">مقارنة سلة المحفوظة في شاشة الأرصدة تعكس وقت المزامنة، ولا تثبت مطابقة فورية مع سلة. لا ترسل هذه اللوحة أي تعديل إلى سلة.</p>
    </>}
  </section>;
}
