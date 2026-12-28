import datetime, hashlib, json, os, pathlib, sys, tempfile, urllib.request

url = "https://raw.githubusercontent.com/AMASI-SA/AMASI-SA/40f2e4b43e5239ae7a706f9b0f73af615b9ee54c/docs/operations/AMASI-AI-MANAGEMENT-20261226/A23-B8CC3-RELEASE-PREPARATION/NATIVE-INPUTS/BOOTSTRAP.py"
root = pathlib.Path(tempfile.mkdtemp(prefix="amasi-a23b8cc-bootstrap-", dir="/tmp")).resolve()
assert root.parent == pathlib.Path("/tmp").resolve()
receipt = {"state": "PINNED_BOOTSTRAP_DOWNLOAD_BEFORE_EXEC", "url": url, "root": str(root), "expected_bytes": 8597, "expected_sha256": "3028742c0904049fc5575d8b51dec77e7d18a298a871f68910c4ba1a48267f1e", "utc": datetime.datetime.now(datetime.timezone.utc).isoformat()}
(root / "DOWNLOAD-START.json").write_text(json.dumps(receipt, indent=2) + "\n")
print(json.dumps({"state": receipt["state"], "root": str(root)}), flush=True)
try:
    with urllib.request.urlopen(url, timeout=30) as response:
        raw = response.read(8598)
    assert len(raw) == receipt["expected_bytes"] and hashlib.sha256(raw).hexdigest() == receipt["expected_sha256"], "Pinned bootstrap differs; no target execution"
    target = root / "BOOTSTRAP.py"
    target.write_bytes(raw)
    assert target.read_bytes() == raw
    (root / "DOWNLOAD-VERIFIED.json").write_text(json.dumps({**receipt, "state": "VERIFIED_EXACT_BOOTSTRAP_BEFORE_EXEC"}, indent=2) + "\n")
    os.execv(sys.executable, [sys.executable, "-B", str(target)])
except BaseException as error:
    (root / "DOWNLOAD-OR-EXEC-REFUSAL.json").write_text(json.dumps({"state": "REFUSED_NO_RETRY", "type": type(error).__name__, "message": str(error)}, indent=2) + "\n")
    raise
