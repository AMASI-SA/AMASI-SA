"""Read-only AST/byte review of the pinned operator; never import/execute it."""
import ast
import hashlib
import json
import pathlib
import subprocess

P = pathlib.Path(__file__).resolve().parent
path = P / "MAIN-REHEARSAL.py"
data = path.read_bytes()
SHA = "515180b927be3591bf66dc19d2c9b6ae788870935f957858df27d913e00c2a5d"
assert len(data) == 6371 and hashlib.sha256(data).hexdigest() == SHA
commit = "3a08b968af4eb009292bb8c6aa29caeb2e41a33c"
repo_path = "docs/operations/AMASI-AI-MANAGEMENT-20261226/B3-465B-PRODUCTION-RELEASE/MAIN-REHEARSAL.py"
G = r"D:\CodexTaskEvidence\AMASI\FINANCIAL_VIEW_A2_BASE82_REVIEW_20261228\shared_memory\A2-native-review.git"
original = subprocess.check_output(["git", "--no-optional-locks", "--git-dir=" + G, "show", commit + ":" + repo_path])
assert data == original
tree = ast.parse(data)
commands = [{"line": node.lineno, "expression": ast.unparse(node.args[0])}
            for node in ast.walk(tree) if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name) and node.func.id == "run" and node.args]
assert not any(word in row["expression"] for row in commands for word in ["'prepare'", "'prepublish'", "'verify'", "'abort'", "'push'", "'reset'", "'clean'", "'chmod'"])
report = {
    "verdict": "QUALIFIED_STATIC_NO_MATERIAL_BLOCKER_FOR_PINNED_UPDATE_AND_GOVERNED_BUILD_ONLY",
    "operator": {"commit": commit, "path": repo_path, "bytes": len(data), "sha256": SHA,
                 "Git_blob": "5482039259efcad52c7dd5e56b8c57ac99c29d72", "API_text_equals_actual_Git_bytes": True},
    "deployment_D": "465bbdf65f34fec318e53338edc4eeaac5a3c1e9",
    "governed_source_A": "e460a10f014370d74519b512d5fa9bdb356e8c12",
    "review": [
        {"lines": "20-29,58-69,80-85", "finding": "Only update/build phases; fresh phase-start file is exclusive. Both enter original guard status and reject active leases; production branch and tracked-clean HEAD are required."},
        {"lines": "86-99", "finding": "Update fetches the exact production ref, requires fetched D, exact B-tree and ordered parents[D,J8b,B3], repeats inactive/clean gates, then git merge --ff-only only. No reset, deletion or untracked-file relocation."},
        {"lines": "100-108", "finding": "Build requires successful update record, D/clean production branch and exact intent bytes/source/base/RG; invokes plain yarn build at /app/frontend with reviewed public origin. Original tracked dispatcher/adapter remain the acceptance implementation."},
        {"lines": "109-125", "finding": "After build exit0, tracked D/clean and inactive status are required; identity A/RG checked and generated records retained. Records describe build output, not Cloud or runtime acceptance."},
        {"lines": "36-55,127-135", "finding": "Each command records argv/cwd/exit/time and raw stream hashes. Any nonzero command or assertion keeps the phase failed. No prepare/prepublish/publish/verify/abort, lease acquisition or provider operation is invoked."}
    ],
    "commands_static_only": commands,
    "qualifications": [
        "No operator, guard, build, loader, tests or Code command was executed by this review; there is no current /app-state or release-readiness assertion.",
        "-B and PYTHONDONTWRITEBYTECODE prohibit writes, not cached imports. The operator explicitly sets source_only_import_claim=False; no fresh-prefix/source-only provenance is asserted.",
        "Tracked clean does not admit ignored/untracked files. The original build/manifest/package validators must still accept the workspace; git fast-forward itself refuses path collisions. No parallel source validator is added.",
        "Original status observations are time-bound checks, not an atomic lock spanning a build; existing owner coordination remains required and another lease must never be cleared.",
        "Generated-file recording excludes tracked intent: frontend/build regular files plus proof and backend identity are recorded. Counts must not be equated with the package TAR's regular-file domain including intent.",
        "Success of this operator means exact local update/governed build only. Later original prepare/prepublish, separately authorized Cloud publish, UI completion and three-probe verification remain separate."
    ],
    "product_or_operator_modified": False,
    "next_safe_action": "Root alone may apply the already-authorized exact gates/operator; stop on any original refusal and preserve it. This review creates no new publication authority."
}
(P / "REPORT.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
names = ["MAIN-REHEARSAL.py", "REPORT.json", "review_main_static.py"]
rows = [{"path": name, "bytes": (P / name).stat().st_size, "sha256": hashlib.sha256((P / name).read_bytes()).hexdigest()} for name in names]
(P / "MANIFEST.json").write_text(json.dumps({"files": rows, "count": len(rows), "bytes": sum(x["bytes"] for x in rows)}, indent=2) + "\n", encoding="utf-8")
print(json.dumps({"report_sha256": hashlib.sha256((P / "REPORT.json").read_bytes()).hexdigest(), "manifest_sha256": hashlib.sha256((P / "MANIFEST.json").read_bytes()).hexdigest(), "command_expressions": len(commands)}, indent=2))
