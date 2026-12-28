"""Verify the new current-B packet using already-fetched immutable bytes only."""
import datetime
import hashlib
import json
import zipfile

from acquire import HEAD, ROOT, SOURCE_A, TREE, file_sha, save


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


metadata = ROOT / "transport/FINAL-METADATA-01"
raw = ROOT / "transport/FINAL-RAW-RECOVERY-01"
mp, mv = load(metadata / "PUBLISHED.json"), load(metadata / "REMOTE-VERIFIED.json")
rp, rv = load(raw / "PUBLISHED.json"), load(raw / "REMOTE-VERIFIED.json")
assert mp["commit"] == mv["commit"] and rp["commit"] == rv["commit"] and mv["all_bytes_exact"] and rv["all_bytes_exact"]
assert len(mp["files"]) == 8
for directory, publication in [(metadata, mp), (raw, rp)]:
    for number, row in enumerate(publication["files"]):
        path = directory / ("readback-" + str(number) + ".raw")
        assert path.stat().st_size == row["bytes"] and file_sha(path) == row["sha256"]
index = load(metadata / "readback-5.raw")
assert index["deployment_B"] == HEAD and index["source_A6"] == SOURCE_A
assert len(index["parts"]) == len(rp["files"])
mapping = {row["path"][len(rp["prefix"]):]: raw / ("readback-" + str(number) + ".raw") for number, row in enumerate(rp["files"])}
target = ROOT / "REMOTE-REASSEMBLED-A9C275-CI.zip"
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
    manifest_raw = bundle.read("FINAL-MANIFEST.json")
    assert hashlib.sha256(manifest_raw).hexdigest() == load(metadata / "readback-4.raw")["manifest_sha256"]
    manifest = json.loads(manifest_raw)
    assert len(manifest["payload_rows"]) == index["manifest_rows"]
    for row in manifest["payload_rows"]:
        body = bundle.read(row["path"])
        assert len(body) == row["bytes"] and hashlib.sha256(body).hexdigest() == row["sha256"]
    assert len(manifest["private_negative_stderr_redactions"]) == index["private_originals_query_redacted"]
    for row in manifest["private_negative_stderr_redactions"]:
        assert row["original_private_path"] not in bundle.namelist()
        published = bundle.read(row["published_path"])
        assert b"REDACTED_SIGNED_QUERY" in published and hashlib.sha256(published).hexdigest() == row["published_sha256"]
        private = ROOT / row["original_private_path"]
        assert private.stat().st_size == row["original_bytes"] and file_sha(private) == row["original_sha256"]
receipt = {"recorded_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(), "deployment_B": HEAD, "B_tree": TREE, "source_A6": SOURCE_A, "metadata_commit": mp["commit"], "raw_commit": rp["commit"], "prefix": rp["prefix"], "remote_files": len(mp["files"]) + len(rp["files"]), "parts": len(index["parts"]), "archive_bytes": length, "archive_sha256": digest.hexdigest(), "members": index["members"], "manifest_rows": index["manifest_rows"], "all_remote_bytes_and_published_inner_hashes_CRC_exact": True, "private_negative_stderr_redactions": len(manifest["private_negative_stderr_redactions"]), "original_private_stderr_still_exact_on_D": True, "method": "Reassembly and verification from already-fetched immutable public HTTPS readbacks; no further GET or CI/test execution.", "acceptance": "Current original BCI/Host data only; no actual native Cloud, deployment, activation, or paid authority acceptance."}
save(ROOT / "FINAL-REMOTE-VERIFIED.json", receipt)
print(json.dumps(receipt, indent=2))
