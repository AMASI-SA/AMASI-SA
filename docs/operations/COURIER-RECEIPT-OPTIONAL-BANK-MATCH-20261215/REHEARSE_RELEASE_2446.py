import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

A = "f32eecdad55edd200d2583951b8380b17f935ca1"
B = "19af14cb3840d9d0124411c120a0848932bc7052"
J = "363414c509dcb4d299969df03c745c8eda8f6dce"
INTENT = "0442ada211f27eb187d0d996e76af1e09fae1afa5761ae514ec269f776b0ef6f"
R = Path("/tmp/receipt-2446-rehearsal-20261215.json")
ROOT = Path("/app")


def run(argv, cwd=ROOT):
    p = subprocess.run(argv, cwd=cwd, text=True, capture_output=True)
    if p.returncode:
        raise RuntimeError("read or Git operation refused: " + argv[0])
    return p.stdout.strip()


def save(**fields):
    record.update(fields)
    temporary = R.with_suffix(".json.pending")
    temporary.write_text(json.dumps(record, sort_keys=True), encoding="utf-8")
    os.replace(temporary, R)


with R.open("x", encoding="utf-8") as f:
    f.write("{}")
record = {"pid": os.getpid(), "source": A, "deployment_candidate": B, "base": J}
try:
    guard = json.loads(run(["python", "-B", "scripts/production_release_guard.py", "status"]))
    assert guard == {"active": False}, "release lease is not inactive"
    run(["git", "fetch", "--quiet", "origin", "codex/receipt-ack-native-preservation-20261215", "hotfix/prod-snap-meta-final"])
    assert run(["git", "rev-parse", "HEAD"]) == J
    assert run(["git", "rev-parse", "origin/hotfix/prod-snap-meta-final"]) == J
    assert run(["git", "rev-parse", "origin/codex/receipt-ack-native-preservation-20261215"]) == B
    assert run(["git", "branch", "--show-current"]) == "hotfix/prod-snap-meta-final"
    assert not run(["git", "status", "--porcelain=v1", "-uno"])
    work = Path(tempfile.mkdtemp(prefix="receipt-2446-rehearsal-", dir="/tmp"))
    clone = work / "source"
    run(["git", "clone", "--local", "--no-hardlinks", str(ROOT), str(clone)])
    run(["git", "checkout", "--detach", B], clone)
    assert run(["git", "diff", "--name-only", A, B], clone) == "release/release-intent-v5.json"
    intent_bytes = (clone / "release/release-intent-v5.json").read_bytes()
    assert hashlib.sha256(intent_bytes).hexdigest() == INTENT
    validation = run(["python", "-B", "-c", "from scripts.emergent_deployment_adapter import load_release_intent,verify_release_intent_git; i=load_release_intent(); verify_release_intent_git(i); print(i['runtime_identity']['release_id'])"], clone)
    log = work / "configured-adapter.log"
    save(phase="configured_adapter_running", clone=str(clone), log=str(log), release_id=validation,
         guard_before=guard, command=["yarn", "build"], cwd=str(clone / "frontend"))
    environment = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", REACT_APP_BACKEND_URL="https://mezansalla.com")
    with log.open("w", encoding="utf-8") as output:
        p = subprocess.run(["yarn", "build"], cwd=clone / "frontend", env=environment,
                           stdout=output, stderr=subprocess.STDOUT)
    assert p.returncode == 0, "configured adapter exited " + str(p.returncode)
    intent = json.loads(intent_bytes)
    identity = json.loads((clone / "backend/release_identity.json").read_bytes())
    assert identity == intent["runtime_identity"], "materialized identity differs"
    assert not run(["git", "status", "--porcelain=v1"], clone)
    save(phase="configured_adapter_passed", exit_code=0,
         adapter_log_sha256=hashlib.sha256(log.read_bytes()).hexdigest(),
         frontend_tree=intent["frontend_build"]["artifact_tree_sha256"])
except BaseException as error:
    save(phase="failed", error_type=type(error).__name__, error=str(error))
    raise
