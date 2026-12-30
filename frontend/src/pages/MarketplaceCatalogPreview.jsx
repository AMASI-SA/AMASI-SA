import { useEffect, useRef, useState } from "react";
import api from "../lib/api";
import "./MarketplaceCatalogPreview.css";

const EFFECTS = { salla: "سلة", erp: "ERP", qoyod: "قيود", inventory: "المخزون", financial: "العمليات المالية" };
const CHANNELS = { amazon_sa: "Amazon.sa", noon_ksa: "Noon KSA", trendyol_ksa: "Trendyol KSA" };
const CASES = { create: "إنشاء مقترح", update: "تحديث مقترح", unchanged: "دون تغيير", held: "مسودات معلّقة", channel_failure: "تعطل قناة مستقلة" };
const ACTIONS = { create: "إنشاء مقترح", update: "تحديث مقترح", unchanged: "دون تغيير في العينة", held: "معلّقة" };
const FIELDS = { sku: "SKU", variant_id: "الخيار", options: "خيارات المنتج", category_id: "الفئة", brand: "العلامة التجارية", title: "الاسم", description: "الوصف", images: "الصور", price: "السعر", identifier: "المعرّف أو الإعفاء", attributes: "خصائص الفئة", quantity: "كمية العرض المقترحة",
  sku_variant: "مطابقة SKU والخيار", category: "الفئة", category_attributes: "خصائص الفئة", availability: "المتاح الصافي", existing_listing: "القائمة الحالية", provider_fields: "حقول القناة الخاصة", provider_listing_id: "هوية المحتوى المعتمد بالقناة" };
const REQUIREMENT_STATUS = { proved_synthetic: "مثبت في العينة فقط", unknown: "غير معروف", unproven: "غير مثبت", not_applicable: "لا ينطبق في العينة" };
const IDENTIFIERS = { gtin: "GTIN", exemption: "إعفاء من المعرّف", barcode: "باركود القناة؛ لا يُفترض أنه GTIN" };
const NOON_METHODS = { drop_off: "Drop-off — تسليم إلى نقطة التسليم", pickup: "Pickup — استلام الناقل من المستودع", platform: "تنفيذ المنصة؛ معزول" };
const NOON_SCENARIOS = { visible_only: "ظهور الطريقة دون إثبات الحفظ أو الأهلية", saved_not_eligible: "افتراضي محفوظ دون أهلية بيع", eligible_without_fbpi: "أهلية بيع دون تفويض FBPI", default_snapshot: "الافتراضي الجديد ونسخة الشحنة السابقة", batch_cost_once: "رحلة دفعة واحدة ورسوم شحنات منفصلة", unknown_trip_cost: "تكلفة رحلة غير معروفة", platform_isolated: "عزل تنفيذ المنصة عن دفعة البائع" };
const REASONS = {
  catalog_sku_variant_scope_unproven: "مطابقة SKU والخيار بسياق المنتج والقناة غير مثبتة.", catalog_category_unknown: "فئة المنتج غير معروفة.",
  catalog_title_unproven: "اسم المنتج غير مثبت.", catalog_description_unproven: "وصف المنتج غير مثبت.", catalog_brand_unproven: "العلامة التجارية غير مثبتة.",
  catalog_images_unproven: "بيانات الصور غير مثبتة أو لا تطابق متطلبات العينة.", catalog_price_unproven: "السعر أو العملة غير مثبتين.",
  catalog_category_schema_unproven: "خصائص الفئة ومخططها غير مثبتين.", catalog_identifier_unproven: "المعرّف أو إعفاؤه للحساب والفئة غير مثبت.",
  catalog_country_provider_fields_unproven: "حقول القناة ونطاق السعودية غير مثبتة.", catalog_net_atp_unproven: "المتاح الصافي المشترك بعد الأمان غير مثبت.",
  catalog_existing_listing_unproven: "وجود القائمة الحالية أو بياناتها غير مثبتين.", catalog_override_unproven: "تخصيص محتوى القناة غير مثبت.",
  catalog_identifier_change_unproven: "تغيير معرّف القائمة الحالية يحتاج إلى دليل منفصل.", catalog_listing_status_unproven: "حالة اعتماد القائمة الحالية غير مثبتة.",
  catalog_approved_immutable_field_change: "تغيّر حقل ثابت في قائمة معتمدة؛ المسودة معلّقة.", catalog_channel_unsupported: "عقد هذه القناة غير مدعوم في العينة.",
  catalog_provider_listing_id_unproven: "هوية المحتوى المعتمد المطلوبة لتحديثه غير مثبتة.", catalog_channel_preview_unavailable: "عينة هذه القناة غير متاحة؛ لا يُستنتج منها رصيد أو قائمة فارغة.",
  catalog_native_schema_and_grants_unproven: "مخططات الفئات السعودية ومنح الحسابات الفعلية غير مثبتة.",
  catalog_media_and_identifiers_unproven: "مراجعة الصور وتخصيص المعرّفات أو الإعفاءات غير مثبتة.",
  catalog_processing_and_offer_approval_unproven: "نتائج معالجة المحتوى واعتماد العرض السعودي غير مثبتة.",
  catalog_operational_stock_authority_unapproved: "صلاحية إدارة المتاح التشغيلي ومصدر المخزون المعتمد لم تُعتمد.",
  catalog_live_publication_approval_required: "الإرسال والنشر يتطلبان اعتمادًا منفصلًا.",
  catalog_request_identity_conflict: "طلبات الكمية لهوية العرض نفسها متعارضة.", catalog_requested_quantity_unproven: "الكمية المطلوبة غير مثبتة.",
  catalog_existing_quantity_unproven: "كمية القائمة المعروضة حاليًا غير مثبتة.", catalog_existing_listing_conflict: "أدلة القائمة الحالية متعارضة.",
  catalog_existing_binding_conflict: "ربط القائمة الحالية بالمنتج أو مكوناته متعارض.", catalog_exposure_components_unproven: "مكونات التعرض الكمي للعرض غير مثبتة.",
  catalog_request_ineligible: "طلب الكمية غير مؤهل ضمن المعاينة.", catalog_distribution_policy_unproven: "سياسة توزيع كميات العروض غير مثبتة؛ لا تُفترض حصص.",
  catalog_distribution_target_conflict: "هدف كمية العرض في سياسة التوزيع متعارض.", catalog_distribution_target_unproven: "سقف العرض في سياسة التوزيع غير مثبت.",
  catalog_distribution_target_exceeded: "الكمية المطلوبة تتجاوز السقف المحدد في السياسة.", catalog_net_available_unproven: "المتاح المادي الصافي غير مثبت.",
  catalog_existing_exposure_unproven: "إجمالي التعرض المعروض القائم غير مثبت.", catalog_exposure_capacity_exceeded: "الزيادة المطلوبة تتجاوز المتاح بعد التعرض القائم.",
  seller_category_json_schema: "مخطط فئة المنتج الخاص بالحساب السعودي غير مثبت.", listing_restrictions: "قيود إدراج المنتج للحساب غير مثبتة.",
  brand_gtin_assignment_or_exemption: "تخصيص GTIN أو إعفاء العلامة والفئة للحساب غير مثبت.", media_content_and_global_image_effect: "مراجعة محتوى الصور وأثر تغييرها على الكتالوج العام غير مثبتين.",
  sa_project_content_and_offer_qualification: "تأهيل المشروع للمحتوى والعرض السعودي غير مثبت.", seller_category_attributes: "خصائص الفئة المطلوبة للحساب غير مثبتة.",
  barcode_mapping: "مطابقة الباركود بالقناة غير مثبتة.", content_qc_and_media_approval: "فحص جودة المحتوى واعتماد الصور غير مثبتين.",
  brand_mapping: "مطابقة العلامة التجارية غير مثبتة.", image_dimensions_and_review: "أبعاد الصور واعتمادها غير مثبتين.",
  content_id_and_immutable_slicer_attributes: "هوية المحتوى وخصائص الخيارات التي لا تقبل التغيير غير مثبتة.",
  approved_noon_context_missing: "سياق معاينة تسليم نون غير مثبت.", handover_visibility_unproven: "ظهور طرق التسليم غير مثبت.",
  saved_default_unproven: "حفظ طريقة افتراضية غير مثبت.", saved_default_not_visible: "الطريقة المحفوظة ليست ضمن الطرق المعروضة في العينة.",
  selling_eligibility_unproven: "أهلية البيع غير مثبتة.", selling_not_eligible: "البيع غير مؤهل في هذه العينة.",
  fbpi_authorization_unproven: "تفويض FBPI غير مثبت.", fbpi_not_authorized: "العينة غير مفوضة لـFBPI.",
  shipment_scope_unproven: "نطاق الشحنة غير مثبت.", shipment_fulfillment_unproven: "جهة تنفيذ الشحنة غير مثبتة.",
  shipment_method_snapshot_unproven: "نسخة طريقة التسليم المحفوظة للشحنة غير مثبتة.", shipment_fee_unproven: "رسم الشحنة غير معروف.",
  shipment_snapshot_conflict: "نسخ الشحنة متعارضة؛ لا تُعتمد تكلفة نهائية.", batch_scope_unproven: "نطاق الدفعة غير مثبت.",
  batch_transport_cost_unproven: "تكلفة نقل الدفعة غير معروفة؛ لا تُعامل كصفر.", batch_transport_cost_conflict: "أدلة تكلفة رحلة الدفعة متعارضة.",
  batch_shipment_manifest_unproven: "بيان شحنات الدفعة غير مثبت.", platform_batch_excluded: "دفعة المنصة معزولة عن تكاليف البائع.",
  real_selling_eligibility_unproven: "أهلية البيع الفعلية لدى نون غير مثبتة.", real_fbpi_permission_unproven: "تفويض FBPI الفعلي غير مثبت.",
  real_handover_settings_unproven: "إعدادات التسليم الفعلية غير مثبتة.", operational_shipping_and_cost_authority_unapproved: "صلاحية تنفيذ الشحن وتسجيل تكاليفه لم تُعتمد.",
};
const DOC_HOSTS = new Set(["developer-docs.amazon", "developer-docs.amazon.com", "noon-docs.noonpartners.dev", "supportagent.noon.partners", "developers.trendyol.com"]);
const object = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
const array = (value) => Array.isArray(value) ? value : [];
const codes = (value) => Array.isArray(value) && value.every((code) => typeof code === "string");
const text = (value) => typeof value === "string" && value ? value : "غير معروف";
const units = (value) => Number.isSafeInteger(value) && value >= 0 ? String(value) : "غير معروف";
const label = (values, key, fallback = "غير معروف") => typeof key === "string" && Object.hasOwn(values, key) ? values[key] : fallback;
const money = (value) => object(value) && typeof value.amount === "string" && /^\d{1,12}(?:\.\d{1,2})?$/.test(value.amount)
  && typeof value.currency === "string" && /^[A-Z]{3}$/.test(value.currency) ? `${value.amount} ${value.currency}` : "غير معروف";
function zeroFlags(value) {
  return object(value) && value.synthetic === true && value.operational_effect === false && value.authorization_proven === false
    && object(value.effects) && Object.keys(value.effects).length === Object.keys(EFFECTS).length
    && Object.keys(EFFECTS).every((key) => value.effects[key] === 0);
}
function isolated(value) { return zeroFlags(value) && value.mode === "synthetic_catalog_preview" && typeof value.can_manage === "boolean"; }
function validNoon(value) {
  return zeroFlags(value) && value.mode === "synthetic_noon_handover_demo" && value.contract_version === "synthetic-noon-handover-v1"
    && codes(value.release_blockers) && Array.isArray(value.scenarios) && value.scenarios.every((scenario) => {
      const preview = scenario?.preview;
      return object(scenario) && Object.hasOwn(NOON_SCENARIOS, scenario.id) && zeroFlags(preview)
        && preview.mode === "synthetic_noon_handover_preview" && preview.contract_version === "synthetic-noon-handover-v1"
        && object(preview.stages) && ["handover_visibility", "saved_default", "selling_eligibility", "fbpi_authorization"].every((stage) => object(preview.stages[stage]))
        && Array.isArray(preview.shipments) && preview.shipments.every((shipment) => object(shipment) && object(shipment.method_snapshot))
        && Array.isArray(preview.batches) && preview.batches.every((batch) => object(batch) && [batch.transport_cost, batch.shipment_fees, batch.total_cost].every(object))
        && object(preview.summary) && codes(preview.blockers);
    });
}
function validPlan(value) {
  return object(value) && value.synthetic === true && value.operational_effect === false && value.authorization_proven === false && value.sendable === false
    && object(value.identity) && object(value.desired) && Object.hasOwn(ACTIONS, value.action)
    && (value.existing === null || object(value.existing)) && Array.isArray(value.diff) && value.diff.every(object)
    && Array.isArray(value.requirements) && value.requirements.every((requirement) => object(requirement) && codes(requirement.evidence))
    && codes(value.evidence) && codes(value.blockers) && object(value.contract) && value.contract.country === "SA"
    && value.contract.schema_status === "unproven" && value.contract.authorization_status === "unproven"
    && Array.isArray(value.contract.sources) && value.contract.sources.every(object);
}
function validResult(value) {
  return isolated(value) && value.contract_version === "synthetic-catalog-v1" && codes(value.release_blockers)
    && (value.noon_handover === undefined || validNoon(value.noon_handover))
    && Array.isArray(value.cases) && value.cases.length > 0 && value.cases.every((item) => {
      const source = item?.source;
      return object(item) && Object.hasOwn(CASES, item.id) && item.source_unchanged === true
        && item.replay?.same_identities === true && item.replay?.no_duplicate_drafts === true
        && object(source) && source.source === "synthetic_shared_net_atp" && typeof source.generation === "string"
        && source.already_net === true && source.safety_stock_applied === true && source.read_count === 1 && source.allocation_effect === false
        && Array.isArray(source.resources) && source.resources.every(object)
        && Array.isArray(source.products) && source.products.every((product) => object(product) && ["single", "bundle"].includes(product.kind)
          && Array.isArray(product.components) && product.components.every(object)) && Array.isArray(item.channels)
        && item.channels.every((channel) => object(channel) && Object.hasOwn(CHANNELS, channel.channel)
          && ["ok", "error"].includes(channel.status) && codes(channel.blockers)
          && Array.isArray(channel.drafts) && channel.drafts.every(validPlan));
    });
}
function safeUrl(value, kind) {
  if (typeof value !== "string") return null;
  try {
    const parsed = new URL(value);
    return parsed.protocol === "https:" && !parsed.username && !parsed.password
      && (kind === "image" ? parsed.hostname === "synthetic.invalid" : DOC_HOSTS.has(parsed.hostname)) ? value : null;
  } catch { return null; }
}
function Reasons({ values, empty = "لا يوجد دليل إضافي معروض." }) {
  return array(values).length ? <ul className="marketplace-catalog-reasons">{values.map((code, index) => <li key={`${code}-${index}`}>
    {label(REASONS, code, "لم يثبت أحد متطلبات القناة؛ تبقى هذه المعاينة دون صلاحية نشر.")}
  </li>)}</ul> : <p className="marketplace-catalog-muted">{empty}</p>;
}
function Field({ title, name, children }) { return <div><dt>{title}</dt><dd data-field={name}>{children}</dd></div>; }
function optionText(value) {
  return Array.isArray(value) ? value.length ? value.filter(object).map((option) => `${text(option.name)}: ${text(option.value)}`).join(" · ") || "غير معروف" : "بلا خيارات في العينة" : "غير معروف";
}
function existingState(value) {
  const proved = value.requirements.some((requirement) => requirement.field === "existing_listing" && requirement.status === "proved_synthetic");
  return !proved ? "unknown" : value.existing === null && value.intended_action === "create" ? "absent" : object(value.existing) ? "present" : "unknown";
}
function diffText(field, value, absent = false) {
  if (value === null || value === undefined) return absent ? "غير موجود في العينة" : "غير معروف";
  if (field === "price") return money(value);
  if (field === "images") return array(value).map((url) => safeUrl(url, "image") || "عنوان صورة غير مثبت").join(" · ") || "غير معروف";
  if (field === "options") return optionText(value);
  if (field === "identifier") return object(value) ? `${label(IDENTIFIERS, value.type)} · ${text(value.value)} · الدليل: ${text(value.evidence_id)}` : "غير معروف";
  if (["attributes", "provider_fields"].includes(field) && object(value)) return Object.entries(value).map(([key, entry]) => `${key}: ${typeof entry === "string" || typeof entry === "number" ? entry : typeof entry === "boolean" ? entry ? "نعم" : "لا" : "غير معروف"}`).join(" · ") || "غير معروف";
  return typeof value === "string" || (typeof value === "number" && Number.isFinite(value)) ? String(value) : "غير معروف";
}
function Source({ value, replay }) {
  const hasExposure = value.resources.some((resource) => ["existing_offer_units", "additional_offer_units", "total_offer_units"].some((key) => Object.hasOwn(resource, key)));
  return <div className="marketplace-catalog-source" data-testid="catalog-shared-source">
    <h4>مصدر صافٍ مشترك واحد للحالة</h4><p>جيل المصدر: <bdi>{text(value.generation)}</bdi> · قراءة المصدر مرة واحدة لنتيجة المعاينة.</p>
    <p className="marketplace-catalog-muted">المتاح صافٍ أصلًا بعد الحجوزات ومخزون الأمان؛ لا يُخصم الأمان ثانية. لا تُجمع أرصدة سلة وERP ولا يُضاف مخزون المنصة.</p>
    <div className="marketplace-catalog-source-products">{value.products.map((product, index) => <div key={`${product.product_id}-${index}`} data-testid={`catalog-source-product-${product.product_id}`}>
      <strong>{product.kind === "bundle" ? "طقم" : "منتج منفرد"} · <bdi>{text(product.product_id)}</bdi></strong>
      <ul>{product.components.map((component, partIndex) => <li key={`${component.component_sku}-${partIndex}`}><bdi>{text(component.component_sku)}</bdi> × {units(component.units_per_product)} وحدة لكل منتج</li>)}</ul>
      {product.components.length === 0 && <p>علاقة المكونات غير معروضة.</p>}
    </div>)}</div>
    {value.products.length === 0 && <p>علاقة مكونات المنتج والطقم غير معروضة.</p>}
    <div className="marketplace-catalog-scroll" tabIndex={0} role="region" aria-label="المتاح الصافي المشترك">
      <table><thead><tr><th scope="col">المكوّن</th><th scope="col">المتاح المادي الصافي بعد الأمان</th>
        {hasExposure && <th scope="col">المعروض القائم</th>}<th scope="col">{hasExposure ? "الزيادة المقبولة في المعاينة" : "اقتراح المصدر؛ لا يثبت زيادة"}</th>
        {hasExposure && <th scope="col">إجمالي التعرض المعروض</th>}<th scope="col">{hasExposure ? "المتبقي بعد القائم والزيادة" : "المتبقي المعروض"}</th></tr></thead>
        <tbody>{value.resources.map((resource, index) => <tr key={`${resource.component_sku}-${index}`} data-testid={`catalog-resource-${resource.component_sku}`}>
          <th scope="row"><bdi>{text(resource.component_sku)}</bdi></th><td data-field="net-available">{units(resource.net_available_after_safety)}</td>
          {hasExposure && <td data-field="existing-offers">{units(resource.existing_offer_units)}</td>}
          <td data-field="proposed">{hasExposure ? <span data-field="additional-offers">{units(resource.additional_offer_units)}</span> : units(resource.proposed_offer_units)}</td>
          {hasExposure && <td data-field="total-offers">{units(resource.total_offer_units)}</td>}
          <td data-field="remaining">{Number.isSafeInteger(resource.remaining_units)
            ? <><bdi dir="ltr">{String(resource.remaining_units)}</bdi>{resource.remaining_units < 0 && " · عجز معلوم"}</> : "غير معروف"}</td>
        </tr>)}</tbody>
      </table>
    </div>
    {value.resources.length === 0 && <p>لا موارد معروضة؛ لا يُستنتج رصيد صفري.</p>}
    <p className="marketplace-catalog-muted">المتاح المادي لا يُجمع مع الكميات المعروضة؛ المعروض تعرّض كمي وليس رصيدًا جديدًا.</p>
    {!hasExposure && <p className="marketplace-catalog-muted">التعرض القائم والزيادة المسموحة غير معروفين في هذه النتيجة؛ اقتراح المصدر وحده لا يثبت زيادة قابلة للنشر.</p>}
    <p className="marketplace-catalog-muted">اقتراحات داخل الحالة؛ ليست حجوزات. كميات عروض القنوات لا تمثل أرصدة مستقلة ولا تُجمع في الواجهة.</p>
    <p className="marketplace-catalog-replay">اختبار التكرار الاصطناعي: هويات المسودات ثابتة دون قوائم مكررة، ومصدر العينة لم يتغير.</p>
    {(replay.applied_drafts_before !== undefined || replay.applied_drafts_after !== undefined) && <p className="marketplace-catalog-muted">عدد المسودات في العينة قبل التكرار: {units(replay.applied_drafts_before)} · بعده: {units(replay.applied_drafts_after)}</p>}
  </div>;
}
function Contract({ value }) {
  return <details className="marketplace-catalog-contract"><summary>مرجع العقد الرسمي وما لم يثبت للسعودية</summary>
    <p>إصدار المرجع: <bdi>{text(value.version)}</bdi> · السوق المستهدف: السعودية SA.</p>
    <p className="marketplace-catalog-muted">مخطط الحساب السعودي وصلاحية النشر غير مثبتين. المرجع الوثائقي لا يمنح تصريحًا.</p>
    <ul>{value.sources.map((source, index) => <li key={`${source.url}-${index}`}>
      {safeUrl(source.url, "doc") ? <a href={source.url} target="_blank" rel="noopener noreferrer">{text(source.title)}</a> : "مرجع غير مثبت"} · <bdi>{text(source.version)}</bdi>
    </li>)}</ul>
    {value.sources.length === 0 && <p>لا مرجع رسمي معروض لهذه المسودة.</p>}
    <Reasons values={value.unproven_fields} />
  </details>;
}
function QuantityExposure({ value }) {
  if (!object(value)) return null;
  return <div className="marketplace-catalog-exposure"><h5>التعرض الكمي قبل ورود الطلبات</h5>
    <p className="marketplace-catalog-muted">الحد النظري لكل خيار ليس كمية إضافية لكل قائمة. السقف المعروض داخل المحاكاة لا يمنح صلاحية نشر.</p>
    <dl className="marketplace-catalog-fields">
      <Field title="الحد النظري لهذا الخيار" name="theoretical-limit">{units(value.theoretical_limit)}</Field>
      <Field title="الكمية المعروضة القائمة" name="existing-quantity">{units(value.existing_quantity)}</Field>
      <Field title="الكمية المطلوبة للمقارنة" name="requested-quantity">{units(value.requested_quantity)}</Field>
      <Field title="السقف المسموح في المعاينة" name="allowed-ceiling">{units(value.allowed_ceiling)}</Field>
    </dl>
    {array(value.blockers).length > 0 && <div className="marketplace-catalog-draft-blockers"><strong>زيادة كمية العرض معلّقة</strong><Reasons values={value.blockers} /></div>}
  </div>;
}
function Draft({ value }) {
  const desired = value.desired;
  const identifier = object(desired.identifier) ? desired.identifier : {};
  const exemption = identifier.type === "exemption" && identifier.value === null
    && value.requirements.some((requirement) => requirement.field === "identifier" && requirement.status === "proved_synthetic");
  const images = array(desired.images);
  const observed = existingState(value);
  return <article className="marketplace-catalog-draft" data-testid={`catalog-draft-${value.identity.product_id}`}>
    <header><h5>{text(desired.title)}</h5><p className={`marketplace-catalog-action ${value.action === "held" ? "marketplace-catalog-action-held" : ""}`} data-field="action">{label(ACTIONS, value.action)} · عينة دون إرسال</p></header>
    {value.action === "held" && value.intended_action && <p className="marketplace-catalog-muted">الإجراء المقصود قبل التعليق: {label(ACTIONS, value.intended_action)}</p>}
    <dl className="marketplace-catalog-fields">
      <Field title="المنتج في ميزان" name="product"><bdi>{text(value.identity.product_id)}</bdi></Field>
      <Field title="SKU المطابقة" name="sku"><bdi>{text(value.identity.sku)}</bdi></Field>
      <Field title="الخيار المطابق" name="variant"><bdi>{text(value.identity.variant_id)}</bdi></Field>
      <Field title="خيارات المسودة" name="options">{optionText(desired.options)}</Field>
      <Field title="SKU المسودة" name="desired-sku"><bdi>{text(desired.sku)}</bdi></Field>
      <Field title="الفئة المقترحة" name="category"><bdi>{text(desired.category_id)}</bdi></Field>
      <Field title="العلامة التجارية" name="brand"><bdi>{text(desired.brand)}</bdi></Field>
      <Field title="السعر في العينة" name="price"><bdi>{money(desired.price)}</bdi></Field>
      <Field title="كمية العرض المقترحة في العينة" name="quantity">{units(desired.quantity)}</Field>
      <Field title="نوع المعرّف أو الإعفاء" name="identifier-type">{label(IDENTIFIERS, identifier.type)}</Field>
      <Field title="قيمة المعرّف" name="identifier-value"><bdi>{exemption ? "لا ينطبق؛ إعفاء اصطناعي" : text(identifier.value)}</bdi></Field>
      <Field title="دليل المعرّف أو الإعفاء الاصطناعي" name="identifier-evidence"><bdi>{text(identifier.evidence_id)}</bdi></Field>
      <Field title="حالة القائمة الحالية في العينة" name="existing">{observed === "absent" ? "ثبت عدم وجودها في العينة" : observed === "present" ? "موجودة في العينة" : "غير معروف"}</Field>
    </dl>
    <QuantityExposure value={value.quantity_exposure} />
    <details className="marketplace-catalog-content"><summary>الوصف وبيانات الصور وخصائص الفئة</summary>
      <p data-field="description">{text(desired.description)}</p>
      <p className="marketplace-catalog-muted">عناوين صور اصطناعية للعرض كنص فقط؛ لم تُحمَّل الصور أو تُراجع جودتها.</p>
      {images.length ? <ul className="marketplace-catalog-images" data-field="images">{images.map((url, index) => <li key={index}><bdi>{safeUrl(url, "image") || "عنوان صورة غير مثبت"}</bdi></li>)}</ul> : <p data-field="images">غير معروف</p>}
      <p className="marketplace-catalog-muted">خصائص الفئة في العينة: {diffText("attributes", desired.attributes)}</p>
      <p className="marketplace-catalog-muted">حقول القناة في العينة: {diffText("provider_fields", desired.provider_fields)}</p>
    </details>
    <div className="marketplace-catalog-diffs"><h5>فروق المسودة</h5>
      {value.diff.length ? <div className="marketplace-catalog-scroll" tabIndex={0} role="region" aria-label="الفروق بين القائمة ومسودة العرض"><table>
        <thead><tr><th scope="col">الحقل</th><th scope="col">قبل</th><th scope="col">بعد</th></tr></thead>
        <tbody>{value.diff.map((change, index) => <tr key={`${change.field}-${index}`}><th scope="row">{label(FIELDS, change.field, "حقل غير مثبت")}</th><td>{diffText(change.field, change.before, observed === "absent")}</td><td>{diffText(change.field, change.after)}</td></tr>)}</tbody>
      </table></div> : <p className="marketplace-catalog-muted">{value.action === "unchanged" ? "لا فروق في الحقول المثبتة بالعينة." : "لا فروق مثبتة معروضة؛ لا يُستنتج اكتمال المتطلبات."}</p>}
    </div>
    <details className="marketplace-catalog-requirements"><summary>المتطلبات: المثبت في العينة والمجهول</summary>
      <ul>{value.requirements.map((requirement, index) => <li key={`${requirement.field}-${index}`}>
        <strong>{label(FIELDS, requirement.field, "متطلب إضافي")}: {label(REQUIREMENT_STATUS, requirement.status)}</strong>
        {requirement.status === "proved_synthetic" && requirement.evidence.length > 0 ? <p className="marketplace-catalog-muted">دليل اصطناعي مرفق لهذا المتطلب؛ لا يثبت تأهيل الحساب.</p> : <Reasons values={requirement.evidence} />}
      </li>)}</ul>
    </details>
    {value.blockers.length > 0 && <div className="marketplace-catalog-draft-blockers"><strong>أسباب التعليق</strong><Reasons values={value.blockers} /></div>}
    <Contract value={value.contract} />
  </article>;
}
function Channel({ definition, value }) {
  const unavailable = !value || value.status === "error";
  return <section className="marketplace-catalog-channel" data-testid={`catalog-channel-${definition}`}>
    <h4><bdi>{CHANNELS[definition]}</bdi></h4>
    {unavailable ? <div className="marketplace-catalog-channel-error" role="note"><strong>مسودة هذه القناة غير متاحة</strong><p>تعذر إعداد عينة هذه القناة. تبقى القنوات المستقلة معروضة دون إرسال.</p><Reasons values={value?.blockers} /></div>
      : <><p className="marketplace-catalog-muted">مسودات مقارنة اصطناعية؛ ليست قوائم منشورة.</p>{value.drafts.map((draft, index) => <Draft key={`${draft.identity.product_id}-${draft.identity.variant_id}-${index}`} value={draft} />)}
        {value.drafts.length === 0 && <p>لم تُعرض مسودات لهذه القناة؛ لا تعني القائمة الفارغة اكتمالها.</p>}
        <Reasons values={value.blockers} empty="" /></>}
  </section>;
}
const noonMoney = (value) => value?.known === true ? money(value) : "غير معروف";
function noonSnapshot(value) {
  return value?.method === "platform" ? NOON_METHODS.platform
    : Object.hasOwn(NOON_METHODS, value?.method) && Number.isSafeInteger(value?.default_revision ?? value?.revision) && (value.default_revision ?? value.revision) > 0
      ? `${NOON_METHODS[value.method]} · المراجعة ${value.default_revision ?? value.revision}` : "غير معروف";
}
function NoonHandover({ value }) {
  return <details className="marketplace-catalog-noon" data-testid="catalog-noon-handover"><summary>نون — مراحل التسليم وتكلفة الدفعة الاصطناعية</summary>
    <p className="marketplace-catalog-muted">ظهور الطريقة وحفظ الافتراضي وأهلية البيع وتفويض FBPI أدلة مستقلة داخل المحاكاة. التفويض الفعلي غير مثبت.</p>
    {value.scenarios.map((scenario) => {
      const preview = scenario.preview, stages = preview.stages, summary = preview.summary;
      const visible = stages.handover_visibility, saved = stages.saved_default, selling = stages.selling_eligibility, fbpi = stages.fbpi_authorization;
      return <details className="marketplace-catalog-noon-scenario" key={scenario.id} data-testid={`catalog-noon-${scenario.id}`}><summary>{NOON_SCENARIOS[scenario.id]}</summary>
        <dl className="marketplace-catalog-fields">
          <Field title="ظهور طرق التسليم" name="noon-visibility">{visible.proof === "proved_synthetic" && Array.isArray(visible.visible_methods)
            ? visible.visible_methods.length ? visible.visible_methods.map((method) => label(NOON_METHODS, method)).join(" · ") : "لا طرق معروضة في العينة" : "غير معروف"}</Field>
          <Field title="الافتراضي المحفوظ في العينة" name="noon-default">{saved.proof === "proved_synthetic" ? noonSnapshot(saved) : "غير معروف"}</Field>
          <Field title="أهلية البيع" name="noon-selling">{selling.proof === "proved_synthetic" && typeof selling.eligible === "boolean" ? selling.eligible ? "مؤهل في العينة فقط" : "غير مؤهل في العينة" : "غير معروف"}</Field>
          <Field title="تفويض FBPI" name="noon-fbpi">{fbpi.proof === "proved_synthetic" && typeof fbpi.authorized === "boolean" ? fbpi.authorized ? "تفويض اصطناعي فقط" : "غير مفوض في العينة" : "غير معروف"}</Field>
        </dl>
        {preview.shipments.length > 0 && <><p className="marketplace-catalog-muted">الشحنات تحتفظ بنسخة طريقة التسليم ومراجعتها. تغيير الافتراضي لا يغيّر شحنة سابقة.</p>
          <ul className="marketplace-catalog-noon-shipments">{preview.shipments.map((shipment, index) => <li key={`${shipment.shipment_id}-${index}`} data-testid={`catalog-noon-shipment-${shipment.shipment_id}`}>
            <bdi>{text(shipment.shipment_id)}</bdi> · {noonSnapshot(shipment.method_snapshot)} · رسم الشحنة: <bdi>{noonMoney(shipment.shipment_fee)}</bdi>
          </li>)}</ul></>}
        {preview.batches.map((batch, index) => <div className="marketplace-catalog-noon-batch" key={`${batch.batch_id}-${index}`}>
          <strong>الدفعة: <bdi>{text(batch.batch_id)}</bdi></strong>
          {batch.status === "isolated_platform" && <p>دفعة المنصة معزولة عن تكاليف البائع.</p>}
          <dl className="marketplace-catalog-fields">
            <Field title="نقل الدفعة لنقطة التسليم" name="noon-transport"><bdi>{noonMoney(batch.transport_cost)}</bdi></Field>
            <Field title="رسوم الشحنات داخل الدفعة" name="noon-shipment-fees"><bdi>{noonMoney(batch.shipment_fees)}</bdi></Field>
            <Field title="إجمالي تكلفة الدفعة" name="noon-batch-total"><bdi>{noonMoney(batch.total_cost)}</bdi></Field>
          </dl>
          <p className="marketplace-catalog-muted">{batch.transport_cost.known === true && batch.transport_cost.counted_once === true ? "الرحلة محتسبة مرة واحدة للدفعة؛ لا تكرر لكل طرد." : "تكلفة الرحلة غير مثبتة؛ لا تُعامل كصفر."}</p>
          {Number.isSafeInteger(batch.duplicate_batch_records) && <p className="marketplace-catalog-muted">سجلات دفعة مكررة مستبعدة: {units(batch.duplicate_batch_records)}</p>}
        </div>)}
        <dl className="marketplace-catalog-fields marketplace-catalog-noon-summary">
          <Field title="رحلات المعاينة" name="noon-trips">{units(summary.trip_count)}</Field>
          <Field title="إجمالي تكلفة المعاينة" name="noon-total"><bdi>{money({ amount: summary.total_cost, currency: summary.currency })}</bdi></Field>
        </dl>
        <p className="marketplace-catalog-muted">شحنات المنصة المعزولة: {units(summary.excluded_platform_shipments)}</p>
        <Reasons values={preview.blockers} empty="لا موانع إضافية في العينة؛ لا يثبت ذلك تفويضًا فعليًا." />
      </details>;
    })}
    <Reasons values={value.release_blockers} />
  </details>;
}

export default function MarketplaceCatalogPreview() {
  const [result, setResult] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [caseId, setCaseId] = useState(null);
  const active = useRef(null);
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; active.current?.abort(); }; }, []);
  const load = async () => {
    if (active.current) return;
    const controller = new AbortController(); active.current = controller;
    setBusy(true); setResult(null); setError(""); setCaseId(null);
    try {
      const { data } = await api.get("/marketplace-hub/catalog/preview", { signal: controller.signal, timeout: 20000 });
      if (!mounted.current || active.current !== controller) return;
      if (!validResult(data)) { setError("تعذر إثبات عزل معاينة الكتالوج الاصطناعية. لم تُعرض المسودات."); return; }
      setResult(data); setCaseId(data.cases[0].id);
    } catch (failure) {
      if (mounted.current && !controller.signal.aborted) setError([401, 403].includes(failure?.response?.status)
        ? "تعذر عرض معاينة الكتالوج. يلزم تسجيل الدخول وصلاحية قراءة قسم قنوات البيع. أُزيلت النتيجة السابقة."
        : "تعذر تحميل معاينة الكتالوج الاصطناعية. حاول مجددًا لاحقًا.");
    } finally {
      if (active.current === controller) active.current = null;
      if (mounted.current) setBusy(false);
    }
  };
  const selected = result?.cases.find((item) => item.id === caseId);
  return <section className="marketplace-catalog-preview" dir="rtl" aria-busy={busy} data-testid="marketplace-catalog-preview">
    <div className="marketplace-catalog-header"><div><p className="marketplace-catalog-eyebrow">بيانات اصطناعية · معاينة دون إرسال</p><h3>معاينة كتالوج قنوات البيع</h3></div>
      <button type="button" data-testid="catalog-preview-load" onClick={load} disabled={busy}>{busy ? "جارٍ تحميل المعاينة…" : "عرض مسودات الكتالوج الاصطناعية"}</button>
    </div>
    <p>منتج منفرد وطقم بمكوّن مشترك. تُعرض بيانات الصور كنص فقط. لا تعني نتيجة العينة اعتماد النشر أو جاهزية حساب فعلي.</p>
    <p className="marketplace-catalog-blocked"><strong>الإرسال والنشر الفعلي محجوبان</strong> حتى إثبات عقود القنوات السعودية ومتطلبات المنتج والصلاحيات والاعتماد المنفصل.</p>
    {busy && <p role="status">جارٍ تحميل عينة ثابتة؛ لا تُرسل مسودة إلى أي سوق.</p>}
    {error && <p className="marketplace-catalog-error" role="alert">{error}</p>}
    {!result && !busy && !error && <p className="marketplace-catalog-muted">تُحمَّل المسودات يدويًا. لا توجد بيانات محمّلة بعد.</p>}
    {result && <div className="marketplace-catalog-result" data-testid="catalog-preview-result">
      <div className="marketplace-catalog-effects" aria-label="آثار التشغيل">{Object.entries(EFFECTS).map(([key, title]) => <span key={key} data-testid={`catalog-effect-${key}`}>{title}: {result.effects[key]}</span>)}</div>
      <p className="marketplace-catalog-muted">العينة معزولة. لا تنشئ قائمة أو تخصيصًا فعليًا ولا تثبت صلاحية النشر.</p>
      <div className="marketplace-catalog-case-tabs" role="group" aria-label="حالات مقارنة الكتالوج">{result.cases.map((item) => <button type="button" key={item.id} data-testid={`catalog-case-${item.id}`} aria-pressed={caseId === item.id} onClick={() => setCaseId(item.id)}>{CASES[item.id]}</button>)}</div>
      {selected && <div data-testid="catalog-selected-case"><Source value={selected.source} replay={selected.replay} />
        <div className="marketplace-catalog-channels">{Object.keys(CHANNELS).map((channel) => <Channel key={channel} definition={channel} value={selected.channels.find((item) => item.channel === channel)} />)}</div>
      </div>}
      <div className="marketplace-catalog-release-blockers"><h4>ما يمنع النشر والإصدار الموحد</h4><Reasons values={result.release_blockers} empty="تفاصيل الاعتماد غير معروضة؛ يظل النشر محجوبًا." /></div>
      {result.noon_handover && <NoonHandover value={result.noon_handover} />}
    </div>}
  </section>;
}
