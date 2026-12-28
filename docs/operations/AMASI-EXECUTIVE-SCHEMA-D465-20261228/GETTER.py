from pathlib import Path
import asyncio,hashlib,json,sys
R=Path(__file__).parent;OUT=R/'GETTER-01';OUT.mkdir(exist_ok=False)
stats={'blocked_network_connects':0,'stdlib_loopback_IPC_connects':0,'env_file_opens':0,'DB_accesses':0,'auth_calls':0}
def audit(event,args):
 if event=='open' and args and isinstance(args[0],(str,bytes)):
  name=args[0].decode(errors='replace') if isinstance(args[0],bytes) else args[0];base=Path(name).name
  if base=='.env' or base.startswith('.env.'):
   stats['env_file_opens']+=1;raise PermissionError('Schema fixture forbids environment files')
 if event=='socket.connect':
  address=args[1];frame=sys._getframe(1);loopback=isinstance(address,tuple) and len(address)>=2 and address[0] in {'127.0.0.1','::1'}
  IPC=loopback and frame.f_code.co_name=='_fallback_socketpair' and frame.f_globals.get('__name__')=='socket' and Path(frame.f_code.co_filename).resolve()==(Path(sys.base_prefix)/'Lib/socket.py').resolve()
  if IPC:stats['stdlib_loopback_IPC_connects']+=1
  else:stats['blocked_network_connects']+=1;raise PermissionError('Schema fixture forbids all network and DB sockets')
sys.addaudithook(audit)
class ForbiddenDB:
 def __getattr__(self,name):
  stats['DB_accesses']+=1;raise AssertionError('No database access permitted for schema getter')
 def __getitem__(self,name):
  stats['DB_accesses']+=1;raise AssertionError('No database access permitted for schema getter')
async def forbidden_auth(request):
 stats['auth_calls']+=1;raise AssertionError('Public tools/list must not authenticate or query a principal')
async def run():
 from fastapi import FastAPI
 from httpx import ASGITransport,AsyncClient
 from mezan_mcp import gateway,ads_decision_read
 direct=ads_decision_read.descriptors(gateway._tool);composed=gateway.tool_descriptors()
 name='mezan_ai_executive_dashboard';select=lambda rows:[x for x in rows if x['name']==name]
 assert len(select(direct))==len(select(composed))==1
 app=FastAPI();app.include_router(gateway.make_mezan_mcp_router(ForbiddenDB(),auth_dependency=forbidden_auth))
 async with AsyncClient(transport=ASGITransport(app=app),base_url='https://schema-fixture.invalid') as client:
  init=await client.post('/api/ai/mcp',json={'jsonrpc':'2.0','id':1,'method':'initialize','params':{}})
  result=await client.post('/api/ai/mcp',json={'jsonrpc':'2.0','id':2,'method':'tools/list','params':{}})
 assert init.status_code==result.status_code==200
 (OUT/'INITIALIZE-RESPONSE.json').write_bytes(init.content);(OUT/'TOOLS-LIST-RESPONSE.json').write_bytes(result.content)
 rows=result.json()['result']['tools'];found=select(rows);assert len(found)==1
 descriptor=found[0];assert descriptor==select(composed)[0]==select(direct)[0]
 view=descriptor['inputSchema']['properties'].get('view');assert view=={'type':'string','enum':['full','financial_and_team'],'default':'full'}
 assert not any(stats[k] for k in ('blocked_network_connects','env_file_opens','DB_accesses','auth_calls'))
 manifest=json.loads((R/'FIXTURE-SOURCE-MANIFEST.json').read_bytes());by_path={x['path']:x for x in manifest['files']};loaded=[]
 prefix=R/'fixture'
 for mod in list(sys.modules.values()):
  value=getattr(mod,'__file__',None)
  if not value:continue
  p=Path(value).resolve()
  if p.is_relative_to(prefix):
   rel=p.relative_to(prefix).as_posix();b=p.read_bytes();assert hashlib.sha256(b).hexdigest()==by_path[rel]['sha256'];loaded.append({'module':getattr(mod,'__name__',None),'path':rel,'sha256':by_path[rel]['sha256'],'git_blob':by_path[rel]['git_blob']})
 packet={'source':'465bbdf65f34fec318e53338edc4eeaac5a3c1e9','endpoint':'POST /api/ai/mcp','method':'tools/list','tool_count':len(rows),'executive_count':len(found),'executive_descriptor':descriptor,'input_property_names':sorted(descriptor['inputSchema']['properties']),'view':view,'same_direct_factory_composed_registry_and_public_response':True,'headers':dict(result.headers),'initialize':init.json(),'safety':stats,'schema_injected_or_monkeypatched':False,'fixture_only_finance_featuregate':'MEZAN_MCP_FINANCE_READ_ENABLED in isolated child; production environment untouched','loaded_repo_modules':loaded}
 (OUT/'RESULT.json').write_text(json.dumps(packet,indent=2)+'\n',encoding='utf8',newline='\n')
 print(json.dumps({'source':packet['source'],'tool_count':len(rows),'executive_count':len(found),'view':view,'input_property_names':packet['input_property_names'],'safety':stats,'loaded_repo_modules':len(loaded)}))
try:asyncio.run(run())
finally:(OUT/'SAFETY.json').write_text(json.dumps(stats,indent=2)+'\n',encoding='utf8',newline='\n')
