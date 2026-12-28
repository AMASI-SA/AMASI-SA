"""Close only current A6 SourceCI custody after all immutable readbacks pass."""
from pathlib import Path
import datetime
import hashlib
import json

ROOT = Path(__file__).resolve().parent


def load(name):
    return json.loads((ROOT / name).read_text(encoding="utf-8"))


def save(name, value):
    (ROOT / name).write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def main():
    verified = load("REMOTE-FINAL-VERIFIED.json")
    assert verified["all31remote_files_exact"] and verified["all1042members1041hashes_CRC_exact"]
    assert verified["source"] == "6323a799bcc342a6b681d1fd81355c8bbcc97e38"
    assert verified["raw_commit"] == "d2b55d3a5021418e09c05287868b3d5271d57f1c"
    handoff = load("HANDOFF.json")
    handoff["custody_status"] = "CLOSED: metadata seven files and raw twenty-four parts independently read back, reassembled, hashed, and CRC-checked."
    handoff["transport_qualification"] = "The first Contents readback failed with stream CANCEL after 581979 bytes. That exit, stderr, and partial payload remain unchanged. Successful public immutable HTTPS recovery proved the failed payload is an exact prefix; no repush or repeated Actions acquisition was performed."
    handoff["review_time_qualification"] = "Independent SourceCI review b5f237a530d60c78dead9f263a40b4079763ccd7 closed while upstream remote raw custody was pending. This later custody receipt does not rewrite that historical review state."
    handoff["independent_review_report_sha256"] = "515fb9b8352b3aab1ba87f2e5361e04e064fd1eec6f1f347f9cbd9eedb7cbae6"
    handoff["independent_candidate_review"] = "bd9cb6ca4a438cd7dad3ba0e390a0aff13db43da: qualified INPUT ONLY."
    handoff["limits"] = [
        "Six skipped jobs and six skipped checks have no execution proof. XML instances are repeated scoped observations, not unique test totals.",
        "The frozen risk text contains a template wording error. The immutable addendum states Snapchat MCP 481 passed/29 skipped and Security 57 passed/104 skipped in their separate actual job contexts.",
        "Declared XML headers exceed actual testcase nodes by 483; the surplus is not extra test execution.",
        "The new attribution target reports 946 passed across whole modules without per-node XML. Source249 Green16/COMPAT38 and old Source/B evidence were not adopted as A6 acceptance.",
        "Native163 is source-only; the 1373.493979ms cold benchmark is synthetic fixture evidence, not production latency or a SAR15000 native hard-cap proof.",
        "This source CI closure grants no future B, Host, Emergent native rehearsal, publication, activation, or business-write acceptance."
    ]
    save("HANDOFF.json", handoff)
    status = load("STATUS.json")
    status.update({
        "phase": "FRESH_A6_ORIGINAL_SOURCECI_CUSTODY_AND_INDEPENDENT_REVIEW_CLOSED",
        "recorded_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "raw_remote_commit": verified["raw_commit"],
        "metadata_remote_commit": verified["metadata_commit"],
        "raw_bytes": verified["raw_bytes"],
        "raw_sha256": verified["raw_sha256"],
        "independent_sourceCI_review": verified["independent_review"],
        "independent_candidate_input_review": handoff["independent_candidate_review"],
        "all31_files_24parts_1042CRC_1041hashes_verified": True,
        "quiet_wording_correction": "Separate frozen addendum: Snapchat MCP 481P29SKIP; Security 57P104SKIP. Original archive/report/risk unchanged.",
        "next": "No further current-source Actions GET or test execution is needed. Root alone evaluates current production, future B composition/testing, owner browser handback, and any separately authorized concrete publication.",
        "source_or_production_changed": False,
    })
    save("STATUS.json", status)
    names = [
        "HANDOFF.json", "REMOTE-FINAL-VERIFIED.json", "STATUS.json",
        "verify_final_transport.py", "recover_final_raw_readback.py", "close_final_handoff.py",
        "transport/FINAL-RAW-01/PUBLISHED.json", "transport/FINAL-RAW-01/CALLS.json",
        "transport/FINAL-RAW-01/readback-0.raw", "transport/FINAL-RAW-01/readback-0.stderr",
        "transport/FINAL-RAW-READBACK-RECOVERY-01/RECOVERY-START.json",
        "transport/FINAL-RAW-READBACK-RECOVERY-01/RECEIPTS.json",
        "transport/FINAL-RAW-READBACK-RECOVERY-01/REMOTE-VERIFIED.json",
    ]
    for name in names:
        assert (ROOT / name).is_file()
    save("FINAL-CLOSURE-PUBLISH-NAMES.json", names)
    print(json.dumps({"source": verified["source"], "raw_commit": verified["raw_commit"], "handoff_sha256": hashlib.sha256((ROOT / "HANDOFF.json").read_bytes()).hexdigest(), "publication_names": len(names), "source_or_production_changed": False}, indent=2))


if __name__ == "__main__":
    main()
