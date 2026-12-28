import hashlib,io,json,re,tarfile,zipfile
from pathlib import Path
P=Path(r'D:\CodexTaskEvidence\AMASI\M_POSTMERGE_2625_20261228\r11_port_after_guard\actual-9849058')
O=Path(r'D:\CodexTaskEvidence\AMASI\M984905_CI_REVIEW_20261228\shared_memory')
def sh(b):return hashlib.sha256(b).hexdigest()
def j(n):return json.loads((P/n).read_bytes())
def local(n):
 p=Path(n);return p if p.is_absolute() else P/str(n).replace('\\','/')
registry=j('GET-REGISTRY.json');assert registry and all(r['exit']==0 for r in registry.values())
for r in registry.values():
 b=local(r['path']).read_bytes();assert len(b)==r['bytes'] and sh(b)==r['sha256']
calls=j('snapshots/20261228T194533872414Z/CALLS.json');assert len(calls)==8 and all(c['exit']==0 for c in calls)
recs={}
for row in (P/'STRUCTURE-01/tree-A.stdout').read_bytes().split(b'\0'):
 if row:
  h,p=row.split(b'\t',1);mode,kind,oid=h.decode().split();recs[p.decode()]=(mode,kind,oid)
pay=j('payload-captures/20261228T194615883224Z/PAYLOADS.json')
jobs={x['id']:x for r in pay['runs'] for x in r['jobs']}
host=j('HOST-01/REPORT.json');derived=[]
for h in host['hosts']:
 artifact=next(a for r in pay['runs'] for a in r['artifacts'] if a['id']==h['generated_artifact'])
 with zipfile.ZipFile(local(artifact['archive'])) as z:
  with tarfile.open(fileobj=io.BytesIO(z.read('mezan-generated-release-v5.tar.gz')),mode='r:gz') as t:
   names=t.getnames();f={m.name:t.extractfile(m).read() for m in t if m.isfile()}
 i=json.loads(f['release/release-intent-v5.json']);rid=json.loads(f['backend/release_identity.json']);meta=json.loads(f['frontend/build/build-meta.json']);proof=json.loads(f['frontend/.release/reproducible-build.json'])
 assert rid==i['runtime_identity'] and rid['source_git_sha']==i['source_git_sha'] and rid['source_base_git_sha']==i['source_base_git_sha']
 assert rid['frontend_build']==i['frontend_build'] and rid['frontend_reproducibility']==i['frontend_reproducibility']
 assert meta['git_sha']==proof['git_sha']==i['source_git_sha']
 assert meta['artifact_tree_sha256']==i['frontend_build']['artifact_tree_sha256']
 for key,content in [('build_meta',f['frontend/build/build-meta.json'])]:
  assert i['frontend_build'][key]['bytes']==len(content) and i['frontend_build'][key]['sha256']==sh(content)
 assert i['frontend_reproducibility']['proof_file']['bytes']==len(f['frontend/.release/reproducible-build.json']) and i['frontend_reproducibility']['proof_file']['sha256']==sh(f['frontend/.release/reproducible-build.json'])
 for row in meta['files']:
  b=f['frontend/build/'+row['path']];assert len(b)==row['bytes'] and sh(b)==row['sha256']
 for prefix,source in [('frontend/',i['frontend_source']),('backend/',i['backend_runtime_source']),('',i['release_control_source'])]:
  assert len(source['files'])==source['file_count']
  for r in source['files']:assert recs[prefix+r['path']]==(r['mode'],'blob',r['git_blob'])
 assert len(proof['passes'])==2
 for n,r in enumerate(proof['passes'],1):
  assert r['ordinal']==n and r['build_meta']['bytes']==len(f['frontend/build/build-meta.json']) and r['build_meta']['sha256']==sh(f['frontend/build/build-meta.json']) and r['artifact_tree_sha256']==meta['artifact_tree_sha256']
 log=local(jobs[h['job_id']]['log_file']).read_text(encoding='utf-8');lines=log.splitlines()
 anchor={}
 for label,needle in [('loader','intent = load_release_intent()'),('full_git','verify_release_intent_git(intent)'),('Gitless','mv "$REHEARSAL_REPO/.git"'),('verify_packages','scripts/emergent_deployment_adapter.py verify-packages'),('HTTP_assertion','assert media_type == "application/json"')]:
  found=[n+1 for n,x in enumerate(lines) if needle in x];assert found;anchor[label]=found
 assert any(s['number']==14 and s['conclusion']=='success' for s in h['steps'])
 derived.append({'host_node':h['host_node'],'job_id':h['job_id'],'anchors':anchor,'runtime_identity_full_exact_intent':True,'full_source_vectors_Git_mode_blob_bound':True,'all392_build_metadata_file_bytes_hashes':True,'public_files':len(meta['public_files']),'two_pass_proof_original_metadata_bytes_hashes':True,'source_body_rehash_claim':False})
out={'scope':'Supplemental original current-M metadata and package control data checks only','registry_entries':len(registry),'all_registry_original_exits_zero_and_saved_payload_hashes_exact':True,'terminal_snapshot_calls':len(calls),'all_terminal_snapshot_calls_zero':True,'hosts':derived,'no_source_or_SDK_import_or_execution':True}
(O/'SUPPLEMENTAL-CONTROLS.json').write_text(json.dumps(out,indent=2)+'\n',encoding='utf-8',newline='\n')
print(json.dumps({'supplemental_current_M_controls':'PASS','registry_entries':len(registry),'hosts':len(derived)}))
