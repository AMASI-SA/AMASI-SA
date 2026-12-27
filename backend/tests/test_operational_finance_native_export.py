"""Reuse canonical report results without rereading or changing the ledger."""
from copy import deepcopy
from datetime import datetime,timedelta,timezone

from fastapi import HTTPException
import pytest

import demand_read_jobs as jobs
import demand_read_store as demand
import operational_finance_native_export as export
import operational_finance_read_model as model
from mezan_mcp import finance_read as reads
from operational_balance_store import initial
from operational_financial_activity_runtime import prepare_in_thread
from operational_financial_position import build_financial_position
from operational_financial_position_state import read_financial_position_state
from operational_state_pages import prepare
from tests.test_google_ads_management import mongo_uri
from tests.test_mezan_mcp_finance_read import h,OWNER,payload
from tests.test_mezan_mcp_finance_snapshot import ready


def spec(h):
    state=h.state
    return {'schema':1,'family':'operational_report','owner_id':OWNER,'actor_id':OWNER,
        'client_kind':'web','permission_fingerprint':'synthetic-current-owner',
        'projection_version':'workspace-v2','cache_seconds':300,
        'source_revision':{'revision':state['revision'],'status':state['status'],
            'started_at':state['started_at'],'as_of':state['engine']['as_of']},
        'request':{'path':'/api/operational-balances/workspace/report','method':'GET','query':{'view':'summary'}},
        'filters':{'view':'summary'},'currency':None,'resource':None,'period':{'date_from':None,'date_to':None}}


async def captured(h):
    value=await export.begin_capture(h.db,spec(h),generation='c'*32,
        started_at=datetime.now(timezone.utc))
    assert value is not None
    with export.capture_scope(value):
        await prepare_in_thread(build_financial_position,deepcopy(h.state),view='summary')
    assert value.snapshot is not None and value.invalid is False
    return value


@pytest.mark.asyncio
async def test_completed_native_report_export_exactly_matches_original_projector(ready,monkeypatch):
    expected=model.build_snapshot(ready.state,OWNER)
    before=await ready.db[reads.STATES].find_one({'_id':OWNER})
    value=await captured(ready)
    assert value.snapshot==expected
    def forbidden(*args,**kwargs):
        pytest.fail('completed report export attempted another ledger decode/calculation')
    monkeypatch.setattr(model,'build_snapshot',forbidden)
    monkeypatch.setattr(reads,'consistent_state',forbidden)
    assert await export.publish_capture(ready.db,value)=='updated'
    saved=await ready.db[model.COLLECTION].find_one({'_id':OWNER})
    assert saved['snapshot']==expected
    assert saved['native_export_basis']=='completed_canonical_native_report'
    assert await model.build_once(ready.db)=='current'
    status=payload(await ready.call('balances'))
    assert status['current_for_revision'] and status['snapshot_revision']==7
    parties=payload(await ready.call('balances',section='parties',expected_revision=7))
    assert parties['records'][0]['actual']=='1000.00'
    assert await ready.db[reads.STATES].find_one({'_id':OWNER})==before


@pytest.mark.asyncio
@pytest.mark.parametrize('change',['revision','as_of','dropped'])
async def test_changed_or_missing_canonical_source_cannot_publish(ready,change):
    value=await captured(ready)
    if change=='dropped':
        await ready.db[reads.STATES].delete_one({'_id':OWNER})
    elif change=='revision':
        await ready.db[reads.STATES].update_one({'_id':OWNER},{'$inc':{'revision':1}})
    else:
        await ready.db[reads.STATES].update_one({'_id':OWNER},{'$set':{'engine.as_of':'2026-12-04T12:00:00+03:00'}})
    assert await export.publish_capture(ready.db,value)=='source_changed'
    assert await ready.db[model.COLLECTION].count_documents({})==0


@pytest.mark.asyncio
async def test_changed_release_cannot_publish(ready,monkeypatch):
    value=await captured(ready)
    changed={**value.release,'release_id':'rg5-'+'d'*64}
    monkeypatch.setattr(reads,'release_identity',lambda:changed)
    assert await export.publish_capture(ready.db,value)=='release_changed'
    assert await ready.db[model.COLLECTION].count_documents({})==0


@pytest.mark.asyncio
async def test_revoked_owner_cannot_publish(ready):
    value=await captured(ready)
    await ready.db.users.update_one({'id':OWNER},{'$set':{'disabled':True}})
    with pytest.raises(HTTPException) as error:
        await export.publish_capture(ready.db,value)
    assert error.value.status_code==403
    assert await ready.db[model.COLLECTION].count_documents({})==0


@pytest.mark.asyncio
@pytest.mark.parametrize('protection',['active_lease','newer_revision','later_publication'])
async def test_existing_producer_or_newer_ready_generation_wins(ready,protection):
    value=await captured(ready)
    if protection=='active_lease':
        assert await model.claim(ready.db,OWNER,7,'other-producer')
    else:
        await ready.db[model.COLLECTION].insert_one({'_id':OWNER,'owner_id':OWNER,
            'ready_revision':8 if protection=='newer_revision' else 6,
            'updated_at':value.started_at+timedelta(seconds=1) if protection=='later_publication' else value.started_at-timedelta(seconds=10),
            'snapshot':{'sentinel':'other-generation'}})
    before=await ready.db[model.COLLECTION].find_one({'_id':OWNER})
    assert await export.publish_capture(ready.db,value)=='newer_or_leased'
    assert await ready.db[model.COLLECTION].find_one({'_id':OWNER})==before


async def saved_predecessor(ready,value,**changes):
    previous=value.started_at-timedelta(seconds=10)
    row={'_id':OWNER,'owner_id':OWNER,'schema':model.SCHEMA,
        'ready_revision':value.source['revision'],'producer_release_id':value.release['release_id'],
        'producer_source_sha':value.release['source_git_sha'],'native_report_generation':'b'*32,
        'updated_at':previous,'attempted_at':previous,'lease_until':previous,
        'update_state':'ready','snapshot':{'sentinel':'prior-publication'}}
    row.update(changes)
    await ready.db[model.COLLECTION].insert_one(row)


@pytest.mark.asyncio
@pytest.mark.parametrize('predecessor',['old_release','old_source','automatic','older_native_generation'])
async def test_completed_native_report_repairs_same_revision_predecessor(ready,predecessor):
    value=await captured(ready)
    changes={'producer_release_id':'rg5-'+'e'*64,'native_report_generation':value.generation} if predecessor=='old_release' else (
        {'producer_source_sha':'e'*40,'native_report_generation':value.generation} if predecessor=='old_source' else {})
    await saved_predecessor(ready,value,**changes)
    if predecessor=='automatic':
        await ready.db[model.COLLECTION].update_one({'_id':OWNER},{'$unset':{'native_report_generation':''}})
    before=await ready.db[reads.STATES].find_one({'_id':OWNER})
    assert await export.publish_capture(ready.db,value)=='updated'
    saved=await ready.db[model.COLLECTION].find_one({'_id':OWNER})
    assert saved['ready_revision']==value.source['revision']
    assert saved['producer_release_id']==value.release['release_id']
    assert saved['producer_source_sha']==value.release['source_git_sha']
    assert saved['native_report_generation']==value.generation and saved['snapshot']==value.snapshot
    assert await ready.db[reads.STATES].find_one({'_id':OWNER})==before


@pytest.mark.asyncio
async def test_same_native_generation_publication_is_idempotent(ready):
    value=await captured(ready)
    await saved_predecessor(ready,value,native_report_generation=value.generation,snapshot=value.snapshot)
    saved=await ready.db[model.COLLECTION].find_one({'_id':OWNER})
    assert await export.publish_capture(ready.db,value)=='newer_or_leased'
    assert await ready.db[model.COLLECTION].find_one({'_id':OWNER})==saved


@pytest.mark.asyncio
async def test_old_capture_cannot_replace_a_later_started_producer_after_lease_expiry(ready):
    value=await captured(ready)
    value.started_at-=timedelta(seconds=20)
    await saved_predecessor(ready,value,producer_release_id='rg5-'+'e'*64,
        attempted_at=value.started_at+timedelta(seconds=1),
        lease_until=datetime.now(timezone.utc)-timedelta(seconds=1),
        update_state='building',build_token='newer-producer')
    saved=await ready.db[model.COLLECTION].find_one({'_id':OWNER})
    assert await export.publish_capture(ready.db,value)=='newer_or_leased'
    assert await ready.db[model.COLLECTION].find_one({'_id':OWNER})==saved


@pytest.mark.asyncio
async def test_old_job_cannot_overwrite_a_new_native_generation_at_same_revision(ready):
    old=await captured(ready)
    old.started_at-=timedelta(seconds=20)
    new=await captured(ready)
    new.generation='d'*32
    assert await export.publish_capture(ready.db,new)=='updated'
    saved=await ready.db[model.COLLECTION].find_one({'_id':OWNER})
    assert await export.publish_capture(ready.db,old)=='newer_or_leased'
    assert await ready.db[model.COLLECTION].find_one({'_id':OWNER})==saved


async def canonical_builder(db,value,checkpoint):
    await checkpoint()
    state=await read_financial_position_state(db,value['owner_id'])
    result=await prepare_in_thread(build_financial_position,state,view='summary')
    await checkpoint()
    return {'header':result,'rows':None}


@pytest.mark.asyncio
async def test_existing_native_demand_job_repairs_oversized_source_and_next_revision(ready,monkeypatch):
    source=deepcopy(ready.state)
    source['audit']=[{'notes':'large unrelated history '+'x'*1000} for _ in range(120)]
    source['engine']['facts']={'unrelated-'+str(i):{'amount':'1.00','notes':'x'*700} for i in range(40)}
    stored,pages=prepare(OWNER,initial(OWNER),initial(OWNER),source,5000)
    await ready.db[reads.STATES].replace_one({'_id':OWNER},stored)
    await ready.db[reads.PAGES].insert_many(pages)
    ready.state=source
    expected=model.build_snapshot(source,OWNER)
    monkeypatch.setattr(reads,'MAX_BYTES',8192)
    assert await model.build_once(ready.db)=='failed'
    assert await model.build_once(ready.db)=='awaiting_native_report'
    async def authorized(db,value):
        await reads.authorize(db,ready.identity,deadline=__import__('time').monotonic()+5)
        current=await db[reads.STATES].find_one({'_id':OWNER},{'revision':1})
        return current['revision']==value['source_revision']['revision']
    value=spec(ready)
    await demand.demand(ready.db,value,'finance_native_consumer')
    assert await jobs.execute_once(ready.db,builder=canonical_builder,authorize=authorized)
    first=payload(await ready.call('balances'))
    assert first['current_for_revision'] and first['snapshot_revision']==7
    saved=await ready.db[model.COLLECTION].find_one({'_id':OWNER})
    assert saved['snapshot']==expected
    assert await ready.db[reads.STATES].find_one({'_id':OWNER})==stored
    # A later committed revision is unavailable until its own native result;
    # neither the old copy nor an old capture may certify the new revision.
    await ready.db[reads.STATES].update_one({'_id':OWNER},{'$inc':{'revision':1}})
    ready.state['revision']=8
    stale=payload(await ready.call('balances'))
    assert stale['current_for_revision'] is False
    await demand.demand(ready.db,spec(ready),'finance_next_revision_consumer')
    assert await jobs.execute_once(ready.db,builder=canonical_builder,authorize=authorized)
    current=payload(await ready.call('balances'))
    assert current['current_for_revision'] and current['snapshot_revision']==8


@pytest.mark.asyncio
async def test_ordinary_report_exports_86mib_report_roots_over_256_native_leaves_without_raising_limits(h,monkeypatch,mongo_uri):
    """Structural byte/page acceptance, not live finance or order throughput."""
    from hashlib import sha256
    import json
    import time
    from urllib.parse import urlsplit
    from bson import BSON
    import httpx
    import operational_balance_store as source_store
    import operational_state_pages as source_pages

    assert urlsplit(mongo_uri).hostname=='127.0.0.1'
    assert h.db.name.startswith('finance_mcp_test_')
    monkeypatch.setenv('MEZAN_FINANCE_READ_MODEL_ENABLED','true')
    limits=(reads.MAX_BYTES,reads.MAX_PAGES,reads.MAX_SECONDS,source_store.MAX_STATE_BYTES,
        source_pages.CHUNK_BYTES,source_pages.FANOUT,model.MAX_RSS_GROWTH_BYTES,
        model.MAX_BUILD_CPU_SECONDS,model.MAX_DOCUMENT_BYTES,jobs.MAX_JOB_SECONDS,jobs.POST_READY_SECONDS)
    assert limits==(32*1024*1024,256,15,12*1024*1024,256*1024,64,128*1024*1024,3,8*1024*1024,180,8)
    stamp='2026-12-03T12:00:00+03:00'
    source=initial(OWNER)
    source.update(revision=7,status='active',started_at=stamp)
    source['openings']={'bank-one':{'id':'bank-one','party_id':'bank-one','party_type':'bank',
        'name':'structural fixture bank','currency':'SAR','amount':'1000.00','direction':'for_us'}}
    source['engine']={'as_of':stamp,'facts':{},'issues':[],'audit':[],
        'obligations':{'fixture-payable':{'id':'fixture-payable','kind':'supplier','party_type':'supplier',
            'party_id':'supplier-one','name':'structural fixture supplier','direction':'payable',
            'currency':'SAR','confirmed':'25.00','expected':'0.00'}},
        'provider_fee_inputs':{'orders':{},'average_profiles':[],'statement_events':[]}}
    expected=model.build_snapshot(source,OWNER)
    # Three genuine report roots, each below32MiB. The padding carries no
    # financial meaning; only the original1000 cash/25 payable are asserted.
    padding='x'*(28*1024*1024)
    source['engine']['facts']['capacity_fixture_metadata']={'padding':'x'*(30*1024*1024)}
    source['engine']['obligations']['fixture-payable']['capacity_fixture_padding']=padding
    source['engine']['provider_fee_inputs']['capacity_fixture_padding']=padding
    stored,pages=prepare(OWNER,initial(OWNER),initial(OWNER),source,source_store.MAX_STATE_BYTES)
    refs=source_pages.metadata(OWNER,stored)['fields']
    report={path:ref for path,ref in refs.items() if path not in {'requests','audit','engine.audit'}}
    assert set(report)=={'engine.facts','engine.obligations','engine.provider_fee_inputs'}
    report_bytes=sum(ref['size'] for ref in report.values())
    report_leaves=sum(ref['leaves'] for ref in report.values())
    assert 86*1024*1024<=report_bytes<87*1024*1024
    assert reads.MAX_PAGES<report_leaves<=400
    assert report_leaves==sum(page['kind']=='state_leaf_v1' and page['path'] in report for page in pages)
    encoded_bytes=sum(len(BSON.encode(page)) for page in pages)
    assert encoded_bytes<2*1024*1024
    await h.db[reads.STATES].replace_one({'_id':OWNER},stored)
    await h.db[reads.PAGES].insert_many(pages)
    h.state=source
    source_before=await h.db[reads.STATES].find_one({'_id':OWNER})
    async def page_fingerprints():
        rows=await h.db[reads.PAGES].find({'owner_id':OWNER}).sort('_id',1).to_list(len(pages)+1)
        assert len(rows)==len(pages)
        return {row['_id']:sha256(BSON.encode(row)).hexdigest() for row in rows}
    pages_before=await page_fingerprints()
    request=httpx.AsyncClient.request
    async def local_only(client,*args,**kwargs):
        assert isinstance(client._transport,httpx.ASGITransport),'Capacity fixture attempted external HTTP'
        return await request(client,*args,**kwargs)
    monkeypatch.setattr(httpx.AsyncClient,'request',local_only)
    # The public manifest may return verified compact storage metadata; it
    # explicitly does not claim to have hydrated this complete aggregate.
    manifest=payload(await h.call('manifest'))
    assert manifest['native_logical_state_verified'] is False
    assert manifest['native_read_scope']['kind']=='storage_manifest'
    assert manifest['native_read_scope']['complete_aggregate'] is False
    # The unchanged whole-state preflight proves BOTH bounds are exceeded.
    with pytest.raises(HTTPException) as failure:
        reads.preflight(OWNER,stored)
    measured=failure.value.detail['report_roots']
    assert measured['paged_root_bytes']==report_bytes>reads.MAX_BYTES
    assert measured['paged_leaf_count']==report_leaves>reads.MAX_PAGES
    assert measured['excluded_history_bytes']==measured['excluded_history_leaves']==0
    assert await h.db[model.COLLECTION].count_documents({})==0
    async def authorized(db,value):
        await reads.authorize(db,h.identity,deadline=time.monotonic()+5)
        current=await db[reads.STATES].find_one({'_id':OWNER},{'revision':1})
        return current['revision']==value['source_revision']['revision']
    value=spec(h)
    await demand.demand(h.db,value,'structural_native_report_consumer')
    # This is the existing ordinary job and automatic post-ready publication;
    # no manual capture, projector substitution, or export publisher is used.
    assert await jobs.execute_once(h.db,builder=canonical_builder,authorize=authorized)
    job=await h.db[demand.JOBS].find_one({'_id':demand.projection_key(value)})
    assert job['status']=='ready'
    saved=await h.db[model.COLLECTION].find_one({'_id':OWNER})
    assert saved['native_export_basis']=='completed_canonical_native_report'
    assert saved['native_report_generation']==job['generation']
    assert saved['snapshot']==expected
    status=payload(await h.call('balances'))
    assert status['current_for_revision'] and status['snapshot_revision']==status['source_revision']==7
    assert status['financial_coverage_complete'] is False
    parties=payload(await h.call('balances',section='parties',expected_revision=7))
    bank=next(row for row in parties['records'] if row['party_type']=='bank')
    supplier=next(row for row in parties['records'] if row['party_type']=='supplier')
    assert bank['actual']=='1000.00' and supplier['outstanding_payable']=='25.00'
    assert await h.db[reads.STATES].find_one({'_id':OWNER})==source_before
    assert await page_fingerprints()==pages_before
    assert limits==(reads.MAX_BYTES,reads.MAX_PAGES,reads.MAX_SECONDS,source_store.MAX_STATE_BYTES,
        source_pages.CHUNK_BYTES,source_pages.FANOUT,model.MAX_RSS_GROWTH_BYTES,
        model.MAX_BUILD_CPU_SECONDS,model.MAX_DOCUMENT_BYTES,jobs.MAX_JOB_SECONDS,jobs.POST_READY_SECONDS)
    print('native_structural_capacity '+json.dumps({'report_root_bytes':report_bytes,
        'report_native_leaves':report_leaves,'stored_archive_bytes':encoded_bytes,
        'stored_archive_documents':len(pages),'source_revision':7,'source_unchanged':True,
        'limits_unchanged':True,'live_financial_acceptance':False,'order_throughput_benchmark':False},sort_keys=True))


@pytest.mark.asyncio
async def test_failed_native_display_job_never_exports_its_early_capture(ready):
    async def broken(db,value,checkpoint):
        await canonical_builder(db,value,checkpoint)
        raise ValueError('synthetic post-render failure')
    async def authorized(db,value):return True
    await demand.demand(ready.db,spec(ready),'failed_native_consumer')
    assert not await jobs.execute_once(ready.db,builder=broken,authorize=authorized)
    assert await ready.db[model.COLLECTION].count_documents({})==0


@pytest.mark.asyncio
async def test_capture_requires_the_exact_owner_source_and_no_new_job(ready):
    before=await ready.db[demand.JOBS].count_documents({})
    value=await captured(ready)
    assert await ready.db[demand.JOBS].count_documents({})==before
    wrong=deepcopy(ready.state)
    wrong['revision']+=1
    with export.capture_scope(value):
        await prepare_in_thread(build_financial_position,wrong,view='summary')
    assert value.invalid and value.snapshot is None
    assert await export.publish_capture(ready.db,value)=='not_captured'


@pytest.mark.asyncio
async def test_balances_exposes_native_producer_metadata_from_same_owner_read(ready,monkeypatch):
    from tests.test_mezan_mcp_finance_read import records

    value=await captured(ready)
    assert await export.publish_capture(ready.db,value)=='updated'
    saved=await ready.db[model.COLLECTION].find_one({'_id':OWNER})
    before=await records(ready.db)
    calls=[]
    original=reads.bounded_read

    async def observe(collection,query,projection=None,**kwargs):
        calls.append((collection.name,deepcopy(query),deepcopy(projection)))
        return await original(collection,query,projection,**kwargs)

    monkeypatch.setattr(reads,'bounded_read',observe)
    status=payload(await ready.call('balances'))
    assert status['producer_source_sha']==value.release['source_git_sha']
    assert status['native_report_generation']==value.generation
    assert status['native_export_basis']=='completed_canonical_native_report'
    assert status['current_for_revision'] is True and status['financial_coverage_complete'] is False
    metadata_reads=[entry for entry in calls if entry[0]==model.COLLECTION]
    assert len(metadata_reads)==1 and metadata_reads[0][1]=={'_id':OWNER,'owner_id':OWNER}
    assert metadata_reads[0][2]['producer_source_sha']==1
    assert metadata_reads[0][2]['native_report_generation']==1
    assert metadata_reads[0][2]['native_export_basis']==1
    assert 'snapshot.parties' not in metadata_reads[0][2]
    calls.clear()
    page=payload(await ready.call('balances',section='parties',expected_revision=7))
    assert page['records'][0]['actual']=='1000.00'
    assert page['native_report_generation']==saved['native_report_generation']
    assert page['producer_source_sha']==saved['producer_source_sha']
    metadata_reads=[entry for entry in calls if entry[0]==model.COLLECTION]
    assert len(metadata_reads)==1 and metadata_reads[0][2]['snapshot.parties']=={'$slice':[0,25]}
    assert await records(ready.db)==before


@pytest.mark.asyncio
async def test_successful_ordinary_replacement_clears_previous_native_metadata(ready):
    from operational_balance_store import mutate
    from tests.test_mezan_mcp_finance_snapshot import MOVEMENT
    from tests.test_mezan_mcp_finance_read import records

    value=await captured(ready)
    assert await export.publish_capture(ready.db,value)=='updated'
    original=await ready.db[model.COLLECTION].find_one({'_id':OWNER})
    assert original['native_report_generation']==value.generation

    async def committed(state):
        state['movements'].append(deepcopy(MOVEMENT))

    await mutate(ready.db,OWNER,committed)
    before=await records(ready.db)
    assert await model.build_once(ready.db)=='updated'
    saved=await ready.db[model.COLLECTION].find_one({'_id':OWNER})
    assert saved['ready_revision']==8
    assert 'native_report_generation' not in saved and 'native_export_basis' not in saved
    page=payload(await ready.call('balances',section='parties',expected_revision=8))
    assert page['records'][0]['actual']=='1050.00'
    assert page['producer_source_sha']==value.release['source_git_sha']
    assert page['native_report_generation'] is None and page['native_export_basis'] is None
    after=await records(ready.db)
    assert {key:rows for key,rows in after.items() if key!=model.COLLECTION}=={
        key:rows for key,rows in before.items() if key!=model.COLLECTION}


@pytest.mark.asyncio
@pytest.mark.parametrize('malformed_metrics',[['private-cache'],'private-cache'],ids=['list','string'])
async def test_balances_malformed_build_metrics_are_unknown_not_a_read_failure(ready,malformed_metrics):
    from tests.test_mezan_mcp_finance_read import records

    value=await captured(ready)
    assert await export.publish_capture(ready.db,value)=='updated'
    await ready.db[model.COLLECTION].update_one({'_id':OWNER},{'$set':{'build_metrics':malformed_metrics}})
    before=await records(ready.db)
    page=payload(await ready.call('balances',section='parties',expected_revision=7))
    assert page['records'][0]['actual']=='1000.00' and page['current_for_revision'] is True
    assert page['build_metrics']=={}
    assert page['native_report_generation'] is None and page['native_export_basis'] is None
    assert 'private-cache' not in str(page)
    assert await records(ready.db)==before


@pytest.mark.asyncio
async def test_ordinary_balance_value_control_has_no_native_generation(ready):
    assert await model.build_once(ready.db)=='updated'
    page=payload(await ready.call('balances',section='parties',expected_revision=7))
    assert page['records'][0]['actual']=='1000.00' and page['current_for_revision'] is True
    assert page['financial_coverage_complete'] is False
    assert page.get('native_report_generation') is None and page.get('native_export_basis') is None


@pytest.mark.asyncio
@pytest.mark.parametrize('case',[
    'sha_missing','sha_object','sha_uppercase','sha_mismatch',
    'generation_missing','generation_list','generation_uppercase',
    'basis_missing','basis_unknown','basis_list',
    'metrics_missing','metrics_null','metrics_empty_list','metrics_bool',
    'metrics_nonempty','metrics_unrecognized',
])
async def test_optional_native_metadata_is_typed_null_without_changing_balances(ready,case):
    from tests.test_mezan_mcp_finance_read import records

    value=await captured(ready)
    assert await export.publish_capture(ready.db,value)=='updated'
    changes={
        'sha_missing':('producer_source_sha',None),'sha_object':('producer_source_sha',{}),
        'sha_uppercase':('producer_source_sha','A'*40),'sha_mismatch':('producer_source_sha','d'*40),
        'generation_missing':('native_report_generation',None),'generation_list':('native_report_generation',['c'*32]),
        'generation_uppercase':('native_report_generation','C'*32),
        'basis_missing':('native_export_basis',None),'basis_unknown':('native_export_basis','private-basis'),
        'basis_list':('native_export_basis',['completed_canonical_native_report']),
        'metrics_missing':('build_metrics',None),'metrics_null':('build_metrics',None),
        'metrics_empty_list':('build_metrics',[]),'metrics_bool':('build_metrics',False),
        'metrics_nonempty':('build_metrics',{'build_cpu_ms':0}),
        'metrics_unrecognized':('build_metrics',{'private-metric':0}),
    }
    field,unknown=changes[case]
    update={'$unset':{field:''}} if case.endswith('_missing') else {'$set':{field:unknown}}
    await ready.db[model.COLLECTION].update_one({'_id':OWNER},update)
    before=await records(ready.db)
    page=payload(await ready.call('balances',section='parties',expected_revision=7))
    assert page['current_for_revision'] is True and page['records'][0]['actual']=='1000.00'
    assert page['financial_coverage_complete'] is False
    assert page['native_report_generation'] is None and page['native_export_basis'] is None
    expected_sha=('d'*40 if case=='sha_mismatch' else None if case.startswith('sha_') else value.release['source_git_sha'])
    assert page['producer_source_sha']==expected_sha
    assert 'private-basis' not in str(page) and 'private-metric' not in str(page)
    assert await records(ready.db)==before


@pytest.mark.asyncio
@pytest.mark.parametrize('stale',['revision','release','missing_release'])
async def test_stale_native_producer_metadata_does_not_qualify_generation(ready,stale):
    from tests.test_mezan_mcp_finance_read import records,error

    value=await captured(ready)
    assert await export.publish_capture(ready.db,value)=='updated'
    update=({'$set':{'ready_revision':6}} if stale=='revision' else
            {'$set':{'producer_release_id':'rg5-'+'e'*64}} if stale=='release' else
            {'$unset':{'producer_release_id':''}})
    await ready.db[model.COLLECTION].update_one({'_id':OWNER},update)
    before=await records(ready.db)
    status=payload(await ready.call('balances'))
    assert status['current_for_revision'] is False
    assert status['native_report_generation'] is None and status['native_export_basis'] is None
    assert status['producer_source_sha']==value.release['source_git_sha']
    assert error(await ready.call('balances',section='parties',expected_revision=7))=='finance_mcp_snapshot_not_current'
    assert await records(ready.db)==before


@pytest.mark.asyncio
async def test_foreign_ready_model_does_not_supply_owned_producer_metadata(ready):
    from tests.test_mezan_mcp_finance_read import records

    value=await captured(ready)
    assert await export.publish_capture(ready.db,value)=='updated'
    row=await ready.db[model.COLLECTION].find_one({'_id':OWNER})
    await ready.db[model.COLLECTION].delete_one({'_id':OWNER})
    row.update(_id='foreign-owner',owner_id='foreign-owner')
    await ready.db[model.COLLECTION].insert_one(row)
    before=await records(ready.db)
    status=payload(await ready.call('balances'))
    assert status['current_for_revision'] is False and status['snapshot_revision'] is None
    assert status['producer_source_sha'] is None
    assert status['native_report_generation'] is None and status['native_export_basis'] is None
    assert await records(ready.db)==before


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome',['failed','deferred','claim_lost','busy'])
async def test_unsuccessful_ordinary_build_preserves_prior_native_snapshot_and_metadata(ready,monkeypatch,outcome):
    from operational_balance_store import mutate
    from tests.test_mezan_mcp_finance_snapshot import MOVEMENT

    value=await captured(ready)
    assert await export.publish_capture(ready.db,value)=='updated'
    original=await ready.db[model.COLLECTION].find_one({'_id':OWNER})
    preserved=('schema','snapshot','ready_revision','producer_release_id','producer_source_sha',
               'native_report_generation','native_export_basis','updated_at','build_metrics')

    async def committed(state):
        state['movements'].append(deepcopy(MOVEMENT))

    await mutate(ready.db,OWNER,committed)
    source_before=await ready.db[reads.STATES].find_one({'_id':OWNER})
    if outcome in {'failed','deferred'}:
        def boundary_failure():
            if outcome=='deferred':
                reads.fail('resource_pressure',503)
            raise RuntimeError('synthetic preparation boundary failure')
        monkeypatch.setattr(model,'resource_sample',boundary_failure)
    elif outcome=='claim_lost':
        original_build=model.limited_build
        async def competing_claim(operation):
            result=await original_build(operation)
            # The real preparation and source fences finish, then a real
            # Mongo update wins before the ordinary final CAS is submitted.
            changed=await ready.db[model.COLLECTION].update_one({'_id':OWNER,'owner_id':OWNER},
                {'$set':{'build_token':'competing-producer'}})
            assert changed.matched_count==1
            return result
        monkeypatch.setattr(model,'limited_build',competing_claim)
    else:
        assert await model.claim(ready.db,OWNER,8,'competing-producer')
    assert await model.build_once(ready.db)==outcome
    saved=await ready.db[model.COLLECTION].find_one({'_id':OWNER})
    assert {key:saved.get(key) for key in preserved}=={key:original.get(key) for key in preserved}
    assert await ready.db[reads.STATES].find_one({'_id':OWNER})==source_before
    if outcome in {'claim_lost','busy'}:
        assert saved['build_token']=='competing-producer'
    status=payload(await ready.call('balances'))
    assert status['snapshot_revision']==7 and status['source_revision']==8
    assert status['current_for_revision'] is False
    assert status['native_report_generation'] is None and status['native_export_basis'] is None


@pytest.mark.asyncio
async def test_legacy_retained_generation_is_not_attributed_to_ordinary_current_snapshot(ready):
    from operational_balance_store import mutate
    from tests.test_mezan_mcp_finance_snapshot import MOVEMENT
    from tests.test_mezan_mcp_finance_read import records

    value=await captured(ready)
    assert await export.publish_capture(ready.db,value)=='updated'
    async def committed(state):
        state['movements'].append(deepcopy(MOVEMENT))
    await mutate(ready.db,OWNER,committed)
    assert await model.build_once(ready.db)=='updated'
    # Recreate only the two retained header fields left by the old builder;
    # the ordinary snapshot and its actual native metrics remain untouched.
    await ready.db[model.COLLECTION].update_one({'_id':OWNER},{'$set':{
        'native_report_generation':value.generation,'native_export_basis':'completed_canonical_native_report'}})
    before=await records(ready.db)
    page=payload(await ready.call('balances',section='parties',expected_revision=8))
    assert page['current_for_revision'] is True and page['records'][0]['actual']=='1050.00'
    assert page['producer_source_sha']==value.release['source_git_sha']
    assert page['build_metrics']
    assert page['native_report_generation'] is None and page['native_export_basis'] is None
    assert await records(ready.db)==before
