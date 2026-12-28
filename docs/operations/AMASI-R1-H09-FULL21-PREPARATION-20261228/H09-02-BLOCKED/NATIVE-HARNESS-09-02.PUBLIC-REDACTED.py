# PRIVACY-REDACTED REVIEW DERIVATIVE; NOT AN APPROVED EXECUTION INPUT.
# Original D-only H09 SHA256: 46acd7567d36287605344c0536445f8d47dd6df7e4d9b18391f2d48ef76e57f4
# Two private-identity literal values are masked; use the original D-only input for any approved execution.
"""Owned loopback R1 native harness. Review-only until Root's exact-byte decision.
No service startup/stop, production URI, provider or source mutation code.
"""
from __future__ import annotations
import argparse,asyncio,contextlib,contextvars,ctypes,functools,hashlib,importlib.util,io,json,os,subprocess,sys,time,traceback,uuid
from copy import deepcopy
from datetime import datetime,timezone
from pathlib import Path
from ctypes import wintypes

SOURCE='0b915a36bc42dc85b5c012fad25e72b159694d3f'
PHASE=contextvars.ContextVar('r1_native_phase',default='background')
CASE=contextvars.ContextVar('r1_native_case',default='bootstrap')
READS={'find','getMore','killCursors','count','distinct'}
CONTROL={'hello','ismaster','isMaster','ping','buildInfo','getCmdLineOpts','commitTransaction','abortTransaction','endSessions'}
WRITES={'insert','update','delete','findAndModify','create','drop','createIndexes','dropIndexes','renameCollection','dropDatabase','bulkWrite','aggregate'}
import threading
ALL_CASE_IDS=tuple(f'N{i:02d}' for i in range(1,22))
MODE_CASE_IDS={'replica':tuple(x for x in ALL_CASE_IDS if x!='N18'),'standalone':('N18',)}

class Refusal(RuntimeError):pass
class CaseBlocked(RuntimeError):pass
class HarnessFailure(Refusal):
 pass
class SourceMismatch(AssertionError):
 pass

def require(value,message):
    if not value:raise Refusal(message)
def sha(raw):return hashlib.sha256(raw).hexdigest()
def utc():return datetime.now(timezone.utc).isoformat()
def save(path,value):path.write_text(json.dumps(value,indent=2,ensure_ascii=True,default=str)+'\n',encoding='utf8')
@contextlib.contextmanager
def phase(name):
    token=PHASE.set(name)
    try:yield
    finally:PHASE.reset(token)

class HeldProcess:
    def __init__(self,receipt,plan):
        require(os.name=='nt','Native Windows OS ownership observer required; no emulation')
        k=ctypes.WinDLL('kernel32',use_last_error=True);self.k=k
        k.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD];k.OpenProcess.restype=wintypes.HANDLE
        k.CloseHandle.argtypes=[wintypes.HANDLE];k.CloseHandle.restype=wintypes.BOOL
        self.handle=k.OpenProcess(0x1000|0x100000,False,int(receipt['pid']))
        require(bool(self.handle),'Cannot hold owned process')
        k.GetProcessTimes.argtypes=[wintypes.HANDLE,*([ctypes.POINTER(wintypes.FILETIME)]*4)];k.GetProcessTimes.restype=wintypes.BOOL
        k.QueryFullProcessImageNameW.argtypes=[wintypes.HANDLE,wintypes.DWORD,wintypes.LPWSTR,ctypes.POINTER(wintypes.DWORD)];k.QueryFullProcessImageNameW.restype=wintypes.BOOL
        k.GetExitCodeProcess.argtypes=[wintypes.HANDLE,ctypes.POINTER(wintypes.DWORD)];k.GetExitCodeProcess.restype=wintypes.BOOL
        self.expected_time=int(receipt['creation_filetime_utc']);self.expected_image=os.path.normcase(str(Path(plan['binary']['path']).resolve()))
        self.check()
    def check(self):
        c,e,k,u=(wintypes.FILETIME() for _ in range(4))
        require(self.k.GetProcessTimes(self.handle,ctypes.byref(c),ctypes.byref(e),ctypes.byref(k),ctypes.byref(u)),'Owned process time query failed')
        require(((int(c.dwHighDateTime)<<32)|int(c.dwLowDateTime))==self.expected_time,'Owned process creation differs')
        size=wintypes.DWORD(32768);buf=ctypes.create_unicode_buffer(size.value)
        require(self.k.QueryFullProcessImageNameW(self.handle,0,buf,ctypes.byref(size)),'Owned executable query failed')
        require(os.path.normcase(str(Path(buf.value).resolve()))==self.expected_image,'Owned executable path differs')
        code=wintypes.DWORD();require(self.k.GetExitCodeProcess(self.handle,ctypes.byref(code)) and code.value==259,'Owned process exited')
    def close(self):
        if self.handle:self.k.CloseHandle(self.handle);self.handle=None

class Harness:
    def __init__(self,args):
        self.args=args;self.root=Path(args.output).resolve();self.planraw=Path(args.plan).read_bytes();self.plan=json.loads(self.planraw)
        require(not sys.flags.optimize,'Assertions must be enabled')
        require(sha(Path(__file__).read_bytes())==args.expected_self_sha256,'Unreviewed harness bytes')
        require(sha(self.planraw)==args.expected_plan_sha256,'Plan differs')
        require(self.plan['source']['head']==SOURCE,'Source differs')
        self.mode=args.mode;require(self.mode in {'replica','standalone'},'Mode invalid')
        evidence=Path(self.plan['evidence_root']).resolve();require(Path(args.output).is_absolute() and self.root.is_relative_to(evidence),'Output outside evidence')
        require(not self.root.exists(),'Preserve earlier run output')
        self.root.mkdir(parents=True,exist_ok=False)
        self.service=Path(self.plan['service_root']).resolve();receiptpath=Path(args.service_receipt).resolve()
        require(receiptpath.parent==self.service and receiptpath.name==self.mode+'-OS-READY.json','Wrong service receipt path')
        receiptbytes=receiptpath.read_bytes();require(sha(receiptbytes)==args.expected_service_receipt_sha256,'Service receipt bytes differ')
        self.receipt=json.loads(receiptbytes)
        require(self.receipt['plan_sha256']==args.expected_plan_sha256 and self.receipt['mode']==self.mode,'Service plan/mode differs')
        require(self.receipt['port']==27837 and self.receipt['bind_ip']=='127.0.0.1','Service endpoint differs')
        layout=next(m for m in self.plan['modes'] if m['name']==self.mode)
        require(os.path.normcase(self.receipt['dbpath'])==os.path.normcase(layout['dbpath']),'Data path differs')
        self.process=HeldProcess(self.receipt,self.plan)
        binary=Path(self.plan['binary']['path']);require(sha(binary.read_bytes())==self.plan['binary']['sha256'],'Binary differs')
        self.source=Path(self.plan['source']['worktree']).resolve();self.backend=self.source/'backend'
        self.env=dict(os.environ,GIT_NO_LAZY_FETCH='1',GIT_OPTIONAL_LOCKS='0')
        def git(*parts):
            p=subprocess.run(['git','--no-optional-locks','-C',str(self.source),*parts],capture_output=True,env=self.env)
            require(p.returncode==0,'Source Git read failed');return p.stdout
        require(git('rev-parse','HEAD').decode().strip()==SOURCE and git('rev-parse','HEAD^{tree}').decode().strip()==self.plan['source']['tree'],'Source Git identity differs')
        require(git('status','--porcelain')==b'','Source is dirty')
        self.bindings=[]
        for path,digest in [('backend/mezan_mcp/inventory_evidence_read.py',self.plan['source']['helper_sha256']),('backend/mezan_mcp/inventory_read.py',self.plan['source']['inventory_read_sha256']),('backend/tests/test_mezan_mcp_inventory_snapshot.py',self.plan['source']['test_module_sha256'])]:
            raw=(self.source/path).read_bytes();gb=git('cat-file','blob',SOURCE+':'+path);require(raw.replace(b'\r\n',b'\n')==gb and sha(raw)==digest,'Physical source differs')
            self.bindings.append({'path':path,'bytes':len(raw),'sha256':sha(raw)})
        fixturepath=Path(args.fixture).resolve();fixturebytes=fixturepath.read_bytes();require(sha(fixturebytes)==args.expected_fixture_sha256,'Fixture bytes differ')
        self.fixturepath=fixturepath
        self.dbname=self.plan['fixture_database'];require(self.dbname=='mezan_r1_native_'+self.plan['fixture_uuid'],'UUID fixture name differs')
        require(self.plan['explicit_uri']=='<FIXED_TEST_URI_REDACTED>','URI differs; no defaults')
        self.args=args;self.roles={name:{'constructors':0,'constructor_returned':False,'state':'never','live':False,'close_attempts':0,'close_method_returned':False,'close_returned':False,'verified_ready':False,'close_receipt_written':False} for name in ('bootstrap','fixture')};self.role_delegates={name:None for name in self.roles};self.role_clients={name:None for name in self.roles};self.constructor_role=None;self.live_max=0;self.replica_init_count=0
        self.client=None;self.db=None;self.created=False;self.allowed_constructor=False;self.client_events=[];self.guards=[];self.commands=[];self.api=[];self.refusals=[];self.source_exec=[];self.metadata=[];self.results=[];self.cleanup={};self.bootstrap={};self.current_release={};self.expected_after=None;self.source_env_before={}
        self.initial={'state':'BEFORE_NATIVE_CLIENT','source':SOURCE,'source_tree':self.plan['source']['tree'],'mode':self.mode,'plan_sha256':args.expected_plan_sha256,'service_receipt_sha256':args.expected_service_receipt_sha256,'self_sha256':args.expected_self_sha256,'fixture_sha256':args.expected_fixture_sha256,'source_bindings':self.bindings,'started_utc':utc(),'read_only_source_not_worker_or_release_acceptance':True}
        save(self.root/'START.json',self.initial)
        attempt=self.service/(self.mode+'-HARNESS-ATTEMPT.json')
        with attempt.open('x',encoding='utf8') as out:json.dump({'state':'ONE_OWNED_ATTEMPT','plan_sha256':args.expected_plan_sha256,'source':SOURCE,'output':str(self.root),'utc':utc()},out)
        self.event_lock=threading.RLock()
        self.wire_sequence=0
        self.started_events={}
        self.observer_errors=[]
        self.observer_save_failed=False
        self.coordinators={}
        self.transition_events=[]
        self.reply_witnesses={}
        self.source_calls=[]
        self.loop=None;self.loop_thread=None
        self.seed_documents={};self.last_snapshot_documents={};self.fixture_docs={}
        selection=self.plan.get('case_selection')
        require(isinstance(selection,dict) and set(selection)=={'replica','standalone'},'Current case selection is required')
        for mode,ids in selection.items():
         require(isinstance(ids,list) and bool(ids) and all(isinstance(x,str) for x in ids) and len(ids)==len(set(ids)) and set(ids)<=set(MODE_CASE_IDS[mode]),'Invalid/duplicate requested case IDs')
        require(selection['standalone']==['N18'],'Standalone case selection differs')
        require(len(self.plan['cases'])==21 and {x['id'] for x in self.plan['cases']}==set(ALL_CASE_IDS),'Fixture case catalogue differs')
        self.requested_ids=list(selection[self.mode])
    def patch(self,obj,name,value):
        old=getattr(obj,name);self.guards.append((obj,name,old));setattr(obj,name,value)
    def restore(self):
        for obj,name,old in reversed(self.guards):setattr(obj,name,old)
        self.guards=[]
    def refuse(self,message):
        self.refusals.append({'case':CASE.get(),'phase':PHASE.get(),'reason':message});raise Refusal(message)
    def audit(self,event,values):
        if event=='socket.gethostname':self.metadata.append(event);return
        if event=='socket.connect':
            address=values[1];
            if not(isinstance(address,tuple) and len(address)>=2 and address[0]=='127.0.0.1' and address[1]==27837):self.refuse('Non-owned TCP connection')
        elif event=='socket.getaddrinfo':
            if values[0] not in {'127.0.0.1',b'127.0.0.1'}:self.refuse('Unexpected DNS')
        elif event in {'socket.bind','socket.listen','socket.sendto','subprocess.Popen','os.system'}:self.refuse('External operation '+event)
        elif event=='open' and values and isinstance(values[0],(str,bytes)):
            name=Path(os.fsdecode(values[0])).name.lower()
            if name=='.env' or name.startswith('.env.'):self.refuse('dotenv read')
        elif event=='import' and values and (str(values[0])=='dotenv' or str(values[0]).startswith('dotenv.')):self.refuse('dotenv import')
        elif event=='exec' and values:
            fn=getattr(values[0],'co_filename','')
            if fn and not fn.startswith('<'):
                p=Path(fn)
                try:rel=p.resolve().relative_to(self.backend)
                except ValueError:return
                if p.is_file():self.source_exec.append({'path':'backend/'+rel.as_posix(),'bytes':p.stat().st_size,'sha256':sha(p.read_bytes())})
    def delegate_role(self,delegate):
        require(delegate is not None,'Missing bound client delegate')
        names=[name for name,value in self.role_delegates.items() if value is delegate]
        require(len(names)==1,'Client delegate outside exact lifecycle roles')
        return names[0]
    def constructor_entry(self,instance,a,kw,*,expected_sync,label,original):
        role=self.constructor_role;ph=PHASE.get()
        event={'class':label,'phase':ph,'role':role,'allowed':False};self.client_events.append(event)
        require(expected_sync and role in {'bootstrap','fixture'},'Unexpected client constructor class or role')
        require(ph==role+'_construct','Unexpected client constructor phase')
        state=self.roles[role]
        require(state['constructors']==0 and not any(x['live'] for x in self.roles.values()),'Client role reused or concurrent lifecycle')
        if role=='fixture':require(self.roles['bootstrap']['constructor_returned'] and self.roles['bootstrap']['verified_ready'] and self.roles['bootstrap']['close_returned'] and self.roles['bootstrap']['close_receipt_written'] and self.roles['bootstrap']['state']=='closed','Fixture construction requires successful bootstrap close')
        require(len(a)==1 and a[0]==self.plan['explicit_uri'],'Constructor URI outside exact loopback')
        options={'connect':False,'serverSelectionTimeoutMS':1500,'connectTimeoutMS':1500,'socketTimeoutMS':5000,'maxPoolSize':4,'minPoolSize':0,'retryWrites':False,'appname':'r1-owned-native-'+role}
        require(set(kw)<=set(options)|{'event_listeners','driver'},'Unreviewed constructor option')
        require(all(k in kw and type(kw[k]) is type(v) and kw[k]==v for k,v in options.items()),'Constructor limits or options differ')
        require(type(kw.get('event_listeners')) is list and len(kw['event_listeners'])==1,'Constructor listener differs')
        driver=kw.get('driver')
        if driver is not None:require(getattr(driver,'name',None)=='Motor' and getattr(driver,'version',None)==self.sdk_expected['motor']['actual_module_version'],'Unexpected Motor delegate driver metadata')
        state.update(constructors=1,state='partial',live=True);self.role_delegates[role]=instance;event['allowed']=True
        self.live_max=max(self.live_max,sum(x['live'] for x in self.roles.values()))
        try:
            result=original(instance,*a,**kw)
            state.update(state='live',constructor_returned=True);return result
        except BaseException as error:
            state.update(state='partial',constructor_error_type=type(error).__name__);raise
    def construct_role(self,role,factory,listener):
        require(self.constructor_role is None,'Nested constructor authorization')
        if role=='fixture':require(self.roles['bootstrap']['constructor_returned'] and self.roles['bootstrap']['verified_ready'] and self.roles['bootstrap']['close_returned'] and self.roles['bootstrap']['close_receipt_written'] and self.roles['bootstrap']['state']=='closed','No fixture after uncertain bootstrap close')
        self.process.check();self.constructor_role=role
        try:
            with phase(role+'_construct'):
                wrapper=factory(self.plan['explicit_uri'],connect=False,serverSelectionTimeoutMS=1500,connectTimeoutMS=1500,socketTimeoutMS=5000,maxPoolSize=4,minPoolSize=0,retryWrites=False,appname='r1-owned-native-'+role,event_listeners=[listener])
            require(self.roles[role]['constructor_returned'] and wrapper.delegate is self.role_delegates[role],'Wrapper delegate identity differs')
            if role=='fixture':require(wrapper is not self.role_clients['bootstrap'] and wrapper.delegate is not self.role_delegates['bootstrap'],'Fixture client is not fresh and distinct')
            self.role_clients[role]=wrapper;return wrapper
        finally:self.constructor_role=None
    def close_role(self,role):
        state=self.roles[role];delegate=self.role_delegates[role]
        if state['constructors']==0:return
        if state['state']=='closed':return
        require(state['close_attempts']==0,'Preserve uncertain prior close; no retry or new client')
        state.update(state='closing',close_attempts=1)
        wrapper=self.role_clients[role]
        try:
            with phase(role+'_close'):
                if wrapper is not None:wrapper.close()
                else:delegate.close()
            require(state['close_method_returned'],'No exact delegate close return observed')
            state.update(state='closed',live=False,close_returned=True)
        except BaseException as error:
            state.update(state='uncertain',close_error_type=type(error).__name__);raise
        finally:
            primary=sys.exc_info()[1]
            try:
                state['close_receipt_written']=True
                save(self.root/('CLIENT-'+role+'-CLOSE-PRIVATE.json'),{k:v for k,v in state.items()})
            except BaseException as save_error:
                state['close_receipt_written']=False
                if primary is None:raise
                primary.add_note('Role close receipt also failed: '+type(save_error).__name__)
    def load_sdk_contract(self):
        spec=self.plan['sdk_provenance'];base=Path(self.args.plan).resolve().parent
        helper=Path(spec['helper_path']).resolve();manifest=Path(spec['manifest_path']).resolve()
        require(helper.parent==base and helper.name=='SDK-PROVENANCE-HELPER-01.py','SDK helper path differs')
        require(manifest.is_relative_to(base) and manifest.stat().st_size<=128*1024,'SDK manifest outside reviewed bounds')
        require(sha(helper.read_bytes())==spec['helper_sha256'] and sha(manifest.read_bytes())==spec['manifest_sha256'],'SDK contract bytes differ')
        self.sdk_expected=json.loads(manifest.read_bytes());ms=importlib.util.spec_from_file_location('r1_runtime_sdk_provenance',helper);self.sdk_helper=importlib.util.module_from_spec(ms);ms.loader.exec_module(self.sdk_helper)
        self.sdk_import_state={'constructor_attempts':0,'import_guard_entries':0}
    async def verify_server(self,client,role):
        self.process.check();record={}
        with phase(role+'_verify'):
            for command in ('buildInfo','getCmdLineOpts','hello'):
                reply=await client.admin.command(command);record[command]=reply
                save(self.root/(role.upper()+'-'+command+'-REPLY-PRIVATE.json'),{'command':command,'role':role,'reply_extended_json':json.loads(self.json_util.dumps(reply))})
        build,opts,hello=record['buildInfo'],record['getCmdLineOpts'],record['hello'];parsed=opts['parsed'];layout=next(x for x in self.plan['modes'] if x['name']==self.mode)
        require(build['version']=='8.0.12','Actual server version differs')
        require(os.path.normcase(str(Path(parsed['storage']['dbPath']).resolve()))==os.path.normcase(str(Path(layout['dbpath']).resolve())),'Actual server data path differs')
        require(parsed['net']['port']==27837 and parsed['net']['bindIp']=='127.0.0.1','Actual server endpoint differs')
        replication=parsed.get('replication',{});require(isinstance(replication,dict),'Invalid replication option object');keys=[k for k in ('replSetName','replSet') if k in replication];names=[replication[k] for k in keys]
        require(all(type(v) is str and bool(v) for v in names),'Invalid replica-set option value')
        if self.mode=='replica':require(bool(names) and all(v==self.plan['replica_set'] for v in names),'Actual set argv differs')
        else:require(not keys and 'setName' not in hello,'Standalone is not standalone')
        self.bootstrap[role+'_verification']=record;return record
    def install_driver_guards(self):
        self.load_sdk_contract()
        self.sdk_pm=self.sdk_helper.capture_pymongo(self.sdk_import_state)
        require(self.sdk_pm==self.sdk_expected['pymongo'],'Runtime original PyMongo origins differ')
        import pymongo
        from pymongo.synchronous.collection import Collection
        from pymongo.synchronous.database import Database
        require('motor.motor_asyncio' not in sys.modules,'Motor aliases must follow actual delegate guards')
        for klass in [getattr(pymongo,'MongoClient',None),getattr(pymongo,'AsyncMongoClient',None)]:
            if not isinstance(klass,type):continue
            original=klass.__init__;label=klass.__module__+'.'+klass.__name__;sync=klass is pymongo.MongoClient
            def guarded(instance,*a,_original=original,_label=label,_sync=sync,**kw):return self.constructor_entry(instance,a,kw,expected_sync=_sync,label=_label,original=_original)
            self.patch(klass,'__init__',guarded)
        original_close=pymongo.MongoClient.close
        def close_owned(client,*a,**kw):
            role=self.delegate_role(client);state=self.roles[role]
            require(PHASE.get()==role+'_close' and state['state']=='closing','Client close outside exact lifecycle gate')
            result=original_close(client,*a,**kw);state['close_method_returned']=True;return result
        self.patch(pymongo.MongoClient,'close',close_owned)
        original_drop=pymongo.MongoClient.drop_database
        def drop_owned(client,name,*a,**kw):
            require(self.delegate_role(client)=='fixture' and self.roles['fixture']['state']=='live' and self.roles['fixture']['verified_ready'] and name==self.dbname and PHASE.get()=='fixture_cleanup','Drop outside exact live fixture cleanup')
            return original_drop(client,name,*a,**kw)
        self.patch(pymongo.MongoClient,'drop_database',drop_owned)
        writes={'insert_one','insert_many','update_one','update_many','replace_one','delete_one','delete_many','bulk_write','find_one_and_update','find_one_and_replace','find_one_and_delete','create_index','create_indexes','drop_index','drop_indexes','drop','rename'};reads={'find','find_one','aggregate','count_documents','estimated_document_count','distinct'}
        for name in sorted(writes|reads):
            if not hasattr(Collection,name):continue
            original=getattr(Collection,name)
            def operation(coll,*a,_original=original,_name=name,**kw):
                ph=PHASE.get();require(self.delegate_role(coll.database.client)=='fixture' and self.roles['fixture']['state']=='live' and self.roles['fixture']['verified_ready'],'Business collection belongs only to live fixture delegate')
                require(coll.database.name==self.dbname and coll.name in self.fixture.COLLECTIONS,'Collection outside exact UUID or fixed list')
                self.api.append({'case':CASE.get(),'phase':ph,'collection':coll.name,'method':_name,'client_role':'fixture'})
                if _name in writes and ph not in {'fixture_seed','fixture_mutation','fixture_cleanup'}:self.refuse('Source/business write API')
                if ph=='source_read':
                    if _name not in {'find','find_one'}:self.refuse('Unexpected source collection API')
                    query=a[0] if a else kw.get('filter',{});require(isinstance(query,dict),'Source query is not literal mapping')
                    if coll.name=='users':require(query.get('id')==self.plan['synthetic_owner'],'Unbound users query')
                    elif coll.name=='mezan_mcp_actor_bindings_v1':require(query.get('_id')==self.binding_key,'Unbound binding query')
                    elif coll.name=='operational_inventory_read_models_v1':require(query.get('_id')==self.plan['synthetic_owner'] and query.get('owner_id')==self.plan['synthetic_owner'],'Unbound metadata query')
                    elif coll.name=='operational_inventory_read_pages_v1':require(query.get('owner_id')==self.plan['synthetic_owner'] and query.get('generation')==self.generation,'Unbound page query')
                    else:require(query.get('user_id')==self.plan['synthetic_owner'],'Unbound native query')
                return _original(coll,*a,**kw)
            self.patch(Collection,name,operation)
        for name in ['create_collection','drop_collection','list_collection_names','list_collections','command','drop_database']:
            if not hasattr(Database,name):continue
            original=getattr(Database,name)
            def database_op(db,*a,_original=original,_name=name,**kw):
                role=self.delegate_role(db.client);state=self.roles[role];ph=PHASE.get()
                if _name=='command':
                    raw=a[0] if a else kw.get('command');command=next(iter(raw)) if isinstance(raw,dict) else raw
                    if db.name=='admin':
                        if ph in {role+'_verify','bootstrap_init'}:require(state['state']=='live' and state['constructor_returned'],'Admin verification requires exact live role')
                        allowed=(ph==role+'_verify' and command in {'hello','ping','buildInfo','getCmdLineOpts'}) or (ph==role+'_close' and command=='endSessions') or (role=='fixture' and ph=='fixture_cleanup' and command=='endSessions')
                        if role=='bootstrap' and ph=='bootstrap_init' and command=='replSetInitiate':
                            expected={'replSetInitiate':{'_id':self.plan['replica_set'],'members':[{'_id':0,'host':'127.0.0.1:27837'}]}}
                            require(self.mode=='replica' and raw==expected and self.replica_init_count==0,'Replica init outside exact reviewed request')
                            self.replica_init_count+=1;allowed=True
                        require(allowed,'Unapproved role/admin command')
                    else:require(role=='fixture' and state['state']=='live' and state['verified_ready'] and db.name==self.dbname and ph!='source_read','Unexpected raw source command')
                else:
                    require(role=='fixture' and state['state']=='live' and state['verified_ready'] and db.name==self.dbname,'Database outside live fixture UUID')
                    if _name in {'create_collection','drop_collection','drop_database'}:require(ph in {'fixture_seed','fixture_cleanup'},'Unexpected database write API')
                    if ph=='source_read':self.refuse('Source database escape')
                return _original(db,*a,**kw)
            self.patch(Database,name,database_op)
        return pymongo
    def sdk_cached_capability(self,stage,hello,*,client=None,role='fixture'):
        require(role in self.roles and self.roles[role]['state']=='live','SDK cache sample needs live role')
        observed=self.client if client is None else client
        require(observed is self.role_clients[role] and observed.delegate is self.role_delegates[role],'SDK sample client differs from exact role')
        prefix='fixture-poll-' if stage.startswith('fixture-poll-') else 'replica-poll-'
        known_stage=stage in {'pre-init','standalone-hello','fixture-hello','pre-N01','pre-N20','pre-N18'}
        if stage.startswith(prefix):
            number=stage[len(prefix):]
            known_stage=number.isascii() and number.isdecimal() and 1<=int(number)<=201
        require(known_stage,'Unexpected SDK capability sample stage')
        samples=self.bootstrap.setdefault('sdk_cached_capability_samples',[])
        require(len(samples)<205,'SDK capability sample cap exceeded')
        target=self.root/('SDK-CACHED-'+stage+'-PRIVATE.json')
        require(not target.exists(),'Preserve original SDK capability sample')
        sample={'stage':stage,'sampled_utc':utc(),'sampled_monotonic':time.monotonic(),'cache_source':'same existing client of named lifecycle role public immutable topology_description','client_role':role,'read_only_property_observation':True,'capture_complete':False,'replica_readiness_proven':False}
        try:
            description=observed.topology_description
            cached=description.logical_session_timeout_minutes
            topology_name=description.topology_type_name
            require(cached is None or type(cached) is int,'Invalid public cached session scalar')
            require(type(topology_name) is str and len(topology_name)<=64,'Invalid public topology name')
            servers=description.server_descriptions()
            require(type(servers) is dict and len(servers)<=1,'Unexpected cached server set')
            known=[]
            for address,server in servers.items():
                require(type(address) is tuple and len(address)==2 and type(address[0]) is str and type(address[1]) is int,'Invalid cached server address')
                require(address==('127.0.0.1',27837) and server.address==address,'Cached server outside exact owned endpoint')
                server_type=server.server_type_name;server_set=server.replica_set_name;server_ttl=server.logical_session_timeout_minutes;writable=server.is_writable
                require(type(server_type) is str and len(server_type)<=64,'Invalid cached server type')
                require(server_set is None or type(server_set) is str and len(server_set)<=128,'Invalid cached replica-set name')
                require(server_ttl is None or type(server_ttl) is int,'Invalid cached server session scalar')
                require(type(writable) is bool,'Invalid cached server writeability scalar')
                require(server_set is None or self.mode=='replica' and server_set==self.plan['replica_set'],'Cached set identity mismatch')
                known.append({'address':list(address),'server_type_name':server_type,'replica_set_name':server_set,'logical_session_timeout_minutes':server_ttl,'is_writable':writable})
            hello_ttl=hello.get('logicalSessionTimeoutMinutes')
            sample.update(topology_type_name=topology_name,logical_session_timeout_minutes=cached,cached_scalar_type=type(cached).__name__,positive_integer_capability=type(cached) is int and cached>0,known_servers=known,hello_logical_session_timeout_minutes=hello_ttl if type(hello_ttl) is int else None,hello_session_scalar_type=type(hello_ttl).__name__)
            sample['replica_readiness_proven']=(self.mode=='replica' and type(cached) is int and cached>0 and type(hello_ttl) is int and hello_ttl>0 and cached==hello_ttl and hello.get('setName')==self.plan['replica_set'] and hello.get('isWritablePrimary') is True and len(known)==1 and known[0]['server_type_name']=='RSPrimary' and known[0]['replica_set_name']==self.plan['replica_set'] and known[0]['logical_session_timeout_minutes']==hello_ttl and known[0]['is_writable'] is True)
            sample['capture_complete']=True
            require(len(json.dumps(sample,ensure_ascii=True).encode())<=8192,'SDK capability sample byte cap')
            save(target,sample);samples.append(sample);return sample
        except BaseException as capture_error:
            failure={'stage':stage,'capture_complete':False,'capture_error_type':type(capture_error).__name__,'same_client_only':True}
            try:
                failure_target=self.root/('SDK-CACHED-'+stage+'-CAPTURE-ERROR-PRIVATE.json')
                require(not failure_target.exists(),'Preserve original SDK capture failure')
                save(failure_target,failure)
            except BaseException as save_error:capture_error.add_note('SDK capability error receipt also failed: '+type(save_error).__name__)
            raise
    async def setup(self):
        self.loop=asyncio.get_running_loop();self.loop_thread=threading.get_ident()
        spec=importlib.util.spec_from_file_location('r1_owned_native_fixture',self.fixturepath);self.fixture=importlib.util.module_from_spec(spec);spec.loader.exec_module(self.fixture)
        sys.addaudithook(self.audit)
        pymongo=self.install_driver_guards()
        from pymongo.monitoring import CommandListener
        from bson import json_util
        self.json_util=json_util;outer=self
        class Recorder(CommandListener):
         def __init__(s,role):s.role=role
         def started(s,event):outer.listener_event(s.role,'started',event)
         def succeeded(s,event):outer.listener_event(s.role,'succeeded',event)
         def failed(s,event):outer.listener_event(s.role,'failed',event)
        from motor.motor_asyncio import AsyncIOMotorClient
        motor_record=self.sdk_helper.capture_motor(self.sdk_import_state);runtime_sdk=self.sdk_helper.bundle(self.sdk_pm,motor_record)
        save(self.root/'SDK-RUNTIME-ORIGINS-PRIVATE.json',runtime_sdk)
        require(runtime_sdk==self.sdk_expected and self.sdk_import_state['constructor_attempts']==0 and not self.client_events,'Runtime SDK origin mismatch or constructor before roles')
        self.bootstrap['sdk_provenance_verified_before_roles']=True
        self.process.check();end=time.monotonic()+20;self.bootstrap['lifecycle_deadline_monotonic']=end
        admin_ok=False
        try:
            admin=self.construct_role('bootstrap',AsyncIOMotorClient,Recorder('bootstrap'))
            record=await self.verify_server(admin,'bootstrap');hello=record['hello']
            self.sdk_cached_capability('pre-init' if self.mode=='replica' else 'standalone-hello',hello,client=admin,role='bootstrap')
            if self.mode=='replica':
                require(not hello.get('setName'),'Fresh owned set unexpectedly initialized; no retry')
                request={'replSetInitiate':{'_id':self.plan['replica_set'],'members':[{'_id':0,'host':'127.0.0.1:27837'}]}}
                with phase('bootstrap_init'):reply=await admin.admin.command(request)
                save(self.root/'BOOTSTRAP-replSetInitiate-REPLY-PRIVATE.json',{'command':'replSetInitiate','reply_extended_json':json.loads(json_util.dumps(reply))})
                while True:
                    with phase('bootstrap_verify'):hello=await admin.admin.command('hello')
                    polls=self.bootstrap.setdefault('hello_polls',[]);polls.append(hello)
                    save(self.root/('BOOTSTRAP-hello-poll-'+str(len(polls))+'-REPLY-PRIVATE.json'),{'command':'hello','role':'bootstrap','reply_extended_json':json.loads(json_util.dumps(hello))})
                    cached=self.sdk_cached_capability('replica-poll-'+str(len(polls)),hello,client=admin,role='bootstrap')
                    require(time.monotonic()<end,'Original lifecycle readiness deadline expired')
                    if hello.get('setName')==self.plan['replica_set'] and hello.get('isWritablePrimary') is True and cached['replica_readiness_proven']:break
                    await asyncio.sleep(.1)
            require(time.monotonic()<end,'Original lifecycle readiness deadline expired')
            self.bootstrap['admin_final_hello']=hello;self.roles['bootstrap']['verified_ready']=True;admin_ok=True
        finally:
            primary=sys.exc_info()[1]
            try:self.close_role('bootstrap')
            except BaseException as close_error:
                if primary is None:raise
                primary.add_note('Bootstrap close also failed; no fixture construction: '+type(close_error).__name__)
        # This success gate is before the only fixture constructor. No exception
        # recovery path can construct a second client or repeat a source call.
        require(admin_ok and self.roles['bootstrap']['constructor_returned'] and self.roles['bootstrap']['verified_ready'] and self.roles['bootstrap']['close_returned'] and self.roles['bootstrap']['close_receipt_written'] and self.roles['bootstrap']['state']=='closed','Fixture requires verified successful exact bootstrap close')
        require(time.monotonic()<end,'Original lifecycle deadline expired before handoff')
        self.client=self.construct_role('fixture',AsyncIOMotorClient,Recorder('fixture'))
        record=await self.verify_server(self.client,'fixture');hello=record['hello']
        cached=self.sdk_cached_capability('fixture-hello',hello,role='fixture')
        if self.mode=='replica':
            while not cached['replica_readiness_proven']:
                require(time.monotonic()<end,'Original lifecycle deadline expired during fixture verification')
                await asyncio.sleep(.1)
                with phase('fixture_verify'):hello=await self.client.admin.command('hello')
                polls=self.bootstrap.setdefault('fixture_hello_polls',[]);polls.append(hello)
                save(self.root/('FIXTURE-hello-poll-'+str(len(polls))+'-REPLY-PRIVATE.json'),{'command':'hello','role':'fixture','reply_extended_json':json.loads(json_util.dumps(hello))})
                cached=self.sdk_cached_capability('fixture-poll-'+str(len(polls)),hello,role='fixture')
        require(time.monotonic()<end,'Original lifecycle deadline expired after fixture verification')
        self.roles['fixture']['verified_ready']=True
        self.bootstrap.update({'buildInfo':record['buildInfo'],'getCmdLineOpts':record['getCmdLineOpts'],'hello':hello,'actual_server_identity_verified':True,'normal_handoff_completed':True})
        self.process.check();self.db=self.client[self.dbname]
        require(self.db.client is self.client and self.db.delegate.client is self.role_delegates['fixture'] and self.db.name==self.dbname and self.role_delegates['fixture'] is not self.role_delegates['bootstrap'],'Source DB is not only the fresh fixture delegate')
        save(self.root/'CLIENT-SOURCE-BINDING-PRIVATE.json',{'fixture_only':True,'distinct_bootstrap_delegate':True,'db_name_exact':self.db.name==self.dbname,'bootstrap_close_returned_before_fixture':True})
        with phase('fixture_audit'):require(not await self.db.list_collection_names(),'Preserve existing unowned fixture collections')
        sys.path.insert(0,str(self.backend))
        binding={'schema_version':1,'issuer':self.plan['synthetic_issuer'],'subject':self.plan['synthetic_subject'],'tenant_id':self.plan['synthetic_owner'],'actor_id':self.plan['synthetic_owner'],'enabled':True}
        for key,value in {'MEZAN_MCP_FINANCE_READ_ENABLED':'true','MEZAN_MCP_INVENTORY_READ_ENABLED':'true','MEZAN_MCP_OAUTH_ISSUER':self.plan['synthetic_issuer'],'MEZAN_MCP_FINANCE_OWNER_BINDING':json.dumps(binding),'MEZAN_MCP_REQUIRED_SCOPE':'mezan:read'}.items():self.source_env_before[key]=os.environ.get(key);os.environ[key]=value
        from mezan_mcp import finance_read as reads,inventory_read as inventory,inventory_evidence_read as helper
        from mezan_mcp.finance_projection import alias
        from mezan_mcp.google_ads import binding_id
        from mezan_mcp.security import Principal
        self.reads,self.inventory,self.helper,self.alias=reads,inventory,helper,alias
        for module in [reads,inventory,helper]:require(Path(module.__file__).resolve().is_relative_to(self.backend),'Wrong source module origin')
        self.binding_key=binding_id(self.plan['synthetic_issuer'],self.plan['synthetic_subject'],self.plan['synthetic_owner'])
        self.principal=Principal(self.plan['synthetic_subject'],self.plan['synthetic_owner'],frozenset({'mezan:read',reads.SCOPE}))
        self.original_release=reads.release_identity;reads.release_identity=lambda:deepcopy(self.current_release)
        with phase('fixture_seed'):
            self.created=True
            for name in self.fixture.COLLECTIONS:await self.db.create_collection(name)
    async def snapshot(self):
        from bson import BSON
        rows={}
        self.last_snapshot_documents={}
        with phase('fixture_audit'):
            for name in self.fixture.COLLECTIONS:
                data=await self.db[name].find({}).sort('_id',1).limit(33).to_list(33)
                require(len(data)<=32,'Fixture snapshot document cap');self.last_snapshot_documents[name]=deepcopy(data)
                raw=BSON.encode({'rows':data});require(len(raw)<=2*1024*1024,'Fixture snapshot byte cap')
                rows[name]={'count':len(data),'bytes':len(raw),'sha256':sha(raw)}
        return rows
    async def seed(self,name):
        self.generation=uuid.uuid4().hex;self.current_release={'source_git_sha':SOURCE,'release_id':'rg5-'+'f'*64,'protocol_version':5,'verified_identity_available':True,'boot_started_at':utc()}
        base=self.fixture.fixture_documents(self.plan,self.binding_key,self.generation,self.current_release,utc())
        docs=self.fixture.case_documents(base,name,original_inventory=self.inventory,original_alias=self.alias,owner=self.plan['synthetic_owner'],generation=self.generation)
        with phase('fixture_seed'):
            for collection in self.fixture.COLLECTIONS:
                await self.db[collection].delete_many({})
                if docs[collection]:await self.db[collection].insert_many(docs[collection])
        self.before=await self.snapshot();self.expected_after=deepcopy(self.before)
        self.seed_documents=deepcopy(self.last_snapshot_documents)
        self.fixture_docs=deepcopy(self.seed_documents)
    async def mutation(self,collection,filter,update):
        with phase('fixture_mutation'):
            changed=await self.db[collection].update_one(filter,update,comment='R1_FIXTURE_'+CASE.get())
            require(changed.matched_count==1,'Controlled fixture target missing')
        self.expected_after=await self.snapshot()
    async def invoke(self,*,asgi=False,arguments=None):
        values=self.fixture.arguments(self.generation) if arguments is None else arguments
        with phase('source_read'):
            if not asgi:return await self.reads.invoke(self.db,'mezan_inventory_snapshot',self.principal,values)
            import httpx
            from fastapi import FastAPI
            from mezan_mcp.gateway import make_mezan_mcp_router
            app=FastAPI()
            async def auth(_request):return self.principal
            app.include_router(make_mezan_mcp_router(self.db,auth_dependency=auth))
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='<PRIVATE_SYNTHETIC_ISSUER_REDACTED>') as web:
                listed=(await web.post('/api/ai/mcp',headers={'Authorization':'Bearer synthetic-r1-fixture'},json={'jsonrpc':'2.0','id':1,'method':'tools/list','params':{}})).json()
                tools=listed['result']['tools'];inv=[x for x in tools if x['name']=='mezan_inventory_snapshot'];require(len(inv)==1,'Inventory registration not unique')
                props=inv[0]['inputSchema']['properties'];require('product_evidence' in props['section']['enum'] and {'sku','product_id','variant_id'}<=set(props),'Public opt-in schema absent')
                save(self.root/'N01-LOCAL-ASGI-TOOLS-LIST.json',listed)
                previous_trace=sys.gettrace()
                observer={'scope':'Current harness async thread; backend source frames in this same ASGI call only','previous_trace_present':previous_trace is not None,'installed':False,'restored':False,'source_frame_calls':0,'normal_control_flow_events_ignored':0,'recorded_exception_events':0,'recorded_bytes':0,'dropped_events':0,'truncated_messages':0,'internal_errors':0,'complete':False,'max_events':64,'max_total_bytes':65536,'max_message_utf8_bytes':2048,'no_locals_or_exception_object_dump':True,'no_executor_thread_or_raw_wire_coverage_claim':True}
                exception_events=[];backend_key=os.path.normcase(str(self.backend))+os.sep
                def source_exception_trace(frame,event,arg):
                    try:
                        filename=frame.f_code.co_filename
                        if not filename or filename.startswith('<'):return None
                        file_key=os.path.normcase(os.path.abspath(filename))
                        if not file_key.startswith(backend_key):return None
                        if event=='call':
                            frame.f_trace_lines=False;frame.f_trace_opcodes=False;observer['source_frame_calls']+=1
                        if event=='exception' and PHASE.get()=='source_read':
                            kind,error,_exception_traceback=arg
                            if kind in (StopIteration,StopAsyncIteration,GeneratorExit):
                                observer['normal_control_flow_events_ignored']+=1
                                return source_exception_trace
                            if len(exception_events)>=observer['max_events']:
                                observer['dropped_events']+=1;return source_exception_trace
                            message=str(error).encode('utf8','replace');truncated=len(message)>observer['max_message_utf8_bytes']
                            record={'source_path':'backend/'+os.path.relpath(filename,str(self.backend)).replace(os.sep,'/'),'line':frame.f_lineno,'function':frame.f_code.co_name,'case':CASE.get(),'phase':PHASE.get(),'exception_type':kind.__module__+'.'+kind.__qualname__,'message':message[:observer['max_message_utf8_bytes']].decode('utf8','replace'),'message_truncated':truncated}
                            amount=len(json.dumps(record,ensure_ascii=True).encode())
                            if observer['recorded_bytes']+amount>observer['max_total_bytes']:
                                observer['dropped_events']+=1;return source_exception_trace
                            exception_events.append(record);observer['recorded_bytes']+=amount;observer['recorded_exception_events']+=1
                            if truncated:observer['truncated_messages']+=1
                    except BaseException as observer_error:
                        observer['internal_errors']+=1;observer['last_internal_error_type']=type(observer_error).__name__
                    return source_exception_trace
                if previous_trace is not None:
                    save(self.root/'N01-SOURCE-EXCEPTION-OBSERVER-PRIVATE.json',observer)
                    raise Refusal('Preserve existing tracer; passive observer not installed')
                try:
                    sys.settrace(source_exception_trace);observer['installed']=sys.gettrace() is source_exception_trace
                    require(observer['installed'],'Passive source-exception observer not installed')
                    response=(await web.post('/api/ai/mcp',headers={'Authorization':'Bearer synthetic-r1-fixture'},json={'jsonrpc':'2.0','id':2,'method':'tools/call','params':{'name':'mezan_inventory_snapshot','arguments':values}})).json()
                    save(self.root/'N01-LOCAL-ASGI-RESULT.json',response)
                finally:
                    primary_error=sys.exc_info()[1];observer_failures=[]
                    try:
                        sys.settrace(previous_trace);observer['restored']=sys.gettrace() is previous_trace
                    except BaseException as restore_error:
                        observer_failures.append(type(restore_error).__name__)
                    observer['complete']=observer['installed'] and observer['restored'] and observer['source_frame_calls']>0 and not any(observer[k] for k in ('dropped_events','truncated_messages','internal_errors')) and not observer_failures
                    try:
                        save(self.root/'N01-SOURCE-EXCEPTION-EVENTS-PRIVATE.json',{'observer':observer,'events':exception_events})
                        observer['events_file_written']=True
                    except BaseException as events_save_error:
                        observer['complete']=False;observer_failures.append(type(events_save_error).__name__)
                    observer['receipt_failure_types']=observer_failures
                    try:save(self.root/'N01-SOURCE-EXCEPTION-OBSERVER-PRIVATE.json',observer)
                    except BaseException as status_save_error:
                        observer['complete']=False;observer_failures.append(type(status_save_error).__name__)
                    if not observer['complete']:
                        if primary_error is None:raise Refusal('Passive source-exception observer incomplete; no success claim')
                        primary_error.add_note('Passive source-exception observer incomplete; original exception preserved')
                envelope=response['result'];require(envelope.get('isError') is False,'Native local ASGI invocation refused')
                body=envelope['structuredContent'];require(json.loads(envelope['content'][0]['text'])==body,'MCP text/structured differ');return body
    def observer_failure(self, stage, error):
        row={'case':CASE.get(),'stage':stage,'type':type(error).__name__,'message':str(error)[:2048]}
        with self.event_lock:
            self.observer_errors.append(row)
        try:
            save(self.root/'H09-OBSERVER-ERRORS-PRIVATE.json',self.observer_errors)
        except BaseException:
            self.observer_save_failed=True
    def event_key(self, row):
        return (row['case'],row['client_role'],tuple(row.get('connection',())),row['request_id'])
    def record_wire(self, row):
        with self.event_lock:
            self.wire_sequence+=1
            row.update(sequence=self.wire_sequence,monotonic_ns=time.monotonic_ns(),thread_ident=threading.get_ident())
            self.commands.append(row)
            if row['kind']=='started':
                key=self.event_key(row)
                if key in self.started_events:
                    raise HarnessFailure('Duplicate monitor request key')
                self.started_events[key]=row
        return row
    def listener_event(self, role, kind, event):
        try:
            row={'kind':kind,'case':CASE.get(),'phase':PHASE.get(),'client_role':role,'name':event.command_name,'request_id':event.request_id,'connection':list(event.connection_id)}
            if kind=='started':row['command']=json.loads(self.json_util.dumps(event.command))
            elif kind=='succeeded':row['duration_micros']=event.duration_micros
            else:row['failure']=json.loads(self.json_util.dumps(event.failure))
            self.record_wire(row)
            if kind=='succeeded':
                start=self.started_events.get(self.event_key(row))
                if start is None:raise HarnessFailure('Succeeded monitor event lacks exact start')
                self.capture_case_reply(row,start,event.reply)
                self.coordinate_success(row,start)
        except BaseException as error:
            # SDK listener exceptions must never become a fabricated source result.
            # The original event returns normally, but this recorded error makes H09 fail.
            self.observer_failure('listener_'+kind,error)
    def capture_case_reply(self, row, start, reply):
        case=row['case'];command=start.get('command',{})
        if row['phase']!='source_read' or row['client_role']!='fixture' or row['name']!='find':return
        first=reply.get('cursor',{}).get('firstBatch')
        if not isinstance(first,list):raise HarnessFailure('Native find reply lacks firstBatch')
        if case=='N12' and command.get('find')=='mezan_inventory_receipts_v2':
            from bson import BSON
            if len(first)>5:raise HarnessFailure('Receipt reply exceeds reviewed fixed fixture')
            metadata={'returned_document_count':len(first),'returned_BSON_bytes':sum(len(BSON.encode(x)) for x in first),'source_line_id_lengths':[len(x['source_line_id']) if isinstance(x.get('source_line_id'),str) else None for x in first]}
            self.reply_witnesses.setdefault(case,[]).append(metadata)
            save(self.root/'N12-PROJECTED-BYTES-PRIVATE.json',self.reply_witnesses[case])
        if case=='N19' and command.get('find')=='warehouse_locations' and 'occupancy.items.product_id' in command.get('projection',{}):
            if len(first)>3:raise HarnessFailure('Location reply exceeds reviewed fixed fixture')
            product=self.fixture_docs['mezan_products_v2'][0]['mezan_product_id']
            arrays=[]
            for doc in first:
                items=doc.get('occupancy',{}).get('items')
                if not isinstance(items,list) or len(items)>8:raise HarnessFailure('Unexpected N19 occupancy shape')
                for item in items:
                    value=item.get('product_id') if isinstance(item,dict) else None
                    if isinstance(value,list):arrays.append({'BSON_type':'array','contains_documented_native_key':product in value,'length':len(value)})
            self.reply_witnesses.setdefault(case,[]).append({'returned_document_count':len(first),'malformed_arrays':arrays})
            save(self.root/'N19-RETURNED-TYPES-PRIVATE.json',self.reply_witnesses[case])
        if case in {'N20','N21'} and command.get('find')=='operational_inventory_read_pages_v1' and command.get('projection',{}).get('rows')==1:
            if len(first)!=1:raise HarnessFailure('Canonical capture does not have the fixed one-page fixture')
            raw=(self.json_util.dumps(reply,indent=2)+'\n').encode()
            if len(raw)>1024*1024+65536:raise HarnessFailure('Canonical decoded-reply observer capacity')
            records=self.reply_witnesses.setdefault(case,[])
            if records:raise HarnessFailure('Canonical reply would overwrite an earlier capture')
            path=self.root/(case+'-CANONICAL-DECODED-REPLY-PRIVATE.json')
            with path.open('xb') as f:f.write(raw)
            records.append({'bytes':len(raw),'sha256':sha(raw),'sequence':row['sequence'],'representation':'Exact ExtendedJSON serialization of actual decoded SDK event.reply; not original network BSON bytes'})
    def arm_coordination(self, case):
        if case not in {'N13','N14','N15','N16','N17'}:return
        if case in self.coordinators:raise HarnessFailure('A case cannot rearm synchronization')
        self.coordinators[case]={'case':case,'armed':True,'triggered':False,'done':threading.Event(),'future':None,'errors':[],'settled':False,'writer_session_closed':False}
    def coordinate_success(self, row, start):
        case=row['case'];state=self.coordinators.get(case)
        if state is None or row['phase']!='source_read' or row['client_role']!='fixture' or row['name']!='find':return
        command=start.get('command',{})
        if command.get('find')!='mezan_products_v2' or command.get('startTransaction') is not True:return
        if command.get('autocommit') is not False or command.get('readConcern',{}).get('level')!='snapshot':
            raise HarnessFailure('Synchronization target is not original snapshot start')
        with self.event_lock:
            if state['triggered']:raise HarnessFailure('Synchronization trigger repeated')
            state.update(triggered=True,target_start_sequence=start['sequence'],target_success_sequence=row['sequence'],target_success_monotonic_ns=row['monotonic_ns'],source_lsid=command.get('lsid'),source_txn=command.get('txnNumber'),worker_thread=threading.get_ident())
        try:
            if threading.get_ident()==self.loop_thread:raise HarnessFailure('Cannot block the event-loop thread')
            if not self.loop.is_running():raise HarnessFailure('Event loop is not running')
            if case=='N16':
                started=time.monotonic()
                state['delay_started_monotonic']=started
                until=started+16.0
                sleeper=threading.Event()
                while time.monotonic()<until:sleeper.wait(until-time.monotonic())
                state['delay_elapsed_seconds']=time.monotonic()-started
            else:
                # Only one future is ever created. No cancellation, replacement or retry.
                future=asyncio.run_coroutine_threadsafe(self.fixture_transition(case),self.loop)
                with self.event_lock:state['future']=future
                try:state['transition_result']=future.result(timeout=2.0)
                except BaseException as error:
                    state['errors'].append({'stage':'callback_ack','type':type(error).__name__})
                    self.observer_failure('coordination_ack',error)
        except BaseException as error:
            state['errors'].append({'stage':'callback','type':type(error).__name__})
            self.observer_failure('coordination_callback',error)
        finally:
            state['callback_finished_monotonic_ns']=time.monotonic_ns()
            state['done'].set()
    def record_transition(self, case, kind):
        with self.event_lock:
            self.wire_sequence+=1
            row={'case':case,'kind':kind,'sequence':self.wire_sequence,'monotonic_ns':time.monotonic_ns(),'thread_ident':threading.get_ident()}
            self.transition_events.append(row)
        return row
    async def fixture_transition(self, case):
        state=self.coordinators[case]
        token=CASE.set(case)
        try:
            if case=='N15':
                with phase('fixture_release_transition'):
                    self.record_transition(case,'release_transition')
                    self.current_release={**self.current_release,'release_id':'rg5-'+'e'*64}
                return {'release_transition_only':True,'business_write':False}
            if case not in {'N13','N14','N17'}:raise HarnessFailure('Unreviewed fixture transition')
            owner=self.plan['synthetic_owner']
            if case=='N13':
                collection='mezan_inventory_receipts_v2'
                target=self.fixture_docs[collection][0]
                query={'_id':target['_id'],'user_id':owner}
                update={'$set':{'source_line_id':'h09-unresolved-fixture-link'}}
            elif case=='N14':
                collection='operational_inventory_read_models_v1'
                query={'_id':owner,'owner_id':owner}
                update={'$set':{'ready.generation':uuid.uuid4().hex}}
            else:
                collection='mezan_mcp_actor_bindings_v1'
                query={'_id':self.binding_key,'tenant_id':owner,'actor_id':owner}
                update={'$set':{'enabled':False}}
            state['declared_mutation']={'collection':collection,'query':query,'update':update}
            self.expected_after=self.expected_mutation_snapshot(collection,query,update)
            with phase('fixture_mutation'):
                session=await self.client.start_session()
                try:
                    self.record_transition(case,'writer_session_opened')
                    changed=await self.db[collection].update_one(query,update,session=session,comment='R1_FIXTURE_'+case)
                    if changed.matched_count!=1 or changed.modified_count!=1:raise HarnessFailure('Exact fixture mutation was not acknowledged once')
                    self.record_transition(case,'writer_acknowledged')
                finally:
                    # Normal public end_session, exactly once, including update failure.
                    await session.end_session()
                    state['writer_session_closed']=getattr(session,'has_ended',False) is True
                if state['writer_session_closed'] is not True:raise HarnessFailure('Writer explicit session did not end normally')
            actual_after=await self.snapshot()
            if actual_after!=self.expected_after:raise HarnessFailure('Fixture state differs from the single declared update')
            return {'matched':1,'modified':1,'separate_explicit_session_ended':True,'exact_declared_snapshot_diff':True}
        finally:
            CASE.reset(token)
    async def settle_coordination(self, case):
        state=self.coordinators.get(case)
        if state is None:return
        if not state['triggered']:
            state['errors'].append({'stage':'settle','type':'MissingTrigger'})
            state['settled']=True
            state['done'].set()
            return
        # Never restore guards/cleanup while the original callback or writer is pending.
        # SDK socket/server bounds remain unchanged. This join is not a hard-cancel claim.
        while not state['done'].is_set():await asyncio.sleep(0.01)
        future=state['future']
        if future is not None:
            try:state['settled_transition_result']=await asyncio.shield(asyncio.wrap_future(future))
            except asyncio.CancelledError:
                raise
            except BaseException as error:
                state['errors'].append({'stage':'writer_settlement','type':type(error).__name__})
                self.observer_failure('writer_settlement',error)
        state['settled']=True
        public={k:v for k,v in state.items() if k not in {'done','future'}}
        save(self.root/(case+'-SYNCHRONIZATION-PRIVATE.json'),public)
    async def settle_all_coordination(self):
        failures=[]
        for case in self.coordinators:
            try:await self.settle_coordination(case)
            except asyncio.CancelledError:raise
            except BaseException as error:
                failures.append(error);self.observer_failure('settle_all',error)
        if failures:raise failures[0]
    def assert_coordination(self, case):
        state=self.coordinators[case]
        if not state['triggered'] or not state['settled'] or state['errors']:raise HarnessFailure('Synchronization was not fully proven and settled')
        source=[x for x in self.commands if x['case']==case and x['phase']=='source_read' and x['kind']=='started' and x['name']=='find' and x['command'].get('autocommit') is False]
        if not source or not all(x['command'].get('lsid')==state['source_lsid'] and x['command'].get('txnNumber')==state['source_txn'] for x in source):raise HarnessFailure('Source transaction identity is not coherent')
        later=[x for x in source if x['sequence']>state['target_success_sequence']]
        if case=='N16':
            if state.get('delay_elapsed_seconds',0)<16.0:raise HarnessFailure('Real delay was not observed')
            return {'target_read_succeeded':True,'real_callback_delay_seconds':state['delay_elapsed_seconds'],'settled':True,'hard_cancellation_proven':False}
        if not later:raise HarnessFailure('No next source transaction read after the synchronization point')
        next_seq=min(x['sequence'] for x in later)
        if case=='N15':
            transitions=[x for x in self.transition_events if x['case']==case and x['kind']=='release_transition']
            if len(transitions)!=1 or not state['target_success_sequence']<transitions[0]['sequence']<next_seq:raise HarnessFailure('Synthetic release transition order unproven')
            return {'actual_read_transition_next_read_order':True,'synthetic_release_only':True,'settled':True}
        writes=[x for x in self.commands if x['case']==case and x['phase']=='fixture_mutation' and x['kind']=='started' and x['name']=='update']
        if len(writes)!=1:raise HarnessFailure('The single tagged fixture update was not observed')
        write=writes[0]
        success=[x for x in self.commands if x['case']==case and x['phase']=='fixture_mutation' and x['kind']=='succeeded' and self.event_key(x)==self.event_key(write)]
        if len(success)!=1 or not state['target_success_sequence']<write['sequence']<success[0]['sequence']<next_seq:raise HarnessFailure('Concurrent fixture update order unproven')
        if not write['command'].get('lsid') or write['command']['lsid']==state['source_lsid'] or write['command'].get('autocommit') is False:raise HarnessFailure('Writer session is not distinct and outside source transaction')
        if write['command'].get('comment')!='R1_FIXTURE_'+case or not state['writer_session_closed']:raise HarnessFailure('Writer tag or normal session close missing')
        return {'actual_read_update_next_read_order':True,'source_session_stable':True,'distinct_writer_session':True,'same_fixtureclient':True,'single_update':True,'writer_session_ended':True,'settled':True}
    async def array_identity_probe(self):
        products=self.fixture_docs['mezan_products_v2'];location=self.fixture_docs['warehouse_locations'][0]
        bad=[x for x in location['occupancy']['items'] if isinstance(x.get('product_id'),list)]
        if len(bad)!=1:raise HarnessFailure('Fixed malformed fixture missing')
        native=products[0]['mezan_product_id'];external=products[0]['salla_product_id']
        product_keys=[native,str(external),external]
        requested=self.fixture.arguments(self.generation)['variant_id']
        query={'user_id':self.plan['synthetic_owner'],'occupancy.items':{'$elemMatch':{'id':bad[0]['id'],'product_id':{'$in':product_keys},'variant_id':{'$in':[requested,int(requested)]}}}}
        with phase('fixture_probe'):
            rows=await self.db['warehouse_locations'].find(query,{'_id':0,'id':1},comment='R1_FIXTURE_PROBE_N19').max_time_ms(500).limit(2).to_list(length=2)
        evidence={'matched_count':len(rows),'exact_fixture_location_matched':len(rows)==1 and rows[0].get('id')==location['id'],'query':query,'malformed_fixture_value_type':'list','no_fixture_data_normalization':True}
        save(self.root/'N19-NATIVE-MATCHING-PRECONDITION-PRIVATE.json',evidence)
        if not evidence['exact_fixture_location_matched']:raise HarnessFailure('Actual malformed array native matching precondition unproven')
        return {'native_same_element_array_matching_proven':True,'bounded_fixture_only_probe':True}
    async def invoke_once(self, *, arguments=None, asgi=False):
        row={'case':CASE.get(),'kind':'status' if arguments=={} else 'product_evidence','attempt':1,'started_monotonic_ns':time.monotonic_ns(),'returned':False}
        self.source_calls.append(row)
        try:
            result=await self.invoke(arguments=arguments,asgi=asgi)
            row['returned']=True
            # Retain the unchanged original result before any oracle can fail.
            number=sum(x['case']==row['case'] for x in self.source_calls)
            capture=self.root/(row['case']+'-SOURCE-CALL-'+str(number)+'-'+row['kind']+'-RETURNED-PRIVATE.json')
            try:
                raw=(json.dumps(result,indent=2,allow_nan=False)+'\n').encode()
                with capture.open('xb') as out:out.write(raw)
                row['original_return_capture']={'file':capture.name,'bytes':len(raw),'sha256':sha(raw),'representation':'JSON serialization of original returned value; no normalization or raw-wire-byte claim'}
            except BaseException as capture_error:
                row['return_capture_failed']=True
                self.observer_failure('original_return_capture',capture_error)
                raise HarnessFailure('Original source return capture failed') from capture_error
            return result
        except BaseException as error:
            row['error_type']=type(error).__name__
            if hasattr(error,'status_code'):row['status_code']=error.status_code
            if isinstance(getattr(error,'detail',None),dict):row['original_error_code']=error.detail.get('code')
            raise
        finally:row['finished_monotonic_ns']=time.monotonic_ns()
    def source_assert(self, value, message):
        if not value:raise SourceMismatch(message)
    def success_oracle(self, case, result):
        try:self.fixture.assert_no_quantity_or_coverage(result)
        except AssertionError as error:raise SourceMismatch('Quantity/privacy/coverage output contract differs') from error
        e=result['evidence']
        self.source_assert(e['unknown_is_zero'] is False,'Unknown was treated as zero')
        expected_unknown={'N05':'native_item_scope_unproven','N06':'native_item_scope_unproven','N07':'native_item_scope_unproven','N10':'selected_variant_unresolved','N11':'diagnostic_scope_capacity_unproven','N19':'native_item_scope_unproven'}
        if case in expected_unknown:
            if case=='N19':
                witnesses=self.reply_witnesses.get(case,[])
                if not any(a.get('contains_documented_native_key') for x in witnesses for a in x.get('malformed_arrays',[])):raise HarnessFailure('Actual source malformed array body was not witnessed')
            self.source_assert(e['reason']==expected_unknown[case],'Unknown reason differs')
            self.source_assert(e['native_witness_scope_complete'] is False and e['native_snapshot_proven'] is False,'Unproven native scope was made positive')
            self.source_assert(all(e[k] is None for k in ('native_item_count','receipt_header_count','linked_stocktake_count')),'Unknown native counts became zero/partial positive')
            return False
        self.source_assert(e['native_witness_scope_complete'] is True and e['native_snapshot_proven'] is True,'Native scope or snapshot unproven')
        self.source_assert(e['native_item_count']==1 and e['receipt_header_count']==1 and e['linked_stocktake_count']==(0 if case=='N04' else 1),'Native header chain differs')
        if case=='N09':
            self.source_assert(e['selected_snapshot_scope_complete'] is False and e['selected_snapshot_row_count'] is None and e['diagnostic_enumeration_complete'] is False and e['reason']=='canonical_page_scope_incomplete','Large saved scope borrowed completeness/absence')
        else:
            self.source_assert(e['selected_snapshot_scope_complete'] is True and e['selected_snapshot_row_count']==(1 if case=='N20' else 0) and e['diagnostic_enumeration_complete'] is True,'Canonical selected scope differs')
        return True
    def error_oracle(self, case, error):
        status=getattr(error,'status_code',None);detail=getattr(error,'detail',None)
        code=detail.get('code') if isinstance(detail,dict) else None
        expected={'N12':(503,'finance_mcp_decision_source_capacity'),'N14':(409,'finance_mcp_inventory_generation_changed'),'N15':(409,'finance_mcp_release_changed'),'N17':(403,'finance_mcp_binding_revoked'),'N21':(503,'finance_mcp_decision_inventory_snapshot_invalid')}
        if case=='N16':
            accepted=isinstance(error,TimeoutError) or status==503 and code in {'finance_mcp_read_timeout','finance_mcp_decision_read_timeout'}
            self.source_assert(accepted,'Unexpected failure is not original real-clock deadline refusal')
        else:self.source_assert((status,code)==expected[case],'Expected original refusal code/status differs')
        return {'type':type(error).__name__,'status':status,'original_code':code}
    def expected_mutation_snapshot(self, collection, query, update):
        from bson import BSON
        if set(update)!={'$set'}:raise HarnessFailure('Mutation is not the reviewed single set')
        docs=deepcopy(self.seed_documents)
        matching=[row for row in docs[collection] if all(row.get(k)==v for k,v in query.items())]
        if len(matching)!=1:raise HarnessFailure('Declared mutation is not uniquely fixture-bound')
        for field,value in update['$set'].items():
            parts=field.split('.')
            target=matching[0]
            for key in parts[:-1]:target=target[key]
            if parts[-1] not in target:raise HarnessFailure('Mutation attempts to add a field')
            target[parts[-1]]=value
        expected={}
        for name,data in docs.items():
            raw=BSON.encode({'rows':data})
            expected[name]={'count':len(data),'bytes':len(raw),'sha256':sha(raw)}
        save(self.root/(CASE.get()+'-DECLARED-MUTATION-EXPECTED-PRIVATE.json'),{'collection':collection,'query':query,'update':update,'expected':expected})
        return expected
    def original_error_record(self, case, error):
        frames=[]
        for item in traceback.extract_tb(error.__traceback__):
            try:relative=Path(item.filename).resolve().relative_to(self.backend).as_posix()
            except ValueError:continue
            frames.append({'path':'backend/'+relative,'line':item.lineno,'function':item.name})
        record={'type':type(error).__name__,'status':getattr(error,'status_code',None),'original_code':error.detail.get('code') if isinstance(getattr(error,'detail',None),dict) else None,'source_frames':frames}
        save(self.root/(case+'-ORIGINAL-ERROR-PRIVATE.json'),record)
        (self.root/(case+'-ORIGINAL-ERROR-PRIVATE.txt')).write_text(''.join(traceback.format_exception(error)),encoding='utf8')
        return record
    def assert_canonical_reply(self, case, *, mismatch):
        captures=self.reply_witnesses.get(case,[])
        if len(captures)!=1:raise HarnessFailure('One actual canonical decoded reply was not captured')
        path=self.root/(case+'-CANONICAL-DECODED-REPLY-PRIVATE.json')
        raw=path.read_bytes()
        if sha(raw)!=captures[0]['sha256']:raise HarnessFailure('Canonical reply file changed')
        value=self.json_util.loads(raw.decode())
        pages=value.get('cursor',{}).get('firstBatch')
        if not isinstance(pages,list) or len(pages)!=1:raise HarnessFailure('Actual canonical page reply unavailable')
        page=pages[0];rows=page.get('rows')
        self.inventory.validate_rows(rows)
        matches=self.inventory.checksum(rows)==page.get('content_sha256')
        if matches is mismatch:raise HarnessFailure('Actual decoded canonical checksum precondition differs')
        record={'actual_decoded_reply_retained':True,'checksum_matches':matches,'expected_mismatch':mismatch,'functional_original_checksum_helper':True,'raw_network_BSON_bytes_claim':False}
        save(self.root/(case+'-CANONICAL-CHECKSUM-WITNESS-PRIVATE.json'),record)
        return record
    async def join_owned_coordination(self):
        # One task for settlement only; no source call, writer replacement or client.
        task=asyncio.create_task(self.settle_all_coordination())
        cancelled=False
        while not task.done():
            try:await asyncio.shield(task)
            except asyncio.CancelledError:cancelled=True
        error=None
        try:task.result()
        except BaseException as caught:error=caught
        if error is not None:raise error
        if cancelled:raise asyncio.CancelledError()
    def verify_wire(self,case,*,need_snapshot):
        events=[e for e in self.commands if e['case']==case and e['phase']=='source_read' and e['kind']=='started']
        require(bool(events),'No actual source commands observed')
        for event in events:
            require(event['connection']==['127.0.0.1',27837],'Unexpected native server connection')
            require(event['name'] not in WRITES,'Source business write command observed')
            command=event['command']
            if event['name'] in READS:require(command.get('$db')==self.dbname,'Source command escaped UUID')
            if event['name']=='find' and command.get('find') in {'mezan_products_v2','warehouse_locations','warehouse_locations_warehouses','mezan_inventory_receipts_v2','mz2_inventory_stocktakes','operational_inventory_read_pages_v1'}:
                require(0<command.get('maxTimeMS',0)<=500,'Native query maxTimeMS missing/exceeds original cap')
                require(0<abs(command.get('limit',0))<=6,'Native query limit missing/exceeds bounded sentinel')
        native=[e['command'] for e in events if e['name']=='find' and e['command'].get('autocommit') is False]
        if need_snapshot:
            require(bool(native),'No real native transaction finds')
            require(any(c.get('readConcern',{}).get('level')=='snapshot' for c in native),'Actual snapshot read concern absent')
            require(all(c.get('lsid')==native[0].get('lsid') and c.get('txnNumber')==native[0].get('txnNumber') for c in native),'Source reads crossed transactions')
            started={e['request_id'] for e in events if e['name']=='commitTransaction'}
            require(bool(started) and any(e['kind']=='succeeded' and e['name']=='commitTransaction' and e['request_id'] in started and e['case']==case for e in self.commands),'Actual native commit success absent')
        commit_starts=[e for e in events if e['name']=='commitTransaction']
        actual_commit=any(e['kind']=='succeeded' and e['name']=='commitTransaction' and e['case']==case and any(self.event_key(e)==self.event_key(start) for start in commit_starts) for e in self.commands)
        if need_snapshot:require(actual_commit,'Exact actual commit success key absent')
        return {'source_commands':len(events),'native_transaction_finds':len(native),'source_business_writes':sum(e['name'] in WRITES for e in events),'actual_snapshot_commit_observed':actual_commit}
    async def run_case(self, item):
        token=CASE.set(item['id']);case=item['id'];beg=time.monotonic()
        row={'id':case,'name':item['name'],'source':SOURCE,'state':'RUNNING'}
        observer_before=len(self.observer_errors)
        try:
            self.process.check()
            await self.seed(item['name'])
            cached=self.sdk_cached_capability('pre-'+case,self.bootstrap['hello'])
            if self.mode=='replica':require(cached['replica_readiness_proven'],'Replica SDK session readiness changed before case')
            if case=='N19':row['native_matching_precondition']=await self.array_identity_probe()
            self.arm_coordination(case)
            if case=='N18':
                status=await self.invoke_once(arguments={})
                save(self.root/'N18-STATUS-CONTROL-PRIVATE.json',status)
                self.source_assert(status['snapshot_complete'] is True,'Standalone status control failed')
                from pymongo.errors import OperationFailure,ConfigurationError
                refusal=None
                try:
                    await self.invoke_once()
                except OperationFailure as error:
                    original=self.original_error_record(case,error)
                    self.source_assert(error.code==20,'Unexpected native error is not standalone transaction refusal')
                    if not original['source_frames']:raise HarnessFailure('Standalone refusal source origin not captured')
                    refusal={'type':type(error).__name__,'code':error.code}
                except ConfigurationError as error:
                    original=self.original_error_record(case,error)
                    self.source_assert('sessions are not supported' in str(error).lower() and self.bootstrap['hello'].get('logicalSessionTimeoutMinutes') is None,'Unproven unsupported-session classification')
                    if not original['source_frames']:raise HarnessFailure('Standalone refusal source origin not captured')
                    refusal={'type':type(error).__name__,'native_session_capability_absent':True}
                self.source_assert(refusal is not None,'Standalone snapshot unexpectedly accepted or fell back')
                row['expected_native_refusal']=refusal
                row['wire']=self.verify_wire(case,need_snapshot=False)
            else:
                error=None;result=None
                try:
                    result=await self.invoke_once(asgi=case=='N01')
                except Exception as caught:
                    error=caught;row['original_error']=self.original_error_record(case,caught)
                finally:
                    await self.settle_coordination(case)
                if case in self.coordinators:row['synchronization']=self.assert_coordination(case)
                negatives={'N12','N14','N15','N16','N17','N21'}
                if case in negatives:
                    self.source_assert(error is not None,'Expected original refusal returned success')
                    if not row['original_error']['source_frames']:raise HarnessFailure('Expected refusal has no original source traceback')
                    row['expected_original_refusal']=self.error_oracle(case,error)
                    if case=='N12':
                        evidence=self.reply_witnesses.get(case,[])
                        if not evidence or not any(x['returned_BSON_bytes']>262144 for x in evidence):raise HarnessFailure('Actually projected native byte-cap precondition unproven')
                        row['native_projected_byte_cap_measured']=True
                    if case=='N16':
                        calls=[c for c in self.source_calls if c['case']==case]
                        if len(calls)!=1 or (calls[0]['finished_monotonic_ns']-calls[0]['started_monotonic_ns'])/1e9<15.0:raise HarnessFailure('Original source await did not consume real15s')
                        row['hard_cancellation_proven']=False
                    if case=='N21':row['canonical_checksum_witness']=self.assert_canonical_reply(case,mismatch=True)
                    row['wire']=self.verify_wire(case,need_snapshot=False)
                else:
                    if error is not None:raise SourceMismatch('Unexpected original source failure') from error
                    need_snapshot=self.success_oracle(case,result)
                    serialized=json.dumps(result)
                    self.source_assert(not any(v in serialized for v in ('fixture-product','fixture-location','fixture-native-receipt','fixture-stocktake','never-output@example.test')),'Native private fixture identity escaped')
                    save(self.root/(case+'-RESULT-PRIVATE.json'),result)
                    row['wire']=self.verify_wire(case,need_snapshot=need_snapshot)
                    if case=='N20':
                        row['canonical_checksum_witness']=self.assert_canonical_reply(case,mismatch=False)
                        pages=[e['command'] for e in self.commands if e['case']==case and e['phase']=='source_read' and e['kind']=='started' and e['name']=='find' and e['command'].get('find')=='operational_inventory_read_pages_v1']
                        self.source_assert(len(pages)>=3 and any('rows' in c.get('projection',{}) for c in pages),'Actual selected_contents path not exercised')
                        self.source_assert(all(c['filter'].get('owner_id')==self.plan['synthetic_owner'] and c['filter'].get('generation')==self.generation for c in pages),'Canonical owner/generation fence absent')
                starts=[e for e in self.commands if e['case']==case and e['phase']=='source_read' and e['kind']=='started' and e['name']=='find']
                if case=='N09':self.source_assert(not any(e['command'].get('find')=='operational_inventory_read_pages_v1' for e in starts),'Oversized saved scope scanned pages')
                if case=='N10':self.source_assert(not any('variants.id' in e['command'].get('projection',{}) for e in starts),'Variant cap fetched body after prescreen')
                if case in {'N05','N11'}:self.source_assert(not any('occupancy.items.id' in e['command'].get('projection',{}) for e in starts),'Empty/sentinel header path fetched occupancy bodies')
                if case=='N21':self.source_assert(not any(e['command'].get('find')=='warehouse_locations' for e in starts),'Checksum rejection continued to native positive branch')
            row['state']='PASS'
        except Exception as error:
            row.update(state='FAIL',error_type=type(error).__name__,classification='SOURCE_OBSERVABLE_CONTRACT_FAILURE' if isinstance(error,SourceMismatch) else 'HARNESS_OR_UNCLASSIFIED_SOURCE_FAILURE')
            (self.root/(case+'-ERROR-PRIVATE.txt')).write_text(traceback.format_exc(),encoding='utf8')
        finally:
            try:
                await self.settle_coordination(case)
                after=await self.snapshot()
                save(self.root/(case+'-BUSINESS-SNAPSHOTS-PRIVATE.json'),{'before':self.before,'after':after,'expected_after':self.expected_after})
                require(after==self.expected_after,'Source or undeclared fixture write changed business state')
                row['business_collections_match_exact_declared_fixture_diff']=True
                if case not in {'N13','N14','N17'}:row['business_collections_unchanged']=after==self.before
            except Exception as error:
                row.update(state='FAIL',after_snapshot_error_type=type(error).__name__,classification='HARNESS_OR_STATE_INTEGRITY_FAILURE')
                (self.root/(case+'-AFTER-ERROR-PRIVATE.txt')).write_text(traceback.format_exc(),encoding='utf8')
            if len(self.observer_errors)>observer_before or self.observer_save_failed or self.refusals:
                row.update(state='FAIL',classification='HARNESS_OBSERVER_OR_GUARD_FAILURE',observer_errors=len(self.observer_errors)-observer_before)
            calls=[c for c in self.source_calls if c['case']==case]
            row['actual_source_call_attempts']=len(calls)
            if row['state']=='PASS' and len(calls)!=(2 if case=='N18' else 1):row.update(state='FAIL',classification='HARNESS_SOURCE_CALL_COUNT_FAILURE')
            row['elapsed_seconds']=time.monotonic()-beg
            self.results.append(row);save(self.root/'CASE-RESULTS.json',self.results)
            save(self.root/'SOURCE-CALLS-PRIVATE.json',self.source_calls)
            CASE.reset(token)
        return row
    async def close_fixture(self):
        try:
            await self.join_owned_coordination()
        finally:
            primary=None
            try:
                with phase('fixture_cleanup'):
                    if self.created:
                        self.process.check();require(self.client is self.role_clients['fixture'] and self.db.client is self.client and self.db.name==self.dbname and self.dbname=='mezan_r1_native_'+self.plan['fixture_uuid'],'Cleanup ownership fence failed')
                        await self.client.drop_database(self.dbname)
                        require(not await self.db.list_collection_names(),'Owned UUID not empty after drop')
                        self.cleanup={'exact_owned_UUID_dropped':True,'remaining_collections':0,'other_databases_or_files_deleted':False}
                    else:self.cleanup={'exact_owned_UUID_drop':'NOT_CREATED_NO_DROP','other_databases_or_files_deleted':False}
            finally:
                primary=sys.exc_info()[1];failures=[]
                for role in ('fixture','bootstrap'):
                    try:self.close_role(role)
                    except BaseException as close_error:failures.append(close_error)
                if failures:
                    if primary is None:raise failures[0]
                    primary.add_note('Role client close also failed: '+','.join(type(x).__name__ for x in failures))
    def audit_result(self):
        modules=[]
        for name,module in sorted(sys.modules.items()):
            file=getattr(module,'__file__',None)
            if not file:continue
            p=Path(file)
            try:rel=p.resolve().relative_to(self.backend)
            except ValueError:continue
            if p.is_file():modules.append({'module':name,'path':'backend/'+rel.as_posix(),'bytes':p.stat().st_size,'sha256':sha(p.read_bytes())})
        return {'source_modules':modules,'source_exec_records':self.source_exec,'client_events':self.client_events,'client_roles':deepcopy(self.roles),'max_concurrent_live_clients':self.live_max,'source_constructor_events':sum(e['phase']=='source_read' for e in self.client_events),'SDK_import_guard_state':getattr(self,'sdk_import_state',None),'class_guard_changes':len(self.guards),'api_calls':self.api,'refusals':self.refusals,'source_business_write_API_calls':[r for r in self.api if r['phase']=='source_read' and r['method'] not in {'find','find_one'}],'event_loop_created_before_guards':True,'synthetic_auth_release_boundary':True,'driver_alias_guards_installed_before_Motor_import':True,'implemented_handler_ids':list(ALL_CASE_IDS),'requested_mode_ids':self.requested_ids,'executed_case_ids':[r['id'] for r in self.results],'not_run_requested_ids':[x for x in self.requested_ids if x not in {r['id'] for r in self.results}],'source_call_attempts':self.source_calls,'observer_errors':self.observer_errors,'observer_save_failed':self.observer_save_failed,'coordinator_settlement':{case:{'triggered':v['triggered'],'settled':v['settled'],'callback_done':v['done'].is_set(),'writer_future_done':v['future'] is None or v['future'].done(),'errors':v['errors']} for case,v in self.coordinators.items()},'legacy_H08_scope_not_reused':True}
    async def run(self):
        fatal=None;audit={}
        try:
            await self.setup()
            by_id={item['id']:item for item in self.plan['cases']}
            for case in self.requested_ids:
                row=await self.run_case(by_id[case])
                if row['state']!='PASS':break
        except Exception as error:
            fatal={'type':type(error).__name__,'stage':'BOOTSTRAP_OR_HARNESS'}
            (self.root/'FATAL-PRIVATE.txt').write_text(traceback.format_exc(),encoding='utf8')
        finally:
            try:await self.close_fixture()
            except Exception as error:
                self.cleanup={'state':'FAILED_REFUSED_NO_OTHER_CLEANUP','error_type':type(error).__name__}
                fatal=fatal or {'type':type(error).__name__,'stage':'CLEANUP'}
                (self.root/'CLEANUP-ERROR-PRIVATE.txt').write_text(traceback.format_exc(),encoding='utf8')
            save(self.root/'BOOTSTRAP-PRIVATE.json',self.bootstrap)
            save(self.root/'CLEANUP-PRIVATE.json',self.cleanup)
            save(self.root/'WIRE-COMMANDS-PRIVATE.json',self.commands)
            save(self.root/'SOURCE-CALLS-PRIVATE.json',self.source_calls)
            save(self.root/'H09-OBSERVER-ERRORS-PRIVATE.json',self.observer_errors)
            audit=self.audit_result();save(self.root/'AUDIT-PRIVATE.json',audit)
            for key,value in self.source_env_before.items():
                if value is None:os.environ.pop(key,None)
                else:os.environ[key]=value
            if hasattr(self,'reads'):self.reads.release_identity=self.original_release
            self.restore();self.process.close()
        if self.observer_errors or self.observer_save_failed:fatal=fatal or {'type':'ObserverFailure','stage':'OBSERVER'}
        actual=[row['id'] for row in self.results]
        missing=[case for case in self.requested_ids if case not in actual]
        expected_calls=sum(2 if case=='N18' else 1 for case in self.requested_ids)
        ok=fatal is None and actual==self.requested_ids and all(row['state']=='PASS' for row in self.results) and not self.refusals and not audit['source_business_write_API_calls'] and all(e.get('allowed') is True for e in self.client_events) and all(self.roles[r]['constructors']==1 and self.roles[r]['state']=='closed' and self.roles[r]['close_returned'] and self.roles[r]['verified_ready'] and self.roles[r]['close_receipt_written'] for r in self.roles) and self.live_max==1 and audit['source_constructor_events']==0 and len(self.source_calls)==expected_calls
        import xml.etree.ElementTree as ET
        suite=ET.Element('testsuite',name='R1_native_H09_requested_cases',tests=str(len(self.results)+(1 if fatal else 0)),failures=str(sum(row['state']!='PASS' for row in self.results)),errors=str(1 if fatal else 0),skipped='0')
        for row in self.results:
            node=ET.SubElement(suite,'testcase',classname='R1_native_H09',name=row['id']+'_'+row['name'],time=str(row['elapsed_seconds']))
            if row['state']!='PASS':ET.SubElement(node,'failure',message=row.get('error_type',row.get('classification','AUDIT_FAILURE')))
        if fatal:
            node=ET.SubElement(suite,'testcase',classname='R1_native_harness',name='HARNESS_BOOTSTRAP_OBSERVER_OR_CLEANUP');ET.SubElement(node,'error',type=fatal['type'],message=fatal['stage'])
        ET.ElementTree(suite).write(self.root/'junit.xml',encoding='utf-8',xml_declaration=True)
        result={'state':'REQUESTED_MODE_CASES_PASS_NOT_COMBINED_FULL21_OR_RELEASE' if ok else 'REQUESTED_CASES_FAILED_OR_INCOMPLETE','source':SOURCE,'mode':self.mode,'cases':self.results,'fatal':fatal,'planned_all_modes':list(ALL_CASE_IDS),'implemented_handler_ids':list(ALL_CASE_IDS),'requested_mode_ids':self.requested_ids,'executed_case_ids':actual,'not_run_requested_ids':missing,'not_requested_mode_ids':[case for case in MODE_CASE_IDS[self.mode] if case not in self.requested_ids],'source_call_attempts_actual':len(self.source_calls),'source_calls_if_all_requested_completed':expected_calls,'full21_or_current_release_accepted':False,'native_client_scope':'Verified normal bootstrap1 closed+receipted before fixture1; liveMax1/sourceconstructors0. Fixture mutation uses the same client and distinct normal session, not another client.','synthetic_auth_release_seams':True,'production_Cloud_Linux_CI_ChatGPT_or_owner_acceptance':False,'finished_utc':utc()}
        save(self.root/'RESULT.json',result)
        print(json.dumps({'state':result['state'],'source':SOURCE,'mode':self.mode,'requested_ids':self.requested_ids,'executed_case_ids':actual,'not_run_requested_ids':missing,'passed':sum(row['state']=='PASS' for row in self.results),'failed':sum(row['state']!='PASS' for row in self.results),'actual_source_call_attempts':len(self.source_calls),'full21_accepted':False}),flush=True)
        return 0 if ok else 1

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--plan',required=True);parser.add_argument('--expected-plan-sha256',required=True);parser.add_argument('--expected-self-sha256',required=True);parser.add_argument('--fixture',required=True);parser.add_argument('--expected-fixture-sha256',required=True);parser.add_argument('--service-receipt',required=True);parser.add_argument('--expected-service-receipt-sha256',required=True);parser.add_argument('--mode',choices=['replica','standalone'],required=True);parser.add_argument('--output',required=True);args=parser.parse_args()
    # Local event-loop bootstrap may use a socketpair before the strict native
    # TCP allowlist. No application/DB/provider is used for this bootstrap.
    loop=asyncio.new_event_loop();asyncio.set_event_loop(loop)
    try:
        harness=Harness(args);code=loop.run_until_complete(harness.run())
    finally:loop.close()
    return code
if __name__=='__main__':raise SystemExit(main())
