"""Capture immutable code anchors only; no imports, tests, DB or financial math."""
import ast,hashlib,json,pathlib,subprocess
P=pathlib.Path(__file__).resolve().parent;P.mkdir(parents=True,exist_ok=True)
G=r'D:\CodexTaskEvidence\AMASI\FINANCIAL_VIEW_A2_BASE82_REVIEW_20261228\shared_memory\A2-native-review.git';A='e460a10f014370d74519b512d5fa9bdb356e8c12'
def git(*args):return subprocess.check_output(['git','--no-optional-locks','--git-dir='+G,*args])
targets={
 'backend/mezan_mcp/ads_decision_read.py':['descriptors','invoke_authorized'],
 'backend/mezan_mcp/ads_decision_sources.py':['load_facts'],
 'backend/mezan_mcp/ads_decision_profit.py':['order_facts','product_summary'],
 'backend/mezan_mcp/ads_order_cost_evidence.py':[],
 'backend/order_cost_authority.py':['resolve_order_line_cost'],
 'backend/order_currency.py':['order_amount_to_sar','order_total_sar'],
 'backend/mezan_attribution_order_ledger.py':['build_order_attribution_ledger_row'],
 'backend/mezan_mcp/ads_decision_marketing.py':['_number','_rate','_performance_summary','campaign_profitability'],
 'backend/mezan_mcp/ads_decision_reports.py':['dashboard','scale_readiness'],
 'backend/tests/test_mezan_mcp_ads_decision_marketing.py':['order','ledger','test_campaign_pending_orders_excluded_and_ad_spend_once','test_duplicate_order_claimed_by_two_platforms_is_excluded_from_both','test_campaign_unknown_cost_has_no_complete_profit','test_native_order_margin_does_not_certify_campaign_profit_or_scale'],
 'backend/tests/test_mezan_mcp_ads_decision.py':['test_scale_readiness_needs_all_three_complete_sources']}
rows=[];excerpts=[]
for path,names in targets.items():
 raw=git('show',A+':'+path);text=raw.decode();tree=ast.parse(raw);defs={n.name:n for n in tree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef))};anchors=[]
 for name in names:
  if name not in defs:continue
  n=defs[name];anchors.append({'name':name,'first':n.lineno,'last':n.end_lineno})
  if path.endswith('ads_decision_marketing.py') and name=='campaign_profitability':
   excerpts.append(path+':'+str(n.lineno)+'\n'+ast.get_source_segment(text,n))
 rows.append({'path':path,'sha256':hashlib.sha256(raw).hexdigest(),'functions':anchors})
(P/'SOURCE-ANCHORS.json').write_text(json.dumps({'source':A,'tree':git('rev-parse',A+'^{tree}').decode().strip(),'files':rows,'data_or_source_execution':False},indent=2)+'\n',encoding='utf-8')
(P/'CAMPAIGN-REDUCER-ANCHOR.txt').write_text('\n\n'.join(excerpts)+'\n',encoding='utf-8')
print(json.dumps({'source':A,'files':len(rows),'source_imports_or_calls':False,'output':'SOURCE-ANCHORS.json'}))
