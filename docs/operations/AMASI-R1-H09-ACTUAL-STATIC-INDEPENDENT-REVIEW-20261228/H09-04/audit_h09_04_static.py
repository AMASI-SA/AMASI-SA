import ast,copy,hashlib,json,zipfile,xml.etree.ElementTree as ET
from pathlib import Path
P=Path(r'D:\CodexTaskEvidence\AMASI\R1_PHYSICAL_READ_SURFACE_20261228\metadata_capture_ff\NATIVE-PLAN-01')
O=Path(r'D:\CodexTaskEvidence\AMASI\R1_H09_ACTUAL_REVIEW_20261228\shared_memory')
def sh(b):return hashlib.sha256(b).hexdigest()
def j(n):return json.loads((P/n).read_bytes())
def save(n,v):(O/n).write_text(json.dumps(v,indent=2,ensure_ascii=False)+'\n',encoding='utf-8',newline='\n')
old=(P/'NATIVE-HARNESS-09-03.py').read_bytes();new=(P/'NATIVE-HARNESS-09-04.py').read_bytes()
assert sh(old)=='93a5e90b13f5b7f313b8872e6ef1c6cf8e3c7eb99829f0883ea57f0110c8d8a9' and len(new)==98095 and sh(new)=='a3440c20009941a69a6df877aa53ea6365fba0ace834065d77fa9b0f6c0f42e2'
def parse(raw):
 t=ast.parse(raw);ls=raw.decode().splitlines(keepends=True);c=next(n for n in t.body if isinstance(n,ast.ClassDef) and n.name=='Harness')
 return t,c,{n.name:(n,''.join(ls[n.lineno-1:n.end_lineno])) for n in c.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))}
ot,oc,om=parse(old);nt,nc,nm=parse(new)
changed=sorted(k for k in om if om[k][1]!=nm[k][1]);added=sorted(set(nm)-set(om));assert changed==['__init__','assert_coordination','audit_result','listener_event','record_wire','verify_wire'] and added==['correlation_state']
same=sorted(set(om)-set(changed));assert len(same)==38
for k in same:assert ast.dump(om[k][0],include_attributes=False)==ast.dump(nm[k][0],include_attributes=False)
reversed_text=new.decode()
for k in changed:
 assert reversed_text.count(nm[k][1])==1;reversed_text=reversed_text.replace(nm[k][1],om[k][1],1)
assert reversed_text.count(nm['correlation_state'][1])==1;reversed_text=reversed_text.replace(nm['correlation_state'][1],'',1)
assert reversed_text.encode()==old
nc.body=[copy.deepcopy(om[n.name][0]) if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name in changed else n for n in nc.body if not(isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name in added)]
assert ast.dump(ot,include_attributes=False)==ast.dump(nt,include_attributes=False)
manifest=j('PRIVATE-H09-INPUT-MANIFEST-13.json');assert sh((P/'PRIVATE-H09-INPUT-MANIFEST-13.json').read_bytes())=='c4db6eb0df169ddb77bf148f46d355fd2c8b6c8ec57e2627c8f38c3dae3439d3'
rows=manifest['files'];assert len(rows)==79
by={r['path']:r for r in rows};assert len(by)==79
for r in rows:
 p=(P/r['path']).resolve();assert p.is_relative_to(P.resolve());b=p.read_bytes();assert len(b)==r['bytes'] and sh(b)==r['sha256']
oldpins=j('PRIVATE-H09-INPUT-MANIFEST-12.json')['files'];assert sh((P/'PRIVATE-H09-INPUT-MANIFEST-12.json').read_bytes())=='738492c9a98235e631fbf473c9f6e9253c5b68172b6f0ef77d5df9d034df3fe4'
assert len(oldpins)==43 and all(all(by[r['path']][k]==r[k] for k in ['path','bytes','sha256']) for r in oldpins)
plan=j('NATIVE-PLAN-09-01.json');before=j('NATIVE-PLAN-08-03.json');assert sh((P/'NATIVE-PLAN-09-01.json').read_bytes())=='7da5e273cb936b85e491806f9e7526cd74820e8acbf22d04803c9d1900a68792'
def changes(a,b,path=''):
 if type(a)!=type(b):return [path]
 if isinstance(a,dict):
  out=[]
  for k in a.keys()|b.keys():out+=changes(a[k],b[k],path+'/'+k) if k in a and k in b else [path+'/'+k]
  return out
 if isinstance(a,list):
  assert len(a)==len(b);return [v for i,(x,y) in enumerate(zip(a,b)) for v in changes(x,y,path+'/'+str(i))]
 return [] if a==b else [path]
diff=changes(before,plan)
identity_paths={'/service_root','/service_args_replica_extra/1','/fixture_uuid','/fixture_database','/modes/0/replset','/modes/0/dbpath','/modes/1/dbpath','/replica_set'}
assert {p for p in diff if not p.startswith('/H09_preparation/') and p!='/state'}==identity_paths
assert plan['fixture_database']=='mezan_r1_native_'+plan['fixture_uuid'] and plan['replica_set'] in plan['service_args_replica_extra']
assert not Path(plan['service_root']).exists() and all(not Path(m['dbpath']).exists() for m in plan['modes'])
assert plan['evidence_root']==before['evidence_root'] and Path(plan['evidence_root']).exists()
assert plan['case_selection']==before['case_selection'] and len(set(x for v in plan['case_selection'].values() for x in v))==21
assert sh((P/'RUN-NATIVE-FULL21-CAPTURE-04.py').read_bytes())=='d75e634e5d1b0c9168dc9a37010cdded7bef74da40c98f447d97458ab9c26da8'
r=j('H09-04-CORRELATION-PURE-01/RESULT.json');assert r['harness_sha256']==sh(new) and r['PASS']==12 and r['FAIL']==0 and r['real_clients_services_Source_calls']==0 and r['SDK_Source_modules_loaded']==[] and r['actual01_or03_rerun'] is False
x=ET.fromstring((P/'H09-04-CORRELATION-PURE-01/junit.xml').read_bytes());nodes=list(x.iter('testcase'));assert len(nodes)==12 and not any(list(n) for n in nodes)
assert {n.attrib['name'] for n in nodes}=={v['name'] for v in r['results']} and all(v['state']=='PASS' for v in r['results'])
capture=j('H09-04-CORRELATION01-CAPTURE/RESULT.json');assert capture['exit']==0
for name,v in capture['streams'].items():b=(P/'H09-04-CORRELATION01-CAPTURE'/name).read_bytes();assert len(b)==v['bytes'] and sh(b)==v['sha256']
assert capture['streams']['stderr.bin']['bytes']==0
wire_raw=(P/'AUTHORIZED-H09-FULL21-ATTEMPT-01/replica-outer-capture/native/WIRE-COMMANDS-PRIVATE.json').read_bytes();assert sh(wire_raw)=='8f371799123a111aabf08c73a9dbb4f11484512832413555d3514d9e4d5b3f44'
wire=json.loads(wire_raw);replay=j('H09-04-CORRELATION-PURE-01/ACTUAL01-REPLAY-PRIVATE.json');replayed=replay['replayed_journal'];assert len(wire)==len(replayed)==168 and replay['raw_original_sha256']==sh(wire_raw)
active={};last={};links=0;reuses=0
def key(v):return (v['case'],v['client_role'],tuple(v['connection']),v['request_id'])
for a,b in zip(wire,replayed):
 assert all(b[k]==v for k,v in a.items() if k not in {'sequence','monotonic_ns','thread_ident'})
 k=key(a)
 if a['kind']=='started':
  assert k not in active;reuses+=k in last;active[k]=b['sequence'];last[k]=b['sequence'];assert b['startSequence']==b['sequence']
 else:
  assert k in active and b['startSequence']==active.pop(k);links+=1
 assert b['correlation_valid'] is True
assert not active and reuses==7 and len(last)==77 and links==84
assert replay['correlation']['pending']==replay['correlation']['ambiguous_keys']==replay['correlation']['invalid_events']==0
actual=j('H09-ACTUAL01-OBSERVER-FAILURE-CUSTODY/REPORT.json');assert actual['case_outcomes']['case_PASS']==0 and actual['case_outcomes']['case_FAIL']==1 and actual['case_outcomes']['not_run_total20']==20
prep=P/'H09-04-PREPARATION-CUSTODY-01';cm=json.loads((prep/'MANIFEST.json').read_bytes());zraw=(prep/'H09-04-PREPARATION-RAW-01.zip').read_bytes();assert len(zraw)==224877 and sh(zraw)=='9712a27570bca5fab4ac5c336fdc6d421efa073bb7f02846d394b8a4cbe5581a'
with zipfile.ZipFile(prep/'H09-04-PREPARATION-RAW-01.zip') as z:
 assert len(z.namelist())==82 and len(set(z.namelist()))==82 and z.testzip() is None and len(cm['files'])==81
 for v in cm['files']:b=z.read(v['path']);assert len(b)==v['bytes'] and sh(b)==v['sha256']
first=j('H09-04-PLAN-PREP01-CLASSIFICATION.json')
save('H09-04-STATIC-DERIVATION.json',{'scope':'Static stdlib AST/JSON/hash/ZIP/XML plus old journal-to-replay data comparison only; no subject/helper/SDK import or run','harness04_sha256':sh(new),'harness03_sha256':sh(old),'changed_methods':changed,'added_methods':added,'other38methods_byte_AST_exact':same,'full_inverse03_module_bytes_AST_exact':True,'current79pins_verified':rows,'old43pins_unchanged':True,'private_RAW':{'bytes':224877,'sha256':sh(zraw),'members':82,'rows':81,'all_hashes_CRC':True},'changed_private_identity_paths_only8':sorted(identity_paths),'new_service_and_dbpaths_absent_observed':True,'common_evidence_parent_exists_unchanged_not_new_service_namespace':True,'other_plan_values_except_state_and_preparation_metadata_exact':True,'current_outer04_pinned_not_historical_orchestrator':True,'pure_current12groups':[v['name'] for v in r['results']],'pure12_PASS_no_native_acceptance':True,'data_only_actual_journal_crosscheck':{'events':168,'links':84,'sequential_reuses':7,'keys':77,'pending':0,'payload_values_unchanged_except_observer_clock_sequence_thread_metadata':True,'actual01_N01FAIL0PASS20NOTRUN_unchanged':True},'first_prep_failure_recorded_only_tool_stderr_not_exact_raw_claim':True,'first_prep_classification_sha256':sh((P/'H09-04-PLAN-PREP01-CLASSIFICATION.json').read_bytes()),'subject_and_network_actions_by_peer':0})
print(json.dumps({'verdict':'QUALIFIED_STATIC_READINESS_H09_04_PREPARATION_ONLY','pins79':True,'inverse03':True,'pure12_and_datareplay84_7':True,'new_service_namespace_absent':True,'native_run_by_peer':False}))
