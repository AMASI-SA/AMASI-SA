"""One native M validator control on our own generated timestamp-pyc only.

Run in a fresh CPython3.11 process with -I -S -B and an unused absolute
-Xpycache_prefix. Reads Git/verified .py from --repo; writes only a UUID/tmp
fixture. Never imports/unmarshals/executes any application .pyc; never calls a
guard, service, DB, provider, move or cleanup. Exit1 means the original validator
rejected this trusted py_compile fixture; exit2 is an inconclusive setup error.
"""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import platform
import py_compile
import stat
import subprocess
import sys
import uuid

M='2364c6186b9d7c78938e2db895b367c15964e496'
TREE='645a3fb1ba3eecf6e001738466a93023f0b87b7d'
SOURCES={
 'release_protocol_v5.py':'1961ac18a5363ec425ceec4f98f96f611d378b09e19380d4756bd6776987d8ef',
 'frontend_build_identity.py':'7896dfa2c9b4fea8c426b47c5b75e331380c0a4a3f947028aa4f5afa101f9d87',
}
FIXTURE=b'# local UUID fixture only\nVALUE = 42\n'
def sha(packet):return hashlib.sha256(packet).hexdigest()
def need(value,message):
 if not value:raise RuntimeError(message)
def git(repo,*args):return subprocess.check_output(['git','-C',str(repo),*args],stderr=subprocess.PIPE)
def trusted_module(name,path):
 need(name not in sys.modules,'module already loaded before trusted source: '+name)
 spec=importlib.util.spec_from_file_location(name,path)
 module=importlib.util.module_from_spec(spec);sys.modules[name]=module
 spec.loader.exec_module(module)
 need(Path(module.__file__).resolve()==path,'unexpected source module path')
 return module
def main():
 parser=argparse.ArgumentParser();parser.add_argument('--repo',default='/app');args=parser.parse_args()
 repo=Path(args.repo)
 result={'kind':'original_M_native311_generated_fixture_only','M':M,'tree':TREE,
  'interpreter':sys.version,'implementation':platform.python_implementation(),
  'flags':{'isolated':bool(sys.flags.isolated),'no_site':bool(sys.flags.no_site),
   'dont_write_bytecode':bool(sys.dont_write_bytecode),'optimize':sys.flags.optimize},
  'actual_application_cache_opened_imported_unmarshaled_or_executed':False,
  'guard_service_lease_move_or_publish':False}
 try:
  need(os.name=='posix'and platform.python_implementation()=='CPython'and sys.version_info[:2]==(3,11),'requires native POSIX CPython3.11')
  need(sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode and sys.flags.optimize==0,'requires -I -S -B without -O')
  need(sys.pycache_prefix is not None,'requires explicit unused -Xpycache_prefix')
  prefix=Path(sys.pycache_prefix)
  need(prefix.is_absolute()and not prefix.exists(),'pycache prefix must be absolute and not exist')
  need(repo.is_absolute()and repo.resolve(strict=True)==repo,'repo must be real canonical absolute path')
  need(not prefix.is_relative_to(repo),'prefix must be outside repo')
  need(git(repo,'rev-parse','HEAD').decode().strip()==M,'HEAD differs from M')
  need(git(repo,'rev-parse','HEAD^{tree}').decode().strip()==TREE,'tree differs from reviewed B')
  need(git(repo,'branch','--show-current').decode().strip()=='hotfix/prod-snap-meta-final','not production branch')
  need(not git(repo,'status','--porcelain=v1','--untracked-files=no').strip(),'tracked worktree is dirty')
  need(not any(n in sys.modules for n in ('server','release_identity','release_protocol_v5','frontend_build_identity')),'application module unexpectedly preloaded')
  raw={}
  for name,expected in SOURCES.items():
   packet=git(repo,'show',M+':backend/'+name)
   need(sha(packet)==expected,'Git source SHA differs: '+name)
   actual=repo/'backend'/name
   need(not actual.is_symlink()and stat.S_ISREG(actual.lstat().st_mode),'unsafe tracked source')
   need(actual.read_bytes()==packet,'actual tracked source differs from Git')
   raw[name]=packet
  root=Path('/tmp')/('amasi-original-M311-'+uuid.uuid4().hex)
  root.mkdir(mode=0o700);trusted=root/'trusted-source';trusted.mkdir(mode=0o700)
  need(not root.is_relative_to(repo),'fixture must be outside repo')
  for name,packet in raw.items():
   target=trusted/name;target.write_bytes(packet);target.chmod(0o644)
  # Only trusted Git-source copies can satisfy these imports. Global fresh
  # prefix plus -B prevents even a read of an application cache path.
  frontend=trusted_module('frontend_build_identity',trusted/'frontend_build_identity.py')
  native=trusted_module('native_M_release_protocol',trusted/'release_protocol_v5.py')
  need(not prefix.exists(),'unexpected global bytecode writes during source loading')
  package=root/'fixture'/'backend';package.mkdir(parents=True,mode=0o700)
  source=package/'frontend_build_identity.py';source.write_bytes(FIXTURE);source.chmod(0o644)
  os.utime(source,ns=(1700000000000000000,1700000000000000000))
  cache=package/'__pycache__';cache.mkdir(mode=0o700)
  target=cache/('frontend_build_identity.'+sys.implementation.cache_tag+'.pyc')
  py_compile.compile(str(source),cfile=str(target),dfile=str(source.resolve()),doraise=True,
   optimize=0,invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)
  target.chmod(0o600)
  packet=target.read_bytes()
  need(packet[:4]==importlib.util.MAGIC_NUMBER,'fixture magic mismatch')
  need(int.from_bytes(packet[4:8],'little')==0,'fixture is not timestamp-pyc')
  need(int.from_bytes(packet[8:12],'little')==1700000000,'fixture header mtime mismatch')
  need(int.from_bytes(packet[12:16],'little')==len(FIXTURE),'fixture source-size mismatch')
  # No extra recompile/expected-body derivation before this decisive call.
  accepted=True;error=None
  try:native._validate_derived_bytecode_directory(cache,label='independent native M311 fixture')
  except native.ReleaseProtocolV5Error as exc:accepted=False;error={'class':type(exc).__name__,'message':str(exc)}
  need(target.read_bytes()==packet and source.read_bytes()==FIXTURE,'fixture changed during native validation')
  need(not prefix.exists(),'global prefix unexpectedly materialized')
  need(not git(repo,'status','--porcelain=v1','--untracked-files=no').strip(),'tracked source changed')
  result.update({'source_SHA256':SOURCES,'trusted_source_modules':{'protocol':native.__file__,'frontend':frontend.__file__},
   'fixture_root':str(root),'fixture_source':str(source),'fixture_utf8':FIXTURE.decode(),
   'fixture_source_SHA256':sha(FIXTURE),'fixture_cache':str(target),'fixture_cache_SHA256':sha(packet),
   'fixture_cache_bytes':len(packet),'fixture_header_hex':packet[:16].hex(),
   'cache_tag':sys.implementation.cache_tag,'mtime':1700000000,'optimize':0,'invalidation':'TIMESTAMP',
   'original_validator_accepted_trusted_fixture':accepted,'original_validator_error':error,
   'prefix_still_absent':True,'fixture_retained_not_removed':True,
   'verdict':'PASS_CONTROL_ACCEPTED'if accepted else'FAIL_ORIGINAL_VALIDATOR_REJECTED_HEALTHY_NATIVE_FIXTURE'})
  print(json.dumps(result,sort_keys=True,indent=2));return 0 if accepted else 1
 except Exception as exc:
  result.update({'verdict':'INCONCLUSIVE_SETUP_ERROR','error_class':type(exc).__name__,'error':str(exc)})
  print(json.dumps(result,sort_keys=True,indent=2));return 2
if __name__=='__main__':raise SystemExit(main())
