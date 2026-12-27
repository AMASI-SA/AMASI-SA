"""Purchase description metadata, never a physical warehouse receipt or writer."""
from copy import deepcopy
from collections import Counter
import unicodedata
from operational_balance_store import digest, fail
from operational_balance_sources import rows, usable
from operational_financial_activity_runtime import prepare_in_thread, preparation_checkpoint, checked_rows
from inventory_option_configuration import option_metadata, option_visibility

TEXT={'text','string','textarea'}
CHOICE={'select','radio','color','image'}

async def locations(db,owner,*,with_occupancy=False):
    warehouses=await db.warehouse_locations_warehouses.find({'user_id':owner,'status':{'$ne':'disabled'}},{'_id':0}).to_list(20001)
    stored=await db.warehouse_locations.find({'user_id':owner,'state':{'$ne':'disabled'},'cabinet_archive':{'$exists':False}},{'_id':0}).to_list(20001)
    return await prepare_in_thread(_locations, warehouses, stored, with_occupancy=with_occupancy)


def _locations(warehouses, stored, *, with_occupancy=False):
    preparation_checkpoint()
    if len(warehouses)>20000 or len(stored)>20000:fail('inventory_locations_incomplete','تعذر قراءة المواقع كاملة',409)
    if any(n>1 for n in Counter(w.get('id') for w in warehouses).values()) or any(n>1 for n in Counter(l.get('id') for l in stored).values()):fail('inventory_locations_ambiguous','هوية الموقع غير محسومة في ميزان 2',409)
    by_id={w['id']:w for w in warehouses if w.get('id')}
    from inventory_bin_occupancy import occupancy_summary
    return [{**(occupancy_summary(l) if with_occupancy else {}), 'id':l['id'],'name':str(l.get('display_code') or l.get('name') or l.get('code') or l['id']),'code':str(l.get('code') or l['id']),'warehouse_id':l['warehouse_id'],'warehouse_name':str(by_id[l['warehouse_id']].get('name') or l['warehouse_id'])} for l in checked_rows(stored) if l.get('id') and l.get('warehouse_id') in by_id]


def option_contract(row):
    source=row.get('options',[]);result=[];issues=[];seen=set()
    if not isinstance(source,list):return [],['خيارات المنتج غير مكتملة في ميزان 2']
    count=row.get('options_count',len(source))
    if type(count) is not int or count<0 or count>len(source):issues.append('خيارات المنتج غير مكتملة في ميزان 2')
    for option in checked_rows(source):
        if not isinstance(option,dict) or not isinstance(option.get('id'),str) or not option['id'].strip() or option['id'] in seen or not isinstance(option.get('name'),str) or not option['name'].strip() or type(option.get('required')) is not bool or not isinstance(option.get('type'),str):
            issues.append('هوية أو نوع خيار المنتج غير مكتمل');continue
        seen.add(option['id']);kind=option['type'];values=[];ids=set()
        if kind in CHOICE:
            choices=option.get('values',[])
            if not isinstance(choices,list) or not choices:issues.append('قيم الخيار '+option['name']+' غير مكتملة');choices=[]
            for value in checked_rows(choices):
                if not isinstance(value,dict) or not isinstance(value.get('id'),str) or not value['id'] or value['id'] in ids or not isinstance(value.get('name'),str) or not value['name']:
                    issues.append('هوية قيمة الخيار غير مكتملة');continue
                ids.add(value['id'])
                from operational_balance_inventory import image_url
                values.append({'id':value['id'],'name':value['name'],'image_url':image_url(value.get('image'))})
        elif kind not in TEXT:
            issues.append('رفع صورة تخصيص غير مدعوم حاليًا' if kind=='file' else 'نوع الخيار '+option['name']+' غير مدعوم حاليًا')
        result.append({'id':option['id'],'name':option['name'],'type':kind,'required':option['required'],'values':values})
    result, condition_issues, _ = option_metadata(row, result)
    return result,issues+condition_issues


def combinations(row,options):
    variants=row.get('variants') or [];result=[]
    if not isinstance(variants,list) or not variants or row.get('variants_count',len(variants))!=len(variants):return []
    for variant in checked_rows(variants):
        selections=variant.get('selections') if isinstance(variant,dict) else None
        if not isinstance(selections,list) or not selections:return []
        values=[]
        for selected in checked_rows(selections):
            if not isinstance(selected,dict):return []
            field=next((f for f in options if f['id']==selected.get('option_id') or f['name']==selected.get('name')),None)
            choice=next((v for v in (field or {}).get('values',[]) if v['id']==selected.get('value_id') or v['name']==selected.get('value')),None)
            if not field or not choice:return []
            values.append({'option_id':field['id'],'value_id':choice['id']})
        result.append(values)
    return result


async def products(db,owner,*,opening_cached_options=False, salla_review=False, inventory_purchase=False):
    stored = await rows(db,owner,'mezan_products_v2')
    return await prepare_in_thread(_products, stored, opening_cached_options=opening_cached_options, salla_review=salla_review, inventory_purchase=inventory_purchase)


def _products(stored, *, opening_cached_options=False, salla_review=False, inventory_purchase=False):
    from operational_balance_inventory import image_url
    result=[];seen=set()
    counts = Counter(r.get("mezan_product_id") for r in checked_rows(stored)) if salla_review or inventory_purchase else {}
    provider_counts = Counter(str(r.get("salla_product_id")) for r in checked_rows(stored) if r.get("salla_product_id")) if inventory_purchase else {}
    for row in checked_rows(stored):
        # Hidden Salla products may be purchased or reviewed for opening stock.
        # Do not change storefront visibility, or bypass other lifecycle checks.
        hidden = row.get('status') in ('hidden', 'inactive')
        if hidden:
            if not ((inventory_purchase or salla_review and opening_cached_options) and row.get('salla_product_id')
                    and row.get('mezan_product_id') and counts[row['mezan_product_id']] == 1 and row.get('name')):
                continue
            if not usable({k:v for k,v in row.items() if k != 'status'}):
                continue
        elif not usable(row):
            continue
        if row.get('archived') or row.get('deleted_at'):continue
        if inventory_purchase and hidden and (
                row.get('product_type') in {'service', 'digital', 'composite', 'bundle'}
                or row.get('type') in {'service', 'digital', 'composite', 'bundle'}
                or provider_counts[str(row.get('salla_product_id'))] != 1):
            continue
        identity=row.get('mezan_product_id')
        if not isinstance(identity,str) or not identity or identity in seen or not row.get('name'):fail('inventory_catalog_ambiguous','هوية المنتج غير مكتملة')
        seen.add(identity)
        if opening_cached_options or inventory_purchase or 'mezan_inventory_option_policy' in row:
            from operational_opening_options import opening_option_source
            row=opening_option_source(row)
        if opening_cached_options or inventory_purchase:
            from salla_stock_opening import normalize_variants, cached_counts
            row=normalize_variants(row, stock_options=salla_review)
        options,issues=option_contract(row)
        if opening_cached_options:
            count_rows = cached_counts(row)
            variants = [count for count in count_rows if count['variant']]
            if variants and all(count['choices'] for count in variants):
                dimensions = {oid for count in variants for oid in count['choices']}
                for option in options:
                    if option['id'] in dimensions and option.get('role_locked'):
                        option['stock_count_variant'] = True
        policy = row.get('mezan_inventory_option_policy')
        revision = policy.get('revision', 0) if isinstance(policy, dict) else 0
        result.append({'id':identity,'kind':'product','name':row['name'],'image_url':image_url(row.get('main_image')),'sku':row.get('sku') or '', 'unit':row.get('unit') or 'piece','options':options,'configuration_issues':issues,'selection_combinations':combinations(row,options),'conditional_rules_verified':not issues,'configuration_contract_version':2,'physical_option_ids':[option['id'] for option in options if option.get('stock_identity')], 'inventory_option_policy_revision': revision})
        if inventory_purchase:
            variants = row.get('variants') or []
            count = row.get('variants_count', len(variants) if isinstance(variants, list) else 1)
            ids = [v.get('id') for v in variants if isinstance(v, dict)] if isinstance(variants, list) else []
            if (not isinstance(variants, list) or type(count) is not int or count < 0
                    or count != len(variants) or len(ids) != len(variants)
                    or any(not isinstance(vid,str) or not vid for vid in ids)
                    or len(set(ids)) != len(ids)
                    or count and len(result[-1]['selection_combinations']) != count):
                result[-1]['configuration_issues'] = [*issues, 'تركيبات المنتج غير مكتملة في ميزان 2']
                result[-1]['conditional_rules_verified'] = False
            result[-1]['purchase_variant_count'] = len(variants) if isinstance(variants,list) else 1
            result[-1]['purchase_nonphysical'] = any(row.get(field) in {'service','digital','composite','bundle'}
                for field in ('type','product_type'))
        if hidden:
            result[-1]['salla_hidden'] = True
        if opening_cached_options and row.get('salla_openings_v1'):
            result[-1]['salla_counts'] = cached_counts(row)
    return result


def require_inventory_option_policy(line, product):
    """Do not reinterpret an in-flight stock entry after local classification."""
    if product.get('kind') != 'product':
        return
    revision = product.get('inventory_option_policy_revision', 0)
    expected = line.get('inventory_option_policy_revision')
    if expected is None and revision == 0:
        return  # Preserve legacy commands before the product has a local policy.
    if type(expected) is not int or expected != revision:
        fail('inventory_option_policy_changed', 'تغير تصنيف خيارات المنتج؛ أعد فتح الصنف وراجع مواصفاته قبل الحفظ', 409)


def configuration(value,product):
    if not isinstance(value,dict) or not {'state','selections','inputs'}.issubset(value) or set(value)-{'state','selections','inputs','deferred_option_ids'} or value['state'] not in ('raw','ready') or not isinstance(value['selections'],list) or not isinstance(value['inputs'],list) or len(value['selections'])+len(value['inputs'])>100:fail('inventory_purchase_configuration_invalid','بيانات حالة المنتج وخياراته غير صالحة',422)
    explicit_deferred = 'deferred_option_ids' in value
    deferred = value.get('deferred_option_ids', [])
    if not isinstance(deferred,list) or len(deferred)+len(value['selections'])+len(value['inputs'])>100 or any(not isinstance(oid,str) for oid in deferred) or len(set(deferred))!=len(deferred):fail('inventory_purchase_configuration_invalid','خيارات التخصيص المؤجلة غير صالحة',422)
    if product.get('configuration_issues'):fail('inventory_purchase_configuration_incomplete','تعذر التحقق من تعريف وترابط خيارات المنتج',422)
    fields={f['id']:f for f in product.get('options',[])};seen=set();selected=[];inputs=[];labels=[]
    for group in ('selections','inputs'):
        for entry in value[group]:
            expected={'option_id','value_id'} if group=='selections' else {'option_id','value'}
            if not isinstance(entry,dict) or set(entry)!=expected or not isinstance(entry['option_id'],str):fail('inventory_purchase_configuration_invalid','بيانات الخيار غير صالحة',422)
            field=fields.get(entry['option_id'])
            if not field or field['id'] in seen:fail('inventory_purchase_option_invalid','خيار غير معتمد أو مكرر',422)
            if field.get('inventory_role') == 'informational':fail('inventory_purchase_side_option','هذا خيار جانبي للعميل؛ أعد فتح الصنف لمراجعة مواصفات المخزون',422)
            seen.add(field['id'])
            if group=='selections':
                choice=next((v for v in field['values'] if v['id']==entry['value_id']),None)
                if field['type'] not in CHOICE or not choice:fail('inventory_purchase_option_invalid','قيمة الخيار غير معتمدة',422)
                selected.append({'option_id':field['id'],'value_id':choice['id']});labels.append({'option_id':field['id'],'name':field['name'],'type':field['type'],'value_id':choice['id'],'value':choice['name']})
            else:
                text=entry['value']
                if field['type'] not in TEXT or not isinstance(text,str) or any(unicodedata.category(c).startswith('C') and not c.isspace() for c in text):fail('inventory_purchase_option_invalid','قيمة التخصيص غير صالحة',422)
                text=' '.join(unicodedata.normalize('NFC',text).split())
                if not text or len(text)>(1000 if field['type']=='textarea' else 100):fail('inventory_purchase_option_invalid','قيمة التخصيص فارغة أو طويلة',422)
                inputs.append({'option_id':field['id'],'value':text});labels.append({'option_id':field['id'],'name':field['name'],'type':field['type'],'value':text})
    maps=product.get('selection_combinations',[])
    represented={v['option_id'] for choice in maps for v in choice}
    comparable=[v for v in selected if v['option_id'] in represented]
    if comparable and not any(all(v in choice for v in comparable) for choice in maps):fail('inventory_purchase_combination_invalid','اللون والمقاس لا يطابقان تركيبة معتمدة في ميزان 2',422)
    if explicit_deferred and maps and len([choice for choice in maps if len(choice)==len(comparable) and all(v in choice for v in comparable)])!=1:fail('inventory_purchase_combination_invalid','حدد تركيبة واحدة كاملة للون والمقاس',422)
    for oid in deferred:
        if oid not in fields or not fields[oid].get('defer_allowed') or fields[oid].get('stock_identity') or oid in represented or oid in seen:fail('inventory_purchase_deferred_option_invalid','التأجيل متاح لخيارات التخصيص فقط ولا يجمع مع قيمة ثابتة',422)
    visibility = option_visibility(list(fields.values()), selected, deferred)
    if any(visibility.get(oid)!='visible' for oid in seen|set(deferred)):fail('inventory_purchase_hidden_option','خيار مخفي أو تابع لم يتم اختيار شرطه؛ أعد تحديد خيارات المنتج',422)
    if not explicit_deferred and value['state']=='raw' and inputs:fail('inventory_purchase_raw_customization','المنتج الخام لا يحمل تخصيصًا جاهزًا',422)
    if value['state']=='ready' or explicit_deferred:
        if any(f['required'] and f.get('inventory_role') != 'informational' and visibility.get(f['id'])=='visible' and f['id'] not in seen|set(deferred) for f in fields.values()):fail('inventory_purchase_required_option','أكمل خيارات المنتج المطلوبة أو أجّل التخصيص المتاح',422)
    # Only a definitively hidden physical dimension is inapplicable. An
    # unanswered parent still needs resolution before the stock is identified.
    if explicit_deferred and any(f.get('stock_identity') and
            (f['required'] or f.get('role_locked') or 'inventory_role' not in f) and
            (visibility.get(f['id']) == 'pending' or
             visibility.get(f['id']) == 'visible' and f['id'] not in seen)
            for f in fields.values()):fail('inventory_purchase_physical_option_required','حدد اللون والمقاس الفعليين للمخزون',422)
    if product['kind']=='component' and (seen or deferred):fail('inventory_purchase_component_configuration','المكون يسجل خامًا دون تخصيصات المنتج',422)
    state = ('raw' if deferred else 'ready') if explicit_deferred and product['kind']=='product' else value['state']
    result={'state':state,'selections':sorted(selected,key=lambda x:x['option_id']),'inputs':sorted(inputs,key=lambda x:x['option_id'])}
    if explicit_deferred:result['deferred_option_ids']=sorted(deferred)
    for label in labels:
        label['option_name']=label['name']
        if 'value_id' in label:label['value_name']=label['value']
    return result,labels


async def describe(db,owner,line,base_products,location_rows,*,allow_missing_location=False):
    if line.get('variant_id'):fail('inventory_purchase_mixed_variant','اختر خيارات المنتج دون خلطها بهوية تركيبة أخرى',422)
    if line.get('personalizations'):fail('inventory_purchase_mixed_customization','استخدم خيارات المنتج دون توزيع الأسماء القديم',422)
    product=base_products.get((line['kind'],line['item_id']))
    if not product:fail('inventory_item_not_mz2','المنتج أو المكون غير متاح في ميزان 2',422)
    require_inventory_option_policy(line, product)
    location=next((l for l in location_rows if l['id']==line.get('location_id')),None)
    if not location and (not allow_missing_location or line.get('location_id')):fail('inventory_purchase_location_invalid','اختر موقعًا معتمدًا في ميزان 2',422)
    config,labels=configuration(line['purchase_configuration'],product)
    location_fields={'location_id':location['id'],'location':deepcopy(location),'location_name':location['name']} if location else {}
    return {**product,'purchase_configuration':config,'purchase_option_labels':labels,'deferred_option_labels':[{'option_id':oid,'name':next(option['name'] for option in product.get('options',[]) if option['id']==oid)} for oid in config.get('deferred_option_ids',[])],**location_fields,'purchase_line_key':digest(['operational-purchase-description',line['kind'],line['item_id'],config,location['id'] if location else None]),'physical_stock_status':'unproven'}
