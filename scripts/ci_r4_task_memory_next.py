"""Fresh integration base plus exact six-file overlay; R4 native scope only, no release authority."""
import argparse
import collections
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
PORT, RS, IMAGE = 27473, "r4TaskMemory", "mongo:8.0.26"
URI = f"mongodb://127.0.0.1:{PORT}/?replicaSet={RS}"
PACKET_ROOT = 'docs/operations/AMASI-AI-MANAGEMENT-20261226/R2-R4-R6-NEXT-INPUTS/r4/'
CODE_FILES = set(['.github/workflows/r246-integration-native.yml', 'docs/operations/AMASI-AI-MANAGEMENT-20261226/R2-R4-R6-NEXT-INPUTS/COMBINED-SIX-FILES-01.patch', 'docs/operations/AMASI-AI-MANAGEMENT-20261226/R2-R4-R6-NEXT-INPUTS/r4/EXPECTED-CASES-01.json', 'docs/operations/AMASI-AI-MANAGEMENT-20261226/R2-R4-R6-NEXT-INPUTS/r4/INPUTS.json', 'docs/operations/AMASI-AI-MANAGEMENT-20261226/R2-R4-R6-NEXT-INPUTS/r4/ORIGINAL-R4-FULL-PATCH-01.patch', 'scripts/ci_r4_task_memory_next.py'])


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
    code, error, reports, collected = None, None, [], []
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
            def pytest_collection_finish(self, session):
                collected.extend(item.nodeid for item in session.items)

            def pytest_runtest_logreport(self, report):
                reports.append({"nodeid": report.nodeid, "when": report.when, "outcome": report.outcome,
                                "duration": report.duration})

        code = int(pytest.main(["--noconftest", "--asyncio-mode=strict", "-p", "pytest_asyncio.plugin",
            "-p", "no:cacheprovider", "--rootdir=" + str(subject), "-q", "-s", "--durations=5",
            "--basetemp=" + str(out / "NATIVE-tmp"), "--junitxml=" + str(out / "NATIVE.xml"),
            *inputs["test_paths"]], plugins=[Recorder()]))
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
             "reports": reports, "collected": collected, "loaded_source_files": loaded, "qualification": "Loaded origins, not all-function execution proof"})
    return code if code is not None and not error and not counts["refused"] else 1


def remove_owned(capture, request, expected_id=None):
    name = request["name"]
    assert re.fullmatch(r"r4-memory-[0-9a-f]{32}", name)
    assert re.fullmatch(r"[0-9a-f]{32}", request["nonce"]) and request["image"] == IMAGE and request["URI"] == URI
    rc, raw = capture.call("cleanup-inspect", ["docker", "inspect", name], check=False)
    if rc == 1 and b"No such object: " + name.encode() in capture.last_stderr:
        return {"absent_before_cleanup": True}
    assert rc == 0, "cleanup identity query failed; not absence"
    row = json.loads(raw)[0]
    held = row["Id"]
    assert re.fullmatch(r"[0-9a-f]{64}", held) and (expected_id is None or expected_id == held)
    assert row["Config"]["Labels"].get("amasi.r4memory.owner") == request["nonce"]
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
    assert Path(__file__).resolve() == code_root / "scripts/ci_r4_task_memory_next.py"
    assert args.packet.resolve() == code_root / (PACKET_ROOT + "INPUTS.json")
    args.out.mkdir(exist_ok=False)
    out, capture = args.out.resolve(), Capture(args.out.resolve())
    inputs = json.loads(args.packet.read_text())
    assert inputs["base_sha"] == B and inputs["base_tree"] == TREE
    assert set(inputs["code_files"]) == CODE_FILES
    expected_raw = file_under(code_root, inputs["expected_cases"]).read_bytes()
    assert digest(expected_raw) == inputs["expected_cases_sha256"]
    expected = json.loads(expected_raw)["cases"]
    assert len(expected) == 142 and sum(row["formerly_native_skip"] for row in expected) == 61
    assert len({row["nodeid"] for row in expected}) == len(expected)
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
    patch = file_under(code_root, inputs["full_patch"])
    assert digest(patch.read_bytes()) == inputs["full_patch_sha256"]
    name, nonce, container = "r4-memory-" + uuid.uuid4().hex, uuid.uuid4().hex, None
    request = {"name": name, "nonce": nonce, "image": IMAGE, "URI": URI}
    save(out / "CONTAINER-REQUEST.json", request)
    error, cleanup_error, outcome = None, None, "NOT_RUN"
    database_cleanup_error, database_cleanup = None, {"state": "NOT_OBSERVED"}
    def owned():
        row = json.loads(capture.call("container-inspect", ["docker", "inspect", name])[1])[0]
        assert row["State"]["Running"] is True
        assert row["Config"]["Labels"].get("amasi.r4memory.owner") == nonce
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
        raw = capture.call("container-start", ["docker", "run", "-d", "--name", name, "--label", "amasi.r4memory.owner=" + nonce,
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
        git("patch-check", subject, "apply", "--check", str(patch))
        git("patch-apply", subject, "apply", str(patch))
        for row in inputs["source_records"]:
            assert digest(file_under(subject, row["path"]).read_bytes()) == row["candidate_sha256"]
        git("candidate-diff-before", subject, "diff", "--binary", "HEAD")
        assert owned() == container
        env = {key: os.environ[key] for key in ("PATH", "HOME", "LANG", "LD_LIBRARY_PATH") if key in os.environ}
        env.update(PYTHONPATH=str(subject / "backend"), PYTHONDONTWRITEBYTECODE="1", PYTHON_DOTENV_DISABLED="1",
                   PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", GOOGLE_ADS_TEST_MONGO_URI=URI,
                   TMPDIR=str(out / "NATIVE-tmp"))
        rc = capture.call("NATIVE", [sys.executable, "-B", str(Path(__file__).resolve()), "worker", "--packet", str(args.packet.resolve()),
            "--subject", str(subject), "--out", str(out), "--phase", "NATIVE"], cwd=subject, env=env, timeout=180, check=False)[0]
        assert rc == 0, "original native worker refused; XML/reports/streams retained, no retry"
        cases, marks = xml_result(out / "NATIVE.xml")
        assert len(cases) == 142 and marks == {"failure": 0, "error": 0, "skipped": 0}
        expected_xml = collections.Counter((Path(row["path"]).stem, row["name"]) for row in expected)
        actual_xml = collections.Counter((case.get("classname", "").rsplit(".", 1)[-1], case.get("name")) for case in cases)
        assert actual_xml == expected_xml, "exact whole-module XML identities changed/missing/duplicated"
        worker_result = json.loads((out / "NATIVE-WORKER.json").read_text())
        assert worker_result["error"] is None and not worker_result["guards"]["refused"]
        assert collections.Counter(worker_result["collected"]) == collections.Counter(row["nodeid"] for row in expected)
        phase_counts = collections.Counter((row["nodeid"], row["when"], row["outcome"]) for row in worker_result["reports"])
        assert phase_counts == collections.Counter((row["nodeid"], when, "passed") for row in expected for when in ("setup", "call", "teardown"))
        native_dbs = {name for name in worker_result["guards"]["databases"] if name != "admin"}
        assert len(native_dbs) == 61 and worker_result["guards"]["clients"] >= 61
        assert {prefix: sum(name.startswith(prefix) for name in native_dbs) for prefix in inputs["database_prefixes"]} == inputs["expected_database_counts"]
        tree_raw = git("base-backend-records", subject, "ls-tree", "-rz", "--full-tree", "HEAD", "--", "backend")
        original_records = {}
        for item in tree_raw.split(b"\0"):
            if item:
                header, path = item.split(b"\t", 1)
                mode, kind, oid = header.decode().split()
                original_records[path.decode()] = {"mode": mode, "kind": kind, "oid": oid}
        candidate_hashes = {row["path"]: row["candidate_sha256"] for row in inputs["source_records"] if row["candidate_sha256"] != row["base_sha256"]}
        origins = []
        for row in worker_result["loaded_source_files"]:
            path = row["path"]
            raw = file_under(subject, path).read_bytes()
            assert digest(raw) == row["sha256"]
            entry = original_records[path]
            if path in candidate_hashes:
                assert digest(raw) == candidate_hashes[path]
                role = "PINNED_CANDIDATE"
            else:
                assert hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest() == entry["oid"]
                role = "ORIGINAL_INTEGRATION_BASE_BYTES"
            origins.append({**row, "base_record": entry, "role": role})
        save(out / "LOADED-SOURCE-BINDING.json", {"records": origins, "qualification": "Loaded physical origins, not all-function/cache/startup proof"})
        for row in inputs["source_records"]:
            assert digest(file_under(subject, row["path"]).read_bytes()) == row["candidate_sha256"]
        changed = git("final-paths", subject, "diff", "--name-only", "HEAD").decode().splitlines()
        assert sorted(changed) == sorted(candidate_hashes)
        git("candidate-diff-after", subject, "diff", "--binary", "HEAD")
        save(out / "EXACT-CASE-VALIDATION.json", {"whole142_once": True, "formerly_native61_once": True,
            "setup_call_teardown_all_passed": True, "failures_errors_skips": 0,
            "native_database_counts": inputs["expected_database_counts"], "subject": "Dirty exact integration base+reviewed six-file overlay; not a new source commit"})
        outcome = "EXACT142_ALL_PASS_WITH61_MONGO_DEPENDENT_ON_COMBINED_SIX_OVERLAY"
    except BaseException as exc:
        error = {"type": type(exc).__name__, "message": str(exc)}
        traceback.print_exc()
    finally:
        # This is post-worker read-only observation, not extra fixture cleanup.
        capture.deadline = time.monotonic() + 45
        if container is not None:
            try:
                assert owned() == container
                _, dbs = mongo("remaining-databases", "print(JSON.stringify(db.adminCommand({listDatabases:1,nameOnly:true})))")
                names = sorted(row["name"] for row in json.loads(dbs)["databases"])
                database_cleanup = {"state": "OBSERVED", "remaining": names}
                assert not [name for name in names if name not in {"admin", "local", "config"}], "original fixture databases remain; no repair/drop normalization"
            except BaseException as exc:
                database_cleanup_error = {"type": type(exc).__name__, "message": str(exc)}
        try:
            capture.deadline = time.monotonic() + 45
            save(out / "CLEANUP.json", remove_owned(capture, request, container))
        except BaseException as exc:
            cleanup_error = {"type": type(exc).__name__, "message": str(exc)}
        save(out / "RESULT.json", {"outcome": outcome, "error": error, "cleanup_error": cleanup_error,
             "database_cleanup": database_cleanup, "database_cleanup_error": database_cleanup_error,
             "subject_git_sha": B, "subject_tree": TREE, "code_git_sha": args.code_sha,
             "scope": "Synthetic R4 diagnostic on exact integration base+six overlay; no deployment/worker activation/base acceptance"})
    return 0 if error is cleanup_error is database_cleanup_error is None and outcome == "EXACT142_ALL_PASS_WITH61_MONGO_DEPENDENT_ON_COMBINED_SIX_OVERLAY" else 1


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
    parser.add_argument("--phase", choices=["NATIVE"])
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
