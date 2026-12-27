"""Download original B CI logs/artifacts; never execute their code."""
from pathlib import Path, PurePosixPath
import json
import stat
import zipfile
from snapshot_ci import Acquisition, ROOT, REPO, inputs, save, sha


def zip_members(path, destination):
    rows = []
    with zipfile.ZipFile(path) as archive:
        names = [item.filename for item in archive.infolist()]
        if len(names) != len(set(names)) or len(names) != len({n.casefold() for n in names}):
            raise ValueError("Duplicate/case-colliding archive member")
        if sum(i.file_size for i in archive.infolist()) > 1024 * 1024 * 1024:
            raise ValueError("Unexpected archive size; retain without truncation")
        for item in archive.infolist():
            rel = PurePosixPath(item.filename)
            if rel.is_absolute() or ".." in rel.parts or "\\" in item.filename or ":" in item.filename:
                raise ValueError("Unsafe archive path")
            if stat.S_ISLNK(item.external_attr >> 16) or item.file_size > 256 * 1024 * 1024:
                raise ValueError("Unsupported archive link/size")
            if item.is_dir():
                continue
            data = archive.read(item)
            # Preserve the exact original name in the manifest; materialize
            # through a short numbered map, avoiding Windows MAX_PATH without
            # changing system settings or altering original archive bytes.
            target = destination / "mapped" / (f"{len(rows):05d}-" + sha(data)[:12] + ".bin")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            rows.append({"path": item.filename, "bytes": len(data), "sha256": sha(data), "CRC": item.CRC,
                         "ZIP_mode": oct(item.external_attr >> 16), "local_file": str(target.relative_to(ROOT))})
    return rows


def main():
    contract, pin = inputs()
    snapshot_path = Path(json.loads((ROOT / "LATEST-SNAPSHOT.json").read_text())["path"])
    snapshot = json.loads(snapshot_path.read_text())
    if snapshot["pin"] != pin:
        raise ValueError("Snapshot does not bind current exact root pin")
    a = Acquisition(ROOT / "payloads")
    save(a.path / "INPUT-SNAPSHOT.json", {"path": str(snapshot_path), "sha256": sha(snapshot_path.read_bytes()), "pin": pin})
    jobs, artifacts, run_archives, errors = [], [], [], []
    for selected in snapshot.get("selected_workflows", snapshot["selected_release_workflows"]):
        run = selected["run"]
        for attempt in selected["attempts"]:
            number = attempt["number"]
            if attempt["metadata"]["status"] == "completed":
                name = f"run-{run['id']}-attempt-{number}/original-logs.zip"
                try:
                    data = a.api(f"repos/{REPO}/actions/runs/{run['id']}/attempts/{number}/logs", name, binary=True, missing_allowed=True)
                    members = zip_members(a.path / name, a.path / name.replace(".zip", "-members")) if data is not None else None
                    run_archives.append({"run": run["id"], "attempt": number, "bytes": len(data) if data else None,
                                         "sha256": sha(data) if data else None, "members": members,
                                         "status": "CAPTURED" if data is not None else "MISSING_OR_EXPIRED_RETAINED"})
                except Exception as exc:
                    errors.append({"scope": name, "error": str(exc)})
            for job in attempt["jobs"]:
                row = {"id": job["id"], "name": job["name"], "run": run["id"], "attempt": number,
                       "head_sha": job["head_sha"], "status": job["status"], "conclusion": job["conclusion"],
                       "steps": job.get("steps", []), "original_job_url": job["html_url"]}
                if job["status"] != "completed" or job["conclusion"] == "skipped":
                    row["capture"] = "NOT_COMPLETED_OR_CONDITIONALLY_SKIPPED"
                    jobs.append(row)
                    continue
                name = f"jobs/{job['id']}.log"
                try:
                    data = a.api(f"repos/{REPO}/actions/jobs/{job['id']}/logs", name, binary=True, missing_allowed=True)
                    row.update(capture="CAPTURED" if data is not None else "MISSING_OR_EXPIRED_RETAINED",
                               log_file=str((a.path / name).relative_to(ROOT)),
                               bytes=len(data) if data is not None else None, sha256=sha(data) if data is not None else None)
                except Exception as exc:
                    row["capture"] = "ACQUISITION_ERROR_RETAINED"
                    errors.append({"scope": name, "error": str(exc)})
                jobs.append(row)
        for artifact in selected["artifacts"]:
            folder = f"artifacts/{artifact['id']}"
            target = a.path / folder
            target.mkdir(parents=True)
            save(target / "API.json", artifact)
            row = {"artifact_id": artifact["id"], "name": artifact["name"], "run": run["id"],
                   "provider_digest": artifact.get("digest"), "provider_size": artifact["size_in_bytes"],
                   "created_at": artifact["created_at"], "expires_at": artifact["expires_at"],
                   "expired": artifact["expired"], "original_api_url": artifact["url"],
                   "workflow_run": artifact.get("workflow_run"), "source": pin["B"]}
            if artifact["expired"]:
                row["capture"] = "EXPIRED_ORIGINAL_METADATA_RETAINED"
                artifacts.append(row)
                continue
            try:
                data = a.api(f"repos/{REPO}/actions/artifacts/{artifact['id']}/zip", folder + "/artifact.zip", binary=True, missing_allowed=True)
                if data is None:
                    row["capture"] = "MISSING_RETAINED"
                else:
                    actual = sha(data)
                    row.update(capture="CAPTURED", bytes=len(data), sha256=actual,
                               provider_digest_matches=artifact.get("digest") == "sha256:" + actual,
                               provider_size_matches=artifact["size_in_bytes"] == len(data))
                    if not row["provider_digest_matches"] or not row["provider_size_matches"]:
                        raise ValueError("Original artifact ZIP digest/size mismatch")
                    row["members"] = zip_members(target / "artifact.zip", target / "members")
            except Exception as exc:
                row["capture"] = "ACQUISITION_OR_ARCHIVE_ERROR_RETAINED"
                errors.append({"scope": folder, "error": str(exc)})
            save(target / "ARCHIVE.json", row)
            artifacts.append(row)
    result = {"pin": pin, "snapshot": str(snapshot_path), "path": str(a.path),
              "jobs": jobs, "artifacts": artifacts, "original_attempt_log_archives": run_archives,
              "errors": errors, "acceptance": "PENDING_ACTUAL_CHECKOUT_AND_OUTPUT_AUDIT", "no_CI_rerun": True}
    save(a.path / "PAYLOADS.json", result)
    save(ROOT / "LATEST-PAYLOADS.json", {"path": str(a.path / "PAYLOADS.json"), "B": pin["B"]})
    print(json.dumps({"B": pin["B"], "jobs": len(jobs), "artifacts": len(artifacts), "errors": errors,
                      "path": str(a.path), "no_CI_rerun_or_local_build": True}))


if __name__ == "__main__":
    main()
