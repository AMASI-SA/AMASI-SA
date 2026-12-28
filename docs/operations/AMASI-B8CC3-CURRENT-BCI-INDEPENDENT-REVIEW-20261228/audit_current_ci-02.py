import pathlib,json,hashlib,zipfile,io,re,collections,xml.etree.ElementTree as ET,ast
P=pathlib.Path(r'D:\CodexTaskEvidence\AMASI\B8CC3_RELEASE_BCI_20261228\r11_port_after_guard');R=pathlib.Path(__file__).parent
S='8cc3bf068ae6eda9285c3d2f63b57e0ee6f00a2e';A3='a23f7b54e111e43ca751a4fa88ba265ffd0f381a';B='ec1c0e62de825a292f2e156717ec5b3f61449630';T='f31f76f298388b3621c024db54c2e9d553dbc41f';M='97d418cd0dc2e3e472fce457cfb9b79e37f7876c'
SN='snapshots/20261228T172719028750Z/';AP='audits/20261228T172924298874Z/'
def sh(b):return hashlib.sha256(b).hexdigest()
def save(n,o):(R/n).write_text(json.dumps(o,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
raw=(P/'B8CC3-CI-01.zip').read_bytes();assert len(raw)==39548470 and sh(raw)=='3506afcbb4c6ea4dbf99f3571c6211f3764646b69c3d3a73bb29f22243808c7a'
assert sh((P/'FINAL-REPORT.json').read_bytes())=='67c7cc29019d6ba59737653d2b9d4be009bc2908ad7a601e92009068f81d2e8b'
mf=(P/'FINAL-MANIFEST.json').read_bytes();assert sh(mf)=='f409635e112cc4100ced791fd4bd55e6c41ed45f827a84803f9156c22cd12f3f';manifest=json.loads(mf)
Z=zipfile.ZipFile(io.BytesIO(raw));assert len(Z.infolist())==1186 and len(manifest['payload_rows'])==manifest['rows']==1185
assert len(set(Z.namelist()))==1186
manifest_name=next(n for n in Z.namelist() if n.endswith('MANIFEST.json') and Z.read(n)==mf)
assert set(Z.namelist())-{manifest_name}=={x['path'] for x in manifest['payload_rows']}
for row in manifest['payload_rows']:
    b=Z.read(row['path']);assert len(b)==row['bytes'] and sh(b)==row['sha256'],row['path']
def norm(n):
    s=str(n).replace('\\','/');prefix=str(P).replace('\\','/')+'/'
    return s[len(prefix):] if s.startswith(prefix) else s
def read(n):return Z.read(norm(n))
def js(n):return json.loads(read(n))
snapruns=js(SN+'RUNS-PAGE-1.json')['workflow_runs'];assert len(snapruns)==19 and len({x['id'] for x in snapruns})==19
assert all(x['head_sha']==S and x['status']=='completed' and x['conclusion'] in {'success','skipped'} and x['run_attempt']==1 and x['event']=='pull_request' for x in snapruns)
runids={x['id'] for x in snapruns};checks=js(SN+'CHECKS-PAGE-1.json')['check_runs'];assert len(checks)==44 and all(x['head_sha']==S and x['status']=='completed' for x in checks)
assert collections.Counter(x['conclusion'] for x in checks)=={'success':38,'skipped':6}
alljobs=js(SN+'ALL-JOBS.json');jobs=[j for v in alljobs.values() for j in (v['jobs'] if isinstance(v,dict) else v)]
assert len(jobs)==43 and len({x['id'] for x in jobs})==43 and all(x['head_sha']==S and x['run_id'] in runids and x['status']=='completed' for x in jobs)
assert collections.Counter(x['conclusion'] for x in jobs)=={'success':37,'skipped':6}
required=js(SN+'REQUIRED-STATUS.json');assert required['strict'] is True and len(required['checks'])==4
for q in required['checks']:
    assert q['app_id']==15368
    visible=[x for x in checks if x['name']==q['context'] and x['app']['id']==q['app_id']];assert visible and all(x['conclusion']=='success' for x in visible)
pr=js(SN+'PR.json');assert pr['number']==2625 and pr['draft'] is True and pr['head']['sha']==S and pr['base']['sha']==B
source=js(SN+'B-COMMIT.json');merge=js('original-get/git-commit-'+M+'.json')
def tr(c):return (c.get('tree') or c['commit']['tree'])['sha']
assert source['sha']==S and tr(source)==T and [x['sha'] for x in source['parents']]==[A3]
assert merge['sha']==M and tr(merge)==T and [x['sha'] for x in merge['parents']]==[B,S]
payload=js('payload-captures/20261228T172752913048Z/PAYLOADS.json');assert not payload['errors'] and len(payload['runs'])==19 and {x['run'] for x in payload['runs']}==runids
audit=js(AP+'REPORT.json');jobmap={x['id']:x for x in jobs};actual=collections.Counter();allxml=[];archives=[];logbyjob={};xmlnodes=[]
for run in payload['runs']:
    assert run['deployment_B']==S and run['source_A23']==A3 and run['attempt']==1 and run['status']=='completed' and run['conclusion'] in {'success','skipped'} and not run['errors']
    if run['conclusion']=='skipped':
        assert run.get('whole_run_logs') is None and run['capture']=='ORIGINAL_WORKFLOW_SKIPPED_NO_EXECUTION_PROOF' and not run['artifacts'] and all(j['conclusion']=='skipped' and not j.get('log_file') for j in run['jobs']);continue
    original=js(run['original_attempt_metadata']);assert original['head_sha']==S and original['run_attempt']==1 and original['id']==run['run'] and original['conclusion']==run['conclusion']
    logs=run['whole_run_logs'];runzip=read(logs['path']);assert len(runzip)==logs['bytes'] and sh(runzip)==logs['sha256'];rz=zipfile.ZipFile(io.BytesIO(runzip))
    for member in logs['members']:
        data=rz.read(member['path']);assert len(data)==member['bytes'] and sh(data)==member['sha256'] and rz.getinfo(member['path']).CRC==member['CRC']
    assert len(logs['members'])==len(rz.infolist());archives.append({'type':'run','run':run['run'],'sha256':sh(runzip),'members':len(rz.infolist())})
    for job in run['jobs']:
        assert job['id'] in jobmap and job['head_sha']==S and job['conclusion']==jobmap[job['id']]['conclusion']
        if job['conclusion']=='skipped':assert not job.get('log_file');continue
        log=read(job['log_file']);assert len(log)==job['bytes'] and sh(log)==job['sha256'];lines=log.decode().splitlines();logbyjob[job['id']]=lines
        fullmembers=[x for x in logs['members'] if x['sha256']==sh(log) and x['bytes']==len(log)];assert fullmembers and any(rz.read(x['path'])==log for x in fullmembers)
        observed=[]
        for i,line in enumerate(lines[:-1]):
            if '[command]' in line and 'git log -1 --format=%H' in line:
                value=lines[i+1].split('Z ',1)[-1].strip()
                if re.fullmatch(r'[0-9a-f]{40}',value):observed.append((i+1,i+2,value))
        assert observed and {x[2] for x in observed}<={S,M},job['id']
        first=observed[0][2];actual['literal' if first==S else 'merge_equivalent']+=1
        aj=next(x for x in audit['jobs'] if x['id']==job['id']);assert aj['log_sha256']==sh(log)
        for o in aj['observations']:
            assert o['actual_checkout'] in {S,M} and o['tree']==T
            assert 'git log -1 --format=%H' in lines[o['command_line']-1] and lines[o['value_line']-1].split('Z ',1)[-1].strip()==o['actual_checkout']
    for artifact in run['artifacts']:
        ar=read(artifact['archive']);api=artifact['API'];assert sh(ar)==artifact['sha256']==api['digest'].removeprefix('sha256:') and len(ar)==artifact['bytes']==api['size_in_bytes']
        assert api['workflow_run']['head_sha']==S and api['workflow_run']['id']==run['run'] and api['id']==artifact['id'] and api['expired'] is False
        az=zipfile.ZipFile(io.BytesIO(ar));assert len(az.infolist())==len(artifact['members'])
        for member in artifact['members']:
            data=az.read(member['path']);assert len(data)==member['bytes'] and sh(data)==member['sha256'] and az.getinfo(member['path']).CRC==member['CRC'];assert read(member['local_file'])==data
        archives.append({'type':'artifact','run':run['run'],'artifact':artifact['id'],'sha256':sh(ar),'members':len(az.infolist())})
        for x in artifact.get('XML',[]):
            b=az.read(x['path']);assert sh(b)==x['sha256'] and b==read(x['local_file']);root=ET.fromstring(b);cases=list(root.iter('testcase'));f=sum(n.find('failure') is not None for n in cases);e=sum(n.find('error') is not None for n in cases);s=sum(n.find('skipped') is not None for n in cases)
            assert len(cases)==x['cases'] and f==x['failures']==0 and e==x['errors']==0 and s==x['skips']==0
            header=sum(int(n.attrib.get('tests',0)) for n in root.iter('testsuite'))
            allxml.append({'run':run['run'],'artifact':artifact['id'],'path':x['path'],'sha256':sh(b),'case_nodes':len(cases),'header_tests':header,'difference':header-len(cases)})
            for n in cases:xmlnodes.append({'artifact':artifact['id'],'XML':x['path'],'classname':n.attrib.get('classname',''),'name':n.attrib.get('name',''),'state':'F' if n.find('failure') is not None else 'E' if n.find('error') is not None else 'SKIP' if n.find('skipped') is not None else 'P'})
assert actual=={'literal':19,'merge_equivalent':18} and len(logbyjob)==37
assert collections.Counter(x['type'] for x in archives)=={'run':18,'artifact':20}
assert len(allxml)==15 and len(xmlnodes)==20954 and sum(x['header_tests'] for x in allxml)==21459 and sum(x['difference'] for x in allxml)==505
quiet=js(AP+'QUIET-SUMMARIES.json');assert quiet
for row in quiet:assert row['text'] in logbyjob[row['job']][row['line']-1]
annotation_total=sum(x['output']['annotations_count'] for x in checks);assert annotation_total==39
rawannotations=audit['annotations'];assert sum(len(x['items']) for x in rawannotations)==39
levels=collections.Counter(n['annotation_level'] for x in rawannotations for n in x['items']);assert levels=={'warning':39}
codeql=next(x for x in checks if x['id']==161889283794);assert codeql['conclusion']=='success' and codeql['output']['annotations_count']==0
old=js('snapshots/20261228T170358876098Z/CHECKS-PAGE-1.json')['check_runs'];early=next(x for x in old if x['id']==codeql['id']);assert early['conclusion']=='neutral' and early['output']['title']=='1 configuration not found'
fresh=js('FRESH-CASE-COVERAGE.json');coverage=[]
BASE_CACHE=pathlib.Path(r'D:\CodexTaskEvidence\AMASI\AFTER_STOCK_RECEIPTS_SOURCE_20261228\r11_port_after_guard\selected-blobs')
SOURCE_WORKTREE=pathlib.Path(r'C:\Users\amasi\.codex\worktrees\mezan-amasi-after-stock-receipts-source-20261228\AMASI-SA')
for row in fresh['rows']:
    tree_raw=pathlib.Path(r'D:\CodexTaskEvidence\AMASI\SOURCE_A23_COMPOSITION_CANDIDATE_REVIEW_20261228\shared_memory\git-data\A23-tree.stdout').read_bytes();current_rows={q.split(b'\t',1)[1].decode():q.split(b'\t',1)[0].split()[2].decode() for q in tree_raw.split(b'\0') if q};assert current_rows[row['path']]==row['source_A23_blob']
    baseline=(BASE_CACHE/(row['baseline_EC_blob']+'.blob')).read_bytes();current=(SOURCE_WORKTREE/row['path']).read_bytes();bodies=[]
    for body,target in [(baseline,row['baseline_EC_blob']),(current,row['source_A23_blob'])]:
        normalized=body.replace(b'\r\n',b'\n');assert hashlib.sha1(b'blob '+str(len(normalized)).encode()+b'\0'+normalized).hexdigest()==target;bodies.append(normalized)
    functions=[{x.name for x in ast.walk(ast.parse(b)) if isinstance(x,(ast.FunctionDef,ast.AsyncFunctionDef)) and x.name.startswith('test_')} for b in bodies];new=functions[1]-functions[0]
    assert new==set(row['new_function_names_vs_EC']) and len(new)==row['new_function_definition_count']
    stem=pathlib.PurePosixPath(row['path']).stem;modulecases=[x for x in xmlnodes if stem in x['classname'].split('.')];matched=[x for x in modulecases if x['name'].split('[',1)[0] in new]
    assert len(modulecases)==row['current_module_XML_cases'] and len(matched)==row['new_function_XML_cases'] and all(x['state']=='P' for x in matched)
    coverage.append({'path':row['path'],'baseline_blob':row['baseline_EC_blob'],'source_blob':row['source_A23_blob'],'new_defs':len(new),'new_XML_case_observations':len(matched),'module_XML_observations':len(modulecases),'new_names':sorted(new),'body_cache_rehash_current_OIDs_no_old_outcome_transfer':True})
assert sum(x['new_XML_case_observations'] for x in coverage)==132
summary={'scope':'INDEPENDENT_ORIGINAL_CURRENT_B8CC3_BCI_DATA_ONLY_AUDIT','deployment_B':S,'source_A23':A3,'base_EC':B,'tree':T,'raw_bytes':len(raw),'raw_sha256':sh(raw),'raw_manifest_rows':1185,'raw_members':1186,'all_rows_hashes_CRC_verified':True,'prior_R4_authorship_disclosed':True,'semantic_R4_self_approval':False,'raw_upstream_remote_verified_at_collector_freeze':False,'workflow_counts':dict(collections.Counter(x['conclusion'] for x in snapruns)),'workflow_attempts':sorted({x['run_attempt'] for x in snapruns}),'jobs':dict(collections.Counter(x['conclusion'] for x in jobs)),'checks':dict(collections.Counter(x['conclusion'] for x in checks)),'required_contexts':required['checks'],'actual_checkouts':dict(actual),'skipped_no_execution_logs':6,'original_joblogs_equal_runZIPs':37,'original_archive_counts':dict(collections.Counter(x['type'] for x in archives)),'XML':allxml,'XML_node_observations':len(xmlnodes),'XML_F_E_S':[0,0,0],'XML_header_sum':21459,'XML_header_surplus':505,'not_unique_tests':True,'fresh_source_AST_to_XML':coverage,'fresh_A4_subset':75,'fresh_R4_subset':57,'warnings':dict(levels),'CodeQL_same_check_transition':{'id':codeql['id'],'early':'neutral','terminal':'success','annotations':0},'quiet_context_count':len(quiet),'acquisition_errors':payload['errors'],'no_subject_import_test_build_CI_or_successful_payload_download':True}
save('DERIVATION.json',summary);save('PRIVATE-XML-NODES.json',xmlnodes);save('QUIET-LINE-BINDINGS.json',[{'job':x['job'],'run':x['run'],'line':x['line'],'sha256':sh(x['text'].encode())} for x in quiet]);save('ARCHIVE-BINDINGS.json',archives)
print(json.dumps({'workflow_success':18,'workflow_skipped':1,'jobs_success_skipped':[37,6],'checks_success_skipped':[38,6],'checkouts':dict(actual),'XML_nodes':len(xmlnodes),'header_surplus':505,'archives':len(archives),'new_target_nodes':132,'warnings':39,'all_local_raw_rows_CRC':True}))
