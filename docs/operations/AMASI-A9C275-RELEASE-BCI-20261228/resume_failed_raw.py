"""Resume only an interrupted own-docs upload; reuse all successful Git blobs."""
import base64
import hashlib
import json
import os
import subprocess

import publish_docs as publisher
from immutable_readback import verify

ROOT = publisher.ROOT
OLD = ROOT / "transport/FINAL-RAW-01"
OUT = ROOT / "transport/FINAL-RAW-RECOVERY-01"
OUT.mkdir(parents=True, exist_ok=False)
calls = []


def sha(body):
    return hashlib.sha256(body).hexdigest()


def save(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def api(method, tail, label, payload=None):
    argv = [publisher.GH, "api", "--method", method, "--allow-escape-sequences", "repos/" + publisher.REPO + "/" + tail]
    if payload is not None:
        input_file = OUT / (label + ".input.json")
        save(input_file, payload)
        argv += ["--input", str(input_file)]
    result = subprocess.run(argv, capture_output=True, timeout=120, env=dict(os.environ, GODEBUG="http2client=0"))
    (OUT / (label + ".json")).write_bytes(result.stdout)
    (OUT / (label + ".stderr")).write_bytes(result.stderr)
    calls.append({"argv": argv, "exit": result.returncode, "stdout_sha256": sha(result.stdout), "stderr_sha256": sha(result.stderr), "method": "Explicit own-docs transfer recovery; existing auth unchanged, process-local HTTP1, no automatic retry."})
    save(OUT / "CALLS.json", calls)
    assert result.returncode == 0, (label, "recovery refusal retained; no automatic retry")
    return json.loads(result.stdout)


assert not (OLD / "PUBLISHED.json").exists()
original_calls = json.loads((OLD / "CALLS.json").read_text(encoding="utf-8"))
assert original_calls[-1]["exit"] != 0
previous = json.loads((ROOT / "REMOTE-CURRENT.json").read_text(encoding="utf-8"))
parent = previous["commit"]
assert parent == "6d1c7b2a86bb914f499fe0e336f379abcf9a86f9"
current = api("GET", "git/ref/heads/" + publisher.BRANCH, "ref-before")
assert current["object"]["sha"] == parent
parent_object = json.loads((OLD / "parent.json").read_text(encoding="utf-8"))
assert parent_object["sha"] == parent
names = json.loads((ROOT / "FINAL-RAW-PUBLISH-NAMES.json").read_text(encoding="utf-8"))
index = json.loads((ROOT / "FINAL-RAW-INDEX.json").read_text(encoding="utf-8"))
assert len(names) == len(index["parts"]) == 40
entries, files, reused = [], [], []
for number, name in enumerate(names):
    body = (ROOT / name).read_bytes()
    expected = hashlib.sha1(b"blob " + str(len(body)).encode() + b"\0" + body).hexdigest()
    row = index["parts"][number]
    assert name == row["path"] and len(body) == row["bytes"] and sha(body) == row["sha256"]
    old_response = OLD / ("blob-" + str(number) + ".json")
    old = {}
    if old_response.exists():
        try:
            old = json.loads(old_response.read_bytes())
        except (ValueError, UnicodeDecodeError):
            pass
    if old.get("sha") == expected:
        reused.append({"number": number, "path": name, "git_blob": expected, "original_response_sha256": sha(old_response.read_bytes())})
    else:
        result = api("POST", "git/blobs", "blob-" + str(number), {"content": base64.b64encode(body).decode(), "encoding": "base64"})
        assert result["sha"] == expected
    entries.append({"path": publisher.PREFIX + name, "mode": "100644", "type": "blob", "sha": expected})
    files.append({"path": publisher.PREFIX + name, "bytes": len(body), "sha256": sha(body), "git_blob": expected})
save(OUT / "SUCCESSFUL-ORIGINAL-BLOBS-REUSED.json", reused)
tree = api("POST", "git/trees", "tree", {"base_tree": parent_object["tree"]["sha"], "tree": entries})
commit = api("POST", "git/commits", "commit", {"message": "docs: preserve current B a9c275 original raw evidence after retained transfer refusal", "tree": tree["sha"], "parents": [parent]})
assert api("GET", "git/ref/heads/" + publisher.BRANCH, "ref-prewrite")["object"]["sha"] == parent
api("PATCH", "git/refs/heads/" + publisher.BRANCH, "ref-write", {"sha": commit["sha"], "force": False})
assert api("GET", "git/ref/heads/" + publisher.BRANCH, "ref-after")["object"]["sha"] == commit["sha"]
receipt = {"commit": commit["sha"], "tree": tree["sha"], "parent": parent, "branch": publisher.BRANCH, "prefix": publisher.PREFIX, "files": files, "original_transfer_refusal": str(OLD), "successful_original_blobs_reused": len(reused), "source_or_production_changed": False, "no_auth_or_global_config_change": True}
save(OUT / "PUBLISHED.json", receipt)
save(ROOT / "REMOTE-CURRENT.json", receipt)
verify(OUT, receipt, save)
print(json.dumps({"commit": commit["sha"], "files": len(files), "successful_original_blobs_reused": len(reused), "all_remote_exact": True, "original_refusal_retained": True}, indent=2))
