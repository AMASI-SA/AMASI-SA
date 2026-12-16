export default function CourierPricingFields({ company, onChange }) {
    const cityMode = company.pricing_mode === 'city';
    const rates = company.city_rates || [];
    const setRate = (index, patch) => onChange({city_rates: rates.map((rate, i) => i === index ? {...rate, ...patch} : rate)});
    return <div className="min-w-[230px] space-y-2 text-xs">
        <label className="block">نوع التعرفة
            <select className="mt-1 block w-full rounded border p-1" value={cityMode ? 'city' : 'flat'}
                data-testid={`pricing-mode-${company.name}`}
                onChange={event => onChange({pricing_mode: event.target.value,
                    ...(event.target.value === 'city' && !rates.length ? {city_rates: [{cities: [], cost_per_order: 0}]} : {})})}>
                <option value="flat">سعر موحد لجميع المدن</option>
                <option value="city">أسعار حسب مدينة التوصيل</option>
            </select>
        </label>
        <label className="block">{cityMode ? 'باقي مدن السعودية — الأجرة الأساسية' : 'الأجرة الأساسية لجميع المدن'}
            <input type="number" step="0.01" min="0" value={company.cost_per_order ?? company.cost ?? 0}
                onChange={event => onChange({cost_per_order: Number(event.target.value), cost: Number(event.target.value)})}
                className="mt-1 w-24 rounded border border-slate-300 p-1 num text-right" data-testid={`cost-${company.name}`} />
        </label>
        {cityMode && <div className="space-y-2 rounded-lg border border-sky-100 bg-sky-50 p-2">
            {rates.map((rate, index) => <div key={index} className="space-y-1 border-b border-sky-100 pb-2">
                <label className="block">المدينة وأسماؤها الأخرى
                    <input type="text" value={rate.city_names ?? (rate.cities || []).join('، ')}
                        placeholder="الرياض، Riyadh" maxLength={1000} data-testid={`city-names-${company.name}-${index}`}
                        className="mt-1 block w-full rounded border p-1"
                        onChange={event => setRate(index, {city_names: event.target.value,
                            cities: event.target.value.split(/[,،]/).map(name => name.trim()).filter(Boolean)})} />
                </label>
                <label className="block">أجرة هذه المدن
                    <input type="number" step="0.01" min="0.01" value={rate.cost_per_order ?? 0}
                        data-testid={`city-cost-${company.name}-${index}`} className="mx-2 w-20 rounded border p-1 num"
                        onChange={event => setRate(index, {cost_per_order: Number(event.target.value)})} />
                </label>
                <button type="button" className="text-rose-700" onClick={() => onChange({city_rates: rates.filter((_, i) => i !== index)})}>حذف سعر المدينة</button>
            </div>)}
            <button type="button" className="font-bold text-sky-800" onClick={() => onChange({city_rates: [...rates, {cities: [], cost_per_order: 0}]})}>+ إضافة سعر مدينة</button>
            <p className="text-[10px] text-slate-600">تُطابق مدينة التوصيل في الطلب. يمكنك كتابة الاسم العربي والإنجليزي مفصولين بفاصلة. المدينة غير الواضحة تحتاج مراجعة.</p>
        </div>}
        {company.is_deferred && <label className="block border-t pt-2">تستحق أجرة الشحن عند
            <select className="mt-1 block w-full rounded border p-1" value={company.fee_recognition_status || 'delivered'}
                data-testid={`fee-recognition-${company.name}`} onChange={event => onChange({fee_recognition_status: event.target.value})}>
                <option value="delivered">تم التوصيل</option>
                <option value="out_for_delivery">جاري التوصيل</option>
            </select>
            <span className="mt-1 block text-[10px] text-slate-500">تبقى الأجرة دفعًا آجلًا وتُحتسب مرة واحدة. عمولة التحصيل لا تُستحق من مجرد «جاري التوصيل».</span>
        </label>}
    </div>;
}
