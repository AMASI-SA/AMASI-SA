"""Reassemble the new Host packet from completed immutable public readbacks."""
from pathlib import Path
import datetime
import hashlib
import json
import zipfile

from acquire import HEAD, ROOT, SOURCE_A, file_sha, save


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


metadata = ROOT / "transport/HOST-METADATA-01"
raw = ROOT / "transport/HOST-RAW-01"
mp, mv = load(metadata / "PUBLISHED.json"), load(metadata / "REMOTE-VERIFIED.json")
rp, rv = load(raw / "PUBLISHED.json"), load(raw / "REMOTE-VERIFIED.json")
assert mp["commit"] == mv["commit"] and rp["commit"] == rv["commit"] and mv["all_bytes_exact"] and rv["all_bytes_exact"]
for directory, publication in [(metadata, mp), (raw, rp)]:
    for index, row in enumerate(publication["files"]):
        path = directory / ("readback-" + str(index) + ".raw")
        assert path.stat().st_size == row["bytes"] and file_sha(path) == row["sha256"]
index = load(metadata / "readback-6.raw")
assert index["deployment_B"] == HEAD and index["source_A6"] == SOURCE_A
mapping = {row["path"][len(rp["prefix"]):]: raw / ("readback-" + str(number) + ".raw") for number, row in enumerate(rp["files"])}
target = ROOT / "HOST-01/REMOTE-REASSEMBLED-HOST.zip"
digest = hashlib.sha256()
length = 0
with target.open("wb") as out:
    for row in index["parts"]:
        path = mapping[row["path"]]
        assert path.stat().st_size == row["bytes"] and file_sha(path) == row["sha256"]
        body = path.read_bytes()
        out.write(body)
        digest.update(body)
        length += len(body)
assert length == index["bytes"] and digest.hexdigest() == index["sha256"]
with zipfile.ZipFile(target) as bundle:
    assert bundle.testzip() is None and len(bundle.namelist()) == index["members"]
    manifest = json.loads(bundle.read("MANIFEST.json"))
    assert len(manifest["payload_rows"]) == index["manifest_rows"]
    for row in manifest["payload_rows"]:
        body = bundle.read(row["path"])
        assert len(body) == row["bytes"] and hashlib.sha256(body).hexdigest() == row["sha256"]
receipt = {"recorded_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(), "deployment_B": HEAD, "source_A6": SOURCE_A, "metadata_commit": mp["commit"], "raw_commit": rp["commit"], "remote_files": len(mp["files"]) + len(rp["files"]), "parts": len(index["parts"]), "archive_bytes": length, "archive_sha256": digest.hexdigest(), "manifest_rows": index["manifest_rows"], "members": index["members"], "all_remote_bytes_and_inner_hashes_CRC_exact": True, "independent_Host_review": "22c9080bed6805977fa31c1717010831d1f73280", "acceptance": "Current original Host inputs only; no global BCI, actual native Cloud, raw HTTP response bodies, deployment, or paid authority acceptance.", "no_additional_GET_or_execution": True}
save(ROOT / "HOST-REMOTE-VERIFIED.json", receipt)
print(json.dumps(receipt, indent=2))
