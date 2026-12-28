"""Capture only original current provider CI metadata; no mutations/reruns."""
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import datetime,hashlib,json,subprocess,sys,threading
ROOT=Path(__file__).resolve().parent
REPO='AMASI-SA/AMASI-SA';HEAD='a9c275e24193614cf4c6c34c9aef347f4d32a3c9';TREE='b66bf67cec8e754d755ae6ff621172df418425e9';SOURCE_A='6323a799bcc342a6b681d1fd81355c8bbcc97e38'
GH=r'C:\Program Files\GitHub CLI\gh.exe'
now=datetime.datetime.now(datetime.timezone.utc);OUT=ROOT/'snapshots'/now.strftime('%Y%m%dT%H%M%S%fZ');OUT.mkdir(parents=True,exist_ok=False)
PREVIOUS=json.loads((ROOT/'LATEST.json').read_text());PREV=Path(PREVIOUS['snapshot'])
PREV_RUNS=json.loads((PREV/'RUNS-PAGE-1.json').read_text())['workflow_runs']
PREV_BY_ID={row['id']:row for row in PREV_RUNS}
PREV_JOBS=json.loads((PREV/'ALL-JOBS.json').read_text())
REUSED=[]
calls=[];lock=threading.Lock()
def sha(b):return hashlib.sha256(b).hexdigest()
def save(p,o):p.write_text(json.dumps(o,indent=2,sort_keys=True)+'\n',encoding='utf-8')
def api(label,path,check=True):
    argv=[GH,'api','--allow-escape-sequences','repos/'+REPO+'/'+path]
    p=subprocess.run(argv,capture_output=True,timeout=90)
    (OUT/(label+'.json')).write_bytes(p.stdout);(OUT/(label+'.stderr')).write_bytes(p.stderr)
    with lock:
        calls.append({'label':label,'argv':argv,'exit':p.returncode,'stdout_sha256':sha(p.stdout),'stderr_sha256':sha(p.stderr)})
        save(OUT/'CALLS.json',calls)
    if check:assert p.returncode==0,(label,'original refusal retained')
    return json.loads(p.stdout) if p.returncode==0 else {'_capture_exit':p.returncode,'_error_retained':label}
initial=[('PR','pulls/2618'),('RUNS-PAGE-1','actions/runs?head_sha='+HEAD+'&per_page=100&page=1'),('CHECKS-PAGE-1','commits/'+HEAD+'/check-runs?per_page=100&page=1'),('COMBINED-STATUS','commits/'+HEAD+'/status'),('REQUIRED-STATUS','branches/hotfix%2Fprod-snap-meta-final/protection/required_status_checks')]
def capture(item):return item[0],api(item[0],item[1],check=item[0]!='REQUIRED-STATUS')
with ThreadPoolExecutor(max_workers=4) as pool:objects=dict(pool.map(capture,initial))
objects['B-COMMIT']=json.loads((PREV/'B-COMMIT.json').read_text())
(OUT/'B-COMMIT.json').write_bytes((PREV/'B-COMMIT.json').read_bytes())
REUSED.append({'label':'B-COMMIT','original':str(PREV/'B-COMMIT.json'),'sha256':sha((PREV/'B-COMMIT.json').read_bytes()),'reason':'Immutable exact source commit metadata; no duplicate GET'})
assert objects['PR']['head']['sha']==HEAD and objects['B-COMMIT']['sha']==HEAD and objects['B-COMMIT']['commit']['tree']['sha']==TREE
runs=objects['RUNS-PAGE-1']['workflow_runs'];checks=objects['CHECKS-PAGE-1']['check_runs']
for kind,first,key,target in [('RUNS',objects['RUNS-PAGE-1'],'workflow_runs',runs),('CHECKS',objects['CHECKS-PAGE-1'],'check_runs',checks)]:
    total=first['total_count'];page=2
    while len(target)<total:
        path=('actions/runs?head_sha='+HEAD if kind=='RUNS' else 'commits/'+HEAD+'/check-runs')+'&per_page=100&page='+str(page)
        response=api(kind+'-PAGE-'+str(page),path);new=response[key];assert new
        target.extend(new);page+=1
assert all(row['head_sha']==HEAD for row in runs)
def job_fetch(run):
    ident=run['id']
    previous=PREV_BY_ID.get(ident)
    if previous and previous['status']=='completed' and run['status']=='completed' and previous['run_attempt']==run['run_attempt']:
        oldjobs=PREV_JOBS[str(ident)]
        assert all(job['status']=='completed' and job['head_sha']==HEAD for job in oldjobs)
        with lock:
            for path in PREV.glob('JOBS-'+str(ident)+'-PAGE-*.*'):
                if path.suffix not in ['.json','.stderr']:continue
                (OUT/path.name).write_bytes(path.read_bytes())
                REUSED.append({'label':path.name,'original':str(path),'sha256':sha(path.read_bytes()),'reason':'Same attempt terminal job metadata; original raw response reused without GET'})
        return str(ident),oldjobs
    response=api('JOBS-'+str(ident)+'-PAGE-1','actions/runs/'+str(ident)+'/jobs?filter=all&per_page=100&page=1')
    jobs=response['jobs'];page=2
    while len(jobs)<response['total_count']:
        new=api('JOBS-'+str(ident)+'-PAGE-'+str(page),'actions/runs/'+str(ident)+'/jobs?filter=all&per_page=100&page='+str(page))['jobs'];assert new
        jobs.extend(new);page+=1
    return str(ident),jobs
with ThreadPoolExecutor(max_workers=4) as pool:jobs=dict(pool.map(job_fetch,runs))
failures=[]
for row in runs:
    if row['status']=='completed' and row['conclusion'] not in ['success','skipped']:
        failures.append({'run':row['id'],'name':row['name'],'attempt':row['run_attempt'],'status':row['status'],'conclusion':row['conclusion'],'url':row['html_url'],'head_sha':row['head_sha']})
summary={'captured_utc':now.isoformat(),'deployment_B':HEAD,'source_A6':SOURCE_A,'tree':TREE,'PR':2618,'PR_draft':objects['PR']['draft'],'workflows':[{'id':r['id'],'name':r['name'],'path':r['path'],'event':r['event'],'attempt':r['run_attempt'],'status':r['status'],'conclusion':r['conclusion'],'url':r['html_url']} for r in runs],'workflow_count':len(runs),'all_terminal':all(r['status']=='completed' for r in runs),'jobs_count':sum(len(v) for v in jobs.values()),'checks_count':len(checks),'first_failures':failures,'required_status_endpoint':objects['REQUIRED-STATUS'],'snapshot':str(OUT),'Actions_mutations_or_retries':False,'source_or_production_action':False,'source_A6_proof':'Separate closed SourceCI/local/input evidence is input only, never B CI execution proof.'}
save(OUT/'SUMMARY.json',summary);save(ROOT/'LATEST.json',summary)
save(OUT/'ALL-JOBS.json',jobs);save(OUT/'REUSED-IMMUTABLE-RESPONSES.json',REUSED)
print(json.dumps({'snapshot':str(OUT),'workflow_count':len(runs),'all_terminal':summary['all_terminal'],'jobs':summary['jobs_count'],'checks':len(checks),'first_failures':failures,'states':summary['workflows']},indent=2))
