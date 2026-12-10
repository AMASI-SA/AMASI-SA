"""Bounded, read-only diagnosis of the original #267 prepare failure.

The authenticated owner wrapper supplies the literal original 20-member map
to main(PROGRAM_MEMBERS). Nothing is installed, retried, resumed, or repaired.
Private configuration and credential values never enter the result.
"""
import contextlib
import fcntl
import hashlib
import importlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
import types


SCHEMA = "amasi267_prepare_diagnostic_v1"
SOURCE_SHA = "e478f1454ec6c8b28a5c9eb51e39ac53baf847dc"
CONTROLLER_SHA256 = "6d91df2e1490649c5ae6b5d60eba7fa4fbab4b09806cb7ce8325363660b017df"
HOST_SHA256 = "90380c87951a938e344e3beb91e1dfba1ec8952e380ba282c97850deb9faa5bc"
PROGRAM = Path("/root/amasi-ovh-setup/stage-267-e478f145/program")
META_LOCK = Path("/run/lock/amasi-meta-catalog-267.lock")
PRIVATE = Path("/srv/mezan-data/agentbot-private")
OWNER_UID = 0
MAX_OUTPUT = 32768
NAMES = tuple("mezan." + purpose + suffix
              for purpose in ("stage", "commercial", "offer-economics",
                              "product-commercial", "sales-handoff")
              for suffix in (".key", ".key-id"))
STAGES = (
    "program_authentication", "host_guard", "journal_absent",
    "existing_shared_locks", "accepted_worker", "accepted_runtime_import",
    "planner_import", "prior_config", "bank_input", "plan", "candidate_config",
    "updater_import", "credential_metadata", "credential_validation",
)
ERROR_CODES = frozenset({
    "wrong_host", "invalid_program_members", "program_inventory_changed",
    "unsafe_directory", "unsafe_file", "file_changed", "file_pin_changed",
    "switch_journal_present", "existing_lock_invalid", "lock_busy",
    "runtime_import_already_loaded", "runtime_import_outside_accepted_worker",
    "credential_metadata_rejected", "credential_inventory_changed",
    "read_only_violation", "network_forbidden", "process_forbidden",
    "invalid_input_bytes", "duplicate_json_key", "invalid_json_constant",
    "invalid_json_object", "invalid_json", "accepted_runtime_parser_rejected",
    "existing_open_composition_required", "observed_caps_changed",
    "private_authority_changed", "existing_catalog_knowledge_changed",
    "prior_runtime_hash_mismatch", "observed_predecessor_changed",
    "prospective_cutover_required", "approved_bank_file_hash_mismatch",
    "approved_bank_digest_mismatch", "approved_bank_count_mismatch",
    "approved_bank_validator_rejected", "candidate_encoding_rejected",
    "invalid_profile_proof", "unapproved_runtime_change",
    "invalid_config", "invalid_config_type", "invalid_runtime_scope",
    "bank_receipt_requires_assisted_order", "bank_amount_only_requires_private_receipts",
    "mezan_catalog_requires_product_reads", "disabled_config_must_not_authorize",
    "invalid_rehearsal_window", "invalid_owner_test_window",
    "visual_index_owner_test_required", "visual_index_private_checkout_conflict",
    "coaching_requires_owner_test_dialogue", "v2_sources_require_pilot",
    "native_meta_requires_reviewed_v2_scope", "v2_pilot_requires_isolated_rehearsal",
    "composition_requires_isolated_read_test", "composition_requires_single_owner_read_rehearsal",
    "invalid_v2_pilot_configuration", "invalid_v2_pilot_testers",
    "invalid_v2_pilot_scope_or_budget", "v2_pilot_budget_exceeds_daily",
    "invalid_facts", "invalid_coaching_bank", "invalid_coaching_digest",
    "invalid_reviewed_guidance", "private_file_mode", "symlinked_file",
    "v2_credential_source_invalid", "credential_changed",
    "invalid_v2_source_credentials", "v2_source_credentials_must_be_distinct",
    "WRONG_HOST", "DOCKER_OVERRIDE_FORBIDDEN", "CONTROLLER_PATH_CHANGED",
    "UNBOUND_PROGRAM_PACKAGE", "UNBOUND_MODULE", "UNSAFE_DIRECTORY",
    "UNSAFE_FILE", "FILE_CHANGED", "FILE_PIN_CHANGED", "DUPLICATE_JSON_KEY",
    "NONFINITE_JSON", "WORKER_SYMLINK", "WORKER_SPECIAL_FILE",
    "WORKER_CLOSURE_CHANGED", "WRONG_ACCEPTED_RECEIPT", "WRONG_ACCEPTED_SOURCE",
    "WRONG_ACCEPTED_CHECKS", "WRONG_WORKER_INVENTORY", "META_IMAGE_CLOSURE_CHANGED",
})
EXCEPTION_CLASSES = frozenset({
    "DiagnosticBlocked", "PlanRejected", "Blocked", "Stop", "ValueError",
    "TypeError", "KeyError", "AttributeError", "ModuleNotFoundError", "ImportError",
    "SyntaxError", "FileNotFoundError", "PermissionError", "TimeoutError",
    "BlockingIOError", "OSError", "AssertionError", "RecursionError", "MemoryError",
})


class DiagnosticBlocked(Exception):
    pass


def need(ok, code):
    if not ok:
        raise DiagnosticBlocked(code)


def safe_error(exc):
    """Never return an exception message unless it is a reviewed fixed token."""
    name = type(exc).__name__
    name = name if name in EXCEPTION_CLASSES else "Exception"
    code = str(exc)
    if code not in ERROR_CODES:
        code = {
            "FileNotFoundError": "file_not_found",
            "PermissionError": "permission_denied",
            "ModuleNotFoundError": "module_not_found",
            "ImportError": "import_rejected",
            "SyntaxError": "syntax_rejected",
            "BlockingIOError": "lock_busy",
            "TimeoutError": "operation_timed_out",
        }.get(name, "unclassified_exception")
    return code, name


@contextlib.contextmanager
def read_only_guard():
    """An audit hook applies only during this one diagnostic invocation."""
    active = [True]
    old_bytecode = sys.dont_write_bytecode
    sys.dont_write_bytecode = True

    def audit(event, args):
        if not active[0]:
            return
        if event.startswith("socket."):
            raise DiagnosticBlocked("network_forbidden")
        if event in {"subprocess.Popen", "os.system", "os.exec", "os.fork",
                     "os.forkpty", "os.posix_spawn", "pty.spawn"}:
            raise DiagnosticBlocked("process_forbidden")
        if event == "open":
            mode, flags = args[1], args[2]
            if ((isinstance(mode, str) and any(c in mode for c in "wax+"))
                    or (isinstance(flags, int) and flags & (
                        os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND))):
                raise DiagnosticBlocked("read_only_violation")
        if event in {"os.remove", "os.rename", "os.rmdir", "os.mkdir", "os.chmod",
                     "os.chown", "os.truncate", "os.link", "os.symlink", "os.utime",
                     "os.setxattr", "os.removexattr"}:
            raise DiagnosticBlocked("read_only_violation")

    sys.addaudithook(audit)
    try:
        yield
    finally:
        active[0] = False
        sys.dont_write_bytecode = old_bytecode


class Quiet:
    def write(self, value):
        return len(value)

    def flush(self):
        pass


def safe_dir(path):
    for part in (path, *path.parents):
        info = part.lstat()
        need(stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode)
             and info.st_uid == OWNER_UID and not info.st_mode & 0o022,
             "unsafe_directory")


def identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_nlink,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def read_protected(path, pin=None, limit=2 * 1024**2):
    safe_dir(path.parent)
    before = path.lstat()
    need(stat.S_ISREG(before.st_mode) and before.st_uid == OWNER_UID
         and before.st_nlink == 1 and not before.st_mode & 0o022
         and 0 <= before.st_size <= limit, "unsafe_file")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        opened = os.fstat(stream.fileno())
        raw = stream.read(limit + 1)
        after = os.fstat(stream.fileno())
    need(identity(before) == identity(opened) == identity(after) == identity(path.lstat())
         and len(raw) == before.st_size, "file_changed")
    need(pin is None or hashlib.sha256(raw).hexdigest() == pin, "file_pin_changed")
    return raw


def module_from_bytes(raw, path, name):
    module = types.ModuleType(name)
    module.__file__ = str(path)
    exec(compile(raw, str(path), "exec"), module.__dict__)
    return module


def host_identity():
    need(os.geteuid() == OWNER_UID
         and hashlib.sha256(read_protected(Path("/etc/machine-id"), limit=128).strip()).hexdigest()
             == HOST_SHA256, "wrong_host")


def authenticate(program_members):
    host_identity()
    need(type(program_members) is dict and len(program_members) == 20
         and program_members.get("activate267_host.py") == CONTROLLER_SHA256
         and all(type(name) is str and re.fullmatch(r"[A-Za-z0-9_./-]{1,180}", name)
                 and all(p not in ("", ".", "..") for p in name.split("/"))
                 and type(pin) is str and re.fullmatch(r"[0-9a-f]{64}", pin)
                 for name, pin in program_members.items()), "invalid_program_members")
    safe_dir(PROGRAM)
    actual = set()
    count = 0
    for path in PROGRAM.rglob("*"):
        count += 1
        need(count <= 40 and not path.is_symlink(), "program_inventory_changed")
        if path.is_dir():
            safe_dir(path)
        else:
            need(path.is_file(), "program_inventory_changed")
            actual.add(path.relative_to(PROGRAM).as_posix())
    need(actual == set(program_members), "program_inventory_changed")
    raw = None
    for name, pin in program_members.items():
        member = read_protected(PROGRAM / name, pin)
        if name == "activate267_host.py":
            raw = member
    controller = module_from_bytes(raw, PROGRAM / "activate267_host.py", "diagnostic267_controller")
    need(program_members == dict(controller.MODULE_PINS,
                                 **{"activate267_host.py": CONTROLLER_SHA256})
         and controller.PROGRAM == PROGRAM and controller.HOST == HOST_SHA256,
         "invalid_program_members")
    return controller


def journal_absent(controller):
    controller.safe_dir(controller.JOURNAL.parent)
    try:
        controller.JOURNAL.lstat()
    except FileNotFoundError:
        return
    raise DiagnosticBlocked("switch_journal_present")


def existing_shared_lock(path):
    # /run/lock can be root-owned and sticky/world-writable. Authenticate each
    # non-symlink parent and the exact existing root-owned 0600 inode instead
    # of creating or changing that directory or lock.
    for part in (path.parent, *path.parent.parents):
        info = part.lstat()
        need(stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode)
             and info.st_uid == OWNER_UID, "existing_lock_invalid")
    before = path.lstat()
    need(stat.S_ISREG(before.st_mode) and before.st_uid == OWNER_UID
         and before.st_nlink == 1 and stat.S_IMODE(before.st_mode) == 0o600,
         "existing_lock_invalid")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        need(identity(before) == identity(os.fstat(fd)), "existing_lock_invalid")
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        need(identity(before) == identity(os.fstat(fd)) == identity(path.lstat()),
             "existing_lock_invalid")
        return fd
    except BaseException:
        os.close(fd)
        raise


def accepted_runtime(controller, receipt):
    prefixes = ("ai", "intelligence_lab")
    need(not any(name == p or name.startswith(p + ".")
                 for name in sys.modules for p in prefixes), "runtime_import_already_loaded")
    sys.path.insert(0, str(controller.RELEASE))
    runtime = importlib.import_module("ai.agentbot_runtime")
    for name, module in tuple(sys.modules.items()):
        if any(name == p or name.startswith(p + ".") for p in prefixes):
            path = Path(getattr(module, "__file__", ""))
            try:
                relative = path.relative_to(controller.RELEASE).as_posix()
            except ValueError:
                raise DiagnosticBlocked("runtime_import_outside_accepted_worker") from None
            need(relative in receipt["runtime_files"], "runtime_import_outside_accepted_worker")
            controller.read(path, receipt["runtime_files"][relative])
    return runtime


def inspect_credentials(controller, updater):
    # Metadata only: no file is opened here and neither size nor fingerprint
    # nor inode is returned. Accepted validation performs its own stable reads.
    need(updater.PRIVATE == PRIVATE, "credential_inventory_changed")
    controller.safe_dir(updater.PRIVATE)
    rows = []
    for name in NAMES:
        row = dict(name=name, present=False, regular=False, root_owner=False,
                   mode_ok=False, single_link=False, no_symlink=False)
        path = updater.PRIVATE / name
        try:
            info = path.lstat()
        except FileNotFoundError:
            rows.append(row)
            continue
        row.update(present=True, regular=stat.S_ISREG(info.st_mode),
                   root_owner=info.st_uid == OWNER_UID,
                   mode_ok=stat.S_IMODE(info.st_mode) == 0o600,
                   single_link=info.st_nlink == 1,
                   no_symlink=not stat.S_ISLNK(info.st_mode))
        rows.append(row)
    return rows


def base_result():
    return dict(schema=SCHEMA, source_sha=SOURCE_SHA, ok=False, read_only=True,
                activation_performed=False, provider_called=False,
                record_untouched=True, checks=[], credential_metadata=[])


def diagnose(program_members):
    result = base_result()
    fds = []

    def check(stage, operation):
        try:
            value = operation()
        except Exception as exc:
            code, name = safe_error(exc)
            result["checks"].append(dict(stage=stage, ok=False, error_code=code, exception_class=name))
            return False, None
        result["checks"].append(dict(stage=stage, ok=True, error_code=None, exception_class=None))
        return True, value

    try:
        with read_only_guard(), contextlib.redirect_stdout(Quiet()), contextlib.redirect_stderr(Quiet()):
            ok, controller = check("program_authentication", lambda: authenticate(program_members))
            if not ok:
                return result
            for stage, operation in (("host_guard", controller.host_guard),
                                     ("journal_absent", lambda: journal_absent(controller))):
                if not check(stage, operation)[0]:
                    return result

            def locks():
                for path in (controller.LOCK, META_LOCK):
                    fds.append(existing_shared_lock(path))
                journal_absent(controller)

            if not check("existing_shared_locks", locks)[0]:
                return result

            def worker():
                receipt = controller.parse(controller.read(
                    controller.RELEASE / "release-receipt.json", controller.RECEIPT_PIN))
                controller.verify_worker(receipt)
                return receipt

            ok, receipt = check("accepted_worker", worker)
            if not ok:
                return result
            runtime_ok, runtime = check("accepted_runtime_import", lambda: accepted_runtime(controller, receipt))
            planner_ok, planner = (check("planner_import", lambda: controller.program_module("runtime267_plan.py"))
                                   if runtime_ok else (False, None))
            cfg = None
            if planner_ok:
                def prior_config():
                    raw = controller.read(controller.RUNTIME, controller.OLD_CONFIG_PIN, 65536)
                    planner.runtime(raw)
                    return raw

                def bank_input():
                    raw = controller.read(controller.BANK, controller.BANK_PIN, 65536)
                    bank = planner.read_json(raw)
                    planner.need(set(bank) == {"approved_sha256", "bank"}
                                 and bank["approved_sha256"] == planner.BANK_SHA256
                                 and hashlib.sha256(planner.canonical(bank["bank"])).hexdigest()
                                     == planner.BANK_SHA256, "approved_bank_digest_mismatch")
                    planner.CoachingBank(bank)
                    planner.need(len(bank["bank"]["entries"]) == 34, "approved_bank_count_mismatch")
                    return raw

                prior_ok, prior_raw = check("prior_config", prior_config)
                bank_ok, bank_raw = check("bank_input", bank_input)
                if prior_ok and bank_ok:
                    plan_ok, planned = check("plan", lambda: planner.plan(
                        prior_raw, bank_raw, cutover_epoch=int(time.time())))
                    if plan_ok:
                        _, cfg = check("candidate_config", lambda: runtime.Config.parse(planned[0]))

            updater_ok, updater = check("updater_import", lambda: controller.load(
                controller.BUNDLE / "agentbot_update.py", controller.UPDATER_PIN,
                "diagnostic267_accepted_updater"))
            if updater_ok:
                def metadata():
                    rows = inspect_credentials(controller, updater)
                    result["credential_metadata"] = rows
                    need(len(rows) == 10 and all(all(v is True for k, v in row.items() if k != "name")
                                                 for row in rows), "credential_metadata_rejected")

                metadata_ok, _ = check("credential_metadata", metadata)
                if metadata_ok and cfg is not None:
                    def credentials():
                        values = updater.v2_credential_sources(cfg, runtime.v2_purpose_credentials)
                        need(set(values) == set(NAMES), "credential_inventory_changed")

                    check("credential_validation", credentials)
            result["ok"] = (len(result["checks"]) == len(STAGES)
                            and all(row["ok"] for row in result["checks"]))
            return result
    finally:
        for fd in reversed(fds):
            os.close(fd)


def main(program_members):
    try:
        result = diagnose(program_members)
    except BaseException as exc:
        result = base_result()
        code, name = safe_error(exc)
        result["checks"] = [dict(stage="diagnostic_guard", ok=False,
                                 error_code=code, exception_class=name)]
    raw = json.dumps(result, sort_keys=True, ensure_ascii=True, allow_nan=False)
    if len(raw.encode("ascii")) > MAX_OUTPUT:
        result = base_result()
        result["checks"] = [dict(stage="diagnostic_guard", ok=False,
                                 error_code="output_limit", exception_class="DiagnosticBlocked")]
        raw = json.dumps(result, sort_keys=True, ensure_ascii=True)
    print(raw)
    return 0 if result["ok"] else 1
