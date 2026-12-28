#!/usr/bin/env python3
"""Capture one ORIGINAL verification after root observes newer UI success."""
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

D = "465bbdf65f34fec318e53338edc4eeaac5a3c1e9"
A = "e460a10f014370d74519b512d5fa9bdb356e8c12"
RG = "rg5-6110c624e84245b116a4c4950eb128e6ae5ac012cffa480220561cb4c8ccd124"
root_arg, ui_version, ui_number_arg = sys.argv[1:]
p = Path(root_arg)
assert p.is_dir() and p.resolve() == p and p.parent == Path("/tmp")
assert p.name.startswith("amasi-b3-d465-release-")
assert re.fullmatch(r"[0-9a-f]{7,40}", ui_version)
assert ui_version != "ea8afe3" and int(ui_number_arg) > 0
env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def call(name, argv):
    begin = now()
    r = subprocess.run(argv, cwd="/app", env=env, capture_output=True)
    for suffix, raw in (("stdout", r.stdout), ("stderr", r.stderr)):
        with (p / (name + "." + suffix)).open("xb") as stream:
            stream.write(raw)
    receipt = {"argv": argv, "exit_code": r.returncode, "started_utc": begin,
               "finished_utc": now(), "stdout_bytes": len(r.stdout),
               "stderr_bytes": len(r.stderr),
               "stdout_sha256": hashlib.sha256(r.stdout).hexdigest(),
               "stderr_sha256": hashlib.sha256(r.stderr).hexdigest()}
    with (p / (name + "-receipt.json")).open("x") as stream:
        json.dump(receipt, stream, indent=2)
    if r.returncode:
        raise RuntimeError(f"original {name} exited {r.returncode}; raw streams retained")
    return json.loads(r.stdout)


start = {"deployment_D": D, "source_A3": A, "runtime_release_id": RG,
         "ui_new_publish_number": int(ui_number_arg), "ui_new_version": ui_version,
         "ui_success_observation": "Root observed newer green Deployment finished (06:35 AM), event 420470be-ea20-54ff-af1d-d61dbf7d9c11, and new published version d15c0e3 in Chrome. The current UI uses Deployment finished rather than the older Deployment Succeeded label; its displayed ordinal stayed 100 and moved ea8afe3 to 99.",
         "started_utc": now(), "pid": os.getpid(), "automatic_retries": False}
with (p / "verify-started.json").open("x") as stream:
    json.dump(start, stream, indent=2)
result = {**start, "source_only_import_claim": False}
try:
    original = call("verify", ["python", "-B", "scripts/production_release_guard.py",
                               "verify", "--url", "https://mezansalla.com"])
    assert original["verified"] is True and original["checks"] == 3
    assert original["deployment_git_sha"] == D and original["source_git_sha"] == A
    assert original["release_id"] == RG and original["protocol_version"] == 5
    status = call("status-after-verify", ["python", "-B", "scripts/production_release_guard.py", "status"])
    assert status.get("active") is False
    result.update(passed=True, original_verify_exit_code=0, original_checks=3,
                  guard_active_after=False, original_status_exit_code=0,
                  boot_started_at_observations=original["boot_started_at_observations"],
                  frontend_artifact_tree_sha256=original["frontend_artifact_tree_sha256"],
                  frontend_checked_requests=original["frontend_checked_requests"])
except Exception as exc:
    result.update(passed=False, error=f"{type(exc).__name__}: {exc}")
finally:
    result["finished_utc"] = now()
    with (p / "verify-capture-result.json").open("x") as stream:
        json.dump(result, stream, indent=2)
    print(json.dumps(result, indent=2), flush=True)
sys.exit(0 if result["passed"] else 1)
