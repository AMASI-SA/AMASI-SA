"""Record the original HTTP400 docs transfer and exact-payload resumption."""
import json
import re
from acquire import HEAD, ROOT, file_sha, save

old = ROOT / "transport/FINAL-RAW-01"
recovery = ROOT / "transport/FINAL-RAW-RECOVERY-01"
publication = json.loads((recovery / "PUBLISHED.json").read_text(encoding="utf-8"))
verification = json.loads((recovery / "REMOTE-VERIFIED.json").read_text(encoding="utf-8"))
assert publication["commit"] == verification["commit"] and verification["all_bytes_exact"]
calls = json.loads((old / "CALLS.json").read_text(encoding="utf-8"))
assert calls[-1]["exit"] == 1
stderr = (old / "blob-9.stderr").read_bytes()
status = re.search(rb"HTTP\s+(\d{3})", stderr)
assert status and status.group(1) == b"400"
assert file_sha(old / "blob-9.input.json") == file_sha(recovery / "blob-9.input.json")
assert publication["successful_original_blobs_reused"] == 9
assert not (old / "PUBLISHED.json").exists()
save(ROOT / "UPLOAD-RECOVERY-ADDENDUM.json", {
    "deployment_B": HEAD,
    "scope": "Own task-document transport only; the frozen original CI report/risk/archive was not rewritten.",
    "original_stage": str(old),
    "original_failed_blob_number": 9,
    "original_failed_part": "FINAL-RAW-PARTS/B-A9C275.part010",
    "original_exit": 1,
    "original_HTTP_status": 400,
    "original_stderr_bytes": len(stderr),
    "original_stderr_sha256": file_sha(old / "blob-9.stderr"),
    "original_stdout_sha256": file_sha(old / "blob-9.json"),
    "original_and_successful_recovery_input_byte_exact": True,
    "input_sha256": file_sha(old / "blob-9.input.json"),
    "successful_original_Git_blobs_reused_without_POST": 9,
    "recovered_raw_commit": publication["commit"],
    "recovery_parent": publication["parent"],
    "all_40_readbacks_byte_exact": True,
    "first_failure_preserved_unchanged": True,
    "no_commit_or_ref_from_failed_upload_stage_was_written": True,
    "no_credential_config_or_CI_execution_change": True,
    "no_source_B_production_native_or_paid_action": True
})
print(json.dumps({"raw_commit": publication["commit"], "successful_blobs_reused": 9, "identical_failed_recovery_input": True, "addendum_sha256": file_sha(ROOT / "UPLOAD-RECOVERY-ADDENDUM.json")}, indent=2))
