"""GET-only snapshot of this exact source's original automatic workflows."""
from collections import Counter
from datetime import datetime,timezone
import json
from pathlib import Path
import subprocess

OUT=Path(__file__).parent
REPO=Path(r'C:\Users\amasi\.codex\worktrees\mezan-amasi-followup-ci-evidence-20261227\AMASI-SA')
A='6317feb5c46f9bfd6d1afc054b1c5a6be7ed9629'
M='8454a59ea284b5be14d2029e5420b48f522bea90'
TREE='9806c21e50becab92d31ea1c8271a946a5b1bba4'
stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
SNAP=OUT/'snapshots'/stamp;SNAP.mkdir(parents=True)
def get(name,e):
 result=subprocess.run(['gh','api','--method','GET','repos/AMASI-SA/AMASI-SA/'+e],cwd=REPO,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
 if result.returncode:
  (SNAP/(name+'.GET-ERROR.json')).write_text(json.dumps({'endpoint':e,'exit':result.returncode,'stderr':result.stderr.decode('utf-8',errors='replace'),'original_CI_not_changed':True},indent=2)+'\n',encoding='utf-8')
  raise RuntimeError('GET failed; first response preserved in '+str(SNAP))
 b=result.stdout
 (SNAP/(name+'.json')).write_bytes(b);return json.loads(b)
def save(path,data):path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(data,indent=2)+'\n',encoding='utf-8')
pr=get('PR2596','pulls/2596')
runs=get('all-runs','actions/runs?head_sha='+A+'&per_page=100')
checks=get('checks','commits/'+A+'/check-runs?per_page=100')
prod=get('production','git/ref/heads/hotfix/prod-snap-meta-final')
merge=get('synthetic-commit','git/commits/'+pr['merge_commit_sha'])
assert runs['total_count']==len(runs['workflow_runs']) and checks['total_count']==len(checks['check_runs'])
assert pr['head']['sha']==A and pr['base']['sha']==M and pr['draft'] is True and pr['merged'] is False
assert pr['head']['repo']['full_name']==pr['base']['repo']['full_name']=='AMASI-SA/AMASI-SA' and pr['maintainer_can_modify'] is False
assert merge['tree']['sha']==TREE and [r['sha']for r in merge['parents']]==[M,A]
rows=[{'id':r['id'],'name':r['name'],'path':r['path'],'head':r['head_sha'],'event':r['event'],'attempt':r['run_attempt'],'status':r['status'],'conclusion':r['conclusion']}for r in runs['workflow_runs']]
assert all(r['head']==A and r['attempt']==1 for r in rows)
failures=[{'kind':'workflow',**r}for r in rows if r['conclusion']in {'failure','cancelled','timed_out','action_required','stale'}]
failures.extend({'kind':'check','id':c['id'],'name':c['name'],'head':c['head_sha'],'status':c['status'],'conclusion':c['conclusion'],'details_url':c['details_url']}for c in checks['check_runs']if c['conclusion']in {'failure','cancelled','timed_out','action_required','stale'})
required=['Backend preflight','Backend security contracts','Frontend build','Frontend dependency and CSP checks']
req=[{'name':n,'results':[{'id':c['id'],'head':c['head_sha'],'status':c['status'],'conclusion':c['conclusion']}for c in checks['check_runs']if c['name']==n]}for n in required]
state={'recorded_utc':datetime.now(timezone.utc).isoformat(),'snapshot':stamp,'source_A':A,'tree':TREE,'base':M,
 'synthetic_merge':pr['merge_commit_sha'],'synthetic_tree_matches':True,'same_repo_Draft':True,
 'production':prod['object']['sha'],'production_source_ref_changed_since_base':prod['object']['sha']!=M,
 'runs':rows,'workflow_count':len(rows),'workflow_conclusions':dict(Counter(r['conclusion']or r['status']for r in rows)),
 'check_count':len(checks['check_runs']),'check_conclusions':dict(Counter(c['conclusion']or c['status']for c in checks['check_runs'])),
 'required':req,'failures':failures,'all_original_workflows_terminal':bool(rows)and all(r['status']=='completed'for r in rows),
 'all_required_success':all(len(r['results'])==1 and r['results'][0]['conclusion']=='success'for r in req)}
for f in failures:
 path=OUT/'incidents'/str(f['id'])/'FIRST.json'
 if not path.exists():save(path,{'first_observed':state['recorded_utc'],'snapshot':stamp,'failure':f,'raw_original_metadata_preserved':True,'no_diagnosis_or_rerun':True})
save(SNAP/'STATE.json',state);save(OUT/'CURRENT.json',state)
print(json.dumps({'snapshot':stamp,'production':state['production'],'workflow_count':len(rows),
 'workflows':state['workflow_conclusions'],'checks':state['check_conclusions'],
 'required':[{'name':r['name'],'conclusions':[c['conclusion']for c in r['results']]}for r in req],
 'failures':failures,'all_terminal':state['all_original_workflows_terminal']},indent=2),flush=True)
