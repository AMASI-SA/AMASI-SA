import ast
import hashlib
import json
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

P=Path(r'D:\CodexTaskEvidence\AMASI\R1_PHYSICAL_READ_SURFACE_20261228\metadata_capture_ff\NATIVE-PLAN-01')
O=Path(r'D:\CodexTaskEvidence\AMASI\R1_H09_ACTUAL_REVIEW_20261228\shared_memory')
def sh(b):return hashlib.sha256(b).hexdigest()
def read(n):return json.loads((P/n).read_bytes())
def save(n,v):(O/n).write_text(json.dumps(v,indent=2,ensure_ascii=False)+'\n',encoding='utf-8',newline='\n')
raw=(P/'NATIVE-HARNESS-09-02.py').read_bytes();tree=ast.parse(raw)
assert sh(raw)=='46acd7567d36287605344c0536445f8d47dd6df7e4d9b18391f2d48ef76e57f4'
manifest=read('PRIVATE-H09-INPUT-MANIFEST-11.json')
rows=[]
for row in manifest['files']:
    f=(P/row['path']).resolve();assert f.is_relative_to(P.resolve())
    b=f.read_bytes();assert len(b)==row['bytes'] and sh(b)==row['sha256']
    rows.append(dict(row))
assert len(rows)==31
prep=P/'H09-PREPARATION-CUSTODY-01'
rm=json.loads((prep/'PRIVATE-RAW-MANIFEST.json').read_bytes())
zpath=prep/'H09-PREPARATION-PRIVATE-RAW-01.zip'
zraw=zpath.read_bytes();assert len(zraw)==207992 and sh(zraw)=='b765d32fe1a18225d1f8c7a0ed177460cabeac7d329f2c4c59784c8dffb85a88'
with zipfile.ZipFile(zpath) as z:
    assert len(z.namelist())==85 and len(set(z.namelist()))==85 and z.testzip() is None
    for r in rm['files']:
        b=z.read(r['path']);assert len(b)==r['bytes'] and sh(b)==r['sha256']
assert len(rm['files'])==84

def methods(b):
    t=ast.parse(b);lines=b.decode().splitlines(keepends=True)
    cls=next(n for n in t.body if isinstance(n,ast.ClassDef) and n.name=='Harness')
    return {n.name:(n,''.join(lines[n.lineno-1:n.end_lineno]).encode()) for n in cls.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))}
cur=methods(raw);oldraw=(P/'NATIVE-HARNESS-08-02.py').read_bytes();old=methods(oldraw)
assert sh(oldraw)=='c9544143ceec513f65f5c257295cf5bdf56e00a12ec5c8edf64681f7d396cbf5'
critical=['patch','restore','refuse','audit','delegate_role','constructor_entry','construct_role','close_role','load_sdk_contract','verify_server','install_driver_guards','sdk_cached_capability','invoke','snapshot']
same=[]
for name in critical:
    n,b=cur[name];on,ob=old[name]
    assert b==ob and ast.dump(n,include_attributes=False)==ast.dump(on,include_attributes=False)
    same.append({'method':name,'line':n.lineno,'end_line':n.end_lineno,'sha256':sh(b),'byte_and_AST_exact_H08':True})

planraw=(P/'NATIVE-PLAN-08-02.json').read_bytes();plan=json.loads(planraw)
assert sh(planraw)=='7de542a2516d3d672b2b19d50f0960467ad913339e46644a94dffc77302459c6'
replica=plan['case_selection']['replica'];standalone=plan['case_selection']['standalone']
assert len(replica)==20 and len(standalone)==1 and len(set(replica+standalone))==21 and standalone==['N18']
assert len(plan['cases'])==21 and len(set(x['id'] for x in plan['cases']))==21
helper=cur['sdk_cached_capability'][0]
assignment=next(n for n in ast.walk(helper) if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='known_stage' for t in n.targets))
assert isinstance(assignment.value,ast.Compare) and isinstance(assignment.value.comparators[0],ast.Set)
allowed=set(ast.literal_eval(assignment.value.comparators[0]))
blocked=[case for case in replica+standalone if 'pre-'+case not in allowed]
assert len(blocked)==18 and blocked[0]=='N19'
run_case=cur['run_case'][0]
sample=next(n for n in ast.walk(run_case) if isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute) and n.func.attr=='sdk_cached_capability')
assert ast.unparse(sample.args[0])=="'pre-' + case"
invoke_once=cur['invoke_once'][0]
assert sum(isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute) and n.func.attr=='invoke' for n in ast.walk(invoke_once))==1
assert sum(2 if case=='N18' else 1 for case in replica+standalone)==22

pure=read('H09-PURE-HELPERS-03/RESULT.json')
assert pure['harness_sha256']==sh(raw) and pure['passed']==12 and pure['failed']==0 and pure['real_clients_or_services']==0 and pure['source_execution'] is False
xml=ET.fromstring((P/'H09-PURE-HELPERS-03/junit.xml').read_bytes());nodes=list(xml.iter('testcase'))
assert len(nodes)==12 and not any(list(n) for n in nodes)
pure_names=[n.attrib['name'] for n in nodes]
assert pure_names==[n['name'] for n in pure['results']]

derivation={
 'scope':'AST/hash/ZIP/XML static data reading only; no subject import or execution',
 'input_manifest_sha256':sh((P/'PRIVATE-H09-INPUT-MANIFEST-11.json').read_bytes()),
 'pins_verified':rows,'pins_count':31,'private_preparation_RAW':{'bytes':len(zraw),'sha256':sh(zraw),'members':85,'rows':84,'all_hashes_CRC':True,'not_published_by_peer':True},
 'unchanged_H08_critical_methods':same,'H08_original_bytes_preserved':True,
 'requested_replica_ids':replica,'requested_standalone_ids':standalone,'unique_ids':21,'full_requested_source_calls':22,
 'known_stage_literal_allowlist':sorted(allowed),'pre_case_stage_argument':ast.unparse(sample.args[0]),
 'blocked_requested_ids_before_source_call':blocked,'first_blocked_requested_id':'N19','finding_is_static_not_executed_RED':True,
 'pure_helper_original_12_PASS':{'names':pure_names,'native_or_source_or_SDK_acceptance':False,'stage_allowlist_integration_not_covered':True},
 'subject_imports_runs_clients_services_DB_network_or_source_changes_by_peer':0,
}
save('STATIC-DERIVATION.json',derivation)
print(json.dumps({'pins':31,'RAW_members':85,'critical_exact':len(same),'pure_helpers':12,'blocked_requested_ids':blocked,'first':'N19','verdict':'CHANGES_REQUESTED_H09_02_STAGE_ALLOWLIST'},ensure_ascii=False))
