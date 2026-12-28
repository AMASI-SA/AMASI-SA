from pathlib import Path,PurePosixPath
import argparse,json,hashlib,zipfile,datetime,os,stat
parser=argparse.ArgumentParser()
parser.add_argument("--launcher",required=True)
args=parser.parse_args()
launcher=Path(args.launcher).resolve()
assert launcher.parent==Path("/tmp").resolve() and launcher.name.startswith("amasi-a23b8cc-launch-")
assert (launcher/"exit").read_text().strip()=="0"
completion=json.loads((launcher/"COMPLETION.json").read_bytes())
launch=json.loads((launcher/"LAUNCH.json").read_bytes())
assert completion["exit_code"]==0 and completion["argv"]==launch["argv"]
assert "8cc3bf068ae6eda9285c3d2f63b57e0ee6f00a2e" in launch["argv"]
assert "a23f7b54e111e43ca751a4fa88ba265ffd0f381a" in launch["argv"]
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
assert result["result"]==final["result"] and result["A"]=="a23f7b54e111e43ca751a4fa88ba265ffd0f381a" and result["J"]=="ec1c0e62de825a292f2e156717ec5b3f61449630" and result["B"]=="8cc3bf068ae6eda9285c3d2f63b57e0ee6f00a2e" and result["RG"]=="rg5-e12e0ceebe007455d889c1c5efa61e5a5946c9b315cf775d26504828fc2f2a05"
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
assert sha(files["launcher/BOOTSTRAP.py"])=="3028742c0904049fc5575d8b51dec77e7d18a298a871f68910c4ba1a48267f1e"
rows=[{"path":name,"bytes":len(raw),"sha256":sha(raw)} for name,raw in sorted(files.items())]
capture={"captured_utc":datetime.datetime.now(datetime.timezone.utc).isoformat(),"source_A23":result["A"],"source_base_EC1":result["J"],"B":result["B"],"runtime_release_id":result["RG"],"original_native_manifest_rows_verified":len(manifest["files"]),"launcher":str(launcher),"evidence_root":str(root),"files":rows,"previous_PR2607_original_verify_custody_commit":"6349b8186a2da9c42ef3451c493a36b8f5497418","current_original_preflight_status_retained":True,"scope":"ORIGINAL_NATIVE_RAW_CAPTURE_ONLY_NOT_DEPLOYMENT_OR_LIVE_ACCEPTANCE"}
archive=root/"NATIVE-A23-B8CC3-RAW-01.zip"
assert not archive.exists(),"Preserve existing archive; inspect it before any successor capture."
with zipfile.ZipFile(archive,"x",zipfile.ZIP_DEFLATED,compresslevel=6) as z:
 for name,raw in sorted(files.items()):z.writestr(name,raw)
 z.writestr("CAPTURE-MANIFEST.json",json.dumps(capture,indent=2)+chr(10))
with zipfile.ZipFile(archive) as z:
 assert z.testzip() is None and len(z.namelist())==len(rows)+1
 for row in rows:
  raw=z.read(row["path"]);assert len(raw)==row["bytes"] and sha(raw)==row["sha256"]
raw=archive.read_bytes()
print("A6_A9C_ARCHIVE_PATH",archive)
print("A6_A9C_ARCHIVE_BYTES",len(raw))
print("A6_A9C_ARCHIVE_SHA256",sha(raw))
print("A6_A9C_ARCHIVE_MEMBERS",len(rows)+1)
print("A6_A9C_ORIGINAL_NATIVE_ROWS",len(manifest["files"]))
