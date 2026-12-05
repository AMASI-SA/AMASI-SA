"""Bounded identity-only source pages for the ERP opening wizard.

This is an opt-in owner web read. No financial aggregate, order scan,
balance, provider call, customer decryption, master creation or mutation.
A page is not a complete or independently revision-fenced directory.
"""
import asyncio
import hashlib
import json
import os
import re

FEATURE="MEZAN_ERP_OPENING_MASTERS_READ_ENABLED"
MAX_PAGE=50
MAX_TIME_MS=1500
STATUS=("status","active","is_active","archived","deleted","is_archived","is_deleted","deleted_at")
LABEL=("display_name","name","company_name")
# Existing bank namespace prefixes are preserved verbatim.
SPECS={
    "bank_native":("mz2_financial_accounts","id","bank","",{"account_type":"bank"}),
    "bank_legacy":("accounts","id","bank","account:",{"account_type":"bank"}),
    "bank_operational":("mz2_operational_bank_accounts","id","bank","operational-bank:",{"account_type":"bank"}),
    "cash":("mz2_financial_accounts","id","cash","",{"account_type":"cash"}),
    "supplier":("mezan_suppliers_v2","id","supplier","",{}),
    "employee":("mezan_employees_v2","id","employee","",{}),
    "driver":("store_drivers","id","driver","",{}),
    "external_party":("mz2_external_persons_v2","id","external_party","",{}),
    "advertising_account":("mezan_integration_accounts_v2","mezan_integration_account_id","advertising_account","",
        {"provider":{"$in":["snapchat_ads","meta_ads","tiktok_ads","google_ads"]}}),
    "item":("mezan_products_v2","mezan_product_id","item","",{}),
    "warehouse":("warehouse_locations_warehouses","id","warehouse","",{}),
    "customer":("mezan_customer_identities_v1","customer_identity_id","customer","",{}),
}
# These are native route codes, NOT proof of connected/selected accounts.
PROVIDERS={"salla":"سلة","tabby":"تابي","tamara":"تمارا","emkan":"إمكان","paypal":"باي بال"}
SECTIONS=frozenset(SPECS)|{"courier","provider_registry"}

def enabled():return os.environ.get(FEATURE,"").lower()=="true"
def digest(v):return hashlib.sha256(json.dumps(v,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()
def require(ok,code):
    if not ok:raise ValueError("erp_opening_master_"+code)
def identity(v):
    require(type(v) is str and 0<len(v)<=200 and v==v.strip() and v.isprintable(),"identity_invalid")
    return v
def label(v):
    return v.strip() if isinstance(v,str) and v.strip() and len(v)<=160 and v.isprintable() else None
def lifecycle(r):
    if (r.get("status") in ("inactive","archived","deleted","hidden","suspended","disabled")
        or r.get("active") is False or r.get("is_active") is False
        or any(r.get(k) is True for k in ("archived","deleted","is_archived","is_deleted")) or r.get("deleted_at")):return "inactive"
    if r.get("status")=="active" or r.get("active") is True or r.get("is_active") is True:return "active"
    return "unverified"
def item(r,kind,raw,prefix=""):
    name=next((v for k in LABEL if (v:=label(r.get(k)))),None)
    state=lifecycle(r);cur=r.get("currency")
    if cur is None and kind in ("supplier","employee","driver","external_party","carrier"):cur="SAR"
    if not isinstance(cur,str) or not re.fullmatch("[A-Z]{3}",cur):cur=None
    if kind=="customer":
        name="عميل · "+raw[-12:];state="unverified"
    if kind=="advertising_account":
        name=label(str(r.get("provider"))+" · "+name) if name else None
        if r.get("connection_status")!="connected" and state!="inactive":state="unverified"
    return dict(kind=kind,source_id=identity(prefix+raw),label=name or "اسم الجهة يحتاج مراجعة",
        state=state,currency=cur,label_verified=bool(name),native_route_verified=False)
def projection(section,field):
    if section=="customer":return {"_id":0,"user_id":1,field:1}
    keys=set(STATUS)|set(LABEL)|{"user_id",field,"currency"}
    if section.startswith("bank_") or section=="cash":keys.add("account_type")
    if section=="advertising_account":keys.update(("provider","connection_status"))
    return {"_id":0,**dict.fromkeys(sorted(keys),1)}
async def direct_page(db,owner,section,after,limit):
    collection,field,kind,prefix,fixed=SPECS[section]
    query={"user_id":owner,**fixed,field:{"$type":"string"}}
    if after is not None:query[field]["$gt"]=after
    p=projection(section,field)
    cursor=db[collection].find(query,p).sort(field,1).limit(limit+1).max_time_ms(MAX_TIME_MS)
    records=await cursor.to_list(length=limit+1)
    require(len(records)<=limit+1,"page_capacity")
    prev=after;out=[]
    for row in records:
        require(isinstance(row,dict) and row.get("user_id")==owner,"tenant_mismatch")
        require(set(row)<=set(p),"projection_mismatch")
        raw=identity(row.get(field))
        require(prev is None or raw>prev,"identity_ambiguous_or_order_changed")
        require(all(row.get(k)==v for k,v in fixed.items() if not isinstance(v,dict)),"source_kind_mismatch")
        if section=="advertising_account":require(row.get("provider") in fixed["provider"]["$in"],"source_kind_mismatch")
        out.append(item(row,kind,raw,prefix));prev=raw
    return out[:limit],records[limit-1][field] if len(records)>limit else None
async def couriers(db,owner):
    # A single setup document, only identity fields. Do not discover from orders.
    keys=("courier_key","name","company_name","confirmed_at",*STATUS)
    p={"_id":0,"user_id":1,**{"couriers."+k:1 for k in keys}}
    docs=await db["mz2_shipping_setup_v2"].find({"user_id":owner},p).limit(2).max_time_ms(MAX_TIME_MS).to_list(length=2)
    require(len(docs)<=1 and all(r.get("user_id")==owner and set(r)<={"user_id","couriers"} for r in docs),"courier_setup_ambiguous")
    rows=docs[0].get("couriers",[]) if docs else []
    require(type(rows) is list and len(rows)<=1000,"courier_capacity")
    seen=set();out=[]
    for r in rows:
        require(type(r) is dict and set(r)<=set(keys),"projection_mismatch")
        raw=identity(r.get("courier_key"));require(raw not in seen,"identity_ambiguous");seen.add(raw)
        if raw in ("mandoob","mandoob_riyadh","pickup"):continue
        q=item(r,"carrier",raw)
        if not r.get("confirmed_at") and q["state"]!="inactive":q["state"]="unverified"
        out.append(q)
    return out
def provider_registry():
    return [dict(kind="payment_provider_account",source_id=k,label=v,state="unverified",
        currency="SAR",label_verified=True,native_route_verified=False) for k,v in PROVIDERS.items()]
async def page(db,owner,section,*,after=None,limit=25):
    identity(owner);require(section in SECTIONS,"section_invalid")
    require(type(limit) is int and 1<=limit<=MAX_PAGE,"limit_invalid")
    if after is not None:identity(after)
    async with asyncio.timeout(5):
        if section in SPECS:items,next_after=await direct_page(db,owner,section,after,limit)
        else:
            values=provider_registry() if section=="provider_registry" else await couriers(db,owner)
            values=sorted((r for r in values if after is None or r["source_id"]>after),key=lambda r:r["source_id"])
            items=values[:limit];next_after=items[-1]["source_id"] if len(values)>limit else None
    gaps=["no_independent_snapshot_revision","native_crosswalk_not_verified"]
    extra={"customer":"customer_names_private_and_not_read","item":"variant_and_location_mapping_not_verified",
        "provider_registry":"provider_registry_is_not_connected_account_inventory",
        "courier":"settings_only_carrier_coverage_not_verified",
        "advertising_account":"native_ad_binding_and_wallet_mapping_not_verified"}
    if section in extra:gaps.append(extra[section])
    result=dict(schema_version=1,section=section,scope_sha256=digest(["erp-opening-master",owner]),
        after=after,next_after=next_after,items=items,coverage_gaps=gaps,
        read_only=True,financial_state_read=False,balances_imported=False,directory_complete=False,
        consistency="bounded_page_not_snapshot",future_movement_mapping_verified=False,posting_authorized=False)
    return {**result,"page_sha256":digest(result)}
