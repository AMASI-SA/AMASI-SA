"""Collect original attempt1 completed workflow payloads; never run tests/CI."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import datetime,json,threading,xml.etree.ElementTree as ET
from acquire import SOURCE_A,ROOT,HEAD,TREE,Acquisition,save,file_sha,zip_map
a=Acquisition();latest=json.loads((ROOT/'LATEST.json').read_text());SNAP=Path(latest['snapshot'])
runs=json.loads((SNAP/'RUNS-PAGE-1.json').read_text())['workflow_runs']
runs.sort(key=lambda row:(row['name']!='Mezan Release Readiness',row['id']))
jobs=json.loads((SNAP/'ALL-JOBS.json').read_text())
OUT=ROOT/'payload-captures'/datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S%fZ');OUT.mkdir(parents=True,exist_ok=False)
lock=threading.Lock();results=[]
previous_path=Path(json.loads((ROOT/'LATEST-PAYLOADS.json').read_text())['path']) if (ROOT/'LATEST-PAYLOADS.json').exists() else None
previous_payload=json.loads(previous_path.read_text()) if previous_path else {'runs':[]}
previous_rows={row['run']:row for row in previous_payload['runs']}
def xml_counts(members):
    result=[]
    for row in members:
        if not row['path'].endswith('.xml'):continue
        raw=(ROOT/row['local_file']).read_bytes()
        assert b'<!DOCTYPE' not in raw and b'<!ENTITY' not in raw
        root=ET.fromstring(raw);cases=list(root.iter('testcase'))
        result.append({'path':row['path'],'local_file':row['local_file'],'sha256':row['sha256'],'root':root.tag,'cases':len(cases),'failures':sum(c.find('failure') is not None for c in cases),'errors':sum(c.find('error') is not None for c in cases),'skips':sum(c.find('skipped') is not None for c in cases)})
    return result
def capture(run):
    ident=run['id'];assert run['head_sha']==HEAD and run['run_attempt']==1
    old=previous_rows.get(ident)
    if old and old['status']=='completed' and run['status']=='completed' and old['conclusion']==run['conclusion'] and not old.get('errors') and len(old.get('jobs',[]))==len(jobs[str(ident)]):
        reused=dict(old);reused['payload_reused_without_GET']={'path':str(previous_path),'sha256':file_sha(previous_path)}
        return reused
    row={'run':ident,'name':run['name'],'event':run['event'],'deployment_B':HEAD,'source_A6':SOURCE_A,'attempt':1,'status':run['status'],'conclusion':run['conclusion'],'jobs':[],'artifacts':[],'errors':[]}
    if run['status']!='completed':
        row['capture']='PENDING_ORIGINAL_RUN_TERMINAL';return row
    if run['conclusion']=='skipped':
        for job in jobs[str(ident)]:
            row['jobs'].append({**{key:job[key] for key in ['id','name','status','conclusion','head_sha','steps','html_url']},'capture':'NOT_EXECUTED_OR_NOT_TERMINAL'})
        row['capture']='ORIGINAL_WORKFLOW_SKIPPED_NO_EXECUTION_PROOF';return row
    meta=a.json('actions/runs/'+str(ident)+'/attempts/1','run-'+str(ident)+'-attempt1')
    assert meta['head_sha']==HEAD and meta['run_attempt']==1
    row['original_attempt_metadata']=a.registry['actions/runs/'+str(ident)+'/attempts/1']['path']
    try:
        archive=a.get('actions/runs/'+str(ident)+'/attempts/1/logs','run-'+str(ident)+'-attempt1-logs',binary=True,missing_allowed=True)
        row['whole_run_logs']={'status':'CAPTURED' if archive else 'ORIGINAL_MISSING_REFUSAL_RETAINED','path':str(archive.relative_to(ROOT)) if archive else None,'sha256':file_sha(archive) if archive else None,'bytes':archive.stat().st_size if archive else None,'members':zip_map(archive,ROOT/'payloads'/('run-'+str(ident))) if archive else []}
    except Exception as exc:row['errors'].append({'scope':'whole_run_logs','error':str(exc)})
    for job in jobs[str(ident)]:
        item={key:job[key] for key in ['id','name','status','conclusion','head_sha','steps','html_url']}
        if job['status']!='completed' or job['conclusion']=='skipped':
            item['capture']='NOT_EXECUTED_OR_NOT_TERMINAL';row['jobs'].append(item);continue
        try:
            log=a.get('actions/jobs/'+str(job['id'])+'/logs','job-'+str(job['id']),binary=True,missing_allowed=True)
            item.update(capture='CAPTURED' if log else 'ORIGINAL_MISSING_REFUSAL_RETAINED',log_file=str(log.relative_to(ROOT)) if log else None,bytes=log.stat().st_size if log else None,sha256=file_sha(log) if log else None)
        except Exception as exc:item['capture']='ORIGINAL_ACQUISITION_ERROR_RETAINED';row['errors'].append({'scope':'job'+str(job['id']),'error':str(exc)})
        row['jobs'].append(item)
    response=a.json('actions/runs/'+str(ident)+'/artifacts?per_page=100&page=1','artifacts-'+str(ident)+'-page1')
    artifacts=response['artifacts'];page=2
    while len(artifacts)<response['total_count']:
        extra=a.json('actions/runs/'+str(ident)+'/artifacts?per_page=100&page='+str(page),'artifacts-'+str(ident)+'-page'+str(page))['artifacts'];assert extra
        artifacts.extend(extra);page+=1
    for artifact in artifacts:
        item={'id':artifact['id'],'name':artifact['name'],'API':artifact,'deployment_B':HEAD,'source_A6':SOURCE_A,'run':ident}
        if artifact['expired']:item['capture']='ORIGINAL_EXPIRED';row['artifacts'].append(item);continue
        assert artifact.get('workflow_run',{}).get('head_sha')==HEAD
        try:
            archive=a.get('actions/artifacts/'+str(artifact['id'])+'/zip','artifact-'+str(artifact['id']),binary=True,missing_allowed=True)
            if archive is None:item['capture']='ORIGINAL_MISSING_REFUSAL_RETAINED';row['artifacts'].append(item);continue
            digest=file_sha(archive)
            assert artifact['size_in_bytes']==archive.stat().st_size and artifact['digest']=='sha256:'+digest
            members=zip_map(archive,ROOT/'payloads'/('artifact-'+str(artifact['id'])))
            item.update(capture='CAPTURED',archive=str(archive.relative_to(ROOT)),bytes=archive.stat().st_size,sha256=digest,provider_digest_size_exact=True,members=members,XML=xml_counts(members))
        except Exception as exc:item['capture']='ORIGINAL_ACQUISITION_OR_ARCHIVE_ERROR_RETAINED';row['errors'].append({'scope':'artifact'+str(artifact['id']),'error':str(exc)})
        row['artifacts'].append(item)
    row['capture']='ORIGINAL_TERMINAL_PAYLOADS_CAPTURED_WITH_EXPLICIT_QUALIFICATIONS'
    return row
def one(run):
    try:row=capture(run)
    except Exception as exc:row={'run':run['id'],'name':run['name'],'status':run['status'],'conclusion':run['conclusion'],'capture':'ORIGINAL_CAPTURE_ERROR_RETAINED','errors':[str(exc)]}
    with lock:
        results.append(row);save(OUT/'PROGRESS.json',{'deployment_B':HEAD,'source_A6':SOURCE_A,'runs':results,'original_snapshot':str(SNAP),'no_tests_or_CI_mutations':True})
    return row
with ThreadPoolExecutor(max_workers=3) as pool:list(pool.map(one,runs))
results.sort(key=lambda row:row['run'])
report={'deployment_B':HEAD,'source_A6':SOURCE_A,'tree':TREE,'snapshot':str(SNAP),'runs':results,'all_terminal':latest['all_terminal'],'all_payloads_original_attempt1':True,'no_rerun_or_test_execution':True,'original_successful_GETs_deduplicated':True,'errors':[{'run':r['run'],'errors':r.get('errors',[])} for r in results if r.get('errors')],'current_B_successful_GETs_reused_from_own_registry':True}
save(OUT/'PAYLOADS.json',report);save(ROOT/'LATEST-PAYLOADS.json',{'path':str(OUT/'PAYLOADS.json'),'deployment_B':HEAD,'source_A6':SOURCE_A})
print(json.dumps({'path':str(OUT/'PAYLOADS.json'),'runs':len(results),'pending':sum(r['status']!='completed' for r in results),'errors':report['errors'],'artifacts':sum(len(r.get('artifacts',[])) for r in results)},indent=2))
