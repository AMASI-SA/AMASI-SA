import { useEffect, useRef, useState } from "react";
import api from "../lib/api";
import "./MarketplaceProposalLab.css";

const CHANNELS = { amazon_sa: "Amazon.sa", noon_ksa: "Noon KSA", trendyol_ksa: "Trendyol KSA" };
const STEPS = [
  ["initial", "التخصيص المقترح الأول"], ["after_duplicate", "بعد تكرار الطلب"],
  ["after_partial_cancel", "بعد محاكاة الإلغاء الجزئي"], ["after_retry", "بعد إعادة المحاولة"],
];
const EFFECTS = { salla: "سلة", erp: "ERP", qoyod: "قيود", inventory: "المخزون", financial: "العمليات المالية" };
const MATCH = { matched: "مطابق", held: "معلّق", excluded_platform: "مستبعد: مستودع المنصة" };
const PROPOSAL = { allocated: "تخصيص مقترح", released: "أُزيل التخصيص المقترح", held: "معلّق", excluded_platform: "مستبعد: مستودع المنصة" };
const HOLD = {
  insufficient_proposal_capacity: "الرصيد الاصطناعي لا يكفي لهذا التخصيص.", balance_unproven: "رصيد المكوّن غير مثبت.",
  platform_inventory_excluded: "رصيد مستودع المنصة معزول عن رصيد البائع.",
  mapping_missing: "مطابقة المنتج غير متاحة.", unmatched_variant: "الخيار غير مطابق.",
  variant_evidence_missing: "دليل الخيار غير مكتمل.", mapping_identity_incomplete: "هوية المطابقة غير مكتملة.",
  mapping_ambiguous: "المطابقة ملتبسة.", internal_product_mapping_unproven: "مطابقة المنتج الداخلي غير مثبتة.",
  context_scope_unproven: "سياق المعاينة غير مثبت لهذا البائع.", lifecycle_unproven: "حالة الطلب وكمياته غير مثبتة.",
  lifecycle_unknown: "حالة الطلب ومسار تنفيذه غير مثبتين.", quantities_incomplete: "كميات السطور غير مكتملة.",
  status_unproven: "حالة الطلب غير مثبتة.", lines_incomplete: "سطور الطلب غير مكتملة.",
  quantities_inconsistent: "كميات الطلب متعارضة.", status_quantities_inconsistent: "حالة الطلب لا تتفق مع كمياته.",
  mapping_not_found: "لم تثبت مطابقة المنتج والخيار.", components_unproven: "مكونات المنتج غير مثبتة.",
  synthetic_event_metadata_missing: "هوية الحدث ومراجعته الاصطناعية غير مكتملتين.",
  status_semantics_unproven: "معنى حالة المصدر غير مثبت.", canonical_status_required: "حالة المصدر تحتاج إلى مطابقة صريحة.",
  currency_unproven: "عملة الطلب غير مثبتة.", fulfillment_unproven: "جهة التنفيذ غير مثبتة.",
  native_identity_conflict: "تعارض بين لقطات الصفحات لنفس الطلب؛ تبقى المطالبة السابقة معلّقة.",
  order_requires_review: "أدلة الطلب تحتاج إلى المراجعة قبل تغيير تخصيصه المقترح.",
};
const text = (value, fallback = "غير معروف") => typeof value === "string" && value ? value : fallback;
const units = (value) => Number.isSafeInteger(value) && value >= 0 ? String(value) : "غير معروف";
const array = (value) => Array.isArray(value) ? value : [];
const zeroEffects = (value) => value && Object.keys(EFFECTS).every((key) => value[key] === 0);
const object = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
const listedMoney = (value, currency) => currency === "SAR" && typeof value === "string" && /^\d{1,20}\.\d{2}$/.test(value)
  ? `${value} SAR` : "غير معروف";
const validJourney = (journey) => object(journey) && Object.hasOwn(CHANNELS, journey.channel)
  && Array.isArray(journey.orders) && journey.orders.every(object) && journey.operational_effect === false;
function validResult(value) {
  return value?.mode === "synthetic_proposal_lab" && value.synthetic === true && value.operational_effect === false
    && value.readonly_evidence_unchanged === true && zeroEffects(value.effects)
    && STEPS.every(([key]) => value[key]?.mode === "synthetic_proposal" && value[key].operational_effect === false
      && zeroEffects(value[key].effects) && Array.isArray(value[key].resources) && value[key].resources.every(object)
      && Array.isArray(value[key].orders) && value[key].orders.every(object))
    && Array.isArray(value.journeys) && value.journeys.every(validJourney)
    && (value.native_only === undefined || (Array.isArray(value.native_only) && value.native_only.every(validJourney)))
    && (value.partial_cancellation === undefined || validJourney(value.partial_cancellation));
}
function HoldReasons({ reasons }) {
  return array(reasons).length > 0 && <ul className="proposal-holds">{reasons.map((reason, index) => <li key={index}>
    {HOLD[reason] || "دليل غير مكتمل؛ يبقى الطلب معلقًا في هذه المعاينة."}
  </li>)}</ul>;
}
function ProposedClaims({ claims }) {
  if (!Array.isArray(claims)) return <p>التخصيص المقترح غير معروف.</p>;
  if (!claims.length) return <p>لا يوجد تخصيص مقترح لهذا الطلب.</p>;
  return <ul className="proposal-claims">{claims.map((part, index) => <li key={`${part.component_sku}-${index}`}>
    <bdi>{text(part.component_sku)}</bdi> × {units(part.required_units)} وحدة مقترحة
  </li>)}</ul>;
}
function PoolStep({ name, title, pool }) {
  return <article className="proposal-step" data-testid={`proposal-step-${name}`}>
    <h4>{title}</h4>
    <div className="proposal-resource-scroll" tabIndex={0} role="region" aria-label={`رصيد المكونات — ${title}`}>
      <table><thead><tr><th scope="col">المكوّن</th><th scope="col">المتاح من المصدر</th><th scope="col">المقترح</th><th scope="col">المتبقي</th></tr></thead>
        <tbody>{pool.resources.map((resource, index) => <tr data-testid={`proposal-resource-${resource.component_sku}`} key={`${resource.component_sku}-${index}`}>
          <th scope="row"><bdi>{text(resource.component_sku)}</bdi></th>
          <td data-field="available">{units(resource.source_available)}</td><td data-field="proposed">{units(resource.proposed_units)}</td><td data-field="remaining">{units(resource.remaining_units)}</td>
        </tr>)}</tbody>
      </table>
    </div>
    {pool.orders.map((order, index) => <div className="proposal-order" key={order.source_key || JSON.stringify([order.channel, order.external_order_id, index])}>
      <strong>{CHANNELS[order.channel] || "قناة غير معروفة"} · <bdi>{text(order.external_order_id)}</bdi></strong>
      <p>المطابقة: {MATCH[order.match_status] || "غير معروفة"} · الاقتراح: {PROPOSAL[order.proposal_status] || "غير معروف"}</p>
      <ProposedClaims claims={order.claim_demands} />
      {order.capacity_held === true && <p>التخصيص المقترح السابق ما زال محتسبًا حتى حسم التعليق.</p>}
      <HoldReasons reasons={order.hold_reasons} />
    </div>)}
  </article>;
}
function ChannelJourney({ journey, testPrefix = "proposal-journey" }) {
  return <article className="proposal-journey" data-testid={`${testPrefix}-${journey.channel}`}>
    <h4>{CHANNELS[journey.channel]}</h4>
    {object(journey.summary) && <div data-testid={`${testPrefix}-${journey.channel}-summary`}>
      <p>إجمالي الوحدات المدرجة: {units(journey.summary.units)} · إجمالي المبلغ المدرج: {listedMoney(journey.summary.listed_gross, journey.summary.currency)}</p>
      <p>السجلات المكررة المستبعدة: {units(journey.summary.duplicate_records)} · الطلبات المعلّقة: {units(journey.summary.held_orders)}</p>
      {journey.summary.unknown_orders > 0 && <p>الجزء المثبت فقط: {units(journey.summary.known_units_subtotal)} وحدة · {listedMoney(journey.summary.known_listed_gross_subtotal, journey.summary.currency)}</p>}
      <p className="proposal-lab-muted">هذا ملخص الكمية والسعر المدرجين بعد إزالة التكرار؛ لا يمثل رصيدًا أو تسوية.</p>
    </div>}
    {journey.orders.length === 0 && <p>لا توجد سطور رحلة معروضة لهذه القناة في النتيجة.</p>}
    {journey.orders.map((order, index) => {
      const impact = order.impact || order.impact_preview;
      return <div className="proposal-journey-order" key={order.source_key || JSON.stringify([order.external_order_id, index])}>
        <strong><bdi>{text(order.external_order_id)}</bdi></strong>
        <p>المطابقة: {MATCH[order.match_status] || "غير معروفة"}</p>
        <HoldReasons reasons={order.hold_reasons} />
        {array(order.matching).filter(object).map((match, matchIndex) => <p key={JSON.stringify([match.mezan_product_id, match.mezan_variant_id, matchIndex])}>
          المنتج التجريبي: <bdi>{text(match.mezan_product_id)}</bdi> · الخيار: <bdi>{text(match.mezan_variant_id)}</bdi>
        </p>)}
        <p>الشحن: {impact?.shipping?.known === true ? "معروف وفق المعاينة" : "غير معروف"} · التسوية: {impact?.settlement?.known === true ? "معروف وفق المعاينة" : "غير معروف"}</p>
        {order.provenance?.synthetic_enrichment === true && <p className="proposal-lab-muted">تتضمن هذه الرحلة إثراءً اصطناعيًا واضحًا؛ لا يمثل قراءة حساب حي.</p>}
      </div>;
    })}
  </article>;
}

export default function MarketplaceProposalLab({ writable = false }) {
  const [result, setResult] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [empty, setEmpty] = useState(false);
  const [serverCanManage, setServerCanManage] = useState(null);
  const active = useRef(null);
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; active.current?.abort(); }; }, []);
  const runAllowed = writable === true && serverCanManage !== false;
  const request = async (kind) => {
    if (active.current || (kind === "demo" && !runAllowed)) return;
    const controller = new AbortController(); active.current = controller;
    setBusy(true); setResult(null); setError(""); setEmpty(false);
    try {
      const options = { signal: controller.signal, timeout: 20000 };
      const { data } = kind === "demo" ? await api.post("/marketplace-hub/proposals/demo", {}, options)
        : await api.get("/marketplace-hub/proposals/overview", options);
      if (!mounted.current || active.current !== controller) return;
      if (kind !== "demo" && (data?.mode !== "synthetic_proposal_lab" || typeof data.can_manage !== "boolean" || !Object.hasOwn(data, "result"))) {
        setError("تعذر إثبات عزل نتيجة التجربة. لم تُعرض أي تخصيصات."); return;
      }
      if (typeof data?.can_manage === "boolean") setServerCanManage(data.can_manage);
      const value = kind === "demo" ? data : data.result;
      if (kind !== "demo" && value === null) { setEmpty(true); return; }
      if (!validResult(value)) { setError("تعذر إثبات عزل نتيجة التجربة. لم تُعرض أي تخصيصات."); return; }
      setResult(value);
    } catch (failure) {
      if (mounted.current && !controller.signal.aborted) {
        if (failure?.response?.status === 403) setServerCanManage(false);
        setError(failure?.response?.status === 403
          ? "صلاحية هذه التجربة غير متاحة. يمكن عرض النتيجة المحفوظة وفق صلاحية الصفحة."
          : kind === "demo" ? "تعذر تشغيل التجربة. حاول مجددًا بعد تحديث الصفحة." : "تعذر عرض النتيجة المحفوظة. حاول مجددًا لاحقًا.");
      }
    } finally {
      if (active.current === controller) active.current = null;
      if (mounted.current) setBusy(false);
    }
  };
  return <section className="marketplace-proposal-lab" dir="rtl" aria-busy={busy} data-testid="marketplace-proposal-lab">
    <div className="proposal-lab-header"><div><p className="proposal-lab-eyebrow">بيانات اصطناعية · تخصيصات مقترحة</p><h3>مختبر آخر قطعة مشتركة</h3></div>
      <div className="proposal-lab-actions"><button type="button" data-testid="proposal-lab-load" disabled={busy} onClick={() => request("overview")}>عرض آخر نتيجة محفوظة</button>
        <button type="button" className="proposal-lab-run" data-testid="proposal-lab-run" disabled={busy || !runAllowed} onClick={() => request("demo")}>تشغيل السيناريو الاصطناعي</button></div>
    </div>
    <p>منتج منفرد وطقم بخيارات يشتركان في آخر قطعة. تستخدم التجربة رصيد اصطناعي واحد وتعرض الاقتراحات والتكرار والإلغاء الجزئي وإعادة المحاولة، دون أدوات لتغيير رصيد أو طلب فعلي.</p>
    {!runAllowed && <p className="proposal-lab-muted">صلاحيتك للعرض فقط؛ تشغيل السيناريو يتطلب صلاحية إدارة المحاكاة.</p>}
    {busy && <p role="status">جارٍ إعداد المعاينة الاصطناعية…</p>}
    {error && <p className="proposal-lab-error" role="alert">{error}</p>}
    {empty && <p className="proposal-lab-empty" role="status">لا توجد نتيجة محفوظة بعد.</p>}
    {!result && !busy && !error && !empty && <p className="proposal-lab-muted">شغّل السيناريو أو اعرض آخر نتيجة محفوظة لمراجعة رصيد المصدر والاقتراحات.</p>}
    {result && <div className="proposal-lab-result">
      <p className="proposal-source">مصدر رصيد اصطناعي واحد: <bdi>{text(result.initial.source_generation)}</bdi></p>
      <div className="proposal-effects" aria-label="آثار التشغيل">{Object.entries(EFFECTS).map(([key, label]) => <span key={key} data-testid={`proposal-effect-${key}`}>{label}: {result.effects[key]}</span>)}</div>
      <p className="proposal-lab-muted">الخطوات التالية لعرض نسخ المعاينة فقط. دليل القراءة الرسمية محفوظ دون تغيير.</p>
      <div className="proposal-steps">{STEPS.map(([name, title]) => <PoolStep key={name} name={name} title={title} pool={result[name]} />)}</div>
      <h4 className="proposal-journeys-title">مطابقة الطلبات بعد الإثراء الاصطناعي — قبل الإلغاء</h4>
      <div className="proposal-journeys">{result.journeys.map((journey) => <ChannelJourney key={journey.channel} journey={journey} />)}</div>
      {result.native_only && <details className="proposal-optional-view" data-testid="proposal-native-only">
        <summary>قبل الإثراء الاصطناعي: أسباب تعليق المطابقة</summary>
        <p className="proposal-lab-muted">حقول العينة وحدها لا تثبت المطابقة أو صلاحيات الاتصال الحي.</p>
        <div className="proposal-journeys">{result.native_only.map((journey) => <ChannelJourney key={journey.channel} journey={journey} testPrefix="proposal-native-journey" />)}</div>
      </details>}
      {result.partial_cancellation && <details className="proposal-optional-view" data-testid="proposal-partial-cancellation">
        <summary>الأثر المقترح بعد الإلغاء الجزئي</summary>
        <p className="proposal-lab-muted">هذا أثر مستقل بعد الإلغاء. بيانات التسوية غير المثبتة تبقى غير معروفة.</p>
        <ChannelJourney journey={result.partial_cancellation} testPrefix="proposal-cancel-journey" />
      </details>}
    </div>}
  </section>;
}
