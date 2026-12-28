import pathlib,json,hashlib,zipfile,io,re,collections,ast,datetime
P=pathlib.Path(r'D:\CodexTaskEvidence\AMASI\B8CC3_RELEASE_BCI_20261228\r11_port_after_guard');O=pathlib.Path(__file__).resolve().parent
S='8cc3bf068ae6eda9285c3d2f63b57e0ee6f00a2e';A='a23f7b54e111e43ca751a4fa88ba265ffd0f381a';AP='audits/20261228T172924298874Z/'
def sha(b):return hashlib.sha256(b).hexdigest()
def save(n,v):(O/n).write_text(json.dumps(v,indent=2,ensure_ascii=True)+'\n',encoding='utf-8')
with zipfile.ZipFile(P/'B8CC3-CI-01.zip') as z:
 def path(v):
  s=str(v).replace('\\','/');prefix=str(P).replace('\\','/')+'/'
  return s[len(prefix):] if s.startswith(prefix) else s
 def read(v):return z.read(path(v))
 def js(v):return json.loads(read(v))
 payload=js('payload-captures/20261228T172752913048Z/PAYLOADS.json');quiet=js(AP+'QUIET-SUMMARIES.json')
 logs={j['id']:read(j['log_file']).decode().splitlines() for r in payload['runs'] for j in r['jobs'] if j.get('log_file')}
 failures=js('ORIGINAL-ACQUISITION-REFUSALS.json');assert len(failures['retained_original_failures'])==1 and failures['unresolved']==[]
 f=failures['retained_original_failures'][0];before=f['original'];after=f['resolved_by_successful_receipt'];assert before['endpoint']==after['endpoint']=='actions/runs/52342153267/attempts/1/logs'
 raw_before=read(before['path']);err_before=read(before['path']+'.stderr');raw_after=read(after['path']);err_after=read(after['path']+'.stderr')
 assert before['exit']==1 and before['bytes']==len(raw_before)==0 and sha(raw_before)==before['sha256']
 assert sha(err_before)==before['stderr_sha256']=='623ebb21b21e54ccda6dbec2385b3af910a72d47304d40fa76a186dc61763829'
 assert after['exit']==0 and len(raw_after)==after['bytes']==191256 and sha(raw_after)==after['sha256']=='249b9bd140d0d79ca5ca304393daef119e8fdff9737b9f4dd2d75a880544e17f' and err_after==b''
 assert after['original_transport_refusals']==[before]
 rr=next(r for r in payload['runs'] if r['run']==52342153267);assert read(rr['whole_run_logs']['path'])==raw_after and rr['deployment_B']==S
 with zipfile.ZipFile(io.BytesIO(raw_after)) as rz:
  assert rz.testzip() is None
  equal_logs=0
  for j in rr['jobs']:
   if j.get('log_file'):
    b=read(j['log_file']);assert any(rz.read(n)==b for n in rz.namelist());equal_logs+=1
 assert equal_logs==2
 recovery={'endpoint_run':52342153267,'attempt':1,'original_exit':1,'original_stdout_bytes':0,'original_stdout_sha256':sha(raw_before),'original_stderr_bytes':len(err_before),'original_stderr_sha256':sha(err_before),'private_original_stderr_not_copied_to_public_review':True,'contains_connection_word_only_no_cause_forensics':b'connect' in err_before.lower(),'later_exit':0,'later_archive_bytes':len(raw_after),'later_archive_sha256':sha(raw_after),'same_current_run_metadata_and_two_direct_joblogs_match':True,'original_nested_refusal_retained':True,'unresolved_payload_errors':0,'generic_latest_audit_empty_list_does_not_erase_original_failure':True,'no_collector_auth_global_config_CI_environment_change_claimed_by_reviewer':True}
 contexts=[]
 configs=[('attribution_whole_batch',161887986077,289,'946 passed','test_mezan_attribution_order_ledger.py'),('Snap_native_integration',161887986310,363,'161 passed, 3 skipped','test_snapchat_native_data_sync_v2.py'),('Snap_native_autosync',161887986046,383,'209 passed','test_snapchat_native_data_sync_v2.py'),('Snap_MCP',161887986948,393,'481 passed, 29 skipped','test_mezan_mcp_snapchat.py'),('Security_offline',161887986978,1016,'57 passed, 104 skipped',None),('Security_deselected',161887986978,884,'88 passed, 1 deselected',None),('native311_whole_source_modules',161887987498,180,'Ran 163 tests',None)]
 for label,jid,line,text,module in configs:
  ls=logs[jid];assert text in ls[line-1]
  occurrences=[i+1 for i,l in enumerate(ls[:line-1]) if module and module in l]
  if module:assert occurrences,(label,'original whole-module command/context missing')
  contexts.append({'label':label,'job':jid,'terminal_line':line,'terminal_text_sha256':sha(ls[line-1].encode()),'terminal_summary':text,'module':module,'preceding_module_context_lines':occurrences,'classification':'Whole original batch/module context only; not per-node XML or unique-test/pass transfer.'})
 # Preserve the exact source preflight command and actual whole-module result.
 pre=logs[161887987498];commands=[{'line':i+1,'text':l} for i,l in enumerate(pre) if 'unittest' in l or '-m pytest' in l];assert commands
 preflight={'job':161887987498,'terminal_line':180,'whole_module_tests':163,'individual_XML_case_proof':False,'shared_Code_native_or_deployment_claim':False,'command_line_hashes':[{'line':x['line'],'sha256':sha(x['text'].encode())} for x in commands]}
 # Runtime fixture/JS evidence is read as original current-head metadata, never live performance.
 metrics=[]
 for r in payload['runs']:
  for a in r['artifacts']:
   for m in a['members']:
    if m['path'] in ['operational-demand-read-benchmark.json','operational-demand-register-benchmark.json','operational-frontend.json','g47-frontend.json']:
     b=read(m['local_file']);v=json.loads(b);assert sha(b)==m['sha256']
     scalars={}
     def walk(x,p=''):
      if isinstance(x,dict):
       for k,y in x.items():walk(y,p+'.'+k if p else k)
      elif isinstance(x,list):
       for i,y in enumerate(x):walk(y,p+'[]')
      elif any(t in p.lower() for t in ['target_met','cold','reduction','passed','failed','skipped','numtotaltests','numpassedtests','numfailedtests','numpendingtests']) and isinstance(x,(int,float,bool)):scalars[p]=x
     walk(v)
     metrics.append({'run':r['run'],'artifact':a['id'],'member':m['path'],'sha256':sha(b),'selected_original_fixture_or_Jest_scalars':scalars,'classification':'Synthetic/current-checkout fixture or Jest observations only; no production cold-read, profitability or account-completeness claim.'})
 # Every current skipped job is terminal and intentionally lacks execution proof.
 snap=js('snapshots/20261228T172719028750Z/ALL-JOBS.json');jobs=[j for v in snap.values() for j in (v['jobs'] if isinstance(v,dict) else v)]
 skips=[{'id':j['id'],'name':j['name'],'run':j['run_id'],'conclusion':j['conclusion'],'no_execution_proof':True} for j in jobs if j['conclusion']=='skipped'];assert len(skips)==6
 nodes=json.loads((O/'PRIVATE-XML-NODES.json').read_bytes());assert len(nodes)==20954
 actual_functions={x['path']:x for x in json.loads((O/'DERIVATION.json').read_bytes())['fresh_source_AST_to_XML']};assert len(actual_functions)==8
 save('CURRENT-COVERAGE-QUALIFICATIONS.json',{'schema_version':1,'utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),'B':S,'source_A23':A,'coverage':list(actual_functions.values()),'XML_new_function_A4':75,'XML_new_function_R4':57,'all_current_XML_new_function_observations':132,'quiet_contexts':contexts,'preflight':preflight,'skipped_jobs':skips,'global_zero_skip_claim':False,'quiet_or_definition_counts_not_individual_XML_results':True,'no_owned661_or_component_results_adopted':True,'prior_R4_authorship_no_semantic_self_approval':True})
 save('CURRENT-ACQUISITION-QUALIFICATION.json',recovery);save('CURRENT-FIXTURE-METRICS.json',{'schema_version':1,'observations':metrics,'not_unique_or_additive_across_contexts':True,'no_real_production_performance_or_business_truth':True})
 print(json.dumps({'original_failed_GET_preserved':True,'recovered_current_run_zip_and_two_joblogs_verified':True,'quiet_contexts_verified':len(contexts),'coverage_modules':8,'A4_R4_XML_new_nodes':[75,57],'metrics_artifacts':len(metrics),'skipped_jobs':len(skips)}))
