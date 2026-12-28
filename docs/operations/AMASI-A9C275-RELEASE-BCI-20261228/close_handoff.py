"""Close the data-custody task without granting native or production authority."""
import datetime
import json
from acquire import HEAD, ROOT, SOURCE_A, TREE, file_sha, save


def load(name):
    return json.loads((ROOT / name).read_text(encoding="utf-8"))


report = load("FINAL-REPORT.json")
remote = load("FINAL-REMOTE-VERIFIED.json")
host = load("HOST-REMOTE-VERIFIED.json")
peer = load("CURRENT-BCI-REVIEW.json")
assert report["deployment_B"] == remote["deployment_B"] == host["deployment_B"] == peer["deployment_B"] == HEAD
assert remote["all_remote_bytes_and_published_inner_hashes_CRC_exact"]
assert host["all_remote_bytes_and_inner_hashes_CRC_exact"]
assert peer["reported_closure_commit"] == "544794c151b40e1414a17c98fc0cbee3543876f3"
handoff = {
    "task": "INTEGRATED-A9C275-RELEASE-BCI-20261228", "recorded_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    "verdict": "QUALIFIED_CURRENT_ORIGINAL_BCI_HOST_DATA_CUSTODY_AND_REVIEW_CLOSED",
    "deployment_B": HEAD, "B_tree": TREE, "source_A6": SOURCE_A, "source_A6_tree": report["source_A6_tree"], "base_at_freeze": report["base"], "runtime_release_id": report["runtime_release_id"], "Draft_release_PR": 2618,
    "workflows": {"total": report["workflow_count"], "states": report["workflow_conclusions"], "all_original_attempt1": report["all_attempt1"]},
    "jobs": {"total": report["jobs_count"], "states": report["job_conclusions"]}, "checks": {"total": report["checks_count"], "states": report["check_conclusions"]}, "required4_success": report["required4_success"],
    "actual_checkout_qualifications": report["actual_checkouts"], "actual_commit_objects": report["actual_Git_objects"],
    "XML": {"files": report["XML_files"], "actual_testcase_instances": report["fresh_B_XML_case_instances"], "failures": report["XML_failures"], "errors": report["XML_errors"], "skips": report["XML_skips"], "declared_header_total": report["XML_declared_header_total"], "header_surplus_not_extra_tests": report["XML_header_surplus"]},
    "artifact_ZIPs": report["original_artifact_ZIPs"], "run_log_ZIPs": report["original_whole_run_ZIPs"], "annotations": {"total": report["global_annotations_count"], "levels": report["global_annotation_levels"], "specific_CodeQL_observations": "CODEQL-ORIGINAL-TRANSITION.json"},
    "full_remote": remote, "Host_remote": host, "Host_review": load("CURRENT-HOST-REVIEW.json"), "BCI_review": peer, "upload_transport_recovery": load("UPLOAD-RECOVERY-ADDENDUM.json"),
    "qualifications": [
        "The six skipped jobs/checks and conditionally skipped Creator workflow have no execution proof. Quiet skip/deselection contexts remain distinct from zero XML skips.",
        "XML observations repeat scoped executions and are not unique tests; header surplus is retained separately. New attribution is supported by fresh whole-module execution without invented per-node XML.",
        "Original CodeQL states on the same check ID and global warning annotations are separate. Per-job Linux/Python/toolchain evidence does not establish a single environment for every job.",
        "The failed 997294-byte ZIP and zero-byte Gateway log transfers remain explicitly classified. One failed immutable ZIP transfer was recovered using process-local HTTP1; the Gateway log was recovered from an already-fetched original run ZIP. No successful original payload was downloaded twice or CI execution retried.",
        "One signed download query in original failed stderr remains unchanged privately on D; an explicitly labeled query-redacted copy and original hash/length are public. Positive evidence was not rewritten.",
        "The initial/current acquisition-helper hashes describe separate transport stages; the b547c5b addendum preserves that distinction without rewriting the frozen original packet.",
        "Host package/TAR/HTTP assertion evidence is not actual Emergent Cloud deployment evidence; raw response bodies/counts and a complete isolated package listing were not retained. Three fail-closed prebuild diagnostics per Host remain distinct from later package-health proof.",
        "Any synthetic benchmark is fixture evidence rather than production latency. Native source-only module execution is not paid-provider or SAR15000 native hard-cap proof. Remaining commitments/monetary lag and captured catalog limitations remain.",
        "Independent review disclosed earlier R4/integration authorship and covers evidence/custody/coverage, not semantic self-approval. Its upstream raw-pending state at review freeze is preserved; this receipt closes custody later.",
        "SourceCI, candidate INPUT, old B results, actual native Cloud, actual ChatGPT tool acceptance, production verification, and paid authority remain separate layers."
    ],
    "source_or_production_mutated_by_collector": False,
    "CI_rerun_dispatch_cancel_or_waiver": False,
    "native_Code_guard_lease_merge_publish_activation_or_business_write": False,
    "next": "Root alone rechecks authoritative current production and owner browser handback, performs any authorized original isolated native rehearsal, and requests any separately required concrete publication approval. This collection grants no publication or paid authority."
}
save(ROOT / "HANDOFF.json", handoff)
status = load("STATUS.json")
status.update({"phase": "CURRENT_B_ORIGINAL_CI_HOST_REMOTE_CUSTODY_AND_QUALIFIED_REVIEW_CLOSED", "recorded_utc": handoff["recorded_utc"], "final_report": "FINAL-REPORT.json", "final_handoff": "HANDOFF.json", "full_raw_commit": remote["raw_commit"], "full_metadata_commit": remote["metadata_commit"], "current_BCI_independent_review": peer["reported_closure_commit"], "Host_independent_review": "22c9080bed6805977fa31c1717010831d1f73280", "next": handoff["next"], "production_changed_by_collector": False})
save(ROOT / "STATUS.json", status)
names = ["HANDOFF.json", "STATUS.json", "FINAL-REMOTE-VERIFIED.json", "HOST-REMOTE-VERIFIED.json", "CURRENT-BCI-REVIEW.json", "CURRENT-HOST-REVIEW.json", "COLLECTOR-TRANSPORT-ADDENDUM.json", "record_collector_transport_addendum.py", "verify_final_transport.py", "verify_host_remote.py", "close_handoff.py", "immutable_readback.py", "PUBLISHER-HTTP1-TRANSPORT.json", "UPLOAD-RECOVERY-ADDENDUM.json", "record_upload_recovery.py", "resume_failed_raw.py", "transport/FINAL-RAW-01/CALLS.json"]
assert all((ROOT / name).is_file() for name in names)
save(ROOT / "HANDOFF-PUBLISH-NAMES.json", names)
print(json.dumps({"deployment_B": HEAD, "raw_commit": remote["raw_commit"], "handoff_sha256": file_sha(ROOT / "HANDOFF.json"), "closure_files": len(names), "production_changed_by_collector": False}, indent=2))
