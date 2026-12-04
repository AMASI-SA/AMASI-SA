#!/usr/bin/env python3
"""Freeze the exact reviewed CI-generated intent as B on draft #2306 only.

No deployment, production ref updates, /app changes, lease creation or data access.
Requires authenticated gh, Python stdlib and an inactive release guard.
"""
import base64
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = "AMASI-SA/AMASI-SA"
A = "903231cc3f7630b659594ea68933d9da9dc3ac48"
BASE = "3d688a0a668168ac6f5ecbf5655c1f7a7c2d0e88"
TREE = "51b89848421bd73cec71ff48734c0da590b62efc"
BRANCH = "codex/finance-mcp-live-capacity-diagnostics-20261204"
PRODUCTION = "hotfix/prod-snap-meta-final"
RUN = "47381241839"
INTENT = "release/release-intent-v5.json"
INTENT_SHA = "fa8c758af1d61e7d327c2450fb66da413c2118af240e51db2a059f9f40681bf6"
BLOB_SHA = "ee97513f3c61b9eaf138cf7e1bfda24a1aa12c01"
RELEASE = "rg5-b553ea34ed3cec607edf9b59bb581895eab9a65fa426bf881171bc0d7173837c"


def require(condition, code):
    if not condition:
        sys.exit(code)


def api(path, body=None, method=None):
    args = ["gh", "api", "repos/" + REPO + "/" + path]
    if body is not None:
        args += ["--method", method or "POST", "--input", "-"]
    p = subprocess.run(args, input=None if body is None else json.dumps(body),
                       capture_output=True, text=True, check=False)
    require(p.returncode == 0, "GITHUB_REQUEST_FAILED")
    return json.loads(p.stdout)


def branch_head(branch):
    return api("git/ref/heads/" + branch)["object"]["sha"]


def verify_guard():
    p = subprocess.run([sys.executable, "-B", "scripts/production_release_guard.py", "status"],
                       cwd="/app", capture_output=True, text=True)
    require(p.returncode == 0, "GUARD_UNAVAILABLE")
    require(json.loads(p.stdout).get("active") is False, "GUARD_ACTIVE")


def verify_B(sha):
    c = api("git/commits/" + sha)
    require([x["sha"] for x in c["parents"]] == [A], "UNEXPECTED_B_PARENT")
    diff = api("compare/" + A + "..." + sha)
    require(diff["status"] == "ahead" and diff["ahead_by"] == 1
            and [(f["filename"], f["sha"]) for f in diff["files"]] == [(INTENT, BLOB_SHA)],
            "UNEXPECTED_B_DIFF")


def main():
    verify_guard()
    require(branch_head(PRODUCTION) == BASE, "PRODUCTION_BASE_CHANGED")
    pr = api("pulls/2306")
    require(pr["state"] == "open" and pr["draft"] and not pr["merged"]
            and pr["head"]["ref"] == BRANCH and pr["base"]["ref"] == PRODUCTION
            and pr["base"]["sha"] == BASE, "PR_CHANGED")
    head = branch_head(BRANCH)
    require(head == pr["head"]["sha"], "PR_REF_CHANGED")
    if head != A:
        verify_B(head)
        print("INTENT_B_ALREADY_READY=" + head)
        return
    c = api("git/commits/" + A)
    require(c["tree"]["sha"] == TREE and [x["sha"] for x in c["parents"]] == [BASE],
            "SOURCE_A_CHANGED")
    checks = api("commits/" + A + "/check-runs?per_page=100")
    rows = checks["check_runs"]
    require(checks["total_count"] == len(rows) and len(rows) >= 28, "CHECKS_INCOMPLETE")
    pending = [c["name"] for c in rows if c["status"] != "completed"]
    failed = [c["name"] for c in rows if c["status"] == "completed"
              and c["conclusion"] not in ("success", "neutral", "skipped")]
    if pending or failed:
        print(json.dumps({"source_A_ready": False, "pending": pending, "failed": failed}))
        sys.exit(2)
    mandatory = {"Frontend build", "Backend preflight", "google-read-write-boundary",
                 "read-only-boundary", "Operational Balance Backend",
                 "Stock eligibility, reservation and consumption on isolated Mongo",
                 "G47 real Mongo purchase, payment, opening and component lifecycle"}
    require(mandatory <= {c["name"] for c in rows if c["conclusion"] == "success"},
            "REQUIRED_CHECK_NOT_SUCCESS")
    print("SOURCE_A_CHECKS_PASS")
    with tempfile.TemporaryDirectory(prefix="mezan-2306-intent-") as d:
        p = subprocess.run(["gh", "run", "download", RUN, "--repo", REPO,
                            "--name", "release-v5-reviewed-intent-candidate", "--dir", d],
                           capture_output=True)
        require(p.returncode == 0, "CI_ARTIFACT_DOWNLOAD_FAILED")
        raw = (Path(d) / "release-intent-v5.json").read_bytes()
    require(hashlib.sha256(raw).hexdigest() == INTENT_SHA, "INTENT_HASH_MISMATCH")
    require(hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest() == BLOB_SHA,
            "INTENT_BLOB_MISMATCH")
    payload = json.loads(raw)
    require(payload["schema_version"] == 2 and payload["source_git_sha"] == A
            and payload["source_base_git_sha"] == BASE
            and payload["runtime_identity"]["release_id"] == RELEASE, "INTENT_BINDING_MISMATCH")
    print("EXACT_CI_INTENT_VERIFIED")
    verify_guard()
    require(branch_head(PRODUCTION) == BASE and branch_head(BRANCH) == A, "REF_CHANGED")
    blob = api("git/blobs", {"content": base64.b64encode(raw).decode(), "encoding": "base64"})
    require(blob["sha"] == BLOB_SHA, "BLOB_WRITE_MISMATCH")
    tree = api("git/trees", {"base_tree": TREE, "tree": [
        {"path": INTENT, "mode": "100644", "type": "blob", "sha": BLOB_SHA}]})
    b = api("git/commits", {"message": "Freeze exact reviewed V5 intent for diagnostic-only #2306",
                            "tree": tree["sha"], "parents": [A]})["sha"]
    verify_B(b)
    verify_guard()
    require(branch_head(PRODUCTION) == BASE and branch_head(BRANCH) == A, "REF_CHANGED")
    result = api("git/refs/heads/" + BRANCH, {"sha": b, "force": False}, method="PATCH")
    require(result["object"]["sha"] == b and branch_head(BRANCH) == b, "REF_UPDATE_MISMATCH")
    verify_B(b)
    print("INTENT_B_READY=" + b)
    print("RELEASE_ID=" + RELEASE)
    print("DRAFT_ONLY_NO_MERGE_NO_DEPLOY")


if __name__ == "__main__":
    main()
