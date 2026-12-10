#!/usr/bin/env python3
"""Local read-only metadata diagnostic. This never imports or runs an owner."""
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import stat
import sys

LIMIT = 2 * 1024 * 1024
FIELDS = ("st_dev", "st_ino", "st_mode", "st_size", "st_nlink", "st_mtime_ns", "st_ctime_ns", "st_file_attributes")
OLD = "chatwoot-v2-open-51ddec9ea34dfd6de98c1a4e4007ec9753b0029c/"
PREPARE = "rubyopt-267-e478f145-prepare-v1/"
FILES = (
    ("downloads", "Prepare-AMASI-267-Rubyopt-Revision.py", "c7d9b6d58814c52721452f0a3ef17ab545e42fbcd0a7cf3935ef63b17f5a4e3d", 133464),
    ("state", PREPARE + "begin.json", None, None),
    ("state", PREPARE + "result.json", "3da2b370e8a2e4923275cac8d4eb88d3aa5fb1d08bf2abc6bad88ac01588e5f0", None),
    ("state", "activation-267-e478f145-owner-state.json", None, None),
    ("state", "activation-267-e478f145-continuation-v1.json", "cdf5b8ab969fca4d680909861f58cc0124ba75998b08d05d735a021e3067d916", None),
    ("state", "activation-267-e478f145-retention-recovery-v1.json", "2d68ff3e0de90aab089743acac0388e6ee151d1ab1e4467ea859efc106e29ac3", None),
    ("state", "purpose-267-e478f145-owner-attempt.json", None, None),
    ("state", OLD + "export_active_backup.py", "1f3526407f31c981702ac06b0a856dfee509804ce384a208d92b362c3358290b", None),
    ("state", OLD + "verify_active_backup_owner.py", "a37c0fe5502af5ce1c9949ebf1628903fc6168ee29bad616c69132aa0025b7cb", None),
    ("state", OLD + "verify_active_recovery_target.py", "8d432914a5c9952ca4cb6f5ebac3068bb3440ca62900f39b409025addcbe69fe", None),
    ("state", "export_recovery_bundle.py", "9534eec5d3e3c907600ec85e30bf4957da8fac19d7e37630cb975e5c06642b87", None),
    ("state", "build_recovery_bundle_target.py", "78264863f5d820cfffd86986446952a7b6886855351736d1027f0bb6368a93c4", None),
)
TARGETS = ("rubyopt-267-e478f145-activate-v1", "chatwoot-v2-267-e478f145-rubyopt-v1")


class Rejected(Exception):
    pass


def check(info, directory=False):
    kind = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    if not kind or getattr(info, "st_file_attributes", 0) & 0x400:
        raise Rejected("UNSAFE_PATH")
    return info


def parents(path):
    for parent in path.parents:
        check(parent.lstat(), True)


def identity(info):
    return tuple(getattr(info, name, 0) for name in FIELDS)


def differences(*infos):
    values = [identity(info) for info in infos]
    return [name for index, name in enumerate(FIELDS) if len({row[index] for row in values}) != 1]


def comparison(before, opened, after, final):
    changed = differences(before, opened, after, final)
    return {"mismatch_fields": changed,
            "lstat_stable": identity(before) == identity(final),
            "fstat_stable": identity(opened) == identity(after),
            "previous_seven_fields_equal": not [name for name in changed if name != "st_ctime_ns"],
            "current_eight_fields_equal": not changed}


def probe(path, pin, expected_size):
    row = {"file": path.name, "status": "READ_REJECTED", "known_hash": pin is not None,
           "hash_matches": None, "expected_size_matches": None}
    try:
        parents(path)
        before = check(path.lstat())
        if not 0 < before.st_size <= LIMIT:
            raise Rejected("SIZE_REJECTED")
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(path, flags)
        try:
            opened = check(os.fstat(fd))
            if any(name != "st_ctime_ns" for name in differences(before, opened)):
                row["mismatch_fields"] = differences(before, opened)
                raise Rejected("IDENTITY_CHANGED_BEFORE_READ")
            data = bytearray()
            while len(data) <= LIMIT:
                block = os.read(fd, min(65536, LIMIT + 1 - len(data)))
                if not block:
                    break
                data.extend(block)
            after = check(os.fstat(fd))
        finally:
            os.close(fd)
        final = check(path.lstat())
        parents(path)
        row.update(comparison(before, opened, after, final))
        row["read_size_matches"] = len(data) == before.st_size == after.st_size
        row["hash_matches"] = hashlib.sha256(data).hexdigest() == pin if pin else None
        row["expected_size_matches"] = len(data) == expected_size if expected_size is not None else None
        row["status"] = "OBSERVED"
    except FileNotFoundError:
        row["status"] = "ABSENT"
    except Rejected as error:
        row["status"] = error.args[0]
    except OSError:
        pass
    return row


def presence(path):
    try:
        parents(path)
        check(path.lstat(), True)
        status = "PRESENT_DIRECTORY"
    except FileNotFoundError:
        status = "ABSENT"
    except (Rejected, OSError):
        status = "UNSAFE_OR_UNREADABLE"
    return {"file": path.name, "status": status}


def roots():
    profile, local = os.environ.get("USERPROFILE", ""), os.environ.get("LOCALAPPDATA", "")
    if (PureWindowsPath(profile) != PureWindowsPath("C:/Users/amasi") or
            PureWindowsPath(local) != PureWindowsPath("C:/Users/amasi/AppData/Local")):
        raise Rejected("OWNER_ENVIRONMENT_REJECTED")
    return {"downloads": Path(profile) / "Downloads",
            "state": Path(local) / "AMASI/OVH-Setup/chatwoot-migration"}


def main():
    report = {"schema": "amasi267_local_owner_input_diagnostic_v1", "ok": False,
              "read_only": True, "local_only": True, "activation_requested": False,
              "activation_performed": False, "retry_permitted": False,
              "python_version": list(sys.version_info[:3])}
    try:
        if os.name != "nt" or sys.argv[1:] != ["--inspect-owner-inputs"]:
            raise Rejected("WINDOWS_FIXED_DIAGNOSTIC_ARGUMENT_REQUIRED")
        base = roots()
        report["files"] = [probe(base[scope] / name, pin, size) for scope, name, pin, size in FILES]
        report["targets"] = [presence(base["state"] / name) for name in TARGETS]
        report["ok"] = all(row["status"] == "OBSERVED" for row in report["files"])
        report["reason_code"] = "LOCAL_COLLECTION_COMPLETE" if report["ok"] else "LOCAL_COLLECTION_INCOMPLETE"
    except BaseException:
        report["reason_code"] = "LOCAL_DIAGNOSTIC_ADMISSION_REJECTED"
    print(json.dumps(report, sort_keys=True, ensure_ascii=True))
    return 0 if report["ok"] else 2


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    raise SystemExit(main())
