"""Archive original attempt1 jobs/logs/ZIPs; never display raw console escape bytes."""
from datetime import datetime,timezone
import hashlib
import json
from pathlib import Path,PurePosixPath
import re
import subprocess
import sys
import zipfile

CONTROL=Path(__file__).parent
OUT=Path(r'D:\CodexTaskEvidence\AMASI\FOLLOWUP_SOURCE_20261227\r11_review')
REPO=Path(r'C:\Users\amasi\.codex\worktrees\mezan-amasi-followup-ci-evidence-20261227\AMASI-SA')
A='6317feb5c46f9bfd6d1afc054b1c5a6be7ed9629'
state=json.loads((CONTROL/'CURRENT.json').read_bytes());MERGE=state['synthetic_merge']
stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
selected=set(map(int,sys.argv[1:])) if len(sys.argv)>1 else None
def sha(b):return hashlib.sha256(b).hexdigest()
def save(p,d):p.parent.mkdir(parents=True,exist_ok=True);p.write_text(json.dumps(d,indent=2)+'\n',encoding='utf-8')
def get(p,e,binary=False):
 p.parent.mkdir(parents=True,exist_ok=True)
 cmd=['gh','api','--method','GET']
 if binary:cmd.append('--allow-escape-sequences')
 result=subprocess.run([*cmd,'repos/AMASI-SA/AMASI-SA/'+e],cwd=REPO,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
 if result.returncode:
  err=p.parent/(p.name+'.GET-ERROR-'+stamp+'.json')
  save(err,{'endpoint':e,'exit':result.returncode,'stderr':result.stderr.decode('utf-8',errors='replace'),'original_CI_not_changed':True})
  raise RuntimeError('Native GET failed; first response preserved at '+str(err))
 p.write_bytes(result.stdout);return result.stdout if binary else json.loads(result.stdout)
def clean(s):return re.sub(r'^\d{4}-\d\d-\d\dT[^ ]+ ','',re.sub(r'\x1b\[[0-9;]*[a-zA-Z]','',s))
summaries=[]
for run in sorted(state['runs'],key=lambda x:x['id']):
 rid=run['id']
 if selected is not None and rid not in selected:continue
 rd=OUT/'runs'/str(rid);sd=rd/'api'/stamp
 raw=get(sd/'run.json','actions/runs/'+str(rid))
 assert raw['head_sha']==A and raw['run_attempt']==1 and raw['event']=='pull_request'
 jobs=get(sd/'jobs.json','actions/runs/'+str(rid)+'/attempts/1/jobs?per_page=100')['jobs']
 arts=get(sd/'artifacts.json','actions/runs/'+str(rid)+'/artifacts?per_page=100')
 assert arts['total_count']==len(arts['artifacts'])
 summary={'id':rid,'name':raw['name'],'event':raw['event'],'head':A,'attempt':1,'status':raw['status'],'conclusion':raw['conclusion'],'jobs':[],'artifacts':[]}
 assert raw['status']=='completed', 'Wait for original terminal run before archive'
 for j in jobs:
  assert j['head_sha']==A and j['run_attempt']==1
  row={'id':j['id'],'name':j['name'],'status':j['status'],'conclusion':j['conclusion'],'started_at':j['started_at'],'completed_at':j['completed_at'],'steps':[{'name':s['name'],'conclusion':s['conclusion']}for s in j['steps']]}
  if j['status']=='completed' and j['conclusion']!='skipped':
   path=rd/'logs'/(str(j['id'])+'.log')
   if not path.exists():get(path,'actions/jobs/'+str(j['id'])+'/logs',binary=True)
   packet=path.read_bytes();ls=packet.decode('utf-8-sig',errors='replace').splitlines();commits=[]
   for i,line in enumerate(ls):
    if '[command]'in line and 'git log -1 --format=%H'in line:
     for nextline in ls[i+1:i+4]:
      value=clean(nextline)
      if re.fullmatch(r'[0-9a-f]{40}',value):commits.append(value);break
   row.update({'raw_log':path.relative_to(OUT).as_posix(),'raw_log_SHA256':sha(packet),'action_checkout_commits':commits,
    'actual_checkout_source_or_same_tree_merge':bool(commits and commits[0]in {A,MERGE}),
    'stdout_summaries':[{'line':i+1,'text':clean(s)}for i,s in enumerate(ls)if re.search(r'(\d+ passed|\d+ failed|\d+ skipped|Tests: +|Test Suites: +|tests \d+|first_useful_target_met|Artifact ID)',clean(s))]})
  summary['jobs'].append(row)
 for art in arts['artifacts']:
  assert art['workflow_run']['id']==rid and art['workflow_run']['head_sha']==A
  aid=art['id'];ad=rd/'artifacts'/str(aid);ad.mkdir(parents=True,exist_ok=True)
  if not(ad/'api.json').exists():save(ad/'api.json',art)
  zp=ad/'artifact.zip'
  if not zp.exists():get(zp,'actions/artifacts/'+str(aid)+'/zip',binary=True)
  packet=zp.read_bytes();digest=sha(packet)
  assert art.get('digest')is None or art['digest']=='sha256:'+digest
  records=[]
  with zipfile.ZipFile(zp)as z:
   assert z.testzip()is None
   for info in z.infolist():
    p=PurePosixPath(info.filename);assert not p.is_absolute()and'..'not in p.parts and'\\'not in info.filename
    if info.is_dir():continue
    b=z.read(info);path=ad/'members'/info.filename
    if not path.exists():path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(b)
    else:assert path.read_bytes()==b
    records.append({'name':info.filename,'bytes':len(b),'sha256':sha(b)})
  artifact={'id':aid,'name':art['name'],'run':rid,'head':A,'API_digest':art.get('digest'),'ZIP_SHA256':digest,
   'ZIP_bytes':len(packet),'CRC_valid':True,'API_digest_verified':art.get('digest')=='sha256:'+digest,'members':records,
   'candidate_qualification':'Any candidate artifact is a new source input only; no B or publication acceptance is granted.'}
  if not(ad/'ARCHIVE.json').exists():save(ad/'ARCHIVE.json',artifact)
  summary['artifacts'].append(artifact)
 save(sd/'SUMMARY.json',summary);save(rd/'CURRENT.json',summary);summaries.append(summary)
 print(json.dumps({'run':rid,'name':summary['name'],'status':summary['status'],'conclusion':summary['conclusion'],
  'jobs':[(j['id'],j['conclusion'])for j in summary['jobs']],'artifacts':[a['id']for a in summary['artifacts']]}),flush=True)
save(OUT/'ARCHIVE-CURRENT.json',{'recorded_utc':datetime.now(timezone.utc).isoformat(),'source':A,'runs':summaries,'raw_logs_displayed':False,'CI_mutations':False})
