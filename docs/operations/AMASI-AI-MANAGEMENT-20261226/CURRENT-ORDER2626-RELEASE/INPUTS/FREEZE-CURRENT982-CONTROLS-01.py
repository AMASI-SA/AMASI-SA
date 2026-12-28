import ast,datetime,difflib,hashlib,json,os,pathlib,subprocess
R=pathlib.Path(__file__).resolve().parent
ROOTDOCS=pathlib.Path(r'C:\Users\amasi\.codex\worktrees\mezan-ads-readonly-20261226\AMASI-SA')
REF='7b968134f4862cc8378485d1330dbdd06720d604'
PREFIX='docs/operations/AMASI-AI-MANAGEMENT-20261226/A23-B8CC3-RELEASE-PREPARATION/DEPLOYMENT-M984905/'
P={'J':'9849058d6adee3ccbc99c2e92decf06c365c263e','A':'ba2c586f1e83e7a7c7a5f4822fd46393f1b83a07','B':'aaa55411e3bbea040a38478f0f65bf1db6f6416f','D':'982f3b7492ab8863963275a6c98ec95ba4b556cd','TREE':'959fe1976aea89377b7a2407deb8d1bb6bda82b7','RG':'rg5-45da53fcfea37e30246251f88ff4fb8359eb6433a766a41785df9bc419f342c2','INTENT':'fdf0b17f25f1c842b59e671963aeda71d7d92348654881537dc254f04e4e2120'}
ENV=os.environ.copy();ENV['GIT_NO_LAZY_FETCH']='1';ENV['GIT_OPTIONAL_LOCKS']='0'
def git(*args):
 p=subprocess.run(['git','--no-optional-locks','-C',str(ROOTDOCS),*args],capture_output=True,env=ENV);assert p.returncode==0;return p.stdout

def sha(b):return hashlib.sha256(b).hexdigest()
def rec(p):
 p=pathlib.Path(p);return {'path':p.relative_to(R).as_posix(),'bytes':p.stat().st_size,'sha256':sha(p.read_bytes())}
def save(name,obj):
 with (R/name).open('xb') as f:f.write((json.dumps(obj,indent=2,ensure_ascii=True)+'\n').encode())
O=R/'originals';O.mkdir()
originals={}
for name,expected in [('MAIN-REHEARSAL-M984905.py','ebf334d8003c029e71c4b618430245224c81ef688acbb53ea6dd2b4d834a945c'),('MAIN-BUILD-RECOVERY-02-v2.py','c4193a2decfdf7f1f05a358575c12411c507f58ef969177f301c398ec1bf531e'),('MAIN-BUILD-RECOVERY-02-v2-HELPER-CONTROLS.json','aaa3eb309eba735e3f989457e8fb766cc73ee103842499176e7c8eca5fa54f65')]:
 b=git('show',REF+':'+PREFIX+name);assert sha(b)==expected
 with (O/name).open('xb') as f:f.write(b)
 originals[name]=b
base=originals['MAIN-REHEARSAL-M984905.py'].decode();current=base
subs=[
 ('Owner-authorized M984905 main-workspace update/build; no lease or publish.','Prepared current ORDER2626/982F main-workspace update/build; no lease or publish.'),
 ('D = "9849058d6adee3ccbc99c2e92decf06c365c263e"','D = "'+P['D']+'"'),
 ('J = "ec1c0e62de825a292f2e156717ec5b3f61449630"','J = "'+P['J']+'"'),
 ('B = "8cc3bf068ae6eda9285c3d2f63b57e0ee6f00a2e"','B = "'+P['B']+'"'),
 ('A = "a23f7b54e111e43ca751a4fa88ba265ffd0f381a"','A = "'+P['A']+'"'),
 ('TREE = "f31f76f298388b3621c024db54c2e9d553dbc41f"','TREE = "'+P['TREE']+'"'),
 ('RG = "rg5-e12e0ceebe007455d889c1c5efa61e5a5946c9b315cf775d26504828fc2f2a05"','RG = "'+P['RG']+'"'),
 ('INTENT = "3cbfbff3efd507f2c6a504a6d755179741e15c7cc64f957ec7de941786137964"','INTENT = "'+P['INTENT']+'"'),
 ('amasi-b8cc-m984905-release-','amasi-order2626-982f-release-'),('"source_A23"','"source_A"')]
for old,new in subs:
 assert current.count(old)==1,(old,current.count(old));current=current.replace(old,new)
reverse=current
for old,new in reversed(subs):assert reverse.count(new)==1;reverse=reverse.replace(new,old)
assert reverse==base and ast.dump(ast.parse(reverse),include_attributes=False)==ast.dump(ast.parse(base),include_attributes=False)
control=R/'MAIN-REHEARSAL-982F3B.py'
with control.open('xb') as f:f.write(current.encode())
with (R/'MAIN-CONTROL-M984905-TO-982F3B.patch').open('xb') as f:f.write(''.join(difflib.unified_diff(base.splitlines(True),current.splitlines(True),fromfile='MAIN-REHEARSAL-M984905.py',tofile=control.name)).encode())
save('MAIN-CONTROL-982F3B-DELTA-PROOF-01.json',{'state':'PREPARATION_ONLY_LITERAL_PINS_PREFIX_METADATA','original':rec(O/'MAIN-REHEARSAL-M984905.py'),'current':rec(control),'declared_substitutions':[{'old':a,'new':b,'count':1} for a,b in subs],'full_inverse_bytes_and_AST_exact':True,'all_control_logic_unchanged':True,'update_build_or_target_execution':0})
# Pin actual current immutable source without importing any project module.
ids={}
for role in ['J','A','B','D']:
 v=git('show','--no-patch','--format=%H %T %P',P[role]).decode().strip().split();assert v[0]==P[role];ids[role]={'sha':v[0],'tree':v[1],'parents':v[2:]}
assert ids['A']['parents']==[P['J']] and ids['B']['parents']==[P['A']]
assert ids['D']['parents']==[P['J'],P['B']] and ids['D']['tree']==ids['B']['tree']==P['TREE']
raw=git('show',P['D']+':release/release-intent-v5.json');assert len(raw)==1795096 and sha(raw)==P['INTENT']
intent=json.loads(raw);assert intent['source_git_sha']==P['A'] and intent['source_base_git_sha']==P['J'] and intent['runtime_identity']['release_id']==P['RG']
source=[]
for path in ['AGENTS.md','scripts/production_release_guard.py','scripts/emergent_deployment_adapter.py','scripts/frontend_release_toolchain.py','frontend/package.json','frontend/scripts/build-entry.cjs','backend/frontend_build_identity.py','backend/release_protocol_v5.py']:
 b=git('show',P['D']+':'+path);row=git('ls-tree',P['D'],'--',path).decode().strip().split();source.append({'path':path,'mode':row[0],'git_blob':row[2],'bytes':len(b),'sha256':sha(b)})
save('CURRENT982-IMMUTABLE-SOURCE-PINS-01.json',{'state':'STATIC_GIT_ONLY_CURRENT_REVIEWED_PAIR','identities':ids,'pins':P,'intent_bytes':len(raw),'intent_sha256':sha(raw),'runtime_id':intent['runtime_identity']['release_id'],'source_records':source,'no_new_source_composition_or_guard_patch':True,'target_source_imports_or_execution':0,'originals_docs_commit':REF})
print(json.dumps({'state':'CURRENT982_MAIN_CONTROL_FROZEN_PREPARATION_ONLY','control':rec(control),'originals':{k:sha(v) for k,v in originals.items()},'source_pins':rec(R/'CURRENT982-IMMUTABLE-SOURCE-PINS-01.json'),'full_inverse':True,'target_execution':0}))