"""Read-only admission of the exact #267 frontier after purpose provisioning.

All inputs are supplied by the separately authenticated owner wrapper. Frozen
sources are authenticated before execution. This module never invokes an
activation stage, provisions keys, writes a journal, or makes network requests.
The successful admission returns an opaque private snapshot to the enclosing
host process. Its private export belongs only in an independently reviewed,
protected continuation journal; neither that state nor credential values are
part of the public report.
"""
import base64
import contextlib
import copy
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import types


SCHEMA = "amasi267_postpurpose_admission_v1"
PRIVATE_SCHEMA = "amasi267_postpurpose_private_snapshot_v1"
SOURCE = "e478f1454ec6c8b28a5c9eb51e39ac53baf847dc"
FRONTIER_PIN = "8315f3974a19eae394269994b58354892ed774510d80278a9e3d08349fad4291"
FRONTIER_BYTES = 24658
PROVISION_PIN = "038307e1b07aeb0ddf37c2314c62bacca11524a15c7d93545eb21211597666f3"
PROVISION_BYTES = 25860
DIAGNOSTIC_PIN = "924cf9c9f1fdd46ecc3491c0dd8dc57df8c42faf9ae3a1cd6d8d7c582bb86aae"
DIAGNOSTIC_BYTES = 18756
REQUEST_PIN = "ffb0377ef8420227a13f95ab0838313bb595b9e3dcb4ec65a768dbd145bec665"
TRANSFER_PIN = "17a0a78fc7feb2a19e5ece25640535506ea713a6b886f73e2d1a8ed4c507f640"
TRANSFER_BYTES = 1032
STAGE = Path("/root/amasi-ovh-setup/stage-267-e478f145")
PRIVATE = Path("/srv/mezan-data/agentbot-private")
JOURNAL_NAME = "purpose-provision-v1"
JOURNAL_NAMES = ("lock", "intent.json", "sealed-payload.json", "sealed-transfer.json")
PRIOR_SCOPES = ("stage", "commercial", "offer-economics")
NEW_SCOPES = ("product-commercial", "sales-handoff")
SCOPES = PRIOR_SCOPES + NEW_SCOPES
SUFFIXES = (".key", ".key-id")
PRIOR_NAMES = tuple("mezan." + scope + suffix for scope in PRIOR_SCOPES for suffix in SUFFIXES)
NEW_NAMES = tuple("mezan." + scope + suffix for scope in NEW_SCOPES for suffix in SUFFIXES)
ALL_NAMES = PRIOR_NAMES + NEW_NAMES
MAX_REPORT = 32768
STAGES = (
    "frozen_dependencies", "original_owner_failure", "transfer_packet",
    "program_authentication", "existing_shared_locks", "expected_frontier_before",
    "completed_purpose_journal", "prior_runtime_before", "cached_artifacts",
    "accepted_worker_101", "accepted_prepare_diagnostic", "expected_frontier_after",
    "prior_runtime_after", "private_snapshot_unchanged", "stable_observation",
)
ERRORS = frozenset({
    "frozen_dependency_changed", "request_changed", "transfer_changed",
    "invalid_json", "duplicate_json_key", "invalid_json_constant",
    "purpose_journal_inventory_changed", "purpose_journal_invalid",
    "purpose_journal_binding_changed", "purpose_journal_partial",
    "prior_credential_changed", "purpose_credential_invalid", "purpose_collision",
    "private_snapshot_invalid", "private_snapshot_changed", "private_scope_invalid",
    "accepted_diagnostic_rejected", "postpurpose_path_changed", "lock_busy",
    "file_not_found", "permission_denied", "postpurpose_guard_rejected",
})


class PostPurposeRejected(Exception):
    pass


def need(value, code):
    if not value:
        raise PostPurposeRejected(code)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False).encode("ascii")


def parse(raw):
    def unique(rows):
        result = {}
        for key, value in rows:
            need(key not in result, "duplicate_json_key")
            result[key] = value
        return result
    def constant(_value):
        raise PostPurposeRejected("invalid_json_constant")
    try:
        value = json.loads(raw, object_pairs_hook=unique, parse_constant=constant)
    except (ValueError, UnicodeError, TypeError):
        raise PostPurposeRejected("invalid_json") from None
    need(type(value) is dict, "invalid_json")
    return value


def _source(raw, size, pin, name):
    need(type(raw) is bytes and len(raw) == size and sha(raw) == pin,
         "frozen_dependency_changed")
    module = types.ModuleType("postpurpose_verified_" + name)
    module.__file__ = "<" + name + ".py>"
    exec(compile(raw, module.__file__, "exec"), module.__dict__)
    return module


def load_provision(raw):
    module = _source(raw, PROVISION_BYTES, PROVISION_PIN, "provision267_purpose_host")
    need(module.STAGE == STAGE and module.PRIVATE == PRIVATE
         and module.JOURNAL == STAGE / JOURNAL_NAME and module.SOURCE_SHA == SOURCE
         and module.REQUEST_SHA256 == REQUEST_PIN and module.ALL_NAMES == ALL_NAMES,
         "postpurpose_path_changed")
    return module


def load_dependencies(frontier_raw, diagnostic_raw, provision_raw):
    # Authenticate every source before executing any supplied dependency.
    for raw, size, pin in ((frontier_raw, FRONTIER_BYTES, FRONTIER_PIN),
                          (diagnostic_raw, DIAGNOSTIC_BYTES, DIAGNOSTIC_PIN),
                          (provision_raw, PROVISION_BYTES, PROVISION_PIN)):
        need(type(raw) is bytes and len(raw) == size and sha(raw) == pin,
             "frozen_dependency_changed")
    frontier = _source(frontier_raw, FRONTIER_BYTES, FRONTIER_PIN, "resume267_frontier_host")
    return frontier, frontier.load_diagnostic(diagnostic_raw), load_provision(provision_raw)


def validate_owner_failure(raw, frontier_source):
    """Pure owner-side reuse of the frozen strict original-record validator."""
    frontier = _source(frontier_source, FRONTIER_BYTES, FRONTIER_PIN, "resume267_frontier_host")
    return frontier.validate_owner_failure(raw)


def validate_transfer(raw, request, provision):
    need(type(request) is dict and sha(canonical(request)) == REQUEST_PIN,
         "request_changed")
    # Admission validates an already completed provision, not a fresh issue.
    # Its original issue time is checked against the request in journal parsing.
    provision.validate_request(request, request.get("created_at_unix"))
    need(type(raw) is bytes and len(raw) == TRANSFER_BYTES and sha(raw) == TRANSFER_PIN,
         "transfer_changed")
    value = parse(raw)
    fields = {"schema", "source_sha", "request_sha256", "recipient_sha256",
              "nonce_hex", "ciphertext_base64"}
    need(set(value) == fields
         and value["schema"] == "amasi267_purpose_encrypted_transfer_v1"
         and value["source_sha"] == SOURCE and value["request_sha256"] == REQUEST_PIN
         and value["recipient_sha256"] == request["recipient_sha256"]
         and value["nonce_hex"] == request["nonce_hex"]
         and raw == canonical(value) + b"\n", "transfer_changed")
    text = value["ciphertext_base64"]
    need(type(text) is str and len(text) == 684, "transfer_changed")
    try:
        encrypted = base64.b64decode(text, validate=True)
    except (ValueError, TypeError):
        raise PostPurposeRejected("transfer_changed") from None
    need(len(encrypted) == 512 and base64.b64encode(encrypted).decode("ascii") == text,
         "transfer_changed")
    return value


def absent_frontier(controller, frontier):
    # Exact successor of the old five-entry gate: only the completed purpose
    # journal is added. No arbitrary extras or bypass of later-path absence.
    for path in (controller.JOURNAL, controller.PROFILE, controller.TOOLS,
                 controller.META_TOOLS, *(frontier.UNIT_DIR / n for n in frontier.META_UNITS)):
        controller.safe_dir(path.parent)
        try:
            path.lstat()
        except FileNotFoundError:
            continue
        raise frontier.FrontierRejected("frontier_path_present")
    controller.safe_dir(controller.STAGE)
    expected = {frontier.PACKAGE_NAME, "csa-release-manifest.json",
                "csa-accepted-" + SOURCE + ".zip", "program", "accepted", JOURNAL_NAME}
    need({p.name for p in controller.STAGE.iterdir()} == expected,
         "purpose_journal_inventory_changed")


def _file_state(snapshot):
    identity, digest = snapshot
    return {"identity": list(identity), "sha256": digest}


def _read_material(provision):
    """Stable protected reads; no write-capable open and no new lock file."""
    fds = []
    try:
        journal_fd = provision.open_directory(provision.JOURNAL, private=True)
        fds.append(journal_fd)
        need(set(os.listdir(journal_fd)) == set(JOURNAL_NAMES), "purpose_journal_inventory_changed")
        lock_raw, lock_snapshot = provision.read_at(journal_fd, "lock", limit=0)
        need(lock_raw == b"", "purpose_journal_invalid")
        lock_fd = os.open("lock", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=journal_fd)
        fds.append(lock_fd)
        need(provision.identity(os.fstat(lock_fd)) == lock_snapshot[0], "purpose_journal_invalid")
        fcntl.flock(lock_fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        need(provision.identity(os.fstat(lock_fd)) == lock_snapshot[0]
             == provision.identity(os.stat("lock", dir_fd=journal_fd, follow_symlinks=False)),
             "purpose_journal_invalid")
        raw_journal = {"lock": lock_raw}
        journal_state = {"lock": _file_state(lock_snapshot)}
        for name in JOURNAL_NAMES[1:]:
            raw_journal[name], snapshot = provision.read_at(journal_fd, name, limit=32768)
            journal_state[name] = _file_state(snapshot)
        private_fd = provision.open_directory(provision.PRIVATE, private=True)
        fds.append(private_fd)
        contents, credentials = {}, {}
        for name in ALL_NAMES:
            contents[name], snapshot = provision.read_at(private_fd, name)
            credentials[name] = _file_state(snapshot)
        pairs = {}
        for scope in SCOPES:
            key = contents["mezan." + scope + ".key"]
            key_id_raw = contents["mezan." + scope + ".key-id"]
            try:
                key_id = key_id_raw.decode("ascii").strip().encode("ascii")
            except UnicodeError:
                raise PostPurposeRejected("purpose_credential_invalid") from None
            need(32 <= len(key) <= 128 and re.fullmatch(rb"[A-Za-z0-9_-]{1,64}", key_id),
                 "purpose_credential_invalid")
            if scope in NEW_SCOPES:
                prefix = b"wa-pc-" if scope == "product-commercial" else b"wa-sh-"
                need(len(key) == 32 and key_id_raw == key_id
                     and re.fullmatch(prefix + rb"[0-9a-f]{18}", key_id),
                     "purpose_credential_invalid")
            pairs[scope] = (key, key_id)
        need(len({p[0] for p in pairs.values()}) == 5
             and len({p[1] for p in pairs.values()}) == 5, "purpose_collision")
        provision.directory_current(provision.PRIVATE, private_fd)
        provision.directory_current(provision.JOURNAL, journal_fd)
        need(set(os.listdir(journal_fd)) == set(JOURNAL_NAMES), "purpose_journal_inventory_changed")
        state = {"schema": PRIVATE_SCHEMA, "source_sha": SOURCE,
                 "request_sha256": REQUEST_PIN, "transfer_sha256": TRANSFER_PIN,
                 "credential_directory": list(provision.directory_identity(os.fstat(private_fd))),
                 "journal_directory": list(provision.directory_identity(os.fstat(journal_fd))),
                 "credentials": credentials, "journal": journal_state}
        return state, pairs, raw_journal
    finally:
        for fd in reversed(fds):
            os.close(fd)


def _validate_private_state(value):
    need(type(value) is dict and set(value) == {
        "schema", "source_sha", "request_sha256", "transfer_sha256",
        "credential_directory", "journal_directory", "credentials", "journal"}
        and value["schema"] == PRIVATE_SCHEMA and value["source_sha"] == SOURCE
        and value["request_sha256"] == REQUEST_PIN and value["transfer_sha256"] == TRANSFER_PIN,
        "private_snapshot_invalid")
    for name in ("credential_directory", "journal_directory"):
        row = value[name]
        need(type(row) is list and len(row) == 5
             and all(type(v) is int and v >= 0 for v in row)
             and stat.S_ISDIR(row[2]) and stat.S_IMODE(row[2]) == 0o700 and row[3] == 0,
             "private_snapshot_invalid")
    for name, names in (("credentials", ALL_NAMES), ("journal", JOURNAL_NAMES)):
        rows = value[name]
        need(type(rows) is dict and set(rows) == set(names), "private_snapshot_invalid")
        for row in rows.values():
            need(type(row) is dict and set(row) == {"identity", "sha256"}, "private_snapshot_invalid")
            identity = row["identity"]
            need(type(identity) is list and len(identity) == 9
                 and all(type(v) is int and v >= 0 for v in identity)
                 and stat.S_ISREG(identity[2]) and stat.S_IMODE(identity[2]) == 0o600
                 and identity[3] == 0 and identity[5] == 1
                 and type(row["sha256"]) is str and re.fullmatch(r"[0-9a-f]{64}", row["sha256"]),
                 "private_snapshot_invalid")


class CredentialSnapshot:
    """Opaque memory-only state. private_export() must never enter public output."""
    __slots__ = ("_provision", "_state", "_pairs")

    def __init__(self, provision, state, pairs):
        _validate_private_state(state)
        self._provision = provision
        self._state = copy.deepcopy(state)
        self._pairs = dict(pairs)

    def __repr__(self):
        return "<CredentialSnapshot private state redacted>"

    def assert_unchanged(self):
        state, pairs, _ = _read_material(self._provision)
        need(state == self._state and pairs == self._pairs, "private_snapshot_changed")

    def private_pair(self, scope):
        need(type(scope) is str and scope in NEW_SCOPES, "private_scope_invalid")
        return self._pairs[scope]

    def private_export(self):
        self.assert_unchanged()
        return copy.deepcopy(self._state)


def rebind_snapshot(private_state, provision_source):
    """For an authenticated private journal only; never accept public state."""
    _validate_private_state(private_state)
    provision = load_provision(provision_source)
    observed, pairs, _ = _read_material(provision)
    need(observed == private_state, "private_snapshot_changed")
    return CredentialSnapshot(provision, observed, pairs)


def completed_purpose_snapshot(provision, request, transfer):
    state, pairs, raws = _read_material(provision)
    parsed = {name: parse(raws[name]) for name in JOURNAL_NAMES[1:]}
    need(all(raws[name] == canonical(value) + b"\n" for name, value in parsed.items()),
         "purpose_journal_invalid")
    binding = {"source_sha": SOURCE, "request_sha256": REQUEST_PIN,
               "recipient_sha256": request["recipient_sha256"], "nonce_hex": request["nonce_hex"]}
    intent = parsed["intent.json"]
    need(set(intent) == {"schema", *binding, "issued_at_unix", "new_names", "prior_file_sha256"}
         and intent["schema"] == "amasi267_purpose_provisioning_v1"
         and all(intent[k] == v for k, v in binding.items())
         and type(intent["issued_at_unix"]) is int and intent["new_names"] == list(NEW_NAMES),
         "purpose_journal_binding_changed")
    provision.validate_request(request, intent["issued_at_unix"])
    old_hashes = intent["prior_file_sha256"]
    need(type(old_hashes) is dict and set(old_hashes) == set(PRIOR_NAMES)
         and all(type(old_hashes[n]) is str and old_hashes[n] == state["credentials"][n]["sha256"]
                 for n in PRIOR_NAMES), "prior_credential_changed")
    wanted_payload = {"schema": "amasi267_purpose_sealed_payload_v1", **binding,
                      "ciphertext_base64": transfer["ciphertext_base64"], "installation_completed": False}
    wanted_result = {"schema": "amasi267_purpose_provisioning_v1", **binding,
                     "ok": True, "activation_performed": False, "provider_called": False,
                     "record_untouched": True, "old_credentials_preserved": True,
                     "new_file_count": 4, "scope_names": list(NEW_SCOPES),
                     "provisioning_may_have_started": True, "retry_permitted": False,
                     "reason_code": "PROVISIONED_TRANSFER_READY",
                     "ciphertext_base64": transfer["ciphertext_base64"]}
    for name, wanted in (("sealed-payload.json", wanted_payload), ("sealed-transfer.json", wanted_result)):
        observed = parsed[name]
        need(set(observed) == set(wanted)
             and all(type(observed[k]) is type(v) and observed[k] == v for k, v in wanted.items()),
             "purpose_journal_partial")
    return CredentialSnapshot(provision, state, pairs)


def require_diagnostic(value, diagnostic):
    fields = {"schema", "source_sha", "ok", "read_only", "activation_performed",
              "provider_called", "record_untouched", "checks", "credential_metadata"}
    need(type(value) is dict and set(value) == fields
         and value["schema"] == "amasi267_prepare_diagnostic_v1" and value["source_sha"] == SOURCE
         and all(value[k] is True for k in ("ok", "read_only", "record_untouched"))
         and value["activation_performed"] is False and value["provider_called"] is False,
         "accepted_diagnostic_rejected")
    expected = [{"stage": stage, "ok": True, "error_code": None, "exception_class": None}
                for stage in diagnostic.STAGES]
    need(canonical(value["checks"]) == canonical(expected), "accepted_diagnostic_rejected")
    rows = value["credential_metadata"]
    fields = {"present", "regular", "root_owner", "mode_ok", "single_link", "no_symlink"}
    need(type(rows) is list and len(rows) == 10, "accepted_diagnostic_rejected")
    for name, row in zip(ALL_NAMES, rows):
        need(type(row) is dict and set(row) == {"name", *fields} and row["name"] == name
             and all(row[k] is True for k in fields), "accepted_diagnostic_rejected")


def base_result():
    return {"schema": SCHEMA, "source_sha": SOURCE, "ok": False, "read_only": True,
            "activation_performed": False, "provider_called": False, "transfer_performed": False,
            "live_pair_verified": False, "original_record_untouched": True,
            "windows_record_checked": False, "credential_readiness_checked": False,
            "checks": [], "summary": None}


def _admit(program_members, diagnostic_source, frontier_source, provision_source,
           request_dict, owner_failure_raw, transfer_raw):
    """Return (bounded public report, opaque snapshot or None); release all locks."""
    result = base_result()
    frontier = diagnostic = provision = snapshot = None
    runner = None
    fds = []
    def check(stage, operation):
        try:
            value = operation()
        except Exception as exc:
            code = str(exc)
            if code not in ERRORS and (frontier is None or code not in frontier.ERRORS):
                code = diagnostic.safe_error(exc)[0] if diagnostic is not None else "postpurpose_guard_rejected"
            result["checks"].append({"stage": stage, "ok": False, "error_code": code})
            return False, None
        result["checks"].append({"stage": stage, "ok": True, "error_code": None})
        return True, value
    try:
        ok, modules = check("frozen_dependencies", lambda: load_dependencies(
            frontier_source, diagnostic_source, provision_source))
        if not ok:
            return result, None
        frontier, diagnostic, provision = modules
        ok, owner = check("original_owner_failure", lambda: frontier.validate_owner_failure(owner_failure_raw))
        if not ok:
            return result, None
        result["windows_record_checked"] = True
        ok, transfer = check("transfer_packet", lambda: validate_transfer(transfer_raw, request_dict, provision))
        if not ok:
            return result, None
        runner = frontier.ReadOnlyCommands()
        with runner.guard(), contextlib.redirect_stdout(diagnostic.Quiet()), contextlib.redirect_stderr(diagnostic.Quiet()):
            def authenticate():
                controller = diagnostic.authenticate(program_members)
                controller.host_guard()
                need(controller.STAGE == provision.STAGE and diagnostic.PRIVATE == provision.PRIVATE,
                     "postpurpose_path_changed")
                frontier.bind_readonly(controller, runner)
                return controller
            ok, controller = check("program_authentication", authenticate)
            if not ok:
                return result, None
            def locks():
                for path in (controller.LOCK, diagnostic.META_LOCK):
                    fds.append(diagnostic.existing_shared_lock(path))
            if not check("existing_shared_locks", locks)[0]:
                return result, None
            if not check("expected_frontier_before", lambda: absent_frontier(controller, frontier))[0]:
                return result, None
            ok, snapshot = check("completed_purpose_journal", lambda: completed_purpose_snapshot(
                provision, request_dict, transfer))
            if not ok:
                return result, None
            ok, before = check("prior_runtime_before", lambda: frontier.prior_snapshot(controller))
            if not ok:
                return result, None
            artifact_ok, bundle = check("cached_artifacts", lambda: frontier.cached_artifacts(controller))
            worker_ok = False
            if artifact_ok:
                worker_ok, _ = check("accepted_worker_101", lambda: frontier.accepted_worker(controller, bundle, before[0]))
            if worker_ok:
                ready, _ = check("accepted_prepare_diagnostic", lambda: require_diagnostic(
                    diagnostic.diagnose(program_members), diagnostic))
                result["credential_readiness_checked"] = ready
            check("expected_frontier_after", lambda: absent_frontier(controller, frontier))
            after_ok, after = check("prior_runtime_after", lambda: frontier.prior_snapshot(controller))
            check("private_snapshot_unchanged", snapshot.assert_unchanged)
            if after_ok:
                def stable():
                    frontier.need(before[1] == after[1], "prior_observation_changed")
                    controller.host_guard()
                    if worker_ok:
                        frontier.accepted_worker(controller, bundle, after[0])
                check("stable_observation", stable)
            result["ok"] = (len(result["checks"]) == len(STAGES)
                            and [r["stage"] for r in result["checks"]] == list(STAGES)
                            and all(r["ok"] for r in result["checks"]))
            if result["ok"]:
                result["summary"] = {"program_files_verified": 20, "worker_files_verified": 101,
                    "prior_worker_files_verified": 90, "prior_source_sha": controller.OLD_SOURCE,
                    "prior_runtime_sha256": controller.OLD_CONFIG_PIN,
                    "original_owner_record_sha256": owner["sha256"], "transfer_sha256": TRANSFER_PIN,
                    "stage_entries_verified": 6, "purpose_journal_files_verified": 4,
                    "purpose_files_verified": 10, "prior_credentials_preserved": True,
                    "completed_purpose_journal_verified": True, "accepted_diagnostic_checks": 14,
                    "prior_services_stable": True, "prior_loaded_runtime_verified": True,
                    "later_paths_absent": True, "cached_assets_verified": True,
                    "activation_stages_called": False, "local_read_commands": runner.count}
            return result, snapshot if result["ok"] else None
    except BaseException as exc:
        code = "frontier_time_limit" if frontier is not None and isinstance(exc, frontier.FrontierDeadline) else "postpurpose_guard_rejected"
        result["ok"] = False
        result["summary"] = None
        result["checks"].append({"stage": "admission_guard", "ok": False, "error_code": code})
        return result, None
    finally:
        close_failed = False
        for fd in reversed(fds):
            try:
                os.close(fd)
            except BaseException:
                close_failed = True
        if close_failed:
            raise PostPurposeRejected("postpurpose_guard_rejected")


def admit(program_members, diagnostic_source, frontier_source, provision_source,
          request_dict, owner_failure_raw, transfer_raw):
    """Never return a private handle or raw exception after cleanup uncertainty."""
    try:
        return _admit(program_members, diagnostic_source, frontier_source, provision_source,
                      request_dict, owner_failure_raw, transfer_raw)
    except BaseException:
        result = base_result()
        result["checks"] = [{"stage": "admission_guard", "ok": False,
                             "error_code": "postpurpose_guard_rejected"}]
        return result, None


def main(*args):
    result, _snapshot = admit(*args)
    raw = canonical(result)
    if len(raw) > MAX_REPORT:
        result = base_result()
        result["checks"] = [{"stage": "admission_guard", "ok": False, "error_code": "postpurpose_guard_rejected"}]
        raw = canonical(result)
    print(raw.decode("ascii"))
    return 0 if result["ok"] else 1
