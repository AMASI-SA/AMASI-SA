"""Fresh integration-base capacity control then exact six-file diagnostic; not release acceptance."""
import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import re
import socket
import subprocess
import sys
import time
import traceback
from urllib.parse import parse_qsl, urlsplit
import uuid
import xml.etree.ElementTree as ET

B = 'f166a1adb13d8ae2c99cf3ce4be5342a8fe95266'
TREE = '9ccd8e06358ab6104e8c59a8d394b3136f228ef1'
BRANCH = 'codex/amasi-ai-followups-native-ci-20261230'
PORT, RS, IMAGE = 27472, "r2SnapNative501", "mongo:8.0.26"
URI = f"mongodb://127.0.0.1:{PORT}/?replicaSet={RS}"
PACKET_ROOT = 'docs/operations/AMASI-AI-MANAGEMENT-20261226/R2-R4-R6-NEXT-INPUTS/r2/'
CODE_FILES = set(['.github/workflows/r246-integration-native.yml', 'docs/operations/AMASI-AI-MANAGEMENT-20261226/R2-R4-R6-NEXT-INPUTS/COMBINED-SIX-FILES-01.patch', 'docs/operations/AMASI-AI-MANAGEMENT-20261226/R2-R4-R6-NEXT-INPUTS/r2/FINAL-NATIVE-02.patch', 'docs/operations/AMASI-AI-MANAGEMENT-20261226/R2-R4-R6-NEXT-INPUTS/r2/INPUTS.json', 'docs/operations/AMASI-AI-MANAGEMENT-20261226/R2-R4-R6-NEXT-INPUTS/r2/OTHER-ROLES-01.patch', 'docs/operations/AMASI-AI-MANAGEMENT-20261226/R2-R4-R6-NEXT-INPUTS/r2/PRODUCT-DELTA-01.patch', 'docs/operations/AMASI-AI-MANAGEMENT-20261226/R2-R4-R6-NEXT-INPUTS/r2/TESTS-NATIVE-02.py', 'scripts/ci_r2_snap_native501_next.py'])


def digest(data):
    return hashlib.sha256(data).hexdigest()


def save(path, value):
    with path.open("x", encoding="utf-8") as out:
        json.dump(value, out, indent=2, sort_keys=True)
        out.write("\n")


def local_uri(value):
    parts = urlsplit(value)
    assert (parts.scheme, parts.hostname, parts.port, parts.path) == ("mongodb", "127.0.0.1", PORT, "/")
    assert parts.username is parts.password is None and not parts.fragment
    assert parse_qsl(parts.query, keep_blank_values=True) == [("replicaSet", RS)]
    assert value == URI


def file_under(root, relative):
    assert not Path(relative).is_absolute() and ".." not in Path(relative).parts
    path = root / relative
    assert not path.is_symlink() and path.resolve().is_relative_to(root.resolve())
    assert path.is_file()
    return path


class Capture:
    def __init__(self, out):
        self.out, self.sequence, self.deadline = out, 0, time.monotonic() + 550

    def call(self, label, argv, *, cwd=None, timeout=45, check=True, env=None):
        self.sequence += 1
        stem = f"{self.sequence:03d}-{label}"
        start = {"argv": argv, "cwd": str(cwd) if cwd else None, "started_ns": time.time_ns()}
        save(self.out / (stem + "-START.json"), start)
        error, code = None, None
        try:
            remaining = self.deadline - time.monotonic()
            assert remaining > 0, "capture deadline exhausted"
            with (self.out / (stem + ".stdout")).open("xb") as stdout, (self.out / (stem + ".stderr")).open("xb") as stderr:
                result = subprocess.run(argv, cwd=cwd, env=env, stdout=stdout, stderr=stderr,
                                        timeout=min(timeout, remaining), check=False)
                code = result.returncode
        except BaseException as exc:
            error = {"type": type(exc).__name__, "message": str(exc)}
            raise
        finally:
            streams = {}
            for suffix in ("stdout", "stderr"):
                path = self.out / (stem + "." + suffix)
                streams[suffix] = ({"bytes": path.stat().st_size, "sha256": digest(path.read_bytes())}
                                   if path.exists() else {"not_opened": True})
            save(self.out / (stem + "-RESULT.json"), {**start, "exit": code, "exception": error,
                 "ended_ns": time.time_ns(), "streams": streams})
        raw = (self.out / (stem + ".stdout")).read_bytes()
        self.last_stderr = (self.out / (stem + ".stderr")).read_bytes()
        if check:
            assert code == 0, f"{label}: exit {code}; original streams retained"
        return code, raw


def xml_result(path):
    root = ET.parse(path).getroot()
    nodes = root.findall(".//testcase")
    return nodes, {key: sum(len(node.findall(key)) for node in nodes)
                   for key in ("failure", "error", "skipped")}


def worker(args):
    """Standard pytest/asyncio with native Mongo; no replacement test oracle."""
    inputs = json.loads(args.packet.read_text())
    local_uri(os.environ["GOOGLE_ADS_TEST_MONGO_URI"])
    assert sys.version_info[:2] == (3, 11)
    subject, out = args.subject.resolve(), args.out.resolve()
    counts = {"mongo_connections": 0, "refused": [], "clients": 0, "databases": []}
    connect, connect_ex, gai = socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo

    def target(address):
        assert isinstance(address, tuple) and address[:2] == ("127.0.0.1", PORT), "non-owned network target"

    def guarded_connect(sock, address):
        try:
            target(address)
        except BaseException:
            counts["refused"].append("socket.connect")
            raise
        counts["mongo_connections"] += 1
        return connect(sock, address)

    def guarded_connect_ex(sock, address):
        try:
            target(address)
        except BaseException:
            counts["refused"].append("socket.connect_ex")
            raise
        counts["mongo_connections"] += 1
        return connect_ex(sock, address)

    def guarded_gai(host, port, *rest, **kw):
        if host != "127.0.0.1" or int(port) != PORT:
            counts["refused"].append("DNS")
            raise PermissionError("non-owned DNS target")
        return gai(host, port, *rest, **kw)

    socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo = guarded_connect, guarded_connect_ex, guarded_gai

    def audit(event, argv):
        if event == "socket.connect":
            try:
                target(argv[1])
            except BaseException:
                counts["refused"].append(event)
                raise
        if event in {"subprocess.Popen", "os.system", "os.posix_spawn", "socket.bind", "socket.sendto",
                     "socket.gethostbyname", "socket.gethostbyaddr"}:
            counts["refused"].append(event)
            raise PermissionError(event)
        if event == "open" and isinstance(argv[0], (str, bytes, os.PathLike)):
            path = Path(os.fsdecode(argv[0]))
            mode, flags = argv[1], argv[2]
            if path.name == ".env" or path.name.startswith(".env."):
                counts["refused"].append("dotenv read")
                raise PermissionError("dotenv read")
            writing = (isinstance(mode, str) and any(letter in mode for letter in "wax+")) or bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC))
            if writing and str(path) != os.devnull and not path.resolve().is_relative_to(out):
                counts["refused"].append("write outside evidence")
                raise PermissionError("write outside evidence")

    sys.addaudithook(audit)
    sys.path.insert(0, str(subject / "backend"))
    code, error, reports = None, None, []
    try:
        import pymongo
        from pymongo.database import Database
        import pytest
        original_init, original_database = pymongo.MongoClient.__init__, Database.__init__

        def client_init(client, host=None, *rest, **kw):
            try:
                local_uri(host)
            except BaseException:
                counts["refused"].append("non-owned client URI")
                raise
            counts["clients"] += 1
            return original_init(client, host, *rest, **kw)

        def database_init(db, client, name, *rest, **kw):
            if name != "admin" and not any(re.fullmatch(re.escape(prefix) + r"[0-9a-f]{32}", name)
                                            for prefix in inputs["database_prefixes"]):
                counts["refused"].append("non-task database")
                raise PermissionError("non-task database")
            counts["databases"].append(name)
            return original_database(db, client, name, *rest, **kw)

        pymongo.MongoClient.__init__, Database.__init__ = client_init, database_init

        class Recorder:
            def pytest_runtest_logreport(self, report):
                reports.append({"nodeid": report.nodeid, "when": report.when, "outcome": report.outcome,
                                "duration": report.duration})

        selector = inputs["test_path"] + ("::" + inputs["native501_node"] if args.phase == "RED" else "")
        code = int(pytest.main(["--noconftest", "--asyncio-mode=strict", "-p", "pytest_asyncio.plugin",
            "-p", "no:cacheprovider", "-q", "-s", "--durations=5", "--basetemp=" + str(out / (args.phase + "-tmp")),
            "--junitxml=" + str(out / (args.phase + ".xml")), selector], plugins=[Recorder()]))
    except BaseException as exc:
        error = {"type": type(exc).__name__, "message": str(exc)}
        traceback.print_exc()
    finally:
        loaded = []
        for name, module in list(sys.modules.items()):
            source = getattr(module, "__file__", None)
            if source and Path(source).is_file() and Path(source).resolve().is_relative_to(subject / "backend"):
                raw = Path(source).read_bytes()
                loaded.append({"module": name, "path": str(Path(source).resolve().relative_to(subject)), "sha256": digest(raw)})
        save(out / (args.phase + "-WORKER.json"), {"exit": code, "error": error, "guards": counts,
             "reports": reports, "loaded_source_files": loaded, "qualification": "Loaded origins, not all-function execution proof"})
    return code if code is not None and not error and not counts["refused"] else 1


def remove_owned(capture, request, expected_id=None):
    name = request["name"]
    assert re.fullmatch(r"r2-snap501-[0-9a-f]{32}", name)
    assert re.fullmatch(r"[0-9a-f]{32}", request["nonce"]) and request["image"] == IMAGE and request["URI"] == URI
    rc, raw = capture.call("cleanup-inspect", ["docker", "inspect", name], check=False)
    if rc == 1 and b"No such object: " + name.encode() in capture.last_stderr:
        return {"absent_before_cleanup": True}
    assert rc == 0, "cleanup identity query failed; not absence"
    row = json.loads(raw)[0]
    held = row["Id"]
    assert re.fullmatch(r"[0-9a-f]{64}", held) and (expected_id is None or expected_id == held)
    assert row["Config"]["Labels"].get("amasi.r2snap.owner") == request["nonce"]
    assert row["Config"]["Image"] == IMAGE
    logs_exit, _ = capture.call("container-logs", ["docker", "logs", held], check=False)
    capture.call("container-remove", ["docker", "rm", "-f", held])
    rc, _ = capture.call("cleanup-absent", ["docker", "inspect", held], check=False)
    assert rc == 1 and b"No such object: " + held.encode() in capture.last_stderr
    assert logs_exit == 0, "owned cleanup finished but original log acquisition failed"
    return {"removed_exact_owned_id": held, "absence_query_passed": True}


def backend_records(raw):
    records = {}
    for item in raw.split(b"\0"):
        if item:
            header, path = item.split(b"\t", 1)
            mode, kind, oid = header.decode().split()
            records[path.decode()] = {"mode": mode, "kind": kind, "oid": oid}
    return records


def bind_control_backend(git, code_root, subject, source_records):
    baseline = backend_records(git("base-backend-binding", subject, "ls-tree", "-rz", "--full-tree", "HEAD", "--", "backend"))
    control = backend_records(git("control-backend-binding", code_root, "ls-tree", "-rz", "--full-tree", "HEAD", "--", "backend"))
    expected = {path: dict(record) for path, record in baseline.items()}
    for row in source_records:
        path = row["path"]
        raw = file_under(code_root, path).read_bytes()
        assert digest(raw) == row["candidate_sha256"], "control must contain actual pinned candidate: " + path
        expected[path]["oid"] = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
    assert control == expected, "actual control backend must be exact integration base plus declared overrides"
    return baseline


def main(args):
    assert sys.version_info[:2] == (3, 11)
    local_uri(URI)
    assert re.fullmatch(r"[0-9a-f]{40}", args.code_sha)
    assert os.environ["GITHUB_REF_NAME"] == BRANCH and os.environ["GITHUB_EVENT_NAME"] == "push"
    code_root, subject = args.code.resolve(), args.subject.resolve()
    assert code_root != subject and code_root.parent == subject.parent
    assert Path(__file__).resolve() == code_root / "scripts/ci_r2_snap_native501_next.py"
    assert args.packet.resolve() == code_root / (PACKET_ROOT + "INPUTS.json")
    args.out.mkdir(exist_ok=False)
    out, capture = args.out.resolve(), Capture(args.out.resolve())
    inputs = json.loads(args.packet.read_text())
    assert inputs["base_sha"] == B and inputs["base_tree"] == TREE
    assert set(inputs["code_files"]) == CODE_FILES
    assert len(set(inputs["native_nodes"])) == 4 and inputs["native501_node"] in inputs["native_nodes"]
    save(out / "INPUTS.json", inputs)
    versions = {name: importlib.metadata.version(name) for name in inputs["version_packages"]}
    save(out / "VERSIONS.json", {"python": sys.version, "platform": platform.platform(), "packages": versions})
    assert versions == inputs["version_packages"], "focused dependency pins differ"
    def git(label, repo, *command):
        return capture.call(label, ["git", "-C", str(repo), *command])[1]
    assert git("code-head", code_root, "rev-parse", "HEAD").strip().decode() == args.code_sha
    assert not git("code-clean", code_root, "status", "--porcelain", "--untracked-files=no").strip()
    assert git("subject-head", subject, "rev-parse", "HEAD").strip().decode() == B
    assert git("subject-tree", subject, "rev-parse", "HEAD^{tree}").strip().decode() == TREE
    assert not git("subject-clean", subject, "status", "--porcelain", "--untracked-files=all").strip()
    code_files = []
    for relative in sorted(inputs["code_files"]):
        actual = file_under(code_root, relative).read_bytes()
        original = git("code-file", code_root, "show", "HEAD:" + relative)
        assert actual == original, relative
        code_files.append({"path": relative, "bytes": len(actual), "sha256": digest(actual)})
    save(out / "CODE-FILES.json", {"actual_code_commit": args.code_sha, "files": code_files})
    original_records = bind_control_backend(git, code_root, subject, inputs["source_records"])
    save(out / "BASE-TO-CONTROL-BACKEND-BINDING.json", {"base_sha": B, "control_sha": args.code_sha, "exact_base_plus_declared_overrides": True, "base_records": original_records})
    for row in inputs["source_records"]:
        assert digest(file_under(subject, row["path"]).read_bytes()) == row["base_sha256"]
    product, test = (file_under(subject, inputs[key]) for key in ("product_path", "test_path"))
    old_product_bytes = product.read_bytes()
    assert digest(product.read_bytes()) == inputs["old_product_sha256"]
    assert digest(test.read_bytes()) == inputs["old_test_sha256"]
    patch = file_under(code_root, inputs["product_patch"])
    candidate = file_under(code_root, inputs["candidate_test"])
    assert digest(file_under(code_root, inputs["final_patch"]).read_bytes()) == inputs["final_patch_sha256"]
    assert digest(patch.read_bytes()) == inputs["product_patch_sha256"]
    assert digest(candidate.read_bytes()) == inputs["new_test_sha256"]
    other = file_under(code_root, inputs["other_roles_patch"])
    assert digest(other.read_bytes()) == inputs["other_roles_patch_sha256"]
    name, nonce, container = "r2-snap501-" + uuid.uuid4().hex, uuid.uuid4().hex, None
    request = {"name": name, "nonce": nonce, "image": IMAGE, "URI": URI}
    save(out / "CONTAINER-REQUEST.json", request)
    error, cleanup_error, outcome = None, None, "NOT_RUN"
    def owned():
        row = json.loads(capture.call("container-inspect", ["docker", "inspect", name])[1])[0]
        assert row["State"]["Running"] is True
        assert row["Config"]["Labels"].get("amasi.r2snap.owner") == nonce
        assert row["Config"]["Image"] == IMAGE
        assert row["HostConfig"]["PortBindings"] == {f"{PORT}/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(PORT)}]}
        assert row["Config"]["Cmd"] == ["--port", str(PORT), "--replSet", RS, "--bind_ip_all", "--setParameter", "enableTestCommands=1"]
        return row["Id"]
    def mongo(label, js, check=True):
        return capture.call(label, ["docker", "exec", container, "mongosh", "--port", str(PORT), "--quiet", "--eval", js], check=check)
    try:
        memory = {line.split(":")[0]: int(line.split()[1]) * 1024 for line in Path("/proc/meminfo").read_text().splitlines() if line.startswith("MemAvailable:")}
        available = memory["MemAvailable"]
        cg = Path("/sys/fs/cgroup")
        if (cg / "memory.max").is_file() and (cg / "memory.max").read_text().strip() != "max":
            available = min(available, int((cg / "memory.max").read_text()) - int((cg / "memory.current").read_text()))
        save(out / "RAM-ADMISSION.json", {"available_bytes": available, "minimum_bytes": 2 * 1024**3})
        assert available >= 2 * 1024**3, "RAM admission refused; no threshold lowering"
        absent, _ = capture.call("container-absent", ["docker", "inspect", name], check=False)
        assert absent == 1 and b"No such object: " + name.encode() in capture.last_stderr
        raw = capture.call("container-start", ["docker", "run", "-d", "--name", name, "--label", "amasi.r2snap.owner=" + nonce,
            "-p", f"127.0.0.1:{PORT}:{PORT}", IMAGE, "--port", str(PORT), "--replSet", RS,
            "--bind_ip_all", "--setParameter", "enableTestCommands=1"])[1].strip().decode()
        assert re.fullmatch(r"[0-9a-f]{64}", raw)
        container = owned()
        assert container == raw
        save(out / "CONTAINER-ID.json", {"id": container, "name": name, "nonce": nonce})
        for _ in range(60):
            if mongo("mongo-ping", "if(db.adminCommand({ping:1}).ok!==1)quit(1)", False)[0] == 0:
                break
            time.sleep(1)
        else:
            raise RuntimeError("Mongo ping deadline")
        mongo("replica-init", f'const r=rs.initiate({{_id:"{RS}",members:[{{_id:0,host:"127.0.0.1:{PORT}"}}]}});if(r.ok!==1)quit(1)')
        for _ in range(60):
            rc, raw = mongo("mongo-hello", 'const h=db.hello();print(JSON.stringify(h));if(h.setName!=="' + RS + '"||h.isWritablePrimary!==true||!Number.isInteger(h.logicalSessionTimeoutMinutes))quit(1)', False)
            if rc == 0:
                hello = json.loads(raw)
                assert hello["hosts"] == [f"127.0.0.1:{PORT}"]
                break
            time.sleep(1)
        else:
            raise RuntimeError("Mongo primary deadline")
        _, build = mongo("mongo-version", "print(JSON.stringify(db.adminCommand({buildInfo:1})))")
        assert json.loads(build)["version"] == "8.0.26"
        git("other-roles-check", subject, "apply", "--check", str(other))
        git("other-roles-apply", subject, "apply", str(other))
        test.write_bytes(candidate.read_bytes())
        for row in inputs["source_records"]:
            expected_hash = row["base_sha256"] if row["path"] == inputs["product_path"] else row["candidate_sha256"]
            assert digest(file_under(subject, row["path"]).read_bytes()) == expected_hash
        env = {key: os.environ[key] for key in ("PATH", "HOME", "LANG", "LD_LIBRARY_PATH") if key in os.environ}
        env.update(PYTHONPATH=str(subject / "backend"), PYTHONDONTWRITEBYTECODE="1", PYTHON_DOTENV_DISABLED="1",
                   PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", GOOGLE_ADS_TEST_MONGO_URI=URI)
        def phase(label):
            assert owned() == container
            return capture.call(label, [sys.executable, "-B", str(Path(__file__).resolve()), "worker", "--packet", str(args.packet.resolve()),
                "--subject", str(subject), "--out", str(out), "--phase", label], cwd=subject, env=env, timeout=180, check=False)[0]
        git("RED-diff", subject, "diff", "--binary", "HEAD")
        assert phase("RED") == 1
        cases, marks = xml_result(out / "RED.xml")
        assert len(cases) == 1 and marks == {"failure": 1, "error": 0, "skipped": 0}
        assert cases[0].get("name") == inputs["native501_node"]
        failure = cases[0].find("failure")
        assert all(token in (failure.text or "") for token in inputs["red_failure_tokens"])
        assert re.search(r"test_mezan_mcp_ads_decision_marketing\.py:" + str(inputs["red_assertion_line"]) + r": AssertionError", failure.text or "")
        red = json.loads((out / "RED-WORKER.json").read_text())
        assert red["error"] is None and not red["guards"]["refused"]
        save(out / "RED-VALIDATION.json", {"expected_one_assertion_failure": True, "not_setup_or_skip": True})
        git("patch-check", subject, "apply", "--check", str(patch))
        git("patch-apply", subject, "apply", str(patch))
        assert digest(product.read_bytes()) == inputs["new_product_sha256"] and digest(test.read_bytes()) == inputs["new_test_sha256"]
        assert phase("GREEN") == 0
        cases, marks = xml_result(out / "GREEN.xml")
        assert len(cases) == inputs["green_cases"] and marks == {"failure": 0, "error": 0, "skipped": 0}
        assert all(sum(case.get("name") == node for case in cases) == 1 for node in inputs["native_nodes"])
        green = json.loads((out / "GREEN-WORKER.json").read_text())
        assert green["error"] is None and not green["guards"]["refused"]
        assert digest(product.read_bytes()) == inputs["new_product_sha256"] and digest(test.read_bytes()) == inputs["new_test_sha256"]
        changed = git("final-paths", subject, "diff", "--name-only", "HEAD").decode().splitlines()
        assert sorted(changed) == sorted(row["path"] for row in inputs["source_records"] if row["base_sha256"] != row["candidate_sha256"])
        origins = []
        overrides = {row["path"]: row["candidate_sha256"] for row in inputs["source_records"]}
        for phase_name, observed in (("BASELINE_CONTROL", red), ("GREEN", green)):
            for row in observed["loaded_source_files"]:
                path = row["path"]
                raw = old_product_bytes if phase_name == "BASELINE_CONTROL" and path == inputs["product_path"] else file_under(subject, path).read_bytes()
                assert digest(raw) == row["sha256"]
                if path in overrides:
                    expected_hash = inputs["old_product_sha256"] if phase_name == "BASELINE_CONTROL" and path == inputs["product_path"] else overrides[path]
                    assert digest(raw) == expected_hash
                else:
                    assert hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest() == original_records[path]["oid"]
                origins.append({**row, "phase": phase_name, "base_record": original_records[path]})
        save(out / "LOADED-SOURCE-BINDING.json", {"records": origins, "qualification": "Loaded physical source origins only; not all-function/cache/startup proof"})
        for row in inputs["source_records"]:
            assert digest(file_under(subject, row["path"]).read_bytes()) == row["candidate_sha256"]
        git("GREEN-diff", subject, "diff", "--binary", "HEAD")
        _, dbs = mongo("remaining-databases", "print(JSON.stringify(db.adminCommand({listDatabases:1,nameOnly:true})))")
        assert not [row["name"] for row in json.loads(dbs)["databases"] if row["name"] not in {"admin", "local", "config"}]
        outcome = "EXPECTED_NATIVE501_RED_CONTROL_THEN_COMBINED_SIX_GREEN_NOT_RELEASE_ACCEPTANCE"
    except BaseException as exc:
        error = {"type": type(exc).__name__, "message": str(exc)}
        traceback.print_exc()
    finally:
        try:
            # Cleanup has its own bounded 45s allowance, not another test attempt.
            capture.deadline = time.monotonic() + 45
            save(out / "CLEANUP.json", remove_owned(capture, request, container))
        except BaseException as exc:
            cleanup_error = {"type": type(exc).__name__, "message": str(exc)}
        save(out / "RESULT.json", {"outcome": outcome, "error": error, "cleanup_error": cleanup_error,
             "subject_git_sha": B, "subject_tree": TREE, "code_git_sha": args.code_sha,
             "scope": "New integration-base500-cap control and combined-six synthetic GREEN only; no old-B/new-base/release acceptance"})
    return 0 if error is cleanup_error is None and outcome.startswith("EXPECTED_NATIVE501_RED_") else 1


if __name__ == "__main__":
    if sys.flags.optimize:
        raise RuntimeError("optimized Python is refused for every CI diagnostic mode")
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["capture", "worker", "cleanup"])
    parser.add_argument("--packet", type=Path)
    parser.add_argument("--subject", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--code", type=Path)
    parser.add_argument("--code-sha")
    parser.add_argument("--phase", choices=["RED", "GREEN"])
    arguments = parser.parse_args()
    if arguments.mode == "cleanup":
        request_file = arguments.out / "CONTAINER-REQUEST.json"
        if request_file.exists():
            result_file = arguments.out / "RESULT.json"
            if result_file.exists():
                # Do not silently retry or erase an observed cleanup failure.
                result = json.loads(result_file.read_text())
                assert result["cleanup_error"] is None and (arguments.out / "CLEANUP.json").is_file()
            else:
                cleanup_out = arguments.out / "workflow-cleanup"
                cleanup_out.mkdir(exist_ok=False)
                capture = Capture(cleanup_out)
                capture.deadline = time.monotonic() + 45
                save(cleanup_out / "RESULT.json", remove_owned(capture, json.loads(request_file.read_text())))
    else:
        assert arguments.packet is not None and arguments.subject is not None
        raise SystemExit(worker(arguments) if arguments.mode == "worker" else main(arguments))
