"""One-time private workspace import of the authenticated #267 purpose pairs.

This changes only the observed /app/backend/.env preparation file. It does not
publish, restart, call a provider, enable a Live setting, or activate WhatsApp.
The original file and a durable intent remain in a root-private journal. Any
existing journal or pending file requires review; no overwrite/retry/recovery
mode is exposed. Never print a private return value or upload the journal.
"""
import argparse
import contextlib
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
import types

SCHEMA = "amasi267_purpose_workspace_apply_v1"
SOURCE = "e478f1454ec6c8b28a5c9eb51e39ac53baf847dc"
MEZAN_SOURCE = "3de3df2dc2f4f524bcde1ec43cf44c2e3e712e10"
REQUEST_SHA256 = "ffb0377ef8420227a13f95ab0838313bb595b9e3dcb4ec65a768dbd145bec665"
ENV_SHA256 = "d6ff672a0096136d8bfe5d8ab7bb95e69ff0cee9409434942f42f5b31ad9eede"
TRANSFER_SHA256 = "17a0a78fc7feb2a19e5ece25640535506ea713a6b886f73e2d1a8ed4c507f640"
INSPECTOR_SHA256 = "2ee5d1476b0bdec480009985fc1ee4eb2eb3bb137037cd7ceaea8c358b7c2291"
GUARD_SHA256 = "4e56f1f60f5f79931658b8f95a0aeb2269471025ca84f7e5b651cd284806349a"
WORKSPACE = Path("/app")
ENV_FILE = WORKSPACE / "backend/.env"
GIT_DIR = WORKSPACE / ".git"
GUARD_FILE = WORKSPACE / "scripts/production_release_guard.py"
GUARD_OPERATION_NAME = ".mezan-production-release.lock.operation.lock"
GUARD_LEASE_NAME = "mezan-production-release.lock"
RECIPIENT = Path("/root/amasi267-purpose-transfer-e478f145")
INSPECTOR_FILE = RECIPIENT / "inspect267_purpose_mezan.py"
TRANSFER_FILE = RECIPIENT / "AMASI-267-Purpose-Transfer.json"
JOURNAL = RECIPIENT / "apply-workspace-v1"
PENDING_NAME = ".env.amasi267-purpose-pending"
SCOPES = {"product-commercial": "PRODUCT_COMMERCIAL", "sales-handoff": "SALES_HANDOFF"}
SUFFIXES = ("ENABLED", "OWNER_ID", "KEY_ID", "KEY_HEX")
ADDED_NAMES = tuple("AMASI_WHATSAPP_" + scope + "_" + suffix
                    for scope in SCOPES.values() for suffix in SUFFIXES)
REASONS = frozenset({"WORKSPACE_PAIRS_APPLIED", "ROOT_REQUIRED", "INSPECTOR_REJECTED",
    "CONTEXT_REJECTED", "TRANSFER_HASH_MISMATCH", "ATTEMPT_EXISTS", "PENDING_EXISTS",
    "PRIVATE_DIRECTORY_REJECTED", "FILE_CHANGED", "EXCLUSIVE_LOCK_BUSY", "CANDIDATE_REJECTED",
    "SOURCE_CHANGED", "RELEASE_GUARD_REJECTED", "RELEASE_GUARD_ACTIVE", "WRITE_FAILED",
    "WORKSPACE_APPLY_FAILED_REVIEW_REQUIRED", "INSPECTION_REJECTED"})


class ApplyRejected(Exception):
    pass


def need(ok, code):
    if not ok:
        raise ApplyRejected(code)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"),
                       ensure_ascii=True, allow_nan=False) + "\n").encode("ascii")


def identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
            info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def directory_identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid)


def safe_directory(path, *, private=False):
    need(path.is_absolute(), "PRIVATE_DIRECTORY_REJECTED")
    for part in (path, *path.parents):
        current = part.lstat()
        need(stat.S_ISDIR(current.st_mode) and current.st_uid == 0
             and not current.st_mode & 0o022, "PRIVATE_DIRECTORY_REJECTED")
    need(not private or stat.S_IMODE(path.lstat().st_mode) == 0o700,
         "PRIVATE_DIRECTORY_REJECTED")


def open_directory(path, *, private=False):
    safe_directory(path, private=private)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(path.anchor, flags)
    try:
        for part in path.parts[1:]:
            before = os.stat(part, dir_fd=fd, follow_symlinks=False)
            need(stat.S_ISDIR(before.st_mode) and before.st_uid == 0
                 and not before.st_mode & 0o022, "PRIVATE_DIRECTORY_REJECTED")
            following = os.open(part, flags, dir_fd=fd)
            try:
                need(directory_identity(before) == directory_identity(os.fstat(following))
                     == directory_identity(os.stat(part, dir_fd=fd, follow_symlinks=False)),
                     "PRIVATE_DIRECTORY_REJECTED")
            except BaseException:
                os.close(following)
                raise
            os.close(fd)
            fd = following
        directory_current(path, fd)
        return fd
    except BaseException:
        os.close(fd)
        raise


def directory_current(path, fd):
    safe_directory(path)
    need(directory_identity(path.lstat()) == directory_identity(os.fstat(fd)),
         "PRIVATE_DIRECTORY_REJECTED")


def absent(fd, name, code):
    try:
        os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    raise ApplyRejected(code)


def protected_bytes(path, *, limit):
    safe_directory(path.parent, private=True)
    before = path.lstat()
    need(stat.S_ISREG(before.st_mode) and before.st_uid == 0
         and stat.S_IMODE(before.st_mode) == 0o600 and before.st_nlink == 1
         and 0 < before.st_size <= limit, "INSPECTOR_REJECTED")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        raw = os.read(fd, limit + 1)
        need(len(raw) == before.st_size and identity(before) == identity(os.fstat(fd))
             == identity(path.lstat()), "FILE_CHANGED")
        return raw
    finally:
        os.close(fd)


def load_inspector():
    raw = protected_bytes(INSPECTOR_FILE, limit=131072)
    need(sha(raw) == INSPECTOR_SHA256, "INSPECTOR_REJECTED")
    module = types.ModuleType("amasi267_authenticated_private_receiver")
    module.__file__ = str(INSPECTOR_FILE)
    exec(compile(raw, str(INSPECTOR_FILE), "exec"), module.__dict__)
    need((module.SOURCE, module.MEZAN_SOURCE, module.REQUEST_SHA256, module.ENV_SHA256,
          module.WORKSPACE, module.ENV_FILE, module.RECIPIENT) ==
         (SOURCE, MEZAN_SOURCE, REQUEST_SHA256, ENV_SHA256, WORKSPACE, ENV_FILE, RECIPIENT),
         "CONTEXT_REJECTED")
    return module


def check_source(receiver):
    reader = receiver.Reader()
    with reader.guard():
        receiver.verify_source(reader)


def guard_source_snapshot():
    safe_directory(GUARD_FILE.parent)
    before = GUARD_FILE.lstat()
    need(stat.S_ISREG(before.st_mode) and before.st_uid == 0 and before.st_nlink == 1
         and not before.st_mode & 0o022 and before.st_size == 68995, "RELEASE_GUARD_REJECTED")
    fd = os.open(GUARD_FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        raw = os.read(fd, 68996)
        need(len(raw) == 68995 and sha(raw) == GUARD_SHA256 and identity(before)
             == identity(os.fstat(fd)) == identity(GUARD_FILE.lstat()), "RELEASE_GUARD_REJECTED")
    finally:
        os.close(fd)
    return identity(before)


def acquire_release_guard(fds):
    """Hold the exact guard's existing operation mutex; never create a lease.

    Official status releases this mutex before returning. Holding it here
    excludes another cooperating prepare across the private file mutation.
    The official status command must not be called while this lock is held.
    """
    code = guard_source_snapshot()
    git_fd = open_directory(GIT_DIR)
    fds.append(git_fd)
    before = os.stat(GUARD_OPERATION_NAME, dir_fd=git_fd, follow_symlinks=False)
    need(stat.S_ISREG(before.st_mode) and before.st_uid == 0 and before.st_nlink == 1
         and stat.S_IMODE(before.st_mode) == 0o600 and before.st_size == 0,
         "RELEASE_GUARD_REJECTED")
    lock_fd = os.open(GUARD_OPERATION_NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                      dir_fd=git_fd)
    fds.append(lock_fd)
    fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    guard = (git_fd, lock_fd, identity(before), code)
    require_guard_inactive(None, guard)
    return guard


def require_guard_inactive(_receiver, guard):
    git_fd, lock_fd, expected, code = guard
    directory_current(GIT_DIR, git_fd)
    need(identity(os.fstat(lock_fd)) == expected
         == identity(os.stat(GUARD_OPERATION_NAME, dir_fd=git_fd, follow_symlinks=False))
         and guard_source_snapshot() == code, "RELEASE_GUARD_REJECTED")
    absent(git_fd, GUARD_LEASE_NAME, "RELEASE_GUARD_ACTIVE")


def candidate_bytes(receiver, baseline, request, inspection):
    from dotenv import dotenv_values
    from dotenv.parser import parse_stream
    workspace = receiver.workspace_inputs(baseline, request)
    pairs = inspection.private_pairs()
    need(type(pairs) is dict and set(pairs) == set(SCOPES), "CANDIDATE_REJECTED")
    values = {}
    for purpose, name in SCOPES.items():
        key, key_id = pairs[purpose]
        expected_id = rb"wa-pc-[0-9a-f]{18}" if purpose == "product-commercial" else rb"wa-sh-[0-9a-f]{18}"
        need(type(key) is bytes and len(key) == 32 and type(key_id) is bytes
             and re.fullmatch(expected_id, key_id), "CANDIDATE_REJECTED")
        prefix = "AMASI_WHATSAPP_" + name + "_"
        values.update({prefix + "ENABLED": "1", prefix + "OWNER_ID": workspace.owner,
                       prefix + "KEY_ID": key_id.decode("ascii"), prefix + "KEY_HEX": key.hex()})
    need(set(values) == set(ADDED_NAMES), "CANDIDATE_REJECTED")
    text = baseline.decode("utf-8", "strict")
    original = dotenv_values(stream=io.StringIO(text), interpolate=False)
    need(not set(original).intersection(ADDED_NAMES), "CANDIDATE_REJECTED")
    addition = b"" if baseline.endswith(b"\n") else b"\n"
    addition += "".join(name + "=" + json.dumps(values[name], ensure_ascii=False) + "\n"
                        for name in ADDED_NAMES).encode("utf-8")
    candidate = baseline + addition
    need(len(candidate) <= receiver.MAX_INPUT, "CANDIDATE_REJECTED")
    parsed = dotenv_values(stream=io.StringIO(candidate.decode("utf-8")), interpolate=False)
    need(parsed == dict(original, **values) and candidate[:len(baseline)] == baseline,
         "CANDIDATE_REJECTED")
    rows = list(parse_stream(io.StringIO(addition.decode("utf-8"))))
    need([x.key for x in rows if x.key] == list(ADDED_NAMES)
         and all(not x.error for x in rows), "CANDIDATE_REJECTED")
    return candidate


def write_exclusive(fd, name, raw, *, gid=None):
    target = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=fd)
    try:
        if gid is not None:
            os.fchown(target, 0, gid)
        info = os.fstat(target)
        need(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1
             and stat.S_IMODE(info.st_mode) == 0o600, "WRITE_FAILED")
        remaining = memoryview(raw)
        while remaining:
            count = os.write(target, remaining)
            need(count > 0, "WRITE_FAILED")
            remaining = remaining[count:]
        os.fsync(target)
        after = os.fstat(target)
        need(after.st_size == len(raw) and identity(after)
             == identity(os.stat(name, dir_fd=fd, follow_symlinks=False)), "FILE_CHANGED")
    finally:
        os.close(target)
    os.fsync(fd)


def result_template():
    return {"schema": SCHEMA, "source_sha": SOURCE, "mezan_source_sha": MEZAN_SOURCE,
        "ok": False, "workspace_only": True, "workspace_configuration_applied": False,
        "config_may_have_changed": False, "private_attempt_created": False,
        "original_bytes_preserved_in_backup": False, "existing_settings_preserved": False,
        "added_settings_count": 0, "provider_called": False, "publication_performed": False,
        "mezan_live_pair_verified": False, "activation_performed": False,
        "retry_permitted": False, "reason_code": "WORKSPACE_APPLY_FAILED_REVIEW_REQUIRED"}


def apply_workspace(receiver, result=None):
    result = result_template() if result is None else result
    fds = []
    prior_umask = None
    try:
        need(os.geteuid() == 0 and os.name == "posix", "ROOT_REQUIRED")
        recipient_fd = open_directory(RECIPIENT, private=True)
        fds.append(recipient_fd)
        absent(recipient_fd, JOURNAL.name, "ATTEMPT_EXISTS")
        env_fd = open_directory(ENV_FILE.parent)
        fds.append(env_fd)
        absent(env_fd, PENDING_NAME, "PENDING_EXISTS")
        guard = acquire_release_guard(fds)
        with contextlib.ExitStack() as inputs:
            env = inputs.enter_context(receiver.ProtectedInput(ENV_FILE, receiver.MAX_INPUT))
            fcntl.flock(env.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            packet = inputs.enter_context(receiver.ProtectedInput(TRANSFER_FILE, receiver.MAX_JSON, private_parent=True))
            need(sha(packet.raw) == TRANSFER_SHA256, "TRANSFER_HASH_MISMATCH")
            request_file = inputs.enter_context(receiver.ProtectedInput(receiver.REQUEST_FILE, receiver.MAX_JSON, private_parent=True))
            request = receiver.parse_json(request_file.raw)
            receiver.validate_request(request, int(time.time()))
            need(sha(env.raw) == ENV_SHA256, "CONTEXT_REJECTED")
            check_source(receiver)
            require_guard_inactive(receiver, guard)
            inspection, inspected = receiver.inspect_transfer(TRANSFER_FILE)
            need(inspected.get("ok") is True and inspected.get("read_only") is True
                 and inspected.get("workspace_only") is True and inspected.get("origin_macs_verified") == 2
                 and inspected.get("live_pair_verified") is False,
                 "INSPECTION_REJECTED")
            candidate = candidate_bytes(receiver, env.raw, request, inspection)
            for item in (env, packet, request_file):
                item.unchanged()
            directory_current(RECIPIENT, recipient_fd)
            directory_current(ENV_FILE.parent, env_fd)
            absent(recipient_fd, JOURNAL.name, "ATTEMPT_EXISTS")
            absent(env_fd, PENDING_NAME, "PENDING_EXISTS")
            receiver.validate_request(request, int(time.time()))
            prior_umask = os.umask(0o077)
            os.mkdir(JOURNAL.name, mode=0o700, dir_fd=recipient_fd)
            result["private_attempt_created"] = True
            os.fsync(recipient_fd)
            journal_fd = open_directory(JOURNAL, private=True)
            fds.append(journal_fd)
            lock_fd = os.open("lock", os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                              0o600, dir_fd=journal_fd)
            fds.append(lock_fd)
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            write_exclusive(journal_fd, "baseline.env", env.raw)
            with receiver.ProtectedInput(JOURNAL / "baseline.env", receiver.MAX_INPUT,
                                         private_parent=True) as backup:
                need(backup.raw == env.raw, "WRITE_FAILED")
                result["original_bytes_preserved_in_backup"] = True
                write_exclusive(journal_fd, "intent.json", canonical({
                    "schema": SCHEMA, "source_sha": SOURCE, "mezan_source_sha": MEZAN_SOURCE,
                    "request_sha256": REQUEST_SHA256, "transfer_sha256": TRANSFER_SHA256,
                    "prior_env_sha256": ENV_SHA256, "candidate_env_sha256": sha(candidate),
                    "added_names": list(ADDED_NAMES), "created_at_unix": int(time.time()),
                    "workspace_only": True, "retry_permitted": False,
                }))
                env.unchanged()
                directory_current(ENV_FILE.parent, env_fd)
                write_exclusive(env_fd, PENDING_NAME, candidate, gid=env.before.st_gid)
                with receiver.ProtectedInput(ENV_FILE.with_name(PENDING_NAME), receiver.MAX_INPUT) as pending:
                    need(pending.raw == candidate, "WRITE_FAILED")
                    check_source(receiver)
                    require_guard_inactive(receiver, guard)
                    for item in (env, packet, request_file, backup, pending):
                        item.unchanged()
                    directory_current(RECIPIENT, recipient_fd)
                    directory_current(JOURNAL, journal_fd)
                    directory_current(ENV_FILE.parent, env_fd)
                    write_exclusive(journal_fd, "replace-intent.json", canonical({
                        "schema": SCHEMA, "source_sha": SOURCE,
                        "prior_env_sha256": ENV_SHA256, "candidate_env_sha256": sha(candidate),
                        "workspace_only": True, "automatic_recovery": False,
                    }))
                    env.unchanged()
                    pending.unchanged()
                    receiver.validate_request(request, int(time.time()))
                    result["config_may_have_changed"] = True
                    os.replace(PENDING_NAME, ENV_FILE.name, src_dir_fd=env_fd, dst_dir_fd=env_fd)
                    os.fsync(env_fd)
                with receiver.ProtectedInput(ENV_FILE, receiver.MAX_INPUT) as installed:
                    need(installed.raw == candidate and installed.before.st_gid == env.before.st_gid,
                         "FILE_CHANGED")
                    for item in (packet, request_file, backup, installed):
                        item.unchanged()
                    check_source(receiver)
                    require_guard_inactive(receiver, guard)
                    result.update(ok=True, workspace_configuration_applied=True,
                        existing_settings_preserved=True, added_settings_count=8,
                        reason_code="WORKSPACE_PAIRS_APPLIED")
                    write_exclusive(journal_fd, "complete.json", canonical(result))
        return result
    except BaseException as error:
        code = str(error) if type(error) is ApplyRejected and str(error) in REASONS else None
        if code is None and isinstance(error, BlockingIOError):
            code = "EXCLUSIVE_LOCK_BUSY"
        if code is None and type(error) is receiver.InspectionRejected:
            code = "INSPECTION_REJECTED"
        result.update(ok=False, workspace_configuration_applied=False,
                      reason_code=code or "WORKSPACE_APPLY_FAILED_REVIEW_REQUIRED")
        return result
    finally:
        for fd in reversed(fds):
            try:
                os.close(fd)
            except BaseException:
                result.update(ok=False, workspace_configuration_applied=False,
                              reason_code="WORKSPACE_APPLY_FAILED_REVIEW_REQUIRED")
        if prior_umask is not None:
            try:
                os.umask(prior_umask)
            except BaseException:
                result.update(ok=False, workspace_configuration_applied=False,
                              reason_code="WORKSPACE_APPLY_FAILED_REVIEW_REQUIRED")


class Quiet:
    def write(self, value):
        return len(value)
    def flush(self):
        pass


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply-reviewed-workspace-pairs", required=True, action="store_true")
    parser.parse_args(argv)
    sys.dont_write_bytecode = True
    result = result_template()
    try:
        with contextlib.redirect_stdout(Quiet()), contextlib.redirect_stderr(Quiet()):
            receiver = load_inspector()
            result = apply_workspace(receiver, result)
    except BaseException as error:
        result.update(ok=False, workspace_configuration_applied=False,
                      reason_code="WORKSPACE_APPLY_FAILED_REVIEW_REQUIRED")
        if type(error) is ApplyRejected and str(error) in REASONS:
            result["reason_code"] = str(error)
    raw = canonical(result)
    need(len(raw) <= 8192, "WRITE_FAILED")
    print(raw.decode("ascii").strip())
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
