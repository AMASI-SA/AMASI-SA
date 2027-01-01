import { useCallback, useEffect, useId, useRef, useState } from "react";
import api from "../lib/api";
import MarketplaceProposalLab from "./MarketplaceProposalLab";
import MarketplaceFulfillmentPreview from "./MarketplaceFulfillmentPreview";
import MarketplaceCatalogPreview from "./MarketplaceCatalogPreview";
import "./MarketplaceHub.css";

const CHANNELS = [
  { channel: "amazon_sa", label: "Amazon.sa", initial: "A", caption: "أمازون السعودية" },
  { channel: "noon_ksa", label: "Noon KSA", initial: "n", caption: "نون السعودية" },
  { channel: "trendyol_ksa", label: "Trendyol KSA", initial: "t", caption: "ترينديول الخليج · السعودية" },
  { channel: "salla", label: "سلة", initial: "س", caption: "قناة مستقلة خارج التجربة" },
];
const SCENARIOS = [
  ["baseline", "طلب وخيار"], ["cancelled", "إلغاء الطلب"],
  ["stale_after_cancel", "تحديث قديم بعد الإلغاء"], ["split_shipment", "شحن مجزأ"],
  ["partial_return", "مرتجع جزئي"], ["unmatched_variant", "خيار غير مطابق"],
  ["shared_component", "طقم بمكوّن مشترك"], ["state_conflict", "تعارض حالة للمراجعة"],
];
const ORDER_STATUS = {
  pending: "قيد الانتظار", confirmed: "مؤكد", partially_shipped: "شحن جزئي", shipped: "مشحون",
  cancelled: "ملغي", partially_returned: "مرتجع جزئي", returned: "مرتجع", unknown: "حالة غير معروفة",
};
const MAPPING_STATUS = { matched: "مطابق", unmatched: "غير مطابق", ambiguous: "مطابقة ملتبسة" };
const OUTCOME_LABELS = {
  applied: "تحديث محفوظ", inserted: "طلب تجريبي محفوظ", updated: "تحديث محفوظ",
  duplicate: "حدث مكرر بلا تغيير", stale: "تحديث قديم متجاهل", ignored_stale: "تحديث قديم متجاهل",
  terminal: "حالة نهائية محفوظة", ignored_terminal: "حالة نهائية محفوظة",
  conflict: "تحديث متعارض معزول للمراجعة", conflicted: "تحديث متعارض معزول للمراجعة",
  conflicting_timestamp: "توقيت متعارض يتطلب المراجعة", regressive: "تراجع غير مثبت يتطلب المراجعة",
  dominated: "تحديث لم يضف تقدمًا مثبتًا", subsumed: "تحديث يشمله الدليل المثبت",
  equivalent: "تحديث مكافئ للحالة المثبتة", review_resolved: "قرار مراجعة محفوظ",
  dominated_evidence: "تحديث يشمله دليل تقدم الكميات المحفوظ",
  conflict_state_regression: "تراجع حالة معزول للمراجعة",
  conflict_line_progress: "تقدم سطور متعارض معزول للمراجعة",
  conflict_quantity_regression: "تراجع كميات معزول للمراجعة",
  conflict_equal_timestamp: "تحديثان متعارضان بالتوقيت نفسه",
  conflict_source_time_regression: "تعارض التوقيت مع تقدم الكميات",
  conflict_terminal_revision: "تعديل متعارض لحالة نهائية",
  conflict_terminal_evidence: "أدلة إلغاء أو مرتجع تتطلب المطابقة",
  conflict_unknown_status: "حالة غير معروفة معزولة للمراجعة",
  resolved: "قرار مراجعة محفوظ", resolution_duplicate: "قرار مراجعة محفوظ سابقًا",
  legacy_snapshot_evidence: "دليل الحالة المحفوظة في السجل السابق",
};
const CONFLICT_REASONS = {
  conflict_equal_timestamp: "تحديثان بالتوقيت نفسه دون دليل كميات يحسم الانتقال.",
  conflict_state_regression: "تراجع في حالة الطلب لا تثبته كميات السطر أو تسلسل مصدر معتمد.",
  conflict_line_progress: "يزيد التحديث بعض كميات السطور وينقص أخرى؛ لا توجد حالة واحدة مثبتة.",
  conflict_quantity_regression: "عدادات تراكمية أحدث تتراجع دون دليل تصحيح معتمد.",
  conflict_source_time_regression: "تقدم الكميات يتعارض مع توقيت المصدر ويحتاج إلى مراجعة.",
  conflict_terminal_revision: "التحديث يناقض أدلة الكميات في حالة نهائية محفوظة.",
  conflict_terminal_evidence: "يتعارض دليل الإلغاء أو المرتجع مع توقيت المصدر أو الحالة؛ يبقى الطلب معزولًا حتى المطابقة.",
  conflict_unknown_status: "الحالة الواردة غير مثبتة ولا تستبدل الحالة المعروفة.",
  conflicting_timestamp: "تحديثان بالتوقيت نفسه دون دليل يحسم الانتقال.",
  state_regression: "تراجع في حالة الطلب دون دليل معتمد.",
  regressive: "تراجع في الكميات أو الحالة يحتاج إلى المراجعة.",
  unknown_status: "حالة واردة غير مثبتة لا تستبدل الحالة المعروفة.",
};
const count = (value) => Number.isInteger(value) && value >= 0 ? String(value) : "غير معروف";
const channelLabel = (channel) => CHANNELS.find((item) => item.channel === channel)?.label || "قناة غير معروفة";
const isAbort = (error) => error?.code === "ERR_CANCELED" || error?.name === "AbortError" || error?.name === "CanceledError";
const requiresReview = (order) => order.review_required === true || order.review_status === "conflicted"
  || (order.conflicts || []).some((conflict) => conflict.status === "open");
function requestError(error, fallback) {
  // Provider diagnostics can contain access tokens. Display only local messages.
  if (error?.response?.status === 403) return "لا تملك صلاحية هذه التجربة. اطلب إتاحة قنوات البيع من المسؤول.";
  if (error?.response?.status === 401) return "انتهت جلسة الدخول. أعد تسجيل الدخول لعرض قنوات البيع.";
  if (error?.response?.status === 503) return "بيئة قنوات البيع التجريبية غير متاحة حاليًا. حاول لاحقًا.";
  if (error?.response?.status === 409) return "تعذر حفظ التغيير لتعارض البيانات. حدّث العرض وتحقق من هوية الحساب والمطابقة.";
  if (error?.response?.status === 422 || error?.response?.status === 400) return "تحقق من الحقول التجريبية المطلوبة وهوية الحساب والخيار، ثم أعد المحاولة.";
  return fallback;
}

function ConflictReview({ order, conflict, canManage, onResolve }) {
  const [note, setNote] = useState("");
  const noteId = useId();
  const validRevision = Number.isInteger(order.revision) && order.revision > 0;
  const reconciliationRequired = conflict.can_retain_confirmed === false || conflict.reason === "conflict_terminal_evidence";
  const canResolve = canManage && !reconciliationRequired && validRevision && Boolean(conflict.event_id) && Boolean(note.trim());
  const candidate = conflict.candidate;
  return <section className="marketplace-conflict" data-testid="conflict-candidate">
    <h4>تحديث معزول غير معتمد</h4>
    <p>{CONFLICT_REASONS[conflict.reason] || "لا يوجد دليل كاف لاعتماد هذا التحديث. راجع البيانات قبل تسجيل القرار."}</p>
    {reconciliationRequired && <p role="alert" data-testid="terminal-reconciliation-required">لا يمكن رفض دليل الإلغاء أو المرتجع بقرار الاحتفاظ بالحالة. يلزم دليل مطابقة معتمد، ويستمر استبعاد الطلب من احتياج المكونات.</p>}
    <p className="marketplace-muted">معرّف الحدث: <bdi>{conflict.event_id}</bdi></p>
    {candidate ? <>
      <dl className="marketplace-identities">
        <div><dt>الحالة الواردة</dt><dd>{ORDER_STATUS[candidate.status] || ORDER_STATUS.unknown}</dd></div>
        <div><dt>توقيت التحديث الوارد</dt><dd><bdi>{candidate.occurred_at || "غير معروف"}</bdi></dd></div>
      </dl>
      {(candidate.lines || []).map((line, index) => <div className="marketplace-candidate-line" key={line.external_line_id || index}>
        <strong>{line.title || "سطر التحديث الوارد"}</strong>
        <p>السطر: <bdi>{line.external_line_id || "غير معروف"}</bdi> · SKU: <bdi>{line.seller_sku || "غير معروف"}</bdi> · الخيار: <bdi>{line.variant_id || "غير محدد"}</bdi> · القائمة: <bdi>{line.listing_id || "غير محدد"}</bdi></p>
        {(line.options || []).length > 0 && <p className="marketplace-options">{line.options.map((option, optionIndex) => <span key={`${option.name}-${optionIndex}`}>{option.name}: {option.value}</span>)}</p>}
        <div className="marketplace-line-totals"><span>الكمية: {count(line.quantity)}</span><span>المشحون: {count(line.shipped_quantity)}</span><span>الملغي: {count(line.cancelled_quantity)}</span><span>المرتجع: {count(line.returned_quantity)}</span><span>{line.unit_price == null ? "السعر غير معروف" : <>سعر الوحدة الوارد: <bdi>{line.unit_price} {order.currency}</bdi></>}</span></div>
      </div>)}
    </> : <p className="marketplace-muted">تفاصيل التحديث غير متاحة؛ حدّث العرض قبل المراجعة.</p>}
    <form className="marketplace-review-form" data-testid="review-form" onSubmit={(event) => {
      event.preventDefault();
      if (!canResolve) return;
      onResolve({ channel: order.channel, seller_id: order.seller_id, external_order_id: order.external_order_id,
        event_id: conflict.event_id, expected_revision: order.revision, decision: "retain_confirmed", note: note.trim() });
    }}>
      <label htmlFor={noteId}>سبب اعتماد الحالة المثبتة ورفض التحديث المتعارض</label>
      <textarea id={noteId} data-testid="review-note" value={note} required maxLength={500} rows={3} disabled={!canManage || !validRevision || reconciliationRequired} onChange={(event) => setNote(event.target.value)} placeholder="سجّل سبب القرار التجريبي دون أسرار أو بيانات فعلية." />
      <p className="marketplace-muted">يحفظ هذا القرار الحالة المثبتة فقط؛ لا يعتمد البيانات المتعارضة ولا يعيد فتح طلب ملغي.</p>
      <button className="marketplace-button marketplace-button-review" data-testid="review-resolve" disabled={!canResolve}>اعتماد الحالة المثبتة ورفض التحديث المتعارض</button>
    </form>
  </section>;
}

function OrderCard({ order, canManage, onResolve }) {
  const conflicted = requiresReview(order);
  const openConflicts = (order.conflicts || []).filter((conflict) => conflict.status === "open");
  const resolvedConflicts = (order.conflicts || []).filter((conflict) => conflict.status === "resolved");
  const legacyPending = Number.isInteger(order.legacy_receipts_pending) && order.legacy_receipts_pending > 0;
  return <article className="marketplace-order" data-testid="staged-order">
    <div className="marketplace-order-heading">
      <div><h3><bdi>{order.external_order_id}</bdi></h3><p>{channelLabel(order.channel)} · <bdi>{order.seller_id}</bdi></p></div>
      <span className={`marketplace-pill ${order.status === "cancelled" ? "marketplace-pill-alert" : ""}`}>
        {conflicted && "الحالة المثبتة: "}{ORDER_STATUS[order.status] || ORDER_STATUS.unknown}
      </span>
    </div>
    {conflicted && <div className="marketplace-quarantine" role="alert" data-testid="order-review-required">
      <strong>تعارض يتطلب المراجعة · الطلب معزول</strong>
      <p>هذا الطلب مستبعد من معاينة المكونات حتى حسم التعارض. تبقى الحالة المثبتة أدناه مرجعًا للعرض؛ التحديث الوارد غير معتمد.</p>
    </div>}
    {legacyPending && <div className="marketplace-quarantine" role="alert" data-testid="legacy-receipts-pending">
      <strong>أحداث قديمة تنتظر إعادة المعالجة: {order.legacy_receipts_pending}</strong>
      <p>يلزم إعادة معالجة هذه الأحداث من مصدرها الاصطناعي قبل حسم المراجعة. قرارات المراجعة معطّلة؛ إغلاق تعارض ظاهر لا يحسم أحداثًا مجهولة.</p>
    </div>}
    {openConflicts.map((conflict) => <ConflictReview key={conflict.event_id} order={order} conflict={conflict} canManage={canManage && !legacyPending} onResolve={onResolve} />)}
    {resolvedConflicts.length > 0 && <details className="marketplace-resolved-conflicts" data-testid="resolved-conflicts">
      <summary>تعارضات تمت مراجعتها: {resolvedConflicts.length}</summary>
      <ul>{resolvedConflicts.map((conflict) => <li key={conflict.event_id}><bdi>{conflict.event_id}</bdi> · قرار مراجعة محفوظ</li>)}</ul>
    </details>}
    {Array.isArray(order.event_history) && order.event_history.length > 0 && <details className="marketplace-event-history" data-testid="event-history">
      <summary>سجل الأحداث: {order.event_history.length}</summary>
      <ol>{order.event_history.map((event, index) => <li key={`${event.event_id}-${index}`}>
        <strong><bdi>{event.event_id}</bdi></strong>
        <span>{ORDER_STATUS[event.status] || ORDER_STATUS.unknown} · <bdi>{event.occurred_at || "التوقيت غير معروف"}</bdi></span>
        <span>النتيجة: {OUTCOME_LABELS[event.outcome] || "نتيجة غير مصنفة؛ راجع سجل التعارض"}</span>
      </li>)}</ol>
    </details>}
    <div className="marketplace-order-meta">
      <span>العملة: <bdi>{order.currency || "غير معروفة"}</bdi></span>
      <span>{order.fulfillment === "merchant" ? "التنفيذ لدى البائع" : order.fulfillment === "platform" ? "التنفيذ لدى المنصة" : "جهة التنفيذ غير مثبتة"}</span>
      <span>تحديث: <bdi>{order.occurred_at || "غير معروف"}</bdi></span>
    </div>
    {(order.lines || []).map((line) => <div className="marketplace-line" key={line.external_line_id}>
      <div className="marketplace-line-title"><strong>{line.title || "منتج تجريبي"}</strong>
        <span className={`marketplace-pill marketplace-map-${line.mapping_status || "unmatched"}`}>
          {MAPPING_STATUS[line.mapping_status] || MAPPING_STATUS.unmatched}
        </span>
      </div>
      <dl className="marketplace-identities">
        <div><dt>السطر</dt><dd><bdi>{line.external_line_id}</bdi></dd></div>
        <div><dt>SKU البائع</dt><dd><bdi>{line.seller_sku || "غير معروف"}</bdi></dd></div>
        <div><dt>معرّف الخيار</dt><dd><bdi>{line.variant_id || "غير محدد"}</bdi></dd></div>
        <div><dt>معرّف القائمة</dt><dd><bdi>{line.listing_id || "غير محدد"}</bdi></dd></div>
      </dl>
      {(line.options || []).length > 0 && <p className="marketplace-options">{line.options.map((option, index) =>
        <span key={`${option.name}-${index}`}>{option.name}: {option.value}</span>)}</p>}
      <div className="marketplace-line-totals">
        <span>الكمية: {count(line.quantity)}</span><span>المشحون: {count(line.shipped_quantity)}</span>
        <span>الملغي: {count(line.cancelled_quantity)}</span><span>المرتجع: {count(line.returned_quantity)}</span>
        <span>{line.unit_price == null ? "السعر غير معروف" : <>سعر الوحدة: <bdi>{line.unit_price} {order.currency}</bdi></>}</span>
      </div>
      {line.mapping && <p className="marketplace-muted">منتج ميزان التجريبي: <bdi>{line.mapping.mezan_product_id}</bdi>
        {line.mapping.mezan_variant_id && <> · الخيار: <bdi>{line.mapping.mezan_variant_id}</bdi></>}</p>}
      {Array.isArray(line.mapping?.components) && line.mapping.components.length > 0 && <p className="marketplace-muted">
        مكوّنات الطقم: {line.mapping.components.map((part) => `${part.component_sku} × ${part.units}`).join("، ")} · للعرض فقط
      </p>}
    </div>)}
  </article>;
}

const READONLY_ROOT = "/marketplace-hub/readonly";
const READONLY_STATES = {
  not_configured: "لم تُضبط", disabled: "موقوفة", waiting_approval: "بانتظار الاعتماد",
  ready: "مؤهلة للفحص الأول", authorization_expired: "انتهى التفويض",
  permission_missing: "صلاحية القراءة ناقصة", error: "تعذر التحقق",
  credentials_missing: "الإعداد الخاص غير متاح", provider_unavailable: "تعذر الوصول إلى المنصة",
  readiness_unavailable: "بيانات القناة غير مكتملة",
};
const READONLY_DOCS = {
  amazon_sa: "https://developer-docs.amazon.com/sp-api/docs/authorizing-selling-partner-api-applications",
  noon_ksa: "https://supportagent.noon.partners/portal/en/kb/articles/noon-api-platform",
  trendyol_ksa: "https://developers.trendyol.com/v3.0/docs/4-frequently-asked-questions",
};
const READONLY_GAPS = {
  authorization_required: "يتطلب تفويض التطبيق من لوحة البائع.",
  permission_missing: "لم تُثبت صلاحيات القراءة المطلوبة.",
  secret_not_configured: "الإعداد الخاص غير متاح للخادم بعد.",
  live_network_disabled: "بوابة الاتصال الحي مغلقة.",
  seller_registration_is_not_app_authorization: "تسجيل البائع لا يثبت تفويض التطبيق. أكمل تفويض القراءة من لوحة البائع.",
  live_network_approval_required: "القراءة عبر الاتصال الحي تتطلب اعتماد منفصل قبل تشغيلها.",
  contract_unverified: "عقد هذه القدرة لم يُثبت لهذا السوق.",
  api_access_not_approved: "يتطلب اعتماد وصول API من المنصة.",
};
const privateReadAccessMessage = "القراءة الرسمية خاصة بالمالك حاليًا. صلاحيات المحاكاة لا تمنح الوصول إلى إعداداتها أو سجلاتها.";
const nativeText = (value, fallback = "غير معروف") => typeof value === "string" && value ? value : fallback;
const nativeLimit = (connection) => connection.channel === "noon_ksa" ? 50 : 20;
const qualifiedForPreview = (data, connection) => data?.can_manage === true && data.live_network_enabled === true
  && connection.enabled === true && connection.status === "ready" && connection.secret_configured === true
  && connection.preview_available === true;
const hasCurrentOrdersProof = (readiness, channel) => readiness?.orders_read_permission?.state === "proven"
  && typeof readiness.orders_read_permission.proved_at === "string"
  && readiness.last_successful_read?.current === true && readiness.last_successful_read.scope?.resource === "orders"
  && readiness.last_successful_read.scope?.country === "SA" && readiness.last_successful_read.scope?.channel === channel;
const nativeErrorCode = (error) => typeof error?.response?.data?.detail?.code === "string" ? error.response.data.detail.code : null;
const nativeCapabilityRevoked = (error, kind) => error?.response?.status === 401
  || (error?.response?.status === 403 && (kind !== "preview" || !["permission_missing", "disabled"].includes(nativeErrorCode(error))));
function toRiyadhInput(value) {
  if (!value || !Number.isFinite(Date.parse(value))) return "";
  const date = new Date(value);
  return new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Riyadh", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23", ...(date.getMilliseconds() ? { fractionalSecondDigits: 3 } : {}) }).format(date).replace(" ", "T").replace(",", ".");
}
const fromRiyadhInput = (value) => /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,3})?)?$/.test(value) ? `${value.length === 16 ? value + ":00" : value.replace(/\.0+$/, "")}+03:00` : null;
function nativeError(error, { loading = false } = {}) {
  const status = error?.response?.status;
  if (nativeErrorCode(error) === "authorization_expired") return "انتهى التفويض. راجع الاعتماد الخاص وأعد التحقق من الحالة.";
  if (status === 403) return loading ? privateReadAccessMessage : "صلاحية القراءة المطلوبة غير متاحة. راجع تفويض القناة من الدليل الرسمي.";
  if (status === 401) return "انتهى التفويض أو جلسة الدخول. راجع الاعتماد الخاص وأعد التحقق من الحالة.";
  if (status === 409) return "تغيرت إعدادات القناة أثناء الطلب. حدّث الحالة قبل المتابعة.";
  if (status === 400 || status === 422) return "تحقق من مرجع الإعداد ونافذة القراءة والحقول المطلوبة لهذه القناة.";
  return loading ? "تعذر تحميل حالة القراءة الرسمية. تبقى المحاكاة مستقلة؛ حدّث الحالة للمحاولة مجددًا." : "تعذرت القراءة الرسمية أو حفظ إعدادها. حدّث الحالة؛ لم تُستخدم بيانات المحاكاة بدلًا منها.";
}

function ConnectionReadiness({ channel, readiness }) {
  const store = readiness?.store_setup?.state;
  const reference = readiness?.secret_reference;
  const permission = readiness?.orders_read_permission;
  const last = readiness?.last_successful_read;
  const scope = last?.scope;
  const validScope = scope?.resource === "orders" && scope.country === "SA" && scope.channel === channel;
  const proved = hasCurrentOrdersProof(readiness, channel);
  const storeLabel = { unverified: "لم يُثبت إعداد المتجر", incomplete: "إعداد المتجر غير مكتمل", verified: "إعداد المتجر مثبت بدليل خاص" }[store] || "حالة إعداد المتجر غير معروفة";
  const referenceLabel = reference?.state === "missing" ? "لا يوجد مرجع محفوظ"
    : reference?.state === "saved" ? reference.credentials_available === true ? "المرجع محفوظ والإعداد الخاص متاح للخادم" : "المرجع محفوظ؛ الإعداد الخاص غير متاح للخادم"
      : "حالة المرجع غير معروفة";
  const permissionLabel = proved ? "مثبت لقراءة الطلبات فقط"
    : { authorization_expired: "انتهى تفويض قراءة الطلبات", permission_missing: "صلاحية القراءة ناقصة",
        unreachable: "تعذر الوصول؛ التفويض الحالي غير مثبت" }[permission?.state] || "غير مثبت لقراءة الطلبات";
  return <section className="marketplace-readiness" aria-label={`جاهزية ${channelLabel(channel)}`}>
    <h4>جاهزية القناة</h4>
    <dl>
      <div data-testid={`readiness-store-${channel}`}><dt>إعداد المتجر</dt><dd>{storeLabel}</dd></div>
      <div data-testid={`readiness-secret-${channel}`}><dt>مرجع الإعداد</dt><dd>{referenceLabel}</dd></div>
      <div data-testid={`readiness-orders-${channel}`}><dt>تفويض قراءة الطلبات</dt><dd>{permissionLabel}{proved && <small>أُثبت في <bdi>{permission.proved_at}</bdi></small>}</dd></div>
      <div data-testid={`readiness-last-read-${channel}`}><dt>آخر قراءة ناجحة</dt><dd>{last?.observed_at && validScope
        ? <>{last.current === true ? "قراءة ضمن السياق الحالي" : "قراءة سابقة؛ لا تثبت التفويض الحالي"}<small><bdi>{last.observed_at}</bdi></small></>
        : "لا يوجد دليل قراءة ناجحة بنطاق مكتمل في بيانات الجاهزية"}</dd></div>
    </dl>
    {last && validScope && <details className="marketplace-readiness-scope" data-testid={`readiness-scope-${channel}`}>
      <summary>نطاق قراءة الطلبات المثبتة</summary>
      <p>{channelLabel(channel)} · السعودية · الطلبات فقط</p>
      <p>البائع: <bdi>{nativeText(scope.seller_id)}</bdi></p>
      <p>من: <bdi>{nativeText(scope.last_updated_after)}</bdi> إلى: <bdi>{nativeText(scope.last_updated_before, "نهاية غير محددة في المصدر")}</bdi></p>
      <p>إصدار المصدر: <bdi>{nativeText(scope.source_version)}</bdi></p>
      <p>السجلات: {count(scope.record_count)} · {scope.complete === true ? "مكتملة ضمن هذا النطاق" : scope.complete === false ? "قراءة جزئية" : "اكتمال القراءة غير مثبت"}</p>
    </details>}
    <p className="marketplace-readiness-limits" data-testid={`readiness-other-${channel}`}>المخزون: غير مثبت · الشحن: غير مثبت · التسوية: غير مثبت</p>
    <p className="marketplace-muted">وجود مرجع أو نجاح المحاكاة لا يثبت التفويض. قراءة الطلبات لا تثبت صلاحيات المخزون أو الشحن أو التسوية.</p>
  </section>;
}

function OfficialReadPreview({ channel, result, onNext, canPreview }) {
  const impact = result.impact_preview;
  return <section className="marketplace-native-preview" data-testid={`readonly-preview-result-${channel}`}>
    <h4>نتائج الصفحة الرسمية المعروضة</h4>
    <p className="marketplace-muted">قراءة محدودة بلا بيانات شخصية · التوقيت: <bdi>{nativeText(result.observed_at)}</bdi></p>
    <p className="marketplace-muted">اكتمال القراءة: {result.complete === true ? "مكتملة وفق استجابة المنصة" : result.complete === false ? "جزئية" : "غير مثبت"} · السجلات المكررة المستبعدة: {count(result.duplicate_records)}</p>
    {result.records.length === 0 && <p className="marketplace-muted">لا توجد سجلات في هذه الصفحة. لا تثبت هذه النتيجة خلو حساب البائع من الطلبات.</p>}
    {result.records.map((record, index) => <article className="marketplace-native-record" data-testid="readonly-record" key={JSON.stringify([record.external_order_id, record.package_id, index])}>
      <strong><bdi>{nativeText(record.external_order_id)}</bdi></strong>
      <p>{ORDER_STATUS[record.status] || ORDER_STATUS.unknown} · <bdi>{nativeText(record.currency)}</bdi> · {record.fulfillment === "merchant" ? "تنفيذ البائع" : record.fulfillment === "platform" ? "مستودع المنصة" : "جهة التنفيذ غير مثبتة"}</p>
      {record.package_id && <p>الحزمة: <bdi>{nativeText(record.package_id)}</bdi></p>}
      {(Array.isArray(record.lines) ? record.lines : []).map((line, lineIndex) => <p key={`${line.external_line_id}-${lineIndex}`}>
        السطر: <bdi>{nativeText(line.external_line_id)}</bdi> · SKU: <bdi>{nativeText(line.seller_sku)}</bdi> · الكمية: {count(line.quantity)}
      </p>)}
    </article>)}
    <div className="marketplace-native-impact" data-testid={`readonly-impact-${channel}`}>
      <strong>معاينة الأثر فقط · بلا أثر تشغيلي</strong>
      <p>المكونات: {impact.inventory?.known === true ? "مثبتة وفق الاستجابة" : "غير معروف"}</p>
      <p>الشحن: {impact.shipping?.known === true ? "مثبت وفق الاستجابة" : "غير معروف"}</p>
      <p>التسوية: {impact.settlement?.known === true ? "مثبتة وفق الاستجابة" : "غير معروف"}</p>
      <p className="marketplace-muted">سطور بلا احتياج مكونات مثبت: {count(impact.inventory?.unknown_lines)}. لا استيراد للطلبات ولا حجز أو شحن أو قيد محاسبي من هذه المعاينة.</p>
    </div>
    {typeof result.next_cursor === "string" && result.next_cursor && <button type="button" className="marketplace-button marketplace-button-secondary" data-testid={`readonly-next-${channel}`} disabled={!canPreview} onClick={() => onNext(result.next_cursor)}>الصفحة التالية للقراءة الرسمية</button>}
  </section>;
}

function OfficialConnectionCard({ definition, connection, canManage, globalEnabled, loading, busyKind, error, notice, preview, onAction }) {
  const config = connection.config || {};
  const initialForm = () => ({ seller_id: nativeText(config.seller_id, ""), secret_ref: nativeText(config.secret_ref, ""),
    warehouse_code: nativeText(config.warehouse_code, ""), merchant_code: nativeText(config.merchant_code, ""),
    last_updated_after: toRiyadhInput(config.last_updated_after), last_updated_before: toRiyadhInput(config.last_updated_before) });
  const [form, setForm] = useState(initialForm);
  const [formError, setFormError] = useState("");
  const editedWindow = useRef({});
  useEffect(() => { editedWindow.current = {}; setForm(initialForm()); setFormError(""); }, [connection.revision, config.seller_id, config.secret_ref, config.last_updated_after, config.last_updated_before]); // eslint-disable-line react-hooks/exhaustive-deps
  const prefix = `readonly-${definition.channel}`;
  const canPreview = qualifiedForPreview({ can_manage: canManage, live_network_enabled: globalEnabled }, connection) && !loading && !busyKind && !error;
  const canStop = canManage && !loading && !["connections", "stop"].includes(busyKind) && (connection.revision > 0 || connection.enabled === true);
  const field = (name) => ({ name, value: form[name], onChange: (event) => {
    const value = event.target.value;
    if (name === "last_updated_after" || name === "last_updated_before") editedWindow.current[name] = true;
    setForm((previous) => ({ ...previous, [name]: value }));
  } });
  const save = (event) => {
    event.preventDefault();
    if (!canManage || loading || busyKind) return;
    const seller = form.seller_id.trim();
    const ref = form.secret_ref.trim();
    const bound = (name) => {
      const original = config[name];
      // Native datetime inputs display milliseconds. An untouched server
      // bound may contain finer precision and must not be rounded on save.
      if (!editedWindow.current[name] && typeof original === "string" && /(?:Z|[+-]\d{2}:\d{2})$/.test(original) && Number.isFinite(Date.parse(original))) return original;
      return fromRiyadhInput(form[name]);
    };
    const after = bound("last_updated_after");
    const before = bound("last_updated_before");
    const windowChanged = editedWindow.current.last_updated_after || editedWindow.current.last_updated_before;
    if (!seller || !/^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(ref) || !after
      || (definition.channel !== "amazon_sa" && !before) || (before && windowChanged && Date.parse(before) <= Date.parse(after))) {
      setFormError("أكمل معرّف البائع ومرجع الإعداد المختصر ونافذة قراءة صحيحة. قيمة المفتاح لا تُدخل هنا.");
      return;
    }
    setFormError("");
    const body = { channel: definition.channel, seller_id: seller, secret_ref: ref, last_updated_after: after, last_updated_before: before };
    if (definition.channel === "noon_ksa") Object.assign(body, { warehouse_code: form.warehouse_code.trim() || null, merchant_code: form.merchant_code.trim() || null });
    onAction("connections", body);
  };
  return <article className="marketplace-native-card" data-testid={`readonly-channel-${definition.channel}`}>
    <div className="marketplace-native-card-heading"><h3>{definition.label}</h3><span className="marketplace-pill">{READONLY_STATES[connection.status] || "الحالة غير مثبتة"}</span></div>
    <p className="marketplace-muted">تأهيل الفحص لا يعني نجاح الاتصال. {!canManage ? "تفاصيل الجاهزية خاصة بالمالك." : preview ? "استجابة قراءة محدودة معروضة أدناه." : hasCurrentOrdersProof(connection.readiness, definition.channel) ? "توجد قراءة طلبات محددة النطاق؛ راجع دليلها أدناه." : "لم تُثبت قراءة رسمية بعد."}</p>
    <a className="marketplace-native-docs" href={READONLY_DOCS[definition.channel]} target="_blank" rel="noopener noreferrer">دليل تفويض التطبيق من لوحة البائع</a>
    <p className="marketplace-muted">أكمل تفويض القراءة حسب دليل {definition.label} واحفظ القيم في الإعداد الخاص بالخادم. {definition.channel === "trendyol_ksa" && "استخدم متطلبات الخليج والسعودية، لا افتراضات السوق التركي."}</p>
    {Array.isArray(connection.gaps) && connection.gaps.length > 0 && <ul className="marketplace-native-gaps">{connection.gaps.map((gap, index) => <li key={index}>{READONLY_GAPS[typeof gap === "string" ? gap : gap?.code] || "قدرة أو صلاحية تتطلب استكمال إثباتها لهذا السوق."}</li>)}</ul>}
    {canManage && <>
      <ConnectionReadiness channel={definition.channel} readiness={connection.readiness} />
      <form className="marketplace-form" data-testid={`readonly-config-${definition.channel}`} onSubmit={save}>
        <label htmlFor={`${prefix}-seller`}>معرّف البائع الرسمي</label><input id={`${prefix}-seller`} dir="ltr" maxLength={80} required autoComplete="off" {...field("seller_id")} />
        <label htmlFor={`${prefix}-ref`}>مرجع الإعداد الخاص</label><input id={`${prefix}-ref`} dir="ltr" maxLength={64} pattern="[A-Za-z0-9][A-Za-z0-9_-]{0,63}" required autoComplete="off" aria-describedby={`${prefix}-ref-help`} {...field("secret_ref")} />
        <p id={`${prefix}-ref-help`} className="marketplace-muted">مرجع إعداد خاص، وليس قيمة المفتاح. لا تُدخل رمز وصول أو كلمة مرور.</p>
        {definition.channel === "noon_ksa" && <>
          <label htmlFor={`${prefix}-warehouse`}>رمز مستودع البائع</label><input id={`${prefix}-warehouse`} dir="ltr" maxLength={80} autoComplete="off" {...field("warehouse_code")} />
          <label htmlFor={`${prefix}-merchant`}>رمز التاجر</label><input id={`${prefix}-merchant`} dir="ltr" maxLength={80} autoComplete="off" {...field("merchant_code")} />
        </>}
        <label htmlFor={`${prefix}-after`}>بداية نافذة القراءة · بتوقيت الرياض</label><input id={`${prefix}-after`} type="datetime-local" step="0.001" dir="ltr" required {...field("last_updated_after")} />
        <label htmlFor={`${prefix}-before`}>نهاية نافذة القراءة · بتوقيت الرياض{definition.channel === "amazon_sa" ? " (اختياري)" : ""}</label><input id={`${prefix}-before`} type="datetime-local" step="0.001" dir="ltr" required={definition.channel !== "amazon_sa"} {...field("last_updated_before")} />
        <p className="marketplace-muted">عند عدم تعديل التاريخ، تُحفظ حدوده الأصلية بدقتها.</p>
        <p className="marketplace-muted">يتحقق الخادم من حدود النافذة؛ نهاية نافذة أمازون يجب أن تسبق الوقت الحالي بدقيقتين على الأقل. لا تُفعَّل القراءة بحفظ المرجع.</p>
        {formError && <p className="marketplace-native-error" role="alert">{formError}</p>}
        <button className="marketplace-button marketplace-button-secondary" disabled={loading || Boolean(busyKind)}>حفظ المرجع مع إبقاء القراءة موقوفة</button>
      </form>
      <div className="marketplace-native-actions">
        <button type="button" className="marketplace-button" data-testid={`readonly-preview-${definition.channel}`} disabled={!canPreview} onClick={() => onAction("preview", { channel: definition.channel, cursor: null, limit: nativeLimit(connection) })}>معاينة قراءة محدودة ({nativeLimit(connection)})</button>
        <button type="button" className="marketplace-button marketplace-button-review" data-testid={`readonly-stop-${definition.channel}`} disabled={!canStop} onClick={() => onAction("stop", { channel: definition.channel, ...(Number.isInteger(connection.revision) && connection.revision > 0 ? { expected_revision: connection.revision } : {}) })}>إيقاف هذه القناة</button>
      </div>
      {busyKind && <p className="marketplace-muted" role="status">{busyKind === "preview" ? "جارٍ تنفيذ القراءة المحدودة…" : "جارٍ حفظ إعداد القناة…"}</p>}
      {error && <p className="marketplace-native-error" role="alert">{error}</p>}
      {notice && <p className="marketplace-muted" role="status">{notice}</p>}
      {preview && connection.enabled === true && !error && <OfficialReadPreview channel={definition.channel} result={preview} canPreview={canPreview} onNext={(cursor) => onAction("preview", { channel: definition.channel, cursor, limit: nativeLimit(connection) })} />}
    </>}
  </article>;
}

function OfficialReadWorkspace() {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [permissionDenied, setPermissionDenied] = useState(false);
  const [busy, setBusy] = useState({});
  const [actionErrors, setActionErrors] = useState({});
  const [notices, setNotices] = useState({});
  const [previews, setPreviews] = useState({});
  const mounted = useRef(true);
  const generation = useRef(0);
  const requests = useRef(new Map());
  const loads = useRef(new Set());
  const mergeChannel = useCallback((channel, update) => {
    setData((previous) => {
      if (previous?.can_manage !== true) return previous;
      const current = previous.connections.find((item) => item.channel === channel) || { channel, config: {}, revision: 0 };
      const next = typeof update === "function" ? update(current) : update;
      return { ...previous, connections: [...previous.connections.filter((item) => item.channel !== channel), next] };
    });
  }, []);
  const clearPrivate = useCallback((failure) => {
    generation.current += 1;
    for (const controller of loads.current) controller.abort();
    for (const request of requests.current.values()) request.controller.abort();
    loads.current.clear(); requests.current.clear();
    setData(null); setPreviews({}); setActionErrors({}); setNotices({}); setBusy({}); setLoading(false);
    setPermissionDenied(failure?.response?.status === 403); setError(nativeError(failure, { loading: true }));
  }, []);
  const load = useCallback(async () => {
    const current = ++generation.current;
    const controller = new AbortController(); loads.current.add(controller);
    if (mounted.current) { setLoading(true); setError(""); setPermissionDenied(false); }
    try {
      const { data: result } = await api.get(`${READONLY_ROOT}/connections`, { signal: controller.signal, timeout: 15000 });
      if (!mounted.current || current !== generation.current) return;
      if (!result || !Array.isArray(result.connections) || typeof result.can_manage !== "boolean" || typeof result.live_network_enabled !== "boolean") {
        setData(null); setPreviews({}); setError("تعذر تأكيد حالة القراءة الرسمية. لم تُستخدم بيانات المحاكاة بدلًا منها."); return;
      }
      setData(result); setPreviews({}); setActionErrors({});
    } catch (failure) {
      if (mounted.current && current === generation.current && !isAbort(failure)) {
        if (nativeCapabilityRevoked(failure, "connections")) clearPrivate(failure);
        else { setData(null); setPreviews({}); setPermissionDenied(false); setError(nativeError(failure, { loading: true })); }
      }
    } finally {
      loads.current.delete(controller);
      if (mounted.current && current === generation.current) setLoading(false);
    }
  }, [clearPrivate]);
  const refreshChannel = useCallback(async (channel, operation) => {
    const controller = new AbortController();
    const current = generation.current;
    loads.current.add(controller);
    const unavailable = () => {
      mergeChannel(channel, (connection) => ({ ...connection, status: "readiness_unavailable", enabled: false, preview_available: false, readiness: undefined }));
      setActionErrors((value) => ({ ...value, [channel]: "تعذر تحديث جاهزية هذه القناة. حدّث الحالة قبل المتابعة." }));
    };
    try {
      const { data: result } = await api.get(`${READONLY_ROOT}/connections`, { signal: controller.signal, timeout: 15000 });
      if (!mounted.current || generation.current !== current || requests.current.get(channel) !== operation) return false;
      if (!result || !Array.isArray(result.connections) || typeof result.can_manage !== "boolean" || typeof result.live_network_enabled !== "boolean") { unavailable(); return false; }
      if (result.can_manage !== true) { clearPrivate({ response: { status: 403 } }); return false; }
      const connection = result.connections.find((item) => item.channel === channel);
      if (!connection) { unavailable(); return false; }
      mergeChannel(channel, connection);
      setData((previous) => previous ? { ...previous, live_network_enabled: result.live_network_enabled } : previous);
      return true;
    } catch (failure) {
      if (mounted.current && generation.current === current && requests.current.get(channel) === operation && !isAbort(failure)) {
        if (nativeCapabilityRevoked(failure, "connections")) clearPrivate(failure);
        else unavailable();
      }
      return false;
    } finally { loads.current.delete(controller); }
  }, [clearPrivate, mergeChannel]);
  useEffect(() => {
    mounted.current = true; load();
    return () => { mounted.current = false; generation.current += 1; for (const controller of loads.current) controller.abort(); for (const request of requests.current.values()) request.controller.abort(); loads.current.clear(); requests.current.clear(); };
  }, [load]);
  const perform = async (channel, kind, body) => {
    if (data?.can_manage !== true || loading || error) return;
    const connection = data.connections.find((item) => item.channel === channel) || { channel };
    if (kind === "preview" && (!qualifiedForPreview(data, connection) || actionErrors[channel])) return;
    const previous = requests.current.get(channel);
    if (previous && !(kind === "stop" && previous.kind === "preview")) return;
    if (previous) previous.controller.abort();
    const operation = { controller: new AbortController(), kind };
    requests.current.set(channel, operation);
    setBusy((value) => ({ ...value, [channel]: kind })); setActionErrors((value) => ({ ...value, [channel]: "" })); setNotices((value) => ({ ...value, [channel]: "" }));
    setPreviews((value) => ({ ...value, [channel]: null }));
    try {
      const { data: result } = await api.post(`${READONLY_ROOT}/${kind}`, body, { signal: operation.controller.signal, timeout: 15000 });
      if (!mounted.current || requests.current.get(channel) !== operation) return;
      if (kind === "preview") {
        if (result?.channel !== channel || !Array.isArray(result.records) || result.records.length > body.limit || result.impact_preview?.operational_effect !== false) {
          setActionErrors((value) => ({ ...value, [channel]: "تعذر تأكيد حدود القراءة أو عزل أثرها. لم تُعرض سجلات بديلة." })); return;
        }
        setPreviews((value) => ({ ...value, [channel]: result }));
        mergeChannel(channel, (previousConnection) => ({ ...previousConnection,
          readiness: result.readiness && typeof result.readiness === "object" ? result.readiness : undefined,
          last_read_at: result.observed_at || previousConnection.last_read_at }));
        setNotices((value) => ({ ...value, [channel]: "استجابة قراءة محدودة فقط؛ لا استيراد أو أثر تشغيلي." }));
      } else {
        const completeConnection = result?.channel === channel && typeof result.status === "string"
          && Number.isInteger(result.revision) && result.config && typeof result.config === "object";
        if (completeConnection) mergeChannel(channel, result);
        const refreshed = completeConnection || await refreshChannel(channel, operation);
        if (refreshed && mounted.current && requests.current.get(channel) === operation) setNotices((value) => ({ ...value, [channel]: kind === "stop" ? "سُجّل إيقاف هذه القناة دون إعادة نشر أو طلب إلى المزوّد." : "حُفظ مرجع الإعداد الخاص، وبقيت القراءة موقوفة." }));
      }
    } catch (failure) {
      if (mounted.current && requests.current.get(channel) === operation && !isAbort(failure)) {
        if (nativeCapabilityRevoked(failure, kind)) clearPrivate(failure);
        else {
          setActionErrors((value) => ({ ...value, [channel]: nativeError(failure) }));
          const code = nativeErrorCode(failure);
          const state = code === "permission_missing" ? "permission_missing" : code === "authorization_expired" ? "authorization_expired"
            : failure?.response?.status >= 500 ? "unreachable" : "unproven";
          mergeChannel(channel, (connection) => ({ ...connection,
            ...(code ? { status: code } : {}), ...(code === "disabled" ? { enabled: false, preview_available: false } : {}),
            readiness: { ...connection.readiness, orders_read_permission: { state, proved_at: null },
              last_successful_read: connection.readiness?.last_successful_read ? { ...connection.readiness.last_successful_read, current: false } : null } }));
        }
      }
    } finally {
      if (requests.current.get(channel) === operation) { requests.current.delete(channel); if (mounted.current) setBusy((value) => ({ ...value, [channel]: "" })); }
    }
  };
  const canManage = data?.can_manage === true && !error;
  return <section className="marketplace-official-workspace" data-testid="official-read-workspace" aria-label="القراءة الرسمية">
    <div className="marketplace-section-heading"><h2>{data?.live_network_enabled === true ? "القراءة الرسمية — معاينة محدودة" : "القراءة الرسمية — غير مفعّلة"}</h2><button type="button" className="marketplace-button marketplace-button-secondary" onClick={load} disabled={loading || Object.values(busy).some(Boolean)}>تحديث حالة القراءة</button></div>
    <p className="marketplace-muted">إعداد مستقل لكل سوق. تسجيل البائع لا يثبت تفويض التطبيق، وحفظ المرجع لا يفعّل الاتصال. لا توجد أداة تفعيل للربط الحي في هذه المساحة.</p>
    {loading && <p className="marketplace-muted" role="status">جارٍ تحميل حالة القراءة الرسمية…</p>}
    {error && <p className="marketplace-native-error" role={permissionDenied ? "status" : "alert"}>{error}</p>}
    {data && !canManage && <p className="marketplace-native-permission" role="status">{privateReadAccessMessage}</p>}
    {data && <div className="marketplace-native-grid">{CHANNELS.filter((item) => item.channel !== "salla").map((definition) => {
      const connection = data.connections.find((item) => item.channel === definition.channel) || { channel: definition.channel, status: "readiness_unavailable", enabled: false, config: {}, revision: 0 };
      return <OfficialConnectionCard key={definition.channel} definition={definition} connection={connection} canManage={canManage} globalEnabled={data.live_network_enabled === true} loading={loading} busyKind={busy[definition.channel]} error={actionErrors[definition.channel]} notice={notices[definition.channel]} preview={previews[definition.channel]} onAction={(kind, body) => perform(definition.channel, kind, body)} />;
    })}</div>}
  </section>;
}

export default function MarketplaceHub() {
  const [overview, setOverview] = useState(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [outcomes, setOutcomes] = useState([]);
  const [selectedChannel, setSelectedChannel] = useState("amazon_sa");
  const [sellerId, setSellerId] = useState("");
  const [accountForm, setAccountForm] = useState({ seller_id: "synthetic-seller-a", display_name: "بائع تجريبي" });
  const [mappingForm, setMappingForm] = useState({ seller_sku: "", variant_id: "", listing_id: "", mezan_product_id: "", mezan_variant_id: "", component_sku: "", component_units: "1" });
  const controllers = useRef(new Set());
  const generation = useRef(0);
  const mounted = useRef(true);
  const mutationActive = useRef(false);

  const loadOverview = useCallback(async () => {
    const current = ++generation.current;
    const controller = new AbortController();
    controllers.current.add(controller);
    if (mounted.current) { setLoading(true); setError(""); }
    try {
      const { data } = await api.get("/marketplace-hub/overview", { signal: controller.signal, timeout: 15000 });
      if (!mounted.current || current !== generation.current) return false;
      if (!data || !Array.isArray(data.channels) || !Array.isArray(data.orders) || !Array.isArray(data.accounts)) {
        setError("تعذر تأكيد بيانات قنوات البيع. حدّث العرض للمحاولة مجددًا.");
        return false;
      }
      setOverview(data);
      if (data.mode !== "synthetic_staging" || data.live_enabled !== false) {
        setError("تعذر تأكيد وضع المحاكاة المعزول. أُوقفت أدوات التجربة حتى مراجعة الإعدادات.");
      }
      return true;
    } catch (requestFailure) {
      if (mounted.current && current === generation.current && !isAbort(requestFailure)) {
        setError(requestError(requestFailure, "تعذر تحميل قنوات البيع. حدّث العرض للمحاولة مجددًا."));
      }
      return false;
    } finally {
      controllers.current.delete(controller);
      if (mounted.current && current === generation.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    mounted.current = true;
    loadOverview();
    return () => { mounted.current = false; generation.current += 1; for (const controller of controllers.current) controller.abort(); controllers.current.clear(); };
  }, [loadOverview]);

  const accounts = (overview?.accounts || []).filter((account) => account.channel === selectedChannel);
  const activeSellerId = accounts.some((account) => account.seller_id === sellerId) ? sellerId : accounts[0]?.seller_id || "";
  const ready = overview?.mode === "synthetic_staging" && overview?.live_enabled === false && !error && !loading;
  const writable = ready && overview?.can_manage === true;
  const canRun = writable && !busy && selectedChannel !== "salla" && Boolean(activeSellerId);
  const orders = (overview?.orders || []).filter((order) => order.channel === selectedChannel);
  const mappings = (overview?.mappings || []).filter((mapping) => mapping.channel === selectedChannel && mapping.seller_id === activeSellerId);
  const ordersTruncated = overview?.orders_truncated === true || overview?.truncated === true;
  const hasConflicts = (overview?.orders || []).some((order) => requiresReview(order) || order.legacy_receipts_pending > 0);

  const mutate = async (path, body, successMessage) => {
    if (mutationActive.current || !writable || selectedChannel === "salla") return;
    mutationActive.current = true;
    const controller = new AbortController();
    controllers.current.add(controller);
    setBusy(true); setError(""); setNotice(""); setOutcomes([]);
    try {
      const { data } = await api.post(`/marketplace-hub/${path}`, body, { signal: controller.signal, timeout: 15000 });
      if (!mounted.current) return;
      if (Array.isArray(data?.outcomes)) setOutcomes(data.outcomes);
      const refreshed = await loadOverview();
      if (mounted.current) setNotice(refreshed ? successMessage : "حُفظ التغيير التجريبي. تعذر تحديث العرض؛ حدّثه قبل متابعة التجربة.");
    } catch (requestFailure) {
      if (mounted.current && !isAbort(requestFailure)) setError(requestError(requestFailure, "تعذر إكمال التجربة. حدّث العرض وتحقق من الحساب ثم أعد المحاولة."));
    } finally {
      controllers.current.delete(controller); mutationActive.current = false;
      if (mounted.current) setBusy(false);
    }
  };
  const createAccount = (event) => {
    event.preventDefault();
    const clean = { seller_id: accountForm.seller_id.trim(), display_name: accountForm.display_name.trim() };
    if (!clean.seller_id || !clean.display_name) { setNotice("أكمل معرّف البائع واسم الحساب التجريبي."); return; }
    mutate("accounts", { channel: selectedChannel, ...clean }, "تم حفظ حساب تجريبي غير متصل. لا يعني ذلك اعتماد حساب البائع لدى المنصة.");
  };
  const saveMapping = (event) => {
    event.preventDefault();
    if (!activeSellerId || !mappingForm.seller_sku.trim() || !mappingForm.mezan_product_id.trim()) { setNotice("اختر حسابًا وأكمل SKU البائع ومعرّف منتج ميزان التجريبي."); return; }
    const componentSku = mappingForm.component_sku.trim();
    const units = Number(mappingForm.component_units);
    if (componentSku && (!Number.isInteger(units) || units <= 0)) { setNotice("كمية المكوّن يجب أن تكون عددًا صحيحًا موجبًا."); return; }
    mutate("mappings", {
      channel: selectedChannel, seller_id: activeSellerId, seller_sku: mappingForm.seller_sku.trim(),
      variant_id: mappingForm.variant_id.trim() || null, listing_id: mappingForm.listing_id.trim() || null,
      mezan_product_id: mappingForm.mezan_product_id.trim(), mezan_variant_id: mappingForm.mezan_variant_id.trim() || null,
      components: componentSku ? [{ component_sku: componentSku, units }] : [],
    }, "حُفظت المطابقة التجريبية. لم يتغير مخزون أو حجز فعلي.");
  };
  const mapInput = (key) => ({ value: mappingForm[key], onChange: (event) => setMappingForm((previous) => ({ ...previous, [key]: event.target.value })) });

  return <main className="marketplace-hub" dir="rtl" aria-busy={loading || busy}>
    <header className="marketplace-header">
      <div><p className="marketplace-eyebrow">ميزان · قنوات البيع</p><h1>قنوات البيع</h1><p>مساحة مستقلة لتجربة ربط القنوات ومطابقة المنتجات والطلبات.</p></div>
      <button type="button" className="marketplace-button marketplace-button-secondary" onClick={loadOverview} disabled={loading || busy}>{loading ? "جارٍ التحميل…" : "تحديث العرض"}</button>
    </header>
    <OfficialReadWorkspace />
    <h2 className="marketplace-synthetic-heading">المحاكاة المعزولة — بيانات اصطناعية</h2>
    <div className="marketplace-sandbox-notice">
      <strong>بيانات اصطناعية · الربط الحي معطّل</strong>
      <p>المحاكاة لا تعني نجاح الاتصال. هذه التجربة لا تُنشئ طلبًا تشغيليًا أو حجزًا أو قيدًا محاسبيًا، ولا ترسل تغييرًا إلى سلة أو منصات البيع.</p>
    </div>
    {overview?.can_manage === false && <p className="marketplace-readonly" role="status">صلاحيتك للعرض فقط. إضافة الحسابات والمطابقات وتشغيل المحاكاة تتطلب صلاحية الإدارة.</p>}
    {error && <div className="marketplace-error" role="alert">{error}{overview && <p>تظهر آخر بيانات محمّلة؛ لا تمثل هذه البيانات فحص اتصال حديثًا.</p>}</div>}
    {notice && <div className={hasConflicts ? "marketplace-review-notice" : "marketplace-success"} role="status">{notice}
      {outcomes.length > 0 && <ul>{outcomes.map((item, index) => <li key={index}>{OUTCOME_LABELS[typeof item === "string" ? item : item.outcome || item.status] || "نتيجة تجربة محفوظة"}</li>)}</ul>}
    </div>}
    <section className="marketplace-channels" aria-label="حالة قنوات البيع">
      {CHANNELS.map((definition) => {
        const channel = overview?.channels.find((item) => item.channel === definition.channel);
        return <article className={`marketplace-channel ${selectedChannel === definition.channel ? "marketplace-channel-selected" : ""}`} data-testid={`channel-${definition.channel}`} key={definition.channel}>
          <div className="marketplace-channel-heading"><span className={`marketplace-logo marketplace-logo-${definition.channel}`} aria-hidden="true">{definition.initial}</span><div><h2>{definition.label}</h2><p>{definition.caption}</p></div></div>
          <p className="marketplace-connection"><span aria-hidden="true" />{definition.channel === "salla" ? "غير مفحوص" : "غير متصل"} <span className="marketplace-muted">· {definition.channel === "salla" ? "حالتها الفعلية غير مفحوصة هنا" : "بانتظار الترخيص والتحقق الفعلي"}</span></p>
          <dl className="marketplace-channel-counts">
            <div><dt>المنتجات الفعلية</dt><dd data-testid="live-products">{count(channel?.products_count)}</dd></div>
            <div><dt>الطلبات الفعلية</dt><dd data-testid="live-orders">{count(channel?.orders_count)}</dd></div>
            <div><dt>الطلبات التجريبية</dt><dd data-testid="staged-orders">{count(channel?.staged_orders_count)}</dd></div>
          </dl>
          {definition.channel !== "salla" && <button type="button" className="marketplace-channel-select" data-testid={`select-${definition.channel}`} aria-pressed={selectedChannel === definition.channel} onClick={() => { setSelectedChannel(definition.channel); setSellerId(""); setNotice(""); setOutcomes([]); }} disabled={busy}>
            {selectedChannel === definition.channel ? "القناة المختارة" : "اختيار القناة"}
          </button>}
        </article>;
      })}
    </section>
    <MarketplaceProposalLab writable={writable} />
    <MarketplaceFulfillmentPreview />
    <MarketplaceCatalogPreview />
    <div className="marketplace-workspace">
      <aside className="marketplace-settings">
        <section className="marketplace-panel"><h2>حسابات {channelLabel(selectedChannel)}</h2><p className="marketplace-muted">سجّل هوية تجريبية فقط. لا تدخل مفاتيح أو بيانات حساب فعلي.</p>
          {overview?.accounts_truncated && <p className="marketplace-list-warning" role="status" data-testid="accounts-truncated">قائمة الحسابات محدودة بالجزء المحمّل. قد توجد حسابات أخرى غير ظاهرة؛ لا تعني القائمة اكتمال حسابات القناة.</p>}
          <label htmlFor="marketplace-active-account">الحساب التجريبي</label>
          <select id="marketplace-active-account" value={activeSellerId} onChange={(event) => setSellerId(event.target.value)} disabled={busy || loading}>
            {!accounts.length && <option value="">{overview?.accounts_truncated ? "لا يظهر حساب لهذه القناة في الجزء المحمّل" : "لا يوجد حساب تجريبي لهذه القناة"}</option>}
            {accounts.map((account) => <option key={account.seller_id} value={account.seller_id}>{account.display_name} ({account.seller_id})</option>)}
          </select>
          {activeSellerId && <p className="marketplace-muted">غير متصل · هوية اصطناعية محفوظة</p>}
          <form onSubmit={createAccount} data-testid="account-form" className="marketplace-form">
            <h3>إضافة حساب تجريبي</h3>
            <label htmlFor="marketplace-seller-id">معرّف البائع التجريبي</label><input id="marketplace-seller-id" dir="ltr" autoComplete="off" maxLength={80} required value={accountForm.seller_id} onChange={(event) => setAccountForm((previous) => ({ ...previous, seller_id: event.target.value }))} />
            <label htmlFor="marketplace-display-name">اسم الحساب</label><input id="marketplace-display-name" autoComplete="off" maxLength={80} required value={accountForm.display_name} onChange={(event) => setAccountForm((previous) => ({ ...previous, display_name: event.target.value }))} />
            <button className="marketplace-button" disabled={!writable || busy}>حفظ الحساب التجريبي</button>
          </form>
        </section>
        <section className="marketplace-panel"><h2>مطابقة المنتجات التجريبية</h2><p className="marketplace-muted">تخصّص المطابقة للقناة والبائع والخيار. مكوّن الطقم للعرض دون حجز مخزون.</p>
          {overview?.mappings_truncated && <p className="marketplace-list-warning" role="status" data-testid="mappings-truncated">قائمة المطابقات محدودة بالجزء المحمّل. قد توجد مطابقات إضافية غير ظاهرة؛ لا يمثل المعروض إجمالي المطابقات.</p>}
          <form onSubmit={saveMapping} data-testid="mapping-form" className="marketplace-form">
            <label htmlFor="marketplace-map-sku">SKU البائع</label><input id="marketplace-map-sku" dir="ltr" maxLength={160} required {...mapInput("seller_sku")} />
            <label htmlFor="marketplace-map-variant">معرّف خيار القناة (اختياري)</label><input id="marketplace-map-variant" dir="ltr" maxLength={160} {...mapInput("variant_id")} />
            <label htmlFor="marketplace-map-listing">معرّف قائمة القناة (اختياري)</label><input id="marketplace-map-listing" dir="ltr" maxLength={160} {...mapInput("listing_id")} />
            <label htmlFor="marketplace-map-product">معرّف منتج ميزان التجريبي</label><input id="marketplace-map-product" dir="ltr" maxLength={160} required {...mapInput("mezan_product_id")} />
            <label htmlFor="marketplace-map-mezan-variant">خيار ميزان التجريبي (اختياري)</label><input id="marketplace-map-mezan-variant" dir="ltr" maxLength={160} {...mapInput("mezan_variant_id")} />
            <label htmlFor="marketplace-map-component">SKU مكوّن الطقم المشترك (اختياري)</label><input id="marketplace-map-component" dir="ltr" maxLength={160} {...mapInput("component_sku")} />
            <label htmlFor="marketplace-map-component-units">وحدات المكوّن في المنتج</label><input id="marketplace-map-component-units" dir="ltr" type="number" min="1" max="10000" step="1" {...mapInput("component_units")} />
            <button className="marketplace-button marketplace-button-secondary" disabled={!canRun}>حفظ المطابقة التجريبية</button>
          </form>
          {mappings.length > 0 && <ul className="marketplace-saved-mappings" aria-label="المطابقات المحفوظة">{mappings.map((mapping, index) => <li key={`${mapping.seller_sku}-${mapping.variant_id}-${index}`}><bdi>{mapping.seller_sku}</bdi> ← <bdi>{mapping.mezan_product_id}</bdi>{mapping.variant_id && <> · <bdi>{mapping.variant_id}</bdi></>}</li>)}</ul>}
        </section>
      </aside>
      <div className="marketplace-orders">
        <section className="marketplace-panel"><h2>مختبر الطلبات</h2><p className="marketplace-muted">شغّل حالات اصطناعية للحساب المختار. تكرار السيناريو يعيد الأحداث نفسها لاختبار منع التكرار.</p>
          <div className="marketplace-scenarios">{SCENARIOS.map(([scenario, label]) => <button type="button" className="marketplace-button marketplace-button-secondary" key={scenario} data-testid={`demo-${scenario}`} disabled={!canRun} onClick={() => mutate("demo", { channel: selectedChannel, seller_id: activeSellerId, scenario }, "اكتملت المحاكاة. راجع الطلبات التجريبية ونتائج الأحداث أدناه.")}>{label}</button>)}</div>
          {busy && <p role="status">جارٍ حفظ التجربة وتحديث العرض…</p>}
        </section>
        {overview?.component_preview?.synthetic === true && overview?.component_preview?.stock_effect === false && <section className="marketplace-panel" data-testid="component-preview">
          <h2>احتياج المكونات التجريبي</h2>
          <p className="marketplace-muted">{ordersTruncated ? "تجميع للجزء المحمّل من الطلبات التجريبية عبر القنوات." : "تجميع للطلبات التجريبية المحمّلة عبر القنوات."} هذه الكميات لا تمثل رصيدًا متاحًا ولا تخصم أو تحجز مخزونًا.</p>
          <ul className="marketplace-component-requirements">{(overview.component_preview.requirements || []).map((part) => <li key={part.component_sku}><bdi>{part.component_sku}</bdi><span>وحدات مطلوبة: {count(part.required_units)}</span></li>)}</ul>
          <p className="marketplace-muted">سطور غير محسوبة: {count(overview.component_preview.unknown_lines)}</p>
          <p className="marketplace-muted"><span data-testid="excluded-platform-lines">سطور مستودعات المنصات المستبعدة: {count(overview.component_preview.excluded_platform_lines)}</span> · <span data-testid="unproven-fulfillment-lines">سطور جهة تنفيذ غير مثبتة: {count(overview.component_preview.unproven_fulfillment_lines)}</span></p>
          <p className="marketplace-muted" data-testid="excluded-conflicted-orders">الطلبات المعزولة بسبب تعارض والمستبعدة من الاحتياج: {count(overview.component_preview.excluded_conflicted_orders)}</p>
        </section>}
        <section className="marketplace-staged" aria-label="الطلبات التجريبية">
          <div className="marketplace-section-heading"><h2>الطلبات التجريبية</h2><span className="marketplace-pill">{overview && !error ? orders.length : "غير معروف"}</span></div>
          {ordersTruncated && <p className="marketplace-list-warning" role="status" data-testid="overview-truncated">قائمة الطلبات محدودة بأول 200 طلب تجريبي. الطلبات المعروضة ومعاينة المكونات تخص الجزء المحمّل؛ ليست إجمالي الحساب. اقتطاع الحسابات والمطابقات موضح في قائمتيهما بشكل مستقل.</p>}
          {loading && !overview && <p className="marketplace-empty" role="status">جارٍ تحميل بيانات التجربة…</p>}
          {!loading && overview && !error && orders.length === 0 && <div className="marketplace-empty"><strong>{ordersTruncated ? "لا تظهر طلبات لهذه القناة في الجزء المحمّل" : "لا توجد طلبات تجريبية لهذه القناة"}</strong><p>{ordersTruncated ? "قد توجد طلبات أخرى خارج حد العرض؛ لا تعني هذه النتيجة خلو القناة." : "أضف حسابًا تجريبيًا ثم شغّل «طلب وخيار» لعرض الطلب وسطره ومطابقته."}</p></div>}
          {orders.map((order) => <OrderCard key={JSON.stringify([order.channel, order.seller_id, order.external_order_id])} order={order} canManage={writable && !busy} onResolve={(body) => mutate("reviews/resolve", body, "سُجّل قرار المراجعة مع الإبقاء على الحالة المثبتة ورفض التحديث المتعارض.")} />)}
        </section>
      </div>
    </div>
  </main>;
}
