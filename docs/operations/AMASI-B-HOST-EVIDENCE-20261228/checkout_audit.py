"""Bind original per-job actual checkouts to exact Git trees; read-only API."""
from pathlib import Path
import json
from snapshot_ci import ROOT, REPO, inputs, Acquisition, save, sha
from audit_outputs import checkout_lines


def main():
    contract, pin = inputs()
    payload_path = Path(json.loads((ROOT / "LATEST-PAYLOADS.json").read_text())["path"])
    payload = json.loads(payload_path.read_text())
    acquisition = Acquisition(ROOT / "checkout-audit")
    commits, rows = {}, []
    for job in payload["jobs"]:
        row = {k: job[k] for k in ("id", "name", "run", "attempt", "head_sha", "status", "conclusion")}
        if job.get("capture") != "CAPTURED":
            row["checkout"] = "LOG_NOT_CAPTURED_PENDING_OR_SKIPPED"
            rows.append(row)
            continue
        raw = (ROOT / job["log_file"]).read_bytes()
        if sha(raw) != job["sha256"]:
            raise ValueError("Original job log mutated")
        observed = checkout_lines(raw, pin["B"])
        row.update(raw_log=job["log_file"], raw_log_sha256=job["sha256"], observations=observed)
        has_checkout_step = any("checkout" in step["name"].lower() for step in job["steps"])
        if not observed:
            row["checkout"] = "UNPROVEN_REVIEW_REQUIRED" if has_checkout_step else "NO_REPOSITORY_CHECKOUT_STEP_NOT_SOURCE_EXECUTION_PROOF"
        else:
            kinds = []
            for item in observed:
                actual = item["actual_checkout"]
                if actual not in commits:
                    commits[actual] = acquisition.api(f"repos/{REPO}/git/commits/{actual}", actual + ".json")
                meta = commits[actual]
                if meta["sha"] != actual:
                    raise ValueError("Git API actual checkout SHA mismatch")
                item["tree"] = meta["tree"]["sha"]
                item["parents"] = [x["sha"] for x in meta["parents"]]
                if actual == pin["B"] and item["tree"] == pin["tree"]:
                    kind = "LITERAL_B_EXACT_TREE"
                elif item["tree"] == pin["tree"]:
                    kind = "OTHER_CHECKOUT_TREE_EQUIVALENT_B_NOT_LITERAL_B"
                elif actual == contract["source_A2"]:
                    kind = "SOURCE_A2_NOT_B_TREE_INTENT_DIFFERENCE_QUALIFICATION"
                else:
                    kind = "OTHER_TREE_REQUIRES_REVIEW"
                item["qualification"] = kind
                kinds.append(kind)
            row["checkout"] = ";".join(sorted(set(kinds)))
        rows.append(row)
    report = {"pin": pin, "payloads": str(payload_path), "jobs": rows,
              "actual_commit_objects": {key: {"tree": value["tree"]["sha"], "parents": [p["sha"] for p in value["parents"]]} for key, value in commits.items()},
              "GitHub_API_tree_readbacks_originally_captured": True,
              "independent_B_Git_binding_separate": "LATEST-GIT-BINDING.json",
              "PR_merge_checkouts_never_relabeled_literal_B": True,
              "root_host_matrix_literal_B_requirement_is_stricter_than_ordinary_PR_tree_qualification": True,
              "no_new_build_tests_or_source_changes": True}
    save(acquisition.path / "REPORT.json", report)
    save(ROOT / "LATEST-CHECKOUT-AUDIT.json", {"path": str(acquisition.path / "REPORT.json"), "B": pin["B"]})
    counts = {key: sum(row["checkout"] == key for row in rows) for key in sorted(set(row["checkout"] for row in rows))}
    print(json.dumps({"report": str(acquisition.path / "REPORT.json"), "actual_commits": report["actual_commit_objects"], "job_checkout_counts": counts}))


if __name__ == "__main__":
    main()
