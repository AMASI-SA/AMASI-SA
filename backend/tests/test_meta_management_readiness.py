from __future__ import annotations

from copy import deepcopy

import pytest
import httpx

from integrations_control_center import meta_management_readiness as readiness


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def json(self):
        return deepcopy(self._payload)


class FakeClient:
    calls = []

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def get(self, url, **kwargs):
        type(self).calls.append((url, deepcopy(kwargs.get("params") or {})))
        if url.endswith("/act_1/assigned_users"):
            return FakeResponse({"data": [{"id": "meta-user-1", "name": "Owner", "tasks": ["ADVERTISE"], "permitted_tasks": ["ANALYZE"]}]})
        if url.endswith("/act_1"):
            return FakeResponse({
                "id": "act_1",
                "name": "اماسي",
                "account_status": 1,
                "disable_reason": 0,
                "currency": "SAR",
                "timezone_name": "Asia/Riyadh",
                "business": {"id": "business-1", "name": "Amasi"},
            })
        raise AssertionError(url)


@pytest.mark.asyncio
async def test_readiness_proves_scope_and_account_task_without_provider_write(monkeypatch):
    FakeClient.calls = []
    monkeypatch.setattr(readiness, "_credential", lambda *args: None)

    async def credential(*args):
        return "opaque-token"

    async def debug(*args):
        return {
            "is_valid": True,
            "user_id": "meta-user-1",
            "scopes": ["ads_read", "ads_management", "business_management"],
        }

    async def selection(*args):
        return {
            "accounts": [{
                "account_id": "act_1",
                "display_name": "اماسي",
                "account_status": 1,
                "selected": True,
            }]
        }

    monkeypatch.setattr(readiness, "_credential", credential)
    monkeypatch.setattr(readiness, "debug_meta_token", debug)
    monkeypatch.setattr(readiness, "get_meta_account_selection", selection)
    monkeypatch.setattr(readiness.httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(readiness, "meta_appsecret_proof", lambda token: "proof")
    monkeypatch.setattr(readiness, "meta_graph_base", lambda: "https://graph.facebook.com/v25.0")

    result = await readiness.inspect_meta_management_readiness(object(), "owner-1")

    assert result["write_ready"] is True
    assert all(result["capabilities"].values())
    assert result["accounts"][0]["tasks"] == ["ADVERTISE", "ANALYZE"]
    assert result["provider_write_reached"] is False
    assert result["campaign_write_reached"] is False
    assert all(call[1]["appsecret_proof"] == "proof" for call in FakeClient.calls)
    assigned_call = next(call for call in FakeClient.calls if call[0].endswith("/assigned_users"))
    assert assigned_call[1]["business"] == "business-1"
    assert "permitted_tasks" in assigned_call[1]["fields"]
    assert "opaque-token" not in repr(result)


@pytest.mark.asyncio
async def test_readiness_blocks_when_role_tasks_cannot_be_proven(monkeypatch):
    class NoRoleClient(FakeClient):
        async def get(self, url, **kwargs):
            if url.endswith("/assigned_users"):
                return FakeResponse({"error": {"code": 100}}, 400)
            return await super().get(url, **kwargs)

    async def credential(*args):
        return "opaque-token"

    async def debug(*args):
        return {
            "is_valid": True,
            "user_id": "meta-user-1",
            "scopes": ["ads_read", "ads_management", "business_management"],
        }

    async def selection(*args):
        return {"accounts": [{"account_id": "act_1", "account_status": 1, "selected": True}]}

    monkeypatch.setattr(readiness, "_credential", credential)
    monkeypatch.setattr(readiness, "debug_meta_token", debug)
    monkeypatch.setattr(readiness, "get_meta_account_selection", selection)
    monkeypatch.setattr(readiness.httpx, "AsyncClient", NoRoleClient)
    monkeypatch.setattr(readiness, "meta_appsecret_proof", lambda token: "proof")
    monkeypatch.setattr(readiness, "meta_graph_base", lambda: "https://graph.facebook.com/v25.0")

    result = await readiness.inspect_meta_management_readiness(object(), "owner-1")
    assert result["write_ready"] is False
    assert not any(result["capabilities"].values())
    assert result["accounts"][0]["role_verified"] is False
    assert result["accounts"][0]["errors"] == ["100"]


class _RawMetaWire:
    account='act_1234567890'
    owner='raw-meta-owner'

    def __init__(self,db):
        import asyncio
        self.db=db
        self.requests=[]
        self.clients=[]
        self.action=None
        self.payloads=[]
        self.status=200
        self.entered=asyncio.Event()
        self.release=asyncio.Event()
        self.block=False
        self.packet=None
        self.headers={}
        self.streams=[]
        self.block_stream=False
        self.stream_entered=asyncio.Event()
        self.value={'id':self.account,'currency':'SAR','timezone_name':'Asia/Riyadh',
                    'spend_cap':'0','amount_spent':'0001.25'}

    async def respond(self,request):
        import httpx
        assert request.method=='GET' and request.url.host=='graph.facebook.com'
        assert request.url.path=='/v25.0/'+self.account
        self.requests.append(request)
        self.entered.set()
        if self.block:
            await self.release.wait()
        number=len(self.requests)
        if self.action:
            await self.action(number)
        if self.packet is not None:
            stream=_RawMetaStream(self.packet,self if self.block_stream else None)
            self.streams.append(stream)
            return httpx.Response(self.status,stream=stream,headers=self.headers)
        value=self.payloads[min(number-1,len(self.payloads)-1)] if self.payloads else self.value
        return httpx.Response(self.status,json=deepcopy(value),headers=self.headers)

    async def observe(self,**kwargs):
        return await readiness.read_meta_account_cap_raw_observation(self.db,self.owner,self.account,**kwargs)


class _RawMetaStream(httpx.AsyncByteStream):
    def __init__(self,data,wire=None):
        self.data=data
        self.wire=wire
        self.closed=False

    async def __aiter__(self):
        for position in range(0,len(self.data),8192):
            yield self.data[position:position+8192]
            if self.wire is not None:
                self.wire.stream_entered.set()
                await self.wire.release.wait()

    async def aclose(self):
        self.closed=True


@pytest.fixture
def raw_meta_wire(monkeypatch):
    from contextlib import asynccontextmanager
    from datetime import datetime,timedelta,timezone
    import httpx
    import os
    from cryptography.fernet import Fernet
    from motor.motor_asyncio import AsyncIOMotorClient
    from uuid import uuid4
    from integrations_control_center import meta_oauth_security as oauth

    uri=os.environ.get('GOOGLE_ADS_TEST_MONGO_URI')
    if not uri:
        pytest.skip('Set existing GOOGLE_ADS_TEST_MONGO_URI for disposable loopback Mongo')
    if not uri.startswith(('mongodb://127.0.0.1:','mongodb://localhost:')):
        raise ValueError('Raw Meta tests require disposable loopback Mongo')
    monkeypatch.setenv('META_TOKEN_ENC_KEY',Fernet.generate_key().decode('ascii'))
    monkeypatch.setenv('META_BUSINESS_APP_SECRET','synthetic-meta-secret')
    monkeypatch.setenv('META_GRAPH_API_VERSION','v25.0')
    real_client=httpx.AsyncClient

    @asynccontextmanager
    async def opened():
        client=AsyncIOMotorClient(uri,tz_aware=True,serverSelectionTimeoutMS=2000)
        name='synthetic_raw_meta_'+uuid4().hex
        db=client[name]
        wire=_RawMetaWire(db)
        wire.http_client=real_client
        def transport(*args,**kwargs):
            assert kwargs.get('transport') is None
            kwargs['transport']=httpx.MockTransport(wire.respond)
            result=real_client(*args,**kwargs)
            wire.clients.append(result)
            return result
        monkeypatch.setattr(httpx,'AsyncClient',transport)
        try:
            await db.users.insert_one({'id':wire.owner,'role':'owner','is_active':True})
            await db.mezan_integrations_v2.insert_one({'user_id':wire.owner,'provider':'meta_ads',
                'connection_status':'connected','connection_provenance':'api_connection'})
            await db.mezan_integration_accounts_v2.insert_many([
                {'user_id':wire.owner,'provider':'meta_ads','ad_account_id':wire.account,'external_account_id':wire.account,
                 'display_name':'synthetic account','currency':'SAR','timezone':'Asia/Riyadh',
                 'mezan_selected':True,'connection_status':'connected','connection_provenance':'api_connection',
                 'last_observed_at':'2020-01-01T00:00:00+00:00'},
                {'user_id':'foreign-owner','provider':'meta_ads','ad_account_id':wire.account,'external_account_id':wire.account,
                 'mezan_selected':True,'connection_status':'connected','connection_provenance':'api_connection'},
            ])
            await db[oauth.META_CREDENTIALS_COLLECTION].insert_one({'user_id':wire.owner,'provider':'meta_ads',
                'access_token_ciphertext':oauth.encrypt_meta_token('synthetic-meta-token'),
                'access_token_expires_at':datetime.now(timezone.utc)+timedelta(hours=2),
                'scope':['ads_read'],'external_user_id':'synthetic-meta-subject','graph_version':'v25.0',
                'updated_at':datetime(2020,1,1,tzinfo=timezone.utc)})
            await db.synthetic_financial_guard.insert_one({'value':'unchanged'})
            yield wire
        finally:
            for value in wire.clients:
                await value.aclose()
            await client.drop_database(name)
            client.close()
    return opened


async def _raw_meta_records(db):
    return {name:await db[name].find().sort('_id',1).to_list(None) for name in await db.list_collection_names()}


def _assert_raw_meta_non_authorizing(result):
    assert result['authority_eligible'] is False and result['global_budget_evidence_complete'] is False
    assert result['all_account_completeness_proven'] is False
    assert result['units_qualified'] is False and result['zero_semantics_qualified'] is False
    assert result['monetary_unit'] is None and result['zero_semantics'] is None
    assert result['non_atomic'] is True and result['externally_mutable'] is True
    assert not {'remaining','remaining_native','remaining_sar','fx_rate','cap_configured',
                'finite','uncapped','billable_media_lifetime_upper_bound_native'}.intersection(result)


@pytest.mark.asyncio
@pytest.mark.parametrize('raw',['0','0001.2500','NaN'])
async def test_raw_meta_sdk25_strings_are_observed_without_monetary_interpretation(raw_meta_wire,raw):
    from datetime import datetime,timezone

    async with raw_meta_wire() as wire:
        wire.value['spend_cap']=raw
        wire.value['private_payload']='synthetic-private-provider-data'
        before=await _raw_meta_records(wire.db)
        started=datetime.now(timezone.utc)
        result=await wire.observe()
        assert result['status']=='observed'
        assert result['raw']=={'spend_cap':raw,'amount_spent':'0001.25'}
        assert result['api_version']=='v25.0' and result['account_id']==wire.account
        assert result['observation_kind']=='new_native_meta_account_settings_read'
        assert started<=datetime.fromisoformat(result['observed_at'])<=datetime.now(timezone.utc)
        assert result['currency']=='SAR' and result['timezone']=='Asia/Riyadh'
        _assert_raw_meta_non_authorizing(result)
        assert len(wire.requests)==2 and all(value.is_closed for value in wire.clients)
        assert await _raw_meta_records(wire.db)==before
        assert not any(value in repr(result) for value in ['synthetic-meta-token','synthetic-meta-subject',
            'synthetic-private-provider-data','access_token_ciphertext',wire.owner])


@pytest.mark.asyncio
async def test_original_meta_get_default_control_uses_native_credential_and_transport(raw_meta_wire):
    async with raw_meta_wire() as wire:
        before=await _raw_meta_records(wire.db)
        token=await readiness._credential(wire.db,wire.owner,readiness._now())
        async with readiness.httpx.AsyncClient(timeout=20.0) as client:
            payload,error=await readiness._graph_get(client,token,wire.account,
                fields='id,currency,timezone_name,spend_cap,amount_spent')
        assert error is None and payload['spend_cap']=='0'
        assert len(wire.requests)==1
        assert await _raw_meta_records(wire.db)==before


def _assert_raw_meta_unknown(result):
    import json
    _assert_raw_meta_non_authorizing(result)
    assert result['status']=='unknown'
    assert all(result[key] is None for key in ('raw','currency','timezone','observed_at','source_digest','api_version'))
    assert not any(secret in json.dumps(result) for secret in (
        'synthetic-meta-token','synthetic-meta-subject','synthetic-private-provider-data','access_token_ciphertext'))


@pytest.mark.asyncio
@pytest.mark.parametrize('case',[
    'owner_absent','owner_disabled','owner_inactive','owner_deleted','owner_staff','owner_duplicate',
    'connection_absent','connection_duplicate','connection_reauth','connection_manual',
    'account_foreign','account_duplicate','account_unselected','account_reauth','account_manual',
    'account_alias_mismatch','account_numeric_type','credential_absent','credential_duplicate',
    'credential_expired','credential_invalid','permission_missing','permission_malformed',
    'selection_over_limit','unsupported_api','invalid_api',
])
async def test_raw_meta_requires_unique_native_owner_selection_and_read_credential(raw_meta_wire,monkeypatch,case):
    from datetime import datetime,timedelta,timezone
    from integrations_control_center import meta_oauth_security as oauth
    async with raw_meta_wire() as wire:
        owner={'id':wire.owner}
        binding={'user_id':wire.owner,'provider':'meta_ads'}
        accounts=wire.db.mezan_integration_accounts_v2
        credentials=wire.db[oauth.META_CREDENTIALS_COLLECTION]
        if case=='owner_absent':
            await wire.db.users.delete_one(owner)
        elif case=='owner_duplicate':
            row=await wire.db.users.find_one(owner)
            row.pop('_id')
            await wire.db.users.insert_one(row)
        elif case.startswith('owner_'):
            change={'owner_disabled':{'disabled':True},'owner_inactive':{'is_active':False},
                'owner_deleted':{'deleted_at':'2020-01-01'},'owner_staff':{'role':'staff'}}[case]
            await wire.db.users.update_one(owner,{'$set':change})
        elif case=='connection_absent':
            await wire.db.mezan_integrations_v2.delete_one(binding)
        elif case=='connection_duplicate':
            row=await wire.db.mezan_integrations_v2.find_one(binding)
            row.pop('_id')
            await wire.db.mezan_integrations_v2.insert_one(row)
        elif case.startswith('connection_'):
            change={'connection_reauth':{'needs_reauth':True},'connection_manual':{'connection_provenance':'manual'}}[case]
            await wire.db.mezan_integrations_v2.update_one(binding,{'$set':change})
        elif case=='account_foreign':
            await accounts.delete_one(binding)
        elif case=='account_duplicate':
            row=await accounts.find_one(binding)
            row.pop('_id')
            await accounts.insert_one(row)
        elif case.startswith('account_'):
            change={'account_unselected':{'mezan_selected':False},'account_reauth':{'connection_status':'needs_reauth'},
                'account_manual':{'connection_provenance':'manual'},'account_alias_mismatch':{'external_account_id':'act_99'},
                'account_numeric_type':{'ad_account_id':1234567890,'external_account_id':1234567890}}[case]
            await accounts.update_one(binding,{'$set':change})
        elif case=='credential_absent':
            await credentials.delete_one(binding)
        elif case=='credential_duplicate':
            row=await credentials.find_one(binding)
            row.pop('_id')
            await credentials.insert_one(row)
        elif case=='credential_expired':
            await credentials.update_one(binding,{'$set':{'access_token_expires_at':datetime.now(timezone.utc)-timedelta(seconds=1)}})
        elif case=='credential_invalid':
            await credentials.update_one(binding,{'$set':{'access_token_ciphertext':'synthetic-invalid-ciphertext'}})
        elif case.startswith('permission_'):
            scopes=[] if case=='permission_missing' else 'ads_read'
            await credentials.update_one(binding,{'$set':{'scope':scopes}})
        elif case=='selection_over_limit':
            await accounts.insert_many([dict(binding,ad_account_id='act_'+str(100+i),external_account_id='act_'+str(100+i),
                mezan_selected=True,connection_status='connected',connection_provenance='api_connection') for i in range(20)])
        elif case=='unsupported_api':
            monkeypatch.setenv('META_GRAPH_API_VERSION','v27.0')
        elif case=='invalid_api':
            monkeypatch.setenv('META_GRAPH_API_VERSION','not-an-api')
        before=await _raw_meta_records(wire.db)
        result=await wire.observe()
        _assert_raw_meta_unknown(result)
        assert wire.requests==[]
        assert await _raw_meta_records(wire.db)==before


@pytest.mark.asyncio
async def test_raw_meta_native_numeric_string_account_alias_is_selected_without_coercing_types(raw_meta_wire):
    async with raw_meta_wire() as wire:
        await wire.db.mezan_integration_accounts_v2.update_one({'user_id':wire.owner},
            {'$set':{'ad_account_id':wire.account[4:],'external_account_id':wire.account[4:]}})
        before=await _raw_meta_records(wire.db)
        result=await wire.observe()
        assert result['status']=='observed' and result['account_id']==wire.account
        _assert_raw_meta_non_authorizing(result)
        assert await _raw_meta_records(wire.db)==before


@pytest.mark.asyncio
@pytest.mark.parametrize('case',[
    'owner_disabled','connection_reauth','permission_epoch','selection_changed','selected_set_changed',
    'integration_identity_changed','credential_rotated','credential_scope_changed','credential_subject_changed',
    'account_replaced','credential_duplicate','api_changed',
])
@pytest.mark.parametrize('change_at',[1,2])
async def test_raw_meta_rechecks_source_bindings_after_native_get_without_timestamp_fence(raw_meta_wire,monkeypatch,case,change_at):
    from integrations_control_center import meta_oauth_security as oauth
    async with raw_meta_wire() as wire:
        guard=await wire.db.synthetic_financial_guard.find_one()
        binding={'user_id':wire.owner,'provider':'meta_ads'}
        async def change(number):
            if number!=change_at:
                return
            if case=='owner_disabled':
                await wire.db.users.update_one({'id':wire.owner},{'$set':{'disabled':True}})
            elif case=='connection_reauth':
                await wire.db.mezan_integrations_v2.update_one(binding,{'$set':{'needs_reauth':True}})
            elif case=='permission_epoch':
                await wire.db.mezan_integrations_v2.update_one(binding,{'$set':{'permission_observation_id':'new-observation'}})
            elif case=='selection_changed':
                await wire.db.mezan_integration_accounts_v2.update_one(binding,{'$set':{'mezan_selected':False}})
            elif case=='selected_set_changed':
                await wire.db.mezan_integration_accounts_v2.insert_one(dict(binding,ad_account_id='act_99',external_account_id='act_99',
                    mezan_selected=True,connection_status='connected',connection_provenance='api_connection'))
            elif case=='integration_identity_changed':
                await wire.db.mezan_integration_accounts_v2.update_one(binding,{'$set':{'mezan_integration_account_id':'new-binding'}})
            elif case=='account_replaced':
                row=await wire.db.mezan_integration_accounts_v2.find_one(binding)
                await wire.db.mezan_integration_accounts_v2.delete_one({'_id':row.pop('_id')})
                await wire.db.mezan_integration_accounts_v2.insert_one(row)
            elif case=='api_changed':
                monkeypatch.setenv('META_GRAPH_API_VERSION','v27.0')
            elif case=='credential_duplicate':
                row=await wire.db[oauth.META_CREDENTIALS_COLLECTION].find_one(binding)
                row.pop('_id')
                await wire.db[oauth.META_CREDENTIALS_COLLECTION].insert_one(row)
            else:
                changes={'credential_rotated':{'access_token_ciphertext':oauth.encrypt_meta_token('different-synthetic-token')},
                    'credential_scope_changed':{'scope':['ads_management']},
                    'credential_subject_changed':{'external_user_id':'different-subject'}}[case]
                await wire.db[oauth.META_CREDENTIALS_COLLECTION].update_one(binding,{'$set':changes})
        wire.action=change
        result=await wire.observe()
        _assert_raw_meta_unknown(result)
        assert len(wire.requests)==change_at
        assert await wire.db.synthetic_financial_guard.find_one()==guard
        assert all(value.is_closed for value in wire.clients)


@pytest.mark.asyncio
@pytest.mark.parametrize('race_at',[1,2,3,4])
async def test_raw_meta_actual_native_credential_token_must_match_fingerprinted_ciphertext(raw_meta_wire,race_at):
    from integrations_control_center import meta_oauth_security as oauth
    async with raw_meta_wire() as wire:
        before=await _raw_meta_records(wire.db)
        native=wire.db[oauth.META_CREDENTIALS_COLLECTION]
        binding={'user_id':wire.owner,'provider':'meta_ads'}
        source=await native.find_one(binding)
        replacement=oauth.encrypt_meta_token('different-synthetic-token')
        calls=[]
        class CredentialReadBoundary:
            def __getattr__(self,name):
                return getattr(native,name)
            async def find_one(self,*args,**kwargs):
                # A real source race exactly at the original credential helper's
                # Mongo boundary; the helper/selection/GET logic is untouched.
                calls.append(True)
                if len(calls)!=race_at:
                    return await native.find_one(*args,**kwargs)
                await native.update_one(binding,{'$set':{'access_token_ciphertext':replacement}})
                try:
                    return await native.find_one(*args,**kwargs)
                finally:
                    await native.update_one(binding,{'$set':{'access_token_ciphertext':source['access_token_ciphertext']}})
        class DatabaseBoundary:
            def __getitem__(self,name):
                return CredentialReadBoundary() if name==oauth.META_CREDENTIALS_COLLECTION else wire.db[name]
            def __getattr__(self,name):
                return getattr(wire.db,name)
        result=await readiness.read_meta_account_cap_raw_observation(DatabaseBoundary(),wire.owner,wire.account)
        _assert_raw_meta_unknown(result)
        assert result['reason']=='credential_changed' and len(calls)==race_at
        assert len(wire.requests)==max(0,race_at-2)
        assert all(value.is_closed for value in wire.clients)
        assert await _raw_meta_records(wire.db)==before


@pytest.mark.asyncio
@pytest.mark.parametrize('field,value',[
    ('spend_cap',None),('spend_cap',0),('spend_cap',False),('spend_cap',[]),('spend_cap',{}),
    ('spend_cap',''),('spend_cap','x'*257),('spend_cap','1\n2'),('amount_spent',None),('amount_spent',1.5),
    ('currency',None),('currency','sar'),('currency','SARX'),('timezone_name','Unknown/Zone'),
    ('timezone_name',False),('id','act_99'),('id',1234567890),
])
async def test_raw_meta_missing_or_wrong_wire_fields_cannot_be_observed(raw_meta_wire,field,value):
    async with raw_meta_wire() as wire:
        wire.value[field]=value
        before=await _raw_meta_records(wire.db)
        result=await wire.observe()
        _assert_raw_meta_unknown(result)
        assert len(wire.requests)==1 and await _raw_meta_records(wire.db)==before


@pytest.mark.asyncio
@pytest.mark.parametrize('field',['spend_cap','amount_spent','currency','timezone_name'])
async def test_raw_meta_actual_returned_fields_are_fingerprinted_twice_not_updated_time(raw_meta_wire,field):
    async with raw_meta_wire() as wire:
        first=dict(wire.value,updated_time='2020-01-01T00:00:00+00:00')
        second=dict(first,**{field:{'spend_cap':'7','amount_spent':'8','currency':'USD','timezone_name':'UTC'}[field]})
        wire.payloads=[first,second]
        before=await _raw_meta_records(wire.db)
        result=await wire.observe()
        _assert_raw_meta_unknown(result)
        assert result['reason']=='native_fields_changed' and len(wire.requests)==2
        assert await _raw_meta_records(wire.db)==before


@pytest.mark.asyncio
@pytest.mark.parametrize('case',['forbidden','redirect','error','invalid_json','root_list','missing_field'])
async def test_raw_meta_native_provider_errors_stay_unknown_without_redirect_retry_or_echo(raw_meta_wire,case):
    import json
    async with raw_meta_wire() as wire:
        if case=='forbidden':
            wire.status=403
            wire.value={'error':{'message':'synthetic-private-provider-data'}}
        elif case=='redirect':
            wire.status=302
            wire.headers={'Location':'https://foreign.invalid/secret'}
        elif case=='error':
            wire.value={'error':{'message':'synthetic-private-provider-data'}}
        elif case=='invalid_json':
            wire.packet=b'{synthetic-private-provider-data'
        elif case=='root_list':
            wire.packet=json.dumps([wire.value]).encode()
        else:
            wire.value.pop('spend_cap')
        before=await _raw_meta_records(wire.db)
        result=await wire.observe()
        _assert_raw_meta_unknown(result)
        assert len(wire.requests)==1
        assert all(client.is_closed for client in wire.clients)
        assert all(stream.closed for stream in wire.streams)
        assert await _raw_meta_records(wire.db)==before


@pytest.mark.asyncio
@pytest.mark.parametrize('case',['single_overflow_lying_header','combined_overflow','combined_exact_limit','lying_large_header'])
async def test_raw_meta_two_reads_share_actual_128kib_stream_budget(raw_meta_wire,case):
    import json
    async with raw_meta_wire() as wire:
        base=json.dumps(dict(wire.value,padding=''),separators=(',',':')).encode()
        cap=128*1024
        length={'single_overflow_lying_header':cap+1,'combined_overflow':cap//2+1,
                'combined_exact_limit':cap//2,'lying_large_header':len(base)}[case]
        wire.packet=json.dumps(dict(wire.value,padding='x'*(length-len(base))),separators=(',',':')).encode()
        assert len(wire.packet)==length
        wire.headers={'Content-Length':'1' if case=='single_overflow_lying_header' else str(cap*9)}
        before=await _raw_meta_records(wire.db)
        result=await wire.observe()
        if case in ('combined_exact_limit','lying_large_header'):
            assert result['status']=='observed' and len(wire.requests)==2
            _assert_raw_meta_non_authorizing(result)
        else:
            _assert_raw_meta_unknown(result)
            assert len(wire.requests)==(1 if case=='single_overflow_lying_header' else 2)
        assert all(stream.closed for stream in wire.streams)
        assert all(client.is_closed for client in wire.clients)
        assert await _raw_meta_records(wire.db)==before


@pytest.mark.asyncio
async def test_original_meta_get_default_keeps_its_existing_unbounded_buffered_branch(raw_meta_wire):
    import json
    async with raw_meta_wire() as wire:
        # Compatibility control only; the new observation always opts into its
        # stricter global cap. Existing native callers keep their old contract.
        wire.packet=json.dumps(dict(wire.value,padding='x'*(128*1024))).encode()
        token=await readiness._credential(wire.db,wire.owner,readiness._now())
        before=await _raw_meta_records(wire.db)
        async with readiness.httpx.AsyncClient(timeout=20.0) as client:
            payload,error=await readiness._graph_get(client,token,wire.account,fields='id,spend_cap')
        assert error is None and len(payload['padding'])==128*1024
        assert len(wire.requests)==1 and all(stream.closed for stream in wire.streams)
        assert await _raw_meta_records(wire.db)==before


@pytest.mark.asyncio
@pytest.mark.parametrize('case',['expired','bool','nan','infinite'])
async def test_raw_meta_invalid_or_expired_deadline_does_not_start_native_read(raw_meta_wire,case):
    import asyncio
    async with raw_meta_wire() as wire:
        deadline={'expired':asyncio.get_running_loop().time()-1,'bool':True,'nan':float('nan'),'infinite':float('inf')}[case]
        before=await _raw_meta_records(wire.db)
        result=await wire.observe(deadline=deadline)
        _assert_raw_meta_unknown(result)
        assert wire.requests==[] and await _raw_meta_records(wire.db)==before


@pytest.mark.asyncio
@pytest.mark.parametrize('case',['naive','future','stale','not_datetime'])
async def test_raw_meta_invalid_observation_clock_cannot_restamp_saved_spend(raw_meta_wire,monkeypatch,case):
    from datetime import datetime,timedelta,timezone
    values={'naive':datetime.now(),'future':datetime.now(timezone.utc)+timedelta(hours=1),
        'stale':datetime(2020,1,1,tzinfo=timezone.utc),'not_datetime':'2026-12-27'}
    async with raw_meta_wire() as wire:
        monkeypatch.setattr(readiness,'_now',lambda:values[case])
        before=await _raw_meta_records(wire.db)
        result=await wire.observe()
        _assert_raw_meta_unknown(result)
        assert result['reason']=='invalid_observation_clock' and wire.requests==[]
        assert await _raw_meta_records(wire.db)==before


@pytest.mark.asyncio
async def test_raw_meta_caller_deadline_limits_whole_native_operation_and_closes_client(raw_meta_wire):
    import asyncio
    async with raw_meta_wire() as wire:
        wire.block=True
        before=await _raw_meta_records(wire.db)
        loop=asyncio.get_running_loop()
        task=asyncio.create_task(wire.observe(deadline=loop.time()+0.15))
        await asyncio.wait_for(wire.entered.wait(),timeout=1)
        result=await task
        _assert_raw_meta_unknown(result)
        assert result['reason']=='read_timeout' and len(wire.requests)==1
        assert all(client.is_closed for client in wire.clients)
        assert await _raw_meta_records(wire.db)==before


@pytest.mark.asyncio
@pytest.mark.parametrize('case',['cancel','outer_timeout'])
async def test_raw_meta_external_cancellation_propagates_and_closes_native_client(raw_meta_wire,case):
    import asyncio
    async with raw_meta_wire() as wire:
        wire.block=True
        before=await _raw_meta_records(wire.db)
        if case=='cancel':
            task=asyncio.create_task(wire.observe())
            await asyncio.wait_for(wire.entered.wait(),timeout=1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(wire.observe(),timeout=0.15)
        assert len(wire.requests)==1 and all(client.is_closed for client in wire.clients)
        assert await _raw_meta_records(wire.db)==before


@pytest.mark.asyncio
async def test_raw_meta_cancellation_during_stream_closes_response_and_client(raw_meta_wire):
    import asyncio
    import json
    async with raw_meta_wire() as wire:
        wire.block_stream=True
        wire.packet=json.dumps(dict(wire.value,padding='x'*9000)).encode()
        before=await _raw_meta_records(wire.db)
        task=asyncio.create_task(wire.observe())
        await asyncio.wait_for(wire.stream_entered.wait(),timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert len(wire.requests)==1 and len(wire.streams)==1
        assert wire.streams[0].closed and all(client.is_closed for client in wire.clients)
        assert await _raw_meta_records(wire.db)==before


@pytest.mark.asyncio
async def test_raw_meta_total_deadline_also_bounds_original_credential_mongo_read(raw_meta_wire):
    import asyncio
    from integrations_control_center import meta_oauth_security as oauth
    async with raw_meta_wire() as wire:
        before=await _raw_meta_records(wire.db)
        entered=asyncio.Event()
        cancelled=asyncio.Event()
        native=wire.db[oauth.META_CREDENTIALS_COLLECTION]
        class CredentialReadBoundary:
            def __getattr__(self,name):
                return getattr(native,name)
            async def find_one(self,*args,**kwargs):
                entered.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    cancelled.set()
                    raise
        class DatabaseBoundary:
            def __getitem__(self,name):
                return CredentialReadBoundary() if name==oauth.META_CREDENTIALS_COLLECTION else wire.db[name]
            def __getattr__(self,name):
                return getattr(wire.db,name)
        deadline=asyncio.get_running_loop().time()+0.15
        result=await readiness.read_meta_account_cap_raw_observation(DatabaseBoundary(),wire.owner,wire.account,deadline=deadline)
        _assert_raw_meta_unknown(result)
        assert entered.is_set() and cancelled.is_set() and result['reason']=='read_timeout'
        assert wire.requests==[] and await _raw_meta_records(wire.db)==before
