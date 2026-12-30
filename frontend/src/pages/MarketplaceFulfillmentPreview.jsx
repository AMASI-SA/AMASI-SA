import { useEffect, useRef, useState } from "react";
import api from "../lib/api";
import "./MarketplaceFulfillmentPreview.css";

const CHANNELS = { amazon_sa: "Amazon.sa", noon_ksa: "Noon KSA", trendyol_ksa: "Trendyol KSA" };
const SYSTEMS = { salla: "سلة", erp: "ERP", qoyod: "قيود" };
const EFFECTS = { ...SYSTEMS, inventory: "المخزون", financial: "العمليات المالية" };
const TITLES = {
  merchant_drop_off: "تسليم البائع إلى نقطة Drop-off", merchant_pickup_cod: "استلام الناقل من المستودع Pickup والدفع عند الاستلام",
  platform_fulfilled: "تنفيذ المنصة من مستودعها", shipping_unknown: "بيانات شحن غير مثبتة", partial_return: "مرتجع جزئي ورد المبلغ",
  settlement_duplicate: "مطابقة الأثر المتكرر بين الأنظمة", settlement_conflict: "تعارض أدلة التسوية",
};
const STATUS = { proved_synthetic: "مثبت داخل المحاكاة فقط", held: "معلّق لنقص الدليل أو تعارضه", isolated_platform: "تنفيذ المنصة معزول" };
const CODES = {
  synthetic_order_lifecycle: "حالة الطلب وكمياته مثبتة في العينة الاصطناعية.", exact_server_scope: "سياق اصطناعي مطابق للطلب والباقة والسطور.",
  merchant_drop_off: "دليل اصطناعي على تسليم البائع إلى نقطة Drop-off.", merchant_pickup: "دليل اصطناعي على استلام الناقل من المستودع Pickup.",
  exact_settlement_server_scope: "سياسة التسوية الاصطناعية مرتبطة بنفس الطلب والباقة والسطور.",
  single_writer_effects_matched: "لكل أثر اقتصادي كاتب واحد في السياسة الاصطناعية.", cross_system_effect_counted_once: "ظهور الأثر في أكثر من نظام لا يضاعف احتسابه.",
  synthetic_order_required: "الطلب الاصطناعي غير مثبت.", exact_line_scope_unproven: "نطاق السطور غير مثبت.",
  approved_fulfillment_scope_missing: "السياق المعتمد لهذه المعاينة غير متاح.", fulfillment_model_unproven: "جهة التنفيذ غير مثبتة.",
  platform_execution_not_merchant: "تنفيذ المنصة معزول عن تجهيز البائع ومخزونه.", merchant_handoff_unproven: "لم تثبت طريقة تسليم البائع للناقل.",
  shipping_fee_unproven: "رسم الشحن غير مثبت؛ لا يُعامل كصفر.", label_unproven: "مرجع البوليصة غير مثبت.", tracking_unproven: "مرجع التتبع غير مثبت.",
  cod_collectable_unproven: "مبلغ الدفع عند الاستلام المستحق غير مثبت.", cod_collection_unproven: "تحصيل مبلغ الدفع عند الاستلام غير مثبت.",
  cod_collection_conflict: "دليل التحصيل يتعارض مع المبلغ المستحق.", payment_method_unproven: "طريقة الدفع غير مثبتة.", return_refund_unproven: "مبلغ رد المرتجع غير مثبت.",
  settlement_order_evidence_unproven: "أدلة طلب التسوية غير مكتملة.", settlement_fulfillment_scope_mismatch: "نطاق التجهيز لا يطابق نطاق التسوية.",
  platform_settlement_contract_unproven: "عقد تسوية تنفيذ المنصة غير مثبت.", approved_settlement_scope_missing: "سياق التسوية المعتمد غير متاح.",
  settlement_manifest_incomplete: "بيان آثار التسوية غير مكتمل.", settlement_fulfillment_unproven: "جهة تنفيذ طلب التسوية غير مثبتة.",
  effect_policy_unproven: "سياسة تعريف الأثر وكاتبه غير مثبتة.", effect_reference_ambiguous: "مرجع الأثر ملتبس.", invoice_policy_ambiguous: "سياسة الفاتورة ملتبسة.",
  settlement_observations_invalid: "أدلة الرصد غير صالحة للمطابقة.", effect_order_scope_conflict: "مرجع الأثر مرتبط بنطاق طلب أو سطور مختلف.",
  effect_reference_unmatched: "مرجع الأثر غير مطابق.", effect_value_conflict: "قيمة الأثر أو عملته أو نوعه متعارضة.",
  effect_multiple_writers: "أكثر من نظام يدّعي كتابة الأثر نفسه.", effect_role_conflict: "دور المرجع متعارض بين الكتابة والرصد.",
  effect_writer_unproven: "لم يثبت الكاتب الوحيد لهذا الأثر.", invoice_order_total_unproven: "مبلغ الفاتورة لم يطابق أدلة الطلب.",
  shipping_deduction_unproven: "خصم الشحن غير مطابق لدليل رسم الشحن.", refund_line_allocation_unproven: "توزيع رد المبلغ على السطور المرتجعة غير مثبت.",
  official_shipping_permissions_unproven: "منح الشحن الرسمية وموافقة المنصات غير مثبتة.",
  production_writer_contract_unapproved: "عقود الكتابة التشغيلية وتوزيع أدوار سلة وERP وقيود لم تُعتمد.",
  native_finance_and_bank_match_unproven: "أدلة التسوية الفعلية والمطابقة البنكية غير مثبتة.",
  returns_inspection_and_stock_authority_unproven: "فحص المرتجع وصلاحية إعادته إلى المخزون غير مثبتين.",
  live_operational_approval_required: "التشغيل الفعلي يتطلب اعتمادًا منفصلًا.",
  lifecycle_unknown: "حالة الطلب غير مثبتة.", quantities_incomplete: "كميات السطور غير مكتملة.", status_unproven: "معنى حالة الطلب غير مثبت.",
  quantities_inconsistent: "كميات السطور متعارضة.", status_quantities_inconsistent: "حالة الطلب وكمياته غير متفقتين.",
};
const object = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
const codes = (value) => Array.isArray(value) && value.every((code) => typeof code === "string");
const flags = (value) => object(value) && value.synthetic === true && value.operational_effect === false
  && value.authorization_proven === false && object(value.effects) && Object.keys(EFFECTS).every((key) => value.effects[key] === 0);
const text = (value) => typeof value === "string" && value ? value : "غير معروف";
const label = (values, key, fallback = "غير معروف") => typeof key === "string" && Object.hasOwn(values, key) ? values[key] : fallback;
const units = (value) => Number.isSafeInteger(value) && value >= 0 ? String(value) : "غير معروف";
const amount = (value, currency, known = true) => known === true && typeof value === "string" && /^-?\d{1,12}(?:\.\d{1,2})?$/.test(value)
  && typeof currency === "string" && /^[A-Z]{3}$/.test(currency) ? `${value} ${currency}` : "غير معروف";
function validResult(value) {
  return flags(value) && value.mode === "synthetic_fulfillment_preview" && value.contract_version === "synthetic-fulfillment-v1"
    && typeof value.can_manage === "boolean" && Array.isArray(value.scenarios) && value.scenarios.every((scenario) => {
      if (!object(scenario) || !Object.hasOwn(CHANNELS, scenario.channel) || typeof scenario.id !== "string"
        || !Object.hasOwn(STATUS, scenario.status) || !codes(scenario.evidence) || !codes(scenario.blockers)) return false;
      const { fulfillment, settlement } = scenario;
      return flags(fulfillment) && flags(settlement)
        && [fulfillment.handoff, fulfillment.preparation, fulfillment.shipping_fee, fulfillment.payment, fulfillment.returns, fulfillment.label, fulfillment.tracking].every(object)
        && Array.isArray(fulfillment.preparation.lines) && fulfillment.preparation.lines.every(object)
        && Array.isArray(fulfillment.returns.lines) && fulfillment.returns.lines.every(object)
        && fulfillment.returns.inventory_restock_proven === false && codes(fulfillment.blockers)
        && Array.isArray(settlement.matched_effects) && settlement.matched_effects.every(object)
        && Array.isArray(settlement.conflicts) && settlement.conflicts.every(object) && codes(settlement.blockers);
    }) && Array.isArray(value.paths) && value.paths.every((path) => object(path) && typeof path.id === "string"
      && Object.hasOwn(STATUS, path.status) && codes(path.evidence) && codes(path.blockers)) && codes(value.release_blockers);
}
function Reasons({ values, empty = "لا يوجد دليل إضافي معروض." }) {
  return values.length ? <ul className="marketplace-fulfillment-reasons">{values.map((code, index) => <li key={`${code}-${index}`}>
    {label(CODES, code, "دليل غير مكتمل أو غير مصنف؛ لا يُثبت صلاحية تشغيلية.")}
  </li>)}</ul> : <p className="marketplace-fulfillment-muted">{empty}</p>;
}
function Field({ label, children, name }) {
  return <div><dt>{label}</dt><dd data-field={name}>{children}</dd></div>;
}
function Scope({ scope }) {
  if (!object(scope)) return <p className="marketplace-fulfillment-muted">نطاق الطلب والباقة والسطور غير معروف.</p>;
  return <details className="marketplace-fulfillment-scope"><summary>نطاق الطلب والباقة والسطور الاصطناعي</summary>
    <p>الطلب: <bdi>{text(scope.external_order_id)}</bdi> · الباقة: <bdi>{scope.package_id === null ? "لا باقة في هذه العينة" : text(scope.package_id)}</bdi></p>
    <ul>{Array.isArray(scope.lines) && scope.lines.filter(object).map((line, index) => <li key={`${line.external_line_id}-${index}`}>
      <bdi>{text(line.external_line_id)}</bdi> · SKU: <bdi>{text(line.seller_sku)}</bdi> · الخيار: <bdi>{text(line.variant_id)}</bdi>
      <p>الكمية: {units(line.quantity)} · المشحون: {units(line.shipped_quantity)} · الملغى: {units(line.cancelled_quantity)} · المرتجع: {units(line.returned_quantity)}</p>
      {Array.isArray(line.options) && line.options.filter(object).map((option, optionIndex) => <span className="marketplace-fulfillment-option" key={optionIndex}>{text(option.name)}: {text(option.value)}</span>)}
    </li>)}</ul>
  </details>;
}
function Handoff({ value }) {
  if (value.method === "platform" && value.proof === "isolated_platform") return <>تنفيذ المنصة من مستودعها؛ معزول عن تجهيز البائع</>;
  if (value.proof !== "proved_synthetic") return <>غير معروف</>;
  if (value.method === "drop_off") return <>Drop-off — يسلّم البائع إلى نقطة التسليم</>;
  if (value.method === "pickup") return <>Pickup — يستلم الناقل من مستودع البائع</>;
  return <>غير معروف</>;
}
function Reference({ value }) {
  return value.proof === "proved_synthetic" && typeof value.reference === "string" && value.reference
    ? <><bdi>{value.reference}</bdi> · مرجع اصطناعي فقط</> : <>غير معروف</>;
}
function Fulfillment({ value }) {
  const { preparation, shipping_fee: fee, payment, returns } = value;
  const paymentProved = payment.proof === "proved_synthetic";
  return <div className="marketplace-fulfillment-part"><h5>التجهيز والشحن</h5>
    <dl className="marketplace-fulfillment-fields">
      <Field label="جهة التنفيذ" name="fulfillment">{value.fulfillment === "merchant" ? "البائع ضمن المحاكاة" : value.fulfillment === "platform" ? "المنصة؛ مسار معزول" : "غير معروف"}</Field>
      <Field label="طريقة التسليم" name="handoff"><Handoff value={value.handoff} /></Field>
      <Field label="الوحدات المتبقية للتجهيز في المعاينة" name="preparation">{preparation.known === true ? units(preparation.remaining_units) : "غير معروف"}{preparation.status === "excluded_platform" && " · مستبعدة من تجهيز البائع"}</Field>
      <Field label="رسم الشحن" name="shipping-fee"><bdi>{amount(fee.amount, fee.currency, fee.known)}</bdi></Field>
      <Field label="طريقة الدفع" name="payment">{paymentProved && payment.method === "cod" ? "الدفع عند الاستلام COD — دليل اصطناعي" : paymentProved && payment.method === "prepaid" ? "مدفوع مسبقًا — دليل اصطناعي" : "غير معروف"}</Field>
      <Field label="مبلغ COD المستحق" name="cod-collectable"><bdi>{amount(payment.collectable_amount, payment.currency, paymentProved && payment.method === "cod")}</bdi></Field>
      <Field label="المبلغ المحصّل المثبت في العينة" name="cod-collected"><bdi>{amount(payment.collected_amount, payment.currency, payment.collection_proof === "proved_synthetic")}</bdi></Field>
      <Field label="مرجع البوليصة" name="label"><Reference value={value.label} /></Field>
      <Field label="مرجع التتبع" name="tracking"><Reference value={value.tracking} /></Field>
      <Field label="حالة المرتجع" name="return-status">{label({ none: "لا مرتجع في العينة", partial: "مرتجع جزئي", full: "مرتجع كامل" }, returns.status)}</Field>
      <Field label="إجمالي رد المبلغ" name="return-refund"><bdi>{amount(returns.refund_total, returns.currency, returns.refund_known)}</bdi></Field>
    </dl>
    {returns.lines.some((line) => Number.isSafeInteger(line.returned_quantity) && line.returned_quantity > 0) && <ul className="marketplace-fulfillment-return-lines">{returns.lines.filter((line) => line.returned_quantity > 0).map((line, index) => <li key={`${line.external_line_id}-${index}`}>
      السطر <bdi>{text(line.external_line_id)}</bdi>: {units(line.returned_quantity)} وحدة مرتجعة · رد المبلغ: <bdi>{amount(line.refund_amount, returns.currency, returns.refund_known)}</bdi>
    </li>)}</ul>}
    <p className="marketplace-fulfillment-muted">إعادة المرتجع إلى المخزون غير مثبتة. الكمية المقترحة للإدخال: غير معروفة.</p>
    <Scope scope={value.scope} />
  </div>;
}
function Settlement({ value }) {
  return <div className="marketplace-fulfillment-part"><h5>التسوية المرتبطة بالطلب</h5>
    <p className="marketplace-fulfillment-muted">{value.known === true ? "مطابقة مكتملة داخل المحاكاة فقط." : "المطابقة غير مكتملة؛ يبقى صافي التسوية غير معروف عند نقص الدليل أو تعارضه."} المطابقة البنكية الفعلية غير مثبتة.</p>
    <dl className="marketplace-fulfillment-fields marketplace-fulfillment-money">
      <Field label="إجمالي الفاتورة في العينة" name="gross"><bdi>{amount(value.gross, value.currency)}</bdi></Field>
      <Field label="الخصومات المحتسبة" name="deductions"><bdi>{amount(value.deductions, value.currency)}</bdi></Field>
      <Field label="المبالغ المردودة" name="refunds"><bdi>{amount(value.refunds, value.currency)}</bdi></Field>
      <Field label="صافي التسوية في العينة" name="net"><bdi>{amount(value.net, value.currency, value.known)}</bdi></Field>
    </dl>
    {value.matched_effects.length > 0 && <div className="marketplace-fulfillment-table-scroll" tabIndex={0} role="region" aria-label="مطابقة آثار سلة وERP وقيود">
      <table><caption>أثر اقتصادي واحد ومصادر رصده — دون كتابة فاتورة أو خصم</caption>
        <thead><tr><th scope="col">الأثر</th><th scope="col">الكاتب في السياسة الاصطناعية</th><th scope="col">أنظمة الرصد</th><th scope="col">المبلغ</th><th scope="col">الاحتساب</th><th scope="col">سجلات مكررة مستبعدة</th></tr></thead>
        <tbody>{value.matched_effects.map((effect, index) => <tr key={`${effect.effect_id}-${index}`} data-testid="fulfillment-matched-effect">
          <th scope="row">{label({ invoice: "فاتورة", deduction: "خصم", refund: "رد مبلغ" }, effect.kind, "أثر غير معروف")}<small><bdi>{text(effect.effect_id)}</bdi></small></th>
          <td>{label(SYSTEMS, effect.writer)}</td><td>{Array.isArray(effect.observed_systems) && effect.observed_systems.length ? effect.observed_systems.map((system) => label(SYSTEMS, system, "نظام غير معروف")).join(" · ") : "غير معروف"}</td>
          <td><bdi>{amount(effect.amount, value.currency)}</bdi></td><td>{effect.status === "matched" && effect.counted_once === true ? "محسوب مرة واحدة" : effect.status === "conflicted" ? "غير محتسب؛ متعارض" : "غير محتسب؛ غير مثبت"}</td><td>{units(effect.duplicate_observations)}</td>
        </tr>)}</tbody>
      </table>
    </div>}
    {value.conflicts.length > 0 && <div className="marketplace-fulfillment-conflict" role="note"><strong>التسوية معلّقة بسبب تعارض الأدلة</strong>
      <Reasons values={value.conflicts.map((conflict) => conflict.code)} />
    </div>}
    <Scope scope={value.scope} />
  </div>;
}

export default function MarketplaceFulfillmentPreview() {
  const [result, setResult] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const active = useRef(null);
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; active.current?.abort(); }; }, []);
  const load = async () => {
    if (active.current) return;
    const controller = new AbortController(); active.current = controller;
    setBusy(true); setResult(null); setError("");
    try {
      const { data } = await api.get("/marketplace-hub/fulfillment/preview", { signal: controller.signal, timeout: 20000 });
      if (!mounted.current || active.current !== controller) return;
      if (!validResult(data)) { setError("تعذر إثبات عزل المعاينة الاصطناعية. لم تُعرض بيانات التجهيز أو التسوية."); return; }
      setResult(data);
    } catch (failure) {
      if (mounted.current && !controller.signal.aborted) setError([401, 403].includes(failure?.response?.status)
        ? "تعذر عرض المعاينة. يلزم تسجيل الدخول وصلاحية قراءة قسم قنوات البيع. أُزيلت النتيجة السابقة."
        : "تعذر تحميل المعاينة الاصطناعية. حاول مجددًا لاحقًا.");
    } finally {
      if (active.current === controller) active.current = null;
      if (mounted.current) setBusy(false);
    }
  };
  return <section className="marketplace-fulfillment-preview" dir="rtl" aria-busy={busy} data-testid="marketplace-fulfillment-preview">
    <div className="marketplace-fulfillment-header"><div><p className="marketplace-fulfillment-eyebrow">بيانات اصطناعية · عرض فقط</p><h3>معاينة التجهيز والشحن والتسوية</h3></div>
      <button type="button" data-testid="fulfillment-preview-load" onClick={load} disabled={busy}>{busy ? "جارٍ تحميل المعاينة…" : "عرض السيناريوهات الاصطناعية"}</button>
    </div>
    <p>تفصل هذه المعاينة بين تسليم البائع إلى نقطة Drop-off واستلام الناقل من المستودع Pickup وتنفيذ المنصة. لا تثبت المحاكاة جاهزية حساب أو منح قراءة أو شحن رسمية.</p>
    <p className="marketplace-fulfillment-release" data-testid="fulfillment-release-blocked"><strong>الإصدار الموحد محجوب</strong> حتى اعتماد عقود التكامل والأدوار ومنح الصلاحيات وموافقة المنصات واعتماد التشغيل المنفصل.</p>
    {busy && <p role="status">جارٍ تحميل بيانات اصطناعية ثابتة؛ لا يُنفَّذ إجراء تشغيلي.</p>}
    {error && <p className="marketplace-fulfillment-error" role="alert">{error}</p>}
    {!result && !busy && !error && <p className="marketplace-fulfillment-muted">حمّل المعاينة يدويًا لمراجعة الأدلة والمجهول وموانع الإصدار لكل مسار.</p>}
    {result && <div className="marketplace-fulfillment-result">
      <div className="marketplace-fulfillment-effects" aria-label="آثار التشغيل">{Object.entries(EFFECTS).map(([key, label]) => <span key={key} data-testid={`fulfillment-effect-${key}`}>{label}: {result.effects[key]}</span>)}</div>
      <p className="marketplace-fulfillment-muted">الأرقام أدناه تخص العينة فقط. لا تُطبع بوليصة ولا يُرسل شحن ولا يُنشأ طلب أو حجز أو فاتورة أو قيد مالي.</p>
      <div className="marketplace-fulfillment-scenarios">{result.scenarios.map((scenario, index) => <article className="marketplace-fulfillment-scenario" key={`${scenario.id}-${index}`} data-testid={`fulfillment-scenario-${scenario.id}`}>
        <header><p><bdi>{CHANNELS[scenario.channel]}</bdi></p><h4>{label(TITLES, scenario.id, "سيناريو اصطناعي")}</h4><p className="marketplace-fulfillment-status">{STATUS[scenario.status]}</p></header>
        <Fulfillment value={scenario.fulfillment} /><Settlement value={scenario.settlement} />
        <details className="marketplace-fulfillment-evidence"><summary>أدلة هذا السيناريو وموانعه</summary><h5>الأدلة الاصطناعية</h5><Reasons values={scenario.evidence} /><h5>الموانع</h5><Reasons values={scenario.blockers} empty="لا موانع إضافية مذكورة في العينة؛ يبقى الإصدار محجوبًا." /></details>
      </article>)}</div>
      <div className="marketplace-fulfillment-paths"><h4>حالة كل مسار</h4>{result.paths.length === 0 && <p>لم تُعرض أدلة المسارات؛ لا تعني القائمة الفارغة اكتمالها.</p>}
        {result.paths.map((path, index) => <details key={`${path.id}-${index}`} data-testid={`fulfillment-path-${path.id}`}><summary>{label(TITLES, path.id, "مسار غير معروف")} · {STATUS[path.status]}</summary>
          <h5>الأدلة الاصطناعية</h5><Reasons values={path.evidence} /><h5>الموانع</h5><Reasons values={path.blockers} empty="لا موانع إضافية مذكورة في العينة؛ يبقى الإصدار محجوبًا." />
        </details>)}
      </div>
      <div className="marketplace-fulfillment-release-blockers"><h4>موانع الإصدار الموحد</h4><Reasons values={result.release_blockers} empty="لم تُعرض تفاصيل الاعتماد؛ يبقى الإصدار محجوبًا ولا تُستنتج موافقة." /></div>
    </div>}
  </section>;
}
