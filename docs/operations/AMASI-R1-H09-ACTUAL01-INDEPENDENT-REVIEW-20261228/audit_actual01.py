import collections,hashlib,json,zipfile,xml.etree.ElementTree as ET
from pathlib import Path
P=Path(r'D:\CodexTaskEvidence\AMASI\R1_PHYSICAL_READ_SURFACE_20261228\metadata_capture_ff\NATIVE-PLAN-01')
C=P/'H09-ACTUAL01-OBSERVER-FAILURE-CUSTODY'
O=Path(r'D:\CodexTaskEvidence\AMASI\R1_H09_ACTUAL01_REVIEW_20261228\shared_memory')
def sh(b):return hashlib.sha256(b).hexdigest()
def save(n,v):(O/n).write_text(json.dumps(v,indent=2,ensure_ascii=False)+'\n',encoding='utf-8',newline='\n')
assert sh((C/'REPORT.json').read_bytes())=='731e021bcb0ab9361bee636f6b9249396a78f1d69dc3dcaf4a3506d5c69c87e0'
assert sh((C/'MANIFEST.json').read_bytes())=='bc1d3c51e207a31b8b04782f568250693c568033b9920c8bc433672235f97e1d'
rm=json.loads((C/'PRIVATE-RAW-MANIFEST.json').read_bytes())
zraw=(C/'H09-ACTUAL01-OBSERVER-FAILURE-PRIVATE-RAW.zip').read_bytes()
assert len(zraw)==395946 and sh(zraw)=='4d7f9faebb67a153e6d54972ed87677f4daa9bb2f336d530f7fd683a50a60540'
with zipfile.ZipFile(C/'H09-ACTUAL01-OBSERVER-FAILURE-PRIVATE-RAW.zip') as z:
 assert len(z.namelist())==204 and len(set(z.namelist()))==204 and z.testzip() is None
 for r in rm['files']:
  b=z.read(r['path']);assert len(b)==r['bytes'] and sh(b)==r['sha256']
 assert len(rm['files'])==203
 prefix='AUTHORIZED-H09-FULL21-ATTEMPT-01/'
 native=prefix+'replica-outer-capture/native/'
 def j(n):return json.loads(z.read(n))
 report=json.loads((C/'REPORT.json').read_bytes())
 result=j(native+'RESULT.json');cases=j(native+'CASE-RESULTS.json');audit=j(native+'AUDIT-PRIVATE.json')
 assert result['executed_case_ids']==['N01'] and len(cases)==1 and cases[0]['state']=='FAIL'
 assert cases[0]['classification']=='HARNESS_OBSERVER_OR_GUARD_FAILURE' and cases[0]['observer_errors']==6
 assert result['fatal']=={'type':'ObserverFailure','stage':'OBSERVER'} and len(result['not_run_requested_ids'])==19
 assert result['source_call_attempts_actual']==1 and result['full21_or_current_release_accepted'] is False
 x=ET.fromstring(z.read(native+'junit.xml'));nodes=list(x.iter('testcase'))
 assert len(nodes)==2 and sum(len(list(v.iter('failure'))) for v in nodes)==1 and sum(len(list(v.iter('error'))) for v in nodes)==1
 errors=j(native+'H09-OBSERVER-ERRORS-PRIVATE.json')
 assert len(errors)==7 and all((r['stage'],r['type'],r['message'])==('listener_started','HarnessFailure','Duplicate monitor request key') for r in errors)
 wire=j(native+'WIRE-COMMANDS-PRIVATE.json');assert len(wire)==168
 assert sh(z.read(native+'WIRE-COMMANDS-PRIVATE.json'))=='8f371799123a111aabf08c73a9dbb4f11484512832413555d3514d9e4d5b3f44'
 def key(e):return (e['case'],e['client_role'],tuple(e['connection']),e['request_id'])
 active={};last={};completed={};pairs=[];overlap=[];orphans=[];terminal_links=[]
 for event in sorted(wire,key=lambda e:e['sequence']):
  k=key(event)
  if event['kind']=='started':
   if k in active:overlap.append(event['sequence'])
   if k in last:
    prior=last[k];end=completed.get(k)
    assert end and prior['sequence']<end['sequence']<event['sequence']
    assert prior['monotonic_ns']<end['monotonic_ns']<event['monotonic_ns']
    pairs.append({'pair_index':len(pairs)+1,'earlier_start_sequence':prior['sequence'],'earlier_terminal_sequence':end['sequence'],'later_start_sequence':event['sequence'],'prior_completed_before_later_start':True,'earlier_later_command_names_differ':prior['name']!=event['name'],'later_case_is_N01':event['case']=='N01','later_phase':event['phase']})
   active[k]=event;last[k]=event
  else:
   if k not in active:orphans.append(event['sequence'])
   else:
    prior=active.pop(k);assert prior['name']==event['name']
    terminal_links.append({'started_sequence':prior['sequence'],'terminal_sequence':event['sequence']})
   completed[k]=event
 assert len(last)==77 and len(pairs)==7 and not overlap and not orphans and not active and len(terminal_links)==84
 assert collections.Counter(e['kind'] for e in wire)=={'started':84,'succeeded':84}
 assert sum(r['later_case_is_N01'] for r in pairs)==6 and sum(r['later_phase']=='fixture_close' for r in pairs)==1
 assert all(r['earlier_later_command_names_differ'] for r in pairs)
 private_dup=P/'H09-ACTUAL01-DUPLICATE-KEYS-PRIVATE.json';assert sh(private_dup.read_bytes())=='d85dce46a7abcd853de4568a38c3561861524f3a1563355d68ad15d15e618242'
 calls=j(native+'SOURCE-CALLS-PRIVATE.json');assert len(calls)==1 and calls[0]['returned'] is True and calls[0]['case']=='N01'
 ret=calls[0]['original_return_capture'];b=z.read(native+ret['file']);assert len(b)==ret['bytes']==1866 and sh(b)==ret['sha256']=='e32230afbb24863859513dea6deffed8eff02e36b1ea71ae1da8b6f6fff20cd8'
 body=json.loads(b);ev=body['evidence']
 assert body['read_only'] is True and body['complete'] is False and ev['native_witness_scope_complete'] is True and ev['native_snapshot_proven'] is True
 assert ev['inventory_coverage_proven'] is False and all(ev[k] is None for k in ['physical','reserved','held','available'])
 assert 'original_error' not in cases[0] and cases[0]['wire']['actual_snapshot_commit_observed'] is True
 passive=j(native+'N01-SOURCE-EXCEPTION-OBSERVER-PRIVATE.json');assert passive['complete'] and passive['restored'] and passive['recorded_exception_events']==0
 assert not audit['source_business_write_API_calls'] and audit['source_constructor_events']==0 and audit['max_concurrent_live_clients']==1
 assert all(r['constructors']==1 and r['state']=='closed' and r['verified_ready'] and r['close_returned'] and r['close_receipt_written'] for r in audit['client_roles'].values())
 writes={'insert','update','delete','findAndModify','create','drop','createIndexes','dropIndexes','renameCollection','dropDatabase','bulkWrite','aggregate'}
 source_events=[e for e in wire if e['phase']=='source_read' and e['kind']=='started'];assert len(source_events)==18 and not any(e['name'] in writes for e in source_events)
 snaps=j(native+'N01-BUSINESS-SNAPSHOTS-PRIVATE.json');assert len(snaps['before'])==9 and snaps['before']==snaps['after']==snaps['expected_after']
 sdk=j(native+'SDK-RUNTIME-ORIGINS-PRIVATE.json');expected=json.loads((P/'SDK-PROVENANCE-PREFLIGHT-CAPTURE-01/native-free/SDK-ACTUAL-ORIGINS.json').read_bytes());assert sdk==expected
 sdk_sha=sh(z.read(native+'SDK-RUNTIME-ORIGINS-PRIVATE.json'))
 assert len(audit['source_modules'])==24 and len(audit['source_exec_records'])==24
 oldproof=json.loads((P/'CACHE-READY-SESSION-REFUSAL-CUSTODY-05/SOURCE-BINDING-PROOF.json').read_bytes());assert oldproof['source']==result['source']=='0b915a36bc42dc85b5c012fad25e72b159694d3f'
 bindings={r['path']:r for r in oldproof['bindings']};assert len(bindings)==24
 plan=json.loads((P/'NATIVE-PLAN-08-03.json').read_bytes());worktree=Path(plan['source']['worktree'])
 source_rows=[]
 for group in [audit['source_modules'],audit['source_exec_records']]:
  for r in group:
   expected=bindings[r['path']];raw=(worktree/r['path']).read_bytes()
   assert len(raw)==r['bytes']==expected['physical_bytes'] and sh(raw)==r['sha256']==expected['physical_sha256']
   assert len(raw.replace(b'\r\n',b'\n'))==expected['GitLF_bytes'] and sh(raw.replace(b'\r\n',b'\n'))==expected['GitLF_sha256']
 for path,r in bindings.items():source_rows.append({'path':path,'physical_sha256':r['physical_sha256'],'GitLF_sha256':r['GitLF_sha256']})
 cleanup=j(native+'CLEANUP-PRIVATE.json');assert cleanup['exact_owned_UUID_dropped'] and cleanup['remaining_collections']==0 and cleanup['other_databases_or_files_deleted'] is False
 stop=j('owned-service-originals/replica-STOP.json');assert stop['exact_owned_process_stopped'] and stop['port_empty_after'] and stop['listener_query_succeeded'] and stop['files_or_other_DBs_deleted'] is False
 os_after=j(prefix+'replica-FRESH-PORT-OBSERVATION/stdout.bin');assert os_after=={'listener_api_succeeded':True,'port_empty':True}
 ctrl=j(prefix+'RESULT-SANITIZED.json');assert ctrl['state']=='STOPPED_AT_FIRST_FAILURE_NO_RETRY' and len(ctrl['phases'])==1
 phase=ctrl['phases'][0];assert phase['start_invocations']==phase['outer_invocations']==phase['stop_invocations']==1 and phase['outer_exit']==1 and phase['stop_exit']==0
 for name in ['SOURCE-BEFORE','SOURCE-AFTER']:
  assert z.read(prefix+name+'-HEAD/stdout.bin').decode().strip()==result['source']
  assert z.read(prefix+name+'-TREE/stdout.bin').decode().strip()=='36ca1d08b6126df1facbbdd7705f7be8b900a4d3'
  assert z.read(prefix+name+'-STATUS/stdout.bin')==b''
 assert sh(z.read('NATIVE-HARNESS-09-03.py'))=='93a5e90b13f5b7f313b8872e6ef1c6cf8e3c7eb99829f0883ea57f0110c8d8a9'
 assert sh(z.read('NATIVE-PLAN-08-03.json'))=='882f285a9ec87d3b1daa8c84fb0ef1825113725908b584a5ab7d5f6e78220e3d'
save('SANITIZED-EVENT-ORDER.json',{'scope':'Counters/order only; no raw request/session/connection/database keys', 'wire_sha256':'8f371799123a111aabf08c73a9dbb4f11484512832413555d3514d9e4d5b3f44','events':168,'starts':84,'successes':84,'historical_keys':77,'sequential_reuses':7,'overlap':0,'orphan_terminals':0,'pending_after_replay':0,'pairs':pairs,'qualification':'Only this recorded order is proven. No statement that key reuse is SDK-normal, random, caused by a driver, or universally safe.'})
save('ACTUAL01-DERIVATION.json',{'scope':'Existing actual raw evidence read-only; no subject/SDK/client/service execution','raw_bytes':395946,'raw_sha256':sh(zraw),'raw_members':204,'raw_rows':203,'all_hashes_CRC':True,'planned_unique_cases':21,'actual_cases':1,'PASS':0,'FAIL':1,'XML_case_nodes':2,'XML_failures':1,'XML_errors':1,'not_run':20,'standalone_not_run':True,'source_call_attempts':1,'source_return_bytes':1866,'source_return_sha256':ret['sha256'],'source_functional_body_kept_but_no_case_PASS':True,'observer_errors':7,'observer_error_kind':'listener_started/HarnessFailure/Duplicate monitor request key','source_API_and_wire_business_writes':0,'source_started_commands':18,'business_collections_equal':9,'source_modules':24,'source_exec_files':24,'source_byte_bindings':source_rows,'existing_same_source_GitLF_body_receipt_reused_not_old_outcome':True,'SDK_runtime_bundle_sha256':sdk_sha,'SDK_bundle_equals_pinned114225':True,'roles_each1_closed_receipted_liveMax1_sourcectors0':True,'exact_UUID_drop_empty':True,'exact_STOP_fresh_OS_empty':True,'source_before_after_head_tree_clean':True,'passive_source_observer_complete_restored_no_exception_events':True,'actual_controller_start_outer_stop_each1':True,'actual_failed_attempt_preserved':True,'no_Source_MQL_RED_established':True,'no_prior_failure_cause_or_driver_normality_inference':True,'private_RAW_keys_replies_UUID_tenant_issuer_database_PID_or_session_not_published':True,'subject_or_network_actions_by_reviewer':0})
print(json.dumps({'actual_case':'N01','PASS':0,'FAIL':1,'not_run':20,'observer_failures':7,'sequential_reuses':7,'overlaps':0,'source_writes':0,'cleanup_verified':True,'verdict':'QUALIFIED_OBSERVER_FAILURE_EVIDENCE_NOT_SOURCE_RED'}))
