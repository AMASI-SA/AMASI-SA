"""Run only after a NEW visible Deployment Succeeded for2446.

Use the exact prepared production merge SHA as argv1. Runs the original verifier
once, proving its internal three probes; never writes business data or publishes."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import re
import sys

ROOT = Path("/app")
OUT = Path("/tmp/receipt-2446-verification-20261215.json")
LOG = Path("/tmp/receipt-2446-verification-20261215.log")
A = "f32eecdad55edd200d2583951b8380b17f935ca1"
M = sys.argv[1]
assert re.fullmatch(r"[0-9a-f]{40}", M), "exact prepared production merge SHA required"
RID = "rg5-a3a9185c353c0834c59c77a088ec7ed0fdda2b19f6241c0d6f0617307b1e60d8"


def save(**fields):
    receipt.update(fields)
    pending = OUT.with_suffix(".json.pending")
    pending.write_text(json.dumps(receipt, sort_keys=True), encoding="utf-8")
    os.replace(pending, OUT)


with OUT.open("x", encoding="utf-8") as stream:
    stream.write("{}")
receipt = {"pid": os.getpid(), "source": A, "merge": M, "release_id": RID,
           "started_at": datetime.now(timezone.utc).isoformat(), "financial_writes": False}
try:
    control = ["python", "-B", "scripts/production_release_guard.py"]
    status = subprocess.run(control + ["status"], cwd=ROOT, text=True, capture_output=True, check=True)
    lease = json.loads(status.stdout)
    assert lease.get("active") is True
    assert lease.get("source_git_sha") == A and lease.get("deployment_git_sha") == M
    assert lease.get("release_id") == RID
    save(phase="original_verifier_running", log=str(LOG))
    with LOG.open("x", encoding="utf-8") as stream:
        result = subprocess.run(control + ["verify", "--url", "https://mezansalla.com"],
                                cwd=ROOT, stdout=stream, stderr=subprocess.STDOUT,
                                env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
    save(exit_code=result.returncode, log_sha256=hashlib.sha256(LOG.read_bytes()).hexdigest())
    assert result.returncode == 0, "original verifier did not succeed"
    verified = json.loads(LOG.read_text(encoding="utf-8"))
    assert verified.get("verified") is True and verified.get("checks") == 3
    assert verified.get("source_git_sha") == A and verified.get("deployment_git_sha") == M
    assert verified.get("release_id") == RID
    save(phase="original_verified", result=verified)
    after = subprocess.run(control + ["status"], cwd=ROOT, text=True, capture_output=True, check=True)
    inactive = json.loads(after.stdout)
    assert inactive == {"active": False}, "post-verification status is not inactive"
    save(phase="complete", post_status=inactive, finished_at=datetime.now(timezone.utc).isoformat())
except BaseException as error:
    save(phase="failed", error_type=type(error).__name__, error=str(error))
    raise
