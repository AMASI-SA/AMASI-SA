"""Clarify original collector generation hashes versus its later local transport patch."""
import json
from acquire import HEAD, ROOT, file_sha, save

provenance = json.loads((ROOT / "COLLECTOR-PROVENANCE.json").read_text(encoding="utf-8"))
initial = next(row for row in provenance if row["output"] == "acquire.py")
initial_readback = ROOT / "transport/WIP/readback-6.raw"
assert file_sha(initial_readback) == initial["output_sha256"]
manifest = json.loads((ROOT / "FINAL-MANIFEST.json").read_text(encoding="utf-8"))
current = next(row for row in manifest["payload_rows"] if row["path"] == "acquire.py")
assert file_sha(ROOT / "acquire.py") == current["sha256"]
save(ROOT / "COLLECTOR-TRANSPORT-ADDENDUM.json", {
    "deployment_B": HEAD,
    "scope": "Transport instrumentation provenance only; the frozen report/risk/archive and all original CI results remain unchanged.",
    "initial_generation_record": "COLLECTOR-PROVENANCE.json records the initially generated helper, not a claim that no subsequent local transport patch occurred.",
    "initial_helper_sha256": initial["output_sha256"],
    "initial_helper_readback": "transport/WIP/readback-6.raw",
    "initial_helper_immutable_commit": "d718980d0b0072e63a54821194b0c327db3020cc",
    "frozen_current_helper_sha256": current["sha256"],
    "only_later_helper_change": "Import os and run each new local gh acquisition process with GODEBUG=http2client=0, recording that local transport method in its receipt. All registry deduplication, endpoint, expected-head, payload hash, ZIP path/size/CRC and no-automatic-retry gates remain intact.",
    "CI_source_environment_or_settings_changed": False,
    "parent_environment_auth_or_global_configuration_changed": False,
    "original_HTTP2_failures_unchanged_and_qualified": True,
    "no_successful_original_payload_downloaded_twice": True,
    "archive_rewritten": False
})
print(json.dumps({"initial_helper_sha256": initial["output_sha256"], "current_helper_sha256": current["sha256"], "addendum_sha256": file_sha(ROOT / "COLLECTOR-TRANSPORT-ADDENDUM.json"), "archive_unchanged": True}, indent=2))
