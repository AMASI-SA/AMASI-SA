"""Create only the two absent #267 purpose pairs and seal their private transfer.

Invoked only by the authenticated owner bootstrap through main(...). The
original activation package, journal, runtime, service and backups are never
written. Any provisioning journal, including an incomplete one, forbids reuse.
"""
import base64
import contextlib
import fcntl
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import stat
import struct
import subprocess
import time
import types


SCHEMA = "amasi267_purpose_provisioning_v1"
SOURCE_SHA = "e478f1454ec6c8b28a5c9eb51e39ac53baf847dc"
MEZAN_SOURCE_SHA = "3de3df2dc2f4f524bcde1ec43cf44c2e3e712e10"
DIAGNOSTIC_SHA256 = "924cf9c9f1fdd46ecc3491c0dd8dc57df8c42faf9ae3a1cd6d8d7c582bb86aae"
REQUEST_SHA256 = "ffb0377ef8420227a13f95ab0838313bb595b9e3dcb4ec65a768dbd145bec665"
STAGE = Path("/root/amasi-ovh-setup/stage-267-e478f145")
PRIVATE = Path("/srv/mezan-data/agentbot-private")
JOURNAL = STAGE / "purpose-provision-v1"
OPENSSL = Path("/usr/bin/openssl")
SYSTEMD = Path("/etc/systemd/system")
OWNER_UID = 0
PRIOR_SCOPES = ("stage", "commercial", "offer-economics")
NEW_SCOPES = ("product-commercial", "sales-handoff")
SUFFIXES = (".key", ".key-id")
PRIOR_NAMES = tuple("mezan." + s + x for s in PRIOR_SCOPES for x in SUFFIXES)
NEW_NAMES = tuple("mezan." + s + x for s in NEW_SCOPES for x in SUFFIXES)
ALL_NAMES = PRIOR_NAMES + NEW_NAMES
MAGIC = b"AM267P1\0"
PAIR_DOMAIN = b"AMASI267_PRIOR_PAIR_V1\0"
MAC_DOMAIN = b"AMASI267_PURPOSE_ORIGIN_V1\0https://mezansalla.com\0"
OAEP_LABEL = b"AMASI267_PURPOSE_TRANSFER_V1\0https://mezansalla.com\0"
DER_PREFIX = bytes.fromhex("30820222300d06092a864886f70d01010105000382020f003082020a0282020100")
DER_SUFFIX = bytes.fromhex("0203010001")
SUCCESS = "PROVISIONED_TRANSFER_READY"
REASON_CODES = frozenset({
    SUCCESS, "REQUEST_REJECTED", "REQUEST_EXPIRED", "RECIPIENT_REJECTED",
    "DIAGNOSTIC_AUTH_FAILED", "DIAGNOSTIC_FRONTIER_CHANGED",
    "PROGRAM_OR_HOST_REJECTED", "PRIVATE_DIRECTORY_REJECTED",
    "PRIOR_CREDENTIAL_REJECTED", "PRIOR_CREDENTIAL_CHANGED",
    "PRIOR_STATE_CHANGED", "PURPOSE_COLLISION", "PURPOSE_TARGET_PRESENT",
    "PROVISION_JOURNAL_PRESENT", "LOCK_BUSY", "OPENSSL_REJECTED",
    "ENCRYPTION_REJECTED", "FILE_CHANGED", "WRITE_FAILED", "INTERNAL_ERROR",
})
CHECK_STAGES = (
    "program_authentication", "host_guard", "journal_absent",
    "existing_shared_locks", "accepted_worker", "accepted_runtime_import",
    "planner_import", "prior_config", "bank_input", "plan", "candidate_config",
    "updater_import",
)
REQUEST_FIELDS = frozenset({
    "schema", "source_sha", "mezan_source_sha", "recipient_sha256", "nonce_hex",
    "created_at_unix", "expires_after_seconds", "owner_binding_sha256",
    "workspace_env_sha256", "public_key_der_base64",
})


class ProvisionBlocked(Exception):
    pass


def need(ok, code):
    if not ok:
        raise ProvisionBlocked(code)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False).encode("ascii")


class Quiet:
    def write(self, value):
        return len(value)

    def flush(self):
        pass


def validate_request(request, now):
    need(type(request) is dict and set(request) == REQUEST_FIELDS, "REQUEST_REJECTED")
    need(sha(canonical(request)) == REQUEST_SHA256, "REQUEST_REJECTED")
    need(request["schema"] == "amasi267_purpose_provisioning_request_v1"
         and request["source_sha"] == SOURCE_SHA
         and request["mezan_source_sha"] == MEZAN_SOURCE_SHA, "REQUEST_REJECTED")
    for key in ("recipient_sha256", "owner_binding_sha256", "workspace_env_sha256"):
        need(type(request[key]) is str and re.fullmatch(r"[0-9a-f]{64}", request[key]),
             "REQUEST_REJECTED")
    need(type(request["nonce_hex"]) is str
         and re.fullmatch(r"[0-9a-f]{32}", request["nonce_hex"]), "REQUEST_REJECTED")
    created = request["created_at_unix"]
    need(type(created) is int and type(now) is int
         and type(request["expires_after_seconds"]) is int
         and request["expires_after_seconds"] == 86400, "REQUEST_REJECTED")
    need(created <= now <= created + 86400, "REQUEST_EXPIRED")
    need(type(request["public_key_der_base64"]) is str
         and len(request["public_key_der_base64"]) == 736, "RECIPIENT_REJECTED")
    try:
        der = base64.b64decode(request["public_key_der_base64"], validate=True)
    except (ValueError, TypeError):
        raise ProvisionBlocked("RECIPIENT_REJECTED") from None
    need(len(der) == 550 and der.startswith(DER_PREFIX) and der.endswith(DER_SUFFIX)
         and der[33] & 0x80 and der[544] & 1
         and sha(der) == request["recipient_sha256"], "RECIPIENT_REJECTED")
    return der


def identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
            info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def directory_identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid)


def checked_ancestry(path):
    need(path.is_absolute(), "PRIVATE_DIRECTORY_REJECTED")
    for part in (path, *path.parents):
        info = part.lstat()
        need(stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode)
             and info.st_uid == OWNER_UID and not info.st_mode & 0o022,
             "PRIVATE_DIRECTORY_REJECTED")


def open_directory(path, *, private=False):
    checked_ancestry(path)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(path.anchor, flags)
    try:
        for part in path.parts[1:]:
            before = os.stat(part, dir_fd=fd, follow_symlinks=False)
            need(stat.S_ISDIR(before.st_mode) and not stat.S_ISLNK(before.st_mode)
                 and before.st_uid == OWNER_UID and not before.st_mode & 0o022,
                 "PRIVATE_DIRECTORY_REJECTED")
            next_fd = os.open(part, flags, dir_fd=fd)
            try:
                need(directory_identity(before) == directory_identity(os.fstat(next_fd))
                     == directory_identity(os.stat(part, dir_fd=fd, follow_symlinks=False)),
                     "PRIVATE_DIRECTORY_REJECTED")
            except BaseException:
                os.close(next_fd)
                raise
            os.close(fd)
            fd = next_fd
        directory_current(path, fd)
        if private:
            need(stat.S_IMODE(os.fstat(fd).st_mode) == 0o700, "PRIVATE_DIRECTORY_REJECTED")
        return fd
    except BaseException:
        os.close(fd)
        raise


def directory_current(path, fd):
    checked_ancestry(path)
    need(directory_identity(path.lstat()) == directory_identity(os.fstat(fd)),
         "PRIVATE_DIRECTORY_REJECTED")


def read_at(fd, name, *, limit=1024):
    before = os.stat(name, dir_fd=fd, follow_symlinks=False)
    need(stat.S_ISREG(before.st_mode) and before.st_uid == OWNER_UID
         and before.st_nlink == 1 and stat.S_IMODE(before.st_mode) == 0o600
         and 0 <= before.st_size <= limit, "PRIOR_CREDENTIAL_REJECTED")
    source = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    try:
        opened = os.fstat(source)
        raw = os.read(source, limit + 1)
        after = os.fstat(source)
    finally:
        os.close(source)
    need(identity(before) == identity(opened) == identity(after)
         == identity(os.stat(name, dir_fd=fd, follow_symlinks=False))
         and len(raw) == before.st_size, "FILE_CHANGED")
    return raw, (identity(before), sha(raw))


def require_absent(fd, names):
    for name in names:
        try:
            os.stat(name, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            continue
        raise ProvisionBlocked("PURPOSE_TARGET_PRESENT")


def read_prior(fd):
    contents, snapshot = {}, {}
    for name in PRIOR_NAMES:
        contents[name], snapshot[name] = read_at(fd, name)
    pairs = {}
    for scope in PRIOR_SCOPES:
        key = contents["mezan." + scope + ".key"]
        try:
            key_id = contents["mezan." + scope + ".key-id"].decode("ascii").strip().encode("ascii")
        except UnicodeError:
            raise ProvisionBlocked("PRIOR_CREDENTIAL_REJECTED") from None
        need(32 <= len(key) <= 128 and re.fullmatch(rb"[A-Za-z0-9_-]{1,64}", key_id),
             "PRIOR_CREDENTIAL_REJECTED")
        pairs[scope] = (key, key_id)
    need(len({p[0] for p in pairs.values()}) == 3
         and len({p[1] for p in pairs.values()}) == 3, "PURPOSE_COLLISION")
    return pairs, snapshot


def verify_prior(fd, snapshot):
    for name in PRIOR_NAMES:
        _, current = read_at(fd, name)
        need(current == snapshot[name], "PRIOR_CREDENTIAL_CHANGED")


def pair_digest(scope, pair):
    key, key_id = pair
    framed = (PAIR_DOMAIN + scope.encode("ascii") + b"\0"
              + struct.pack(">H", len(key)) + key
              + struct.pack(">H", len(key_id)) + key_id)
    return hashlib.sha256(framed).digest()


def fresh_pairs(prior):
    pairs = {
        "product-commercial": (secrets.token_bytes(32), b"wa-pc-" + secrets.token_hex(9).encode("ascii")),
        "sales-handoff": (secrets.token_bytes(32), b"wa-sh-" + secrets.token_hex(9).encode("ascii")),
    }
    values = tuple(prior.values()) + tuple(pairs.values())
    need(len({p[0] for p in values}) == 5 and len({p[1] for p in values}) == 5,
         "PURPOSE_COLLISION")
    need(all(len(k) == 32 and len(i) == 24 for k, i in pairs.values()), "PURPOSE_COLLISION")
    return pairs


def plaintext(request, issued_at, prior, pairs):
    base = (MAGIC + bytes.fromhex(SOURCE_SHA)
            + bytes.fromhex(request["recipient_sha256"])
            + bytes.fromhex(request["nonce_hex"]) + struct.pack(">Q", issued_at)
            + b"".join(pairs[s][0] + pairs[s][1] for s in NEW_SCOPES)
            + b"".join(pair_digest(s, prior[s]) for s in PRIOR_SCOPES)
            + bytes.fromhex(request["owner_binding_sha256"]))
    need(len(base) == 324, "ENCRYPTION_REJECTED")
    tags = b"".join(hmac.digest(prior[s][0], MAC_DOMAIN + s.encode("ascii")
                               + b"\0" + bytes.fromhex(REQUEST_SHA256) + base, "sha256")
                    for s in ("commercial", "offer-economics"))
    need(len(base + tags) == 388, "ENCRYPTION_REJECTED")
    return base + tags


def openssl_snapshot():
    checked_ancestry(OPENSSL.parent)
    before = OPENSSL.lstat()
    need(stat.S_ISREG(before.st_mode) and before.st_uid == OWNER_UID
         and before.st_nlink >= 1 and not before.st_mode & 0o022
         and before.st_mode & stat.S_IXUSR and 0 < before.st_size <= 32 * 1024**2,
         "OPENSSL_REJECTED")
    fd = os.open(OPENSSL, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        opened = os.fstat(fd)
        digest = hashlib.sha256()
        count = 0
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            count += len(chunk)
            need(count <= 32 * 1024**2, "OPENSSL_REJECTED")
            digest.update(chunk)
        after = os.fstat(fd)
    finally:
        os.close(fd)
    need(identity(before) == identity(opened) == identity(after) == identity(OPENSSL.lstat())
         and count == before.st_size, "OPENSSL_REJECTED")
    return identity(before), digest.hexdigest()


def run_openssl(arguments, *, data=None, pass_fds=(), timeout=10):
    try:
        result = subprocess.run([str(OPENSSL), *arguments], input=data,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout,
            check=False, close_fds=True, pass_fds=pass_fds, cwd="/",
            env={"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C", "OPENSSL_CONF": "/dev/null"})
    except (OSError, subprocess.SubprocessError):
        raise ProvisionBlocked("OPENSSL_REJECTED") from None
    need(result.returncode == 0, "OPENSSL_REJECTED")
    return result.stdout


def check_openssl():
    need(all(hasattr(os, name) for name in ("memfd_create", "MFD_CLOEXEC", "MFD_ALLOW_SEALING"))
         and all(hasattr(fcntl, name) for name in
                 ("F_ADD_SEALS", "F_GET_SEALS", "F_SEAL_WRITE", "F_SEAL_GROW",
                  "F_SEAL_SHRINK", "F_SEAL_SEAL")), "OPENSSL_REJECTED")
    snapshot = openssl_snapshot()
    version = run_openssl(["version"], timeout=5)
    need(len(version) <= 1024 and re.match(rb"OpenSSL [0-9]+\.[0-9]+", version)
         and openssl_snapshot() == snapshot, "OPENSSL_REJECTED")
    return snapshot


def encrypt_transfer(der, message, snapshot):
    need(len(message) == 388 and len(der) == 550, "ENCRYPTION_REJECTED")
    fd = os.memfd_create("amasi267-public-recipient", os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
    try:
        need(os.write(fd, der) == len(der), "ENCRYPTION_REJECTED")
        os.lseek(fd, 0, os.SEEK_SET)
        seals = fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL
        fcntl.fcntl(fd, fcntl.F_ADD_SEALS, seals)
        need(fcntl.fcntl(fd, fcntl.F_GET_SEALS) == seals, "ENCRYPTION_REJECTED")
        ciphertext = run_openssl([
            "pkeyutl", "-encrypt", "-pubin", "-keyform", "DER",
            "-inkey", "/proc/self/fd/" + str(fd),
            "-pkeyopt", "rsa_padding_mode:oaep",
            "-pkeyopt", "rsa_oaep_md:sha256",
            "-pkeyopt", "rsa_mgf1_md:sha256",
            "-pkeyopt", "rsa_oaep_label:" + OAEP_LABEL.hex(),
        ], data=message, pass_fds=(fd,))
    finally:
        os.close(fd)
    need(len(ciphertext) == 512 and openssl_snapshot() == snapshot, "ENCRYPTION_REJECTED")
    return ciphertext


def authenticate_context(program_members, diagnostic_source):
    need(type(diagnostic_source) is bytes and sha(diagnostic_source) == DIAGNOSTIC_SHA256,
         "DIAGNOSTIC_AUTH_FAILED")
    module = types.ModuleType("provision267_authenticated_diagnostic")
    module.__file__ = "authenticated-diagnose267_prepare_host.py"
    exec(compile(diagnostic_source, module.__file__, "exec"), module.__dict__)
    try:
        with module.read_only_guard():
            controller = module.authenticate(program_members)
            controller.host_guard()
            module.journal_absent(controller)
    except Exception:
        raise ProvisionBlocked("PROGRAM_OR_HOST_REJECTED") from None
    need(controller.STAGE == STAGE and module.PRIVATE == PRIVATE,
         "PROGRAM_OR_HOST_REJECTED")
    return module, controller


def require_failure_frontier(report):
    expected_fields = {"schema", "source_sha", "ok", "read_only", "activation_performed",
                       "provider_called", "record_untouched", "checks", "credential_metadata"}
    need(type(report) is dict and set(report) == expected_fields
         and report["schema"] == "amasi267_prepare_diagnostic_v1"
         and report["source_sha"] == SOURCE_SHA and report["ok"] is False
         and report["read_only"] is True and report["activation_performed"] is False
         and report["provider_called"] is False and report["record_untouched"] is True,
         "DIAGNOSTIC_FRONTIER_CHANGED")
    expected = [dict(stage=s, ok=True, error_code=None, exception_class=None) for s in CHECK_STAGES]
    expected.append(dict(stage="credential_metadata", ok=False,
                         error_code="credential_metadata_rejected", exception_class="DiagnosticBlocked"))
    need(canonical(report["checks"]) == canonical(expected), "DIAGNOSTIC_FRONTIER_CHANGED")
    rows = report["credential_metadata"]
    fields = ("present", "regular", "root_owner", "mode_ok", "single_link", "no_symlink")
    need(type(rows) is list and len(rows) == 10, "DIAGNOSTIC_FRONTIER_CHANGED")
    for name, row in zip(ALL_NAMES, rows):
        need(type(row) is dict and set(row) == {"name", *fields} and row["name"] == name
             and all(row[k] is (name in PRIOR_NAMES) for k in fields), "DIAGNOSTIC_FRONTIER_CHANGED")


def state_snapshot(diagnostic, controller):
    snapshot = {}
    for path in (controller.RUNTIME, controller.ACTIVATION):
        raw = diagnostic.read_protected(path, limit=65536)
        snapshot[path] = (identity(path.lstat()), sha(raw))
    return snapshot


def verify_state(diagnostic, controller, snapshot):
    diagnostic.journal_absent(controller)
    require_no_installed_successor(controller)
    need(state_snapshot(diagnostic, controller) == snapshot, "PRIOR_STATE_CHANGED")


def require_no_installed_successor(controller):
    for path in (controller.PROFILE, controller.TOOLS, controller.META_TOOLS,
                 SYSTEMD / controller.META_SERVICE, SYSTEMD / controller.META_TIMER):
        try:
            path.lstat()
        except FileNotFoundError:
            continue
        raise ProvisionBlocked("DIAGNOSTIC_FRONTIER_CHANGED")


def write_exclusive(fd, name, raw, result=None):
    target = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
    if result is not None:
        result["new_file_count"] += 1
    try:
        opened = os.fstat(target)
        need(stat.S_ISREG(opened.st_mode) and opened.st_uid == OWNER_UID
             and opened.st_nlink == 1 and stat.S_IMODE(opened.st_mode) == 0o600,
             "WRITE_FAILED")
        view = memoryview(raw)
        while view:
            written = os.write(target, view)
            need(written > 0, "WRITE_FAILED")
            view = view[written:]
        os.fsync(target)
        after = os.fstat(target)
        need(after.st_size == len(raw) and after.st_nlink == 1
             and identity(after) == identity(os.stat(name, dir_fd=fd, follow_symlinks=False)),
             "FILE_CHANGED")
    finally:
        os.close(target)


def base_result(request):
    # Fixed request values only; malformed input is never reflected in output.
    trusted = type(request) is dict and set(request) == REQUEST_FIELDS
    if trusted:
        try:
            trusted = sha(canonical(request)) == REQUEST_SHA256
        except (TypeError, ValueError, UnicodeError):
            trusted = False
    return dict(schema=SCHEMA, source_sha=SOURCE_SHA, ok=False,
                activation_performed=False, provider_called=False, record_untouched=True,
                old_credentials_preserved=False, new_file_count=0, scope_names=list(NEW_SCOPES),
                provisioning_may_have_started=False, retry_permitted=False,
                reason_code="INTERNAL_ERROR", request_sha256=REQUEST_SHA256,
                recipient_sha256=request["recipient_sha256"] if trusted else None,
                nonce_hex=request["nonce_hex"] if trusted else None)


def provision(program_members, diagnostic_source, request):
    result = base_result(request)
    fds = []
    private_fd = None
    prior_snapshot = original_snapshot = diagnostic = controller = None
    prior_umask = None
    try:
        der = validate_request(request, int(time.time()))
        diagnostic, controller = authenticate_context(program_members, diagnostic_source)
        for path in (controller.LOCK, diagnostic.META_LOCK):
            fds.append(diagnostic.existing_shared_lock(path))
        diagnostic.journal_absent(controller)
        stage_fd = open_directory(STAGE, private=True)
        fds.append(stage_fd)
        try:
            os.stat(JOURNAL.name, dir_fd=stage_fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            result["provisioning_may_have_started"] = True
            raise ProvisionBlocked("PROVISION_JOURNAL_PRESENT")
        require_failure_frontier(diagnostic.diagnose(program_members))
        require_no_installed_successor(controller)
        original_snapshot = state_snapshot(diagnostic, controller)
        private_fd = open_directory(PRIVATE, private=True)
        fds.append(private_fd)
        prior, prior_snapshot = read_prior(private_fd)
        require_absent(private_fd, NEW_NAMES)
        crypto_snapshot = check_openssl()
        pairs = fresh_pairs(prior)
        issued_at = int(time.time())
        validate_request(request, issued_at)
        ciphertext = encrypt_transfer(der, plaintext(request, issued_at, prior, pairs), crypto_snapshot)
        directory_current(PRIVATE, private_fd)
        directory_current(STAGE, stage_fd)
        verify_prior(private_fd, prior_snapshot)
        verify_state(diagnostic, controller, original_snapshot)
        require_absent(private_fd, NEW_NAMES)
        # From here a partial operation is retained for explicit diagnosis.
        # No exception handler overwrites, removes, or resumes any journal.
        prior_umask = os.umask(0o077)
        result["provisioning_may_have_started"] = True
        try:
            os.mkdir(JOURNAL.name, mode=0o700, dir_fd=stage_fd)
        except FileExistsError:
            raise ProvisionBlocked("PROVISION_JOURNAL_PRESENT") from None
        os.fsync(stage_fd)
        journal_fd = open_directory(JOURNAL, private=True)
        fds.append(journal_fd)
        lock_fd = os.open("lock", os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                          0o600, dir_fd=journal_fd)
        fds.append(lock_fd)
        lock_info = os.fstat(lock_fd)
        need(stat.S_ISREG(lock_info.st_mode) and lock_info.st_uid == OWNER_UID
             and lock_info.st_nlink == 1 and stat.S_IMODE(lock_info.st_mode) == 0o600,
             "WRITE_FAILED")
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        need(identity(lock_info) == identity(os.fstat(lock_fd))
             == identity(os.stat("lock", dir_fd=journal_fd, follow_symlinks=False)), "FILE_CHANGED")
        write_exclusive(journal_fd, "intent.json", canonical({
            "schema": SCHEMA, "source_sha": SOURCE_SHA, "request_sha256": REQUEST_SHA256,
            "recipient_sha256": request["recipient_sha256"], "nonce_hex": request["nonce_hex"],
            "issued_at_unix": issued_at, "new_names": list(NEW_NAMES),
            "prior_file_sha256": {n: v[1] for n, v in prior_snapshot.items()},
        }) + b"\n")
        # This is recoverable encrypted material, not an installation receipt.
        # It must reach durable storage before any of the four secret files.
        write_exclusive(journal_fd, "sealed-payload.json", canonical({
            "schema": "amasi267_purpose_sealed_payload_v1", "source_sha": SOURCE_SHA,
            "request_sha256": REQUEST_SHA256,
            "recipient_sha256": request["recipient_sha256"], "nonce_hex": request["nonce_hex"],
            "ciphertext_base64": base64.b64encode(ciphertext).decode("ascii"),
            "installation_completed": False,
        }) + b"\n")
        os.fsync(journal_fd)
        for scope in NEW_SCOPES:
            for suffix, raw in zip(SUFFIXES, pairs[scope]):
                directory_current(PRIVATE, private_fd)
                directory_current(JOURNAL, journal_fd)
                verify_prior(private_fd, prior_snapshot)
                verify_state(diagnostic, controller, original_snapshot)
                write_exclusive(private_fd, "mezan." + scope + suffix, raw, result)
                os.fsync(private_fd)
        for scope in NEW_SCOPES:
            for suffix, raw in zip(SUFFIXES, pairs[scope]):
                observed, _ = read_at(private_fd, "mezan." + scope + suffix)
                need(hmac.compare_digest(observed, raw), "FILE_CHANGED")
        verify_prior(private_fd, prior_snapshot)
        verify_state(diagnostic, controller, original_snapshot)
        directory_current(PRIVATE, private_fd)
        directory_current(JOURNAL, journal_fd)
        result.update(ok=True, old_credentials_preserved=True, reason_code=SUCCESS,
                      ciphertext_base64=base64.b64encode(ciphertext).decode("ascii"))
        write_exclusive(journal_fd, "sealed-transfer.json", canonical(result) + b"\n")
        os.fsync(journal_fd)
    except BaseException as exc:
        result["ok"] = False
        result.pop("ciphertext_base64", None)
        code = str(exc) if type(exc) is ProvisionBlocked else None
        if code in REASON_CODES and code != SUCCESS:
            result["reason_code"] = code
        elif isinstance(exc, BlockingIOError):
            result["reason_code"] = "LOCK_BUSY"
        elif isinstance(exc, (OSError, EOFError)):
            result["reason_code"] = "WRITE_FAILED" if result["provisioning_may_have_started"] else "PROGRAM_OR_HOST_REJECTED"
        else:
            result["reason_code"] = "INTERNAL_ERROR"
    finally:
        if prior_snapshot is not None and private_fd is not None:
            try:
                directory_current(PRIVATE, private_fd)
                verify_prior(private_fd, prior_snapshot)
                result["old_credentials_preserved"] = True
            except BaseException:
                result.update(ok=False, old_credentials_preserved=False, reason_code="PRIOR_CREDENTIAL_CHANGED")
                result.pop("ciphertext_base64", None)
        if original_snapshot is not None:
            try:
                verify_state(diagnostic, controller, original_snapshot)
            except BaseException:
                result.update(ok=False, record_untouched=False, reason_code="PRIOR_STATE_CHANGED")
                result.pop("ciphertext_base64", None)
        for fd in reversed(fds):
            os.close(fd)
        if prior_umask is not None:
            os.umask(prior_umask)
    return result


def main(program_members, diagnostic_source_bytes, request_dict):
    try:
        with contextlib.redirect_stdout(Quiet()), contextlib.redirect_stderr(Quiet()):
            result = provision(program_members, diagnostic_source_bytes, request_dict)
        raw = canonical(result)
        need(len(raw) <= 8192, "INTERNAL_ERROR")
    except BaseException:
        result = base_result({})
        result["provisioning_may_have_started"] = True
        raw = canonical(result)
    print(raw.decode("ascii"))
    return 0 if result["ok"] else 1
