"""Read-only, append-only original B GitHub Actions metadata acquisition.

Requires root's PIN.json. Never dispatches, reruns, cancels, builds or calls apps.
"""
from pathlib import Path
import argparse
import datetime
import hashlib
import json
import re
import subprocess
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent
REPO = "AMASI-SA/AMASI-SA"
GH = r"C:\Program Files\GitHub CLI\gh.exe"


def utc():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def save(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def inputs():
    contract = json.loads((ROOT / "CONTRACT.json").read_text(encoding="utf-8"))
    pin = json.loads((ROOT / "PIN.json").read_text(encoding="utf-8"))
    if not re.fullmatch("[0-9a-f]{40}", pin["B"]) or type(pin["PR"]) is not int:
        raise ValueError("Root's exact B/PR required")
    if pin["source_A2"] != contract["source_A2"] or pin["source_J"] != contract["source_J"]:
        raise ValueError("Pin A/J differs from frozen assignment")
    if pin["B"] in {contract["source_A2"], contract["source_J"]}:
        raise ValueError("B must differ from A/J")
    return contract, pin


class Acquisition:
    def __init__(self, parent):
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        self.path = parent / stamp
        self.path.mkdir(parents=True, exist_ok=False)
        self.calls = []

    def api(self, endpoint, name, *, binary=False, missing_allowed=False):
        if not endpoint.startswith("repos/" + REPO + "/") or any(
            part in endpoint for part in ("/rerun", "/cancel", "/dispatches")
        ):
            raise ValueError("Only repository read endpoints allowed")
        target = self.path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            raise ValueError("Never overwrite an acquisition")
        argv = [GH, "api", "--method", "GET", "--allow-escape-sequences", endpoint]
        began = utc()
        timed_out = False
        try:
            result = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180)
        except subprocess.TimeoutExpired as exc:
            timed_out = True
            result = SimpleNamespace(stdout=exc.stdout or b"", stderr=exc.stderr or b"", returncode=None)
        target.write_bytes(result.stdout)
        target.with_name(target.name + ".stderr").write_bytes(result.stderr)
        receipt = {"argv": argv, "started_utc": began, "ended_utc": utc(), "exit": result.returncode,
                   "stdout_bytes": len(result.stdout), "stdout_sha256": sha(result.stdout),
                   "stderr_bytes": len(result.stderr), "stderr_sha256": sha(result.stderr),
                   "endpoint": endpoint, "raw_file": str(target.relative_to(ROOT)), "timed_out": timed_out}
        self.calls.append(receipt)
        save(target.with_name(target.name + ".receipt.json"), receipt)
        save(self.path / "CALLS.json", self.calls)
        if timed_out:
            raise RuntimeError("Original API timed out; partial bytes retained: " + name)
        if result.returncode:
            if missing_allowed and b"HTTP 404" in result.stderr:
                return None
            raise RuntimeError("Original API acquisition failed; retained: " + name)
        return result.stdout if binary else json.loads(result.stdout)

    def pages(self, endpoint, key, name):
        rows, page, initial_total = [], 1, None
        while True:
            join = "&" if "?" in endpoint else "?"
            value = self.api(endpoint + join + f"per_page=100&page={page}", f"{name}-page{page}.json")
            current = value[key]
            total = value.get("total_count")
            if initial_total is None:
                initial_total = total
            rows.extend(current)
            if len(current) < 100:
                break
            page += 1
            if page > 100:
                raise ValueError("Unexpected API collection size; do not truncate")
        ids = [row["id"] for row in rows]
        if len(ids) != len(set(ids)) or (initial_total is not None and len(rows) != initial_total):
            raise ValueError("API pagination changed/duplicates; original pages retained, no complete claim")
        return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--all-workflows", action="store_true")
    args = parser.parse_args()
    contract, pin = inputs()
    a = Acquisition(ROOT / "snapshots")
    pr = a.api(f"repos/{REPO}/pulls/{pin['PR']}", "pr.json")
    if pr["head"]["sha"] != pin["B"]:
        raise ValueError("PR HEAD drift; raw response retained, do not select a new source")
    runs = a.pages(f"repos/{REPO}/actions/runs?head_sha={pin['B']}", "workflow_runs", "runs")
    selected = []
    for run in runs:
        if run["head_sha"] != pin["B"] or run["repository"]["full_name"] != REPO:
            raise ValueError("Workflow source identity mismatch")
        is_release = run.get("path", "").split("@", 1)[0] == contract["workflow_path"]
        if not is_release and not args.all_workflows:
            continue
        attempts = []
        for number in range(1, run["run_attempt"] + 1):
            meta = a.api(f"repos/{REPO}/actions/runs/{run['id']}/attempts/{number}", f"run-{run['id']}-attempt-{number}.json")
            jobs = a.pages(f"repos/{REPO}/actions/runs/{run['id']}/attempts/{number}/jobs", "jobs", f"run-{run['id']}-attempt-{number}-jobs")
            if any(job["head_sha"] != pin["B"] for job in jobs):
                raise ValueError("Job head does not equal B")
            attempts.append({"number": number, "metadata": meta, "jobs": jobs})
        artifacts = a.pages(f"repos/{REPO}/actions/runs/{run['id']}/artifacts", "artifacts", f"run-{run['id']}-artifacts")
        if any(item.get("workflow_run", {}).get("head_sha") != pin["B"] for item in artifacts):
            raise ValueError("Artifact source identity missing/different; retain API evidence")
        selected.append({"run": run, "attempts": attempts, "artifacts": artifacts, "release_workflow": is_release})
    result = {"captured_utc": utc(), "contract": contract, "pin": pin, "PR": pr,
              "all_exact_B_runs": runs, "selected_workflows": selected,
              "selected_release_workflows": [r for r in selected if r["release_workflow"]],
              "detail_selection": "ALL_EXACT_B_WORKFLOWS" if args.all_workflows else "RELEASE_WORKFLOW_ONLY_PROGRESS",
              "no_rerun_or_source_mutation": True,
              "acceptance": "PENDING_RAW_PAYLOAD_AND_CHECKOUT_AUDIT_NOT_SUCCESS_SUMMARY",
              "snapshot_directory": str(a.path)}
    save(a.path / "SNAPSHOT.json", result)
    save(ROOT / "LATEST-SNAPSHOT.json", {"path": str(a.path / "SNAPSHOT.json"), "B": pin["B"], "captured_utc": result["captured_utc"]})
    print(json.dumps({"snapshot": str(a.path), "B": pin["B"], "all_runs": len(runs),
                      "detail_workflows": len(selected), "release_runs": sum(r["release_workflow"] for r in selected),
                      "run_attempts": [r["run"]["run_attempt"] for r in selected],
                      "host_jobs": [{"id": j["id"], "name": j["name"], "status": j["status"], "conclusion": j["conclusion"]}
                                    for r in selected for at in r["attempts"] for j in at["jobs"]
                                    if "clean-clone adapter rehearsal" in j["name"]]}))


if __name__ == "__main__":
    main()
