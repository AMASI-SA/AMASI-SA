"""Owned preserved shared update; never prepares a lease or publishes."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile

A = "7b820b8b56db2114679a44b4c7634ee7c84dba9e"
B = "a57bb2c55680815aad53984ac510f806dffe6b94"
J = "363414c509dcb4d299969df03c745c8eda8f6dce"
ROOT = Path("/app")
RECEIPT = Path("/tmp/receipt-2444-shared-20261215.json")


def run(argv):
    p = subprocess.run(argv, cwd=ROOT, capture_output=True, text=True)
    if p.returncode:
        raise RuntimeError("operation failed: " + argv[0])
    return p.stdout.strip()


def checksum(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def member(path):
    info = path.lstat()
    row = {"mode": stat.S_IMODE(info.st_mode)}
    if stat.S_ISLNK(info.st_mode):
        row.update(kind="symlink", target=os.readlink(path))
    elif stat.S_ISREG(info.st_mode):
        row.update(kind="file", size=info.st_size, sha256=checksum(path))
    elif stat.S_ISDIR(info.st_mode):
        row.update(kind="directory")
    else:
        raise RuntimeError("unsupported preservation member")
    return row


def tree(path):
    rows = {".": member(path)}
    if path.is_dir() and not path.is_symlink():
        for parent, directories, files in os.walk(path, followlinks=False):
            for name in sorted(directories + files):
                p = Path(parent) / name
                rows[p.relative_to(path).as_posix()] = member(p)
    return rows


def untracked():
    p = subprocess.run(["git", "ls-files", "--others", "--exclude-standard", "-z"],
                       cwd=ROOT, capture_output=True, check=True)
    paths = [item.decode() for item in p.stdout.split(b"\0") if item]
    return {relative: member(ROOT / relative) for relative in sorted(paths)}


def preserve(relative, work):
    source = ROOT / relative
    if not source.exists() and not source.is_symlink():
        return
    assert source.parent.resolve().is_relative_to(ROOT), "source escapes shared workspace"
    target = work / "generated" / relative
    assert target.parent.resolve().is_relative_to(work), "backup escapes owned workspace"
    assert not target.exists() and not target.is_symlink()
    target.parent.mkdir(parents=True, exist_ok=True)
    before = tree(source)
    if source.is_symlink():
        target.symlink_to(os.readlink(source))
    elif source.is_dir():
        shutil.copytree(source, target, symlinks=True, copy_function=shutil.copy2)
    else:
        shutil.copy2(source, target)
    assert tree(target) == before, "generated backup differs"
    assert tree(source) == before, "generated output changed during backup"
    if source.is_dir() and not source.is_symlink():
        shutil.rmtree(source)
    else:
        source.unlink()
    record.setdefault("preserved_generated", []).append(relative)
    save()


def save(**fields):
    record.update(fields)
    temporary = RECEIPT.with_suffix(".json.pending")
    temporary.write_text(json.dumps(record, sort_keys=True), encoding="utf-8")
    os.replace(temporary, RECEIPT)


def compare_untracked(before, after):
    assert set(after) == set(before), "untracked membership changed"
    appended = []
    for relative, original in before.items():
        current = after[relative]
        if current == original:
            continue
        assert relative == ".emergent/stripped_env_names", "untracked content changed"
        assert original["kind"] == current["kind"] == "file"
        assert current["mode"] == original["mode"] and current["size"] >= original["size"]
        with (ROOT / relative).open("rb") as stream:
            prefix = stream.read(original["size"])
        assert hashlib.sha256(prefix).hexdigest() == original["sha256"], "platform metadata prefix changed"
        appended.append({"path": relative, "appended_bytes": current["size"] - original["size"]})
    return appended


if __name__ == "__main__":
    merge = sys.argv[1]
    assert re.fullmatch(r"[0-9a-f]{40}", merge)
    with RECEIPT.open("x", encoding="utf-8") as output:
        output.write("{}")
    record = {"pid": os.getpid(), "source": A, "intent": B, "base": J, "merge": merge,
              "lease_created": False, "published": False, "financial_writes": False}
    try:
        sys.dont_write_bytecode = True
        sys.path.insert(0, str(ROOT))
        from scripts import production_release_guard as guard
        assert guard.status() == {"active": False}, "lease is not inactive"
        with guard._release_operation_lock():
            assert not guard.LEASE_PATH.exists() and not guard.LEASE_DIR.exists(), "lease appeared"
            assert run(["git", "branch", "--show-current"]) == "hotfix/prod-snap-meta-final"
            assert run(["git", "rev-parse", "HEAD"]) == J
            assert not run(["git", "status", "--porcelain=v1", "-uno"])
            run(["git", "fetch", "--quiet", "origin", "hotfix/prod-snap-meta-final"])
            assert run(["git", "rev-parse", "origin/hotfix/prod-snap-meta-final"]) == merge
            assert run(["git", "show", "-s", "--format=%P", merge]).split() == [J, B]
            assert run(["git", "rev-parse", merge + "^{tree}"]) == run(["git", "rev-parse", B + "^{tree}"])
            assert run(["git", "diff", "--name-only", A, merge]) == "release/release-intent-v5.json"
            work = Path(tempfile.mkdtemp(prefix="receipt-2444-preserve-", dir="/tmp"))
            before = untracked()
            before_path = work / "untracked-before.json"
            before_path.write_text(json.dumps(before, sort_keys=True), encoding="utf-8")
            save(phase="preserving", work=str(work), before_manifest_sha256=checksum(before_path),
                 untracked_count=len(before))
            tracked = run(["git", "ls-files", "backend", "scripts"]).splitlines()
            caches = sorted({str(Path(p).parent / "__pycache__") for p in tracked if p.endswith(".py")})
            for relative in caches:
                assert not run(["git", "ls-files", relative]), "tracked bytecode cannot move"
                preserve(relative, work)
            for relative in ("frontend/build", "frontend/.release", "frontend/node_modules",
                             "backend/release_identity.json"):
                assert not run(["git", "ls-files", relative]), "generated path is tracked"
                preserve(relative, work)
            run(["git", "merge", "--ff-only", merge])
            assert run(["git", "rev-parse", "HEAD"]) == merge
            compare_untracked(before, untracked())
            log = work / "configured-adapter.log"
            save(phase="configured_adapter_running", log=str(log))
            environment = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", REACT_APP_BACKEND_URL="https://mezansalla.com")
            with log.open("w", encoding="utf-8") as output:
                result = subprocess.run(["yarn", "build"], cwd=ROOT / "frontend", env=environment,
                                        stdout=output, stderr=subprocess.STDOUT)
            assert result.returncode == 0, "shared configured adapter failed"
            intent = json.loads((ROOT / "release/release-intent-v5.json").read_bytes())
            assert intent["source_git_sha"] == A
            assert json.loads((ROOT / "backend/release_identity.json").read_bytes()) == intent["runtime_identity"]
            assert not run(["git", "status", "--porcelain=v1", "-uno"])
            after = untracked()
            appended = compare_untracked(before, after)
            after_path = work / "untracked-after.json"
            after_path.write_text(json.dumps(after, sort_keys=True), encoding="utf-8")
            save(phase="shared_adapter_passed", exit_code=0, release_id=intent["runtime_identity"]["release_id"],
                 adapter_log_sha256=checksum(log), after_manifest_sha256=checksum(after_path),
                 platform_metadata_appends=appended, untracked_preserved=True)
    except BaseException as error:
        save(phase="failed", error_type=type(error).__name__, error=str(error))
        raise
