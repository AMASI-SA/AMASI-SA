"""Derive current B checkouts, XML, required gates and annotation receipts."""
from concurrent.futures import ThreadPoolExecutor
from collections import Counter
from pathlib import Path
import datetime,json,re,xml.etree.ElementTree as ET
from acquire import SOURCE_A,ROOT,HEAD,TREE,Acquisition,save,file_sha
a=Acquisition();latest=json.loads((ROOT/'LATEST.json').read_text());SNAP=Path(latest['snapshot'])
payload_path=Path(json.loads((ROOT/'LATEST-PAYLOADS.json').read_text())['path']);payload=json.loads(payload_path.read_text())
assert payload['deployment_B']==HEAD
OUT=ROOT/'audits'/datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S%fZ');OUT.mkdir(parents=True,exist_ok=False)
source=json.loads((SNAP/'B-COMMIT.json').read_text());assert source['sha']==HEAD and source['commit']['tree']['sha']==TREE
commits={HEAD:{'sha':HEAD,'tree':TREE,'parents':[p['sha'] for p in source['parents']],'proof':str(SNAP/'B-COMMIT.json')}}
def checkout_lines(raw):
    lines=raw.decode('utf-8',errors='replace').splitlines();rows=[]
    for i,line in enumerate(lines):
        if re.search(r'git log -1 --format=%H',line):
            for j in range(i+1,min(i+5,len(lines))):
                value=re.sub(r'^\d{4}-\d\d-\d\dT\S+\s*','',lines[j]);value=re.sub(r'\x1b\[[0-9;]*[A-Za-z]','',value).strip()
                if re.fullmatch('[0-9a-f]{40}',value):rows.append({'command_line':i+1,'value_line':j+1,'actual_checkout':value});break
    return rows
jobs=[];xmls=[];cohorts=[];quiet=[];environment=[];warnings=[]
for run in payload['runs']:
    for artifact in run.get('artifacts',[]):
        for xml in artifact.get('XML',[]):
            xmls.append({'run':run['run'],'artifact_id':artifact['id'],**xml})
            root=ET.fromstring((ROOT/xml['local_file']).read_bytes())
            groups=Counter();states=Counter()
            for case in root.iter('testcase'):
                classname=case.attrib.get('classname','');state='F' if case.find('failure') is not None else 'E' if case.find('error') is not None else 'SKIP' if case.find('skipped') is not None else 'P'
                groups[(classname,state)]+=1;states[state]+=1
            cohorts.append({'run':run['run'],'artifact_id':artifact['id'],'XML':xml['path'],'groups':[{'classname':key[0],'state':key[1],'instances':count} for key,count in sorted(groups.items())],'counts':dict(states)})
    for job in run.get('jobs',[]):
        row={k:job[k] for k in ['id','name','status','conclusion','head_sha']};row['run']=run['run'];row['workflow']=run['name'];row['original_capture']=job['capture']
        if job['capture'] not in ['CAPTURED','CAPTURED_FROM_ORIGINAL_WHOLE_RUN_ARCHIVE']:
            row['checkout']='NO_EXECUTION_LOG_PROOF_PENDING_OR_SKIPPED';jobs.append(row);continue
        log=ROOT/job['log_file'];assert log.stat().st_size==job['bytes'] and file_sha(log)==job['sha256']
        raw=log.read_bytes();observed=checkout_lines(raw)
        for item in observed:
            actual=item['actual_checkout']
            if actual not in commits:
                obj=a.json('git/commits/'+actual,'git-commit-'+actual)
                assert obj['sha']==actual;commits[actual]={'sha':actual,'tree':obj['tree']['sha'],'parents':[p['sha'] for p in obj['parents']],'proof':a.registry['git/commits/'+actual]['path']}
            item.update(tree=commits[actual]['tree'],parents=commits[actual]['parents'])
            item['qualification']='LITERAL_B_EXACT_TREE' if actual==HEAD and item['tree']==TREE else 'PR_MERGE_OR_OTHER_TREE_EQUIVALENT_NOT_LITERAL_B' if item['tree']==TREE else 'OTHER_TREE_REQUIRES_REVIEW'
        has_checkout_step=any('checkout' in step['name'].lower() for step in job['steps'])
        row.update(log_file=job['log_file'],log_sha256=job['sha256'],observations=observed,checkout=';'.join(sorted({o['qualification'] for o in observed})) if observed else 'UNPROVEN_CHECKOUT_REQUIRES_REVIEW' if has_checkout_step else 'NO_REPOSITORY_CHECKOUT_STEP_NOT_SOURCE_EXECUTION_PROOF')
        if 'original_archive_provenance' in job:row['original_archive_provenance']=job['original_archive_provenance']
        lines=raw.decode('utf-8',errors='replace').splitlines()
        for i,line in enumerate(lines):
            if re.search(r'\b\d+ passed\b|\b\d+ skipped\b|\b\d+ deselected\b|Ran \d+ tests?\b',line):quiet.append({'job':job['id'],'run':run['run'],'line':i+1,'text':line})
            if re.search(r'Ubuntu|Python version|Python 3\.|CPython|MongoDB.*[0-9]|Current runner version',line):
                if len(line)<700:environment.append({'job':job['id'],'run':run['run'],'line':i+1,'text':line})
            if re.search(r'##\[warning\]|::warning|deprecated',line,re.I) and len(line)<2500:warnings.append({'job':job['id'],'run':run['run'],'line':i+1,'text':line})
        jobs.append(row)
checks=[];page=1
while (SNAP/('CHECKS-PAGE-'+str(page)+'.json')).exists():checks.extend(json.loads((SNAP/('CHECKS-PAGE-'+str(page)+'.json')).read_text())['check_runs']);page+=1
required=json.loads((SNAP/'REQUIRED-STATUS.json').read_text());required_rows=[]
for context in required['checks']:
    selected=[c for c in checks if c['name']==context['context'] and (context['app_id'] is None or c['app']['id']==context['app_id'])]
    required_rows.append({'context':context['context'],'app_id':context['app_id'],'visible_checks':[{'id':c['id'],'status':c['status'],'conclusion':c['conclusion'],'url':c['html_url'],'head_sha':c['head_sha']} for c in selected],'all_visible_required_success':bool(selected) and all(c['status']=='completed' and c['conclusion']=='success' and c['head_sha']==HEAD for c in selected)})
def annotations(check):
    row={'id':check['id'],'name':check['name'],'status':check['status'],'conclusion':check['conclusion'],'head_sha':check['head_sha'],'items':[]}
    if check['status']!='completed':row['capture']='PENDING_CHECK_TERMINAL';return row
    page=1
    while True:
        data=a.json('check-runs/'+str(check['id'])+'/annotations?per_page=100&page='+str(page),'annotations-'+str(check['id'])+'-page'+str(page));assert isinstance(data,list)
        row['items'].extend(data)
        if len(data)<100:break
        page+=1
    row['capture']='ORIGINAL_COMPLETED_CHECK_ANNOTATIONS';return row
with ThreadPoolExecutor(max_workers=3) as pool:ann=list(pool.map(annotations,checks))
report={'deployment_B':HEAD,'source_A6':SOURCE_A,'tree':TREE,'snapshot':str(SNAP),'payloads':str(payload_path),'actual_commit_objects':commits,'jobs':jobs,'actual_checkout_counts':dict(Counter(j['checkout'] for j in jobs)),'XML':xmls,'XML_case_instances':sum(x['cases'] for x in xmls),'XML_failures':sum(x['failures'] for x in xmls),'XML_errors':sum(x['errors'] for x in xmls),'XML_skips':sum(x['skips'] for x in xmls),'XML_are_instances_not_unique_tests':True,'required_contexts':required_rows,'all_required4_success':len(required_rows)==4 and all(r['all_visible_required_success'] for r in required_rows),'annotations':ann,'annotation_count':sum(len(r['items']) for r in ann),'all_workflows_terminal':latest['all_terminal'],'CI_gates':'PENDING' if not latest['all_terminal'] else 'REQUIRES_FINAL_STATUS_REVIEW','no_runtime_or_CI_mutation':True,'retained_acquisition_failures':payload.get('retained_original_acquisition_failures',[]),'unresolved_payload_errors':payload['errors'],'unproven_checkout_jobs':[j['id'] for j in jobs if 'REQUIRES_REVIEW' in j['checkout']]}
save(OUT/'REPORT.json',report);save(OUT/'COHORTS.json',cohorts);save(OUT/'QUIET-SUMMARIES.json',quiet);save(OUT/'ENVIRONMENT-LINES.json',environment);save(OUT/'WARNING-LINES.json',warnings)
save(OUT/'GET-REGISTRY-FROZEN.json',a.registry)
save(ROOT/'LATEST-AUDIT.json',{'path':str(OUT/'REPORT.json'),'deployment_B':HEAD,'source_A6':SOURCE_A})
print(json.dumps({'report':str(OUT/'REPORT.json'),'checkout_counts':report['actual_checkout_counts'],'actual_commits':commits,'XML_instances':report['XML_case_instances'],'XML_failures':report['XML_failures'],'XML_errors':report['XML_errors'],'XML_skips':report['XML_skips'],'required4_success':report['all_required4_success'],'annotations':report['annotation_count'],'unresolved_payload_errors':report['unresolved_payload_errors'],'unproven_checkout_jobs':report['unproven_checkout_jobs']},indent=2))
