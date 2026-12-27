"""Byte/JSON/Git reads only; never invoke a guard, build or archived program."""
from pathlib import Path, PurePosixPath
from datetime import datetime
import hashlib, json, subprocess, zipfile

P=Path(__file__).resolve().parent
INPUT=P.parent/"root"
REPO=Path(r"C:\Users\amasi\.codex\worktrees\mezan-amasi-native-charge-recovery-20261227\AMASI-SA")
A="f8a04de5c3fe76fd0d7f64e81f92d30354b96d1c"
B="ed3a153165c37e3c2cb4b6812a8854880733bdee"
D="3adeba0276260f7dfdff8b2f64c86d4f9107dbe8"
RG="rg5-4d4a9c24512e292cdb7de4f1223ae82fe70ad239622a695b44b90acee8d0d700"
def sha(b):return hashlib.sha256(b).hexdigest()
def git(*args):return subprocess.check_output(["git","--no-optional-locks","-C",str(REPO),*args])
def save(name,obj):
    data=(json.dumps(obj,indent=2,ensure_ascii=True)+"\n").encode()
    with (P/name).open("xb") as f:f.write(data)
    return {"path":name,"bytes":len(data),"sha256":sha(data)}
expected={"original-verify-proof.zip":(12038,"9d9ee94014604293f7e48af71c0f418ddac9023540cf842c4e9ff130fd2e9a65",12),"native-rehearsal-audit.zip":(4377704,"249e81d70f1721ed211dcccca6347607cdd5052e7ad34f6ceb374baf2fc94dbb",399)}
receipts=[]
for name,(size,digest,count) in expected.items():
    raw=(INPUT/name).read_bytes()
    assert len(raw)==size and sha(raw)==digest
    with zipfile.ZipFile(INPUT/name) as z:
        assert len(z.infolist())==count and z.testzip() is None
        names=[x.filename for x in z.infolist()]
        assert len(set(names))==len(names)
        assert all(not PurePosixPath(x).is_absolute() and ".." not in PurePosixPath(x).parts for x in names)
        manifest=json.loads(z.read("MANIFEST.json"))
        assert {x["path"] for x in manifest}==set(names)-{"MANIFEST.json"}
        for item in manifest:
            data=z.read(item["path"])
            assert len(data)==item["bytes"] and sha(data)==item["sha256"]
        receipts.append({"archive":name,"bytes":size,"sha256":digest,"members":count,"manifest_rows":len(manifest),"CRC":"PASS"})
with zipfile.ZipFile(INPUT/"original-verify-proof.zip") as z:
    verify_raw=z.read("verify.stdout");v=json.loads(verify_raw)
    receipt=json.loads(z.read("verify.receipt.json"));launch=json.loads(z.read("verify.launch.json"))
    assert v["verified"] is True and v["checks"]==3 and v["protocol_version"]==5
    assert (v["source_git_sha"],v["deployment_git_sha"],v["release_id"] ,v["url"])==(A,D,RG,"https://mezansalla.com")
    assert receipt["argv"]==launch["original_argv"] and receipt["argv"][-4:]==["scripts/production_release_guard.py","verify","--url","https://mezansalla.com"]
    assert receipt["exit"]==0 and z.read("verify.exit")==b"0\n" and z.read("verify.stderr")==b""
    assert receipt["stdout_bytes"]==len(verify_raw) and receipt["stdout_sha256"]==sha(verify_raw)
    assert receipt["stderr_bytes"]==0 and receipt["stderr_sha256"]==sha(b"")
    assert json.loads(z.read("post-status.stdout"))=={"active":False}
    post=json.loads(z.read("post-status.receipt.json"))
    assert post["exit"]==0 and post["HEAD"]==D and post["stdout_sha256"]==sha(z.read("post-status.stdout"))
    assert all(datetime.fromisoformat(t.replace("Z","+00:00")).tzinfo is not None for t in v["boot_started_at_observations"])
with zipfile.ZipFile(INPUT/"native-rehearsal-audit.zip") as z:
    intent_raw=z.read("reviewed/release-intent-v5.json")
    assert intent_raw==git("show",B+":release/release-intent-v5.json")
    intent=json.loads(intent_raw)
    assert json.loads(z.read("generated/backend/release_identity.json"))==intent["runtime_identity"]
    assert intent["runtime_identity"]["release_id"]==RG and intent["source_git_sha"]==A
    for field in ("backend_runtime_source","release_control_source"):
        assert v[field]=={k:value for k,value in intent[field].items() if k not in {"files","tombstones"}}
    proof=z.read("generated/frontend/reproducible-build.json")
    domain=dict(intent["frontend_reproducibility"]);file=domain.pop("proof_file")
    assert json.loads(proof)==domain and len(proof)==file["bytes"] and sha(proof)==file["sha256"]
    expected_files={}
    build=intent["frontend_build"]
    for item in [*build["assets"],*build["public_files"],*build["entrypoints"],build["index"],build["build_meta"]]:
        assert item["path"] not in expected_files or expected_files[item["path"]]==item
        expected_files[item["path"]]=item
    actual={x.filename.removeprefix("generated/frontend/build/") for x in z.infolist() if x.filename.startswith("generated/frontend/build/")}
    assert actual==set(expected_files)|{"_headers","_headers.json"}
    assert len(expected_files)==390
    for path,item in expected_files.items():
        data=z.read("generated/frontend/build/"+path)
        assert len(data)==item["bytes"] and sha(data)==item["sha256"]
    for name in ("_headers","_headers.json"):
        assert z.read("generated/frontend/build/"+name)==git("show",A+":frontend/public/"+name)
    assert z.read("logs/adapter-rehearsal.exit")==b"0\n"
    assert v["frontend_artifact_tree_sha256"]==build["artifact_tree_sha256"]
assert git("show","-s","--format=%P",B).decode().strip()==A
assert git("diff","--name-only",A,B).decode().splitlines()==["release/release-intent-v5.json"]
assert git("rev-parse",B+"^{tree}")==git("rev-parse",D+"^{tree}")
save("BYTE-BINDING-PROOF.json",{"source":A,"B":B,"deployment":D,"release":RG,"archives":receipts,"verified_manifest_rows":sum(x["manifest_rows"] for x in receipts),"verify_stdout_sha256":sha(verify_raw),"original_argv_exact":receipt["argv"],"original_checks":v["checks"],"verify_finished_utc":receipt["finished_utc"],"historical_poststatus_utc":post["at_utc"],"frontend_public_files":len(expected_files),"nonpublic_headers_source_exact":2,"frontend_tree_sha256":v["frontend_artifact_tree_sha256"],"original_stdout_frontend_requests":len(v["frontend_checked_requests"]),"runtime_identity":"Exact JSON object; its archived raw bytes independently manifest-bound.","reproducibility":"Exact domain object plus raw size/hash proof_file binding.","guard_build_network_actions":False})
report=save("REPORT.json",{"verdict":"QUALIFIED_PASS_HISTORICAL_RAW_BINDING_ONLY","findings":[],"source":A,"B":B,"deployment":D,"release_id":RG,"independent_byte_result":"Both fixed ZIP sizes/hashes/CRC;409manifest rows, exactBintent and A/B-only intent relation, B/Dtree equality, complete runtime identity JSON, original verify argv/exit0/verifiedtrue/checks3, matching source/control/frontend digests and390public files plus2source-bound nonpublic headers.","root_oracle_corrections":"Both are consistent with the original contracts: proof_file describes the separate proof file, and headers are intentionally nonpublic outputs. No product/validator change or waiver was required.","qualifications":["This is historical evidence acquired from Code, not current health or lease status.","Post-status activefalse refers only to2026-12-27T18:53:08Z.","Root reports the UI displayed newer green Deployment finished; literal Deployment Succeeded was not observed. This review does not convert that wording to the literal mandatory success criterion.","No new guard/build/rehearsal, current production request or archive code execution occurred.","Prepare/pre-verify full stdout is referenced by original receipts/hashes rather than included in these two archives; no independent replay of lease admission is claimed."],"production_changed_by_review":False,"next_safe_action":"Root may reference this historical byte binding while preserving the UI qualification; any future/current operation still needs its own authorized original gates."})
files=[p for p in P.iterdir() if p.is_file() and p.name!="MANIFEST.json"]
manifest=save("MANIFEST.json",{"members":[{"path":p.name,"bytes":p.stat().st_size,"sha256":sha(p.read_bytes())} for p in sorted(files)],"referenced_original_archives":receipts,"scope":"Independent byte/meaning review only; original inputs not copied or changed."})
print(json.dumps({"report":report,"manifest":manifest,"manifest_rows_verified":409,"public_frontend_files":390,"verdict":"QUALIFIED_PASS_HISTORICAL_RAW_BINDING_ONLY"}))
