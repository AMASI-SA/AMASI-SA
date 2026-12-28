from pathlib import Path,PurePosixPath
import argparse,json,hashlib,zipfile,datetime,os,stat
parser=argparse.ArgumentParser()
parser.add_argument("--launcher",required=True)
args=parser.parse_args()
launcher=Path(args.launcher).resolve()
assert launcher.parent==Path("/tmp").resolve() and launcher.name.startswith("amasi-a5e9d8-launch-")
assert (launcher/"exit").read_text().strip()=="0"
completion=json.loads((launcher/"COMPLETION.json").read_bytes())
launch=json.loads((launcher/"LAUNCH.json").read_bytes())
assert completion["exit_code"]==0 and completion["argv"]==launch["argv"]
assert "e9d8b1b3e9d399d006d64559496d56ab0068e487" in launch["argv"]
assert "7893bd5328ae004617b9ee33ba721feda57ba447" in launch["argv"]
streams={}
for name in ["native.stdout","native.stderr"]:
 source=launcher/name
 assert source.is_file() and not source.is_symlink()
 raw=source.read_bytes()
 receipt=completion[name]
 assert len(raw)==receipt["bytes"] and hashlib.sha256(raw).hexdigest()==receipt["sha256"],name
 streams[name]=raw
stdout=streams["native.stdout"]
records=[json.loads(line) for line in stdout.decode().splitlines() if line.startswith("{")]
final=records[-1]
assert final["result"]=="ISOLATED_LINUX_BUILD_PACKAGE_REHEARSAL_PASSED_NOT_DEPLOYMENT"
root=Path(final["evidence_root"]).resolve()
assert root.parent==Path("/tmp").resolve() and root.name.startswith("amasi-v5-linux-rehearsal-")
sha=lambda b:hashlib.sha256(b).hexdigest()
manifest_raw=(root/"MANIFEST.json").read_bytes()
assert len(manifest_raw)==final["manifest"]["bytes"] and sha(manifest_raw)==final["manifest"]["sha256"]
manifest=json.loads(manifest_raw)
assert manifest["owned_root"]==str(root)
result=json.loads((root/"RESULT.json").read_bytes())
assert result["result"]==final["result"] and result["A"]=="7893bd5328ae004617b9ee33ba721feda57ba447" and result["J"]=="465bbdf65f34fec318e53338edc4eeaac5a3c1e9" and result["B"]=="e9d8b1b3e9d399d006d64559496d56ab0068e487" and result["RG"]=="rg5-e41739cca2f0e8ce7c8e07043bd92a5609aba3a1c462d37f8623b3f32a36c11e"
assert result["financial_provider_model_calls"] is False and result["lease_publish_operations"] is False
files={"native/MANIFEST.json":manifest_raw}
for row in manifest["files"]:
 rel=PurePosixPath(row["path"])
 assert not rel.is_absolute() and ".." not in rel.parts
 source=root.joinpath(*rel.parts)
 assert source.resolve().is_relative_to(root) and source.is_file() and not source.is_symlink()
 raw=source.read_bytes();assert len(raw)==row["bytes"] and sha(raw)==row["sha256"],row["path"]
 name="native/"+rel.as_posix();assert name not in files;files[name]=raw
launcher_names=["LAUNCH.json","INPUTS.json","COMPLETION.json","exit","native.stdout","native.stderr","monitor.py","monitor.stdout","monitor.stderr","RUNTIME-FILES-MANIFEST.json","BOOTSTRAP.py","PREFLIGHT.json","PREFLIGHT-COMMANDS.json"]
preflight_commands=json.loads((launcher/"PREFLIGHT-COMMANDS.json").read_bytes())
for command in preflight_commands:
 assert command["exit_code"]==0
 for stream in ["stdout","stderr"]:
  row=command[stream]
  rel=PurePosixPath(row["path"])
  assert not rel.is_absolute() and ".." not in rel.parts
  original=launcher.joinpath(*rel.parts)
  assert original.resolve().is_relative_to(launcher) and original.is_file() and not original.is_symlink()
  raw=original.read_bytes()
  assert len(raw)==row["bytes"] and sha(raw)==row["sha256"]
  launcher_names.append(row["path"])
for name in launcher_names:
 source=launcher/name;assert source.is_file() and not source.is_symlink();files["launcher/"+name]=source.read_bytes()
assert sha(files["launcher/BOOTSTRAP.py"])=="adc55d0603da3c6f9aa9f55b9d6c687c4102b0ed243a66916aedcc31d7e69216"
rows=[{"path":name,"bytes":len(raw),"sha256":sha(raw)} for name,raw in sorted(files.items())]
capture={"captured_utc":datetime.datetime.now(datetime.timezone.utc).isoformat(),"source_A5":result["A"],"source_base_D465":result["J"],"B":result["B"],"runtime_release_id":result["RG"],"original_native_manifest_rows_verified":len(manifest["files"]),"launcher":str(launcher),"evidence_root":str(root),"files":rows,"previous_PR2607_original_verify_custody_commit":"6349b8186a2da9c42ef3451c493a36b8f5497418","current_original_preflight_status_retained":True,"scope":"ORIGINAL_NATIVE_RAW_CAPTURE_ONLY_NOT_DEPLOYMENT_OR_LIVE_ACCEPTANCE"}
archive=root/"NATIVE-A5-E9D8-RAW-01.zip"
assert not archive.exists(),"Preserve existing archive; inspect it before any successor capture."
with zipfile.ZipFile(archive,"x",zipfile.ZIP_DEFLATED,compresslevel=6) as z:
 for name,raw in sorted(files.items()):z.writestr(name,raw)
 z.writestr("CAPTURE-MANIFEST.json",json.dumps(capture,indent=2)+chr(10))
with zipfile.ZipFile(archive) as z:
 assert z.testzip() is None and len(z.namelist())==len(rows)+1
 for row in rows:
  raw=z.read(row["path"]);assert len(raw)==row["bytes"] and sha(raw)==row["sha256"]
raw=archive.read_bytes()
print("A5_E9D8_ARCHIVE_PATH",archive)
print("A5_E9D8_ARCHIVE_BYTES",len(raw))
print("A5_E9D8_ARCHIVE_SHA256",sha(raw))
print("A5_E9D8_ARCHIVE_MEMBERS",len(rows)+1)
print("A5_E9D8_ORIGINAL_NATIVE_ROWS",len(manifest["files"]))
