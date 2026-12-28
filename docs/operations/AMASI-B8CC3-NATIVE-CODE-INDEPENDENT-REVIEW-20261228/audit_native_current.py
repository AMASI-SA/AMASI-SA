import collections,datetime,hashlib,io,json,stat,tarfile,zipfile
from pathlib import Path,PurePosixPath
N=Path(r'D:\CodexTaskEvidence\AMASI\B8CC3_NATIVE_CODE_20261228\root\ORIGINAL-01\NATIVE-A23-B8CC3-RAW-01.zip')
H=Path(r'D:\CodexTaskEvidence\AMASI\B8CC3_RELEASE_BCI_20261228\r11_port_after_guard\HOST-01')
O=Path(r'D:\CodexTaskEvidence\AMASI\B8CC3_NATIVE_INDEPENDENT_REVIEW_20261228\shared_memory')
A='a23f7b54e111e43ca751a4fa88ba265ffd0f381a';B='8cc3bf068ae6eda9285c3d2f63b57e0ee6f00a2e';J='ec1c0e62de825a292f2e156717ec5b3f61449630';RG='rg5-e12e0ceebe007455d889c1c5efa61e5a5946c9b315cf775d26504828fc2f2a05'
T={'J':'af92927c87d62975dc3cd9dcdb26bb46614c2e89','A':'ee791a9b2ad314245796f16daafe98df8c0b3f80','B':'f31f76f298388b3621c024db54c2e9d553dbc41f'}
def sh(b):return hashlib.sha256(b).hexdigest()
def save(n,v):(O/n).write_text(json.dumps(v,indent=2,ensure_ascii=False)+'\n',encoding='utf-8',newline='\n')
def safe(n):
 p=PurePosixPath(n);assert n and '\\' not in n and not p.is_absolute() and '..' not in p.parts and ':' not in p.parts[0]
def tz(s):
 d=datetime.datetime.fromisoformat(s);assert d.utcoffset() is not None;return d
def tar_data(raw):
 rows={};files={}
 with tarfile.open(fileobj=io.BytesIO(raw),mode='r:gz') as t:
  for m in t:
   safe(m.name);assert m.name not in rows and (m.isfile() or m.isdir())
   r={'mode':m.mode,'kind':'file' if m.isfile() else 'directory','bytes':m.size}
   if m.isfile():
    b=t.extractfile(m).read();assert len(b)==m.size;files[m.name]=b;r['sha256']=sh(b)
   rows[m.name]=r
 assert len(rows)==len({n.casefold() for n in rows})
 return rows,files
def digest(rows):
 assert len(rows)==len({r['path'] for r in rows})==len({r['path'].casefold() for r in rows})
 return sh(''.join(f"{r['sha256']}\0{r['bytes']}\0{r['path']}\n" for r in sorted(rows,key=lambda x:x['path'])).encode())

zr=N.read_bytes();assert len(zr)==5339146 and sh(zr)=='c741b425c1c6f2095ddd97f2d93b21e8ed80630e0191d6176655a5ff3f0db691'
with zipfile.ZipFile(N) as z:
 names=z.namelist();assert len(names)==724 and len(set(names))==len({n.casefold() for n in names})==724 and z.testzip() is None
 data={n:z.read(n) for n in names}
 for n in names:safe(n)
def j(n):return json.loads(data[n])
cap=j('CAPTURE-MANIFEST.json');assert (cap['source_A23'],cap['source_base_EC1'],cap['B'],cap['runtime_release_id'])==(A,J,B,RG)
assert len(cap['files'])==723 and {r['path'] for r in cap['files']}==set(names)-{'CAPTURE-MANIFEST.json'}
for r in cap['files']:assert len(data[r['path']])==r['bytes'] and sh(data[r['path']])==r['sha256']
nm=j('native/MANIFEST.json');assert len(nm['files'])==691
for r in nm['files']:assert len(data['native/'+r['path']])==r['bytes'] and sh(data['native/'+r['path']])==r['sha256']
assert len(data['native/MANIFEST.json'])==125994
pins={'launcher/BOOTSTRAP.py':'3028742c0904049fc5575d8b51dec77e7d18a298a871f68910c4ba1a48267f1e','native/linux_rehearsal.py':'7fcda9469348654201ceded2e8b6a5f2b682e3a685b497e4c101e0de92ae9457','native/proof_check.py':'5303e40fce095078264d159557f9ed6fc912cb9f767c9aca03b7dcb6762e9429','native/REVIEWED-ENTRYPOINTS.json':'0ac293f89e2f75f189fc7403bce8496153e9985bb48d1ed1839bcdaa83566efb'}
for n,h in pins.items():assert sh(data[n])==h
runtime=j('launcher/RUNTIME-FILES-MANIFEST.json')
assert runtime['two_key_parent_env_correction_only'] is True
for r in runtime['files']:assert len(data['native/'+r['path']])==r['bytes'] and sh(data['native/'+r['path']])==r['sha256']
launch=j('launcher/LAUNCH.json');completion=j('launcher/COMPLETION.json');inputs=j('launcher/INPUTS.json')
assert launch['argv']==completion['argv']==inputs['argv'] and completion['exit_code']==0 and data['launcher/exit'].strip()==b'0'
assert launch['monitor_pid']==completion['monitor_pid']
assert launch['launcher']==cap['launcher'] and launch['argv'][2]==cap['launcher']+'/linux_rehearsal.py'
assert launch['argv'][3:]==['--source-sha',A,'--source-base-sha',J,'--deployment-sha',B,'--runtime-release-id',RG,'--candidate-intent-sha256','3cbfbff3efd507f2c6a504a6d755179741e15c7cc64f957ec7de941786137964','--expected-host-node','24.19.0']
for n in ['native.stdout','native.stderr']:
 r=completion[n];assert len(data['launcher/'+n])==r['bytes'] and sh(data['launcher/'+n])==r['sha256']
assert len(data['launcher/native.stdout'])==358 and not data['launcher/native.stderr']
assert tz(completion['finished_utc']).isoformat()=='2026-12-28T18:13:22.766880+00:00'
last=json.loads(data['launcher/native.stdout'].decode().splitlines()[-1]);assert last['manifest']['sha256']==sh(data['native/MANIFEST.json']) and last['manifest']['bytes']==125994
result=j('native/RESULT.json');assert (result['A'],result['J'],result['B'],result['RG'])==(A,J,B,RG)
assert result['failure'] is None and result['result']=='ISOLATED_LINUX_BUILD_PACKAGE_REHEARSAL_PASSED_NOT_DEPLOYMENT'
assert result['preview_http_runtime_acceptance']=='NOT_RUN_BY_EXPLICIT_SCOPE' and result['lease_publish_operations'] is False and result['financial_provider_model_calls'] is False
assert result['monitor_is_observation_not_lease_or_atomic_fence'] and result['main_untracked_not_enumerated_or_modified'] and result['original_status_operation_lock_side_effect_disclosed']
assert j('native/SOURCE-TREES.json')==T
ni=j('native/INPUTS.json');assert all(ni[k]==v for k,v in {'A':A,'B':B,'J':J,'RG':RG,'expected_host_node':'24.19.0','host_yarn':'1.22.22','governed_node':'22.23.2','governed_yarn':'1.22.22','platform':'Linux','architecture':'aarch64'}.items())
pre=j('launcher/PREFLIGHT.json');assert pre['HEAD']==pre['fresh_origin_production']==J and pre['tracked_clean'] is True and pre['branch']=='hotfix/prod-snap-meta-final' and pre['original_guard']['active'] is False
pc=j('launcher/PREFLIGHT-COMMANDS.json');assert len(pc)==9
for c in pc:
 assert c['exit_code']==0 and not c['timed_out']
 for st in ['stdout','stderr']:
  r=c[st];assert len(data['launcher/'+r['path']])==r['bytes'] and sh(data['launcher/'+r['path']])==r['sha256']
observations=j('native/MAIN-OBSERVATIONS.json');assert len(observations)==44
for r in observations:
 assert r['acceptable'] and r['head_before']==r['head_after']==J and r['tree']==T['J'] and r['branch']=='hotfix/prod-snap-meta-final'
 assert r['tracked_status_before']==r['tracked_status_after']=='' and r['guard']['active'] is False and r['guard'].get('incomplete_lease_directory',False) is False
assert observations[0]==j('native/MAIN-BEFORE.json') and observations[-1]==j('native/MAIN-AFTER.json')
commands=j('native/COMMANDS.json');assert len(commands)==337 and [c['index'] for c in commands]==list(range(1,338))
expected_one={'nonempty-J-A','nonempty-A-B-intent'};trace=[]
for c in commands:
 assert c['exit']==(1 if c['label'] in expected_one else 0) and c['stop_reason'] is None and tz(c['started_utc'])<=tz(c['ended_utc'])
 for st in ['stdout','stderr']:
  assert len(data['native/'+c[st]])==c[st+'_record']['bytes'] and sh(data['native/'+c[st]])==c[st+'_record']['sha256']
 if c['cwd']=='/app':
  assert (c['argv'][:2]==['git','--no-optional-locks'] and c['argv'][2] in ['rev-parse','symbolic-ref','status']) or c['argv'][1:]==['scripts/production_release_guard.py','status']
 trace.append({'index':c['index'],'label':c['label'],'exit':c['exit'],'cwd_class':'Main observation' if c['cwd']=='/app' else 'owned isolated scope','stdout_bytes':c['stdout_record']['bytes'],'stdout_sha256':c['stdout_record']['sha256'],'stderr_bytes':c['stderr_record']['bytes'],'stderr_sha256':c['stderr_record']['sha256']})
by={c['label']:c for c in commands if not c['label'].startswith('main-')}
required={'public-clone','checkout-owned-B','clean-clone','J-ancestor-A','A-ancestor-B','no-intent-history-J-A','unchanged-J-A-intent','A-B-intent-only','original-intent-validator','original-adapter-evidence','host-frozen-install','actual-emergent-yarn-build','original-verify-frontend','original-verify-packages','original-CI-identity-assertions','post-build-clean','post-build-B','archive-CI-generated-outputs'}
assert required<=set(by)
def out(n):return data['native/'+by[n]['stdout']]
assert out('post-build-clean')==b'' and out('post-build-B').decode().strip()==B
assert j('native/OWNED-GIT-REMOVED.json')['gitless'] and j('native/OWNED-GIT-RESTORED.json')['restored']
assert tz(j('native/OWNED-GIT-REMOVED.json')['utc'])<tz(by['original-verify-frontend']['started_utc'])<tz(j('native/OWNED-GIT-RESTORED.json')['utc'])
nr,files=tar_data(data['native/generated-package-inputs.tar.gz']);assert len(nr)==402 and len(files)==396
assert sum(n.startswith('frontend/build/') for n in files)==393
intentraw=files['release/release-intent-v5.json'];assert len(intentraw)==1795097 and sh(intentraw)=='3cbfbff3efd507f2c6a504a6d755179741e15c7cc64f957ec7de941786137964'
intent=json.loads(intentraw);assert intent['source_git_sha']==A and intent['source_base_git_sha']==J
identity=files['backend/release_identity.json'];assert json.loads(identity)==intent['runtime_identity']
meta=files['frontend/build/build-meta.json'];md=json.loads(meta);assert md['git_sha']==A and len(md['files'])==392 and len(md['public_files'])==390
proofraw=files['frontend/.release/reproducible-build.json'];proof=json.loads(proofraw);summary=intent['frontend_reproducibility']
assert proof=={k:v for k,v in summary.items() if k!='proof_file'} and sh(proofraw)==summary['proof_file']['sha256'] and len(proofraw)==summary['proof_file']['bytes']
frontend=[{k:r[k] for k in ['path','bytes','sha256']} for r in intent['frontend_source']['files'] if not {'node_modules','.release'}.intersection(PurePosixPath(r['path']).parts)]
frontend += [{'path':p.removeprefix('frontend/'),'bytes':len(v),'sha256':sh(v)} for p,v in files.items() if p.startswith('frontend/build/')]
backend=[{k:r[k] for k in ['path','bytes','sha256']} for r in intent['backend_runtime_source']['files']]+[{'path':'release_identity.json','bytes':len(identity),'sha256':sh(identity)}]
assert len(frontend)==1900 and len(backend)==1765
package=json.loads(out('original-verify-packages'));assert package['source_git_sha']==A and package['release_id']==RG
for name,rows in [('frontend',frontend),('backend',backend)]:assert package[name]['file_count']==len(rows) and package[name]['package_tree_sha256']==digest(rows)
assert package['frontend']['build_meta']['sha256']==sh(meta) and package['backend']['identity']['sha256']==sh(identity)
frontendproof=json.loads(out('original-verify-frontend'));assert frontendproof['frontend_build']==intent['frontend_build'] and frontendproof['frontend_reproducibility']==summary

hzr=(H/'HOST-RAW-01.zip').read_bytes();assert len(hzr)==17843304 and sh(hzr)=='884fe2fcd9a7add22209b2139662bfef0e338588332876f01197c26051ccd05f'
host_matches=[]
with zipfile.ZipFile(io.BytesIO(hzr)) as hz:
 assert hz.testzip() is None and len(hz.namelist())==45
 hm=json.loads(hz.read('MANIFEST.json'));assert hm['rows']==44 and len(hm['payload_rows'])==44
 for r in hm['payload_rows']:assert len(hz.read(r['path']))==r['bytes'] and sh(hz.read(r['path']))==r['sha256']
 for host,generated,evidence in [('20.20.2',18069977467,18070047236),('24.19.0',18069802193,18069817216)]:
  with zipfile.ZipFile(io.BytesIO(hz.read(f'original-get/artifact-{generated}.bin'))) as gz:
   assert gz.testzip() is None;hr,hf=tar_data(gz.read('mezan-generated-release-v5.tar.gz'))
   assert nr==hr and set(files)==set(hf) and all(files[n]==hf[n] for n in files)
  with zipfile.ZipFile(io.BytesIO(hz.read(f'original-get/artifact-{evidence}.bin'))) as ez:
   assert ez.testzip() is None;ep=json.loads(ez.read('mezan-package-boundary-v5.json'));assert ep==package
  host_matches.append({'outer_host':host,'generated_artifact':generated,'evidence_artifact':evidence,'tar_paths_modes_sizes_hashes_all402_equal':True,'regular_file_bytes_all396_equal':True,'full_package_proof_equal':True})
comparison=Path(r'D:\CodexTaskEvidence\AMASI\NATIVE_B8CC3_COMPARISON_20261228\r11_port_after_guard\ACTUAL-01\REPORT.json')
assert sh(comparison.read_bytes())=='a5c68ee2b8ba134b96489a10b225f2cdd47464f8d78ab950e4fee1f01bf9d845'
save('SANITIZED-COMMAND-CROSSCHECK.json',trace)
save('NATIVE-DERIVATION.json',{'scope':'Independent stdlib raw-data/custody/control audit; no subject/helper/source/SDK import or execution','A':A,'B':B,'J':J,'RG':RG,'RAW_bytes':5339146,'RAW_sha256':sh(zr),'outer_members_CRC':724,'capture_rows_hashes':723,'native_manifest_bytes':125994,'native_manifest_sha256':sh(data['native/MANIFEST.json']),'native_manifest_rows_hashes':691,'completion_exit0':True,'completion_UTC':completion['finished_utc'],'stdout_bytes':358,'stdout_sha256':sh(data['launcher/native.stdout']),'stderr_bytes':0,'337_commands_all_streams_verified':True,'controlled_exit1_labels':sorted(expected_one),'335_other_commands_exit0':True,'preflight_commands9_exit0':True,'Main44_observed_inactive_clean_EC_not_atomic_fence':True,'main_untracked_not_inspected':True,'original_status_operation_lock_side_effect_disclosed':True,'host_platform':{'system':'Linux','arch':'aarch64','hostNode':'24.19.0','hostYarn':'1.22.22','governedNode':'22.23.2','governedYarn':'1.22.22'},'owned_Gitless_remove_restore_context':True,'original_loader_fullGit_frontend_packages_identity_commands_exit0_contextual_only':True,'tar_members':402,'regular_records':396,'generated_records_excluding_tracked_intent':395,'frontend_build_regular_files':393,'buildmeta_file_rows':392,'public_files':390,'frontend_package_records':1900,'backend_package_records':1765,'frontend_package_digest':digest(frontend),'backend_package_digest':digest(backend),'both_current_Hosts':host_matches,'full_raw_reproducibility_file_matches_summary_minus_self_file_record_not_literal_summary':True,'source_body_manifests_Git_execution_proof_not_all_source_raw_bodies_independently_present':True,'preview_runtime_HTTP':'NOT_RUN','no_native_HTTP_or_publication_transfer_from_CIHosts':True,'prior_R4_author_not_helper_author':True,'semantic_R4_or_helper_self_approval':False,'reader02_author_comparison_a5c68_used_as_one_input_not_sole_verdict':True,'no_subject_or_network_actions_by_reviewer':True})
print(json.dumps({'verdict':'QUALIFIED_CURRENT_NATIVE_DATA_CUSTODY_CONTROL_PASS','outer724_capture723_native691':True,'commands337_observations44':True,'bothHosts402_396_byte_mode_equal':True,'package1900_1765':True,'HTTP_NOT_RUN':True}))
