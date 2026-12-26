"""Real Mongo native saved platform reads: account, unit and write boundaries."""
from copy import deepcopy
import json
import time

from fastapi import HTTPException
import pytest
import pytest_asyncio

from mezan_mcp import ads_platforms as reads
from mezan_mcp import finance_read
from mezan_mcp.gateway import _tool
from mezan_mcp.security import Principal
from tests.test_google_ads_management import mongo_uri
from tests.test_mezan_mcp_finance_read import h,OWNER,RELEASE,records


META='act_123456789012345'
TIKTOK='987654321098765'
DAYS=['2026-12-01','2026-12-02']
OBSERVED='2026-12-03T01:00:00+00:00'
PERIOD={'from_date':DAYS[0],'to_date':DAYS[-1]}


@pytest_asyncio.fixture
async def platforms(h,monkeypatch):
    monkeypatch.setenv('MEZAN_MCP_META_ADS_READ_ENABLED','true')
    monkeypatch.setenv('MEZAN_MCP_TIKTOK_ADS_READ_ENABLED','true')
    h.identity=Principal(h.identity.subject,OWNER,h.identity.scopes|frozenset(reads.SCOPES.values()))
    accounts=[]
    for platform,account,zone in [('meta',META,'America/New_York'),('tiktok',TIKTOK,'Asia/Riyadh')]:
        accounts.append({'user_id':OWNER,'provider':platform+'_ads','ad_account_id':account,
            'external_account_id':account,'mezan_integration_account_id':platform+'-native',
            'display_name':'Store private@example.test +966555555555','currency':'USD','timezone':zone,
            'connection_status':'connected','connection_provenance':'api_connection','mezan_selected':True,
            'last_sync_at':OBSERVED,'updated_at':OBSERVED,'access_token':'must-never-read'})
    accounts += [{**accounts[0],'user_id':'foreign-owner','display_name':'foreign name'},
        {**accounts[1],'ad_account_id':'999999999999999','external_account_id':'999999999999999',
         'mezan_integration_account_id':'unselected-native','display_name':'Unselected account'}]
    await h.db[reads.ACCOUNTS].insert_many(accounts)
    await h.db[reads.CONNECTIONS].insert_many([{'user_id':OWNER,'provider':platform+'_ads',
        'connection_provenance':'api_connection','connection_status':'connected',
        'granted_scopes':['ads_read','invalid scope with private@example.test'],
        'missing_scopes':['reporting_read'],'updated_at':OBSERVED,'access_token':'credential-secret'} for platform in reads.SCOPES])
    await h.db[reads.FX].insert_many([{'user_id':OWNER,'mezan_integration_account_id':platform+'-native',
        'native_currency':'USD','exchange_rate_to_sar':'4.25','updated_at':OBSERVED} for platform in reads.SCOPES])
    meta=[]
    for campaign in ('201','202','203'):
        for index,day in enumerate(DAYS):
            meta.append({'user_id':OWNER,'provider':'meta_ads','ad_account_id':META,'campaign_id':campaign,
                'campaign_name':'Campaign '+campaign,'date':day,'currency_native':'USD',
                'spend_native':10*(index+1),'impressions':100,'clicks':5,'purchases':2,
                'purchase_value_native':40,'daily_budget_native':10,'lifetime_budget_native':None,
                'status':'ACTIVE','effective_status':'ACTIVE','objective':'OUTCOME_SALES',
                'observed_at':OBSERVED,'updated_at':OBSERVED,'spend_sar':999999,
                'raw_response':{'access_token':'do-not-read','body':'x'*8000}})
    await h.db[reads.META_DAYS].insert_many(meta+[{**meta[0],'user_id':'foreign-owner','spend_native':8000}])
    await h.db[reads.TIKTOK_ACCOUNTS].insert_many([{'user_id':OWNER,'provider':'tiktok_ads',
        'ad_account_id':account,'date':day,'account_timezone':'Asia/Riyadh','currency_native':'USD',
        'spend_native':10*(index+1) if account==TIKTOK else 9000,'spend_sar':999999,
        'impressions':100,'clicks':5,'conversions':2,'observed_at':OBSERVED,'updated_at':OBSERVED,
        'source_close_proof':{'complete':True}} for account in (TIKTOK,'999999999999999') for index,day in enumerate(DAYS)])
    for kind in ('campaign','adgroup','ad'):
        entities=[{'entity_id':str(201+i if kind=='campaign' else 301+i if kind=='adgroup' else 401+i),
            'entity_name':'Saved '+kind+' '+str(i),'campaign_id':str(201+i) if kind=='campaign' else '201',
            'adgroup_id':'301' if kind=='ad' else None,'status':'ENABLE','budget_native':10,
            'raw_response':'x'*4000,'access_token':'entity-secret'} for i in range(100 if kind=='campaign' else 2)]
        await h.db[reads.TIKTOK_ENTITIES].insert_one({'user_id':OWNER,'ad_account_id':TIKTOK,
            'entity_type':kind,'entity_count':len(entities),'entities':entities,'complete':True,'observed_at':OBSERVED})
        await h.db[reads.TIKTOK_DAYS].insert_many([{'user_id':OWNER,'ad_account_id':TIKTOK,
            'entity_type':kind,'date':day,'complete':True,'observed_at':OBSERVED,
            'rows':[{'entity_id':item['entity_id'],'spend_native':10*(index+1),'impressions':100,
                'clicks':5,'conversions':2,'raw_blob':'y'*3000} for item in entities]} for index,day in enumerate(DAYS)])

    def forbidden(*args,**kwargs):
        raise AssertionError('A saved MCP read attempted provider, credential or mutation work')
    import httpx
    import integrations_control_center.tiktok_native_hierarchy as hierarchy
    import integrations_control_center.tiktok_native_reporting as reporting
    monkeypatch.setattr(hierarchy.governor,'peek',lambda:('normal',None))
    monkeypatch.setattr(httpx.AsyncClient,'request',forbidden)
    monkeypatch.setattr(hierarchy,'_credential',forbidden)
    monkeypatch.setattr(reporting,'_credential',forbidden)
    monkeypatch.setattr(reporting,'ensure_tiktok_reporting_indexes',forbidden)
    monkeypatch.setattr(reporting,'run_tiktok_reporting_sync',forbidden)
    return h


async def invoke(h,platform='meta',action='workspace',**arguments):
    if action=='accounts':args=arguments
    else:args={'account_id':META if platform=='meta' else TIKTOK,
        **(PERIOD if action=='workspace' else {'campaign_id':'201'}),**arguments}
    return await reads.invoke(h.db,'mezan_'+platform+'_ads_'+action,h.identity,args)


def code(error):return error.value.detail['code']


def test_opt_in_descriptors_and_provider_scopes(monkeypatch):
    monkeypatch.setenv('MEZAN_MCP_FINANCE_READ_ENABLED','true')
    for platform in reads.SCOPES:monkeypatch.delenv('MEZAN_MCP_'+platform.upper()+'_ADS_READ_ENABLED',raising=False)
    assert reads.descriptors(_tool)==[]
    monkeypatch.setenv('MEZAN_MCP_META_ADS_READ_ENABLED','true')
    monkeypatch.setenv('MEZAN_MCP_TIKTOK_ADS_READ_ENABLED','true')
    tools=reads.descriptors(_tool)
    assert {tool['name'] for tool in tools}==reads.NAMES
    for tool in tools:
        platform='meta' if 'meta' in tool['name'] else 'tiktok'
        assert tool['annotations']['readOnlyHint'] and not tool['annotations']['destructiveHint']
        assert tool['inputSchema']['additionalProperties'] is False
        assert tool['securitySchemes'][0]['scopes']==['mezan:read',finance_read.SCOPE,reads.SCOPES[platform]]
        assert tool['_meta']['securitySchemes']==tool['securitySchemes']


@pytest.mark.asyncio
@pytest.mark.parametrize('platform',['meta','tiktok'])
async def test_finance_scope_alone_cannot_grant_provider_access(platforms,platform,monkeypatch):
    platforms.identity=Principal(platforms.identity.subject,OWNER,frozenset({'mezan:read',finance_read.SCOPE}))
    with pytest.raises(HTTPException) as error:await invoke(platforms,platform,'accounts')
    assert code(error)=='ads_platforms_mcp_'+platform+'_scope_required'
    monkeypatch.setenv('MEZAN_MCP_'+platform.upper()+'_ADS_READ_ENABLED','false')
    assert all(platform not in tool['name'] for tool in reads.descriptors(_tool))


@pytest.mark.asyncio
async def test_accounts_native_metadata_permissions_pagination_and_redaction(platforms):
    before=await records(platforms.db)
    result=await invoke(platforms,'tiktok','accounts',limit=1)
    assert result['total_accounts']==2 and len(result['accounts'])==1 and result['next_offset']==1
    assert result['accounts'][0]['account_id']==TIKTOK
    assert result['accounts'][0]['currency']=='USD' and result['accounts'][0]['timezone']=='Asia/Riyadh'
    assert result['connection_diagnostics']['recorded_missing_provider_scopes']==['reporting_read']
    assert result['connection_diagnostics']['recorded_provider_scopes']==['ads_read']
    assert result['connection_diagnostics']['live_permissions_verified'] is False
    assert result['read_only'] and result['live_provider_read'] is False and result['release']==RELEASE
    assert not any(secret in json.dumps(result) for secret in ('private@example.test','+966555555555','must-never-read','credential-secret','access_token'))
    assert await records(platforms.db)==before


@pytest.mark.asyncio
async def test_permissions_reuse_native_current_observation_without_stale_scope_rows(platforms):
    await platforms.db[reads.CONNECTIONS].update_one({'user_id':OWNER,'provider':'meta_ads'},
        {'$set':{'permissions_observed':True,'permission_observation_id':'current-observation'}})
    await platforms.db[reads.PERMISSIONS].insert_many([{'user_id':OWNER,'provider':'meta_ads',
        'permission_key':key,'permission_status':status,'permission_observation_id':observation,
        'observed_at':OBSERVED,'access_token':'permission-secret'} for key,status,observation in (
            ('ads_read','current','current-observation'),('business_management','missing','current-observation'),
            ('old_write_scope','current','old-observation'))])
    result=await invoke(platforms,'meta','accounts')
    diagnostic=result['connection_diagnostics']
    assert diagnostic['source']==reads.PERMISSIONS
    assert diagnostic['native_permission_observation_available'] and not diagnostic['live_permissions_verified']
    assert diagnostic['recorded_provider_scopes']==['ads_read']
    assert diagnostic['recorded_missing_provider_scopes']==['business_management']
    assert 'old_write_scope' not in json.dumps(result) and 'permission-secret' not in json.dumps(result)


@pytest.mark.asyncio
async def test_duplicate_native_permission_identity_is_reported_as_unknown(platforms):
    await platforms.db[reads.CONNECTIONS].update_one({'user_id':OWNER,'provider':'meta_ads'},
        {'$set':{'permissions_observed':True,'permission_observation_id':'current-observation'}})
    row={'user_id':OWNER,'provider':'meta_ads','permission_key':'ads_read','permission_status':'current',
        'permission_observation_id':'current-observation','observed_at':OBSERVED}
    await platforms.db[reads.PERMISSIONS].insert_many([deepcopy(row),deepcopy(row)])
    result=await invoke(platforms,'meta','accounts')
    assert result['connection_diagnostics']['permission_identity_ambiguous']
    assert result['connection_diagnostics']['recorded_provider_scopes'] is None


@pytest.mark.asyncio
async def test_meta_filtered_saved_campaign_page_uses_approved_native_fx(platforms):
    before=await records(platforms.db)
    result=await invoke(platforms,limit=2)
    assert result['pagination']=={'page':1,'limit':2,'total':3,'pages':2,'next_page':2}
    assert [item['campaign_id'] for item in result['items']]==['201','202']
    assert all(item['spend_native']==30 and item['spend_sar']==127.5 for item in result['items'])
    assert all(item['purchases']==4 and item['purchase_value_sar']==340 for item in result['items'])
    assert result['complete'] and result['period']['timezone']=='America/New_York'
    assert result['fx']['rate_to_sar']=='4.25' and result['totals_scope']=='campaigns_on_returned_page_only'
    assert result['read_budget']['bytes']<20000
    final=await invoke(platforms,limit=2,page=2)
    assert [row['campaign_id'] for row in final['items']]==['203'] and final['pagination']['next_page'] is None
    assert await records(platforms.db)==before


@pytest.mark.asyncio
@pytest.mark.parametrize('problem',['duplicate','missing_day','missing_metric','currency','fx'])
async def test_meta_incomplete_saved_facts_cannot_publish_complete_sar(platforms,problem):
    identity={'user_id':OWNER,'ad_account_id':META,'campaign_id':'201','date':DAYS[0]}
    if problem=='duplicate':
        row=await platforms.db[reads.META_DAYS].find_one(identity)
        row.pop('_id');await platforms.db[reads.META_DAYS].insert_one(row)
    elif problem=='missing_day':await platforms.db[reads.META_DAYS].delete_one(identity)
    elif problem=='missing_metric':await platforms.db[reads.META_DAYS].update_one(identity,{'$unset':{'spend_native':''}})
    elif problem=='currency':await platforms.db[reads.META_DAYS].update_one(identity,{'$set':{'currency_native':'EUR'}})
    else:await platforms.db[reads.FX].delete_many({'user_id':OWNER})
    result=await invoke(platforms,campaign_id='201')
    assert result['complete'] is False and result['items'][0]['spend_sar'] is None
    if problem in ('duplicate','missing_day','missing_metric'):assert result['items'][0]['spend_native'] is None


@pytest.mark.asyncio
async def test_meta_exact_campaign_observation_is_truthfully_saved_and_currency_bound(platforms):
    result=await invoke(platforms,'meta','campaign')
    assert result['campaign']['campaign_id']=='201'
    assert result['campaign']['daily_budget_sar']==42.5
    assert result['configuration_current'] is False and result['complete'] is False
    assert 'adsets_ads_creatives_not_in_saved_catalogue' in result['field_gaps']
    await platforms.db[reads.META_DAYS].update_one({'user_id':OWNER,'ad_account_id':META,'campaign_id':'201','date':DAYS[-1]},
        {'$set':{'currency_native':'EUR'}})
    changed=await invoke(platforms,'meta','campaign')
    assert changed['campaign']['daily_budget_sar'] is None and 'native_currency_mismatch' in changed['field_gaps']
    with pytest.raises(HTTPException) as error:await invoke(platforms,entity_type='groups')
    assert code(error)=='ads_platforms_mcp_meta_saved_level_unavailable'


@pytest.mark.asyncio
async def test_tiktok_reuses_bounded_native_pages_without_other_account_totals_or_fx_fallback(platforms):
    before=await records(platforms.db)
    indexes={name:await platforms.db[name].index_information() for name in before}
    result=await invoke(platforms,'tiktok',limit=2)
    assert result['source']=='mezan_native_tiktok_workspace:saved_only'
    assert len(result['items'])==2 and result['pagination']['total']==100 and result['pagination']['next_page']==2
    assert all(row['spend_native']==30 and row['spend_sar']==127.5 for row in result['items'])
    assert result['account_totals']['spend_native']==30 and result['account_totals']['spend_sar']==127.5
    assert [row['spend_sar'] for row in result['daily']]==[42.5,85]
    assert result['read_budget']['bytes']<20000  # catalogue + daily source documents exceed one MiB
    assert result['complete'] and result['configuration_current'] is False
    assert not any(secret in json.dumps(result) for secret in ('entity-secret','raw_blob','raw_response','private@example.test','+966555555555'))
    assert await records(platforms.db)==before
    assert {name:await platforms.db[name].index_information() for name in before}==indexes


@pytest.mark.asyncio
@pytest.mark.parametrize('entity,expected',[('groups',['302','301']),('ads',['402','401'])])
async def test_tiktok_native_campaign_and_group_filters_are_exact(platforms,entity,expected):
    arguments={'entity_type':entity,'campaign_id':'201'}
    if entity=='ads':arguments['group_id']='301'
    result=await invoke(platforms,'tiktok',**arguments)
    assert [row['entity_id'] for row in result['items']]==expected
    assert all(row['campaign_id']=='201' for row in result['items'])
    if entity=='ads':assert all(row['adgroup_id']=='301' for row in result['items'])
    absent=await invoke(platforms,'tiktok',entity_type='groups',campaign_id='999')
    assert absent['items']==[] and absent['pagination']['total']==0


@pytest.mark.asyncio
@pytest.mark.parametrize('problem',['fx','currency','timezone','source_proof'])
async def test_tiktok_missing_native_unit_or_source_proof_never_falls_back_to_sar(platforms,problem):
    if problem=='fx':await platforms.db[reads.FX].delete_many({'user_id':OWNER})
    else:
        field={'currency':'currency_native','timezone':'account_timezone','source_proof':'source_close_proof.complete'}[problem]
        value={'currency':'EUR','timezone':'UTC','source_proof':False}[problem]
        await platforms.db[reads.TIKTOK_ACCOUNTS].update_one({'user_id':OWNER,'ad_account_id':TIKTOK,'date':DAYS[0]},
            {'$set':{field:value}})
    result=await invoke(platforms,'tiktok',limit=2)
    assert result['complete'] is False and result['account_totals']['spend_sar'] is None
    assert all(row['spend_sar'] is None for row in result['items'])


@pytest.mark.asyncio
async def test_duplicate_tiktok_entity_facts_fail_instead_of_double_counting(platforms):
    query={'user_id':OWNER,'ad_account_id':TIKTOK,'entity_type':'campaign','date':DAYS[0]}
    row=await platforms.db[reads.TIKTOK_DAYS].find_one(query)
    await platforms.db[reads.TIKTOK_DAYS].update_one(query,{'$push':{'rows':deepcopy(row['rows'][-1])}})
    with pytest.raises(HTTPException) as error:await invoke(platforms,'tiktok',limit=2)
    assert code(error)=='ads_platforms_mcp_entity_daily_identity_ambiguous'


@pytest.mark.asyncio
async def test_exact_tiktok_campaign_and_absent_campaign_are_distinct(platforms):
    result=await invoke(platforms,'tiktok','campaign')
    assert len(result['items'])==1 and result['items'][0]['entity_id']=='201'
    assert result['items'][0]['budget_sar']==42.5 and result['configuration_current'] is False
    with pytest.raises(HTTPException) as error:await invoke(platforms,'tiktok','campaign',campaign_id='999')
    assert code(error)=='ads_platforms_mcp_campaign_identity_unavailable'


@pytest.mark.asyncio
async def test_foreign_identity_and_final_authorization_release_fences(platforms,monkeypatch):
    with pytest.raises(HTTPException) as error:await invoke(platforms,account_id='act_222222222222222')
    assert code(error)=='ads_platforms_mcp_account_not_connected'
    actual=finance_read.authorize
    calls=0
    async def revoke(db,principal,**kwargs):
        nonlocal calls
        calls+=1
        if calls==2:raise HTTPException(403,{'code':'finance_mcp_binding_revoked'})
        return await actual(db,principal,**kwargs)
    monkeypatch.setattr(finance_read,'authorize',revoke)
    with pytest.raises(HTTPException) as error:await invoke(platforms)
    assert code(error)=='finance_mcp_binding_revoked'
    monkeypatch.setattr(finance_read,'authorize',actual)
    original=finance_read.release_identity
    count=0
    def changed():
        nonlocal count
        count+=1
        return {**original(),'release_id':'rg5-'+('b' if count==1 else 'c')*64}
    monkeypatch.setattr(finance_read,'release_identity',changed)
    with pytest.raises(HTTPException) as error:await invoke(platforms)
    assert code(error)=='ads_platforms_mcp_release_changed'


def test_read_facade_rejects_credentials_writes_and_cross_owner_queries():
    db=reads.NativeDatabase(None,OWNER,'meta',deadline=time.monotonic()+10)
    for name in ('mezan_meta_credentials_v2','mezan_tiktok_credentials_v2','unified_orders','users'):
        with pytest.raises(HTTPException):db[name]
    collection=db[reads.META_DAYS]
    for method in ('insert_one','update_one','create_index','delete_one','bulk_write'):
        assert not hasattr(collection,method)
    with pytest.raises(HTTPException):collection.scoped({'user_id':'foreign-owner'})
    with pytest.raises(HTTPException):collection.aggregate([{'$match':{'user_id':OWNER}},{'$out':'something'}])
    with pytest.raises(HTTPException):collection.aggregate([{'$match':{'user_id':OWNER}},{'$facet':{'nested':[{'$lookup':{'from':'users'}}]}}])


@pytest.mark.asyncio
@pytest.mark.parametrize('arguments',[{'from_date':'2026-12-99'},{'to_date':'2027-02-01'},
    {'page':True},{'limit':101},{'entity_type':'everything'},{'campaign_id':'$where'}])
async def test_invalid_ranges_pages_and_entity_arguments_are_rejected(platforms,arguments):
    with pytest.raises(HTTPException) as error:await invoke(platforms,**arguments)
    assert error.value.status_code==422


def test_safe_output_retains_opaque_numeric_ids_and_removes_nested_pii_and_secrets():
    value=reads.safe_output({'account_id':'966555555555','items':[{'campaign_id':'966555555555',
        'name':'private@example.test +966555555555','access_token':'secret','email':'private@example.test'}]})
    assert value['account_id']=='966555555555' and value['items'][0]['campaign_id']=='966555555555'
    assert 'access_token' not in value['items'][0] and 'email' not in value['items'][0]
    assert 'private@example.test' not in json.dumps(value) and '+966555555555' not in json.dumps(value)
