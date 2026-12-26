"""Real Mongo market memory, native evidence and creative receipt boundaries."""
import asyncio
from copy import deepcopy
from hashlib import sha256
import json
import time

from fastapi import HTTPException
import pytest
import pytest_asyncio

from mezan_mcp import ai_market as market,finance_read
from mezan_mcp.gateway import _tool
from mezan_mcp.security import Principal
from tests.test_google_ads_management import mongo_uri
from tests.test_mezan_mcp_finance_read import h,OWNER,RELEASE,records


OBSERVED='2026-12-01T12:00:00+00:00'
EVIDENCE={'url':'https://example.test/products/proposed','title':'Saved listing',
    'observed_at':OBSERVED,'evidence_type':'competitor_listing'}


@pytest_asyncio.fixture
async def research(h,monkeypatch):
    for key in ('MEZAN_MCP_AI_MARKET_READ_ENABLED','MEZAN_MCP_AI_MARKET_WRITE_ENABLED','MEZAN_MCP_AI_MEMORY_WRITE_ENABLED'):
        monkeypatch.setenv(key,'true')
    h.identity=Principal(h.identity.subject,OWNER,h.identity.scopes|frozenset({market.WRITE_SCOPE}))
    import httpx
    def forbidden(*args,**kwargs):raise AssertionError('Market metadata must not call a provider, model or scraper')
    monkeypatch.setattr(httpx.AsyncClient,'request',forbidden)
    return h


def proposal(**changes):
    return {'kind':'product_candidate','title':'Proposed product','summary':'Investigate the saved evidence before committing spend.',
        'product_id':'native-product','sku':'AMS11509','campaign_id':'campaign-201','platform':'meta',
        'proposed_price':{'amount':'200.00','currency':'SAR'},
        'proposed_unit_cost':{'amount':None,'currency':'USD'},'evidence':[deepcopy(EVIDENCE)],
        'supplier_quotes':[{'supplier_label':'Supplier business A','proposed_unit_cost':{'amount':'20.50','currency':'USD'}},
            {'supplier_label':'Supplier business B','proposed_unit_cost':{'amount':None,'currency':'EUR'}}],
        'idempotency_key':'market-candidate-1',**changes}


def asset(**changes):
    return {'title':'Saved creative concept','summary':'Existing media reference, rights still need the owner.',
        'asset_type':'video','rights':{'status':'claimed_owned','statement':'Needs native owner attestation'},
        'product_id':'native-product','idempotency_key':'creative-registration-1',**changes}


async def call(h,name,**arguments):return await market.invoke(h.db,name,h.identity,arguments)


def error_code(error):return error.value.detail['code']


async def native_video(h, *, owner=OWNER,verified=True):
    digest='d'*64
    account='11111111-2222-3333-4444-555555555555'
    upload=sha256(json.dumps([owner,account,digest],separators=(',',':')).encode()).hexdigest()
    await h.db[market.SNAP_RECEIPTS].insert_one({'_id':upload,'user_id':owner,'upload_id':upload,'account_id':account,
        'sha256':digest,'status':'ready' if verified else 'processing','source_verified':True,
        'provider_upload_attempted':True,'provider_readback_verified':verified,'provider_media_id':'native-media-201',
        'content_type':'video/mp4','size_bytes':1024,'updated_at':OBSERVED,'created_at':OBSERVED,
        'download_url':'https://private.test/file?signature=never-persist','confirm_token':'private-approval'})
    return {'provider':'snapchat','upload_id':upload}


def test_exact_read_names_and_metadata_writes_require_separate_default_off_flags(monkeypatch):
    monkeypatch.setenv('MEZAN_MCP_FINANCE_READ_ENABLED','true')
    for key in ('MEZAN_MCP_AI_MARKET_READ_ENABLED','MEZAN_MCP_AI_MARKET_WRITE_ENABLED','MEZAN_MCP_AI_MEMORY_WRITE_ENABLED'):
        monkeypatch.delenv(key,raising=False)
    assert market.descriptors(_tool)==[]
    monkeypatch.setenv('MEZAN_MCP_AI_MARKET_READ_ENABLED','true')
    expected={'mezan_market_opportunities','mezan_competitor_monitor','mezan_product_candidates','mezan_supplier_comparison',
        'mezan_product_development','mezan_product_experiment_results','mezan_creative_assets'}
    assert {row['name'] for row in market.descriptors(_tool)}==expected
    monkeypatch.setenv('MEZAN_MCP_AI_MARKET_WRITE_ENABLED','true')
    assert len(market.descriptors(_tool))==7
    monkeypatch.setenv('MEZAN_MCP_AI_MEMORY_WRITE_ENABLED','true')
    tools=market.descriptors(_tool)
    assert {row['name'] for row in tools}==market.NAMES and len(tools)==9
    for row in tools:
        assert row['inputSchema']['additionalProperties'] is False
        assert row['annotations']['readOnlyHint']==(row['name'] not in market.WRITE_NAMES)
        assert (market.WRITE_SCOPE in row['securitySchemes'][0]['scopes'])==(row['name'] in market.WRITE_NAMES)
    writer=next(row for row in tools if row['name']=='mezan_market_save')
    assert 'Evidence' in writer['inputSchema']['$defs'] and 'SupplierQuote' in writer['inputSchema']['$defs']


@pytest.mark.asyncio
async def test_candidate_save_is_append_only_idempotent_unknown_cost_and_multicurrency(research):
    before=await records(research.db)
    saved=await call(research,'mezan_market_save',**proposal())
    same=await call(research,'mezan_market_save',**proposal())
    value=saved['record']
    assert value['record_id']==same['record']['record_id']
    assert value['authority']=='agent_suggestion' and value['status']=='research' and not value['actual_cost_authority']
    assert value['proposal']['proposed_unit_cost']['amount'] is None
    assert [row['proposed_unit_cost']['currency'] for row in value['proposal']['supplier_quotes']]==['USD','EUR']
    assert 'amount_sar' not in json.dumps(value) and not value['evidence_verified_by_mezan']
    assert saved['permission_changed'] is False and saved['product_costs_changed'] is False
    after=await records(research.db)
    assert {name:rows for name,rows in after.items() if name!=market.MEMORY}==before
    assert len(after[market.MEMORY])==1
    assert len(await research.db[market.MEMORY].index_information())==1
    with pytest.raises(HTTPException) as error:await call(research,'mezan_market_save',**proposal(title='Different under same key'))
    assert error_code(error)=='ai_market_mcp_idempotency_conflict'


@pytest.mark.asyncio
async def test_all_six_research_reads_use_persisted_kind_and_exact_owner(research):
    for index,(name,kind) in enumerate(market.KINDS.items()):
        await call(research,'mezan_market_save',**proposal(kind=kind,idempotency_key='kind-request-'+str(index)))
        result=await call(research,name,include_native_context=False)
        assert len(result['records'])==1 and result['records'][0]['market_kind']==kind
        assert result['research_complete'] is False and result['saved_page_complete']
        assert result['read_only'] and not result['paid_calls'] and not result['financial_writes']
    row=await research.db[market.MEMORY].find_one({'user_id':OWNER,'market_kind':'product_candidate'})
    row.update(_id='foreign-record',record_id='foreign-record',user_id='foreign-owner',title='Foreign private research')
    await research.db[market.MEMORY].insert_one(row)
    selected=await call(research,'mezan_product_candidates',sku='AMS11509',include_native_context=False)
    assert len(selected['records'])==1 and 'Foreign private research' not in json.dumps(selected)


@pytest.mark.asyncio
@pytest.mark.parametrize('change',[{'status':'owner_approved'},{'authority':'owner_approved'},{'actual_profit_sar':5000},
    {'actual_unit_cost':0},{'execution_authority':True},{'evidence':[{'verification':'verified',**EVIDENCE}]}])
async def test_agent_cannot_self_approve_facts_costs_or_results(research,change):
    with pytest.raises(HTTPException) as error:await call(research,'mezan_market_save',**proposal(**change))
    assert error.value.status_code==422 and await research.db[market.MEMORY].count_documents({})==0


@pytest.mark.asyncio
async def test_native_owner_approval_can_label_proposal_but_never_actual_cost(research):
    saved=await call(research,'mezan_market_save',**proposal())
    await research.db[market.MEMORY].update_one({'record_id':saved['record']['record_id']},
        {'$set':{'authority':'owner_approved','approval_status':'approved','source':'owner_application'}})
    result=await call(research,'mezan_product_candidates',status='owner_approved',include_native_context=False)
    assert len(result['records'])==1 and result['records'][0]['status']=='owner_approved'
    assert result['records'][0]['actual_cost_authority'] is False and result['records'][0]['execution_authority'] is False


@pytest.mark.asyncio
async def test_native_knowledge_gcc_and_selected_product_context_do_not_seed_or_leak_unscoped_records(research):
    await research.db[market.KB].insert_many([{'user_id':OWNER,'source_id':'owner-source','title':'Owned saved research',
        'url':'https://example.test/source','updated_at':OBSERVED,'embedding':[999999]*1000},
        {'source_id':'unscoped','title':'unscoped-secret'},
        {'user_id':'foreign-owner','source_id':'foreign','title':'foreign-secret'}])
    await research.db[market.CHUNKS].insert_one({'user_id':OWNER,'chunk_id':'chunk-1','source_id':'owner-source',
        'title':'Owned saved research','text':'x'*50000,'url':'https://example.test/source','embedding':[1234567]*1000})
    await research.db[market.GCC].insert_one({'user_id':OWNER,'as_of':'2026-12-01','strategy':'collect_evidence',
        'ranked_expansion_markets':[{'market':'Kuwait','readiness':'evidence_required','evidence_status':'unknown',
            'economics':{'unverified_actual_profit_sar':12345678}}]})
    await research.db[market.PRODUCTS].insert_one({'user_id':OWNER,'id':'native-product','sku':'AMS11509','name':'Native product',
        'price':200,'currency':'SAR','cost':0,'actual_unit_cost':12345678,'raw_by_source':{'token':'product-secret'}})
    before=await records(research.db)
    result=await call(research,'mezan_market_opportunities',product_id='native-product')
    context=result['native_context']
    assert [row['source_id'] for row in context['knowledge_sources']]==['owner-source']
    assert len(context['knowledge_chunks'][0]['text'])==1500
    assert context['gcc_plans'][0]['ranked_expansion_markets'][0]['market']=='Kuwait'
    assert context['native_products'][0]['sku']=='AMS11509'
    assert context['catalogue_costs_read_or_changed'] is False and result['read_budget']['bytes']<20000
    assert not any(secret in json.dumps(result) for secret in ('unscoped-secret','foreign-secret','12345678','product-secret','embedding'))
    assert await records(research.db)==before


@pytest.mark.asyncio
async def test_experiments_show_only_actual_native_execution_and_no_causal_profit(research):
    base={'user_id':OWNER,'writes_performed':True,'approved_at':OBSERVED,'provider':'meta','product_id':'native-product',
        'campaign_id':'campaign-201','status':'completed','execution_id':'actual-execution','result':{'verified':True,'actual_profit_sar':987654}}
    await research.db[market.EXECUTIONS].insert_many([base,{**base,'execution_id':'not-executed','writes_performed':False},
        {**base,'execution_id':'not-approved','approved_at':None},{**base,'user_id':'foreign-owner','execution_id':'foreign-execution'}])
    await research.db[market.MONTHLY].insert_one({'user_id':OWNER,'month':'2026-12',
        'observed_facts':{'executions':{'total':1}},'causal_inference':{'confidence':'not_established'},
        'what_worked':{'profit_effect_proven':False},'actual_profit_sar':987654})
    before=await records(research.db)
    result=await call(research,'mezan_product_experiment_results',product_id='native-product',include_native_context=False)
    assert [row['execution_id'] for row in result['native_executions']]==['actual-execution']
    assert result['causal_profit_effect_proven'] is False and '987654' not in json.dumps(result)
    assert result['native_monthly_observations'][0]['causal_inference']['confidence']=='not_established'
    assert await records(research.db)==before


@pytest.mark.asyncio
async def test_verified_native_video_receipt_is_distinct_from_usage_rights_and_no_urls_saved(research):
    reference=await native_video(research)
    saved=await call(research,'mezan_creative_asset_register',**asset(receipt=reference))
    value=saved['record']['proposal']
    assert value['native_receipt']['native_receipt_verified'] is True
    assert value['rights']['status']=='claimed_owned' and value['rights_verified'] is False
    assert value['usable_for_publication'] is False and saved['usable_for_publication'] is False
    assert await research.db[market.MEMORY].count_documents({})==1
    stored=await research.db[market.MEMORY].find_one({'user_id':OWNER})
    assert not any(private in repr(stored) for private in ('download_url','signature=','never-persist','confirm_token','private-approval'))
    before=await records(research.db)
    result=await call(research,'mezan_creative_assets')
    assert result['records'][0]['native_receipt']['native_receipt_verified'] is True
    assert result['native_uploads']['snapchat'][0]['native_receipt_verified'] is True
    assert result['usable_for_publication'] is False and await records(research.db)==before


@pytest.mark.asyncio
async def test_product_image_receipt_metadata_is_reused_without_native_reconcile_or_publish(research):
    await research.db[market.IMAGE_RECEIPTS].insert_one({'user_id':OWNER,'product_id':'native-product',
        'idempotency_key':'image-request','image_id':'123456789012345','sha256':'e'*64,'status':'completed',
        'verified':True,'provider_write_attempted':True,'verification_method':'provider_image_id',
        'image_url':'https://private.test/img?signature=never-read','updated_at':OBSERVED})
    saved=await call(research,'mezan_creative_asset_register',**asset(asset_type='image',
        receipt={'provider':'salla_product_image','product_id':'native-product','idempotency_key':'image-request'}))
    native=saved['record']['proposal']['native_receipt']
    assert native['native_receipt_verified'] and native['image_id']=='123456789012345'
    assert 'image_url' not in json.dumps(saved) and saved['usable_for_publication'] is False


@pytest.mark.asyncio
@pytest.mark.parametrize('proof',['missing','processing','foreign','copied_owner'])
async def test_unverified_asset_reference_is_saved_only_as_unusable_draft(research,proof):
    if proof=='missing':reference={'provider':'snapchat','upload_id':'a'*64}
    elif proof=='processing':reference=await native_video(research,verified=False)
    else:
        reference=await native_video(research,owner='foreign-owner')
        if proof=='copied_owner':await research.db[market.SNAP_RECEIPTS].update_one({'upload_id':reference['upload_id']},{'$set':{'user_id':OWNER}})
    result=await call(research,'mezan_creative_asset_register',**asset(receipt=reference))
    proposal_value=result['record']['proposal']
    assert proposal_value['native_receipt']['native_receipt_verified'] is False
    assert proposal_value['status']=='research' and proposal_value['usable_for_publication'] is False


@pytest.mark.asyncio
async def test_asset_reads_revalidate_current_native_receipt_instead_of_reusing_old_verified_snapshot(research):
    reference=await native_video(research)
    await call(research,'mezan_creative_asset_register',**asset(receipt=reference))
    await research.db[market.SNAP_RECEIPTS].update_one({'upload_id':reference['upload_id']},{'$set':{'provider_readback_verified':False}})
    result=await call(research,'mezan_creative_assets',include_native_context=False)
    assert result['records'][0]['native_receipt']['native_receipt_verified'] is False
    assert result['records'][0]['proposal']['native_receipt']['native_receipt_verified'] is False


@pytest.mark.asyncio
@pytest.mark.parametrize('url',['http://example.test/e','https://127.0.0.1/e','https://example.test/e?signature=secret',
    'https://example.test/e#secret','https://user:password@example.test/e','https://localhost/e'])
async def test_citation_urls_cannot_persist_private_or_signed_downloads(research,url):
    with pytest.raises(HTTPException) as error:
        await call(research,'mezan_market_save',**proposal(evidence=[{**EVIDENCE,'url':url}]))
    assert error.value.status_code==422


@pytest.mark.asyncio
async def test_free_text_pii_tokens_and_signed_links_are_redacted_before_persistence(research):
    body='buyer@example.test +966555555555 access_token=privateValue sk-testCredential0123456789 https://files.test/f?signature=privateLink'
    saved=await call(research,'mezan_market_save',**proposal(summary=body))
    stored=await research.db[market.MEMORY].find_one({'user_id':OWNER})
    assert not any(private in repr(stored)+repr(saved) for private in ('buyer@example.test','+966555555555','privateValue','testCredential','privateLink'))


@pytest.mark.asyncio
async def test_credentials_cannot_hide_in_product_or_campaign_reference_fields(research):
    for field in ('product_id','sku','campaign_id','supersedes_id','idempotency_key'):
        with pytest.raises(HTTPException) as error:
            await call(research,'mezan_market_save',**proposal(**{field:'sk-testCredential0123456789'}))
        assert error.value.status_code==422
    assert await research.db[market.MEMORY].count_documents({})==0


@pytest.mark.asyncio
async def test_scope_and_configuration_are_checked_before_any_metadata_write(research,monkeypatch):
    research.identity=Principal(research.identity.subject,OWNER,frozenset({'mezan:read',finance_read.SCOPE}))
    with pytest.raises(HTTPException) as error:await call(research,'mezan_market_save',**proposal())
    assert error.value.status_code==403 and await research.db[market.MEMORY].count_documents({})==0
    research.identity=Principal(research.identity.subject,OWNER,research.identity.scopes|frozenset({market.WRITE_SCOPE}))
    monkeypatch.setenv('MEZAN_MCP_AI_MEMORY_WRITE_ENABLED','false')
    with pytest.raises(HTTPException):await call(research,'mezan_market_save',**proposal())
    assert await research.db[market.MEMORY].count_documents({})==0


@pytest.mark.asyncio
async def test_revocation_before_transaction_commit_rolls_back_metadata_append(research,monkeypatch):
    actual=finance_read.authorize
    calls=0
    async def revoke(db,principal,**kwargs):
        nonlocal calls
        calls+=1
        if calls==2:raise HTTPException(403,{'code':'finance_mcp_binding_revoked'})
        return await actual(db,principal,**kwargs)
    monkeypatch.setattr(finance_read,'authorize',revoke)
    with pytest.raises(HTTPException) as error:await call(research,'mezan_market_save',**proposal())
    assert error_code(error)=='finance_mcp_binding_revoked'
    assert await research.db[market.MEMORY].count_documents({})==0


@pytest.mark.asyncio
@pytest.mark.parametrize('count',[2,8])
async def test_concurrent_idempotent_saves_append_one_record(research,count):
    saved=await asyncio.gather(*(call(research,'mezan_market_save',**proposal()) for _ in range(count)))
    assert len({row['record']['record_id'] for row in saved})==1
    assert await research.db[market.MEMORY].count_documents({})==1


@pytest.mark.asyncio
async def test_explicitly_aborted_commit_conflict_retries_same_record(research,monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorClientSession
    from pymongo.errors import OperationFailure
    commit=AsyncIOMotorClientSession.commit_transaction
    calls=0
    async def transient(session):
        nonlocal calls
        calls+=1
        if calls==1:
            await session.abort_transaction()
            raise OperationFailure('Aborted test transaction',112,{'errorLabels':['TransientTransactionError']})
        return await commit(session)
    monkeypatch.setattr(AsyncIOMotorClientSession,'commit_transaction',transient)
    result=await call(research,'mezan_market_save',**proposal())
    assert calls==2 and result['record']['status']=='research'
    assert await research.db[market.MEMORY].count_documents({})==1


@pytest.mark.asyncio
async def test_unknown_commit_is_not_claimed_success_and_retry_reuses_record(research,monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorClientSession
    from pymongo.errors import OperationFailure
    commit=AsyncIOMotorClientSession.commit_transaction
    async def unknown(session):
        await commit(session)
        raise OperationFailure('Lost test acknowledgement',91,{'errorLabels':['UnknownTransactionCommitResult']})
    monkeypatch.setattr(AsyncIOMotorClientSession,'commit_transaction',unknown)
    with pytest.raises(HTTPException) as error:await call(research,'mezan_market_save',**proposal())
    assert error_code(error)=='ai_market_mcp_save_outcome_unknown_retry_same_key'
    assert await research.db[market.MEMORY].count_documents({})==1
    monkeypatch.setattr(AsyncIOMotorClientSession,'commit_transaction',commit)
    retry=await call(research,'mezan_market_save',**proposal())
    assert retry['record']['status']=='research' and await research.db[market.MEMORY].count_documents({})==1


@pytest.mark.asyncio
async def test_release_change_before_read_return_discards_the_result(research,monkeypatch):
    actual=finance_read.release_identity
    calls=0
    def changed():
        nonlocal calls
        calls+=1
        return {**actual(),'release_id':'rg5-'+('b' if calls==1 else 'c')*64}
    monkeypatch.setattr(finance_read,'release_identity',changed)
    with pytest.raises(HTTPException) as error:
        await call(research,'mezan_product_candidates',include_native_context=False)
    assert error_code(error)=='ai_market_mcp_release_changed'


@pytest.mark.asyncio
async def test_record_capacity_and_source_capacity_fail_explicitly(research,monkeypatch):
    request=proposal(summary='s'*4000,supplier_quotes=[{'supplier_label':'Supplier '+str(i),'notes':'n'*1000,
        'evidence':{**EVIDENCE,'excerpt':'x'*500}} for i in range(8)],evidence=[{**EVIDENCE,'excerpt':'y'*500} for i in range(8)])
    with pytest.raises(HTTPException) as error:await call(research,'mezan_market_save',**request)
    assert error_code(error)=='ai_market_mcp_record_capacity'
    assert await research.db[market.MEMORY].count_documents({})==0
    await call(research,'mezan_market_save',**proposal())
    monkeypatch.setattr(market,'MAX_SOURCE_BYTES',100)
    with pytest.raises(HTTPException) as error:await call(research,'mezan_product_candidates',include_native_context=False)
    assert error_code(error)=='ai_market_mcp_source_capacity'


@pytest.mark.asyncio
async def test_literal_search_pagination_and_supersession_do_not_rewrite_old_records(research):
    saved=[]
    for i in range(3):
        saved.append(await call(research,'mezan_market_save',**proposal(title='Literal [candidate] '+str(i),
            idempotency_key='page-request-'+str(i),supersedes_id=saved[-1]['record']['record_id'] if saved else None)))
    result=await call(research,'mezan_product_candidates',query='[candidate]',limit=2,include_native_context=False)
    assert len(result['records'])==2 and result['next_offset']==2
    last=await call(research,'mezan_product_candidates',query='[candidate]',limit=2,offset=2,include_native_context=False)
    assert len(last['records'])==1 and last['next_offset'] is None
    assert await research.db[market.MEMORY].count_documents({})==3


@pytest.mark.asyncio
async def test_arbitrary_queries_owner_ids_and_forged_rights_are_not_accepted(research):
    for name,args in [('mezan_product_candidates',{'collection':'users'}),('mezan_product_candidates',{'query':{'$where':'bad'}}),
        ('mezan_product_candidates',{'user_id':'foreign-owner'}),('mezan_creative_asset_register',asset(rights={'status':'verified','verified':True}))]:
        with pytest.raises(HTTPException) as error:await call(research,name,**args)
        assert error.value.status_code==422


def test_read_facade_has_no_financial_credential_or_mutation_capabilities():
    db=market.MarketDatabase(None,OWNER,deadline=time.monotonic()+1)
    for name in ('users','mz2_transactions','operational_balance_states','mezan_meta_credentials_v2'):
        with pytest.raises(HTTPException):db[name]
    for method in ('insert_one','update_one','delete_one','create_index','bulk_write'):
        assert not hasattr(db[market.MEMORY],method)
    with pytest.raises(HTTPException):db[market.MEMORY]._query({'user_id':'foreign-owner'})
