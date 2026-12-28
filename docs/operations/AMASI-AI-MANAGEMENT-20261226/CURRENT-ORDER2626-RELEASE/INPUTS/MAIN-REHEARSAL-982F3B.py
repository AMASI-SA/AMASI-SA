#!/usr/bin/env python3
"""Prepared current ORDER2626/982F main-workspace update/build; no lease or publish."""
import datetime
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

D = "982f3b7492ab8863963275a6c98ec95ba4b556cd"
J = "9849058d6adee3ccbc99c2e92decf06c365c263e"
B = "aaa55411e3bbea040a38478f0f65bf1db6f6416f"
A = "ba2c586f1e83e7a7c7a5f4822fd46393f1b83a07"
TREE = "959fe1976aea89377b7a2407deb8d1bb6bda82b7"
RG = "rg5-45da53fcfea37e30246251f88ff4fb8359eb6433a766a41785df9bc419f342c2"
INTENT = "fdf0b17f25f1c842b59e671963aeda71d7d92348654881537dc254f04e4e2120"
BRANCH = "hotfix/prod-snap-meta-final"
ROOT = Path("/app")
phase, evidence_arg = sys.argv[1:]
assert phase in {"update", "build"}
evidence = Path(evidence_arg)
assert evidence.is_dir() and evidence.resolve() == evidence
assert evidence.parent == Path("/tmp") and evidence.name.startswith("amasi-order2626-982f-release-")
started = evidence / (phase + "-started.json")
with started.open("x") as stream:
    json.dump({"pid": os.getpid(), "phase": phase, "deployment_D": D,
               "started_utc": datetime.datetime.now(datetime.timezone.utc).isoformat()}, stream)
env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
rows = []


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def run(argv, *, cwd=ROOT, build_env=None):
    index = len(rows) + 1
    prefix = evidence / f"{phase}-{index:02d}"
    begin = now()
    with prefix.with_suffix(".stdout").open("xb") as out, prefix.with_suffix(".stderr").open("xb") as err:
        result = subprocess.run(argv, cwd=cwd, env=build_env or env, stdout=out, stderr=err)
    stdout = prefix.with_suffix(".stdout").read_bytes()
    stderr = prefix.with_suffix(".stderr").read_bytes()
    row = {"argv": argv, "cwd": str(cwd), "exit_code": result.returncode,
           "started_utc": begin, "finished_utc": now(),
           "stdout_file": prefix.with_suffix(".stdout").name,
           "stdout_bytes": len(stdout), "stdout_sha256": hashlib.sha256(stdout).hexdigest(),
           "stderr_file": prefix.with_suffix(".stderr").name,
           "stderr_bytes": len(stderr), "stderr_sha256": hashlib.sha256(stderr).hexdigest()}
    rows.append(row)
    (evidence / (phase + "-commands.json")).write_text(json.dumps(rows, indent=2) + "\n")
    if result.returncode:
        raise RuntimeError(f"command {index} exited {result.returncode}; raw streams preserved")
    return stdout.decode("utf-8")


def inactive():
    payload = json.loads(run(["python", "-B", "scripts/production_release_guard.py", "status"]))
    assert payload.get("active") is False, "production lease is active"


def clean_head(allowed):
    assert run(["git", "branch", "--show-current"]).strip() == BRANCH
    assert run(["git", "status", "--porcelain=v1", "--untracked-files=no"]) == ""
    head = run(["git", "rev-parse", "HEAD"]).strip()
    assert head in allowed, "unreviewed /app HEAD"
    return head


def intent_bytes():
    raw = (ROOT / "release/release-intent-v5.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == INTENT
    intent = json.loads(raw)
    assert intent["source_git_sha"] == A and intent["source_base_git_sha"] == J
    assert intent["runtime_identity"]["release_id"] == RG
    return intent


result = {"phase": phase, "deployment_D": D, "source_A": A, "runtime_release_id": RG,
          "started_utc": now(), "lease_created": False, "publication_clicked": False,
          "source_only_import_claim": False}
try:
    inactive()
    head = clean_head({J, D} if phase == "update" else {D})
    if phase == "update":
        run(["git", "fetch", "--no-tags", "origin",
             f"refs/heads/{BRANCH}:refs/remotes/origin/{BRANCH}"])
        assert run(["git", "rev-parse", "FETCH_HEAD"]).strip() == D
        assert run(["git", "rev-parse", "origin/" + BRANCH]).strip() == D
        assert run(["git", "rev-parse", D + "^{tree}"]).strip() == TREE
        assert run(["git", "rev-list", "--parents", "-n", "1", D]).strip().split() == [D, J, B]
        inactive()
        clean_head({head})
        if head != D:
            run(["git", "merge", "--ff-only", D])
        clean_head({D})
        intent_bytes()
        result["result"] = "EXACT_D_FAST_FORWARD_PASSED_NOT_DEPLOYMENT"
    else:
        update = json.loads((evidence / "update-result.json").read_text())
        assert update.get("passed") is True and update["deployment_D"] == D
        intent_bytes()
        build_env = dict(env, REACT_APP_BACKEND_URL="https://mezansalla.com",
                         XDG_CACHE_HOME=str(evidence / "cache"), TMPDIR="/tmp")
        result["configured_public_client_origin"] = "https://mezansalla.com"
        result["cache_root"] = build_env["XDG_CACHE_HOME"]
        run(["yarn", "build"], cwd=ROOT / "frontend", build_env=build_env)
        clean_head({D})
        inactive()
        identity = json.loads((ROOT / "backend/release_identity.json").read_text())
        assert identity["release_id"] == RG and identity["source_git_sha"] == A
        records = []
        for path in sorted((ROOT / "frontend/build").rglob("*")):
            if path.is_file():
                raw = path.read_bytes()
                records.append({"path": path.relative_to(ROOT).as_posix(), "mode": oct(path.stat().st_mode & 0o777),
                                "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()})
        for path in [ROOT / "frontend/.release/reproducible-build.json", ROOT / "backend/release_identity.json"]:
            raw = path.read_bytes()
            records.append({"path": path.relative_to(ROOT).as_posix(), "mode": oct(path.stat().st_mode & 0o777),
                            "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()})
        (evidence / "generated-file-records.json").write_text(json.dumps(records, indent=2) + "\n")
        result["generated_regular_files"] = len(records)
        result["result"] = "MAIN_GOVERNED_BUILD_PASSED_NOT_DEPLOYMENT"
    result["passed"] = True
except Exception as exc:
    result["passed"] = False
    result["error"] = f"{type(exc).__name__}: {exc}"
finally:
    result["finished_utc"] = now()
    result["commands"] = len(rows)
    (evidence / (phase + "-result.json")).write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2), flush=True)
sys.exit(0 if result["passed"] else 1)
