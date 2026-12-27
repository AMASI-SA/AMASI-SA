"""Read B through the new task-owned Git store; never check out or run code."""
from pathlib import Path
import json
import subprocess
from snapshot_ci import ROOT, inputs, Acquisition, save, sha, utc


def main():
    contract, pin = inputs()
    store = ROOT / "source.git"
    if (store / "objects/info/alternates").exists():
        raise ValueError("Independent Git must not have alternates")
    acquisition = Acquisition(ROOT / "git-binding")
    calls = []

    def git(label, *args, allowed=(0,)):
        argv = ["git", "-c", "maintenance.auto=false", "-c", "gc.auto=0", "--git-dir", str(store), *args]
        began = utc()
        result = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=900)
        (acquisition.path / (label + ".stdout")).write_bytes(result.stdout)
        (acquisition.path / (label + ".stderr")).write_bytes(result.stderr)
        calls.append({"argv": argv, "exit": result.returncode, "started_utc": began, "ended_utc": utc(),
                      "stdout_sha256": sha(result.stdout), "stdout_bytes": len(result.stdout),
                      "stderr_sha256": sha(result.stderr), "stderr_bytes": len(result.stderr)})
        save(acquisition.path / "COMMANDS.json", calls)
        if result.returncode not in allowed:
            raise RuntimeError("Independent Git read failed: " + label)
        return result.stdout

    git("initial-objects", "count-objects", "-vH")
    # Own repository only. Full commit/tree graph; blobs fetched lazily from
    # this remote, never borrowed from another checkout or previous source.
    git("own-promisor-config", "config", "remote.origin.promisor", "true")
    git("own-filter-config", "config", "remote.origin.partialclonefilter", "blob:none")
    git("fetch-exact-B", "fetch", "--no-tags", "--filter=blob:none", "origin", pin["B"])
    actual_tree = git("B-tree", "rev-parse", pin["B"] + "^{tree}").decode().strip()
    if actual_tree != pin["tree"]:
        raise ValueError("B tree differs from root pin")
    A, J, B = contract["source_A2"], contract["source_J"], pin["B"]
    git("J-A-ancestry", "merge-base", "--is-ancestor", J, A)
    git("A-B-ancestry", "merge-base", "--is-ancestor", A, B)
    git("J-A-nonempty", "diff", "--quiet", J, A, allowed=(1,))
    history = git("no-intent-history-J-A", "rev-list", "--full-history", J + ".." + A, "--", "release/release-intent-v5.json")
    if history.strip():
        raise ValueError("Intent exists in J..A full history")
    git("J-A-intent-unchanged", "diff", "--quiet", J, A, "--", "release/release-intent-v5.json")
    git("A-B-only-intent", "diff", "--quiet", A, B, "--", ".", ":(exclude)release/release-intent-v5.json")
    git("A-B-intent-nonempty", "diff", "--quiet", A, B, "--", "release/release-intent-v5.json", allowed=(1,))
    intent_bytes = git("B-intent", "show", B + ":release/release-intent-v5.json")
    if sha(intent_bytes) != contract["candidate_JSON_sha256"]:
        raise ValueError("B intent bytes differ from reviewed candidate pin")
    intent = json.loads(intent_bytes)
    if (intent["source_git_sha"] != A or intent["source_base_git_sha"] != J
            or intent["runtime_identity"]["release_id"] != contract["runtime_release_id"]
            or intent["client_environment"]["REACT_APP_BACKEND_URL"]["value"] != contract["public_client_origin"]):
        raise ValueError("B intent source/base/RG/origin binding mismatch")
    trees = {}
    for label, commit in (("J", J), ("A2", A), ("B", B)):
        raw = git(label + "-full-tree-records", "ls-tree", "-rz", "--full-tree", commit)
        records = []
        for value in raw.split(b"\0"):
            if not value:
                continue
            header, name = value.split(b"\t", 1)
            mode, kind, oid = header.decode().split()
            records.append({"path": name.decode("utf-8"), "mode": mode, "type": kind, "oid": oid})
        save(acquisition.path / (label + "-TREE.json"), records)
        trees[label] = {"sha": git(label + "-tree-sha", "rev-parse", commit + "^{tree}").decode().strip(),
                        "records": len(records), "records_raw_sha256": sha(raw)}
    git("B-commit", "cat-file", "-p", B)
    git("B-workflow", "show", B + ":" + contract["workflow_path"])
    result = {"pin": pin, "A2": A, "J": J, "trees": trees, "intent_bytes": len(intent_bytes),
              "intent_sha256": sha(intent_bytes), "RG": contract["runtime_release_id"],
              "backend_manifest_files": len(intent["backend_runtime_source"]["files"]),
              "critical_files": len(intent["critical_file_hashes"]),
              "git_metadata_and_required_blobs_independently_fetched": True,
              "all_other_source_blobs_materialized": False,
              "no_alternates_or_old_cache": True, "no_code_or_adapter_execution": True,
              "CI_checkout_is_separate_raw_log_proof_still_required": True,
              "path": str(acquisition.path)}
    save(acquisition.path / "BINDING.json", result)
    save(ROOT / "LATEST-GIT-BINDING.json", {"path": str(acquisition.path / "BINDING.json"), "B": B})
    print(json.dumps(result))


if __name__ == "__main__":
    main()
