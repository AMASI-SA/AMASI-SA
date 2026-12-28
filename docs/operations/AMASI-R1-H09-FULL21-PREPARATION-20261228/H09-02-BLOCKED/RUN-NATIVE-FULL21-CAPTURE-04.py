"""Outer capture only: no service startup/stop, no driver imports or clients.
Review exact bytes before use. Native child must receive an approved OS receipt.
"""
import argparse,hashlib,json,os,subprocess,sys,time
from datetime import datetime,timezone
from pathlib import Path

def sha(b):return hashlib.sha256(b).hexdigest()
def main():
 p=argparse.ArgumentParser();p.add_argument('--plan',required=True);p.add_argument('--expected-plan-sha256',required=True);p.add_argument('--harness',required=True);p.add_argument('--expected-harness-sha256',required=True);p.add_argument('--fixture',required=True);p.add_argument('--expected-fixture-sha256',required=True);p.add_argument('--service-receipt',required=True);p.add_argument('--expected-service-receipt-sha256',required=True);p.add_argument('--mode',choices=['replica','standalone'],required=True);p.add_argument('--output',required=True);a=p.parse_args()
 if sys.flags.optimize:raise RuntimeError('Ordinary Python required')
 planraw=Path(a.plan).read_bytes();assert sha(planraw)==a.expected_plan_sha256;plan=json.loads(planraw);source=Path(plan['source']['worktree']);out=Path(a.output).resolve();root=Path(plan['evidence_root']).resolve();assert out.is_relative_to(root) and not out.exists();out.mkdir(parents=True)
 assert sha(Path(a.harness).read_bytes())==a.expected_harness_sha256 and sha(Path(a.fixture).read_bytes())==a.expected_fixture_sha256 and sha(Path(a.service_receipt).read_bytes())==a.expected_service_receipt_sha256
 env=dict(os.environ,GIT_NO_LAZY_FETCH='1',GIT_OPTIONAL_LOCKS='0')
 def git(*args):
  r=subprocess.run(['git','--no-optional-locks','-C',str(source),*args],capture_output=True,env=env);assert r.returncode==0;return r.stdout
 assert git('rev-parse','HEAD').decode().strip()==plan['source']['head'] and git('status','--porcelain')==b''
 argv=[sys.executable,'-B',str(Path(a.harness).resolve()),'--plan',str(Path(a.plan).resolve()),'--expected-plan-sha256',a.expected_plan_sha256,'--expected-self-sha256',a.expected_harness_sha256,'--fixture',str(Path(a.fixture).resolve()),'--expected-fixture-sha256',a.expected_fixture_sha256,'--service-receipt',str(Path(a.service_receipt).resolve()),'--expected-service-receipt-sha256',a.expected_service_receipt_sha256,'--mode',a.mode,'--output',str(out/'native')]
 start={'state':'BEFORE_CHILD','source':plan['source']['head'],'tree':git('rev-parse','HEAD^{tree}').decode().strip(),'source_clean_before':True,'argv':argv,'harness_sha256':a.expected_harness_sha256,'fixture_sha256':a.expected_fixture_sha256,'mode':a.mode,'started_utc':datetime.now(timezone.utc).isoformat(),'scope':'Requested case IDs from the frozen current plan; actual executed/not-run IDs are separate metadata, never inferred PASS; no combined full21/release acceptance','requested_mode_ids':plan['case_selection'][a.mode],'planned_full_mode_counts':{'replica':20,'standalone':1},'source_calls_if_full21_completed':22}
 (out/'OUTER-START.json').write_text(json.dumps(start,indent=2)+'\n');tmp=out/'tmp';tmp.mkdir();childenv=dict(os.environ,PYTHONDONTWRITEBYTECODE='1',PYTEST_DISABLE_PLUGIN_AUTOLOAD='1',TMP=str(tmp),TEMP=str(tmp),TMPDIR=str(tmp));beg=time.monotonic();failure=None;result=None
 try:
  with (out/'stdout.txt').open('wb') as stdout,(out/'stderr.txt').open('wb') as stderr:result=subprocess.run(argv,cwd=out,env=childenv,stdout=stdout,stderr=stderr)
 except BaseException as error:failure={'type':type(error).__name__,'message':str(error)}
 status={'exit':None if result is None else result.returncode,'failure':failure,'elapsed_seconds':time.monotonic()-beg,'source_clean_after':git('status','--porcelain')==b'','source_head_after':git('rev-parse','HEAD').decode().strip(),'streams':{}}
 for name in ['stdout.txt','stderr.txt']:
  raw=(out/name).read_bytes();status['streams'][name]={'bytes':len(raw),'sha256':sha(raw)}
 # Read-only metadata extraction after the unchanged single native child call.
 status['actual_case_metadata']=None
 native_result=out/'native'/'RESULT.json'
 if native_result.exists():
  try:
   current=json.loads(native_result.read_bytes())
   if not isinstance(current.get('cases'),list):raise ValueError('Native cases field invalid')
   actual=[row['id'] for row in current['cases']]
   if len(actual)!=len(set(actual)):raise ValueError('Duplicate executed case IDs')
   status['actual_case_metadata']={'state':current['state'],'requested_mode_ids':current['requested_mode_ids'],'executed_case_ids':actual,'not_run_requested_ids':[x for x in start['requested_mode_ids'] if x not in actual],'source_call_attempts_actual':current['source_call_attempts_actual'],'full21_or_current_release_accepted':False,'native_RESULT_sha256':sha(native_result.read_bytes())}
  except Exception as error:status['actual_case_metadata_error']={'type':type(error).__name__}
 (out/'OUTER-RESULT.json').write_text(json.dumps(status,indent=2)+'\n');print(json.dumps({'exit':status['exit'],'failure_type':None if failure is None else failure['type'],'source_clean_after':status['source_clean_after'],'source_head_after':status['source_head_after'],'scope':'Current requested native cases only; actual result metadata separate; all raw private D; no combined full21/release acceptance'}))
 if failure or not status['source_clean_after'] or status['source_head_after']!=plan['source']['head']:return 2
 return result.returncode
if __name__=='__main__':raise SystemExit(main())
