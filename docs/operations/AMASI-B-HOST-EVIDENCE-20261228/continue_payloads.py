"""Acquire newly completed B evidence, retaining verified immutable B receipts.

Only the current task's same-B job/artifact IDs may be joined. No prior-source
Git/CI cache is read. All previous failures remain in their original captures.
"""
from pathlib import Path
import json
import zipfile
from snapshot_ci import ROOT, REPO, Acquisition, inputs, save, sha
from capture_payloads import zip_members


def main():
    contract, pin = inputs()
    snapshot_path = Path(json.loads((ROOT / "LATEST-SNAPSHOT.json").read_text())["path"])
    snapshot = json.loads(snapshot_path.read_text())
    previous_path = Path(json.loads((ROOT / "LATEST-PAYLOADS.json").read_text())["path"])
    previous = json.loads(previous_path.read_text())
    if snapshot["pin"] != pin or previous["pin"] != pin:
        raise ValueError("Cannot join evidence from different B pins")
    acquisition = Acquisition(ROOT / "continuations")
    roots = [Path(p) for p in previous.get("source_capture_roots", [previous["path"]])]
    old_jobs = {j["id"]: j for j in previous["jobs"]}
    old_artifacts = {a["artifact_id"]: a for a in previous["artifacts"]}
    jobs, artifacts, logs, errors, reused = [], [], [], [], []
    save(acquisition.path / "INPUTS.json", {"snapshot": str(snapshot_path), "snapshot_sha256": sha(snapshot_path.read_bytes()),
                                           "previous": str(previous_path), "previous_sha256": sha(previous_path.read_bytes()), "pin": pin})
    for selected in sorted(snapshot["selected_workflows"], key=lambda r: not r["release_workflow"]):
        run = selected["run"]
        for attempt in selected["attempts"]:
            number = attempt["number"]
            raw_name = f"run-{run['id']}-attempt-{number}/original-logs.zip"
            if attempt["metadata"]["status"] == "completed" and attempt["metadata"].get("conclusion") != "skipped":
                try:
                    old_zip = next((r / raw_name for r in roots if (r / raw_name).is_file() and zipfile.is_zipfile(r / raw_name)), None)
                    if old_zip:
                        raw = old_zip.read_bytes()
                        receipt = json.loads(old_zip.with_name(old_zip.name + ".receipt.json").read_text())
                        if receipt["stdout_sha256"] != sha(raw) or receipt["exit"] != 0:
                            raise ValueError("Previously captured B raw archive changed")
                        with zipfile.ZipFile(old_zip) as archive:
                            if archive.testzip() is not None:
                                raise ValueError("Previously captured B ZIP CRC mismatch")
                        logs.append({"run": run["id"], "attempt": number, "raw_zip_file": str(old_zip.relative_to(ROOT)),
                                     "bytes": len(raw), "sha256": sha(raw), "CRC_all_valid": True, "origin_receipt": str(old_zip.with_name(old_zip.name + ".receipt.json").relative_to(ROOT))})
                        reused.append({"kind": "original_attempt_archive", "id": run["id"], "attempt": number})
                    else:
                        raw = acquisition.api(f"repos/{REPO}/actions/runs/{run['id']}/attempts/{number}/logs", raw_name, binary=True, missing_allowed=True)
                        if raw is None:
                            raise ValueError("Original completed attempt archive unavailable")
                        members = zip_members(acquisition.path / raw_name, acquisition.path / raw_name.replace(".zip", "-members"))
                        logs.append({"run": run["id"], "attempt": number, "raw_zip_file": str((acquisition.path / raw_name).relative_to(ROOT)),
                                     "bytes": len(raw), "sha256": sha(raw), "members": members, "CRC_all_valid": True})
                except Exception as exc:
                    errors.append({"scope": raw_name, "error": str(exc)})
            for current in attempt["jobs"]:
                row = {"id": current["id"], "name": current["name"], "run": run["id"], "attempt": number,
                       "head_sha": current["head_sha"], "status": current["status"], "conclusion": current["conclusion"],
                       "steps": current.get("steps", []), "original_job_url": current["html_url"]}
                old = old_jobs.get(current["id"])
                try:
                    if old and old.get("capture") == "CAPTURED":
                        raw = (ROOT / old["log_file"]).read_bytes()
                        if old["head_sha"] != pin["B"] or old["attempt"] != number or sha(raw) != old["sha256"] or old["conclusion"] != current["conclusion"]:
                            raise ValueError("Previously captured completed B job changed")
                        row.update({k: old[k] for k in ("capture", "log_file", "bytes", "sha256")})
                        reused.append({"kind": "completed_job", "id": current["id"]})
                    elif current["status"] != "completed" or current["conclusion"] == "skipped":
                        row["capture"] = "NOT_COMPLETED_OR_CONDITIONALLY_SKIPPED"
                    else:
                        name = f"jobs/{current['id']}.log"
                        raw = acquisition.api(f"repos/{REPO}/actions/jobs/{current['id']}/logs", name, binary=True, missing_allowed=True)
                        if raw is None:
                            raise ValueError("Completed original job log unavailable")
                        row.update(capture="CAPTURED", log_file=str((acquisition.path / name).relative_to(ROOT)), bytes=len(raw), sha256=sha(raw))
                except Exception as exc:
                    row["capture"] = "EVIDENCE_ERROR_RETAINED"
                    errors.append({"scope": "job-" + str(current["id"]), "error": str(exc)})
                jobs.append(row)
        for current in selected["artifacts"]:
            old = old_artifacts.get(current["id"])
            try:
                if old and old.get("capture") == "CAPTURED":
                    raw_path = ROOT / old["raw_zip_file"] if old.get("raw_zip_file") else Path(previous["path"]) / "artifacts" / str(current["id"]) / "artifact.zip"
                    raw = raw_path.read_bytes()
                    if current.get("digest") != "sha256:" + sha(raw) or current["size_in_bytes"] != len(raw) or old["sha256"] != sha(raw):
                        raise ValueError("Previously captured immutable B artifact changed")
                    row = dict(old)
                    row["raw_zip_file"] = str(raw_path.relative_to(ROOT))
                    row["current_API_metadata"] = current
                    reused.append({"kind": "artifact", "id": current["id"]})
                else:
                    folder = f"artifacts/{current['id']}"
                    target = acquisition.path / folder
                    target.mkdir(parents=True)
                    save(target / "API.json", current)
                    raw = acquisition.api(f"repos/{REPO}/actions/artifacts/{current['id']}/zip", folder + "/artifact.zip", binary=True, missing_allowed=True)
                    if raw is None:
                        raise ValueError("New original B artifact unavailable")
                    if current.get("digest") != "sha256:" + sha(raw) or current["size_in_bytes"] != len(raw):
                        raise ValueError("New artifact original digest/size differs")
                    row = {"artifact_id": current["id"], "name": current["name"], "run": run["id"], "source": pin["B"],
                           "capture": "CAPTURED", "bytes": len(raw), "sha256": sha(raw), "provider_digest_matches": True,
                           "provider_size_matches": True, "created_at": current["created_at"], "expires_at": current["expires_at"],
                           "provider_digest": current["digest"], "workflow_run": current["workflow_run"],
                           "raw_zip_file": str((target / "artifact.zip").relative_to(ROOT)),
                           "members": zip_members(target / "artifact.zip", target / "members")}
                    save(target / "ARCHIVE.json", row)
                artifacts.append(row)
            except Exception as exc:
                errors.append({"scope": "artifact-" + str(current["id"]), "error": str(exc)})
    result = {"pin": pin, "snapshot": str(snapshot_path), "path": str(acquisition.path), "jobs": jobs,
              "artifacts": artifacts, "original_attempt_log_archives": logs, "errors": errors,
              "prior_acquisition_errors_retained": previous.get("errors", []),
              "prior_path_error_resolution": "OFFLINE-RUN-LOG-INDEX-02.json; original same ZIP bytes fully CRC verified",
              "source_capture_roots": [str(r) for r in roots] + [str(acquisition.path)],
              "joined_only_hash_verified_current_task_same_B_immutable_receipts": reused,
              "previous_payload_index": str(previous_path), "no_CI_rerun_or_prior_source_cache": True}
    save(acquisition.path / "PAYLOADS.json", result)
    save(ROOT / "LATEST-PAYLOADS.json", {"path": str(acquisition.path / "PAYLOADS.json"), "B": pin["B"]})
    print(json.dumps({"path": str(acquisition.path), "B": pin["B"], "jobs": len(jobs), "artifacts": len(artifacts),
                      "new_read_calls": len(acquisition.calls), "verified_prior_same_B_receipts": len(reused), "errors": errors}))


if __name__ == "__main__":
    main()
