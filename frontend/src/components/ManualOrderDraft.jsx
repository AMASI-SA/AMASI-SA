import { useEffect, useId, useRef, useState } from "react";
import api from "../lib/api";
import ManualSalesHandoff, { bindManualSalesHandoff, ManualSalesHandoffRecovery, readySalesHandoff, manualSalesHandoffError } from "./ManualSalesHandoff";

const BASE = "/orders-v2/assisted-salla/manual-draft";
const STEPS = ["بيانات العميل", "عنوان التوصيل", "الشحن والدفع", "المنتجات والخيارات", "مراجعة الطلب"];
const LOCATION_CONFIG = { timeout: 65000 };
const CONTROL = "w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm";
const BUTTON = "rounded-xl bg-teal-700 px-4 py-2.5 text-sm font-bold text-white hover:bg-teal-800 disabled:cursor-not-allowed disabled:opacity-40";
const SECONDARY = "rounded-xl border border-slate-300 bg-white px-4 py-2.5 text-sm font-bold disabled:opacity-40";
const PAYMENT = { mada: "مدى", credit_card: "بطاقة ائتمانية", bank: "تحويل بنكي" };
const RECEIPT_MIMES = ["image/jpeg", "image/png", "image/webp", "application/pdf"];
export function validManualReceipt(file, amount, currency) {
    return Boolean(file && RECEIPT_MIMES.includes(file.type) && file.size > 0 &&
        file.size <= 4 * 1024 * 1024 && /^[0-9]{1,8}(?:\.[0-9]{1,2})?$/.test(amount) &&
        Number(amount) > 0 && (currency === "" || /^[A-Z]{3}$/.test(currency)));
}
const ERROR = {
    manual_cart_unverified: "تعذر اعتماد اختيارات السلة. راجع المقاسات والألوان والاسم والكمية والمخزون.",
    invalid_manual_cart: "أكمل بيانات المنتجات والخيارات بطريقة صحيحة.",
    manual_source_unavailable: "تعذر الحصول على بيانات موثوقة من سلة. أعد الفحص قبل متابعة الاعتماد.",
    manual_source_timeout: "لم يكتمل فحص المصدر في المهلة المحددة.",
    invalid_manual_destination: "راجع الدولة والمدينة والرمز البريدي.",
    owner_only: "هذه المرحلة متاحة للمالك فقط.",
    manual_order_pilot_disabled: "إنشاء الطلب اليدوي غير مفعّل للمالك.",
    manual_order_scope_unavailable: "لم يثبت تفويض سلة اللازم للإنشاء.",
    invalid_or_incomplete_manual_order: "راجع بيانات العميل والعنوان وخيارات الطلب.",
    discount_lookup_unavailable_or_code_invalid: "لم يتمكن ميزان من التحقق من الكود في سلة. تحقق من كتابته وصلاحية قراءة الكوبونات.",
    discount_eligibility_unverified: "تعذر إثبات أهلية هذا الطلب للكوبون. راجع شروطه قبل متابعة الطلب.",
    manual_prepare_unverified: "لم يعتمد الخادم جميع اختيارات الطلب. لم يُرسل طلب إلى سلة.",
    manual_prepare_timeout: "لم يكتمل تجهيز المسودة. لم يُرسل طلب إلى سلة.",
    manual_prepare_unavailable: "تعذر تجهيز المسودة. لم يُرسل طلب إلى سلة.",
};

const EMPTY_ADDRESS_DETAILS = {
    address_line: "", street_number: "", block: "", postal_code: "",
    short_address: "", building_number: "", additional_number: "", geo_lat: "", geo_lng: "",
};

export function manualAddressMissingFields(address, countryCode) {
    // Local completeness only, not a verified address or order authorization.
    const has = (key, min = 1) => typeof address[key] === "string" && address[key].trim().length >= min;
    const missing = [];
    if (!has("address_line", 3)) missing.push("الشارع");
    if (!has("street_number")) missing.push("رقم الشارع");
    if (countryCode === "SA") {
        for (const [key, label] of [
            ["short_address", "العنوان الوطني المختصر"], ["building_number", "رقم المبنى"],
            ["additional_number", "الرقم الإضافي"], ["postal_code", "الرمز البريدي"],
        ]) {
            if (!has(key)) missing.push(label);
        }
        const decimal = value => typeof value === "string" &&
            /^-?\d+(?:\.\d+)?$/.test(value.trim());
        const lat = Number(address.geo_lat), lng = Number(address.geo_lng);
        if (!decimal(address.geo_lat) || !decimal(address.geo_lng) ||
            !Number.isFinite(lat) || !Number.isFinite(lng) ||
            Math.abs(lat) > 90 || Math.abs(lng) > 180 || (lat === 0 && lng === 0)) {
            missing.push("إحداثيات العنوان الحقيقي");
        }
    }
    return missing;
}

export function visibleOption(option, selected) {
    const visibility = option.visibility || "always";
    if (visibility === "always") return true;
    if (visibility !== "on_condition") return false;
    const values = selected[option.visibility_condition_option];
    if (!Array.isArray(values) || !values.length) return false;
    const equal = values.includes(String(option.visibility_condition_value));
    return option.visibility_condition_type === "=" ? equal :
        option.visibility_condition_type === "!=" ? !equal : false;
}

export function manualCartPayload(lines) {
    return {
        products: lines.map(line => ({
            identifier_type: "id", identifier: line.product.product_id,
            quantity: Number(line.quantity),
            options: (line.product.options || []).filter(option => visibleOption(option, line.selected))
                .map(option => ({ id: option.option_id, value: (line.selected[option.option_id] || []).map(String).map(v => v.trim()).filter(Boolean) }))
                .filter(option => option.value.length),
        })),
    };
}

const MANUAL_INTENT = /^manual-[0-9a-f]{32}$/;

export function manualRecoveryKey(ownerId) {
    return typeof ownerId === "string" && ownerId.trim() ?
        "mezan.manual-order-recovery.v1." + ownerId : null;
}

function recoverySnapshot(key) {
    if (!key) return { id: null, available: false };
    try {
        const id = localStorage.getItem(key);
        if (id !== null && !MANUAL_INTENT.test(id)) return { id: null, available: false };
        return { id, available: true };
    } catch {
        return { id: null, available: false };
    }
}

export function newManualIntent(source = globalThis.crypto) {
    // Require browser CSPRNG. Never substitute Math.random, a timestamp,
    // or a reused ID when secure randomness is unavailable.
    if (!source || typeof source.getRandomValues !== "function") {
        throw new Error("secure_manual_intent_unavailable");
    }
    const bytes = new Uint8Array(16);
    source.getRandomValues(bytes);
    return "manual-" + Array.from(bytes, n => n.toString(16).padStart(2, "0")).join("");
}

export function manualOrderPayload({ customer, address, destination, carrier, payment, lines, discountCode = "" }) {
    const nullable = value => value.trim() || null;
    return {
        customer: { name: customer.name.trim(), mobile: customer.mobile.trim(), email: customer.email.trim() },
        receiver: { name: (customer.receiverName.trim() || customer.name.trim()),
            phone: (customer.receiverMobile.trim() || customer.mobile.trim()),
            country_code: destination.receiver_country_code },
        courier_id: carrier.shipping_company_id,
        ship_to: {
            country: destination.country_id, city: destination.city_id, district: destination.district_id,
            block: nullable(address.block), street_number: address.street_number.trim(),
            address_line: address.address_line.trim(), postal_code: nullable(address.postal_code),
            short_address: nullable(address.short_address), building_number: nullable(address.building_number),
            additional_number: nullable(address.additional_number),
            ...(destination.receiver_country_code === "SA" ? {
                geo_coordinates: { lat: Number(address.geo_lat), lng: Number(address.geo_lng) },
            } : {}),
        },
        accepted_methods: [payment],
        ...(discountCode ? { discount_code: discountCode } : {}),
        ...manualCartPayload(lines),
    };
}

function verifiedManualQuote(data, intentId, payment, discountCode) {
    return data?.state === "ready_for_owner_confirmation" && data.intent_id === intentId &&
        (discountCode ? data.discount_code === discountCode && data.discount_state === "bound_pending_provider_verification"
            : data.discount_code == null) &&
        typeof data.quote_ref === "string" && /^quote\.[0-9a-f]{32}$/.test(data.quote_ref) &&
        typeof data.quote_digest === "string" && /^[0-9a-f]{64}$/.test(data.quote_digest) &&
        Number.isSafeInteger(data.quote_version) && data.quote_version > 0 &&
        (payment === "bank" ? data.pricing_mode === "salla_bank_review" && data.bank_review_required === true :
            data.pricing_mode === "salla_post_create") &&
        data.checkout_url === null && data.verified_total_sar === null;
}

function knownCreated(record) {
    return ["created", "created_amount_unverified", "ready", "created_bank_review_pending",
        "created_bank_review_unqueued", "created_bank_review_status_unverified"].includes(record?.state) &&
        Number.isSafeInteger(record.salla_order_id) && record.salla_order_id > 0;
}

function verifiedCheckout(data, record) {
    if (data?.state !== "ready" || data.amount_verified !== true ||
        data.salla_order_id !== record?.salla_order_id ||
        (record?.reference_id != null && data.reference_id !== record.reference_id) ||
        !Number.isSafeInteger(data.reference_id) || data.reference_id < 1 ||
        typeof data.total_sar !== "string" || !/^\d+\.\d{2}$/.test(data.total_sar) ||
        !(Number(data.total_sar) > 0) || typeof data.checkout_url !== "string") return false;
    try {
        const url = new URL(data.checkout_url);
        return url.protocol === "https:" && !url.username && !url.password;
    } catch {
        return false;
    }
}

function Field({ label, value, onChange, type = "text", maxLength = 120, ...rest }) {
    return <label className="block space-y-1"><span className="text-sm font-bold text-slate-700">{label}</span>
        <input className={CONTROL} type={type} maxLength={maxLength} autoComplete="off"
            value={value} onChange={event => onChange(event.target.value)} {...rest} />
    </label>;
}

function Choice({ option, values, onChange }) {
    const type = option.type;
    const name = option.name || "خيار المنتج";
    const label = name + (option.required ? " *" : "");
    const limit = Number(option.characters_limit);
    const max = Number.isInteger(limit) && limit > 0 && limit <= 500 ? limit : 120;
    if (type === "text" || type === "textarea") {
        return <Field label={label} value={values[0] || ""} onChange={v => onChange(v ? [v] : [])} maxLength={max} />;
    }
    if (type === "checkbox") {
        return <fieldset className="space-y-2"><legend className="text-sm font-bold">{label}</legend>
            {(option.values || []).map(value => {
                const id = String(value.value_id);
                return <label key={id} className="flex gap-2 text-sm"><input type="checkbox" disabled={value.out_of_stock}
                    checked={values.includes(id)} onChange={event => onChange(event.target.checked ? [...values, id] : values.filter(v => v !== id))} />
                    {value.name} · {value.price_delta_sar} ر.س {value.out_of_stock && "(غير متاح)"}</label>;
            })}
        </fieldset>;
    }
    if (!["select", "radio", "image", "button"].includes(type)) return <p className="text-sm text-amber-800">{label}: نوع الخيار يحتاج مراجعة.</p>;
    return <label className="block space-y-1"><span className="text-sm font-bold">{label}</span>
        <select className={CONTROL} value={values[0] || ""} onChange={e => onChange(e.target.value ? [e.target.value] : [])}>
            <option value="">اختر</option>
            {(option.values || []).map(value => <option key={value.value_id} value={String(value.value_id)} disabled={value.out_of_stock}>
                {value.name} · +{value.price_delta_sar} ر.س {value.out_of_stock ? "(غير متاح)" : ""}
            </option>)}
        </select>
    </label>;
}

function chosenLabel(line, option) {
    const selected = line.selected[option.option_id] || [];
    if (option.type === "text" || option.type === "textarea") return selected.join("، ");
    return selected.map(id => (option.values || []).find(v => String(v.value_id) === id)?.name || "غير متحقق").join("، ");
}

function LocationCombobox({ label, placeholder, items, selected, disabled, required, onSelect }) {
    const [filter, setFilter] = useState("");
    const [open, setOpen] = useState(false);
    const [index, setIndex] = useState(-1);
    const listId = useId();
    const query = filter.trim().normalize("NFKC").toLowerCase();
    const matches = (items || []).filter(item =>
        !query || item.name.normalize("NFKC").toLowerCase().includes(query)).slice(0, 100);
    const expanded = open && !disabled;
    const active = expanded ? matches[index] : null;
    const activeId = active ? listId + "-" + active.id : undefined;
    useEffect(() => {
        if (activeId) document.getElementById(activeId)?.scrollIntoView?.({ block: "nearest" });
    }, [activeId]);

    function close() {
        setOpen(false);
        setIndex(-1);
    }
    function pick(item) {
        close();
        setFilter("");
        onSelect(item);
    }
    function onKeyDown(event) {
        if (event.key === "Escape" && expanded) {
            event.preventDefault();
            close();
        } else if (["ArrowDown", "ArrowUp"].includes(event.key) && matches.length) {
            event.preventDefault();
            setOpen(true);
            setIndex(current => event.key === "ArrowDown"
                ? (current + 1) % matches.length
                : (current > 0 ? current - 1 : matches.length - 1));
        } else if (event.key === "Enter" && expanded && (active || matches.length === 1)) {
            event.preventDefault();
            pick(active || matches[0]);
        }
    }

    return <div className="relative">
        <label className="block space-y-1"><span className="text-sm font-bold">{label}{required ? " *" : ""}</span>
            <input className={CONTROL} type="text" role="combobox" aria-autocomplete="list"
                aria-expanded={expanded} aria-controls={expanded ? listId : undefined}
                aria-required={required} aria-activedescendant={activeId} autoComplete="off"
                placeholder={placeholder} value={selected?.name ?? filter} disabled={disabled}
                onFocus={() => setOpen(true)} onClick={() => setOpen(true)} onBlur={close}
                onChange={e => {
                    setFilter(e.target.value);
                    setOpen(true);
                    setIndex(-1);
                    if (selected) onSelect(null);
                }} onKeyDown={onKeyDown} />
        </label>
        {expanded && <div className="absolute inset-x-0 z-10 mt-1 rounded-lg border border-slate-200 bg-white shadow-lg">
            <ul id={listId} role="listbox" aria-label={label} className="max-h-60 overflow-y-auto">
                {matches.map((item, itemIndex) => <li key={item.id} id={listId + "-" + item.id}
                    role="option" aria-selected={item.id === selected?.id}
                    className={"cursor-pointer px-3 py-2 hover:bg-slate-100 " + (itemIndex === index ? "bg-slate-100" : "")}
                    onMouseDown={e => e.preventDefault()} onClick={() => pick(item)}>{item.name}</li>)}
            </ul>
            {!matches.length && <p role="status" className="px-3 py-2 text-sm text-slate-600">لا توجد نتائج مطابقة</p>}
        </div>}
    </div>;
}

export default function ManualOrderDraft({ onClose, ownerId }) {
    const [step, setStep] = useState(0);
    const [customer, setCustomer] = useState({ name: "", mobile: "", email: "", receiverName: "", receiverMobile: "" });
    const [address, setAddress] = useState({ country_id: "", city_id: "", district_id: "", ...EMPTY_ADDRESS_DETAILS });
    const [countries, setCountries] = useState(null);
    const [cities, setCities] = useState(null);
    const [cityCatalogState, setCityCatalogState] = useState("");
    const [districts, setDistricts] = useState(null);
    const [destination, setDestination] = useState(null);
    const [checkout, setCheckout] = useState(null);
    const [shipping, setShipping] = useState("");
    const [payment, setPayment] = useState("");
    const [query, setQuery] = useState("");
    const [results, setResults] = useState([]);
    const [lines, setLines] = useState([]);
    const [proof, setProof] = useState(null);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState("");
    const [creationEnabled, setCreationEnabled] = useState(false);
    const [bankCreationEnabled, setBankCreationEnabled] = useState(false);
    const [receiptFile, setReceiptFile] = useState(null);
    const [receiptAmount, setReceiptAmount] = useState("");
    const [receiptCurrency, setReceiptCurrency] = useState("");
    const [discountCode, setDiscountCode] = useState("");
    const [prepared, setPrepared] = useState(null);
    const [approved, setApproved] = useState(false);
    const [salesHandoff, setSalesHandoff] = useState(null);
    const recoveryKey = manualRecoveryKey(ownerId);
    const [recovery, setRecovery] = useState(() => recoverySnapshot(recoveryKey));
    const [dispatch, setDispatch] = useState(null);
    const [paymentLink, setPaymentLink] = useState(null);
    const preparationIntent = useRef(null);
    const active = useRef(null);
    const nextLine = useRef(0);
    useEffect(() => () => { active.current?.abort(); }, []);

    async function run(operation, uncertainMessage = null) {
        if (active.current) return;
        const controller = new AbortController();
        active.current = controller;
        setBusy(true);
        setError("");
        try {
            await operation({ signal: controller.signal, timeout: 24000 });
        } catch (err) {
            if (!controller.signal.aborted) {
                const code = err?.response?.data?.detail?.code;
                setError((typeof uncertainMessage === "function" ? uncertainMessage(err) : uncertainMessage) || ERROR[code] || (err?.message === "secure_manual_intent_unavailable" ?
                    "المتصفح لا يدعم توليد معرّف آمن للطلب. استخدم متصفحًا حديثًا عبر اتصال HTTPS." :
                    "تعذر إكمال الفحص. لم يُرسل طلب من هذه المعاينة."));
            }
        } finally {
            if (active.current === controller) {
                active.current = null;
                if (!controller.signal.aborted) setBusy(false);
            }
        }
    }

    function clearPreparation() {
        setPrepared(null); setApproved(false); preparationIntent.current = null;
        setSalesHandoff(old => old ? { ...old, source_summary_reviewed: false, private_options_reviewed: false } : null);
    }
    function updateCustomer(key, value) { setCustomer(old => ({ ...old, [key]: value })); setProof(null); clearPreparation(); }
    function clearReceipt() {
        setReceiptFile(null); setReceiptAmount(""); setReceiptCurrency("");
    }
    function invalidateDestination() {
        setDestination(null); setCheckout(null); setShipping(""); setPayment(""); setProof(null); clearPreparation();
    }
    function updateAddress(key, value) {
        setAddress(old => ({ ...old, [key]: value }));
        invalidateDestination();
    }
    const countryChoice = countries?.find(item => String(item.id) === address.country_id);
    const cityChoice = cities?.find(item => String(item.id) === address.city_id);
    const districtChoice = districts?.find(item => String(item.id) === address.district_id);
    const validAddress = Boolean(countryChoice && cityChoice && districts !== null &&
        (districts.length === 0 || districtChoice) && address.address_line.trim().length >= 3);
    const missingAddressFields = manualAddressMissingFields(address, countryChoice?.code);

    function validateLocationItems(data, parentKey, parentId) {
        if (data?.source !== "salla_metadata" || !Array.isArray(data.items) ||
            (parentKey && data[parentKey] !== parentId)) throw Error("location source");
        const ids = new Set();
        for (const item of data.items) {
            if (!Number.isSafeInteger(item.id) || item.id < 1 || ids.has(item.id) ||
                typeof item.name !== "string" || !item.name.trim() ||
                (parentKey && item[parentKey] !== parentId) ||
                (!parentKey && (typeof item.code !== "string" || !/^[A-Z]{2}$/.test(item.code)))) {
                throw Error("location item");
            }
            ids.add(item.id);
        }
        return data.items;
    }
    function loadCountries() {
        return run(async config => {
            const { data } = await api.get(BASE + "/countries", { ...config, ...LOCATION_CONFIG });
            const items = validateLocationItems(data);
            if (!config.signal.aborted) setCountries(items);
        });
    }
    function startAddress() {
        setStep(1);
        if (countries === null) loadCountries();
    }
    function loadCities(country) {
        if (!country) return;
        return run(async config => {
            let data;
            try {
                ({ data } = await api.get(BASE + "/cities", {
                    ...config, ...LOCATION_CONFIG, params: { country_code: country.code, country_id: country.id },
                }));
            } catch (err) {
                if (err?.response?.data?.detail?.code !== "salla_city_catalog_refresh_required") throw err;
                if (!config.signal.aborted) setCityCatalogState(old => old === "requested" ? old : "required");
                return;
            }
            if (data.country_code !== country.code) throw Error("country");
            const items = validateLocationItems(data, "country_id", country.id);
            if (!config.signal.aborted) {
                setCities(items);
                setCityCatalogState("");
            }
        });
    }
    function refreshCities(country) {
        return run(async config => {
            const { data } = await api.post(BASE + "/cities/refresh", null, {
                ...config, ...LOCATION_CONFIG, params: { country_code: country.code, country_id: country.id },
            });
            if (!["refresh_started", "refresh_in_progress"].includes(data?.state)) throw Error("city refresh");
            if (!config.signal.aborted) setCityCatalogState("requested");
        });
    }
    function chooseCountry(value) {
        const country = countries?.find(item => String(item.id) === value);
        setAddress(old => ({ ...old, country_id: country ? value : "", city_id: "", district_id: "",
            ...EMPTY_ADDRESS_DETAILS }));
        setCities(null);
        setCityCatalogState(""); setDistricts(null); invalidateDestination();
        if (country) loadCities(country);
    }
    function loadDistricts(country, city) {
        if (!country || !city) return;
        return run(async config => {
            let data;
            try {
                ({ data } = await api.get(BASE + "/districts", {
                    ...config, ...LOCATION_CONFIG, params: { country_code: country.code, country_id: country.id, city_id: city.id },
                }));
            } catch (err) {
                if (err?.response?.data?.detail?.code !== "salla_city_catalog_refresh_required") throw err;
                if (!config.signal.aborted) {
                    setCities(null);
                    setAddress(old => ({ ...old, city_id: "", district_id: "" }));
                    setCityCatalogState("required");
                }
                return;
            }
            if (data.country_code !== country.code || data.country_id !== country.id) throw Error("district country");
            const items = validateLocationItems(data, "city_id", city.id);
            if (!config.signal.aborted) setDistricts(items);
        });
    }
    function chooseCity(city) {
        const value = city ? String(city.id) : "";
        if (value === address.city_id) return;
        setAddress(old => ({ ...old, city_id: value, district_id: "", ...EMPTY_ADDRESS_DETAILS }));
        setDistricts(null); invalidateDestination();
        if (city) loadDistricts(countryChoice, city);
    }
    function chooseDistrict(district) {
        setAddress(old => ({ ...old, district_id: district ? String(district.id) : "", ...EMPTY_ADDRESS_DETAILS }));
        invalidateDestination();
    }
    function invalidateCart() { setProof(null); clearPreparation(); }
    function updateLine(key, changes) {
        setLines(old => old.map(line => line.key === key ? { ...line, ...changes } : line));
        invalidateCart();
    }
    function selectValue(line, option, value) {
        updateLine(line.key, { selected: { ...line.selected, [option.option_id]: value } });
    }
    function destinationArgs() {
        return { country_code: countryChoice?.code, country_id: countryChoice?.id,
            city_id: cityChoice?.id, district_id: districtChoice?.id ?? null };
    }
    function matchingDestination(facts, selection) {
        return facts?.receiver_country_code === selection.country_code &&
            facts.country_id === selection.country_id && facts.city_id === selection.city_id &&
            facts.district_id === selection.district_id;
    }
    function verifyDestination() {
        if (!validAddress) return;
        const selection = destinationArgs();
        return run(async config => {
            const { data } = await api.post(BASE + "/destination", selection, { ...config, ...LOCATION_CONFIG });
            if (data.destination_verified !== true || data.order_created !== false ||
                !matchingDestination(data.destination, selection)) throw Error("destination");
            if (!config.signal.aborted) { setDestination(data.destination); setStep(2); }
        });
    }
    function getCheckout() {
        return run(async config => {
            setCheckout(null); setShipping(""); setPayment(""); clearPreparation();
            const selection = destinationArgs();
            const { data } = await api.post(BASE + "/checkout-options", { ...selection, postal_code: address.postal_code.trim() || null }, { ...config, timeout: 80000 });
            if (data.can_create_order !== false || data.is_final_cart_quote !== false ||
                data.shipping_pricing_mode !== "salla_post_create" ||
                !matchingDestination(data.destination, selection) ||
                !Array.isArray(data.shipping_companies)) throw Error("checkout");
            const carrierSource = data.shipping_history_verified === true
                ? "salla_shipment_history"
                : data.shipping_provider_read_verified === true ? "salla_destination_carrier_options" : null;
            const ids = new Set();
            for (const company of data.shipping_companies) {
                if (!Number.isSafeInteger(company.shipping_company_id) || company.shipping_company_id < 1 ||
                    ids.has(company.shipping_company_id) || typeof company.name !== "string" || !company.name.trim() ||
                    !carrierSource || company.source !== carrierSource) throw Error("carrier source");
                ids.add(company.shipping_company_id);
            }
            if (!config.signal.aborted) setCheckout(data);
        });
    }
    function findProducts() {
        const q = query.trim().slice(0, 100);
        if (!q) return;
        return run(async config => {
            setResults([]);
            // The existing owner product search accepts regex patterns; send literal text only.
            const escaped = q.replace(/[.*+?^$()|[\]\\{}]/g, "\\$&");
            const { data } = await api.get("/products-v2", { ...config, params: { q: escaped, page: 1, per_page: 20 } });
            if (!config.signal.aborted) setResults(Array.isArray(data.items) ? data.items.filter(item => Number.isSafeInteger(Number(item.salla_product_id)) && Number(item.salla_product_id) > 0) : []);
        });
    }
    function addProduct(item) {
        if (lines.length >= 10) return;
        const id = Number(item.salla_product_id);
        if (!Number.isSafeInteger(id) || id <= 0) return;
        return run(async config => {
            const { data } = await api.get(BASE + "/product", { ...config, params: { product_id: id } });
            if (data.product_id !== id || data.source !== "salla_product_details" || data.can_use_as_final_quote !== false) throw Error("catalog");
            if (!config.signal.aborted) {
                const key = ++nextLine.current;
                setLines(old => [...old, { key, product: data, quantity: "1", selected: {} }]);
                invalidateCart();
            }
        });
    }
    function review() {
        return run(async config => {
            setProof(null);
            const { data } = await api.post(BASE + "/cart-check", manualCartPayload(lines), config);
            if (data.catalog_validated !== true || data.can_create_order !== false || data.order_created !== false) throw Error("cart");
            if (!config.signal.aborted) { setProof(data); setStep(4); }
            // A failed capability read must not prevent a read-only preview.
            setCreationEnabled(false); setBankCreationEnabled(false);
            if (recoveryKey && !config.signal.aborted) {
                try {
                    const cap = await api.get(BASE + "/creation-capability", config);
                    if (!config.signal.aborted) {
                        const enabled = cap.data?.manual_creation_enabled === true &&
                            cap.data?.online_only === true && cap.data?.pricing_mode === "salla_post_create";
                        setCreationEnabled(enabled);
                        setBankCreationEnabled(enabled && cap.data?.bank_creation_enabled === true);
                    }
                } catch { /* fail closed */ }
            }
        });
    }
    function back() { setError(""); setProof(null); clearPreparation(); setStep(old => Math.max(0, old - 1)); }
    const validCustomer = customer.name.trim().length >= 2 && customer.mobile.trim().length >= 8;
    const selectedCarrier = checkout?.shipping_companies?.find(company => String(company.shipping_company_id) === shipping);
    const canPrepare = Boolean(creationEnabled && recovery.available && !recovery.id &&
        validCustomer && /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(customer.email.trim()) &&
        validAddress && !missingAddressFields.length && destination && selectedCarrier &&
        Object.prototype.hasOwnProperty.call(PAYMENT, payment) && checkout?.payment_methods?.includes(payment) &&
        proof?.catalog_validated === true && (payment !== "bank" ||
            (bankCreationEnabled && validManualReceipt(receiptFile, receiptAmount, receiptCurrency))));

    function prepareOrder() {
        if (!canPrepare || prepared) return;
        return run(async config => {
            const existing = recoverySnapshot(recoveryKey);
            if (!existing.available || existing.id) {
                setRecovery(existing);
                throw Error("recovery");
            }
            const id = preparationIntent.current || newManualIntent();
            preparationIntent.current = id;
            const order = manualOrderPayload({ customer, address, destination, carrier: selectedCarrier, payment, lines, discountCode });
            if (payment === "bank") {
                const uploaded = await api.post(BASE + "/" + encodeURIComponent(id) + "/receipt", receiptFile, {
                    ...config, timeout: 35000, headers: {
                        "Content-Type": receiptFile.type, "X-Mezan-Receipt-Amount": receiptAmount,
                        ...(receiptCurrency ? { "X-Mezan-Receipt-Currency": receiptCurrency } : {}),
                    },
                });
                if (uploaded.data?.state !== "receipt_saved_for_review" || uploaded.data?.paid !== false ||
                    uploaded.data?.bank_credit_confirmed !== false || uploaded.data?.order_created !== false ||
                    !/^receipt\.[0-9a-f]{32}$/.test(uploaded.data?.receipt_ref || "")) throw Error("receipt");
            }
            const { data } = await api.post(BASE + "/prepare", { intent_id: id, order }, { ...config, timeout: 125000 });
            if (!verifiedManualQuote(data, id, payment, discountCode)) throw Error("quote");
            if (!config.signal.aborted) { setPrepared(data); setApproved(false); }
        });
    }

    function confirmOrder() {
        if (!canPrepare || !prepared || !approved || !readySalesHandoff(salesHandoff)) return;
        let dispatchRequested = false;
        return run(async config => {
            // Keep ONLY the opaque attempt identifier, not customer data,
            // address, quote or checkout URL. Survives a lost HTTP response
            // and reload so the user can inspect the same dispatch.
            const current = recoverySnapshot(recoveryKey);
            if (!current.available || (current.id && current.id !== prepared.intent_id)) {
                setRecovery(current);
                throw Error("another attempt");
            }
            // Bind the owner's explicit source selection to this server quote
            // before the existing single-dispatch path. Selection failure must
            // never reach the provider order POST.
            await bindManualSalesHandoff(prepared, salesHandoff, config);
            localStorage.setItem(recoveryKey, prepared.intent_id);
            if (localStorage.getItem(recoveryKey) !== prepared.intent_id) throw Error("recovery storage");
            setRecovery({ id: prepared.intent_id, available: true });
            setDispatch({ state: "sending" });
            dispatchRequested = true;
            const { data } = await api.post(BASE + "/confirm", {
                intent_id: prepared.intent_id, quote_ref: prepared.quote_ref,
                quote_digest: prepared.quote_digest, quote_version: prepared.quote_version,
                authorize_unpaid_creation: true,
            }, { ...config, timeout: 65000 });
            if (!config.signal.aborted) setDispatch(data);
        }, err => dispatchRequested ? "نتيجة الحفظ غير مؤكدة. استخدم التحقق من نفس المحاولة، ولا تنشئ طلبًا ثانيًا." :
            salesHandoff ? manualSalesHandoffError(err) + " لم تُرسل محاولة الإنشاء إلى سلة." : "تعذر تجهيز سجل الاستعادة. لم تُرسل محاولة الإنشاء إلى سلة.");
    }

    function refreshDispatch() {
        if (!recovery.id) return;
        return run(async config => {
            setPaymentLink(null);
            const { data } = await api.get(BASE + "/intent/" + encodeURIComponent(recovery.id), config);
            if (!config.signal.aborted) setDispatch(data);
        }, "لم تظهر نتيجة مؤكدة للمحاولة. لا تعاود إنشاء الطلب قبل التحقق.");
    }

    function readPaymentLink() {
        if (!recovery.id || !knownCreated(dispatch) || dispatch.pricing_mode === "salla_bank_review" ||
            dispatch.state.startsWith("created_bank_review_")) return;
        return run(async config => {
            setPaymentLink(null);
            const { data } = await api.get(BASE + "/intent/" + encodeURIComponent(recovery.id) + "/checkout", { ...config, timeout: 65000 });
            if (config.signal.aborted) return;
            if (verifiedCheckout(data, dispatch)) setPaymentLink(data);
            else if (data?.reason === "discount_not_verified") setError("لم تؤكد سلة الكوبون والإجمالي لهذا الطلب. راجع نفس الطلب قبل مشاركة الرابط.");
            else setError("لم يصل الإجمالي ورابط الدفع الموثوقان من مزامنة سلة بعد. لا يلزم إنشاء طلب جديد.");
        }, "تعذر قراءة الإجمالي ورابط الدفع من الطلب نفسه. أعد التحقق فقط.");
    }

    function finishCreated() {
        if (!knownCreated(dispatch)) return;
        try {
            if (localStorage.getItem(recoveryKey) !== recovery.id) throw Error("recovery changed");
            localStorage.removeItem(recoveryKey);
            onClose();
        } catch {
            setError("تعذر إنهاء سجل المحاولة على هذا المتصفح.");
        }
    }

    function restartReleasedAttempt() {
        try {
            const stored = localStorage.getItem(recoveryKey);
            if (stored && stored !== recovery.id) throw Error("recovery changed");
            localStorage.removeItem(recoveryKey);
            setRecovery({ id: null, available: true }); setDispatch(null); setPaymentLink(null);
            setSalesHandoff(null); clearPreparation(); setProof(null); setStep(0); setError("");
        } catch { setError("تعذر تحديث سجل المحاولة على هذا المتصفح."); }
    }

    if (recovery.id) return (
        <section dir="rtl" className="space-y-4 rounded-2xl border border-slate-200 bg-white p-4 sm:p-6" data-testid="manual-order-recovery">
            <header className="flex flex-wrap items-center justify-between gap-3">
                <div><h1 className="text-2xl font-extrabold">متابعة إنشاء الطلب</h1><p className="text-sm text-slate-600">هذه متابعة للمحاولة نفسها، وليست إنشاء طلب آخر.</p></div>
                <button type="button" className={SECONDARY} onClick={onClose}>إغلاق</button>
            </header>
            {error && <p role="alert" className="rounded-lg bg-rose-50 p-3 text-sm text-rose-800">{error}</p>}
            <div className="rounded-xl border p-4 text-sm space-y-2">
                <p><b>معرّف المحاولة:</b> <bdi className="break-all">{recovery.id}</bdi></p>
                {dispatch?.state === "aborted_before_dispatch" ? <p className="font-bold text-teal-800">أُغلقت هذه المحاولة قبل إرسال الطلب إلى سلة.</p> : knownCreated(dispatch) ? <>
                    <p className="font-bold text-teal-800">أُنشئ الطلب في سلة — لم يُسجل دفع.</p>
                    {dispatch.state === "created_bank_review_pending" && <p>التحويل البنكي بانتظار مراجعة الموظف. لا يبدأ التنفيذ قبل الاعتماد.</p>}
                    {["created_bank_review_unqueued", "created_bank_review_status_unverified"].includes(dispatch.state) &&
                        <p className="text-amber-800">أُنشئ الطلب لكن حالة المراجعة تحتاج متابعة. لا تنشئ طلبًا جديدًا.</p>}
                    <p>معرّف سلة: <bdi>{dispatch.salla_order_id}</bdi></p>
                    {dispatch.reference_id && <p>رقم الطلب: <bdi>{dispatch.reference_id}</bdi></p>}
                </> : <p className="text-amber-800">لم تتأكد نتيجة الإنشاء بعد. لا تنشئ طلبًا جديدًا بدل هذه المحاولة.</p>}
            </div>
            {paymentLink && <div className="rounded-xl border border-teal-200 p-4" data-testid="manual-checkout-ready">
                <b>الإجمالي الفعلي من سلة: {paymentLink.total_sar} ر.س</b>
                {paymentLink.discount_state === "provider_verified" && <p>طبّقت سلة كود <bdi>{paymentLink.discount_code}</bdi> على هذا الطلب.</p>}
                <a href={paymentLink.checkout_url} target="_blank" rel="noopener noreferrer" className="mt-2 block text-teal-800 underline">فتح رابط الدفع الصادر من سلة</a>
                <p className="text-sm text-slate-600">الرابط للطلب نفسه؛ لم يُرسل للعميل تلقائيًا.</p>
            </div>}
            <div className="flex flex-wrap gap-2">
                <button type="button" className={SECONDARY} disabled={busy} onClick={refreshDispatch}>التحقق من حالة المحاولة</button>
                {!dispatch?.state?.startsWith("created_bank_review_") && dispatch?.pricing_mode !== "salla_bank_review" &&
                    <button type="button" className={BUTTON} disabled={busy || !knownCreated(dispatch)} onClick={readPaymentLink}>قراءة الإجمالي ورابط الدفع</button>}
                <button type="button" className={SECONDARY} disabled={busy || !knownCreated(dispatch)} onClick={finishCreated}>إنهاء والعودة للطلبات</button>
            </div>
            <ManualSalesHandoffRecovery intentId={recovery.id} handoffRef={salesHandoff?.handoff_ref} onReleased={restartReleasedAttempt} />
        </section>
    );

    return (
        <section dir="rtl" className="rounded-2xl border border-slate-200 bg-white p-4 sm:p-6" data-testid="manual-order-draft">
            <header className="flex flex-wrap items-center justify-between gap-3 border-b pb-4">
                <div><h1 className="text-2xl font-extrabold">إضافة طلب</h1><p className="mt-1 text-sm text-slate-600">معاينة آمنة للمالك — لا ترسل طلبًا إلى سلة دون تفعيل الإنشاء وتأكيده.</p></div>
                <button type="button" className={SECONDARY} onClick={onClose}>إغلاق المسودة</button>
            </header>
            <ol className="my-5 grid gap-2 sm:grid-cols-5">
                {STEPS.map((title, i) => <li key={title} aria-current={i === step ? "step" : undefined}
                    className={"rounded-lg border px-3 py-2 text-sm " + (i === step ? "border-teal-700 bg-teal-50 font-bold text-teal-900" : "bg-slate-50 text-slate-600")}>{i + 1}. {title}</li>)}
            </ol>
            {error && <p role="alert" className="mb-4 rounded-lg bg-rose-50 p-3 text-sm text-rose-800">{error}</p>}
            {busy && <p role="status" className="mb-3 text-sm text-slate-600">جارٍ التحقق من المصدر…</p>}
            <fieldset disabled={busy} className="min-w-0 space-y-4">
                {step === 0 && <>
                    <h2 className="text-lg font-bold">العميل والمستلم</h2>
                    <p className="text-sm text-slate-600">تبقى البيانات هنا في المسودة حتى تجهيز الطلب المؤكد؛ لا تُحفظ بيانات العميل في المتصفح.</p>
                    <div className="grid gap-3 sm:grid-cols-2">
                        <Field label="اسم العميل" value={customer.name} onChange={v => updateCustomer("name", v)} />
                        <Field label="جوال العميل" type="tel" maxLength={25} value={customer.mobile} onChange={v => updateCustomer("mobile", v)} />
                        <Field label="البريد الإلكتروني (مطلوب للعميل الجديد عند الإنشاء)" type="email" maxLength={254} value={customer.email} onChange={v => updateCustomer("email", v)} />
                        <Field label="اسم المستلم إذا كان مختلفًا" value={customer.receiverName} onChange={v => updateCustomer("receiverName", v)} />
                        <Field label="جوال المستلم إذا كان مختلفًا" type="tel" maxLength={25} value={customer.receiverMobile} onChange={v => updateCustomer("receiverMobile", v)} />
                    </div>
                    <button type="button" className={BUTTON} disabled={!validCustomer} onClick={startAddress}>التالي: عنوان التوصيل</button>
                </>}
                {step === 1 && <>
                    <h2 className="text-lg font-bold">عنوان التوصيل</h2>
                    <div className="grid gap-3 sm:grid-cols-2">
                        <label className="block space-y-1"><span className="text-sm font-bold">الدولة *</span>
                            <select className={CONTROL} value={address.country_id} disabled={countries === null} required onChange={e => chooseCountry(e.target.value)}>
                                <option value="">اختر الدولة</option>
                                {(countries || []).map(item => <option key={item.id} value={String(item.id)}>{item.name}</option>)}
                            </select>
                            {countries === null && !busy && <button type="button" className={SECONDARY} onClick={loadCountries}>إعادة جلب الدول</button>}
                        </label>
                        <div className="block space-y-1">
                            <LocationCombobox key={String(countryChoice?.id) + ":" + (cities === null)}
                                label="المدينة" placeholder="اكتب اسم المدينة" items={cities} selected={cityChoice}
                                disabled={!countryChoice || cities === null || busy} required onSelect={chooseCity} />
                            {cityCatalogState === "required" && <p className="text-sm text-slate-600">قائمة المدن كبيرة. حدّث فهرس سلة ثم أعد جلب المدن.</p>}
                            {cityCatalogState === "requested" && <p role="status" className="text-sm text-slate-600">تحديث فهرس المدن قد يستغرق عدة دقائق.</p>}
                            {countryChoice && cities === null && !busy && <>
                                {cityCatalogState && <button type="button" className={SECONDARY} onClick={() => refreshCities(countryChoice)}>تحديث فهرس سلة</button>}
                                <button type="button" className={SECONDARY} onClick={() => loadCities(countryChoice)}>إعادة جلب المدن</button>
                            </>}
                        </div>
                        <div className="block space-y-1">
                            <LocationCombobox key={String(cityChoice?.id)}
                                label="الحي" placeholder={districts?.length === 0 ? "لا توجد أحياء في قائمة سلة" : "اكتب اسم الحي"}
                                items={districts} selected={districtChoice} required={Boolean(districts?.length)}
                                disabled={!cityChoice || !districts?.length || busy} onSelect={chooseDistrict} />
                            {cityChoice && districts === null && !busy && <button type="button" className={SECONDARY} onClick={() => loadDistricts(countryChoice, cityChoice)}>إعادة جلب الأحياء</button>}
                        </div>
                        <Field label="الشارع *" maxLength={400} required value={address.address_line} onChange={v => updateAddress("address_line", v)} />
                        <Field label="رقم الشارع" maxLength={80} value={address.street_number} onChange={v => updateAddress("street_number", v)} />
                        <Field label="الدور / الوحدة (إن وجد)" value={address.block} onChange={v => updateAddress("block", v)} />
                        {[
                            ["postal_code", "الرمز البريدي", 20], ["short_address", "العنوان الوطني المختصر", 20],
                            ["building_number", "رقم المبنى", 20], ["additional_number", "الرقم الإضافي", 20],
                        ].map(([key, label, maxLength]) => <Field key={key} label={label} maxLength={maxLength} value={address[key]} onChange={v => updateAddress(key, v)} />)}
                    </div>
                    {countryChoice?.code === "SA" && <details className="rounded-lg border p-3 text-sm">
                        <summary className="cursor-pointer font-bold">إحداثيات العنوان الوطني (استكمال لاحق)</summary>
                        <p className="my-2 text-slate-600">لا يلزم فتح خريطة. أدخل الإحداثيات الحقيقية فقط إذا كانت متوفرة من العنوان. لا نحدد الموقع تلقائيًا. تُستخدم البيانات الحقيقية فقط عند تجهيز الطلب.</p>
                        <div className="grid gap-3 sm:grid-cols-2">
                            <Field label="خط العرض" inputMode="decimal" maxLength={24} value={address.geo_lat} onChange={v => updateAddress("geo_lat", v)} />
                            <Field label="خط الطول" inputMode="decimal" maxLength={24} value={address.geo_lng} onChange={v => updateAddress("geo_lng", v)} />
                        </div>
                    </details>}
                    <p className="text-sm text-slate-600">تُجلب الدولة والمدينة والحي من سلة. الشارع إجباري، ولا يلزم تحديد الموقع على الخريطة في المسودة. لا يعني ذلك اعتماد العنوان النهائي للشحن.</p>
                    <button type="button" className={BUTTON} disabled={!validAddress} onClick={verifyDestination}>تحقق من المدينة وتابع</button>
                </>}
                {step === 2 && <>
                    <h2 className="text-lg font-bold">الشحن والدفع</h2>
                    <p className="text-sm text-teal-800">تم التحقق من معرّفات العنوان المختارة من سلة.</p>
                    <button type="button" className={SECONDARY} onClick={getCheckout}>جلب خيارات الشحن والدفع</button>
                    {checkout && <div className="grid gap-3 rounded-xl border p-4 sm:grid-cols-2">
                        <label className="space-y-1"><span className="block font-bold">شركة الشحن</span>
                            <select className={CONTROL} value={shipping} onChange={e => { setShipping(e.target.value); invalidateCart(); }}>
                                <option value="">اختر</option>
                                {(checkout.shipping_companies || []).map(company => <option key={company.shipping_company_id} value={String(company.shipping_company_id)}>{company.name}</option>)}
                            </select>
                            <span className="block text-sm text-slate-600">{checkout.shipping_history_verified ? "من شركات الشحن المستخدمة في طلبات سابقة. " : ""}اختر الشركة فقط؛ تكلفة الشحن النهائية من سلة بعد إنشاء الطلب.</span>
                            {!checkout.shipping_companies?.length && <span className="block text-sm text-amber-800">{checkout.shipping_history_verified ? "لا توجد شركات شحن محفوظة في الطلبات السابقة لهذه الدولة." : "لم تتوفر شركات شحن موثوقة."}</span>}
                        </label>
                        <label className="space-y-1"><span className="block font-bold">طريقة الدفع (مرشحة)</span>
                            <select className={CONTROL} value={payment} onChange={e => { setPayment(e.target.value); clearReceipt(); invalidateCart(); }}>
                                <option value="">اختر</option>
                                {(checkout.payment_methods || []).map(method => <option key={method} value={method}>{PAYMENT[method]}</option>)}
                            </select>
                            <span className="block text-sm text-slate-600">سلة تعتمد طريقة الدفع وتحتسب الإجمالي. التحويل يبقى للمراجعة.</span>
                        </label>
                    </div>}
                    <button type="button" className={BUTTON} onClick={() => setStep(3)}>تابع لمعاينة المنتجات</button>
                </>}
                {step === 3 && <>
                    <h2 className="text-lg font-bold">المنتجات والخيارات</h2>
                    <div className="flex flex-wrap items-end gap-2">
                        <div className="flex-1"><Field label="ابحث بالاسم أو SKU" value={query} onChange={v => { setQuery(v); setResults([]); }} maxLength={100} /></div>
                        <button type="button" className={SECONDARY} disabled={!query.trim()} onClick={findProducts}>بحث</button>
                    </div>
                    {results.length > 0 && <div className="max-h-64 space-y-1 overflow-auto rounded-xl border p-2">
                        {results.map(item => <button type="button" key={String(item.salla_product_id)} disabled={lines.length >= 10}
                            className="flex w-full justify-between gap-2 rounded-lg px-3 py-2 text-right text-sm hover:bg-slate-100" onClick={() => addProduct(item)}>
                            <span>{item.name} <bdi className="text-slate-500">{item.sku}</bdi></span><span className="text-teal-800">إضافة</span></button>)}
                    </div>}
                    {lines.map(line => <article key={line.key} className="space-y-3 rounded-xl border p-4">
                        <header className="flex flex-wrap items-center justify-between gap-2"><div><h3 className="font-bold">{line.product.name}</h3>
                            <p className="text-sm text-slate-600">سعر الأساس من سلة: {line.product.taxed_base_price_sar} ر.س — ليس إجمالي الطلب</p></div>
                            <button type="button" className={SECONDARY} onClick={() => { setLines(old => old.filter(item => item.key !== line.key)); invalidateCart(); }}>حذف</button></header>
                        <div className="grid gap-3 sm:grid-cols-2">
                            {(line.product.options || []).filter(option => visibleOption(option, line.selected)).map(option =>
                                <Choice key={option.option_id} option={option} values={line.selected[option.option_id] || []} onChange={v => selectValue(line, option, v)} />)}
                            <Field label="الكمية" type="number" min="1" max="100" step="1" value={line.quantity} onChange={quantity => updateLine(line.key, { quantity })} />
                        </div>
                    </article>)}
                    {!lines.length && <p className="rounded-xl bg-slate-50 p-4 text-sm text-slate-600">اختر منتجًا من نتائج البحث لجلب خياراته ومخزونه من سلة.</p>}
                    <button type="button" className={BUTTON} disabled={!lines.length} onClick={review}>تحقق من الخيارات والمخزون</button>
                </>}
                {step === 4 && proof && <>
                    <h2 className="text-lg font-bold">مراجعة المسودة</h2>
                    <ManualSalesHandoff value={salesHandoff} disabled={busy} onReleased={clearPreparation} onChange={value => { setSalesHandoff(value); setApproved(false); }} />
                    <div className="rounded-xl border border-teal-200 bg-teal-50 p-3 text-sm text-teal-900">نجح فحص خيارات السلة والمخزون من المصدر عند المعاينة. لا يمثل هذا اعتمادًا للسعر النهائي أو إنشاءً للطلب.</div>
                    <div className="grid gap-3 sm:grid-cols-2">
                        <div className="rounded-xl border p-3"><b>العميل والمستلم</b><p>{customer.name} — <bdi>{customer.mobile}</bdi></p><p>{customer.receiverName || customer.name} — <bdi>{customer.receiverMobile || customer.mobile}</bdi></p></div>
                        <div className="rounded-xl border p-3"><b>التوصيل</b><p>{countryChoice?.name}، {cityChoice?.name}{districtChoice ? "، " + districtChoice.name : ""}</p><p>الشارع: {address.address_line}</p><p>معرّف المدينة: {destination?.city_id}</p><p>{selectedCarrier ? "شركة الشحن: " + selectedCarrier.name + " — التكلفة تحددها سلة" : "شركة الشحن غير مختارة"}</p><p>{PAYMENT[payment] || "الدفع غير معتمد"}</p></div>
                    </div>
                    {lines.map(line => <div key={line.key} className="rounded-xl border p-3"><b>{line.product.name} × {line.quantity}</b>
                        {(line.product.options || []).filter(o => visibleOption(o, line.selected) && line.selected[o.option_id]?.length).map(o => <p key={o.option_id} className="text-sm">{o.name}: {chosenLabel(line, o)}</p>)}</div>)}
                    <div className="rounded-xl border border-slate-200 p-3 text-sm" data-testid="manual-address-completeness">
                        <b>اكتمال حقول العنوان (فحص محلي)</b>
                        {missingAddressFields.length ? <p className="mt-1 text-amber-800">يحتاج استكمال: {missingAddressFields.join("، ")}</p> :
                            <p className="mt-1 text-slate-600">الحقول الأولية مكتملة حسب نموذج ميزان؛ لم تعتمد سلة العنوان النهائي.</p>}
                    </div>
                    {payment === "bank" && <div className="space-y-3 rounded-xl border p-4" data-testid="manual-bank-receipt">
                        <h3 className="font-bold">إيصال التحويل البنكي</h3>
                        <p className="text-sm text-slate-600">أرفق الإيصال الذي أرسله العميل واكتب المبلغ الظاهر فيه. المبلغ لا يعد إثباتًا لوصول الحوالة.</p>
                        <label className="block space-y-1"><span className="text-sm font-bold">إرفاق إيصال التحويل</span>
                            <input type="file" className={CONTROL} accept={RECEIPT_MIMES.join(",")}
                                onChange={e => { setReceiptFile(e.target.files?.[0] || null); clearPreparation(); }} /></label>
                        <Field label="المبلغ الظاهر في الإيصال" value={receiptAmount} inputMode="decimal" maxLength={11}
                            onChange={v => { setReceiptAmount(v); clearPreparation(); }} />
                        <label className="block space-y-1"><span className="text-sm font-bold">العملة الظاهرة</span>
                            <select className={CONTROL} value={receiptCurrency} onChange={e => { setReceiptCurrency(e.target.value); clearPreparation(); }}>
                                <option value="">غير محددة</option>
                                {["SAR","AED","QAR","KWD","BHD","OMR","USD"].map(c => <option key={c} value={c}>{c}</option>)}
                            </select>
                        </label>
                        <p className="text-xs text-slate-600">الحد الأقصى 4 ميجابايت. تُحفظ نسخة مشفرة للمراجعة لمدة 7 أيام.</p>
                    </div>}
                    {!creationEnabled ? <>
                        <div className="rounded-xl border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">الحفظ غير مفعّل في بيئة المعاينة. تُحدد سلة الإجمالي الفعلي بعد إنشاء الطلب.</div>
                        <button type="button" disabled className={BUTTON} data-testid="manual-order-save-disabled">حفظ وإنشاء الطلب في سلة (غير مفعّل)</button>
                    </> : <>
                        <Field label="كود الخصم (اختياري)" value={discountCode} maxLength={32}
                            onChange={value => { setDiscountCode(value); clearPreparation(); }} />
                        {prepared?.discount_code && <p>الكود المؤكد مع الطلب: <b dir="ltr">{prepared.discount_code}</b>. ستحدد سلة قيمة الخصم.</p>}
                        <p className="text-sm text-slate-600">سيُنشأ طلب غير مدفوع. سلة تحتسب تكلفة الشحن والإجمالي؛ لا تحصيل مالي من ميزان.</p>
                        {!canPrepare && <p className="text-sm text-amber-800">أكمل البريد الإلكتروني الحقيقي، العنوان، شركة الشحن وطريقة الدفع. يلزم توفر سجل استعادة المحاولة على هذا المتصفح.</p>}
                        {!prepared ? <button type="button" className={BUTTON} disabled={!canPrepare} onClick={prepareOrder}>تجهيز الطلب للإنشاء</button> :
                            <div className="space-y-3 rounded-xl border p-4">
                                <p className="font-bold text-teal-800">اعتمد الخادم اختيارات المسودة. الإجمالي ليس محددًا حتى تنشئ سلة الطلب.</p>
                                <label className="flex items-start gap-2 text-sm"><input type="checkbox" checked={approved} onChange={e => setApproved(e.target.checked)} />
                                    {payment === "bank" ? "أؤكد أن العميل طلب الشراء، وأن الإيصال المرفق يظهر مبلغ تحويل. أنشئ الطلب للمراجعة فقط دون اعتماد الدفع." :
                                        "أؤكد بصفتي مالك المتجر إنشاء هذا الطلب غير المدفوع بهذه البيانات. سيُعرض المبلغ الفعلي ورابط سلة بعد الإنشاء."}</label>
                                <button type="button" className={BUTTON} disabled={!approved || !canPrepare || !readySalesHandoff(salesHandoff)} onClick={confirmOrder}>حفظ وإنشاء الطلب في سلة</button>
                            </div>}
                    </>}
                </>}
                {step > 0 && <button type="button" className={SECONDARY + " mr-2"} onClick={back}>السابق</button>}
            </fieldset>
        </section>
    );
}
