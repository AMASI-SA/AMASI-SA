import { useCallback, useEffect, useRef, useState } from "react";
import api from "../lib/api";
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
  ["shared_component", "طقم بمكوّن مشترك"],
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
};
const count = (value) => Number.isInteger(value) && value >= 0 ? String(value) : "غير معروف";
const channelLabel = (channel) => CHANNELS.find((item) => item.channel === channel)?.label || "قناة غير معروفة";
const isAbort = (error) => error?.code === "ERR_CANCELED" || error?.name === "AbortError" || error?.name === "CanceledError";
function requestError(error, fallback) {
  // Provider diagnostics can contain access tokens. Display only local messages.
  if (error?.response?.status === 403) return "لا تملك صلاحية هذه التجربة. اطلب إتاحة قنوات البيع من المسؤول.";
  if (error?.response?.status === 401) return "انتهت جلسة الدخول. أعد تسجيل الدخول لعرض قنوات البيع.";
  if (error?.response?.status === 503) return "بيئة قنوات البيع التجريبية غير متاحة حاليًا. حاول لاحقًا.";
  if (error?.response?.status === 409) return "تعذر حفظ التغيير لتعارض البيانات. حدّث العرض وتحقق من هوية الحساب والمطابقة.";
  if (error?.response?.status === 422 || error?.response?.status === 400) return "تحقق من الحقول التجريبية المطلوبة وهوية الحساب والخيار، ثم أعد المحاولة.";
  return fallback;
}

function OrderCard({ order }) {
  return <article className="marketplace-order" data-testid="staged-order">
    <div className="marketplace-order-heading">
      <div><h3><bdi>{order.external_order_id}</bdi></h3><p>{channelLabel(order.channel)} · <bdi>{order.seller_id}</bdi></p></div>
      <span className={`marketplace-pill ${order.status === "cancelled" ? "marketplace-pill-alert" : ""}`}>
        {ORDER_STATUS[order.status] || ORDER_STATUS.unknown}
      </span>
    </div>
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
    <div className="marketplace-sandbox-notice">
      <strong>بيانات اصطناعية · الربط الحي معطّل</strong>
      <p>المحاكاة لا تعني نجاح الاتصال. هذه التجربة لا تُنشئ طلبًا تشغيليًا أو حجزًا أو قيدًا محاسبيًا، ولا ترسل تغييرًا إلى سلة أو منصات البيع.</p>
    </div>
    {overview?.can_manage === false && <p className="marketplace-readonly" role="status">صلاحيتك للعرض فقط. إضافة الحسابات والمطابقات وتشغيل المحاكاة تتطلب صلاحية الإدارة.</p>}
    {error && <div className="marketplace-error" role="alert">{error}{overview && <p>تظهر آخر بيانات محمّلة؛ لا تمثل هذه البيانات فحص اتصال حديثًا.</p>}</div>}
    {notice && <div className="marketplace-success" role="status">{notice}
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
    <div className="marketplace-workspace">
      <aside className="marketplace-settings">
        <section className="marketplace-panel"><h2>حسابات {channelLabel(selectedChannel)}</h2><p className="marketplace-muted">سجّل هوية تجريبية فقط. لا تدخل مفاتيح أو بيانات حساب فعلي.</p>
          <label htmlFor="marketplace-active-account">الحساب التجريبي</label>
          <select id="marketplace-active-account" value={activeSellerId} onChange={(event) => setSellerId(event.target.value)} disabled={busy || loading}>
            {!accounts.length && <option value="">لا يوجد حساب تجريبي لهذه القناة</option>}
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
          <p className="marketplace-muted">{overview.truncated ? "تجميع للجزء المحمّل من الطلبات التجريبية عبر القنوات." : "تجميع للطلبات التجريبية المحمّلة عبر القنوات."} هذه الكميات لا تمثل رصيدًا متاحًا ولا تخصم أو تحجز مخزونًا.</p>
          <ul className="marketplace-component-requirements">{(overview.component_preview.requirements || []).map((part) => <li key={part.component_sku}><bdi>{part.component_sku}</bdi><span>وحدات مطلوبة: {count(part.required_units)}</span></li>)}</ul>
          <p className="marketplace-muted">سطور غير محسوبة: {count(overview.component_preview.unknown_lines)}</p>
          <p className="marketplace-muted"><span data-testid="excluded-platform-lines">سطور مستودعات المنصات المستبعدة: {count(overview.component_preview.excluded_platform_lines)}</span> · <span data-testid="unproven-fulfillment-lines">سطور جهة تنفيذ غير مثبتة: {count(overview.component_preview.unproven_fulfillment_lines)}</span></p>
        </section>}
        <section className="marketplace-staged" aria-label="الطلبات التجريبية">
          <div className="marketplace-section-heading"><h2>الطلبات التجريبية</h2><span className="marketplace-pill">{overview && !error ? orders.length : "غير معروف"}</span></div>
          {overview?.truncated && <p className="marketplace-readonly" role="status" data-testid="overview-truncated">العرض محدود بأول 200 طلب تجريبي. الأعداد المعروضة ومعاينة المكونات تخص الجزء المحمّل؛ ليست إجمالي الحساب.</p>}
          {loading && !overview && <p className="marketplace-empty" role="status">جارٍ تحميل بيانات التجربة…</p>}
          {!loading && overview && !error && orders.length === 0 && <div className="marketplace-empty"><strong>لا توجد طلبات تجريبية لهذه القناة</strong><p>أضف حسابًا تجريبيًا ثم شغّل «طلب وخيار» لعرض الطلب وسطره ومطابقته.</p></div>}
          {orders.map((order) => <OrderCard key={JSON.stringify([order.channel, order.seller_id, order.external_order_id])} order={order} />)}
        </section>
      </div>
    </div>
  </main>;
}
