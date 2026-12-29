from pathlib import Path
import hashlib,json,subprocess,sys,time
ROOT=Path(__file__).resolve().parent
program=ROOT/'RESUME-INTENT-B0D0-01.py'
assert hashlib.sha256(program.read_bytes()).hexdigest()=='e331fa7ee99d40f9dbfc96c319dfe0c69bf9189303751e98ff0fed0467e9b91e'
assert hashlib.sha256((ROOT/'RESUMPTION-READY-01.json').read_bytes()).hexdigest()=='074a07b8db1ac716fb2d3dc7c838037084103e88c360137e1d630be626ad8eee'
decision=json.loads((ROOT/'ROOT-START-DECISION-01.json').read_bytes())
assert decision['state']=='ROOT_AUTHORIZES_ONE_DISTINCT_RESUMPTION_AFTER_REMOTE_CHECKPOINT_READBACK_AND_LEDGER'
for name in ['OPERATOR-01.stdout','OPERATOR-01.stderr','OPERATOR-01-RESULT.json','FREEZE-COMMANDS.json','ROOT-FROZEN-B-INPUTS.json']:
 assert not (ROOT/name).exists(),name
started=time.monotonic()
with (ROOT/'OPERATOR-01.stdout').open('xb') as out,(ROOT/'OPERATOR-01.stderr').open('xb') as err:
 p=subprocess.run([sys.executable,'-B',str(program)],stdout=out,stderr=err)
result={'state':'ORIGINAL_DISTINCT_RESUMPTION_COMPLETED','exit_code':p.returncode,'elapsed_seconds':time.monotonic()-started,'program_sha256':hashlib.sha256(program.read_bytes()).hexdigest(),'streams':{}}
for name in ['OPERATOR-01.stdout','OPERATOR-01.stderr']:
 b=(ROOT/name).read_bytes();result['streams'][name]={'bytes':len(b),'sha256':hashlib.sha256(b).hexdigest()}
(ROOT/'OPERATOR-01-RESULT.json').write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8',newline='\n')
print(json.dumps(result))
raise SystemExit(p.returncode)
