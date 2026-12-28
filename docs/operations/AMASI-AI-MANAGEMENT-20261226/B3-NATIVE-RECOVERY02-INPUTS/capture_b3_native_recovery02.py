from pathlib import Path,PurePosixPath
import argparse,json,hashlib,zipfile,datetime,os,stat
parser=argparse.ArgumentParser()
parser.add_argument("--launcher",required=True)
args=parser.parse_args()
launcher=Path(args.launcher).resolve()
assert launcher.parent==Path("/tmp").resolve() and launcher.name.startswith("amasi-b3fca5-launch-")
assert (launcher/"exit").read_text().strip()=="0"
completion=json.loads((launcher/"COMPLETION.json").read_bytes())
launch=json.loads((launcher/"LAUNCH.json").read_bytes())
assert completion["exit_code"]==0 and completion["argv"]==launch["argv"]
assert "fca5c691189f9c5e70117a56cd1122a1452320dd" in launch["argv"]
assert "e460a10f014370d74519b512d5fa9bdb356e8c12" in launch["argv"]
stdout=(launcher/"native.stdout").read_bytes()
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
assert result["result"]==final["result"] and result["A"]=="e460a10f014370d74519b512d5fa9bdb356e8c12" and result["J"]=="8b5569ae2e08ea9294215f5b9b6843aee44ed5a8" and result["B"]=="fca5c691189f9c5e70117a56cd1122a1452320dd" and result["RG"]=="rg5-6110c624e84245b116a4c4950eb128e6ae5ac012cffa480220561cb4c8ccd124"
assert result["financial_provider_model_calls"] is False and result["lease_publish_operations"] is False
files={"native/MANIFEST.json":manifest_raw}
for row in manifest["files"]:
 rel=PurePosixPath(row["path"])
 assert not rel.is_absolute() and ".." not in rel.parts
 source=root.joinpath(*rel.parts)
 assert source.resolve().is_relative_to(root) and source.is_file() and not source.is_symlink()
 raw=source.read_bytes();assert len(raw)==row["bytes"] and sha(raw)==row["sha256"],row["path"]
 name="native/"+rel.as_posix();assert name not in files;files[name]=raw
launcher_names=["LAUNCH.json","INPUTS.json","COMPLETION.json","exit","native.stdout","native.stderr","monitor.py","monitor.stdout","monitor.stderr","RUNTIME-FILES-MANIFEST.json","BOOTSTRAP.py","PREFLIGHT.json","PRIOR-UI-OBSERVATION.json","OWNER-RECEIPTS-QUALIFICATION.json","OPERATOR.py"]
for name in launcher_names:
 source=launcher/name;assert source.is_file() and not source.is_symlink();files["launcher/"+name]=source.read_bytes()
assert sha(files["launcher/BOOTSTRAP.py"])=="87fdb7cb56a2ff4bdd721c27daf4280211035cdcba464935c05ed2c000afb7aa"
rows=[{"path":name,"bytes":len(raw),"sha256":sha(raw)} for name,raw in sorted(files.items())]
capture={"captured_utc":datetime.datetime.now(datetime.timezone.utc).isoformat(),"source_A3":result["A"],"source_J":result["J"],"B3":result["B"],"runtime_release_id":result["RG"],"original_native_manifest_rows_verified":len(manifest["files"]),"launcher":str(launcher),"evidence_root":str(root),"files":rows,"owner_original_verify_raw_retained":False,"prior_owner_proof":"QUALIFIED_PINNED_UI_OBSERVATION_ONLY","scope":"ORIGINAL_NATIVE_RAW_CAPTURE_ONLY_NOT_DEPLOYMENT_OR_LIVE_ACCEPTANCE"}
archive=root/"NATIVE-B3-FCA5-RAW-01.zip"
assert not archive.exists(),"Preserve existing archive; inspect it before any successor capture."
with zipfile.ZipFile(archive,"x",zipfile.ZIP_DEFLATED,compresslevel=6) as z:
 for name,raw in sorted(files.items()):z.writestr(name,raw)
 z.writestr("CAPTURE-MANIFEST.json",json.dumps(capture,indent=2)+chr(10))
with zipfile.ZipFile(archive) as z:
 assert z.testzip() is None and len(z.namelist())==len(rows)+1
 for row in rows:
  raw=z.read(row["path"]);assert len(raw)==row["bytes"] and sha(raw)==row["sha256"]
raw=archive.read_bytes()
print("B3_ARCHIVE_PATH",archive)
print("B3_ARCHIVE_BYTES",len(raw))
print("B3_ARCHIVE_SHA256",sha(raw))
print("B3_ARCHIVE_MEMBERS",len(rows)+1)
print("B3_ORIGINAL_NATIVE_ROWS",len(manifest["files"]))
