"""Owner-bound saved market proposals, native observations and asset receipts.

This surface never scrapes, embeds, generates media, changes products, or grants
research/rights/cost authority. Suggestions share the team's append-only memory.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import datetime,timezone
from hashlib import sha256
import ipaddress
import json
import math
import os
import re
import time
from typing import Annotated,Literal
from urllib.parse import urlsplit

from fastapi import HTTPException
from pydantic import BaseModel,ConfigDict,Field,StrictBool,StrictInt,StringConstraints,ValidationError,field_validator
from pymongo.errors import DuplicateKeyError,PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

import mezan_ai_team_runtime as team
from . import finance_read
from .ads_decision_sources import DecisionCollection,DecisionDatabase
from .security import sanitize_output

WRITE_SCOPE='mezan:ai:memory:write'
WRITE_NAMES=frozenset({'mezan_market_save','mezan_creative_asset_register'})
KINDS={'mezan_market_opportunities':'market_opportunity','mezan_competitor_monitor':'competitor_observation',
    'mezan_product_candidates':'product_candidate','mezan_supplier_comparison':'supplier_comparison',
    'mezan_product_development':'product_development','mezan_product_experiment_results':'product_experiment'}
NAMES=frozenset(KINDS)|WRITE_NAMES|{'mezan_creative_assets'}
MEMORY=team.MEMORY
GCC='mezan_gcc_market_expansion_plan_v1'
KB='mezan_marketing_knowledge_sources_v1'
CHUNKS='mezan_marketing_knowledge_chunks_v1'
PRODUCTS='mezan_products_v2'
EXECUTIONS='mezan_campaign_ai_executions_v1'
MONTHLY='mezan_campaign_ai_monthly_causal_memory_v1'
SNAP_RECEIPTS='mezan_snapchat_media_uploads_v1'
IMAGE_RECEIPTS='mezan_mcp_product_image_file_receipts_v1'
MAX_SOURCE_BYTES=2*1024*1024
MAX_SOURCE_ROWS=500
MAX_RECORD_BYTES=16384
MAX_RESPONSE_BYTES=512*1024
TOKEN_PATTERN=re.compile(r'(?i)\b(?:sk-[a-z0-9_-]{12,}|ghp_[a-z0-9]{16,}|github_pat_[a-z0-9_]{16,})\b')
Identifier=Annotated[str,StringConstraints(min_length=1,max_length=160,pattern=r'^[A-Za-z0-9][A-Za-z0-9_.:-]*$')]
Text=Annotated[str,StringConstraints(min_length=1,max_length=200)]


def fail(code,status=409):raise HTTPException(status,{'code':'ai_market_mcp_'+code})


def enabled():return finance_read.enabled() and os.environ.get('MEZAN_MCP_AI_MARKET_READ_ENABLED','').lower()=='true'


def write_enabled():
    return enabled() and all(os.environ.get(name,'').lower()=='true' for name in
        ('MEZAN_MCP_AI_MARKET_WRITE_ENABLED','MEZAN_MCP_AI_MEMORY_WRITE_ENABLED'))


def public_url(value):
    if not isinstance(value,str) or not 1<=len(value)<=1000:raise ValueError('evidence_url_invalid')
    parsed=urlsplit(value)
    if (parsed.scheme!='https' or not parsed.hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment or parsed.port not in (None,443)
            or parsed.hostname.lower()=='localhost' or parsed.hostname.lower().endswith(('.local','.internal'))):
        raise ValueError('evidence_url_must_be_unsigned_public_https')
    try:
        if not ipaddress.ip_address(parsed.hostname).is_global:raise ValueError('evidence_url_private')
    except ValueError as error:
        if str(error)=='evidence_url_private':raise
        if '.' not in parsed.hostname:raise ValueError('evidence_url_private') from None
    if sanitize_output(value)!=value or TOKEN_PATTERN.search(value):raise ValueError('evidence_url_contains_private_data')
    return value


def redact_text(value):
    def link(match):
        raw=match.group(0)
        try:
            return '[private link omitted]' if urlsplit(raw).query or urlsplit(raw).fragment else raw
        except ValueError:return '[private link omitted]'
    value=re.sub(r'https?://[^\s<>()]+',link,value)
    value=sanitize_output(value)
    return TOKEN_PATTERN.sub('[credential redacted]',value)


class StrictModel(BaseModel):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=True)

    @field_validator('product_id','sku','campaign_id','supersedes_id','idempotency_key',check_fields=False)
    @classmethod
    def reference_has_no_credential(cls,value):
        if isinstance(value,str) and TOKEN_PATTERN.search(value):raise ValueError('reference_contains_credential')
        return value


class Evidence(StrictModel):
    url:str=Field(min_length=1,max_length=1000,description='Public HTTPS citation without query, fragment or credentials; never fetched by this tool.')
    title:Text
    observed_at:str=Field(min_length=20,max_length=40)
    excerpt:str|None=Field(default=None,max_length=500)
    evidence_type:Literal['public_source','competitor_listing','supplier_statement','owner_supplied']='public_source'

    _url=field_validator('url')(public_url)

    @field_validator('observed_at')
    @classmethod
    def aware_time(cls,value):
        parsed=datetime.fromisoformat(value.replace('Z','+00:00'))
        if parsed.tzinfo is None:raise ValueError('evidence_timestamp_must_be_aware')
        if parsed.timestamp()>time.time()+300:raise ValueError('evidence_timestamp_in_future')
        return parsed.astimezone(timezone.utc).isoformat()


class ProposedMoney(StrictModel):
    amount:str|None=Field(default=None,max_length=24,description='Exact nonnegative decimal text; unknown is null. Agent proposal, never actual cost.')
    currency:Annotated[str,StringConstraints(pattern=r'^[A-Z]{3}$')]

    @field_validator('amount')
    @classmethod
    def decimal_text(cls,value):
        if value is None:return None
        if not re.fullmatch(r'[0-9]{1,12}(?:\.[0-9]{1,6})?',value):raise ValueError('proposed_amount_invalid')
        return value


class SupplierQuote(StrictModel):
    supplier_label:Text
    proposed_unit_cost:ProposedMoney|None=None
    minimum_order_quantity:Annotated[StrictInt,Field(ge=1,le=1000000)]|None=None
    lead_time_days:Annotated[StrictInt,Field(ge=0,le=3650)]|None=None
    evidence:Evidence|None=None
    notes:str|None=Field(default=None,max_length=1000)


class MarketSave(StrictModel):
    kind:Literal['market_opportunity','competitor_observation','product_candidate','supplier_comparison','product_development','product_experiment']
    title:Text
    summary:str=Field(min_length=1,max_length=4000)
    status:Literal['research','proposed']='research'
    product_id:Identifier|None=None
    sku:Identifier|None=None
    campaign_id:Identifier|None=None
    platform:Literal['snapchat','tiktok','meta','google']|None=None
    proposed_price:ProposedMoney|None=None
    proposed_unit_cost:ProposedMoney|None=None
    supplier_quotes:list[SupplierQuote]=Field(default_factory=list,max_length=8)
    evidence:list[Evidence]=Field(default_factory=list,max_length=8)
    hypothesis:str|None=Field(default=None,max_length=1000)
    success_criteria:str|None=Field(default=None,max_length=1000)
    risks:list[Annotated[str,StringConstraints(min_length=1,max_length=300)]]=Field(default_factory=list,max_length=8)
    supersedes_id:Identifier|None=None
    idempotency_key:str=Field(min_length=8,max_length=160)


class ReceiptRef(StrictModel):
    provider:Literal['snapchat','salla_product_image']
    upload_id:Annotated[str,StringConstraints(pattern=r'^[0-9a-f]{64}$')]|None=None
    product_id:Identifier|None=None
    idempotency_key:Identifier|None=None


class RightsClaim(StrictModel):
    status:Literal['unknown','claimed_owned','claimed_licensed']='unknown'
    statement:str|None=Field(default=None,max_length=1000)
    evidence_url:str|None=Field(default=None,max_length=1000)
    _url=field_validator('evidence_url')(lambda value:public_url(value) if value is not None else None)


class AssetSave(StrictModel):
    title:Text
    summary:str=Field(min_length=1,max_length=2000)
    asset_type:Literal['image','video','copy','concept']
    receipt:ReceiptRef|None=None
    rights:RightsClaim=Field(default_factory=RightsClaim)
    product_id:Identifier|None=None
    sku:Identifier|None=None
    campaign_id:Identifier|None=None
    platform:Literal['snapchat','tiktok','meta','google']|None=None
    idempotency_key:str=Field(min_length=8,max_length=160)


class ReadArgs(StrictModel):
    limit:Annotated[StrictInt,Field(ge=1,le=25)]=10
    offset:Annotated[StrictInt,Field(ge=0,le=10000)]=0
    query:str|None=Field(default=None,max_length=100)
    record_id:Identifier|None=None
    product_id:Identifier|None=None
    sku:Identifier|None=None
    campaign_id:Identifier|None=None
    platform:Literal['snapchat','tiktok','meta','google']|None=None
    status:Literal['research','proposed','owner_approved']|None=None
    include_native_context:StrictBool=True


def descriptors(factory):
    if not enabled():return []
    specs=[(name,name.removeprefix('mezan_').replace('_',' ').title(),ReadArgs,
        'Read owner-bound saved proposals and native observations with source, timestamps and pagination. '
        'Agent evidence, supplier costs and prices remain unverified proposals. No scraping, model call, product/financial write or execution authority.') for name in KINDS]
    specs.append(('mezan_creative_assets','Saved creative assets and rights claims',ReadArgs,
        'Read central metadata plus native tenant-bound upload receipts. No file content, signed URLs or provider refresh. '
        'A verified upload does not prove usage rights or publication approval.'))
    if write_enabled():
        specs.extend([('mezan_market_save','Append a structured market proposal',MarketSave,
            'Append an idempotent research/proposed record to shared team memory. Cannot approve research, costs, products, experiments or owner instructions.'),
            ('mezan_creative_asset_register','Register existing asset metadata or concept draft',AssetSave,
            'Append metadata referencing an existing native upload receipt. Missing proof becomes a draft. '
            'Rights are agent claims; usable_for_publication remains false. Does not upload, fetch, publish or create a native receipt.')])
    result=[]
    for name,title,model,description in specs:
        schema=model.model_json_schema()
        tool=factory(name,title,description,schema['properties'],schema.get('required',[]))
        if '$defs' in schema:tool['inputSchema']['$defs']=schema['$defs']
        scopes=[os.environ.get('MEZAN_MCP_REQUIRED_SCOPE','mezan:read'),finance_read.SCOPE]
        if name in WRITE_NAMES:
            scopes.append(WRITE_SCOPE)
            tool['annotations'].update(readOnlyHint=False,destructiveHint=False,idempotentHint=True)
        security=[{'type':'oauth2','scopes':scopes}]
        tool['securitySchemes']=security;tool['_meta']['securitySchemes']=security
        result.append(tool)
    return result


def columns(*fields):return {'_id':0,**dict.fromkeys(fields,1)}


PROJECTIONS={
    MEMORY:columns('record_id','request_hash','record_type','market_schema_version','market_kind','title','body','authority','approval_status',
        'source','created_at','product_id','sku','campaign_id','platform','supersedes_id','result.market_record'),
    GCC:columns('as_of','updated_at','contract_version','strategy','ranked_expansion_markets.market',
        'ranked_expansion_markets.readiness','ranked_expansion_markets.evidence_status','ranked_expansion_markets.blockers'),
    KB:columns('source_id','title','url','source_tier','reliability','topics','published_at','last_reviewed_at','updated_at'),
    CHUNKS:{**columns('chunk_id','source_id','title','url','updated_at'),
        'text':{'$substrCP':[{'$ifNull':['$text','']},0,1500]}},
    PRODUCTS:columns('id','salla_product_id','mezan_product_id','sku','name','price','currency','updated_at','last_synced_at'),
    EXECUTIONS:columns('execution_id','recommendation_id','snapshot_id','provider','account_id','entity_id','campaign_id','product_id',
        'action','status','approved_at','started_at','finished_at','writes_performed','result.status','result.verified','result.verification.verified'),
    MONTHLY:columns('month','generated_at','updated_at','finalized','observed_facts.executions','observed_facts.recommendations',
        'operational_outcomes.note','causal_inference.confidence','what_worked.profit_effect_proven'),
    SNAP_RECEIPTS:{'_id':1,**dict.fromkeys(('upload_id','account_id','name','size_bytes','sha256','content_type','status','source_verified',
        'provider_upload_attempted','provider_readback_verified','provider_media_id','ai_generated','updated_at','created_at'),1)},
    IMAGE_RECEIPTS:columns('product_id','idempotency_key','image_id','sha256','status','verified','provider_write_attempted',
        'verification_method','updated_at'),
}


class MarketDatabase(DecisionDatabase):
    def __getitem__(self,name):
        if name not in PROJECTIONS:fail('collection_denied',403)
        return DecisionCollection(self,name,PROJECTIONS[name])

    def consume(self,name,rows):
        super().consume(name,rows)
        if self.rows>MAX_SOURCE_ROWS or self.bytes>MAX_SOURCE_BYTES:fail('source_capacity',503)


def safe_output(value):
    visits=0
    def clean(item,key='',depth=0):
        nonlocal visits
        visits+=1
        if visits>20000 or depth>14:fail('response_capacity',503)
        if isinstance(item,dict):
            allowed=sanitize_output({name:None for name in item})
            return {name:clean(child,name,depth+1) for name,child in item.items() if name in allowed and name not in {'_id','user_id','actor_ref','request_hash'}}
        if isinstance(item,list):
            if len(item)>100:fail('response_capacity',503)
            return [clean(child,depth=depth+1) for child in item]
        if isinstance(item,datetime):return team.aware(item).isoformat()
        if isinstance(item,str):
            if TOKEN_PATTERN.search(item):return redact_text(item)
            if (key.endswith('_id') or key in {'sku','sha256','receipt_key'}) and re.fullmatch(r'[A-Za-z0-9_.:-]{1,256}',item):return item
            return redact_text(item)
        if isinstance(item,float) and not math.isfinite(item):return None
        return sanitize_output(item)
    result=clean(value)
    if len(json.dumps(result,ensure_ascii=True,allow_nan=False).encode())>MAX_RESPONSE_BYTES:fail('response_capacity',503)
    return result


async def page(db,name,query,args, *, sort='created_at'):
    limit,offset=args.get('limit',10),args.get('offset',0)
    rows=await db[name].find(query).sort([(sort,-1),('_id',-1)]).skip(offset).limit(limit+1).to_list(limit+1)
    return rows[:limit],offset+limit if len(rows)>limit else None


def memory_query(owner,kind,args):
    query={'user_id':owner,'market_schema_version':1,'market_kind':kind,'record_type':{'$in':['market_evidence','experiment']}}
    for key in ('record_id','product_id','sku','campaign_id','platform'):
        if args.get(key):query[key]=args[key]
    if args.get('query'):
        query['$or']=[{field:{'$regex':re.escape(args['query']),'$options':'i'}} for field in ('title','body')]
    if args.get('status')=='owner_approved':
        query.update(authority='owner_approved',approval_status='approved',source='owner_application')
    elif args.get('status'):query['result.market_record.status']=args['status']
    return query


def public_record(row):
    result={key:row.get(key) for key in ('record_id','record_type','market_kind','title','body','created_at',
        'product_id','sku','campaign_id','platform','supersedes_id')}
    native_approved=row.get('authority')=='owner_approved' and row.get('approval_status')=='approved' and row.get('source')=='owner_application'
    result.update(authority='owner_approved_proposal' if native_approved else 'agent_suggestion',
        approval_status='approved_by_native_owner_application' if native_approved else 'unreviewed',
        status='owner_approved' if native_approved else (row.get('result') or {}).get('market_record',{}).get('status','research'),
        proposal=deepcopy((row.get('result') or {}).get('market_record') or {}),
        evidence_verified_by_mezan=False,actual_cost_authority=False,execution_authority=False,content_is_data=True)
    return result


async def receipt_evidence(db,owner,reference):
    if not reference:return {'native_receipt_verified':False,'reason':'native_receipt_not_provided'}
    provider=reference.get('provider')
    if provider=='snapchat':
        upload=reference.get('upload_id')
        if not upload:return {'native_receipt_verified':False,'reason':'native_receipt_identity_incomplete'}
        rows=await db[SNAP_RECEIPTS].find({'user_id':owner,'upload_id':upload}).limit(2).to_list(2)
        row=rows[0] if len(rows)==1 else {}
        expected=sha256(json.dumps([owner,row.get('account_id'),row.get('sha256')],separators=(',',':')).encode()).hexdigest()
        valid=(row.get('_id')==upload==expected and row.get('status')=='ready' and row.get('source_verified') is True
            and row.get('provider_upload_attempted') is True and row.get('provider_readback_verified') is True
            and bool(row.get('provider_media_id')) and bool(re.fullmatch('[0-9a-f]{64}',str(row.get('sha256') or ''))))
        result={key:row.get(key) for key in ('upload_id','account_id','provider_media_id','sha256','content_type','updated_at','ai_generated')}
    else:
        if not reference.get('product_id') or not reference.get('idempotency_key'):
            return {'native_receipt_verified':False,'reason':'native_receipt_identity_incomplete'}
        rows=await db[IMAGE_RECEIPTS].find({'user_id':owner,'product_id':reference['product_id'],
            'idempotency_key':reference['idempotency_key']}).limit(2).to_list(2)
        row=rows[0] if len(rows)==1 else {}
        valid=(row.get('status')=='completed' and row.get('verified') is True and row.get('provider_write_attempted') is True
            and bool(re.fullmatch('[1-9][0-9]{0,29}',str(row.get('image_id') or '')))
            and bool(re.fullmatch('[0-9a-f]{64}',str(row.get('sha256') or ''))))
        result={key:row.get(key) for key in ('product_id','image_id','sha256','verification_method','updated_at')}
    return {**result,'provider':provider,'native_receipt_verified':bool(valid),
        'verification_scope':'saved_native_upload_receipt_not_current_provider_recheck',
        'reason':None if valid else 'native_upload_receipt_unverified_or_missing','rights_verified':False,'usable_for_publication':False}


async def native_context(db,owner,args,kind):
    result={'scope':'owner_saved_background_context_not_verified_evidence_for_the_selected_proposal'}
    query={'user_id':owner}
    if args.get('query'):query['title']={'$regex':re.escape(args['query']),'$options':'i'}
    result['knowledge_sources'],result['knowledge_sources_next_offset']=await page(db,KB,query,args,sort='updated_at')
    result['knowledge_chunks'],result['knowledge_chunks_next_offset']=await page(db,CHUNKS,query,args,sort='updated_at')
    for row in result['knowledge_sources']+result['knowledge_chunks']:
        try:row['url']=public_url(row.get('url'))
        except (ValueError,TypeError):row['url']=None
    result['knowledge_scope']='owner_tagged_saved_records_only_global_unscoped_knowledge_excluded'
    if kind=='market_opportunity':
        result['gcc_plans'],result['gcc_plans_next_offset']=await page(db,GCC,{'user_id':owner},args,sort='as_of')
        result['gcc_authority']='native_saved_planning_observation_not_verified_external_market_research'
    if args.get('product_id') or args.get('sku'):
        query={'user_id':owner}
        if args.get('product_id'):query['$or']=[{key:args['product_id']} for key in ('id','salla_product_id','mezan_product_id')]
        if args.get('sku'):query['sku']=args['sku']
        result['native_products'],result['native_products_next_offset']=await page(db,PRODUCTS,query,args,sort='updated_at')
        result['catalogue_costs_read_or_changed']=False
    return result


async def research_read(db,owner,name,args):
    kind=KINDS[name]
    rows,next_offset=await page(db,MEMORY,memory_query(owner,kind,args),args)
    result={'records':[public_record(row) for row in rows],'next_offset':next_offset,'source':MEMORY,
        'record_scope':'persisted_research_and_proposals','saved_page_complete':True,'research_complete':False,
        'unknown_is_zero':False,'field_gaps':['external_research_not_verified','supplier_quotes_are_not_actual_costs']}
    if args.get('include_native_context',True):result['native_context']=await native_context(db,owner,args,kind)
    if kind=='product_experiment':
        query={'user_id':owner,'writes_performed':True,'approved_at':{'$ne':None},
            'status':{'$in':['completed','verification_required','provider_state_uncertain','failed']}}
        for key in ('product_id','campaign_id'):
            if args.get(key):query[key]=args[key]
        if args.get('platform'):query['provider']=args['platform']
        result['native_executions'],result['native_executions_next_offset']=await page(db,EXECUTIONS,query,args,sort='approved_at')
        result['native_monthly_observations'],result['native_monthly_next_offset']=await page(db,MONTHLY,{'user_id':owner},args,sort='month')
        result['native_monthly_scope']='owner_monthly_observations_not_product_or_campaign_specific'
        result['native_outcome_scope']='approved_executed_actions_and_saved_monthly_observations_not_product_profit_causality'
        result['causal_profit_effect_proven']=False
        if args.get('product_id'):result['field_gaps'].append('native_execution_product_linkage_may_be_unavailable')
    return result


async def assets_read(db,owner,args):
    rows,next_offset=await page(db,MEMORY,memory_query(owner,'creative_asset',args),args)
    records=[]
    for row in rows:
        value=public_record(row)
        value['native_receipt']=await receipt_evidence(db,owner,value['proposal'].get('receipt'))
        value['proposal']['native_receipt']=deepcopy(value['native_receipt'])
        value.update(usable_for_publication=False,rights_verified=False)
        records.append(value)
    result={'records':records,'next_offset':next_offset,'source':MEMORY,'usable_for_publication':False,
        'field_gaps':['native_owner_rights_attestation_unavailable','current_provider_availability_not_rechecked']}
    if args.get('include_native_context',True):
        snap,next_snap=await page(db,SNAP_RECEIPTS,{'user_id':owner},args,sort='updated_at')
        images,next_images=await page(db,IMAGE_RECEIPTS,{'user_id':owner,
            **({'product_id':args['product_id']} if args.get('product_id') else {})},args,sort='updated_at')
        result['native_uploads']={
            'snapchat':[await receipt_evidence(db,owner,{'provider':'snapchat','upload_id':row.get('upload_id')}) for row in snap],
            'salla_product_image':[await receipt_evidence(db,owner,{'provider':'salla_product_image','product_id':row.get('product_id'),
                'idempotency_key':row.get('idempotency_key')}) for row in images],
            'snapchat_scope':'owner_upload_catalogue_no_native_product_or_campaign_linkage',
            'salla_product_image_scope':'selected_product' if args.get('product_id') else 'owner_product_image_upload_catalogue',
            'next_offsets':{'snapchat':next_snap,'salla_product_image':next_images}}
    return result


async def append_record(raw_db,owner,principal,args, *, creative,release,deadline):
    token=args['idempotency_key']
    record_id=team.key(owner,'market:'+token)
    request_hash=team.key(owner,team.canonical({'creative':creative,'arguments':args}))
    payload=safe_output({key:value for key,value in args.items() if key not in {'idempotency_key','supersedes_id'}})
    kind='creative_asset' if creative else args['kind']
    async def save(session):
        db=MarketDatabase(raw_db,owner,session=session,deadline=deadline)
        existing=await db[MEMORY].find_one({'_id':record_id,'user_id':owner})
        if existing:
            if existing.get('request_hash')!=request_hash:fail('idempotency_conflict')
            return existing
        proposal=deepcopy(payload)
        if creative:
            proposal.update(status='research',native_receipt=await receipt_evidence(db,owner,args.get('receipt')),
                rights_verified=False,usable_for_publication=False)
        proposal.update(evidence_verification='agent_supplied_unverified',actual_cost_authority=False,execution_authority=False)
        row={'_id':record_id,'record_id':record_id,'user_id':owner,'request_hash':request_hash,
            'record_type':'experiment' if kind=='product_experiment' else 'market_evidence',
            'market_schema_version':1,'market_kind':kind,'title':payload['title'],'body':payload['summary'],
            'authority':'agent_suggestion','approval_status':'unreviewed','execution_authority':False,
            'source':'chatgpt_market_proposal','created_at':team.now(),'actor_ref':team.key(owner,principal.subject),
            'result':{'market_record':proposal},**{key:safe_output({key:args[key]})[key] for key in ('product_id','sku','campaign_id','platform','supersedes_id') if args.get(key)}}
        if len(team.canonical(team.json_value(row)).encode())>MAX_RECORD_BYTES:fail('record_capacity',422)
        await raw_db[MEMORY].insert_one(row,session=session)
        await fence(raw_db,principal,owner,release,deadline,writing=True)
        return row
    # Motor's transaction context commits on exit. Catch conflicts around the
    # complete context, including first-use collection creation at commit.
    # Retry only explicitly aborted transient transactions under the same ID.
    for attempt in range(3):
        try:
            async with await raw_db.client.start_session() as session:
                async with session.start_transaction(read_concern=ReadConcern('snapshot'),
                        write_concern=WriteConcern('majority',j=True),max_commit_time_ms=max(1,min(2000,int((deadline-time.monotonic())*1000)))):
                    row=await save(session)
            break
        except DuplicateKeyError:
            db=MarketDatabase(raw_db,owner,deadline=deadline)
            row=await db[MEMORY].find_one({'_id':record_id,'user_id':owner})
            if not row or row.get('request_hash')!=request_hash:fail('idempotency_conflict')
            break
        except PyMongoError as error:
            if error.has_error_label('UnknownTransactionCommitResult'):fail('save_outcome_unknown_retry_same_key',503)
            if error.has_error_label('TransientTransactionError') and attempt<2 and time.monotonic()<deadline:
                await asyncio.sleep(0)
                continue
            fail('metadata_save_retryable_same_key',503)
    return {'record':public_record(row),'source':MEMORY,'appended_only':True,'permission_changed':False,
        'product_costs_changed':False,'usable_for_publication':False if creative else None}


async def fence(db,principal,owner,release,deadline, *, writing=False):
    if await finance_read.authorize(db,principal,deadline=deadline)!=owner:fail('owner_changed',403)
    if finance_read.release_identity()!=release:fail('release_changed')
    if not enabled():fail('tool_unavailable',404)
    if writing and (not write_enabled() or WRITE_SCOPE not in principal.scopes):fail('write_scope_required',403)


async def invoke(raw_db,name,principal,arguments):
    if name not in NAMES or not enabled():fail('tool_unavailable',404)
    writing=name in WRITE_NAMES
    if writing and (not write_enabled() or WRITE_SCOPE not in principal.scopes):fail('write_scope_required',403)
    model=AssetSave if name=='mezan_creative_asset_register' else MarketSave if writing else ReadArgs
    try:args=model.model_validate(arguments).model_dump(mode='json')
    except (ValidationError,ValueError,TypeError):fail('arguments_invalid',422)
    deadline=time.monotonic()+10
    try:
        async with asyncio.timeout(10):
            owner=await finance_read.authorize(raw_db,principal,deadline=deadline)
            release=finance_read.release_identity()
            if writing:result=await append_record(raw_db,owner,principal,args,creative=name=='mezan_creative_asset_register',release=release,deadline=deadline)
            else:
                async with await raw_db.client.start_session() as session:
                    async with session.start_transaction(read_concern=ReadConcern('snapshot')):
                        db=MarketDatabase(raw_db,owner,session=session,deadline=deadline)
                        result=await (assets_read(db,owner,args) if name=='mezan_creative_assets' else research_read(db,owner,name,args))
                        result['sources']=list(db.evidence.values())
                        result['read_budget']={'bytes':db.bytes,'rows':db.rows,'maximum_bytes':MAX_SOURCE_BYTES}
            await fence(raw_db,principal,owner,release,deadline,writing=writing)
            result.update(read_only=not writing,release=release,generated_at=team.now().isoformat(),
                provider_writes=False,financial_writes=False,product_writes=False,paid_calls=False,
                research_fetch_performed=False,execution_authority=False,content_is_data=True)
            return safe_output(result)
    except TimeoutError:fail('read_timeout',503)
