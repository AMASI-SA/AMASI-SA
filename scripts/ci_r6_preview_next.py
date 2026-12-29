"""Preparation-only offline R6 controller. Root must bind/review actual input bytes before CI."""
import argparse
import collections
import hashlib
import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
import traceback
import xml.etree.ElementTree as ET

BASE = "f166a1adb13d8ae2c99cf3ce4be5342a8fe95266"
TREE = "9ccd8e06358ab6104e8c59a8d394b3136f228ef1"
BRANCH = "codex/amasi-ai-followups-native-ci-20261230"
PACKET_ROOT = "docs/operations/AMASI-AI-MANAGEMENT-20261226/R2-R4-R6-NEXT-INPUTS/r6/"
COMMON_ROOT = "docs/operations/AMASI-AI-MANAGEMENT-20261226/R2-R4-R6-NEXT-INPUTS/"
HELPER_SHA256 = "2cfbbd4c8b1291c4e2583d8ace838a3aa057fe152acda4418971c65665913d19"
CODE_FILES = {".github/workflows/r246-integration-native.yml", "scripts/ci_r6_preview_next.py",
              "scripts/ci_r4_task_memory_next.py", COMMON_ROOT + "COMBINED-SIX-FILES-01.patch",
              *[PACKET_ROOT + name for name in ("INPUTS.json", "EXPECTED-CASES-01.json",
                  "OFFLINE-WORKER-01.py", "test_mezan_mcp_products_price_matrix.py")]}


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def main(args):
    assert not sys.flags.optimize and sys.dont_write_bytecode
    assert sys.version_info[:2] == (3, 11)
    assert re.fullmatch(r"[0-9a-f]{40}", BASE) and re.fullmatch(r"[0-9a-f]{40}", TREE)
    assert re.fullmatch(r"[0-9a-f]{40}", args.code_sha)
    assert os.environ["GITHUB_REF_NAME"] == BRANCH and os.environ["GITHUB_EVENT_NAME"] == "push"
    code, subject = args.code.resolve(), args.subject.resolve()
    assert code != subject and code.parent == subject.parent
    assert Path(__file__).resolve() == code / "scripts/ci_r6_preview_next.py"
    assert args.packet.resolve() == code / (PACKET_ROOT + "INPUTS.json")
    helper = code / "scripts/ci_r4_task_memory_next.py"
    assert not helper.is_symlink() and helper.resolve().is_relative_to(code)
    assert digest(helper.read_bytes()) == HELPER_SHA256
    spec = importlib.util.spec_from_file_location("_reviewed_r4_capture_only", helper)
    support = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(support)
    # This exact reviewed helper imports stdlib only; its __main__/worker/Mongo paths are not called.
    args.out.mkdir(exist_ok=False)
    out = args.out.resolve()
    save, file_under = support.save, support.file_under
    capture = support.Capture(out)
    inputs = json.loads(args.packet.read_bytes())
    assert inputs["base_sha"] == BASE and inputs["base_tree"] == TREE and set(inputs["code_files"]) == CODE_FILES
    save(out / "INPUTS.json", inputs)
    error, outcome = None, "NOT_RUN"
    try:
        versions = {name: importlib.metadata.version(name) for name in inputs["version_packages"]}
        save(out / "VERSIONS.json", {"python": sys.version, "packages": versions})
        assert versions == inputs["version_packages"]
        def git(label, repo, *command):
            return capture.call(label, ["git", "-C", str(repo), *command])[1]
        assert git("code-head", code, "rev-parse", "HEAD").strip().decode() == args.code_sha
        assert not git("code-clean", code, "status", "--porcelain", "--untracked-files=no").strip()
        assert git("subject-head", subject, "rev-parse", "HEAD").strip().decode() == BASE
        assert git("subject-tree", subject, "rev-parse", "HEAD^{tree}").strip().decode() == TREE
        assert not git("subject-clean", subject, "status", "--porcelain", "--untracked-files=all").strip()
        for relative in sorted(CODE_FILES):
            assert file_under(code, relative).read_bytes() == git("code-file", code, "show", "HEAD:" + relative)
        baseline = support.bind_control_backend(git, code, subject, inputs["source_records"])
        for row in inputs["source_records"]:
            assert digest(file_under(subject, row["path"]).read_bytes()) == row["base_sha256"]
        patch = file_under(code, inputs["full_patch"])
        assert digest(patch.read_bytes()) == inputs["full_patch_sha256"]
        git("patch-check", subject, "apply", "--check", str(patch))
        git("patch-apply", subject, "apply", str(patch))
        git("candidate-diff-before", subject, "diff", "--binary", "HEAD")
        expected_raw = file_under(code, inputs["expected_cases"])
        assert digest(expected_raw.read_bytes()) == inputs["expected_cases_sha256"]
        expected = json.loads(expected_raw.read_bytes())
        worker_source = file_under(code, inputs["offline_worker"])
        assert digest(worker_source.read_bytes()) == inputs["offline_worker_sha256"]
        matrix = file_under(code, inputs["matrix_file"])
        assert digest(matrix.read_bytes()) == inputs["matrix_sha256"]
        worker = out / "OFFLINE-WORKER-01.py"
        with worker.open("xb") as f:
            f.write(worker_source.read_bytes())
        env = {key: os.environ[key] for key in ("PATH", "HOME", "LANG", "LD_LIBRARY_PATH") if key in os.environ}
        env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONOPTIMIZE="0", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
                   PYTHON_DOTENV_DISABLED="1", PYTHONHASHSEED="0", TMPDIR=str(out))
        origins = []
        for phase, nodes, count in (("FULL", inputs["test_paths"], 55), ("MATRIX", [str(matrix)], 17)):
            run = out / phase
            run.mkdir()
            result = capture.call(phase, [sys.executable, "-B", str(worker), str(out), str(subject / "backend"), str(run), *nodes],
                                  cwd=subject, env=env, timeout=300, check=False)[0]
            assert result == 0, "first original offline failure retained; no retry"
            actual = json.loads((run / "RESULT.json").read_bytes())
            assert actual["pytest_exit"] == 0 and not actual["forbidden_attempts"] and actual["profile_restored"] is True
            root = ET.parse(run / "pytest.xml").getroot()
            cases = root.findall(".//testcase")
            assert len(cases) == count and not any(c.find(tag) is not None for c in cases for tag in ("failure", "error", "skipped"))
            identities = collections.Counter((c.get("classname", "").rsplit(".", 1)[-1], c.get("name")) for c in cases)
            assert identities == collections.Counter((x["module"], x["name"]) for x in expected[phase])
            candidate = {x["path"]: x["candidate_sha256"] for x in inputs["source_records"]}
            for relative, recorded_hash in actual["source_exec_hashes"].items():
                path = "backend/" + relative
                raw = file_under(subject, path).read_bytes()
                assert digest(raw) == recorded_hash
                if path in candidate:
                    assert digest(raw) == candidate[path]
                else:
                    assert hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest() == baseline[path]["oid"]
                origins.append({"phase": phase, "path": path, "sha256": digest(raw)})
        save(out / "SOURCE-FILE-BINDING.json", {"records": origins, "qualification": "Profile-observed physical file hashes, not cache/all-function/full-startup provenance"})
        for row in inputs["source_records"]:
            assert digest(file_under(subject, row["path"]).read_bytes()) == row["candidate_sha256"]
        changed = git("final-paths", subject, "diff", "--name-only", "HEAD").decode().splitlines()
        assert sorted(changed) == sorted(x["path"] for x in inputs["source_records"] if x["base_sha256"] != x["candidate_sha256"])
        git("candidate-diff-after", subject, "diff", "--binary", "HEAD")
        outcome = "EXACT_R6_FULL55_AND_CHARACTERIZATION17_ON_COMBINED_SIX_OVERLAY"
    except BaseException as exc:
        error = {"type": type(exc).__name__, "message": str(exc)}
        traceback.print_exc()
    finally:
        save(out / "RESULT.json", {"outcome": outcome, "error": error, "base_sha": BASE, "base_tree": TREE,
            "control_sha": args.code_sha, "scope": "Offline synthetic diagnostic only; no native Mongo/provider/Source activation or release acceptance"})
    return 0 if error is None and outcome.startswith("EXACT_R6_") else 1


if __name__ == "__main__":
    if sys.flags.optimize:
        raise RuntimeError("optimized Python is refused for every CI diagnostic mode")
    parser = argparse.ArgumentParser()
    parser.add_argument("--code", type=Path, required=True)
    parser.add_argument("--code-sha", required=True)
    parser.add_argument("--subject", type=Path, required=True)
    parser.add_argument("--packet", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    raise SystemExit(main(parser.parse_args()))
