"""Original Host CI filesystem identity assertions; no application startup.

Not executed by the author. Root's future Linux runner uses its owned Gitless clone.
"""
from __future__ import annotations
import argparse
import json
import re
import sys
from pathlib import Path

def require(condition, message):
    if not condition:
        raise RuntimeError(message)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("clone")
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--source-base-sha", required=True)
    parser.add_argument("--runtime-release-id", required=True)
    args = parser.parse_args()
    A, J, RG = args.source_sha, args.source_base_sha, args.runtime_release_id
    require(bool(re.fullmatch("[0-9a-f]{40}", A)) and bool(re.fullmatch("[0-9a-f]{40}", J)) and A != J,
            "explicit exact A/J required")
    require(bool(re.fullmatch("rg5-[0-9a-f]{64}", RG)), "explicit exact RG required")
    root = Path(args.clone).resolve(strict=True)
    require(root == Path.cwd().resolve() and not (root / ".git").exists(), "expected owned Gitless clone cwd")
    sys.path.insert(0, str(root))
    sys.path.insert(0, str(root / "backend"))
    from frontend_build_identity import read_frontend_build_identity, read_frontend_reproducibility_proof
    from release_identity import read_release_identity, release_health_payload
    from release_protocol_v5 import BACKEND_RUNTIME_SOURCE_SCOPE, RELEASE_CONTROL_SOURCE_SCOPE, source_manifest_summary
    from scripts.emergent_deployment_adapter import _assert_isolated_backend_health
    intent = json.loads((root / "release/release-intent-v5.json").read_text(encoding="utf-8"))
    metadata = json.loads((root / "frontend/build/build-meta.json").read_text(encoding="utf-8"))
    identity = json.loads((root / "backend/release_identity.json").read_text(encoding="utf-8"))
    frontend = read_frontend_build_identity(expected_git_sha=A, require_git_source=False)
    proof = read_frontend_reproducibility_proof(frontend_build=frontend)
    health, payload = read_release_identity(), release_health_payload()
    require(isinstance(metadata, dict), "metadata must be JSON object")
    require(frontend == intent["frontend_build"], "frontend manifest mismatch")
    require(proof == intent["frontend_reproducibility"], "two-build reproducibility proof mismatch")
    require(identity == intent["runtime_identity"], "materialized identity mismatch")
    require(identity["source_git_sha"] == intent["source_git_sha"] == A, "A mismatch")
    require(identity["source_base_git_sha"] == intent["source_base_git_sha"] == J, "J mismatch")
    require(identity["release_id"] == RG, "RG mismatch")
    require(identity["frontend_build"]["artifact_tree_sha256"] == intent["frontend_build"]["artifact_tree_sha256"], "artifact mismatch")
    require(identity["critical_file_hashes"] == intent["critical_file_hashes"], "critical files mismatch")
    require(frontend["toolchain"]["node"] == "22.23.2" and frontend["toolchain"]["yarn"] == "1.22.22", "governed toolchain mismatch")
    for name in ("verified_identity_available", "backend_runtime_source_verified", "release_control_source_bound",
                 "critical_file_hashes_match", "frontend_build_verified"):
        require(health[name] is True, name + " is not true")
    require(health["release_id"] == RG and health["source_git_sha"] == A and health["source_base_git_sha"] == J, "health mismatch")
    for name, scope, label in (("backend_runtime_source", BACKEND_RUNTIME_SOURCE_SCOPE, "Backend runtime source"),
                               ("release_control_source", RELEASE_CONTROL_SOURCE_SCOPE, "Release control source")):
        require(health[name] == source_manifest_summary(intent[name], expected_scope=scope, label=label), name + " summary mismatch")
        require("files" not in health[name] and "tombstones" not in health[name], "unsummarized health manifest")
    _assert_isolated_backend_health(health, payload)
    print(json.dumps({"original_CI_identity_assertions": "PASS", "A": A, "J": J, "RG": RG,
                      "governed_node": "22.23.2", "governed_yarn": "1.22.22",
                      "frontend_artifact_tree_sha256": frontend["artifact_tree_sha256"]}, sort_keys=True))

if __name__ == "__main__":
    main()
