"""Bind data-only original CI collectors to current B, starting with an empty cache."""
from pathlib import Path
import hashlib
import json

ROOT = Path(__file__).resolve().parent
OLD = Path(r"D:\CodexTaskEvidence\AMASI\INTEGRATED_E9D8_RELEASE_BCI_20261228\r11_port_after_guard")
INPUT = Path(r"D:\CodexTaskEvidence\AMASI\FINANCIAL_VIEW_RELEASE_QOYOD82_20261228\A6-D511\ROOT-FROZEN-B-INPUTS.json")
OLD_B = "e9d8b1b3e9d399d006d64559496d56ab0068e487"
OLD_BT = "acd8920057a5a2fabe487adf6ce11bbc3f143806"
OLD_A = "7893bd5328ae004617b9ee33ba721feda57ba447"
B = "a9c275e24193614cf4c6c34c9aef347f4d32a3c9"
BT = "b66bf67cec8e754d755ae6ff621172df418425e9"
A = "6323a799bcc342a6b681d1fd81355c8bbcc97e38"
AT = "d511f9cee0f23fa3720c26c1a4bc6bc776ef2830"


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def save(name, value):
    (ROOT / name).write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


assert not (ROOT / "GET-REGISTRY.json").exists() and not (ROOT / "snapshots").exists()
raw = INPUT.read_bytes()
frozen = json.loads(raw)
assert frozen["intent_B"] == B and frozen["intent_B_tree"] == BT
assert frozen["source_A6"] == A and frozen["source_tree"] == AT and frozen["B_sole_parent"] == A
assert frozen["candidate_sha256"] == "dc7125c7eedd5ff28d59133c9d85f103363d0de06d3ef22bf413a189cb480c52"
(ROOT / "ROOT-FROZEN-B-INPUTS.json").write_bytes(raw)
pin = {
    "deployment_B": B, "B_tree": BT, "source_A6": A, "source_A6_tree": AT,
    "base": frozen["base"], "runtime_release_id": frozen["runtime_release_id"],
    "source_candidate_JSON_sha256": frozen["candidate_sha256"],
    "source_candidate_JSON_bytes": frozen["candidate_bytes"],
    "source_candidate_as_input_only": r"D:\CodexTaskEvidence\AMASI\INTEGRATED_A6_D511_SOURCE_CI_20261228\r11_port_after_guard\candidate-early\candidate-source.json",
    "release_PR": 2618, "root_input_sha256": sha(raw),
    "acceptance": "WIP_B_ORIGINAL_CI_CAPTURE_NOT_PUBLICATION_READY",
    "no_sourceCI_or_old_B_payloads_reused_as_current_B_results": True,
}
save("PIN.json", pin)
provenance = []
for name in ["acquire.py", "capture_snapshot.py", "capture_snapshot_v2.py", "capture_completed.py", "audit_current.py", "summarize_latest.py"]:
    before = (OLD / name).read_bytes()
    text = before.decode("utf-8")
    for previous, current in [(OLD_B, B), (OLD_BT, BT), (OLD_A, A), ("source_A5", "source_A6"), ("SourceA5", "SourceA6"), ("sourceA5", "sourceA6"), ("pulls/2616", "pulls/2618"), ("'PR':2616", "'PR':2618")]:
        text = text.replace(previous, current)
    if name in ["capture_snapshot.py", "capture_snapshot_v2.py"]:
        text = text.replace("argv=[GH,'api','repos/'", "argv=[GH,'api','--allow-escape-sequences','repos/'")
    if name == "capture_completed.py":
        text = text.replace("'candidate_early_reused_from_registry':True", "'current_B_successful_GETs_reused_from_own_registry':True")
    compile(text, str(ROOT / name), "exec")
    (ROOT / name).write_text(text, encoding="utf-8")
    provenance.append({"template": str(OLD / name), "template_sha256": sha(before), "output": name, "output_sha256": sha((ROOT / name).read_bytes()), "changes": "Explicit current B/source A6/tree/PR labels and bounded data-only CLI; no registry, run metadata, payload, or old acceptance copied."})
save("COLLECTOR-PROVENANCE.json", provenance)
save("STATUS.json", {
    "task": "INTEGRATED-A9C275-RELEASE-BCI-20261228", "phase": "INITIAL_ORIGINAL_CURRENT_B_CI_CAPTURE",
    "pin": pin, "owner_Actions_GET": "r11_port_after_guard only",
    "reviewers": "shared_memory original Host/current BCI from local captured bytes; metadata_capture_ff B lineage, no duplicate Actions GET",
    "next": "Capture original current-B workflows without a fixed count, then prioritize actual Host20/24 payloads and provide their sealed subset for independent review. Full terminal BCI remains separate from SourceCI and native/publication acceptance.",
    "production_changed": False, "no_App_guard_native_lease_publish_or_flags": True,
})
print(json.dumps({"deployment_B": B, "source_A6": A, "collectors": len(provenance), "old_payloads_copied": False}, indent=2))
