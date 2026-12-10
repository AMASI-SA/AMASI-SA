"""Bounded #267 Live pairing and private cross-SSH credential continuity.

Only the authenticated continuation wrapper calls these functions. No CLI or
automatic retry is exposed. The journal contains private file fingerprints, not
credential values. Successful authentication writes nonce/rate bookkeeping in
Mezan; the fixed invalid business bodies cannot create business records.
"""
import contextlib
import datetime as dt
import fcntl
import hashlib
import hmac
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import signal
import ssl
import stat
import time


SCHEMA = "amasi267_live_pair_operation_v1"
PUBLICATION_SCHEMA = "amasi267_mezan_purpose_publication_v1"
JOURNAL_SCHEMA = "amasi267_pair_private_journal_v1"
SOURCE = "e478f1454ec6c8b28a5c9eb51e39ac53baf847dc"
MEZAN_SOURCE = "83006c0f0c42970a0a31e8d796f6ecf871267358"
MEZAN_DEPLOYMENT = "9fa90163cf70d0a660d5280d4b7959b90fa66eeb"
RELEASE_ID = "rg5-e27b43a52a808f51bff58ced0882736ce95ddb1bebe1f4bdd5173530cfda4fb9"
ORIGIN = "https://mezansalla.com"
HOST = "mezansalla.com"
JOURNAL = Path("/root/amasi-ovh-setup/continuation-267-e478f145-rubyopt-v1/pair")
OWNER_UID = 0
UNIT = "mezan-csa-agentbot.service"
RELEASE = Path("/srv/amasi/chatwoot/runtime/accepted-" + SOURCE)
TOOLS = Path("/usr/local/lib/amasi-chatwoot-v2-267-e478f145-rubyopt-v1")
RUNTIME = Path("/etc/mezan-csa-agentbot/runtime.json")
PATHS = {
    "product-commercial": "/api/internal/whatsapp/product-commercial/read",
    "sales-handoff": "/api/internal/whatsapp/sales-handoffs/record",
}
BODY = b"{}"
BODY_DIGEST = hashlib.sha256(BODY).hexdigest()
MAX_RESPONSE = 32768
MAX_JOURNAL = 65536
HTTP_TIMEOUT = 10
PAIR_SECONDS = 60
MAX_PAIR_AGE = 120
MAX_PUBLICATION_AGE = 6 * 3600
BASE_FILES = frozenset({"lock", "begin.json", "begin-complete.json"})
PAIR_FILES = BASE_FILES | {"pair-intent.json", "pair-result.json"}
ACTIVATION_FILES = PAIR_FILES | {"activation-intent.json", "activation-gate-complete.json"}
PUBLICATION_FIELDS = frozenset({
    "schema", "origin", "mezan_source_sha", "mezan_deployment_sha", "release_id",
    "prepared_at", "verified_at", "boot_started_at_observations", "official_verified",
    "official_checks", "guard_inactive", "platform_version", "platform_deployment_id",
    "owner_capability_verified", "owner_capability_observed_at",
})
REASONS = frozenset({
    "JOURNAL_STARTED", "LIVE_PAIRS_VERIFIED", "MOUNTED_PAIRS_VERIFIED",
    "ROOT_REQUIRED", "PUBLICATION_REJECTED", "BINDING_REJECTED", "JOURNAL_EXISTS",
    "JOURNAL_REJECTED", "JOURNAL_PHASE_REJECTED", "JOURNAL_CHANGED", "LOCK_BUSY",
    "SOURCE_CREDENTIALS_CHANGED", "PUBLICATION_EXPIRED", "PAIR_PROOF_EXPIRED",
    "PAIR_SHAPE_REJECTED", "REQUEST_REJECTED", "TRANSPORT_FAILED", "RESPONSE_REJECTED",
    "HEALTH_REJECTED", "EXISTING_TIMER_REJECTED", "PAIR_DEADLINE", "MOUNTED_REJECTED",
    "PRIVATE_WRITE_FAILED", "PAIR_OPERATION_FAILED_REVIEW_REQUIRED",
})


class PairRejected(Exception):
    pass


class PairDeadline(BaseException):
    pass


def need(value, code):
    if not value:
        raise PairRejected(code)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"),
                       ensure_ascii=True, allow_nan=False) + "\n").encode("ascii")


def parse(raw):
    def unique(rows):
        result = {}
        for key, value in rows:
            need(key not in result, "RESPONSE_REJECTED")
            result[key] = value
        return result
    def constant(_value):
        raise PairRejected("RESPONSE_REJECTED")
    try:
        return json.loads(raw, object_pairs_hook=unique, parse_constant=constant)
    except (ValueError, UnicodeError, TypeError):
        raise PairRejected("RESPONSE_REJECTED") from None


def utc_timestamp(value):
    need(type(value) is str and len(value) <= 40, "PUBLICATION_REJECTED")
    try:
        result = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        need(result.tzinfo is not None and result.utcoffset() == dt.timedelta(0),
             "PUBLICATION_REJECTED")
        return result.timestamp()
    except (ValueError, OverflowError):
        raise PairRejected("PUBLICATION_REJECTED") from None


def validate_publication(value, expected_sha256):
    """Admit only the exact reviewed CURRENT observation, never an old receipt."""
    bound = current_contract()
    need(type(expected_sha256) is str and re.fullmatch(r"[0-9a-f]{64}", expected_sha256),
         "PUBLICATION_REJECTED")
    need(type(value) is dict and set(value) == CURRENT_PUBLICATION_FIELDS
         and value["schema"] == CURRENT_PUBLICATION_SCHEMA and value["origin"] == ORIGIN
         and sha(canonical(value)) == expected_sha256
         and value["observer_sha256"] == bound["observer_sha256"]
         and value["observation_sha256"] == bound["observation_sha256"]
         and value["owner_capability_verified"] is True, "PUBLICATION_REJECTED")
    capability = value["owner_capability_response"]
    need(type(capability) is dict and set(capability) == {"sales_handoff_enabled"}
         and capability["sales_handoff_enabled"] is True, "PUBLICATION_REJECTED")
    observed = value["observation"]
    need(type(observed) is dict and set(observed) == CURRENT_OBSERVATION_FIELDS
         and sha(canonical(observed)) == bound["observation_sha256"], "PUBLICATION_REJECTED")
    expected = {
        "schema": "amasi267_mezan_current_observation_v1", "origin": ORIGIN,
        "source_sha": MEZAN_SOURCE, "source_base_sha": CURRENT_SOURCE_BASE,
        "deployment_sha": MEZAN_DEPLOYMENT, "release_id": RELEASE_ID,
        "branch": "hotfix/prod-snap-meta-final", "intent_sha256": CURRENT_INTENT_SHA256,
        "runtime_identity_sha256": CURRENT_RUNTIME_SHA256, "guard_source_sha256": CURRENT_GUARD_SHA256,
        "untracked_inventory_sha256": CURRENT_UNTRACKED_SHA256,
        "frontend_artifact_tree_sha256": CURRENT_FRONTEND_SHA256,
        "frontend_request_list_sha256": CURRENT_REQUESTS_SHA256,
        "checks": 3, "guard_inactive_before": True, "guard_inactive_after": True,
        "source_unchanged": True, "local_runtime_verified": True, "read_only": True,
        "configuration_changed": False, "publication_performed": False, "activation_performed": False,
        "historical_verifier_stdout_available": False, "historical_verification_completed_at": None,
        "historical_verifier_exit_code": None, "publisher_handoff_url": CURRENT_PUBLISHER_HANDOFF,
        "ok": True, "reason_code": "CURRENT_OBSERVATION_PASS",
    }
    need(all(type(observed[k]) is type(wanted) and observed[k] == wanted for k, wanted in expected.items()),
         "PUBLICATION_REJECTED")
    dependencies = observed["dependency_sha256"]
    need(type(dependencies) is dict and dependencies == CURRENT_DEPENDENCIES, "PUBLICATION_REJECTED")
    counts = observed["frontend_checked_requests_per_round"]
    need(type(counts) is list and len(counts) == 3
         and all(type(count) is int and count == 772 for count in counts), "PUBLICATION_REJECTED")
    started = utc_timestamp(observed["started_at"])
    completed = utc_timestamp(observed["completed_at"])
    owner = utc_timestamp(value["owner_capability_observed_at"])
    need(0 < started <= completed <= owner and completed - started <= MAX_PUBLICATION_AGE,
         "PUBLICATION_REJECTED")
    rounds = observed["rounds"]
    need(type(rounds) is list and len(rounds) == 3, "PUBLICATION_REJECTED")
    last, boots = started, []
    for index, row in enumerate(rounds, 1):
        need(type(row) is dict and set(row) == CURRENT_ROUND_FIELDS
             and type(row["index"]) is int and row["index"] == index
             and type(row["frontend_checked_requests"]) is int and row["frontend_checked_requests"] == 772
             and row["frontend_request_list_sha256"] == CURRENT_REQUESTS_SHA256
             and row["frontend_verified"] is True, "PUBLICATION_REJECTED")
        round_start = utc_timestamp(row["started_at"])
        round_end = utc_timestamp(row["completed_at"])
        boot = utc_timestamp(row["boot_started_at"])
        need(last <= round_start <= round_end <= completed and 0 < boot <= round_end + 300,
             "PUBLICATION_REJECTED")
        last = round_end
        boots.append(row["boot_started_at"])
    declared = observed["boot_started_at_observations"]
    need(type(declared) is list and declared == sorted(set(boots)), "PUBLICATION_REJECTED")
    now = time.time()
    need(0 <= now - completed <= MAX_PUBLICATION_AGE and 0 <= now - owner <= MAX_PUBLICATION_AGE,
         "PUBLICATION_EXPIRED")
    return completed


def validate_binding(original_record_sha256, attempt_id):
    need(type(original_record_sha256) is str
         and re.fullmatch(r"[0-9a-f]{64}", original_record_sha256)
         and type(attempt_id) is str and re.fullmatch(r"[0-9a-f]{32}", attempt_id),
         "BINDING_REJECTED")


def identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
            info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def directory_identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid)


def safe_directory(path, *, private=False):
    need(path.is_absolute(), "JOURNAL_REJECTED")
    for part in (path, *path.parents):
        info = part.lstat()
        need(stat.S_ISDIR(info.st_mode) and info.st_uid == OWNER_UID
             and not info.st_mode & 0o022, "JOURNAL_REJECTED")
    need(not private or stat.S_IMODE(path.lstat().st_mode) == 0o700, "JOURNAL_REJECTED")


def directory_current(path, fd):
    safe_directory(path, private=True)
    need(directory_identity(path.lstat()) == directory_identity(os.fstat(fd)),
         "JOURNAL_CHANGED")


def open_directory(path, *, private=False):
    safe_directory(path, private=private)
    fd = os.open(path.anchor, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in path.parts[1:]:
            before = os.stat(part, dir_fd=fd, follow_symlinks=False)
            need(stat.S_ISDIR(before.st_mode) and before.st_uid == OWNER_UID
                 and not before.st_mode & 0o022, "JOURNAL_REJECTED")
            following = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            try:
                need(directory_identity(before) == directory_identity(os.fstat(following))
                     == directory_identity(os.stat(part, dir_fd=fd, follow_symlinks=False)),
                     "JOURNAL_CHANGED")
            except BaseException:
                os.close(following)
                raise
            os.close(fd)
            fd = following
        return fd
    except BaseException:
        os.close(fd)
        raise


def read_file(fd, name, *, empty=False):
    before = os.stat(name, dir_fd=fd, follow_symlinks=False)
    need(stat.S_ISREG(before.st_mode) and before.st_uid == OWNER_UID
         and before.st_nlink == 1 and stat.S_IMODE(before.st_mode) == 0o600
         and (0 if empty else 1) <= before.st_size <= MAX_JOURNAL, "JOURNAL_REJECTED")
    opened = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    try:
        raw = os.read(opened, MAX_JOURNAL + 1)
        need(len(raw) == before.st_size and identity(before) == identity(os.fstat(opened))
             == identity(os.stat(name, dir_fd=fd, follow_symlinks=False)), "JOURNAL_CHANGED")
        return raw
    finally:
        os.close(opened)


def write_file(fd, name, value, *, raw=False):
    data = value if raw else canonical(value)
    need(type(data) is bytes and len(data) <= MAX_JOURNAL, "PRIVATE_WRITE_FAILED")
    opened = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=fd)
    try:
        info = os.fstat(opened)
        need(stat.S_ISREG(info.st_mode) and info.st_uid == OWNER_UID and info.st_nlink == 1
             and stat.S_IMODE(info.st_mode) == 0o600, "PRIVATE_WRITE_FAILED")
        remaining = memoryview(data)
        while remaining:
            count = os.write(opened, remaining)
            need(count > 0, "PRIVATE_WRITE_FAILED")
            remaining = remaining[count:]
        os.fsync(opened)
        need(os.fstat(opened).st_size == len(data), "PRIVATE_WRITE_FAILED")
    finally:
        os.close(opened)
    os.fsync(fd)
    need(read_file(fd, name, empty=not data) == data, "PRIVATE_WRITE_FAILED")


def base_report(operation, publication_sha256, original_record_sha256, attempt_id):
    def public_hex(value, length):
        return value if type(value) is str and re.fullmatch(r"[0-9a-f]{%d}" % length, value) else ""
    return {"schema": SCHEMA, "operation": operation, "source_sha": SOURCE,
        "attempt_id": public_hex(attempt_id, 32),
        "publication_sha256": public_hex(publication_sha256, 64),
        "original_record_sha256": public_hex(original_record_sha256, 64),
        "ok": False, "reason_code": "PAIR_OPERATION_FAILED_REVIEW_REQUIRED",
        "private_journal_bound": False, "journal_created": False,
        "mezan_network_called": False, "http_requests_attempted": 0, "checks_passed": 0,
        "purpose_pairing_verified": False, "purpose_credentials_unchanged": False,
        "loaded_credentials_verified": False, "business_writes_performed": False,
        "security_bookkeeping_may_have_occurred": False, "retry_permitted": False,
        "started_at_unix": int(time.time()), "completed_at_unix": 0}


def reject_report(report, error):
    reason = str(error) if type(error) is PairRejected and str(error) in REASONS else None
    if isinstance(error, BlockingIOError):
        reason = "LOCK_BUSY"
    if type(error) is PairDeadline:
        reason = "PAIR_DEADLINE"
    report.update(ok=False, reason_code=reason or "PAIR_OPERATION_FAILED_REVIEW_REQUIRED")


def source_unchanged(snapshot):
    try:
        snapshot.assert_unchanged()
    except BaseException:
        raise PairRejected("SOURCE_CREDENTIALS_CHANGED") from None


def begin(snapshot, publication, expected_pub_sha, original_record_sha, attempt_id):
    report = base_report("begin", expected_pub_sha, original_record_sha, attempt_id)
    parent_fd = journal_fd = None
    prior_umask = None
    try:
        need(os.name == "posix" and os.geteuid() == OWNER_UID, "ROOT_REQUIRED")
        validate_binding(original_record_sha, attempt_id)
        validate_publication(publication, expected_pub_sha)
        source_unchanged(snapshot)
        private_state = snapshot.private_export()
        need(type(private_state) is dict
             and private_state.get("schema") == "amasi267_postpurpose_private_snapshot_v1",
             "SOURCE_CREDENTIALS_CHANGED")
        parent_fd = open_directory(JOURNAL.parent)
        need(not os.path.lexists(JOURNAL), "JOURNAL_EXISTS")
        prior_umask = os.umask(0o077)
        os.mkdir(JOURNAL.name, mode=0o700, dir_fd=parent_fd)
        report["journal_created"] = True
        os.fsync(parent_fd)
        journal_fd = open_directory(JOURNAL, private=True)
        write_file(journal_fd, "lock", b"", raw=True)
        write_file(journal_fd, "begin.json", {
            "schema": JOURNAL_SCHEMA, "source_sha": SOURCE, "attempt_id": attempt_id,
            "original_record_sha256": original_record_sha, "publication_sha256": expected_pub_sha,
            "publication": publication, "private_snapshot": private_state,
            "created_at_unix": int(time.time()), "retry_permitted": False,
        })
        source_unchanged(snapshot)
        directory_current(JOURNAL, journal_fd)
        report.update(ok=True, reason_code="JOURNAL_STARTED", private_journal_bound=True,
                      purpose_credentials_unchanged=True, completed_at_unix=int(time.time()))
        write_file(journal_fd, "begin-complete.json", report)
    except BaseException as error:
        reject_report(report, error)
    finally:
        for fd in (journal_fd, parent_fd):
            if fd is not None:
                try:
                    os.close(fd)
                except BaseException as error:
                    reject_report(report, error)
        if prior_umask is not None:
            os.umask(prior_umask)
    report["completed_at_unix"] = int(time.time())
    return report


class Journal:
    def __init__(self, publication, expected_pub_sha, original_record_sha, attempt_id, expected_files):
        self.args = (publication, expected_pub_sha, original_record_sha, attempt_id)
        self.expected_files = expected_files
        self.fd = self.lock_fd = None
        self.data = None
        self.fingerprints = {}

    def __enter__(self):
        publication, expected, original, attempt = self.args
        need(os.name == "posix" and os.geteuid() == OWNER_UID, "ROOT_REQUIRED")
        validate_publication(publication, expected)
        validate_binding(original, attempt)
        try:
            self.fd = open_directory(JOURNAL, private=True)
            need(read_file(self.fd, "lock", empty=True) == b"", "JOURNAL_REJECTED")
            before = os.stat("lock", dir_fd=self.fd, follow_symlinks=False)
            self.lock_fd = os.open("lock", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.fd)
            fcntl.flock(self.lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            need(identity(before) == identity(os.fstat(self.lock_fd))
                 == identity(os.stat("lock", dir_fd=self.fd, follow_symlinks=False)), "JOURNAL_CHANGED")
            need(set(os.listdir(self.fd)) == self.expected_files, "JOURNAL_PHASE_REJECTED")
            self.fingerprints = {name: self.fingerprint(name) for name in self.expected_files}
            value = parse(read_file(self.fd, "begin.json"))
            fields = {"schema", "source_sha", "attempt_id", "original_record_sha256", "publication_sha256",
                      "publication", "private_snapshot", "created_at_unix", "retry_permitted"}
            need(type(value) is dict and set(value) == fields and value["schema"] == JOURNAL_SCHEMA
                 and value["source_sha"] == SOURCE and value["attempt_id"] == attempt
                 and value["original_record_sha256"] == original and value["publication_sha256"] == expected
                 and canonical(value["publication"]) == canonical(publication)
                 and value["retry_permitted"] is False and type(value["created_at_unix"]) is int
                 and 0 <= time.time() - value["created_at_unix"] <= MAX_PUBLICATION_AGE,
                 "JOURNAL_REJECTED")
            self.data = value
            completed = parse(read_file(self.fd, "begin-complete.json"))
            self.validate_receipt(completed, "begin", "JOURNAL_STARTED")
            need(completed["started_at_unix"] <= value["created_at_unix"]
                 <= completed["completed_at_unix"], "JOURNAL_PHASE_REJECTED")
            if "pair-intent.json" in self.expected_files:
                intent = parse(read_file(self.fd, "pair-intent.json"))
                self.validate_intent(intent, "pair", {
                    "maximum_requests": 5, "fixed_business_body": "empty-object"})
                pair = parse(read_file(self.fd, "pair-result.json"))
                self.validate_receipt(pair, "pair", "LIVE_PAIRS_VERIFIED")
                need(completed["completed_at_unix"] <= pair["started_at_unix"]
                     <= intent["created_at_unix"] <= pair["completed_at_unix"]
                     and pair["completed_at_unix"] - pair["started_at_unix"] <= PAIR_SECONDS + 2,
                     "JOURNAL_PHASE_REJECTED")
            if "activation-intent.json" in self.expected_files:
                activated = parse(read_file(self.fd, "activation-intent.json"))
                self.validate_intent(activated, "original-activate", {
                    "paired_at_unix": pair["completed_at_unix"], "original_controller_required": True})
                need(0 <= activated["created_at_unix"] - pair["completed_at_unix"] <= MAX_PAIR_AGE,
                     "JOURNAL_PHASE_REJECTED")
                gate = parse(read_file(self.fd, "activation-gate-complete.json"))
                need(type(gate) is dict and set(gate) == {"schema", "attempt_id", "completed_at_unix",
                        "source_credentials_unchanged", "controller_result_not_attested"}
                     and gate["schema"] == JOURNAL_SCHEMA and gate["attempt_id"] == attempt
                     and gate["source_credentials_unchanged"] is True
                     and gate["controller_result_not_attested"] is True
                     and type(gate["completed_at_unix"]) is int
                     and activated["created_at_unix"] <= gate["completed_at_unix"] <= time.time(),
                     "JOURNAL_PHASE_REJECTED")
            self.current()
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def validate_receipt(self, value, operation, reason):
        _, expected, original, attempt = self.args
        keys = set(base_report(operation, expected, original, attempt))
        need(type(value) is dict and set(value) == keys and value["schema"] == SCHEMA
             and value["source_sha"] == SOURCE and value["operation"] == operation
             and value["attempt_id"] == attempt and value["publication_sha256"] == expected
             and value["original_record_sha256"] == original and value["ok"] is True
             and value["reason_code"] == reason and value["retry_permitted"] is False,
             "JOURNAL_PHASE_REJECTED")
        expected_flags = {"private_journal_bound": True, "journal_created": operation == "begin",
            "mezan_network_called": operation == "pair", "purpose_pairing_verified": operation != "begin",
            "purpose_credentials_unchanged": True, "loaded_credentials_verified": operation == "mounted",
            "business_writes_performed": False, "security_bookkeeping_may_have_occurred": operation == "pair"}
        need(all(value[key] is expected_value for key, expected_value in expected_flags.items())
             and type(value["http_requests_attempted"]) is int
             and value["http_requests_attempted"] == (5 if operation == "pair" else 0)
             and type(value["checks_passed"]) is int
             and value["checks_passed"] == {"begin": 0, "pair": 5, "mounted": 1}[operation]
             and type(value["started_at_unix"]) is int and type(value["completed_at_unix"]) is int
             and 0 < value["started_at_unix"] <= value["completed_at_unix"] <= time.time(),
             "JOURNAL_PHASE_REJECTED")

    def validate_intent(self, value, operation, extra):
        fields = {"schema", "operation", "attempt_id", "created_at_unix", "automatic_retry"} | set(extra)
        need(type(value) is dict and set(value) == fields and value["schema"] == JOURNAL_SCHEMA
             and value["operation"] == operation and value["attempt_id"] == self.args[3]
             and value["automatic_retry"] is False and type(value["created_at_unix"]) is int
             and self.data["created_at_unix"] <= value["created_at_unix"] <= time.time()
             and all(type(value[k]) is type(v) and value[k] == v for k, v in extra.items()),
             "JOURNAL_PHASE_REJECTED")

    def fingerprint(self, name):
        before = identity(os.stat(name, dir_fd=self.fd, follow_symlinks=False))
        raw = read_file(self.fd, name, empty=name == "lock")
        need(before == identity(os.stat(name, dir_fd=self.fd, follow_symlinks=False)), "JOURNAL_CHANGED")
        return before, sha(raw)

    def record(self, name, value):
        self.current()
        need(name not in self.expected_files, "JOURNAL_PHASE_REJECTED")
        write_file(self.fd, name, value)
        self.expected_files = self.expected_files | {name}
        self.fingerprints[name] = self.fingerprint(name)
        self.current()

    def current(self):
        directory_current(JOURNAL, self.fd)
        need(identity(os.fstat(self.lock_fd))
             == identity(os.stat("lock", dir_fd=self.fd, follow_symlinks=False)), "JOURNAL_CHANGED")
        need(parse(read_file(self.fd, "begin.json")) == self.data, "JOURNAL_CHANGED")
        need(set(os.listdir(self.fd)) == self.expected_files
             and all(self.fingerprint(name) == prior for name, prior in self.fingerprints.items()),
             "JOURNAL_CHANGED")

    def __exit__(self, *_args):
        for name in ("lock_fd", "fd"):
            value = getattr(self, name)
            if value is not None:
                setattr(self, name, None)
                os.close(value)


def rebound(frontier, provision_source, journal):
    try:
        snapshot = frontier.rebind_snapshot(journal.data["private_snapshot"], provision_source)
        source_unchanged(snapshot)
        return snapshot
    except BaseException:
        raise PairRejected("SOURCE_CREDENTIALS_CHANGED") from None


class WireResponse:
    def __init__(self, status, headers, body):
        self.status, self.headers, self.body = status, headers, body
    def __repr__(self):
        return "<WireResponse redacted>"


class HttpsTransport:
    """Direct HTTPS ignores proxy environment and never follows redirects."""
    def request(self, method, path, headers, body):
        need((method == "GET" and re.fullmatch(r"/api/health\?release_check=[0-9a-f]{32}", path)
              and body is None) or (method == "POST" and path in PATHS.values() and body == BODY),
             "REQUEST_REJECTED")
        # The actual public health identity includes the complete frontend
        # manifest. Signed business responses retain the original 32KiB cap.
        response_limit = MAX_HEALTH_RESPONSE if method == "GET" else MAX_RESPONSE
        connection = None
        try:
            context = ssl.create_default_context()
            need(context.check_hostname is True and context.verify_mode == ssl.CERT_REQUIRED,
                 "TRANSPORT_FAILED")
            connection = http.client.HTTPSConnection(HOST, 443, timeout=HTTP_TIMEOUT, context=context)
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            rows = response.getheaders()
            normalized = {}
            for name in ("content-type", "cache-control", "content-length", "content-encoding", "location"):
                values = [str(v).strip() for k, v in rows if k.lower() == name]
                need(len(values) <= 1, "RESPONSE_REJECTED")
                if values:
                    normalized[name] = values[0]
            length = normalized.get("content-length")
            need(length is None or (re.fullmatch(r"[0-9]{1,8}", length)
                                   and int(length) <= response_limit), "RESPONSE_REJECTED")
            raw = response.read(response_limit + 1)
            need(len(raw) <= response_limit and (length is None or len(raw) == int(length)),
                 "RESPONSE_REJECTED")
            return WireResponse(response.status, normalized, raw)
        except PairRejected:
            raise
        except Exception:
            raise PairRejected("TRANSPORT_FAILED") from None
        finally:
            if connection is not None:
                connection.close()


def response_json(response, *, no_store, health=False):
    need(type(health) is bool and (not health or no_store is False), "RESPONSE_REJECTED")
    response_limit = MAX_HEALTH_RESPONSE if health else MAX_RESPONSE
    need(type(response) is WireResponse and type(response.status) is int
         and type(response.headers) is dict and type(response.body) is bytes
         and 0 < len(response.body) <= response_limit, "RESPONSE_REJECTED")
    headers = response.headers
    need(headers.get("content-type", "").split(";", 1)[0].strip().lower() == "application/json"
         and headers.get("content-encoding", "identity").lower() == "identity"
         and "location" not in headers, "RESPONSE_REJECTED")
    directives = {v.strip().lower() for v in headers.get("cache-control", "").split(",")}
    need(not no_store or "no-store" in directives, "RESPONSE_REJECTED")
    return parse(response.body)


def verify_health(response, publication):
    """Match the current identity and the genuinely observed boot boundary."""
    validate_publication(publication, sha(canonical(publication)))
    need(response.status == 200, "HEALTH_REJECTED")
    value = response_json(response, no_store=False, health=True)
    need(type(value) is dict and value.get("ok") is True, "HEALTH_REJECTED")
    release = value.get("release")
    need(type(release) is dict and release.get("source_git_sha") == MEZAN_SOURCE
         and release.get("git_sha") == MEZAN_SOURCE and release.get("release_id") == RELEASE_ID
         and release.get("protocol_version") == 5
         and all(release.get(k) is True for k in ("verified_identity_available",
             "backend_runtime_source_verified", "release_control_source_bound",
             "critical_file_hashes_match", "frontend_build_verified")), "HEALTH_REJECTED")
    boot = utc_timestamp(release.get("boot_started_at"))
    floor = min(utc_timestamp(stamp) for stamp in publication["observation"]["boot_started_at_observations"])
    need(floor - 300 <= boot <= time.time() + 300, "HEALTH_REJECTED")


def purpose_pair(snapshot, scope):
    try:
        key, key_id = snapshot.private_pair(scope)
    except BaseException:
        raise PairRejected("SOURCE_CREDENTIALS_CHANGED") from None
    pattern = rb"wa-pc-[0-9a-f]{18}" if scope == "product-commercial" else rb"wa-sh-[0-9a-f]{18}"
    need(type(key) is bytes and len(key) == 32 and type(key_id) is bytes
         and re.fullmatch(pattern, key_id), "PAIR_SHAPE_REJECTED")
    return key, key_id


def signed_headers(key, key_id, path, nonce, *, negative):
    timestamp = str(int(time.time()))
    need(re.fullmatch(r"[0-9]{10,11}", timestamp)
         and re.fullmatch(r"[A-Za-z0-9_-]{22,96}", nonce), "REQUEST_REJECTED")
    message = "\n".join(("POST", path, timestamp, nonce, key_id.decode("ascii"), BODY_DIGEST)).encode("ascii")
    signature = hmac.new(key, message, hashlib.sha256).hexdigest()
    if negative:
        signature = ("0" if signature[0] != "0" else "1") + signature[1:]
    return {"Accept": "application/json", "Content-Type": "application/json",
        "Cache-Control": "no-store", "Accept-Encoding": "identity",
        "x-amasi-timestamp": timestamp, "x-amasi-nonce": nonce,
        "x-amasi-key-id": key_id.decode("ascii"), "x-amasi-signature": signature}


def verify_scoped(response, scope, negative):
    value = response_json(response, no_store=True)
    if negative:
        expected = {"detail": "service_unauthorized"} if scope == "product-commercial" else {
            "detail": {"code": "service_unauthorized"}}
        need(response.status == 401 and value == expected, "RESPONSE_REJECTED")
    elif scope == "sales-handoff":
        need(response.status == 400 and value == {"detail": {"code": "invalid_sales_handoff"}},
             "RESPONSE_REJECTED")
    else:
        need(response.status == 200 and type(value) is dict
             and set(value) == {"schema", "request_digest", "as_of", "status", "products"}
             and value["schema"] == "whatsapp_product_commercial_advisory_v1"
             and value["request_digest"] == BODY_DIGEST and value["status"] == "unavailable"
             and type(value["products"]) is list and value["products"] == [], "RESPONSE_REJECTED")
        as_of = utc_timestamp(value["as_of"])
        need(-10 <= time.time() - as_of <= 30, "RESPONSE_REJECTED")


@contextlib.contextmanager
def deadline():
    need(signal.getitimer(signal.ITIMER_REAL) == (0.0, 0.0), "EXISTING_TIMER_REJECTED")
    previous = signal.getsignal(signal.SIGALRM)
    def expired(_signum, _frame):
        raise PairDeadline()
    signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, PAIR_SECONDS)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def run_pairing(frontier, provision_source, publication, expected_pub_sha,
                original_record_sha, attempt_id, *, transport=None):
    report = base_report("pair", expected_pub_sha, original_record_sha, attempt_id)
    try:
        with Journal(publication, expected_pub_sha, original_record_sha, attempt_id, BASE_FILES) as journal:
            report["private_journal_bound"] = True
            snapshot = rebound(frontier, provision_source, journal)
            pairs = {scope: purpose_pair(snapshot, scope) for scope in PATHS}
            need(len({v[0] for v in pairs.values()}) == 2 and len({v[1] for v in pairs.values()}) == 2,
                 "PAIR_SHAPE_REJECTED")
            need(signal.getitimer(signal.ITIMER_REAL) == (0.0, 0.0), "EXISTING_TIMER_REJECTED")
            journal.record("pair-intent.json", {"schema": JOURNAL_SCHEMA,
                "operation": "pair", "attempt_id": attempt_id, "created_at_unix": int(time.time()),
                "maximum_requests": 5, "fixed_business_body": "empty-object", "automatic_retry": False})
            try:
                client = transport if transport is not None else HttpsTransport()
                with deadline():
                    source_unchanged(snapshot)
                    journal.current()
                    report.update(mezan_network_called=True, http_requests_attempted=1)
                    health = client.request("GET", "/api/health?release_check=" + secrets.token_hex(16),
                        {"Accept": "application/json", "Cache-Control": "no-store", "Accept-Encoding": "identity"}, None)
                    source_unchanged(snapshot)
                    verify_health(health, publication)
                    report["checks_passed"] += 1
                    used_nonces = set()
                    for scope in PATHS:
                        key, key_id = pairs[scope]
                        for negative in (False, True):
                            source_unchanged(snapshot)
                            journal.current()
                            nonce = secrets.token_urlsafe(24)
                            need(nonce not in used_nonces, "REQUEST_REJECTED")
                            used_nonces.add(nonce)
                            headers = signed_headers(key, key_id, PATHS[scope], nonce, negative=negative)
                            report["http_requests_attempted"] += 1
                            if not negative:
                                report["security_bookkeeping_may_have_occurred"] = True
                            response = client.request("POST", PATHS[scope], headers, BODY)
                            source_unchanged(snapshot)
                            verify_scoped(response, scope, negative)
                            report["checks_passed"] += 1
                    validate_publication(publication, expected_pub_sha)
                    source_unchanged(snapshot)
                    journal.current()
                    report.update(ok=True, reason_code="LIVE_PAIRS_VERIFIED", purpose_pairing_verified=True,
                                  purpose_credentials_unchanged=True)
            except BaseException as error:
                reject_report(report, error)
            report["completed_at_unix"] = int(time.time())
            journal.record("pair-result.json", report)
    except BaseException as error:
        reject_report(report, error)
    report["completed_at_unix"] = int(time.time())
    return report


@contextlib.contextmanager
def activation_gate(frontier, provision_source, controller, publication, expected_pub_sha,
                    original_record_sha, attempt_id):
    """Fence the original controller call; this function does not invoke it."""
    with Journal(publication, expected_pub_sha, original_record_sha, attempt_id, PAIR_FILES) as journal:
        pair = parse(read_file(journal.fd, "pair-result.json"))
        journal.validate_receipt(pair, "pair", "LIVE_PAIRS_VERIFIED")
        def require_fresh():
            validate_publication(publication, expected_pub_sha)
            need(0 <= time.time() - pair["completed_at_unix"] <= MAX_PAIR_AGE, "PAIR_PROOF_EXPIRED")
        require_fresh()
        need(controller.SOURCE == SOURCE and controller.UNIT == UNIT
             and controller.RELEASE == RELEASE and controller.TOOLS == TOOLS
             and controller.RUNTIME == RUNTIME, "BINDING_REJECTED")
        snapshot = rebound(frontier, provision_source, journal)
        journal.current()
        require_fresh()
        journal.record("activation-intent.json", {"schema": JOURNAL_SCHEMA,
            "operation": "original-activate", "attempt_id": attempt_id,
            "created_at_unix": int(time.time()), "paired_at_unix": pair["completed_at_unix"],
            "original_controller_required": True, "automatic_retry": False})
        source_unchanged(snapshot)
        require_fresh()
        yield
        source_unchanged(snapshot)
        journal.current()
        journal.record("activation-gate-complete.json", {"schema": JOURNAL_SCHEMA,
            "attempt_id": attempt_id, "completed_at_unix": int(time.time()),
            "source_credentials_unchanged": True, "controller_result_not_attested": True})


def verify_mounted(frontier, provision_source, controller, publication, expected_pub_sha,
                   original_record_sha, attempt_id):
    report = base_report("mounted", expected_pub_sha, original_record_sha, attempt_id)
    try:
        with Journal(publication, expected_pub_sha, original_record_sha, attempt_id, ACTIVATION_FILES) as journal:
            report["private_journal_bound"] = True
            pair = parse(read_file(journal.fd, "pair-result.json"))
            journal.validate_receipt(pair, "pair", "LIVE_PAIRS_VERIFIED")
            need(pair["purpose_pairing_verified"] is True, "JOURNAL_PHASE_REJECTED")
            snapshot = rebound(frontier, provision_source, journal)
            need(controller.SOURCE == SOURCE and controller.UNIT == UNIT
                 and controller.RELEASE == RELEASE and controller.TOOLS == TOOLS
                 and controller.RUNTIME == RUNTIME, "BINDING_REJECTED")
            journal.record("mounted-intent.json", {"schema": JOURNAL_SCHEMA,
                "operation": "mounted", "attempt_id": attempt_id,
                "created_at_unix": int(time.time()), "automatic_retry": False})
            try:
                source_unchanged(snapshot)
                controller.verify_effective_credentials()
                expected = controller.read(controller.RUNTIME, limit=65536)
                proof = controller.loaded_runtime(expected, controller.RELEASE, controller.TOOLS / "native_launch.py")
                need(type(proof) is dict and proof.get("loaded_readback_verified") is True
                     and proof.get("process_stable") is True and proof.get("bank_entries") == 34,
                     "MOUNTED_REJECTED")
                source_unchanged(snapshot)
                journal.current()
                report.update(ok=True, reason_code="MOUNTED_PAIRS_VERIFIED", checks_passed=1,
                    purpose_pairing_verified=True, purpose_credentials_unchanged=True,
                    loaded_credentials_verified=True)
            except BaseException as error:
                reject_report(report, error)
            report["completed_at_unix"] = int(time.time())
            journal.record("mounted-result.json", report)
    except BaseException as error:
        reject_report(report, error)
    report["completed_at_unix"] = int(time.time())
    return report


# These new constants describe CURRENT evidence. They never manufacture an old
# prepared_at, verified_at, exit code, or absent historical stdout digest.
CURRENT_PUBLICATION_SCHEMA = "amasi267_mezan_current_evidence_v1"
MAX_HEALTH_RESPONSE = 256 * 1024
CURRENT_SOURCE_BASE = "3de3df2dc2f4f524bcde1ec43cf44c2e3e712e10"
CURRENT_INTENT_SHA256 = "d8e61c7dd55aa0d96844b472d384c15b19163dfd9cb767a71a8ba0062abf683f"
CURRENT_RUNTIME_SHA256 = "61d1b4a04bde1d8e97d79fc002e21e999ac85ae480909760478f5e875bb1afd0"
CURRENT_GUARD_SHA256 = "4e56f1f60f5f79931658b8f95a0aeb2269471025ca84f7e5b651cd284806349a"
CURRENT_UNTRACKED_SHA256 = "65a8ba147eee1bca8b18aae236c8d500cfac905c62e53fd41afe610b0a8dc17b"
CURRENT_FRONTEND_SHA256 = "da4a2a3bcd09b40776461ffde38987db711fe9ad679dc7978bd4dd8c4a90b652"
CURRENT_REQUESTS_SHA256 = "ddf9887ed31aa63fb9c661fa7b75e9c7fb52046fdafe2ccd79d8d416a52b2a57"
CURRENT_PUBLISHER_HANDOFF = "https://github.com/AMASI-SA/AMASI-SA/pull/2340#issuecomment-7590620977"
CURRENT_DEPENDENCIES = {
    "backend/frontend_build_identity.py": "7896dfa2c9b4fea8c426b47c5b75e331380c0a4a3f947028aa4f5afa101f9d87",
    "backend/release_protocol_v5.py": "1961ac18a5363ec425ceec4f98f96f611d378b09e19380d4756bd6776987d8ef",
}
CURRENT_PUBLICATION_FIELDS = frozenset({"schema", "origin", "observer_sha256", "observation", "observation_sha256",
    "owner_capability_verified", "owner_capability_response", "owner_capability_observed_at"})
CURRENT_OBSERVATION_FIELDS = frozenset({"schema", "origin", "source_sha", "source_base_sha", "deployment_sha", "release_id",
    "branch", "intent_sha256", "runtime_identity_sha256", "guard_source_sha256", "dependency_sha256",
    "untracked_inventory_sha256", "frontend_artifact_tree_sha256", "frontend_request_list_sha256", "started_at", "completed_at",
    "checks", "rounds", "boot_started_at_observations", "frontend_checked_requests_per_round", "guard_inactive_before",
    "guard_inactive_after", "source_unchanged", "local_runtime_verified", "read_only", "configuration_changed",
    "publication_performed", "activation_performed", "historical_verifier_stdout_available", "historical_verification_completed_at",
    "historical_verifier_exit_code", "publisher_handoff_url", "ok", "reason_code"})
CURRENT_ROUND_FIELDS = frozenset({"index", "started_at", "completed_at", "boot_started_at", "frontend_checked_requests",
    "frontend_request_list_sha256", "frontend_verified"})
# Render only after the actual observer bytes and successful receipt are reviewed.
CURRENT_CONTRACT = {'schema': 'amasi267_mezan_current_pair_contract_v1', 'observer_sha256': 'fc5dcc8d608532e681966fb5fe7222d887b8a108a2d1d9a2597361d719348193', 'observation_sha256': '4e57008cc799d7e51bf4c60eaa9b9e5fd6ecfbce7df0a57af60cdb7daf3f01a2'}


def current_contract():
    value = CURRENT_CONTRACT
    need(type(value) is dict and set(value) == {"schema", "observer_sha256", "observation_sha256"}
         and value["schema"] == "amasi267_mezan_current_pair_contract_v1"
         and all(type(value[key]) is str and re.fullmatch(r"[0-9a-f]{64}", value[key])
                 for key in ("observer_sha256", "observation_sha256")), "PUBLICATION_REJECTED")
    return value


def publication_freshness(value):
    validate_publication(value, sha(canonical(value)))
    return value["observation"]["completed_at"], value["owner_capability_observed_at"]
