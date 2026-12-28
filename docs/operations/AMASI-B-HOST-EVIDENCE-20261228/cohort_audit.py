"""Derive source test deltas and bind them to original B XML/log coverage.

AST only: no source module import, pytest collection or test execution.
"""
from pathlib import Path
import ast
import base64
import hashlib
import json
import math
import re
from snapshot_ci import ROOT, REPO, inputs, Acquisition, save, sha


def test_functions(raw):
    tree = ast.parse(raw)
    constants = {target.id: node.value for node in tree.body if isinstance(node, ast.Assign)
                 for target in node.targets if isinstance(target, ast.Name)}
    def length(value):
        if isinstance(value, (ast.List, ast.Tuple, ast.Set)):
            return len(value.elts)
        if isinstance(value, ast.Name) and value.id in constants:
            return length(constants[value.id])
        if isinstance(value, ast.BinOp) and isinstance(value.op, ast.Add):
            left, right = length(value.left), length(value.right)
            return left + right if left is not None and right is not None else None
        return None
    result = {}
    def walk(nodes, prefix=""):
        for node in nodes:
            if isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
                walk(node.body, prefix + node.name + ".")
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
                lengths = []
                for decorator in node.decorator_list:
                    if isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Attribute) and decorator.func.attr == "parametrize":
                        lengths.append(length(decorator.args[1]) if len(decorator.args) > 1 else None)
                count = math.prod(lengths) if all(x is not None for x in lengths) else None
                result[prefix + node.name] = {"name": node.name, "qualified": prefix + node.name, "line": node.lineno,
                    "static_parametrized_cases": count, "definition_sha256": sha(ast.dump(node, include_attributes=False).encode())}
    walk(tree.body)
    return result


def main():
    contract, pin = inputs()
    binding = json.loads(Path(json.loads((ROOT / "LATEST-GIT-BINDING.json").read_text())["path"]).read_text())
    source_root = Path(binding["path"])
    trees = {label: {x["path"]: x for x in json.loads((source_root / (label + "-TREE.json")).read_text())} for label in ("J", "B")}
    payload = json.loads(Path(json.loads((ROOT / "LATEST-PAYLOADS.json").read_text())["path"]).read_text())
    audit = Path(json.loads((ROOT / "LATEST-AUDIT.json").read_text())["path"])
    xml = json.loads((audit.parent / "JUNIT-CASES.json").read_text())
    acquisition = Acquisition(ROOT / "cohort-audit")
    targets = [("Meta", "test_meta_management_readiness.py", 104), ("Google", "test_ads_auto_sync_scheduler_v2.py", 30),
               ("TikTok", "test_tiktok_campaign_management.py", 115), ("Snap", "test_mezan_mcp_ads_decision_marketing.py", 19),
               ("Executive", "test_mezan_mcp_ai_executive.py", 27), ("Charge", "test_operational_order_charge_export.py", None)]
    reports = []
    for label, filename, expected in targets:
        path = "backend/tests/" + filename
        functions = {}
        source_records = {}
        for side in ("J", "B"):
            oid = trees[side][path]["oid"]
            response = acquisition.api(f"repos/{REPO}/git/blobs/{oid}", label + "-" + side + "-blob.json")
            raw = base64.b64decode(response["content"])
            actual_oid = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
            if actual_oid != oid or response["sha"] != oid:
                raise ValueError("Source test Git blob does not match independently fetched tree")
            (acquisition.path / (label + "-" + side + ".py")).write_bytes(raw)
            functions[side] = test_functions(raw)
            source_records[side] = {"blob": oid, "sha256": sha(raw), "bytes": len(raw)}
        new = [value for key, value in functions["B"].items() if key not in functions["J"]]
        names = {x["name"] for x in new}
        static_count = sum(x["static_parametrized_cases"] for x in new) if all(x["static_parametrized_cases"] is not None for x in new) else None
        module = filename[:-3]
        actual_xml = []
        for packet in xml:
            for case in packet.get("cases", []):
                if module in (case.get("classname") or "") and case["name"].split("[", 1)[0] in names:
                    actual_xml.append({"artifact": packet["artifact_id"], "xml": packet["path"], "xml_sha256": packet["sha256"], **case})
        log_runs = []
        for job in payload["jobs"]:
            if job.get("capture") != "CAPTURED":
                continue
            lines = (ROOT / job["log_file"]).read_text(encoding="utf-8", errors="replace").splitlines()
            commands = [{"line": i + 1, "value": line} for i, line in enumerate(lines)
                        if filename in line and ("pytest" in line) and ("##[group]Run" in line)]
            if not commands:
                continue
            summaries = [{"line": i + 1, "value": line} for i, line in enumerate(lines)
                         if re.search(r"\d+ passed.*in [0-9]", line)]
            log_runs.append({"job": job["id"], "name": job["name"], "run": job["run"], "conclusion": job["conclusion"],
                             "log_file": job["log_file"], "log_sha256": job["sha256"], "full_module_command_lines": commands,
                             "enclosing_test_summaries": summaries})
        reports.append({"cohort": label, "source_file": path, "source_records": source_records, "new_source_functions": new,
                        "expected_new_cases_from_project_contract": expected, "static_literal_parameter_count": static_count,
                        "new_case_XML_records": actual_xml, "new_case_XML_counts": {k: sum(c["state"] == k for c in actual_xml) for k in ["passed", "failure", "error", "skipped"]},
                        "original_whole_module_log_contexts": log_runs,
                        "qualification": "XML case-level proof where available; quiet whole-module summaries are enclosing suites, not invented standalone cohort totals. Preserve skipped contexts separately."})
    report = {"pin": pin, "payloads": payload["path"], "cohorts": reports,
              "no_source_import_collection_tests_or_rerun": True, "prior_source_CI_not_reused_as_B_proof": True}
    save(acquisition.path / "REPORT.json", report)
    save(ROOT / "LATEST-COHORT-AUDIT.json", {"path": str(acquisition.path / "REPORT.json"), "B": pin["B"]})
    print(json.dumps({"report": str(acquisition.path / "REPORT.json"), "cohorts": [{"name": r["cohort"], "static_new": r["static_literal_parameter_count"], "XML": r["new_case_XML_counts"], "quiet_contexts": len(r["original_whole_module_log_contexts"])} for r in reports]}))


if __name__ == "__main__":
    main()
