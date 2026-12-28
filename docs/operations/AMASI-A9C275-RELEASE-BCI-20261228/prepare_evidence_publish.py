"""Prepare only task documentation publication; no source or CI mutation."""
from pathlib import Path
import hashlib
import json

ROOT = Path(__file__).resolve().parent
OLD = Path(r"D:\CodexTaskEvidence\AMASI\INTEGRATED_E9D8_RELEASE_BCI_20261228\r11_port_after_guard")
before = (OLD / "publish_docs.py").read_bytes()
text = before.decode("utf-8")
text = text.replace("codex/amasi-integrated-e9d8-release-ci-evidence-20261228", "codex/amasi-a9c275-release-ci-evidence-20261228")
text = text.replace("AMASI-INTEGRATED-E9D8-RELEASE-BCI-20261228", "AMASI-A9C275-RELEASE-BCI-20261228")
text = text.replace("currentB", "current A6 B a9c275")
compile(text, str(ROOT / "publish_docs.py"), "exec")
(ROOT / "publish_docs.py").write_text(text, encoding="utf-8")
(ROOT / "PUBLISHER-PROVENANCE.json").write_text(json.dumps({"template": str(OLD / "publish_docs.py"), "template_sha256": hashlib.sha256(before).hexdigest(), "output_sha256": hashlib.sha256((ROOT / "publish_docs.py").read_bytes()).hexdigest(), "changes": "New dedicated documentation branch/prefix/message only; no old receipts, refs, payloads or source acceptance copied."}, indent=2) + "\n", encoding="utf-8")
print(json.dumps({"branch": "codex/amasi-a9c275-release-ci-evidence-20261228", "production_changed": False}))
