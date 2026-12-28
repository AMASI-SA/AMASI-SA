"""Pure stdlib archive/data reader. Does not import or execute release/helper/source code."""
from pathlib import Path,PurePosixPath
import argparse,datetime,hashlib,io,json,re,stat,tarfile,zipfile

A='a23f7b54e111e43ca751a4fa88ba265ffd0f381a'
J='ec1c0e62de825a292f2e156717ec5b3f61449630'
B='8cc3bf068ae6eda9285c3d2f63b57e0ee6f00a2e'
RG='rg5-e12e0ceebe007455d889c1c5efa61e5a5946c9b315cf775d26504828fc2f2a05'
INTENT_SHA='3cbfbff3efd507f2c6a504a6d755179741e15c7cc64f957ec7de941786137964'
LAUNCHER='/tmp/amasi-a23b8cc-launch-4l6muytj'
NATIVE='/tmp/amasi-v5-linux-rehearsal-ii_s0l9c'
MONITOR=16829
HOSTROOT=Path(r'D:\CodexTaskEvidence\AMASI\B8CC3_RELEASE_BCI_20261228\r11_port_after_guard\HOST-01')
ROOT=Path(__file__).resolve().parent
sha=lambda b:hashlib.sha256(b).hexdigest()
def save(p,value):p.write_bytes((json.dumps(value,indent=2,sort_keys=True)+'\n').encode())
def safe(name):
 p=PurePosixPath(name)
 assert name and '\\' not in name and not p.is_absolute() and '..' not in p.parts and ':' not in p.parts[0]
 assert p.as_posix()==name.rstrip('/'),name
 return p
def digest(rows):return sha(''.join(f"{r['sha256']}\0{r['bytes']}\0{r['path']}\n" for r in sorted(rows,key=lambda r:r['path'])).encode())
def by_path(rows):
 assert len({r['path'] for r in rows})==len({r['path'].casefold() for r in rows})==len(rows)
 return {r['path']:r for r in rows}
def main(args):
 archive=Path(args.archive).resolve(strict=True)
 assert archive.is_file() and not Path(args.archive).is_symlink()
 assert archive.stat().st_size==args.bytes and re.fullmatch('[a-f0-9]{64}',args.sha256)
 with archive.open('rb') as f:
  h=hashlib.sha256()
  for block in iter(lambda:f.read(1024*1024),b''):h.update(block)
 assert h.hexdigest()==args.sha256
 out=Path(args.out).resolve();assert out.parent==ROOT and not out.exists()
 out.mkdir()
 with zipfile.ZipFile(archive) as z:
  info=z.infolist();names=[x.filename for x in info]
  assert len(info)<=2500 and len(names)==len(set(names))==len({n.casefold() for n in names})
  assert sum(x.file_size for x in info)<=256*1024*1024 and z.testzip() is None
  for x in info:
   safe(x.filename);assert not x.is_dir() and x.file_size<=64*1024*1024
   assert stat.S_IFMT(x.external_attr>>16) not in [stat.S_IFLNK,stat.S_IFCHR,stat.S_IFBLK,stat.S_IFIFO,stat.S_IFSOCK]
  data={n:z.read(n) for n in names}
 capture=json.loads(data['CAPTURE-MANIFEST.json'])
 assert capture['source_A23']==A and capture['source_base_EC1']==J and capture['B']==B and capture['runtime_release_id']==RG
 assert capture['launcher']==LAUNCHER and capture['evidence_root']==NATIVE
 capture_rows=capture['files'];assert set(by_path(capture_rows))==set(names)-{'CAPTURE-MANIFEST.json'}
 for row in capture_rows:
  raw=data[row['path']];assert len(raw)==row['bytes'] and sha(raw)==row['sha256']
 native_manifest=json.loads(data['native/MANIFEST.json']);assert native_manifest['owned_root']==NATIVE
 assert capture['original_native_manifest_rows_verified']==len(native_manifest['files'])
 for row in native_manifest['files']:
  safe(row['path']);raw=data['native/'+row['path']];assert len(raw)==row['bytes'] and sha(raw)==row['sha256']
 def j(name):return json.loads(data[name])
 helpers={'native/linux_rehearsal.py':'7fcda9469348654201ceded2e8b6a5f2b682e3a685b497e4c101e0de92ae9457','native/proof_check.py':'5303e40fce095078264d159557f9ed6fc912cb9f767c9aca03b7dcb6762e9429','native/REVIEWED-ENTRYPOINTS.json':'0ac293f89e2f75f189fc7403bce8496153e9985bb48d1ed1839bcdaa83566efb','launcher/RUNTIME-FILES-MANIFEST.json':'9d13877a713bd75d7c4925246bcd056b2e4ed0fa4350ebceb6ea2083cca07a03','launcher/BOOTSTRAP.py':'3028742c0904049fc5575d8b51dec77e7d18a298a871f68910c4ba1a48267f1e'}
 for name,pin in helpers.items():assert sha(data[name])==pin,name
 inputs=j('launcher/INPUTS.json');launch=j('launcher/LAUNCH.json');completion=j('launcher/COMPLETION.json')
 assert launch['launcher']==LAUNCHER and launch['monitor_pid']==completion['monitor_pid']==MONITOR
 argv=inputs['argv'];assert argv==launch['argv']==completion['argv']
 assert argv[0].startswith('/') and argv[1:3]==['-B',LAUNCHER+'/linux_rehearsal.py']
 assert argv[3:]==['--source-sha',A,'--source-base-sha',J,'--deployment-sha',B,'--runtime-release-id',RG,'--candidate-intent-sha256',INTENT_SHA,'--expected-host-node','24.19.0']
 assert data['launcher/exit'].strip()==b'0' and completion['exit_code']==0
 for name in ['native.stdout','native.stderr']:
  raw=data['launcher/'+name];assert len(raw)==completion[name]['bytes'] and sha(raw)==completion[name]['sha256']
 stdout_objects=[json.loads(s) for s in data['launcher/native.stdout'].decode().splitlines() if s.startswith('{')]
 last=stdout_objects[-1]
 assert last['result']=='ISOLATED_LINUX_BUILD_PACKAGE_REHEARSAL_PASSED_NOT_DEPLOYMENT' and last['evidence_root']==NATIVE
 assert last['manifest']['bytes']==len(data['native/MANIFEST.json']) and last['manifest']['sha256']==sha(data['native/MANIFEST.json'])
 result=j('native/RESULT.json')
 assert all(result[k]==v for k,v in [('A',A),('J',J),('B',B),('RG',RG),('result',last['result'])])
 assert result['financial_provider_model_calls'] is False and result['lease_publish_operations'] is False and result['observed_main_state_acceptable'] is True
 assert result['monitor_is_observation_not_lease_or_atomic_fence'] is True and result['preview_http_runtime_acceptance']=='NOT_RUN_BY_EXPLICIT_SCOPE'
 observed=j('native/MAIN-OBSERVATIONS.json');assert observed
 for o in observed:
  assert o['acceptable'] and o['head_before']==o['head_after']==J and o['branch']=='hotfix/prod-snap-meta-final'
  assert o['tree']=='af92927c87d62975dc3cd9dcdb26bb46614c2e89' and o['tracked_status_before']==o['tracked_status_after']==''
  assert o['guard']['active'] is False and o['guard'].get('incomplete_lease_directory',False) is False
 assert j('native/MAIN-BEFORE.json')==observed[0] and j('native/MAIN-AFTER.json')==observed[-1]
 preflight=j('launcher/PREFLIGHT.json')
 assert preflight['HEAD']==preflight['fresh_origin_production']==J and preflight['tracked_clean'] is True
 assert preflight['branch']=='hotfix/prod-snap-meta-final' and preflight['original_guard']['active'] is False
 assert preflight['host_node']=='24.19.0' and preflight['host_yarn']=='1.22.22' and preflight['platform']=='Linux' and preflight['architecture']=='aarch64'
 assert j('native/SOURCE-TREES.json')=={'J':'af92927c87d62975dc3cd9dcdb26bb46614c2e89','A':'ee791a9b2ad314245796f16daafe98df8c0b3f80','B':'f31f76f298388b3621c024db54c2e9d553dbc41f'}
 ni=j('native/INPUTS.json');assert all(ni[k]==v for k,v in [('A',A),('J',J),('B',B),('RG',RG),('intent_sha256',INTENT_SHA),('expected_host_node','24.19.0'),('host_yarn','1.22.22'),('governed_node','22.23.2'),('governed_yarn','1.22.22'),('platform','Linux'),('architecture','aarch64')])
 command_rows=j('native/COMMANDS.json');assert command_rows and [x['index'] for x in command_rows]==list(range(1,len(command_rows)+1))
 allowed_one={'nonempty-J-A','nonempty-A-B-intent'}
 for c in command_rows:
  assert c['exit']==(1 if c['label'] in allowed_one else 0),(c['label'],c['exit'])
  assert c['stop_reason'] is None
  for stream in ['stdout','stderr']:
   safe(c[stream]);raw=data['native/'+c[stream]];rec=c[stream+'_record'];assert len(raw)==rec['bytes'] and sha(raw)==rec['sha256']
  if c['cwd']=='/app':
   assert (c['argv'][:2]==['git','--no-optional-locks'] and c['argv'][2] in ['rev-parse','symbolic-ref','status']) or c['argv'][1:]==['scripts/production_release_guard.py','status'],c['argv']
 pre_commands=j('launcher/PREFLIGHT-COMMANDS.json')
 for c in pre_commands:
  assert c['exit_code']==0 and not c['timed_out']
  for stream in ['stdout','stderr']:
   row=c[stream];safe(row['path']);raw=data['launcher/'+row['path']];assert len(raw)==row['bytes'] and sha(raw)==row['sha256']
 needed={'actual-emergent-yarn-build','original-verify-frontend','original-verify-packages','original-CI-identity-assertions','original-intent-validator','archive-CI-generated-outputs','post-build-B','post-build-clean','no-intent-history-J-A','A-B-intent-only'}
 labels={x['label'] for x in command_rows};assert needed<=labels
 def command_json(label):
  selected=[c for c in command_rows if c['label']==label];assert len(selected)==1
  return json.loads(data['native/'+selected[0]['stdout']])
 package=command_json('original-verify-packages')
 tar_raw=data['native/generated-package-inputs.tar.gz'];regular={};tar_rows=[]
 with tarfile.open(fileobj=io.BytesIO(tar_raw),mode='r:gz') as tar:
  for entry in tar:
   safe(entry.name);assert entry.isdir() or entry.isfile()
   row={'path':entry.name,'mode':entry.mode,'type':'directory' if entry.isdir() else 'regular'}
   if entry.isfile():
    assert entry.size<=64*1024*1024 and entry.name not in regular
    raw=tar.extractfile(entry).read();assert len(raw)==entry.size;regular[entry.name]=raw;row.update(bytes=len(raw),sha256=sha(raw))
   tar_rows.append(row)
 assert len(tar_rows)==402 and len(regular)==396
 for version in ['20.20.2','24.19.0']:
  p=HOSTROOT/('HOST-'+version+'-TAR-RECORDS.json');raw=p.read_bytes()
  assert sha(raw)=='0c737b6f8e8c3e1af84d280acd56df71ec1087a9a523f0bde956e26e27d1c15e'
  assert by_path(tar_rows)==by_path(json.loads(raw)),version
 intent_raw=regular['release/release-intent-v5.json'];assert len(intent_raw)==1795097 and sha(intent_raw)==INTENT_SHA
 intent=json.loads(intent_raw);assert intent['source_git_sha']==A and intent['source_base_git_sha']==J
 identity=regular['backend/release_identity.json'];meta=regular['frontend/build/build-meta.json']
 assert json.loads(identity)==intent['runtime_identity']
 assert isinstance(json.loads(regular['frontend/.release/reproducible-build.json']),dict)  # Raw proof file differs from intent summary; full bytes already match BOTH Host TAR maps.
 backend=[{k:r[k] for k in ['path','bytes','sha256']} for r in intent['backend_runtime_source']['files']]+[{'path':'release_identity.json','bytes':len(identity),'sha256':sha(identity)}]
 frontend=[{k:r[k] for k in ['path','bytes','sha256']} for r in intent['frontend_source']['files'] if not(set(PurePosixPath(r['path']).parts)&{'node_modules','.release'})]
 frontend += [{'path':p.removeprefix('frontend/'),'bytes':len(raw),'sha256':sha(raw)} for p,raw in regular.items() if p.startswith('frontend/build/')]
 by_path(frontend);by_path(backend)
 assert len(frontend)==1900 and len(backend)==1765
 assert package['source_git_sha']==A and package['release_id']==RG
 for name,rows in [('frontend',frontend),('backend',backend)]:
  assert package[name]['file_count']==len(rows) and package[name]['package_tree_sha256']==digest(rows)
 host_report=json.loads((HOSTROOT/'REPORT.json').read_bytes())
 for h in host_report['hosts']:assert package==h['package'],h['host_node']
 assert package['frontend']['build_meta']['sha256']==sha(meta) and package['backend']['identity']['sha256']==sha(identity)
 save(out/'NATIVE-TAR-RECORDS.json',tar_rows);save(out/'NATIVE-FRONTEND-PACKAGE-RECORDS.json',sorted(frontend,key=lambda r:r['path']));save(out/'NATIVE-BACKEND-PACKAGE-RECORDS.json',sorted(backend,key=lambda r:r['path']))
 save(out/'ORIGINAL-COMMANDS.json',command_rows)
 report={'verdict':'QUALIFIED_PURE_DATA_NATIVE_CURRENT_B8CC3_ARCHIVE_COMPARISON_PASS','utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),'archive':str(archive),'archive_bytes':args.bytes,'archive_sha256':args.sha256,'A':A,'J':J,'B':B,'RG':RG,'capture_manifest_hashes_verified':len(capture_rows),'outer_members':len(names),'native_manifest_hashes_verified':len(native_manifest['files']),'both_current_Host_full_tar_maps_equal':True,'tar_members':402,'regular_records':396,'frontend_records':1900,'backend_records':1765,'frontend_package_digest':digest(frontend),'backend_package_digest':digest(backend),'full_package_proof_equal_both_Hosts':True,'raw_reproducibility_file_equal_both_Host_TAR_maps_not_literal_intent_summary':True,'main_observations':len(observed),'commands':len(command_rows),'original_command_exit_counts':{str(x):sum(c['exit']==x for c in command_rows) for x in [0,1]},'controlled_diff_exit1_labels':sorted(allowed_one),'preflight_commands':len(pre_commands),'main_observed_all_inactive_EC_clean':True,'main_observation_not_atomic_lease_or_mutation_exhaustiveness_proof':True,'reader_imported_source_helper_SDK':False,'reader_Code_HTTP_process_provider_actions':0,'authorship_disclosure':'I authored the inherited generic helper earlier. This is mechanical/data custody and actual byte/package/log comparison, not independent semantic approval of my helper.','qualification':'No native HTTP or production publish/guard completion claim follows; SourceCI/BCI/Host contexts remain distinct; original first failures and operational lock metadata side effect must remain disclosed.'}
 save(out/'REPORT.json',report)
 print(json.dumps({'report':str(out/'REPORT.json'),'sha256':sha((out/'REPORT.json').read_bytes()),'verdict':report['verdict'],'tar':len(tar_rows),'package_frontend':len(frontend),'package_backend':len(backend),'commands':len(command_rows),'main_observations':len(observed)},indent=2))
if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--archive',required=True);p.add_argument('--bytes',required=True,type=int);p.add_argument('--sha256',required=True);p.add_argument('--out',required=True)
 main(p.parse_args())
