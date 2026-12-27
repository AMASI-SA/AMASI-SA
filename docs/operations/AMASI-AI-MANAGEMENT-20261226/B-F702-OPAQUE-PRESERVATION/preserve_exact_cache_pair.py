"""Preserve only the two pinned files as UNTRUSTED DATA, never approved code.

This is separate from frozen v1/classification. Original source/build validators
remain mandatory. No root/hash/identity/admission-override CLI options exist.
"""
import sys
sys.dont_write_bytecode=True
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import stat
import subprocess
import tempfile
import uuid

ROOT=Path('/app')
M='2364c6186b9d7c78938e2db895b367c15964e496'
TREE='645a3fb1ba3eecf6e001738466a93023f0b87b7d'
BRANCH='hotfix/prod-snap-meta-final'
V1_SHA='18570dd4f5022dbd74be83e919cee084c7ce12f41d835253a45496680d27aa7a'
CACHE='backend/__pycache__'
CONTROL='.amasi-f702-release-2364c618'
PURPOSE='PRESERVE_EXACT_PAIR_AS_UNTRUSTED_DATA_NOT_DERIVATION_OR_SOURCE_ACCEPTANCE'
PINS={
    'frontend_build_identity.cpython-311.pyc':{'sha256':'489ba93d9df88a1e4f9a7e703f5ab838f93cf60e5f6f60fe10b7eee45361b67b','bytes':39622},
    'release_protocol_v5.cpython-311.pyc':{'sha256':'c1c09df55f54c1692c24af99f4001907d6717ff06f72b95c21ec58209962143d','bytes':80941},
}
SOURCES={
    'backend/frontend_build_identity.py':'7896dfa2c9b4fea8c426b47c5b75e331380c0a4a3f947028aa4f5afa101f9d87',
    'backend/release_protocol_v5.py':'1961ac18a5363ec425ceec4f98f96f611d378b09e19380d4756bd6776987d8ef',
    'scripts/production_release_guard.py':'4e56f1f60f5f79931658b8f95a0aeb2269471025ca84f7e5b651cd284806349a',
}


def need(value,why):
    if not value:raise RuntimeError(why)


def load_v1(path):
    need(not path.is_symlink() and stat.S_ISREG(path.lstat().st_mode),'v1 must be a regular source file')
    raw=path.read_bytes()
    need(hashlib.sha256(raw).hexdigest()==V1_SHA,'v1 source SHA differs')
    namespace={'__name__':'frozen_v1_metadata_primitives','__file__':str(path)}
    # Execute only the hash-authenticated reviewed .py buffer, not an import
    # loader or any existing helper/application .pyc. Never modify this namespace.
    exec(compile(raw,str(path),'exec',dont_inherit=True),namespace)
    need(set(namespace['FILES'])==set(PINS),'v1 fixed pair differs')
    return namespace


def owned(path,v):
    row=v['meta'](path)
    if os.name=='posix':
        need(row['uid']==os.geteuid() and not row['mode']&0o022,'path not owned or writable by group/others: '+str(path))
    return row


def source_only_status(root):
    parent=Path(tempfile.mkdtemp(prefix='amasi-status-source-',dir='/tmp' if os.name=='posix' else None))
    prefix=parent/('never-created-'+uuid.uuid4().hex)
    need(parent==parent.resolve() and not os.path.lexists(prefix),'status prefix is not fresh')
    if os.name=='posix':
        info=parent.lstat()
        need(info.st_uid==os.geteuid() and stat.S_IMODE(info.st_mode)==0o700,'status temporary parent is not private')
    argv=[sys.executable,'-B','-X','pycache_prefix='+str(prefix),'scripts/production_release_guard.py','status']
    done=subprocess.run(argv,cwd=root,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=30)
    need(done.returncode==0,'original source-only status failed')
    status=json.loads(done.stdout)
    need(isinstance(status,dict) and set(status)=={'active'} and status['active'] is False,'original guard is not unequivocally inactive')
    need(not os.path.lexists(prefix),'source-only status unexpectedly created cache prefix')
    return {'argv':argv,'status':status,'exit':done.returncode,'private_parent':str(parent),
            'prefix_nonexistent_before_and_after':True,'stderr_sha256':hashlib.sha256(done.stderr).hexdigest(),
            'environment_or_service_changed':False}


def gate(root,v):
    v['real_root'](root)
    for path in [root,root/'backend',root/'scripts']:owned(path,v)
    run=v['run'];raw=v['run_bytes']
    for args,expected in [
        (('rev-parse','--show-toplevel'),str(root)),(('rev-parse','HEAD'),M),
        (('rev-parse','HEAD^{tree}'),TREE),(('branch','--show-current'),BRANCH),
        (('status','--porcelain=v1','--untracked-files=no'),''),
    ]:need(run(root,'git','--no-optional-locks',*args)==expected,'Git source/clean/root fence differs: '+str(args))
    proof={}
    for relative,digest in SOURCES.items():
        path=root/relative
        info=path.lstat();owned(path,v)
        need(stat.S_ISREG(info.st_mode) and not info.st_mode&stat.S_IXUSR,'source is not Gitmode100644')
        data=path.read_bytes()
        need(hashlib.sha256(data).hexdigest()==digest and data==raw(root,'git','--no-optional-locks','show','HEAD:'+relative),'actual source differs from pinned M/Git')
        mode=run(root,'git','--no-optional-locks','ls-files','--stage','--',relative).split(' ',1)[0]
        need(mode=='100644','source index mode differs')
        proof[relative]={'sha256':digest,'mode':'100644','bytes':len(data)}
    # No app file/directory has been written by this wrapper before this call.
    status=source_only_status(root)
    return {'M':M,'tree':TREE,'branch':BRANCH,'source_proof':proof,'source_only_original_status':status}


def layout(root,v):
    v['real_root'](root)
    found=[]
    def walk_error(error):raise error
    for scope in ('backend','frontend','scripts','.github'):
        base=root/scope
        v['meta'](base)
        need(stat.S_ISDIR(base.lstat().st_mode),'scope is not a directory')
        for directory,dirs,files in os.walk(base,followlinks=False,onerror=walk_error):
            for name in list(dirs):
                p=Path(directory)/name
                need(not p.is_symlink(),'symlink directory refused')
                if name=='__pycache__':found.append(p.relative_to(root).as_posix());dirs.remove(name)
            for name in files:
                need(not (Path(directory)/name).is_symlink(),'symlink file refused')
                need(not name.lower().endswith(('.pyc','.pyo')),'loose bytecode refused')
    return found


def pinned_manifest(root,v,pins):
    need(layout(root,v)==[CACHE],'not the single fixed cache directory')
    for path in [root,root/'backend',root/CACHE,*[root/CACHE/name for name in pins]]:owned(path,v)
    manifest=v['cache_manifest'](root/CACHE)
    need(set(manifest['files'])==set(pins),'pair differs')
    for name,pin in pins.items():
        row=manifest['files'][name]
        need(row['sha256']==pin['sha256'],'exact data SHA differs: '+name)
        need(pin['bytes'] is None or row['size']==pin['bytes'],'pinned data size differs')
    return manifest


def inventory(root,v,pins,context):
    before=pinned_manifest(root,v,pins)
    control=root/CONTROL
    if not control.exists():control.mkdir(mode=0o700)
    v['safe_control'](control)
    session=control/('exact-untrusted-'+uuid.uuid4().hex)
    session.mkdir(mode=0o700)
    need(session.stat().st_dev==before['directory']['device'],'quarantine is not same filesystem')
    plan={'purpose':PURPOSE,'root':str(root),'M':M,'tree':TREE,'session':session.name,'cache':CACHE,'v1_sha256':V1_SHA,
          'pins':pins,'before':before,'context':context,'atime_ctime_observations':v['observed_times'](root/CACHE)}
    sha=v['write_new'](session/'plan.json',plan)
    with (session/'UNTRUSTED-DATA.txt').open('x',encoding='utf-8') as guide:
        guide.write('DATA PRESERVATION ONLY. No derivation, code safety or source acceptance is asserted.\nNever import/unmarshal/execute these files. Do not restore into an import tree without separate reviewed authorization.\nOriginal full yarn build/manifests/guard remain unchanged and required. No delete, overwrite, merge or auto-rollback.\n')
    return {'outcome':'EXACT_UNTRUSTED_PAIR_INVENTORIED_NO_MOVE','plan':str(session/'plan.json'),'plan_sha256':sha,'purpose':PURPOSE}


def preserve(root,v,pins,context,plan_path,reviewed_sha,recheck):
    need(len(reviewed_sha)==64 and all(c in '0123456789abcdef' for c in reviewed_sha),'invalid reviewed SHA')
    v['real_root'](root)
    session=plan_path.parent
    need(plan_path.name=='plan.json' and session.parent==root/CONTROL and session.name.startswith('exact-untrusted-'),'plan path differs')
    need(len(session.name)==len('exact-untrusted-')+32 and all(c in '0123456789abcdef' for c in session.name[len('exact-untrusted-'):]),'session name differs')
    v['safe_control'](session.parent);owned(session,v)
    need(session==session.resolve() and not plan_path.is_symlink(),'plan path escapes/symlink')
    raw=plan_path.read_bytes()
    need(len(raw)<=65536 and hashlib.sha256(raw).hexdigest()==reviewed_sha,'plan not reviewed bytes')
    plan=json.loads(raw)
    need(set(plan)=={'purpose','root','M','tree','session','cache','v1_sha256','pins','before','context','atime_ctime_observations'},'plan fields differ')
    need((plan['purpose'],plan['root'],plan['M'],plan['tree'],plan['session'],plan['cache'],plan['v1_sha256'])==
         (PURPOSE,str(root),M,TREE,session.name,CACHE,V1_SHA) and plan['pins']==pins,'plan target/pins differ')
    for key in ('M','tree','branch','source_proof'):need(plan['context'][key]==context[key],'source context changed')
    need(pinned_manifest(root,v,pins)==plan['before'],'pair metadata/bytes changed')
    need(set(p.name for p in session.iterdir())=={'plan.json','UNTRUSTED-DATA.txt'},'private namespace collision')
    if os.name=='posix':need(stat.S_IMODE(session.lstat().st_mode)==0o700,'session not private')
    destination=session/'untrusted-cache-data'
    need(not os.path.lexists(destination) and session.stat().st_dev==plan['before']['directory']['device'],'destination exists/different filesystem')
    moved=False
    with (session/'journal.jsonl').open('x',encoding='utf-8') as journal:
        def note(event,**fields):
            journal.write(json.dumps({'event':event,**fields},sort_keys=True)+'\n');journal.flush();os.fsync(journal.fileno())
        try:
            note('preservation_intended',purpose=PURPOSE,before=plan['before'],status=context['source_only_original_status'])
            v['safe_control'](session.parent)
            need(not os.path.lexists(destination),'destination appeared')
            need(pinned_manifest(root,v,pins)==plan['before'],'pair changed immediately before rename')
            os.rename(root/CACHE,destination);moved=True
            note('moved_as_untrusted_data',destination=str(destination))
            after=v['cache_manifest'](destination)
            need(after==plan['before'],'post-move stable metadata/hash differs')
            receipt=recheck()
            remaining=layout(root,v)
            result={'outcome':'EXACT_PAIR_PRESERVED_AS_UNTRUSTED_DATA','moved':True,'purpose':PURPOSE,
                    'derivation_or_code_acceptance_asserted':False,'cache_scan_clean':not remaining,'remaining_cache_paths':remaining,
                    'destination':str(destination),'after':after,'stable_metadata_and_hashes_preserved':True,
                    'atime_ctime_observations':v['observed_times'](destination),'atime_ctime_preservation_claim':False,
                    'source_only_status_after':receipt,'original_full_build_and_manifests_still_required':True}
            note('preserved',cache_scan_clean=not remaining)
        except Exception as error:
            result={'outcome':'PARTIAL_PRESERVATION_STOP_INSPECT_JOURNAL','moved':moved,'purpose':PURPOSE,
                    'source_exists':os.path.lexists(root/CACHE),'destination_exists':os.path.lexists(destination),
                    'error_type':type(error).__name__,'error':str(error),'automatic_rollback':False,'code_acceptance_asserted':False}
            note('failure',**result)
    v['write_new'](session/'after.json',result)
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--v1',type=Path,required=True,help='exact SHA-authenticated frozen helper source')
    sub=parser.add_subparsers(dest='command',required=True)
    sub.add_parser('inventory')
    p=sub.add_parser('preserve');p.add_argument('--plan',type=Path,required=True);p.add_argument('--plan-sha256',required=True)
    args=parser.parse_args()
    need(sys.implementation.name=='cpython' and sys.version_info[:3]==(3,11,18) and platform.system()=='Linux','production CLI requires observed Linux CPython3.11.18')
    v=load_v1(args.v1)
    context=gate(ROOT,v)
    result=inventory(ROOT,v,PINS,context) if args.command=='inventory' else preserve(ROOT,v,PINS,context,args.plan,args.plan_sha256,lambda:gate(ROOT,v))
    print(json.dumps(result,sort_keys=True))
    return 0 if result.get('outcome')=='EXACT_UNTRUSTED_PAIR_INVENTORIED_NO_MOVE' or result.get('cache_scan_clean') is True else 3


if __name__=='__main__':
    try:raise SystemExit(main())
    except Exception as error:
        print(json.dumps({'outcome':'STOP_INSPECT_ANY_SESSION_JOURNAL','error':str(error),'code_acceptance_asserted':False}))
        raise SystemExit(2)
