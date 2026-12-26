import React from 'react';

function Route({label, value, onChange}) {
  return <label>{label}
    <select value={value || ''} onChange={event => onChange(event.target.value)}>
      <option value="">يحتاج تحديد</option>
      <option value="direct_assembly">جاهز</option>
      <option value="internal_preparation">تجهيز داخلي</option>
      <option value="supplier_file">تجهيز لدى المورد</option>
    </select>
  </label>;
}

export function OptionPreparationRules({product, value = {}, onChange, disabled = false}) {
  const rules = value.rules || {};
  return <fieldset dir="rtl" disabled={disabled}>
    <legend>طريقة تجهيز المنتج وخياراته في ميزان</legend>
    <Route label="المنتج الأساسي" value={value.default_route}
      onChange={default_route => onChange({...value, default_route})}/>
    <p>القطعة الجاهزة المطابقة تغطي العمل المنفّذ عليها. تبقى إضافات الطلب مثل كرت الإهداء مطلوبة.</p>
    {(product.options || []).map(option => {
      if (option.stock_count_variant) return <p key={option.id}><strong>{option.name}</strong> · مواصفة مخزنية جاهزة، تحدد تلقائيًا حسب الخيار.</p>;
      const rule = {...rules[option.id], ...(option.stock_identity ? {physical: true} : {})};
      const update = patch => onChange({...value, rules: {...rules, [option.id]: {...rule, ...patch}}});
      return <fieldset key={option.id}>
        <legend>{option.name}</legend>
        <Route label="عند اختيار العميل" value={rule.route}
          onChange={route => update({route})}/>
        <label>علاقته بالقطعة
          <select value={option.stock_identity ? "true" : rule.physical == null ? '' : String(rule.physical)}
            disabled={!!option.stock_identity}
            onChange={event => update({physical: event.target.value === '' ? null : event.target.value === 'true'})}>
            <option value="">يحتاج تحديد</option>
            <option value="true">مواصفة تطابق المخزون مثل الاسم المنقوش أو المقاس</option>
            <option value="false">إضافة مستقلة مع الطلب مثل كرت الإهداء</option>
          </select>
        </label>
      </fieldset>;
    })}
  </fieldset>;
}
