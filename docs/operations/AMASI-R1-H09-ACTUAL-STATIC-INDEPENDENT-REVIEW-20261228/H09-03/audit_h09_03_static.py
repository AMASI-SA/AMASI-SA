import ast,copy,hashlib,json,zipfile,xml.etree.ElementTree as ET
from pathlib import Path
P=Path(r'D:\CodexTaskEvidence\AMASI\R1_PHYSICAL_READ_SURFACE_20261228\metadata_capture_ff\NATIVE-PLAN-01')
O=Path(r'D:\CodexTaskEvidence\AMASI\R1_H09_ACTUAL_REVIEW_20261228\shared_memory')
def sh(b):return hashlib.sha256(b).hexdigest()
def read(n):return json.loads((P/n).read_bytes())
def save(n,v):(O/n).write_text(json.dumps(v,indent=2,ensure_ascii=False)+'\n',encoding='utf-8',newline='\n')
a=(P/'NATIVE-HARNESS-09-02.py').read_bytes();b=(P/'NATIVE-HARNESS-09-03.py').read_bytes()
assert sh(a)=='46acd7567d36287605344c0536445f8d47dd6df7e4d9b18391f2d48ef76e57f4'
assert len(b)==93173 and sh(b)=='93a5e90b13f5b7f313b8872e6ef1c6cf8e3c7eb99829f0883ea57f0110c8d8a9'
ta,tb=ast.parse(a),ast.parse(b)
def method(t,name):
 c=next(n for n in t.body if isinstance(n,ast.ClassDef) and n.name=='Harness')
 return next(n for n in c.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name==name)
def assignment(t):
 m=method(t,'sdk_cached_capability')
 return next(n for n in m.body if isinstance(n,ast.Assign) and len(n.targets)==1 and isinstance(n.targets[0],ast.Name) and n.targets[0].id=='known_stage')
aa,ab=assignment(ta),assignment(tb)
assert aa.lineno==ab.lineno==305 and aa.end_lineno==ab.end_lineno
la=a.splitlines(keepends=True)[aa.lineno-1];lb=b.splitlines(keepends=True)[ab.lineno-1]
assert b.count(lb)==1 and b.replace(lb,la,1)==a
for parent in ast.walk(tb):
 for key,value in ast.iter_fields(parent):
  if isinstance(value,list):
   for i,node in enumerate(value):
    if node is ab:value[i]=copy.deepcopy(aa)
assert ast.dump(ta,include_attributes=False)==ast.dump(tb,include_attributes=False)
expected="stage in {'pre-init', 'standalone-hello', 'fixture-hello'} or (role == 'fixture' and stage.startswith('pre-') and (stage[4:] in self.requested_ids) and (stage[4:] in MODE_CASE_IDS.get(self.mode, ())))"
# Compare AST, independent of unparse parentheses/spacing. This parses an expression only.
assert ast.dump(ab.value,include_attributes=False)==ast.dump(ast.parse(expected,mode='eval').body,include_attributes=False)

manifest=read('PRIVATE-H09-INPUT-MANIFEST-12.json')
assert sh((P/'PRIVATE-H09-INPUT-MANIFEST-12.json').read_bytes())=='738492c9a98235e631fbf473c9f6e9253c5b68172b6f0ef77d5df9d034df3fe4'
rows=[]
for r in manifest['files']:
 f=(P/r['path']).resolve();assert f.is_relative_to(P.resolve())
 raw=f.read_bytes();assert len(raw)==r['bytes'] and sh(raw)==r['sha256'];rows.append(dict(r))
assert len(rows)==43
old_manifest=read('PRIVATE-H09-INPUT-MANIFEST-11.json')
assert sh((P/'PRIVATE-H09-INPUT-MANIFEST-11.json').read_bytes())=='51ad0fa0e63f3800b9c4104a2a3a4359d17e5e1d1fa94bb971af4024d6ce5d01'
for r in old_manifest['files']:
 raw=(P/r['path']).read_bytes();assert len(raw)==r['bytes'] and sh(raw)==r['sha256']
plan_old=read('NATIVE-PLAN-08-02.json');plan=read('NATIVE-PLAN-08-03.json')
assert sh((P/'NATIVE-PLAN-08-03.json').read_bytes())=='882f285a9ec87d3b1daa8c84fb0ef1825113725908b584a5ab7d5f6e78220e3d'
assert {k:v for k,v in plan.items() if k!='H09_preparation'}=={k:v for k,v in plan_old.items() if k!='H09_preparation'}
assert plan['H09_preparation']['harness']=='NATIVE-HARNESS-09-03.py' and plan['H09_preparation']['harness_sha256']==sh(b)
assert sh((P/'RUN-NATIVE-FULL21-CAPTURE-04.py').read_bytes())=='d75e634e5d1b0c9168dc9a37010cdded7bef74da40c98f447d97458ab9c26da8'
current=read('H09-03-STAGE-GUARDS-01/RESULT.json');assert current['harness_sha256']==sh(b)
assert current['PASS']==10 and current['FAIL']==0 and current['known_requested_mode_ids_accepted']==21
assert current['real_clients_services_source_calls']==0 and current['SDK_Source_modules_loaded']==[] and current['old12_helper_or_native_rerun'] is False
assert len(current['rejected_cases'])==13 and all(r['cache_reads']==0 for r in current['rejected_cases'])
accepted={(r['mode'],r['id']) for r in current['accepted_known_ids']}
planned={(m,c) for m,ids in plan['case_selection'].items() for c in ids}
assert len(accepted)==len(planned)==21 and accepted==planned
assert all(r['stage']=='pre-'+r['id'] for r in current['accepted_known_ids'])
x=ET.fromstring((P/'H09-03-STAGE-GUARDS-01/junit.xml').read_bytes());nodes=list(x.iter('testcase'))
assert len(nodes)==10 and not any(list(n) for n in nodes)
assert {n.attrib['name'] for n in nodes}=={r['name'] for r in current['rows']} and all(r['state']=='PASS' for r in current['rows'])
capture=read('H09-03-STAGE-GUARDS01-CAPTURE/RESULT.json');assert capture['exit']==0
for name,r in capture['streams'].items():
 raw=(P/'H09-03-STAGE-GUARDS01-CAPTURE'/name).read_bytes();assert len(raw)==r['bytes'] and sh(raw)==r['sha256']
assert capture['streams']['stderr.bin']['bytes']==0
assert read('H09-PURE-HELPERS-03/RESULT.json')['harness_sha256']==sh(a)

prep=P/'H09-03-PREPARATION-CUSTODY-01';rm=json.loads((prep/'PRIVATE-RAW-MANIFEST.json').read_bytes())
zpath=prep/'H09-03-PREPARATION-PRIVATE-RAW-01.zip';zr=zpath.read_bytes()
assert len(zr)==127413 and sh(zr)=='af1e694b84b18c56b68d78d16f8ebe06ad0e6cd1ff07c9ea08758cd52e35f204'
with zipfile.ZipFile(zpath) as z:
 assert len(z.namelist())==70 and len(set(z.namelist()))==70 and z.testzip() is None
 for r in rm['files']:
  v=z.read(r['path']);assert len(v)==r['bytes'] and sh(v)==r['sha256']
assert len(rm['files'])==69
save('H09-03-STATIC-DERIVATION.json',{
 'scope':'Pure static data reading: AST/hash/ZIP/XML only, no target imports or calls',
 'old02_sha256':sh(a),'new03_sha256':sh(b),'changed_assignment_line':305,
 'old_assignment_text':la.decode().strip(),'new_assignment_text':lb.decode().strip(),
 'reverse_single_assignment_restores_entire02_bytes':True,'normalized_entire_module_AST_exact02':True,
 'all43_current_pins':rows,'all31_original02_pins_unchanged':True,
 'plan_only_H09_preparation_metadata_changed':True,'all_other_plan_fields_exact_including_private_identity_roles_cases_clocks_limits':True,
 'outer04_unchanged':True,'current_pure_guard_groups_PASS':10,'accepted_requested_IDs':21,
 'accepted_IDs_equal_exact_plan_modes':True,'rejected_examples13_before_property_read':True,
 'pure_group_names':[r['name'] for r in current['rows']],
 'pure_controls_are_public_property_doubles_not_native':True,'historical02_helpers12_not_rerun_or_relabelled':True,
 'preparation_RAW':{'bytes':127413,'sha256':sh(zr),'members':70,'rows':69,'all_hashes_CRC_verified':True,'private_D_only':True},
 'H09_02_F01_closed_in03_only':True,'H09_02_changes_requested_preserved':'7356ab5055123ad7fd8641be95fbc2addce58839',
 'subject_imports_helpers_tests_SDK_clients_services_DB_network_or_source_changes_by_peer':0,
})
print(json.dumps({'verdict':'QUALIFIED_STATIC_PASS_H09_03_DELTA_ONLY','43pins':True,'old31_unchanged':True,'fullmodule_outside_assignment_exact':True,'pure10_groups':True,'native_NOT_RUN':True}))
