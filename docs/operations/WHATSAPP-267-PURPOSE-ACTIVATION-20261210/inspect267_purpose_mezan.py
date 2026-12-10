"""Read-only workspace inspection of the authenticated #267 sealed purpose pairs.

No .env write, feature change, package install, application import, provider call,
publication, or activation is implemented. Workspace evidence is explicitly
separate from Live configuration. Private return values have redacted reprs;
only report() output is suitable for chat or an operational record.
"""
import argparse
import base64
import contextlib
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import re
import selectors
import signal
import stat
import struct
import subprocess
import sys
import time


SCHEMA = "amasi267_purpose_mezan_inspection_v1"
SOURCE = "e478f1454ec6c8b28a5c9eb51e39ac53baf847dc"
MEZAN_SOURCE = "3de3df2dc2f4f524bcde1ec43cf44c2e3e712e10"
REQUEST_SHA256 = "ffb0377ef8420227a13f95ab0838313bb595b9e3dcb4ec65a768dbd145bec665"
ENV_SHA256 = "d6ff672a0096136d8bfe5d8ab7bb95e69ff0cee9409434942f42f5b31ad9eede"
WORKSPACE = Path("/app")
ENV_FILE = WORKSPACE / "backend/.env"
RECIPIENT = Path("/root/amasi267-purpose-transfer-e478f145")
REQUEST_FILE = RECIPIENT / "request.json"
PUBLIC_FILE = RECIPIENT / "recipient-public.der"
PRIVATE_FILE = RECIPIENT / "recipient-private.pem"
TRANSFER_NAME = "AMASI-267-Purpose-Transfer.json"
OPENSSL = "/usr/bin/openssl"
GIT = "/usr/bin/git"
OWNER_UID = 0
MAGIC = b"AM267P1\0"
PAIR_DOMAIN = b"AMASI267_PRIOR_PAIR_V1\0"
MAC_DOMAIN = b"AMASI267_PURPOSE_ORIGIN_V1\0https://mezansalla.com\0"
OAEP_LABEL = b"AMASI267_PURPOSE_TRANSFER_V1\0https://mezansalla.com\0"
OWNER_DOMAIN = b"AMASI267_OWNER\0"
PRIOR_SCOPES = ("commercial", "offer-economics")
NEW_SCOPES = ("product-commercial", "sales-handoff")
ENV_SCOPE_NAMES = {"commercial": "COMMERCIAL", "offer-economics": "OFFER_ECONOMICS"}
NEW_ENV_PREFIXES = tuple("AMASI_WHATSAPP_" + name + "_"
                         for name in ("PRODUCT_COMMERCIAL", "SALES_HANDOFF", "OUTCOME"))
DER_PREFIX = bytes.fromhex("30820222300d06092a864886f70d01010105000382020f003082020a0282020100")
DER_SUFFIX = bytes.fromhex("0203010001")
REQUEST_FIELDS = {"schema", "source_sha", "mezan_source_sha", "recipient_sha256", "nonce_hex",
                  "created_at_unix", "expires_after_seconds", "owner_binding_sha256",
                  "workspace_env_sha256", "public_key_der_base64"}
TRANSFER_FIELDS = {"schema", "source_sha", "request_sha256", "recipient_sha256", "nonce_hex", "ciphertext_base64"}
MAX_INPUT = 1024 * 1024
MAX_JSON = 8192
MAX_PEM = 16384
MAX_STDOUT = 8192
MAX_STDERR = 4096
MAX_REPORT = 8192
COMMAND_SECONDS = 20
INSPECTION_SECONDS = 90
CHILD_ENV = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "LANG": "C", "OPENSSL_CONF": "/dev/null",
             "GIT_OPTIONAL_LOCKS": "0", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"}
ERRORS = frozenset({
    "REQUEST_REJECTED", "REQUEST_EXPIRED", "RECIPIENT_REJECTED", "TRANSFER_REJECTED",
    "WORKSPACE_ENV_CHANGED", "WORKSPACE_ENV_REJECTED", "ENV_INTERPOLATION_REJECTED",
    "ENV_DUPLICATE_SCOPE_SETTING", "NEW_SCOPE_ALREADY_CONFIGURED", "AMBIENT_SCOPE_OVERRIDE",
    "CURRENT_OWNER_MISMATCH", "PAYLOAD_REJECTED", "PAYLOAD_TIME_REJECTED",
    "ORIGIN_AUTHENTICATION_FAILED", "PRIOR_PAIR_MISMATCH", "PURPOSE_COLLISION",
    "PRIVATE_INPUT_REJECTED", "INPUT_CHANGED", "SOURCE_REJECTED", "TRACKED_TREE_DIRTY",
    "READ_COMMAND_REJECTED", "READ_COMMAND_FAILED", "READ_OUTPUT_LIMIT", "READ_TIMEOUT",
    "READ_ONLY_VIOLATION", "NETWORK_FORBIDDEN", "PROCESS_FORBIDDEN", "INSPECTION_TIMEOUT",
    "EXISTING_TIMER_REJECTED", "OPENSSL_RECIPIENT_MISMATCH", "DECRYPTION_REJECTED",
})


class InspectionRejected(Exception):
    pass


class InspectionDeadline(BaseException):
    pass


def need(ok, code):
    if not ok:
        raise InspectionRejected(code)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("ascii")


def unique(rows):
    value = {}
    for key, item in rows:
        need(key not in value, "PAYLOAD_REJECTED")
        value[key] = item
    return value


def parse_json(raw):
    need(type(raw) is bytes and 0 < len(raw) <= MAX_JSON, "PAYLOAD_REJECTED")
    try:
        value = json.loads(raw, object_pairs_hook=unique,
            parse_constant=lambda _: (_ for _ in ()).throw(InspectionRejected("PAYLOAD_REJECTED")))
    except InspectionRejected:
        raise
    except Exception:
        raise InspectionRejected("PAYLOAD_REJECTED") from None
    need(type(value) is dict, "PAYLOAD_REJECTED")
    return value


def validate_request(request, now):
    need(type(request) is dict and set(request) == REQUEST_FIELDS
         and sha(canonical(request)) == REQUEST_SHA256, "REQUEST_REJECTED")
    need(request["schema"] == "amasi267_purpose_provisioning_request_v1"
         and request["source_sha"] == SOURCE and request["mezan_source_sha"] == MEZAN_SOURCE
         and request["workspace_env_sha256"] == ENV_SHA256, "REQUEST_REJECTED")
    for field in ("recipient_sha256", "owner_binding_sha256", "workspace_env_sha256"):
        need(type(request[field]) is str and re.fullmatch(r"[0-9a-f]{64}", request[field]), "REQUEST_REJECTED")
    need(type(request["nonce_hex"]) is str and re.fullmatch(r"[0-9a-f]{32}", request["nonce_hex"])
         and type(request["created_at_unix"]) is int and type(now) is int
         and type(request["expires_after_seconds"]) is int and request["expires_after_seconds"] == 86400,
         "REQUEST_REJECTED")
    need(request["created_at_unix"] <= now <= request["created_at_unix"] + 86400, "REQUEST_EXPIRED")
    try:
        der = base64.b64decode(request["public_key_der_base64"], validate=True)
    except (ValueError, TypeError):
        raise InspectionRejected("RECIPIENT_REJECTED") from None
    need(type(request["public_key_der_base64"]) is str and len(request["public_key_der_base64"]) == 736
         and len(der) == 550 and der.startswith(DER_PREFIX) and der.endswith(DER_SUFFIX)
         and der[33] & 0x80 and der[544] & 1 and sha(der) == request["recipient_sha256"],
         "RECIPIENT_REJECTED")
    return der


def transfer_ciphertext(raw, request):
    value = parse_json(raw)
    need(set(value) == TRANSFER_FIELDS and value["schema"] == "amasi267_purpose_encrypted_transfer_v1"
         and value["source_sha"] == SOURCE and value["request_sha256"] == REQUEST_SHA256
         and value["recipient_sha256"] == request["recipient_sha256"]
         and value["nonce_hex"] == request["nonce_hex"]
         and type(value["ciphertext_base64"]) is str and len(value["ciphertext_base64"]) == 684,
         "TRANSFER_REJECTED")
    try:
        raw = base64.b64decode(value["ciphertext_base64"], validate=True)
    except (ValueError, TypeError):
        raise InspectionRejected("TRANSFER_REJECTED") from None
    need(len(raw) == 512 and base64.b64encode(raw).decode("ascii") == value["ciphertext_base64"], "TRANSFER_REJECTED")
    return raw


class WorkspaceInputs:
    __slots__ = ("pairs", "owner")
    def __init__(self, pairs, owner):
        self.pairs, self.owner = pairs, owner
    def __repr__(self):
        return "<WorkspaceInputs redacted>"


def workspace_inputs(raw, request, *, ambient=None):
    """Parse only the observed workspace source, never an effective Live env."""
    ambient = os.environ if ambient is None else ambient
    need(not any(name.startswith("AMASI_WHATSAPP_") or name == "MEZAN_ASSISTED_SALLA_OWNER_ID"
                 for name in ambient), "AMBIENT_SCOPE_OVERRIDE")
    need(type(raw) is bytes and 0 < len(raw) <= MAX_INPUT
         and sha(raw) == ENV_SHA256 == request["workspace_env_sha256"], "WORKSPACE_ENV_CHANGED")
    from dotenv import dotenv_values
    from dotenv.parser import parse_stream
    try:
        text = raw.decode("utf-8", "strict")
        expected = {"AMASI_WHATSAPP_" + scope + "_" + suffix
                    for scope in ENV_SCOPE_NAMES.values() for suffix in ("ENABLED", "OWNER_ID", "KEY_ID", "KEY_HEX")}
        prior_prefixes = tuple("AMASI_WHATSAPP_" + scope + "_" for scope in ENV_SCOPE_NAMES.values())
        seen = set()
        for binding in parse_stream(io.StringIO(text)):
            if binding.key and binding.key.startswith(prior_prefixes + NEW_ENV_PREFIXES):
                need(binding.key not in seen, "ENV_DUPLICATE_SCOPE_SETTING")
                seen.add(binding.key)
        values = dotenv_values(stream=io.StringIO(text), interpolate=False)
        need(not any(name.startswith(NEW_ENV_PREFIXES) for name in values), "NEW_SCOPE_ALREADY_CONFIGURED")
        need({name for name in values if name.startswith(prior_prefixes)} == expected,
             "WORKSPACE_ENV_REJECTED")
        need(all(type(values[name]) is str and "${" not in values[name] for name in expected),
             "ENV_INTERPOLATION_REJECTED")
        pairs, owners = {}, []
        for purpose, scope in ENV_SCOPE_NAMES.items():
            prefix = "AMASI_WHATSAPP_" + scope + "_"
            owner, key_id, key_hex = (values[prefix + suffix] for suffix in ("OWNER_ID", "KEY_ID", "KEY_HEX"))
            need(values[prefix + "ENABLED"] == "1" and 0 < len(owner.encode("utf-8")) <= 512
                 and owner == owner.strip() and not any(ord(c) < 32 or ord(c) == 127 for c in owner),
                 "WORKSPACE_ENV_REJECTED")
            need(re.fullmatch(r"[A-Za-z0-9_-]{1,64}", key_id) is not None
                 and re.fullmatch(r"[0-9a-fA-F]{64,256}", key_hex) is not None and len(key_hex) % 2 == 0,
                 "WORKSPACE_ENV_REJECTED")
            pairs[purpose] = (bytes.fromhex(key_hex), key_id.encode("ascii"))
            owners.append(owner)
        need(len(set(owners)) == 1 and len({v[0] for v in pairs.values()}) == 2
             and len({v[1] for v in pairs.values()}) == 2, "PURPOSE_COLLISION")
        binding = sha(OWNER_DOMAIN + bytes.fromhex(request["nonce_hex"]) + owners[0].encode("utf-8"))
        need(hmac.compare_digest(binding, request["owner_binding_sha256"]), "CURRENT_OWNER_MISMATCH")
        return WorkspaceInputs(pairs, owners[0])
    except InspectionRejected:
        raise
    except Exception:
        raise InspectionRejected("WORKSPACE_ENV_REJECTED") from None


def pair_digest(scope, pair):
    key, key_id = pair
    return hashlib.sha256(PAIR_DOMAIN + scope.encode("ascii") + b"\0"
        + struct.pack(">H", len(key)) + key + struct.pack(">H", len(key_id)) + key_id).digest()


class PrivateInspection:
    __slots__ = ("_pairs",)
    def __init__(self, pairs):
        self._pairs = dict(pairs)
    def __repr__(self):
        return "<PrivateInspection redacted>"
    def private_pairs(self):
        """Private in-memory handoff only; never serialize this into a report."""
        return dict(self._pairs)
    def report(self):
        return {"payload_authenticated": True, "origin_macs_verified": 2,
                "existing_workspace_pairs_verified": 2, "new_purpose_pairs": 2,
                "new_pair_shapes_verified": True, "known_workspace_collisions_checked": True,
                "current_owner_verified": True, "timestamp_verified": True,
                "stage_pair_verified": False, "live_pair_verified": False}


def decode_private(raw, request, workspace, *, now):
    """Pure decoder. Caller must authenticate the workspace/file context first."""
    validate_request(request, now)
    need(type(raw) is bytes and len(raw) == 388 and type(workspace) is WorkspaceInputs
         and set(workspace.pairs) == set(PRIOR_SCOPES), "PAYLOAD_REJECTED")
    for pair in workspace.pairs.values():
        need(type(pair) is tuple and len(pair) == 2 and type(pair[0]) is bytes and 32 <= len(pair[0]) <= 128
             and type(pair[1]) is bytes and re.fullmatch(rb"[A-Za-z0-9_-]{1,64}", pair[1]), "PAYLOAD_REJECTED")
    base = raw[:324]
    tags = {"commercial": raw[324:356], "offer-economics": raw[356:388]}
    valid_tags = [hmac.compare_digest(tags[scope], hmac.digest(workspace.pairs[scope][0],
        MAC_DOMAIN + scope.encode("ascii") + b"\0" + bytes.fromhex(REQUEST_SHA256) + base, "sha256"))
        for scope in PRIOR_SCOPES]
    need(all(valid_tags), "ORIGIN_AUTHENTICATION_FAILED")
    owner_binding = hashlib.sha256(OWNER_DOMAIN + bytes.fromhex(request["nonce_hex"])
                                  + workspace.owner.encode("utf-8")).digest()
    need(raw[:8] == MAGIC and raw[8:28] == bytes.fromhex(SOURCE)
         and raw[28:60] == bytes.fromhex(request["recipient_sha256"])
         and raw[60:76] == bytes.fromhex(request["nonce_hex"])
         and hmac.compare_digest(raw[292:324], owner_binding)
         and owner_binding == bytes.fromhex(request["owner_binding_sha256"]), "PAYLOAD_REJECTED")
    issued = struct.unpack(">Q", raw[76:84])[0]
    need(request["created_at_unix"] <= issued <= now <= request["created_at_unix"] + 86400,
         "PAYLOAD_TIME_REJECTED")
    need(hmac.compare_digest(raw[228:260], pair_digest("commercial", workspace.pairs["commercial"]))
         and hmac.compare_digest(raw[260:292], pair_digest("offer-economics", workspace.pairs["offer-economics"])),
         "PRIOR_PAIR_MISMATCH")
    pairs = {"product-commercial": (raw[84:116], raw[116:140]),
             "sales-handoff": (raw[140:172], raw[172:196])}
    need(re.fullmatch(rb"wa-pc-[0-9a-f]{18}", pairs["product-commercial"][1])
         and re.fullmatch(rb"wa-sh-[0-9a-f]{18}", pairs["sales-handoff"][1]), "PAYLOAD_REJECTED")
    values = tuple(workspace.pairs.values()) + tuple(pairs.values())
    need(len({v[0] for v in values}) == 4 and len({v[1] for v in values}) == 4, "PURPOSE_COLLISION")
    return PrivateInspection(pairs)


def file_identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
            info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def safe_directory(path, *, private=False):
    need(path.is_absolute(), "PRIVATE_INPUT_REJECTED")
    for part in (path, *path.parents):
        info = part.lstat()
        need(stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode)
             and info.st_uid == OWNER_UID and not info.st_mode & 0o022, "PRIVATE_INPUT_REJECTED")
    need(not private or stat.S_IMODE(path.lstat().st_mode) == 0o700, "PRIVATE_INPUT_REJECTED")


class ProtectedInput:
    def __init__(self, path, limit, *, private_parent=False):
        self.path, self.limit, self.fd = Path(path), limit, None
        safe_directory(self.path.parent, private=private_parent)
        self.before = self.path.lstat()
        need(stat.S_ISREG(self.before.st_mode) and self.before.st_uid == OWNER_UID
             and self.before.st_nlink == 1 and stat.S_IMODE(self.before.st_mode) == 0o600
             and 0 < self.before.st_size <= limit, "PRIVATE_INPUT_REJECTED")
        self.fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            self.raw = self._read()
            self.pin = sha(self.raw)
        except BaseException:
            os.close(self.fd)
            self.fd = None
            raise
    def __repr__(self):
        return "<ProtectedInput redacted>"
    def _read(self):
        need(file_identity(os.fstat(self.fd)) == file_identity(self.before), "INPUT_CHANGED")
        os.lseek(self.fd, 0, os.SEEK_SET)
        raw = os.read(self.fd, self.limit + 1)
        need(len(raw) == self.before.st_size and file_identity(self.path.lstat())
             == file_identity(os.fstat(self.fd)) == file_identity(self.before), "INPUT_CHANGED")
        return raw
    def unchanged(self):
        safe_directory(self.path.parent)
        need(sha(self._read()) == self.pin, "INPUT_CHANGED")
    def rewind(self):
        self.unchanged()
        os.lseek(self.fd, 0, os.SEEK_SET)
    def __enter__(self):
        return self
    def __exit__(self, *args):
        os.close(self.fd)
        self.fd = None


class Quiet:
    def write(self, value):
        return len(value)
    def flush(self):
        pass


class Reader:
    def __init__(self):
        self.allowed = {}
        self.pending = self.child_pid = None
    def allow(self, argv, *, pass_fds=()):
        self.allowed[tuple(argv)] = tuple(pass_fds)
    def run(self, argv, *, data=b"", pass_fds=(), limit=MAX_STDOUT):
        args = tuple(argv)
        need(args in self.allowed and self.allowed[args] == tuple(pass_fds)
             and type(data) is bytes and len(data) <= 512 and 0 < limit <= MAX_STDOUT,
             "READ_COMMAND_REJECTED")
        process = None
        output = bytearray()
        error_count = 0
        self.pending = args
        try:
            process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, cwd="/", env=dict(CHILD_ENV), shell=False,
                close_fds=True, pass_fds=tuple(pass_fds))
            self.pending = None
            self.child_pid = process.pid
            process.stdin.write(data)
            process.stdin.close()
            deadline = time.monotonic() + COMMAND_SECONDS
            with selectors.DefaultSelector() as selector:
                for name in ("stdout", "stderr"):
                    stream = getattr(process, name)
                    os.set_blocking(stream.fileno(), False)
                    selector.register(stream, selectors.EVENT_READ, name)
                while selector.get_map():
                    need(time.monotonic() < deadline, "READ_TIMEOUT")
                    for key, _ in selector.select(min(0.1, max(0, deadline - time.monotonic()))):
                        chunk = os.read(key.fileobj.fileno(), 65536)
                        if not chunk:
                            selector.unregister(key.fileobj)
                        elif key.data == "stdout":
                            output.extend(chunk)
                        else:
                            error_count += len(chunk)
                        need(len(output) <= limit and error_count <= MAX_STDERR, "READ_OUTPUT_LIMIT")
            need(process.wait(timeout=max(0.001, deadline - time.monotonic())) == 0, "READ_COMMAND_FAILED")
            return bytes(output)
        finally:
            self.pending = None
            if process is not None:
                if process.poll() is None:
                    process.kill()
                process.wait()
                for name in ("stdin", "stdout", "stderr"):
                    stream = getattr(process, name)
                    if stream is not None and not stream.closed:
                        stream.close()
            self.child_pid = None
    @contextlib.contextmanager
    def guard(self):
        need(signal.getitimer(signal.ITIMER_REAL) == (0.0, 0.0), "EXISTING_TIMER_REJECTED")
        active = [True]
        old_bytecode, old_handler = sys.dont_write_bytecode, signal.getsignal(signal.SIGALRM)
        sys.dont_write_bytecode = True
        def expired(_signum, _frame):
            raise InspectionDeadline()
        def audit(event, args):
            if not active[0]:
                return
            if event.startswith("socket."):
                raise InspectionRejected("NETWORK_FORBIDDEN")
            if event == "subprocess.Popen":
                need(self.pending is not None and tuple(args[1]) == self.pending and args[0] == self.pending[0]
                     and args[2] == "/" and args[3] == CHILD_ENV, "PROCESS_FORBIDDEN")
            if event in {"os.system", "os.exec", "os.fork", "os.forkpty", "os.posix_spawn", "pty.spawn"}:
                raise InspectionRejected("PROCESS_FORBIDDEN")
            if event == "os.kill":
                need(args == (self.child_pid, signal.SIGKILL), "PROCESS_FORBIDDEN")
            if event == "open":
                path, mode, flags = args
                write = ((isinstance(mode, str) and any(c in mode for c in "wax+"))
                         or (isinstance(flags, int) and flags & (
                             os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)))
                # Popen wraps only its anonymous stdin pipe while pending.
                pipe = (type(path) is int and self.pending is not None
                        and stat.S_ISFIFO(os.fstat(path).st_mode))
                need(not write or pipe, "READ_ONLY_VIOLATION")
            if event in {"os.remove", "os.rename", "os.rmdir", "os.mkdir", "os.chmod", "os.chown",
                         "os.truncate", "os.link", "os.symlink", "os.utime", "os.setxattr", "os.removexattr"}:
                raise InspectionRejected("READ_ONLY_VIOLATION")
        sys.addaudithook(audit)
        signal.signal(signal.SIGALRM, expired)
        signal.setitimer(signal.ITIMER_REAL, INSPECTION_SECONDS)
        try:
            yield
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, old_handler)
            active[0] = False
            sys.dont_write_bytecode = old_bytecode


def source_commands():
    base = (GIT, "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false", "-C", str(WORKSPACE))
    return base + ("rev-parse", "HEAD"), base + ("status", "--porcelain", "--untracked-files=no")


def verify_source(reader):
    head, status = source_commands()
    reader.allow(head)
    reader.allow(status)
    need(reader.run(head, limit=128) == (MEZAN_SOURCE + "\n").encode("ascii"), "SOURCE_REJECTED")
    need(reader.run(status) == b"", "TRACKED_TREE_DIRTY")


def executable_identity(path):
    path = Path(path)
    safe_directory(path.parent)
    info = path.lstat()
    need(stat.S_ISREG(info.st_mode) and info.st_uid == OWNER_UID and info.st_nlink >= 1
         and not info.st_mode & 0o022 and info.st_mode & 0o111, "READ_COMMAND_REJECTED")
    return file_identity(info)


def decrypt_with_openssl(reader, private, public_der, ciphertext):
    private.rewind()
    descriptor = "/proc/self/fd/" + str(private.fd)
    public_args = (OPENSSL, "pkey", "-in", descriptor, "-passin", "pass:", "-pubout", "-outform", "DER")
    reader.allow(public_args, pass_fds=(private.fd,))
    derived = reader.run(public_args, pass_fds=(private.fd,), limit=551)
    need(derived == public_der, "OPENSSL_RECIPIENT_MISMATCH")
    private.rewind()
    decrypt_args = (OPENSSL, "pkeyutl", "-decrypt", "-inkey", descriptor, "-keyform", "PEM",
        "-passin", "pass:", "-pkeyopt", "rsa_padding_mode:oaep", "-pkeyopt", "rsa_oaep_md:sha256",
        "-pkeyopt", "rsa_mgf1_md:sha256", "-pkeyopt", "rsa_oaep_label:" + OAEP_LABEL.hex())
    reader.allow(decrypt_args, pass_fds=(private.fd,))
    raw = reader.run(decrypt_args, data=ciphertext, pass_fds=(private.fd,), limit=389)
    need(len(raw) == 388, "DECRYPTION_REJECTED")
    private.unchanged()
    return raw


def inspect_transfer(path, *, now=None):
    """Returns private in-memory pairs plus a safe workspace-only report."""
    path = Path(path)
    need(os.geteuid() == OWNER_UID and path.is_absolute() and path.name == TRANSFER_NAME
         and path != WORKSPACE and WORKSPACE not in path.parents, "PRIVATE_INPUT_REJECTED")
    reader = Reader()
    with reader.guard(), contextlib.redirect_stdout(Quiet()), contextlib.redirect_stderr(Quiet()), contextlib.ExitStack() as stack:
        executables = {p: executable_identity(p) for p in (GIT, OPENSSL)}
        verify_source(reader)
        request_file = stack.enter_context(ProtectedInput(REQUEST_FILE, MAX_JSON, private_parent=True))
        request = parse_json(request_file.raw)
        current = int(time.time()) if now is None else now
        expected_der = validate_request(request, current)
        public = stack.enter_context(ProtectedInput(PUBLIC_FILE, 550, private_parent=True))
        need(public.raw == expected_der, "RECIPIENT_REJECTED")
        private = stack.enter_context(ProtectedInput(PRIVATE_FILE, MAX_PEM, private_parent=True))
        env = stack.enter_context(ProtectedInput(ENV_FILE, MAX_INPUT))
        workspace = workspace_inputs(env.raw, request)
        transfer = stack.enter_context(ProtectedInput(path, MAX_JSON, private_parent=True))
        ciphertext = transfer_ciphertext(transfer.raw, request)
        plain = decrypt_with_openssl(reader, private, expected_der, ciphertext)
        value = decode_private(plain, request, workspace, now=current)
        for source in (request_file, public, private, env, transfer):
            source.unchanged()
        need(all(executable_identity(p) == stamp for p, stamp in executables.items()), "INPUT_CHANGED")
        verify_source(reader)
        report = {"schema": SCHEMA, "ok": True, "read_only": True, "workspace_only": True,
            "env_modified": False, "provider_called": False, "activation_performed": False,
            "source_verified": True, "tracked_tree_clean": True, "baseline_env_verified": True,
            "recipient_verified": True, "ciphertext_decrypted": True, "protected_inputs_unchanged": True,
            **value.report()}
        return value, report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inspect-ciphertext", required=True)
    args = parser.parse_args(argv)
    try:
        _, report = inspect_transfer(args.inspect_ciphertext)
    except BaseException as exc:
        code = (str(exc) if type(exc) is InspectionRejected and str(exc) in ERRORS
                else "INSPECTION_TIMEOUT" if isinstance(exc, InspectionDeadline) else "INSPECTION_REJECTED")
        report = {"schema": SCHEMA, "ok": False, "read_only": True, "workspace_only": True,
            "env_modified": False, "provider_called": False, "activation_performed": False,
            "stage_pair_verified": False, "live_pair_verified": False, "reason_code": code}
    raw = json.dumps(report, sort_keys=True, ensure_ascii=True, allow_nan=False)
    if len(raw.encode("ascii")) > MAX_REPORT:
        raw = json.dumps({"schema": SCHEMA, "ok": False, "read_only": True,
                          "env_modified": False, "reason_code": "READ_OUTPUT_LIMIT"})
        print(raw)
        return 1
    print(raw)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
