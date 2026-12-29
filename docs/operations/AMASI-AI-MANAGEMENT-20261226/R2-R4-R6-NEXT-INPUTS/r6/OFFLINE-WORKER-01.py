from pathlib import Path
import sys,os,json,time,hashlib,types,inspect,importlib.metadata,builtins
ROOT=Path(sys.argv[1]).resolve(); BACKEND=Path(sys.argv[2]).resolve()
RUN=Path(sys.argv[3]).resolve(); assert ROOT.is_dir() and BACKEND.is_dir() and RUN.is_relative_to(ROOT) and RUN.is_dir()
NODES=sys.argv[4:]; assert NODES
assert sys.dont_write_bytecode and not sys.flags.optimize
attempts=[]; framework=[]; loaded={}; seen_source_files=set(); started=time.monotonic(); oldprofile=sys.getprofile()
import socket
SOCKET_FILE=Path(socket.__file__).resolve()
SOURCE_PREFIX=os.path.normcase(str(BACKEND))+os.sep
def inside(p):
    return p==ROOT or p.is_relative_to(ROOT)
def trace_source(frame,event,arg):
    if event=='call':
        f=str(frame.f_code.co_filename);q=getattr(frame.f_code,'co_qualname',frame.f_code.co_name)
        if frame.f_code.co_name=='__init__' and any(x in f.replace('\\','/').lower() for x in ['/pymongo/','/motor/']) and any(q.endswith(x+'.__init__') for x in ['MongoClient','AsyncMongoClient','AgnosticClient']):
            attempts.append('real_client_constructor');raise RuntimeError('OFFLINE_DENY_client_constructor')
        if f.endswith('.py') and f not in seen_source_files and os.path.normcase(f).startswith(SOURCE_PREFIX):
            seen_source_files.add(f)
            p=Path(f).resolve()
            if p.is_relative_to(BACKEND): loaded[str(p.relative_to(BACKEND))]=hashlib.sha256(p.read_bytes()).hexdigest()
    return trace_source
def framework_pair():
    f=sys._getframe(2)
    for _ in range(20):
        if f is None:return False
        if f.f_code.co_name in {'socketpair','_fallback_socketpair'} and Path(f.f_code.co_filename).resolve()==SOCKET_FILE:return True
        f=f.f_back
    return False
def audit(event,args):
    if event=='open':
        p=args[0]
        if isinstance(p,(str,bytes,os.PathLike)):
            s=os.fsdecode(p)
            if Path(s).name.lower()=='.env' or Path(s).name.lower().startswith('.env.'):
                attempts.append('dotenv_file');raise RuntimeError('OFFLINE_DENY_dotenv_file')
            flags=args[2] if len(args)>2 else 0
            if flags and flags&(os.O_WRONLY|os.O_RDWR|os.O_CREAT|os.O_TRUNC|os.O_APPEND):
                if os.path.normcase(os.path.normpath(s)) not in {os.path.normcase(os.path.normpath(os.devnull)), os.path.normcase(r'\\.\nul')} and not inside(Path(s).resolve()):
                    attempts.append('outside_write');raise RuntimeError('OFFLINE_DENY_outside_write')
    if event=='import' and str(args[0]).split('.')[0]=='dotenv':
        attempts.append('dotenv_import');raise RuntimeError('OFFLINE_DENY_dotenv_import')
    if event.startswith(('subprocess.','os.system','os.exec','os.spawn','os.fork')):
        attempts.append('process');raise RuntimeError('OFFLINE_DENY_process')
    if event.startswith('socket.') and event not in {'socket.__new__','socket.gethostname'}:
        if event in {'socket.bind','socket.connect'} and framework_pair():
            addr=args[1] if len(args)>1 else None
            if isinstance(addr,tuple) and addr[0] in {'127.0.0.1','::1'} and len(framework)<512:
                framework.append(event);return
        attempts.append(event);raise RuntimeError('OFFLINE_DENY_network')
sys.addaudithook(audit);sys.setprofile(trace_source)
# Explicit namespace parents avoid application startup; leaf source modules are unmodified exact-B copies.
for name in ['mezan_mcp','snapchat_v2']:
    mod=types.ModuleType(name);mod.__path__=[str(BACKEND/name)];sys.modules[name]=mod
sys.path.insert(0,str(BACKEND))
result={'namespace_parents_only':['mezan_mcp','snapchat_v2'],'full_backend_startup_claim':False,'nodes':NODES,'source_root':str(BACKEND),'python':sys.version,'executable':sys.executable,'distribution_metadata':{k:importlib.metadata.version(k) for k in ['pytest','pytest-asyncio','pymongo']}}
try:
    import pytest
    rc=pytest.main(['--noconftest','-p','no:cacheprovider','-p','pytest_asyncio.plugin','--strict-markers','--basetemp',str(RUN/'tmp'),'--junitxml',str(RUN/'pytest.xml'),'-q',*NODES])
    result['pytest_exit']=int(rc)
except BaseException as e:
    result.update(harness_exception_type=type(e).__name__,harness_exception=str(e));rc=3
finally:
    sys.setprofile(oldprofile)
    result.update(elapsed_seconds=time.monotonic()-started,forbidden_attempts=attempts,framework_loop_events=framework,source_exec_hashes=loaded,profile_restored=sys.getprofile() is oldprofile)
    (RUN/'RESULT.json').write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')
raise SystemExit(rc)
