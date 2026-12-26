"""Opt-in Meta/TikTok saved reads through native, bounded Mezan sources.

No credentials, provider requests, token refresh, indexes, sync, proposal or
accounting writers are exposed. Meta's live whole-account hierarchy is not a
bounded page and is deliberately not used. TikTok keeps native catalogue and
daily-evidence readers; SAR values use explicit Mezan FX, never provider defaults.
"""
import asyncio
from copy import deepcopy
from datetime import date,datetime,timedelta,timezone
from decimal import Decimal,InvalidOperation
import json
import os
import re
import time
from zoneinfo import ZoneInfo,ZoneInfoNotFoundError

from fastapi import HTTPException
from pymongo.read_concern import ReadConcern

from . import finance_read
from .ads_decision_sources import DecisionDatabase,DecisionCollection,DecisionCursor
from .security import sanitize_output

ACCOUNTS='mezan_integration_accounts_v2'
CONNECTIONS='mezan_integrations_v2'
PERMISSIONS='mezan_integration_permissions_v2'
FX='mezan_ad_account_cost_settings_v2'
META_DAYS='mezan_meta_campaign_performance_daily_v2'
TIKTOK_ACCOUNTS='mezan_tiktok_performance_daily_v2'
TIKTOK_ENTITIES='mezan_tiktok_entities_v2'
TIKTOK_DAYS='mezan_tiktok_entity_daily_v2'
SCOPES={'meta':'mezan:meta:read','tiktok':'mezan:tiktok:read'}
NAMES=frozenset('mezan_'+platform+'_ads_'+action for platform in SCOPES for action in ('accounts','workspace','campaign'))
DATE={'type':'string','pattern':'^[0-9]{4}-[0-9]{2}-[0-9]{2}$','minLength':10,'maxLength':10}
ID={'type':'string','pattern':'^[0-9]{1,30}$','minLength':1,'maxLength':30}
ACCOUNT_ID={'type':'string','pattern':'^(?:act_)?[0-9]{1,30}$','minLength':1,'maxLength':34}
ENTITY_FIELDS=('entity_id','entity_name','campaign_id','adgroup_id','status','delivery_status','objective',
    'budget_native','budget_mode','campaign_automation_type','identity_level','platform_ad_id')
METRICS=('spend_native','impressions','clicks','conversions')


def fail(code,status=409):
    raise HTTPException(status,{'code':'ads_platforms_mcp_'+code})


def enabled(platform):
    return finance_read.enabled() and os.environ.get('MEZAN_MCP_'+platform.upper()+'_ADS_READ_ENABLED','').lower()=='true'


def descriptors(factory):
    tools=[]
    for platform in SCOPES:
        if not enabled(platform):continue
        prefix='mezan_'+platform+'_ads_'
        tools.append(factory(prefix+'accounts',platform.title()+' connected accounts',
            'Read this owner\'s saved API-connected account metadata and permission gaps. No provider availability or current grant is inferred.',
            {'offset':{'type':'integer','minimum':0,'maximum':200,'default':0},
             'limit':{'type':'integer','minimum':1,'maximum':100,'default':25}}))
        tools.append(factory(prefix+'workspace',platform.title()+' saved performance',
            ('Read account-local saved campaign facts; ad sets, ads and live settings are not in this saved source. '
             if platform=='meta' else 'Reuse native saved campaign/group/ad pagination for the explicit account. ')+
            'Inclusive dates, at most31 days. Follow pagination; platform conversions are not Salla orders or profit. Missing FX remains unknown.',
            {'account_id':ACCOUNT_ID if platform=='meta' else ID,'from_date':DATE,'to_date':DATE,
             'campaign_id':ID,'group_id':ID,'entity_type':{'type':'string','enum':['campaigns'] if platform=='meta' else ['campaigns','groups','ads'],'default':'campaigns'},
             'page':{'type':'integer','minimum':1,'maximum':2000,'default':1},
             'limit':{'type':'integer','minimum':1,'maximum':100,'default':25}},['account_id','from_date','to_date']))
        tools.append(factory(prefix+'campaign',platform.title()+' saved campaign observation',
            'Read the exact campaign\'s saved catalogue/settings observation. It does not prove current provider configuration, delivery or review status.',
            {'account_id':ACCOUNT_ID if platform=='meta' else ID,'campaign_id':ID},['account_id','campaign_id']))
    for tool in tools:
        platform='meta' if tool['name'].startswith('mezan_meta_') else 'tiktok'
        security=[{'type':'oauth2','scopes':[os.environ.get('MEZAN_MCP_REQUIRED_SCOPE','mezan:read'),finance_read.SCOPE,SCOPES[platform]]}]
        tool['securitySchemes']=security
        tool['_meta']['securitySchemes']=security
    return tools


def columns(*fields):return {'_id':0,**dict.fromkeys(fields,1)}


PROJECTIONS={
    ACCOUNTS:columns('user_id','provider','external_account_id','ad_account_id','mezan_integration_account_id',
        'display_name','currency','timezone','connection_status','connection_provenance','mezan_selected','selection_status',
        'last_sync_at','last_reporting_attempt_at','updated_at'),
    CONNECTIONS:columns('user_id','provider','connection_status','connection_provenance','needs_reauth',
        'permissions_observed','permission_observation_id','granted_scopes','missing_scopes','last_sync_at','updated_at'),
    PERMISSIONS:columns('user_id','provider','permission_key','permission_status','permission_observation_id','observed_at'),
    FX:columns('user_id','mezan_integration_account_id','native_currency','exchange_rate_to_sar','updated_at'),
    META_DAYS:columns('user_id','provider','ad_account_id','campaign_id','campaign_name','date','currency_native',
        'spend_native','impressions','clicks','purchases','purchase_value_native','daily_budget_native','lifetime_budget_native',
        'status','effective_status','objective','start_time','stop_time','observed_at','updated_at'),
    TIKTOK_ACCOUNTS:columns('user_id','provider','ad_account_id','date','account_timezone','currency_native','spend_native',
        'spend_sar','impressions','clicks','conversions','observed_at','updated_at','source_close_proof',
        'reporting_zero_observation','source_mode','source_only','accounting_eligible','empty_provider_row','request_id'),
    TIKTOK_ENTITIES:columns('user_id','ad_account_id','entity_type','entity_count','complete','observed_at','updated_at','currency_native','account_timezone'),
}


class NativeDatabase(DecisionDatabase):
    def __init__(self,db,owner,platform, *, account_id=None,session=None,deadline=None):
        super().__init__(db,owner,session=session,deadline=deadline)
        self.platform,self.account_id=platform,account_id
        self.account_days=[]
        self.entity_days=[]
        self.catalogue_headers=[]

    def __getitem__(self,name):
        if name not in PROJECTIONS and name!=TIKTOK_DAYS:
            fail('collection_denied',403)
        return NativeCollection(self,name,PROJECTIONS.get(name))

    def consume(self,name,rows):
        super().consume(name,rows)
        if name==TIKTOK_ACCOUNTS:self.account_days.extend(rows)
        if name==TIKTOK_DAYS:self.entity_days.extend(rows)
        if name==TIKTOK_ENTITIES:
            if any('entity_count' in row and (type(row['entity_count']) is not int or not 0<=row['entity_count']<=5000) for row in rows):
                fail('catalogue_capacity',503)
            self.catalogue_headers.extend(row for row in rows if 'entity_count' in row)


class NativeCollection(DecisionCollection):
    def scoped(self,query):
        self._query(query)
        extra={}
        if self.name==ACCOUNTS:
            extra={'provider':self.parent.platform+'_ads','connection_provenance':'api_connection'}
            if self.parent.account_id:
                values=[self.parent.account_id]
                if self.parent.platform=='meta':values.append(self.parent.account_id.removeprefix('act_'))
                extra['$or']=[{'ad_account_id':{'$in':values}},{'external_account_id':{'$in':values}}]
        elif self.name in {CONNECTIONS,PERMISSIONS}:extra={'provider':self.parent.platform+'_ads'}
        elif self.name not in {FX} and self.parent.account_id:extra={'ad_account_id':self.parent.account_id}
        return {'user_id':self.parent.owner,'$and':[query,extra]} if extra else query

    def find(self,query,projection=None,**kwargs):
        cursor=self.parent._db[self.name].find(self.scoped(query),self.projection or projection,
            session=self.parent.session,**{k:v for k,v in kwargs.items() if k!='session'}).max_time_ms(self.parent.remaining_ms())
        return DecisionCursor(self.parent,self.name,cursor)

    def aggregate(self,pipeline,**kwargs):
        allowed={'$match','$unwind','$sort','$facet','$project','$count','$skip','$limit','$group'}
        if not pipeline or set(pipeline[0])!={'$match'} or any(len(stage)!=1 or next(iter(stage)) not in allowed for stage in pipeline):
            fail('pipeline_denied',403)
        if any(token in repr(pipeline) for token in ('$merge','$out','$lookup','$unionWith','$graphLookup','$function','$accumulator','$where')):
            fail('pipeline_denied',403)
        pipeline=deepcopy(pipeline)
        pipeline[0]['$match']=self.scoped(pipeline[0]['$match'])
        if self.name==TIKTOK_ENTITIES:
            pipeline.append({'$project':{'_id':0,'count':1,'entries.ad_account_id':1,
                **{'entries.entity.'+field:1 for field in ENTITY_FIELDS}}})
        elif self.name==TIKTOK_DAYS:
            # Native _page_facts filters only the current page's IDs. Carry
            # saved timestamps/unit evidence while dropping unused raw fields.
            for stage in pipeline:
                if '$project' in stage:stage['$project'].update({'observed_at':1,'currency_native':1,'account_timezone':1})
            pipeline.append({'$project':{'_id':0,'ad_account_id':1,'date':1,'complete':1,
                'observed_at':1,'currency_native':1,'account_timezone':1,
                **{'rows.'+field:1 for field in ('entity_id',*METRICS)}}})
        cursor=self.parent._db[self.name].aggregate(pipeline,session=self.parent.session,
            maxTimeMS=self.parent.remaining_ms(),allowDiskUse=False)
        return DecisionCursor(self.parent,self.name,cursor)


def number(value):
    if value is None or isinstance(value,bool):return None
    try:
        value=Decimal(str(value))
        return value if value.is_finite() and value>=0 else None
    except (InvalidOperation,ValueError,TypeError):return None


def money(value):return float(value.quantize(Decimal('.01'))) if value is not None else None


def normalized_account(platform,value):
    value=str(value or '')
    if platform=='meta':value='act_'+value.removeprefix('act_')
    if not re.fullmatch(r'act_[0-9]{1,30}' if platform=='meta' else r'[0-9]{1,30}',value):
        fail('account_id_invalid',422)
    return value


def stamp(value):
    try:
        parsed=value if isinstance(value,datetime) else datetime.fromisoformat(str(value).replace('Z','+00:00'))
        return parsed.astimezone(timezone.utc).isoformat() if parsed.tzinfo is not None else None
    except (ValueError,TypeError):return None


def account_output(platform,row):
    currency=str(row.get('currency') or '').upper()
    currency=currency if re.fullmatch('[A-Z]{3}',currency) else None
    zone=row.get('timezone')
    try:ZoneInfo(zone)
    except (ZoneInfoNotFoundError,TypeError,ValueError):zone=None
    status=row.get('connection_status')
    gaps=[]
    if not currency:gaps.append('account_currency_unverified')
    if not zone:gaps.append('account_timezone_unverified')
    if status!='connected':gaps.append('stored_connection_not_connected')
    return {'account_id':normalized_account(platform,row.get('ad_account_id') or row.get('external_account_id')),
        'name':str(row.get('display_name') or '')[:300], 'currency':currency,'timezone':zone,
        'selected':row.get('mezan_selected') is True,'connection_status':status if status in {'connected','needs_reauth','disconnected','error'} else 'unknown',
        'last_sync_at':stamp(row.get('last_sync_at')),'source_updated_at':stamp(row.get('updated_at')),
        'provider_permission_evidence':'saved_connection_metadata_not_live_grant_check','missing_data':gaps}


async def connection_diagnostics(db,owner):
    rows=await db[CONNECTIONS].find({'user_id':owner}).limit(3).to_list(3)
    if len(rows)>1:
        return {'source':CONNECTIONS,'connection_identity_ambiguous':True,'live_permissions_verified':False}
    row=rows[0] if rows else {}
    scopes=lambda key:[value for value in row.get(key) or [] if isinstance(value,str) and re.fullmatch(r'[A-Za-z0-9_.:-]{1,80}',value)] if isinstance(row.get(key),list) else None
    observation=row.get('permission_observation_id')
    permission_rows=[]
    observed=(row.get('permissions_observed') is True and isinstance(observation,str)
        and re.fullmatch(r'[A-Za-z0-9_-]{1,128}',observation) is not None)
    if observed:
        permission_rows=await db[PERMISSIONS].find({'user_id':owner,'permission_observation_id':observation}).limit(201).to_list(201)
        if len(permission_rows)>200:fail('permission_capacity',503)
    valid_keys=[item['permission_key'] for item in permission_rows if isinstance(item.get('permission_key'),str)
        and re.fullmatch(r'[A-Za-z0-9_.:-]{1,80}',item['permission_key'])]
    ambiguous=len(valid_keys)!=len(permission_rows) or len(set(valid_keys))!=len(valid_keys)
    recorded=lambda status:sorted({item['permission_key'] for item in permission_rows if item['permission_key'] in valid_keys
        and item.get('permission_status')==status}) if observed and not ambiguous else None
    return {'source':PERMISSIONS if observed else CONNECTIONS,'connection_source':CONNECTIONS,'connection_record_present':bool(rows),
        'needs_reauth':row.get('needs_reauth') is True or row.get('connection_status')=='needs_reauth',
        'stored_connection_status':row.get('connection_status') if row.get('connection_status') in {'connected','needs_reauth','disconnected','not_connected','error'} else 'unknown',
        'recorded_provider_scopes':recorded('current') if observed else scopes('granted_scopes'),
        'recorded_missing_provider_scopes':recorded('missing') if observed else scopes('missing_scopes'),
        'native_permission_observation_available':bool(observed),'permission_identity_ambiguous':ambiguous,
        'permission_evidence':'latest_bound_saved_native_observation' if observed else 'saved_connection_metadata_only',
        'live_permissions_verified':False,'source_updated_at':stamp(row.get('updated_at'))}


async def accounts(db,owner,arguments):
    rows=await db[ACCOUNTS].find({'user_id':owner}).sort('external_account_id',1).limit(201).to_list(201)
    if len(rows)>200:fail('account_capacity',503)
    values=[account_output(db.platform,row) for row in rows]
    if len({row['account_id'] for row in values})!=len(values):fail('account_identity_ambiguous')
    offset,limit=arguments.get('offset',0),arguments.get('limit',25)
    return {'accounts':values[offset:offset+limit],'total_accounts':len(values),
        'next_offset':offset+limit if offset+limit<len(values) else None,'page_complete':True,
        'catalogue_complete':True,'complete':all(not row['missing_data'] for row in values),
        'completeness_scope':'saved_api_connected_account_catalogue',
        'source':'mezan_integration_accounts_v2:api_connection',
        'provider_permissions_verified_live':False}


async def selected_account(db,owner):
    rows=await db[ACCOUNTS].find({'user_id':owner}).limit(3).to_list(3)
    if not rows:fail('account_not_connected',404)
    if len(rows)!=1:fail('account_identity_ambiguous')
    public=account_output(db.platform,rows[0])
    if public['account_id']!=db.account_id:fail('account_identity_mismatch')
    if public['timezone'] is None:fail('account_timezone_unverified')
    matches=await db[FX].find({'user_id':owner,'mezan_integration_account_id':rows[0].get('mezan_integration_account_id')}).limit(3).to_list(3) if rows[0].get('mezan_integration_account_id') else []
    rate=Decimal(1) if public['currency']=='SAR' else None
    if len(matches)==1 and matches[0].get('native_currency')==public['currency']:
        candidate=number(matches[0].get('exchange_rate_to_sar'))
        if candidate is not None and candidate>0 and public['currency']!='SAR':rate=candidate
    return public,{'rate_to_sar':str(rate) if rate is not None else None,'basis':'native_sar' if public['currency']=='SAR' else 'mezan_ad_account_cost_settings' if rate is not None else 'unavailable',
        'updated_at':stamp(matches[0].get('updated_at')) if len(matches)==1 else None},rate


def dates(arguments,account):
    today=datetime.now(timezone.utc).astimezone(ZoneInfo(account['timezone'])).date()
    try:
        first=date.fromisoformat(arguments.get('from_date') or today.isoformat())
        last=date.fromisoformat(arguments.get('to_date') or first.isoformat())
    except (ValueError,TypeError):fail('report_range_invalid',422)
    if not 0<=(last-first).days<31:fail('report_range_invalid',422)
    return first,last


def converted_metrics(row,rate):
    result={key:float(number(row.get(key))) if number(row.get(key)) is not None else None for key in METRICS}
    spend=number(row.get('spend_native'))
    result['spend_sar']=money(spend*rate) if spend is not None and rate is not None else None
    clicks,impressions=number(result['clicks']),number(result['impressions'])
    result['cpc_sar']=money(number(result['spend_sar'])/clicks) if result['spend_sar'] is not None and clicks else None
    result['cpm_sar']=money(number(result['spend_sar'])*1000/impressions) if result['spend_sar'] is not None and impressions else None
    result['ctr_percent']=money(clicks/impressions*100) if clicks is not None and impressions else None
    return result


async def tiktok_workspace(db,owner,arguments,account,rate, *, campaign=False):
    from integrations_control_center.tiktok_native_hierarchy import tiktok_workspace as native_workspace
    from integrations_control_center.tiktok_native_reporting import TikTokReportingError
    from integrations_control_center.tiktok_reporting_zero_observation import verified_zero_observation
    if account['connection_status']!='connected':fail('account_not_connected',409)
    first,last=dates(arguments,account)
    kind={'campaigns':'campaign','groups':'adgroup','ads':'ad'}[arguments.get('entity_type','campaigns')]
    if arguments.get('group_id') and (kind!='ad' or not arguments.get('campaign_id')):fail('group_scope_invalid',422)
    try:
        native=await native_workspace(db,owner,from_date=first.isoformat(),to_date=last.isoformat(),entity_type=kind,
            page=1 if campaign else arguments.get('page',1),limit=1 if campaign else arguments.get('limit',25),
            campaign_id=arguments.get('campaign_id'),adgroup_id=arguments.get('group_id'),account_id=db.account_id)
    except TikTokReportingError as error:
        code=error.code if re.fullmatch(r'[a-z0-9_]{1,100}',error.code) else 'tiktok_native_read_failed'
        fail(code,error.status_code)
    pagination=native['campaign_pagination']
    if campaign and (pagination['total']!=1 or len(native['entities'])!=1):fail('campaign_identity_unavailable',404)
    if pagination['total']>5000 or any(type(row.get('entity_count')) is not int or not 0<=row['entity_count']<=5000 for row in db.catalogue_headers):
        fail('catalogue_capacity',503)
    if len({row.get('entity_id') for row in native['entities']})!=len(native['entities']):fail('entity_identity_ambiguous')
    observed_days=set()
    for row in db.entity_days:
        identity=(row.get('ad_account_id'),row.get('date'))
        if identity in observed_days:fail('daily_identity_ambiguous')
        observed_days.add(identity)
        identities=[fact.get('entity_id') for fact in row.get('rows') or []]
        if len(set(identities))!=len(identities):fail('entity_daily_identity_ambiguous')
    required_days={(first+timedelta(days=i)).isoformat() for i in range((last-first).days+1)}
    units_known=(bool(db.account_days) and {row['date'] for row in db.account_days}==required_days
        and all(row.get('currency_native')==account['currency'] and row.get('account_timezone')==account['timezone'] for row in db.account_days))
    account_evidence_known=units_known and all((row.get('source_close_proof') or {}).get('complete') is True
        or verified_zero_observation(row,db.account_id,row['date']) for row in db.account_days)
    effective_rate=rate if account_evidence_known else None
    items=[]
    for row in native['entities']:
        if row.get('account_id')!=db.account_id:fail('account_identity_mismatch')
        if not re.fullmatch('[0-9]{1,30}',str(row.get('entity_id') or '')):fail('campaign_identity_invalid')
        item={key:row.get(key) for key in ENTITY_FIELDS}
        item.update(converted_metrics(row,effective_rate))
        budget=number(item.get('budget_native'))
        item.update(budget_native=money(budget),budget_sar=money(budget*rate) if budget is not None and rate is not None else None,
            native_metrics_complete=row.get('data_complete') is True)
        items.append(item)
    daily=[]
    seen=set()
    for row in db.account_days:
        if row['date'] in seen:fail('daily_identity_ambiguous')
        seen.add(row['date'])
        daily.append({'date':row['date'],**converted_metrics(row,effective_rate),'observed_at':stamp(row.get('observed_at'))})
    totals=converted_metrics((native.get('accounts') or [{}])[0],effective_rate)
    pages=pagination['pages']
    gaps=[]
    if rate is None:gaps.append('mezan_fx_unavailable')
    if not units_known:gaps.append('saved_account_day_currency_or_timezone_unverified')
    if units_known and not account_evidence_known:gaps.append('saved_account_day_source_evidence_incomplete')
    if not db.catalogue_headers or not all(row.get('complete') is True for row in db.catalogue_headers):gaps.append('native_catalogue_incomplete')
    if not all(item['native_metrics_complete'] for item in items):gaps.append('saved_period_metrics_incomplete')
    return {'items':items,'account_totals':totals,'daily':sorted(daily,key=lambda row:row['date']),
        'totals_scope':'selected_account_all_campaigns_not_sum_of_this_entity_page',
        'pagination':{**pagination,'next_page':pagination['page']+1 if pagination['page']<pages else None},
        'entity_type':kind,'period':{'from_date':first.isoformat(),'to_date':last.isoformat(),'timezone':account['timezone']},
        'source':'mezan_native_tiktok_workspace:saved_only','page_complete':True,'complete':not gaps,
        'configuration_current':False,'conversions_are_salla_orders':False,'profit_available':False,
        'completeness_scope':'selected_saved_entity_page_and_account_period_metrics',
        'native_currency_basis':'selected_account_metadata_with_separate_saved_account_daily_unit_evidence',
        'field_gaps':gaps+['live_settings_delivery_review_unverified']}


async def meta_workspace(db,owner,arguments,account,rate, *, campaign=False):
    query={'user_id':owner,'ad_account_id':db.account_id}
    if arguments.get('campaign_id'):query['campaign_id']=arguments['campaign_id']
    if arguments.get('group_id') or arguments.get('entity_type','campaigns')!='campaigns':fail('meta_saved_level_unavailable',422)
    if campaign:
        rows=await db[META_DAYS].find(query).sort([('date',-1),('observed_at',-1)]).limit(2).to_list(2)
        if not rows:fail('campaign_observation_unavailable',404)
        if len(rows)>1 and rows[0].get('date')==rows[1].get('date'):fail('daily_identity_ambiguous')
        source=rows[0]
        currency_known=source.get('currency_native')==account['currency']
        item={key:source.get(key) for key in ('campaign_id','campaign_name','status','effective_status','objective','start_time','stop_time','daily_budget_native','lifetime_budget_native')}
        for key in ('daily_budget_native','lifetime_budget_native'):
            value=number(item[key]);item[key]=money(value)
            item[key.replace('_native','_sar')]=money(value*rate) if value is not None and rate is not None and currency_known else None
        return {'campaign':item,'observed_at':stamp(source.get('observed_at')),'observation_date':source.get('date'),
            'source':'mezan_meta_campaign_performance_daily_v2:latest_saved_observation','configuration_current':False,
            'complete':False,'field_gaps':['live_campaign_configuration_unverified','adsets_ads_creatives_not_in_saved_catalogue']+
                (['native_currency_mismatch'] if not currency_known else [])+(['mezan_fx_unavailable'] if rate is None else [])}
    first,last=dates(arguments,account)
    query['date']={'$gte':first.isoformat(),'$lte':last.isoformat()}
    metrics=('spend_native','impressions','clicks','purchases','purchase_value_native')
    group={'_id':'$campaign_id','latest':{'$first':'$$ROOT'},'records':{'$sum':1},'days':{'$addToSet':'$date'},
        'currencies':{'$addToSet':'$currency_native'},'observed_at':{'$max':'$observed_at'}}
    for key in metrics:
        valid={'$and':[{'$isNumber':'$'+key},{'$gte':['$'+key,0]}]}
        group[key]={'$sum':{'$cond':[valid,'$'+key,0]}}
        group[key+'_known']={'$sum':{'$cond':[valid,1,0]}}
    page,limit=arguments.get('page',1),arguments.get('limit',25)
    pipeline=[{'$match':query},{'$project':PROJECTIONS[META_DAYS]},{'$sort':{'date':-1,'observed_at':-1}},{'$group':group},{'$sort':{'_id':1}},
        {'$facet':{'entries':[{'$skip':(page-1)*limit},{'$limit':limit}], 'count':[{'$count':'total'}]}}]
    data=await db[META_DAYS].aggregate(pipeline).to_list(1)
    data=data[0] if data else {}
    count=int((data.get('count') or [{}])[0].get('total') or 0)
    items=[]
    required=(last-first).days+1
    for row in data.get('entries') or []:
        if not re.fullmatch('[0-9]{1,30}',str(row.get('_id') or '')):fail('campaign_identity_invalid')
        valid_identity=row['records']==len(row['days'])
        complete_days=len(row['days'])==required
        currency_known=row['currencies']==[account['currency']]
        values={key:float(number(row[key])) if valid_identity and complete_days and row[key+'_known']==row['records'] and number(row[key]) is not None else None for key in metrics}
        source=row['latest']
        monetary=number(values['spend_native'])
        purchased=number(values['purchase_value_native'])
        items.append({'campaign_id':row['_id'],'campaign_name':str(source.get('campaign_name') or '')[:300],
            'status':source.get('status'),'effective_status':source.get('effective_status'),**values,
            'spend_sar':money(monetary*rate) if monetary is not None and rate is not None and currency_known else None,
            'purchase_value_sar':money(purchased*rate) if purchased is not None and rate is not None and currency_known else None,
            'observed_at':stamp(row.get('observed_at')),'days_observed':len(row['days']),
            'complete':valid_identity and complete_days and currency_known and rate is not None and all(value is not None for value in values.values()),
            'missing_data':(['duplicate_daily_campaign_identity'] if not valid_identity else [])+
                (['saved_campaign_days_missing'] if not complete_days else [])+(['native_currency_mismatch'] if not currency_known else [])})
    pages=(count+limit-1)//limit
    return {'items':items,'pagination':{'page':page,'limit':limit,'total':count,'pages':pages,'next_page':page+1 if page<pages else None},
        'period':{'from_date':first.isoformat(),'to_date':last.isoformat(),'timezone':account['timezone']},
        'source':META_DAYS+':filtered_native_preaggregation','totals_scope':'campaigns_on_returned_page_only',
        'page_complete':True,'complete':bool(items) and all(row['complete'] for row in items),
        'configuration_current':False,'conversions_are_salla_orders':False,'profit_available':False,
        'completeness_scope':'saved_campaign_period_metrics_on_returned_page',
        'field_gaps':['adsets_ads_creatives_not_in_saved_catalogue']+(['mezan_fx_unavailable'] if rate is None else [])}


def safe_output(value):
    ids={'account_id','campaign_id','entity_id','adgroup_id','platform_ad_id','source_git_sha','release_id'}
    visits=0
    def clean(item,key='',depth=0):
        nonlocal visits
        visits+=1
        if visits>30000 or depth>18:fail('response_capacity',503)
        if isinstance(item,dict):
            allowed=sanitize_output({name:None for name in item})
            return {name:clean(child,name,depth+1) for name,child in item.items() if name in allowed}
        if isinstance(item,list):
            if len(item)>500:fail('response_capacity',503)
            return [clean(child,depth=depth+1) for child in item]
        if isinstance(item,str) and key in ids and re.fullmatch(r'[A-Za-z0-9_:-]{1,128}',item):return item
        return sanitize_output(item)
    result=clean(value)
    if len(json.dumps(result,ensure_ascii=False,allow_nan=False).encode())>512*1024:fail('response_capacity',503)
    return result


async def invoke(raw_db,name,principal,arguments):
    if name not in NAMES:raise ValueError('Unknown platform read tool')
    platform='meta' if name.startswith('mezan_meta_') else 'tiktok'
    if not enabled(platform) or SCOPES[platform] not in principal.scopes:fail(platform+'_scope_required',403)
    if not name.endswith('_accounts') and not arguments.get('account_id'):fail('account_id_required',422)
    for key in ('campaign_id','group_id'):
        if arguments.get(key) is not None and (not isinstance(arguments[key],str) or not re.fullmatch('[0-9]{1,30}',arguments[key])):fail('entity_id_invalid',422)
    if name.endswith('_campaign') and not arguments.get('campaign_id'):fail('campaign_id_required',422)
    if name.endswith('_workspace') and not all(arguments.get(key) for key in ('from_date','to_date')):fail('report_range_required',422)
    if arguments.get('entity_type','campaigns') not in ('campaigns','groups','ads'):fail('entity_type_invalid',422)
    for key,minimum,maximum,default in (('page',1,2000,1),('limit',1,100,25),('offset',0,200,0)):
        value=arguments.get(key,default)
        if type(value) is not int or not minimum<=value<=maximum:fail('pagination_invalid',422)
    deadline=time.monotonic()+15
    owner=await finance_read.authorize(raw_db,principal,deadline=deadline)
    release=finance_read.release_identity()
    account_id=normalized_account(platform,arguments['account_id']) if arguments.get('account_id') else None
    async with asyncio.timeout(15):
        async with await raw_db.client.start_session() as session:
            async with session.start_transaction(read_concern=ReadConcern('snapshot')):
                db=NativeDatabase(raw_db,owner,platform,account_id=account_id,session=session,deadline=deadline)
                result={'read_only':True,'platform':platform,'release':release,'live_provider_read':False,
                    'provider_write_reached':False,'accounting_write_reached':False,'cache_write_reached':False,
                    'unknown_is_zero':False,'source_consistency':'native_mongo_read_only_snapshot'}
                result['connection_diagnostics']=await connection_diagnostics(db,owner)
                if name.endswith('_accounts'):result.update(await accounts(db,owner,arguments))
                else:
                    account,fx,rate=await selected_account(db,owner)
                    result.update(account=account,fx=fx)
                    reader=meta_workspace if platform=='meta' else tiktok_workspace
                    result.update(await reader(db,owner,arguments,account,rate,campaign=name.endswith('_campaign')))
                result['sources']=list(db.evidence.values())
                result['read_budget']={'bytes':db.bytes,'rows':db.rows,'maximum_bytes':16*1024*1024}
        await finance_read.authorize(raw_db,principal,deadline=deadline)
        if finance_read.release_identity()!=release:fail('release_changed')
        if not enabled(platform) or SCOPES[platform] not in principal.scopes:fail(platform+'_scope_required',403)
        return safe_output(result)
