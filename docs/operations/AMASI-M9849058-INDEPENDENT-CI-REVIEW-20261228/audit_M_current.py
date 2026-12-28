import collections,hashlib,io,json,re,tarfile,zipfile
from pathlib import Path,PurePosixPath
P=Path(r'D:\CodexTaskEvidence\AMASI\M_POSTMERGE_2625_20261228\r11_port_after_guard\actual-9849058')
O=Path(r'D:\CodexTaskEvidence\AMASI\M984905_CI_REVIEW_20261228\shared_memory')
M='9849058d6adee3ccbc99c2e92decf06c365c263e';A='a23f7b54e111e43ca751a4fa88ba265ffd0f381a';B='8cc3bf068ae6eda9285c3d2f63b57e0ee6f00a2e';EC='ec1c0e62de825a292f2e156717ec5b3f61449630';T='f31f76f298388b3621c024db54c2e9d553dbc41f';RG='rg5-e12e0ceebe007455d889c1c5efa61e5a5946c9b315cf775d26504828fc2f2a05'
def sh(b):return hashlib.sha256(b).hexdigest()
def j(n):return json.loads((P/n).read_bytes())
def rel(p):
 q=Path(str(p));return q.relative_to(P).as_posix() if q.is_absolute() else str(p).replace('\\','/')
def save(n,d):(O/n).write_text(json.dumps(d,indent=2,ensure_ascii=False)+'\n',encoding='utf-8',newline='\n')
zr=(P/'M9849058-CI-01.zip').read_bytes();assert len(zr)==23988625 and sh(zr)=='1a0495c9877b664c0dd3c8962d6823c1c835c37a0c401e95b1f4497a4950c143'
assert sh((P/'FINAL-REPORT.json').read_bytes())=='f75523286deff8301b688bc1ff50642cd09e3660f4a90fb46aa52c0896d991f7'
manifest=j('FINAL-MANIFEST.json');assert manifest['rows']==367 and len(manifest['payload_rows'])==367
with zipfile.ZipFile(P/'M9849058-CI-01.zip') as z:
 assert len(z.namelist())==368 and len(set(z.namelist()))==368 and z.testzip() is None
 for r in manifest['payload_rows']:
  b=z.read(r['path']);assert len(b)==r['bytes'] and sh(b)==r['sha256']
data={r['path']:(P/r['path']).read_bytes() for r in manifest['payload_rows']}
for r in manifest['payload_rows']:assert len(data[r['path']])==r['bytes'] and sh(data[r['path']])==r['sha256']
def raw(p):return data[rel(p)]
def jj(p):return json.loads(raw(p))
snap='snapshots/20261228T194533872414Z/'
runs=jj(snap+'RUNS-PAGE-1.json')['workflow_runs'];runs=[r for r in runs if r['head_sha']==M]
assert len(runs)==3 and all(r['event']=='push' and r['status']=='completed' and r['conclusion']=='success' and r['run_attempt']==1 for r in runs)
checks=jj(snap+'CHECKS-PAGE-1.json')['check_runs'];jobs=[x for v in jj(snap+'ALL-JOBS.json').values() for x in (v['jobs'] if isinstance(v,dict) else v)]
assert len(checks)==len(jobs)==11 and all(x['status']=='completed' and x['conclusion']=='success' and x['head_sha']==M for x in checks+jobs)
req=jj(snap+'REQUIRED-STATUS.json');assert req['strict'] is True and len(req['checks'])==4 and all(x['app_id']==15368 for x in req['checks'])
for r in req['checks']:assert any(c['name']==r['context'] and c['app']['id']==15368 and c['conclusion']=='success' for c in checks)
mc=jj(snap+'M-COMMIT.json');assert mc['sha']==M and [x['sha'] for x in mc['parents']]==[EC,B] and mc['tree']['sha']==T
pr=jj(snap+'PR.json');assert pr['merged'] is True and pr['head']['sha']==B and pr['merge_commit_sha']==M
pay=jj('payload-captures/20261228T194615883224Z/PAYLOADS.json');assert len(pay['runs'])==3 and pay['errors']==[]
archives=[];joblogs={};artifact_bytes={};xml=[]
for r in pay['runs']:
 assert r['run'] in {x['id'] for x in runs} and r['attempt']==1 and r['event']=='push' and r['deployment_M']==M
 attempt=jj(r['original_attempt_metadata']);assert attempt['head_sha']==M and attempt['run_attempt']==1 and attempt['conclusion']=='success'
 wz=r['whole_run_logs'];b=raw(wz['path']);assert len(b)==wz['bytes'] and sh(b)==wz['sha256']
 with zipfile.ZipFile(io.BytesIO(b)) as z:
  assert z.testzip() is None and set(z.namelist())=={x['path'] for x in wz['members']}
  for v in wz['members']:
   q=z.read(v['path']);assert len(q)==v['bytes'] and sh(q)==v['sha256'] and q==raw(v['local_file'])
  for job in r['jobs']:
   q=raw(job['log_file']);assert len(q)==job['bytes'] and sh(q)==job['sha256'] and job['head_sha']==M
   assert sum(z.read(n)==q for n in z.namelist())>=1;joblogs[job['id']]=q
 archives.append({'run':r['run'],'kind':'run','bytes':len(b),'sha256':sh(b)})
 for a in r['artifacts']:
  b=raw(a['archive']);api=a['API'];assert a['run']==r['run'] and api['id']==a['id'] and api['workflow_run']['head_sha']==M and api['expired'] is False
  assert len(b)==a['bytes']==api['size_in_bytes'] and sh(b)==a['sha256'] and api['digest']=='sha256:'+sh(b)
  with zipfile.ZipFile(io.BytesIO(b)) as z:
   assert z.testzip() is None and set(z.namelist())=={x['path'] for x in a['members']}
   for v in a['members']:
    q=z.read(v['path']);assert len(q)==v['bytes'] and sh(q)==v['sha256'] and q==raw(v['local_file'])
    if v['path'].endswith('.xml'):xml.append(v['path'])
  artifact_bytes[a['id']]=b;archives.append({'run':r['run'],'kind':'artifact','id':a['id'],'bytes':len(b),'sha256':sh(b)})
assert len(joblogs)==11 and len(archives)==7 and len(artifact_bytes)==4 and not xml
aud=jj('audits/20261228T194917049249Z/REPORT.json');literal=0;markers=0
for job in aud['jobs']:
 log=joblogs[job['id']].decode('utf-8');ls=log.splitlines()
 if job['checkout']=='LITERAL_M_EXACT_TREE':
  assert job['observations'];literal+=1
  for ob in job['observations']:assert 'git log -1' in ls[ob['command_line']-1] and M in ls[ob['value_line']-1]
 else:
  assert job['id']==161986422199 and not job['observations'] and not any('Run actions/checkout@' in s for s in ls);markers+=1
assert literal==10 and markers==1
quiet=jj('audits/20261228T194917049249Z/QUIET-SUMMARIES.json')
for v in quiet:assert joblogs[v['job']].decode().splitlines()[v['line']-1]==v['text']
assert any('104 skipped' in r['text'] for r in quiet) and any('1 deselected' in r['text'] for r in quiet) and any('Ran 163 tests' in r['text'] for r in quiet)
annotations=[x for a in aud['annotations'] for x in a['items']];assert len(annotations)==13 and collections.Counter(x['annotation_level'] for x in annotations)=={'warning':12,'notice':1}
assert not aud['retained_acquisition_failures'] and not aud['unresolved_payload_errors']
def git_oid(kind,b):return hashlib.sha1(kind.encode()+b' '+str(len(b)).encode()+b'\0'+b).hexdigest()
def records(b):
 out={}
 for row in b.split(b'\0'):
  if not row:continue
  head,name=row.split(b'\t',1);mode,typ,oid=head.decode().split();out[name.decode()]={'mode':mode,'type':typ,'oid':oid}
 return out
def tree_oid(recs):
 root={}
 for path,r in recs.items():
  node=root;parts=path.split('/')
  for d in parts[:-1]:node=node.setdefault(d,{})
  node[parts[-1]]=(r['mode'],r['oid'])
 def calc(d):
  rows=[]
  for name,v in d.items():
   mode,oid=('40000',calc(v)) if isinstance(v,dict) else v
   rows.append((name+('/' if mode=='40000' else ''),mode,name,oid))
  body=b''.join(mode.encode()+b' '+name.encode()+b'\0'+bytes.fromhex(oid) for _,mode,name,oid in sorted(rows))
  return git_oid('tree',body)
 return calc(root)
ar=records(raw('STRUCTURE-01/tree-A.stdout'));br=records(raw('STRUCTURE-01/tree-B.stdout'));assert len(ar)==len(br)==7709 and tree_oid(ar)=='ee791a9b2ad314245796f16daafe98df8c0b3f80' and tree_oid(br)==T
assert [p for p in ar if ar[p]!=br[p]]==['release/release-intent-v5.json']
for name,sha,parent in [('A',A,EC),('B',B,A)]:
 b=raw('STRUCTURE-01/commit-'+name+'.stdout');assert git_oid('commit',b)==sha and re.findall(r'^parent ([a-f0-9]{40})$',b.decode(),re.M)==[parent]
compare=jj('STRUCTURE-01/ORIGINAL-COMPARE-A-M.json');assert compare['merge_base_commit']['sha']==A and [x['filename'] for x in compare['files']]==['release/release-intent-v5.json']
for path in ['.github/workflows/mezan-production-release.yml','backend/release_protocol_v5.py','scripts/emergent_deployment_adapter.py']:
 b=raw('HOST-01/current-M-source/'+path);assert git_oid('blob',b.replace(b'\r\n',b'\n'))==br[path]['oid']
workflow=raw('HOST-01/current-M-source/.github/workflows/mezan-production-release.yml').decode();block=raw('MANUAL-JOB-01/EXACT-RELEASE-HANDOFF-BLOCK.txt').decode();assert 'cat >> "$GITHUB_STEP_SUMMARY" <<\'EOF\'' in block and block.rstrip() in workflow and 'release-handoff:' in workflow
def tarrows(b):
 rows={};files={}
 with tarfile.open(fileobj=io.BytesIO(b),mode='r:gz') as t:
  for m in t:
   assert m.isfile() or m.isdir();r={'mode':m.mode,'bytes':m.size,'kind':'file' if m.isfile() else 'directory'}
   if m.isfile():files[m.name]=t.extractfile(m).read();r['sha256']=sh(files[m.name])
   assert m.name not in rows;rows[m.name]=r
 return rows,files
def digest(rs):
 assert len(rs)==len({r['path'] for r in rs});return sh(''.join(f"{r['sha256']}\0{r['bytes']}\0{r['path']}\n" for r in sorted(rs,key=lambda x:x['path'])).encode())
host=jj('HOST-01/REPORT.json');allmaps=[];packages=[];hostsafe=[]
for h in host['hosts']:
 assert h['M']==M and joblogs[h['job_id']] and all(s['conclusion']=='success' for s in h['steps'])
 with zipfile.ZipFile(io.BytesIO(artifact_bytes[h['generated_artifact']])) as z:tr,files=tarrows(z.read('mezan-generated-release-v5.tar.gz'))
 assert len(tr)==402 and len(files)==396
 intentraw=files['release/release-intent-v5.json'];assert intentraw==raw('STRUCTURE-01/B-intent.stdout') and len(intentraw)==1795097 and sh(intentraw)=='3cbfbff3efd507f2c6a504a6d755179741e15c7cc64f957ec7de941786137964'
 intent=json.loads(intentraw);assert intent['source_git_sha']==A and intent['source_base_git_sha']==EC and intent['runtime_identity']['release_id']==RG
 fr=[{k:r[k] for k in ['path','bytes','sha256']} for r in intent['frontend_source']['files'] if not {'node_modules','.release'}.intersection(PurePosixPath(r['path']).parts)]
 fr += [{'path':p.removeprefix('frontend/'),'bytes':len(v),'sha256':sh(v)} for p,v in files.items() if p.startswith('frontend/build/')]
 be=[{k:r[k] for k in ['path','bytes','sha256']} for r in intent['backend_runtime_source']['files']]+[{'path':'release_identity.json','bytes':len(files['backend/release_identity.json']),'sha256':sh(files['backend/release_identity.json'])}]
 with zipfile.ZipFile(io.BytesIO(artifact_bytes[h['evidence_artifact']])) as z:package=json.loads(z.read('mezan-package-boundary-v5.json'))
 assert len(fr)==1900 and len(be)==1765 and package['source_git_sha']==A and package['release_id']==RG
 for name,rs in [('frontend',fr),('backend',be)]:assert package[name]['file_count']==len(rs) and package[name]['package_tree_sha256']==digest(rs)
 assert package==h['package'] and package['backend']['git_directory_present'] is False
 allmaps.append(tr);packages.append(package);hostsafe.append({'host_node':h['host_node'],'job':h['job_id'],'actual_M':True,'generated_artifact':h['generated_artifact'],'evidence_artifact':h['evidence_artifact'],'tar402_regular396_rederived':True,'frontend1900_backend1765_rederived':True,'HTTP_step14_inline_assertions_success_no_raw_bodies_or_counts':True})
assert allmaps[0]==allmaps[1] and packages[0]==packages[1]
save('DERIVATION.json',{'scope':'Current M original CI/Host/structure pure data review','M':M,'A':A,'B':B,'EC':EC,'tree':T,'RG':RG,'raw_bytes':len(zr),'raw_sha256':sh(zr),'members':368,'hash_rows':367,'all_hashes_CRC':True,'push_workflows3_success_attempt1':True,'jobs11_checks11_success_required4_App15368':True,'literal_M_checkout_logs':10,'automatic_manual_handoff_marker_no_checkout':1,'manual_marker_not_deploy_or_environment_approval':True,'all11_direct_joblogs_equal_original_current_runZIP_members':True,'runZIPs':3,'artifactZIPs':4,'XML_files':0,'XML_no_tests_inferred':True,'quiet_summaries_original':[{'job':v['job'],'line':v['line'],'text':v['text']} for v in quiet],'annotations':{'warning':12,'notice':1},'source_M_tree7709_equals_B_by_full_B_tree_reconstruction_and_provider_M_metadata':True,'A_tree_independently_reconstructed':True,'A_ancestor_M_via_canonical_B_and_EC_B_M_parents':True,'nonintent_A_records_preserved':7708,'A_to_M_only_intent_actual_compare':True,'current_M_hosts':hostsafe,'both_current_M_host_maps_packages_equal':True,'frontend_package_digest':packages[0]['frontend']['package_tree_sha256'],'backend_package_digest':packages[0]['backend']['package_tree_sha256'],'immutable_source_code_cache_current_M_blob_binding_only_no_old_execution_or_generated_assets':True,'legacy_current_B_reused_label_in_payload_is_not_B_asset_adoption':True,'original_acquisition_errors':0,'raw_remote_at_collector_freeze':False,'no_actions_GET_source_import_test_SDK_Code_build_HTTP_guard_or_lease_by_reviewer':True,'prior_R4_author_not_helper_author_no_semantic_selfapproval':True})
print(json.dumps({'verdict':'QUALIFIED_CURRENT_M_CI_HOST_STRUCTURE_DATA_PASS','3WF11jobs11checks_required4':True,'10Mcheckout1marker':True,'Host402_396_pkg1900_1765':True,'XML_NONE_no_B20954_transfer':True,'tree7709_exactB':True}))
