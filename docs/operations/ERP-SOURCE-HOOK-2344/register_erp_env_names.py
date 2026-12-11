"""Append eight disabled ERP names to the pinned preview .env, never enable them.

Run outside /app. Public settings arrive as a bounded JSON object on stdin.
The fixed digest admits only the separately reviewed mapping, without storing
its values in source. Default mode checks only; mutation requires the flag.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import unicodedata

HEAD = "d0ba4565b3e2244de9d92ccf15bcfb77f3c00eaf"
TREE = "763e8735285d572f0480c724824914e6e6cd6a56"
SETTINGS_SHA = "5953ca9e1211dfb32f033bb818b8a4009dfa25a97e6d7ab7a9b50817a3de968c"
APP = Path("/app")
BACKUPS = Path("/tmp/amasi-erp-env-name-registration")
NAMES = (
    "MEZAN_ERP_SOURCE_ENABLED", "MEZAN_ERP_PERIOD_SOURCE_ENABLED",
    "MEZAN_ERP_SOURCE_OWNER_ID", "MEZAN_ERP_SOURCE_KEY_ID",
    "MEZAN_ERP_SOURCE_HMAC_KEY", "MEZAN_ERP_SOURCE_TENANT_ID",
    "MEZAN_ERP_SOURCE_COMPANY", "MEZAN_ERP_SOURCE_STORE_ID",
)
MAX_ENV = 1024 * 1024


class Refused(Exception):
    pass


def need(value, code):
    if not value:
        raise Refused(code)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def settings(raw, expected=SETTINGS_SHA):
    def pairs(items):
        result = {}
        for key, value in items:
            need(key not in result, "duplicate_setting")
            result[key] = value
        return result
    need(0 < len(raw) <= 8192, "settings_size")
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs)
    except Refused:
        raise
    except Exception:
        raise Refused("settings_invalid") from None
    need(type(value) is dict and set(value) == set(NAMES), "setting_names")
    need(all(type(v) is str and len(v) <= 256 and
             not any(unicodedata.category(c) in {"Cc", "Zl", "Zp"} for c in v)
             for v in value.values()), "setting_value_shape")
    need(value[NAMES[0]] == value[NAMES[1]] == "0" and value[NAMES[4]] == "",
         "disabled_empty_secret_required")
    need(digest(canonical(value)) == expected, "settings_identity")
    return value


def safe_path(path):
    path = Path(path)
    need(path.is_absolute() and path.resolve() == path, "path_link_refused")
    return path


def identity(info):
    return tuple(getattr(info, name) for name in
                 ("st_dev", "st_ino", "st_mode", "st_uid", "st_gid", "st_nlink",
                  "st_size", "st_mtime_ns", "st_ctime_ns"))


def read_file(path, limit=MAX_ENV, private=False):
    path = safe_path(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        mode = stat.S_IMODE(before.st_mode)
        need(stat.S_ISREG(before.st_mode) and before.st_nlink == 1 and
             not mode & 0o7022 and before.st_size <= limit, "file_metadata")
        need(not private or (mode == 0o600 and before.st_uid == os.geteuid()),
             "backup_not_private")
        # Do not discard ACLs, labels or other metadata during replacement.
        need(not os.listxattr(stream.fileno()), "extended_metadata_requires_review")
        raw = stream.read(limit + 1)
        need(len(raw) == before.st_size and identity(before) ==
             identity(os.fstat(stream.fileno())), "file_changed")
    need(identity(path.lstat()) == identity(before), "path_changed")
    return raw, before


def check_original(raw):
    need(not raw.startswith(b"\xef\xbb\xbf"), "env_bom_requires_review")
    try:
        text = raw.decode("utf-8")
    except UnicodeError:
        raise Refused("env_encoding") from None
    need(not any((unicodedata.category(c) in {"Cc", "Zl", "Zp"}
                  and c not in "\t\r\n") for c in text), "env_control_character")
    need("\r" not in text.replace("\r\n", ""), "env_line_ending")
    # Refuse any target-name occurrence, including commented/quoted variants.
    need(not any(name.encode() in raw for name in NAMES), "target_name_present")
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = re.fullmatch(
            r"[ \t]*(?:export[ \t]+)?[A-Za-z_][A-Za-z0-9_]*"
            r"(?:[ \t]*=[ \t]*(.*))?[ \t]*", line)
        need(match is not None, "env_syntax_requires_review")
        value = match.group(1) or ""
        if value.startswith(("'", '"')):
            quote, index = value[0], 1
            while index < len(value):
                if value[index] == "\\":
                    index += 2
                elif value[index] == quote:
                    break
                else:
                    index += 1
            need(index < len(value) and
                 (not value[index + 1:].strip() or
                  value[index + 1:].lstrip().startswith("#")),
                 "multiline_or_unclosed_value_requires_review")


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def stage(path, raw, uid, gid, mode):
    """Create a private temporary sibling and fsync before exposing final mode."""
    temp = path.parent / (".erp-env-registration-" + secrets.token_hex(12))
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                 os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fchown(stream.fileno(), uid, gid)
            os.fchmod(stream.fileno(), mode)
            need(not os.listxattr(stream.fileno()), "extended_metadata_requires_review")
            os.fsync(stream.fileno())
        return temp
    except Exception:
        temp.unlink(missing_ok=True)
        raise


def private_backup(directory, raw):
    directory = safe_path(directory)
    try:
        directory.mkdir(mode=0o700)
        sync_dir(directory.parent)
    except FileExistsError:
        pass
    info = directory.lstat()
    need(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid() and
         stat.S_IMODE(info.st_mode) == 0o700 and not os.listxattr(directory),
         "backup_directory_not_private")
    destination = directory / ("before-" + digest(raw) + ".env")
    if os.path.lexists(destination):
        saved, _ = read_file(destination, private=True)
        need(saved == raw, "backup_conflict")
        return digest(saved)
    temp = stage(destination, raw, os.geteuid(), os.getegid(), 0o600)
    try:
        # The owner-only directory and held release lock exclude peer writers.
        need(not os.path.lexists(destination), "backup_conflict")
        os.replace(temp, destination)
        sync_dir(directory)
    finally:
        temp.unlink(missing_ok=True)
    saved, _ = read_file(destination, private=True)
    need(saved == raw, "backup_verification")
    return digest(saved)


def register(env, values, backup_dir, *, apply=False, before_replace=None):
    """Real filesystem transaction; tests pass only isolated fixture paths."""
    raw, original = read_file(env)
    check_original(raw)
    newline = b"\r\n" if b"\r\n" in raw else b"\n"
    lines = ["# Disabled ERP source name registration"]
    for name in NAMES:
        value = values[name]
        lines.append(name + "=" + (json.dumps(value, ensure_ascii=False)
                                  if value and name not in NAMES[:2] else value))
    suffix = (b"" if not raw or raw.endswith(b"\n") else newline)
    suffix += newline + newline.join(line.encode("utf-8") for line in lines) + newline
    proposed = raw + suffix
    result = {"schema": "amasi-erp-env-name-registration-v1",
              "status": "checked", "applied": False, "names": list(NAMES),
              "before_sha256": digest(raw), "after_sha256": digest(proposed),
              "source_commit": HEAD, "source_tree": TREE}
    if not apply:
        return result
    result["backup_sha256"] = private_backup(backup_dir, raw)
    temp = stage(env, proposed, original.st_uid, original.st_gid,
                 stat.S_IMODE(original.st_mode))
    try:
        if before_replace:
            before_replace()
        current, metadata = read_file(env)
        need(current == raw and identity(metadata) == identity(original), "env_changed")
        os.replace(temp, env)
        result["applied"] = True
        sync_dir(env.parent)
        observed, metadata = read_file(env)
        need(observed == proposed and metadata.st_uid == original.st_uid and
             metadata.st_gid == original.st_gid and
             stat.S_IMODE(metadata.st_mode) == stat.S_IMODE(original.st_mode),
             "post_replace_verification")
        result["status"] = "registered"
        return result
    except Exception:
        if result["applied"]:
            # Never roll back over another writer. The private backup remains.
            result["status"] = "verification_unknown"
            return result
        raise
    finally:
        temp.unlink(missing_ok=True)


def git(*arguments, expected=0):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
               GIT_OPTIONAL_LOCKS="0")
    proc = subprocess.run(["/usr/bin/git", "-c", "core.fsmonitor=false",
                           "-C", str(APP), *arguments],
                          env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, timeout=15, check=False)
    need(proc.returncode == expected and len(proc.stdout) <= 4096, "git_guard")
    return proc.stdout.decode("ascii").strip()


@contextmanager
def repository_guard():
    need(not Path(__file__).resolve().is_relative_to(APP), "helper_inside_app")
    safe_path(APP)
    lock = APP / ".git/.mezan-production-release.lock.operation.lock"
    _, metadata = read_file(lock, 1024, private=True)
    fd = os.open(lock, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        need(identity(os.fstat(fd)) == identity(metadata), "guard_lock_changed")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        need(not os.path.lexists(APP / ".git/mezan-production-release.lock"),
             "release_lease_active_or_incomplete")
        need(git("rev-parse", "--show-toplevel") == str(APP) and
             git("rev-parse", "HEAD") == HEAD and
             git("rev-parse", "HEAD^{tree}") == TREE, "source_identity")
        git("diff", "--quiet", "--no-ext-diff")
        git("diff", "--cached", "--quiet", "--no-ext-diff")
        git("ls-files", "--error-unmatch", "backend/.env", expected=1)
        git("check-ignore", "-q", "--", "backend/.env")
        yield
    finally:
        os.close(fd)


def main(argv=None):
    class Parser(argparse.ArgumentParser):
        def error(self, message):
            raise Refused("arguments_invalid")
    try:
        parser = Parser(add_help=False)
        parser.add_argument("--apply-name-registration", action="store_true")
        args = parser.parse_args(argv)
        values = settings(sys.stdin.buffer.read(8193))
        with repository_guard():
            result = register(APP / "backend/.env", values, BACKUPS,
                              apply=args.apply_name_registration)
        print(json.dumps(result, sort_keys=True, separators=(",", ":")))
        return 0 if result["status"] in {"checked", "registered"} else 2
    except Exception as error:
        code = str(error) if type(error) is Refused else "operation_refused"
        print(json.dumps({"schema": "amasi-erp-env-name-registration-v1",
                          "status": "blocked", "reason_code": code},
                         sort_keys=True, separators=(",", ":")))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
