"""Synthetic private inputs; real RSA-OAEP, OpenSSL, dotenv and local git reads.

The test executor is not root. Only its UID and writable ancestor-directory
metadata are normalized for the full private-file fixture. Descendant inode,
mode, link, exclusive source, audit, decryption and no-write checks stay real.
No Mezan/OVH service, app environment or production key is accessed.
"""
import base64
import contextlib
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import signal
import socket
import stat
import struct
import subprocess
import tempfile
import types
import unittest
from unittest import mock

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

import inspect267_purpose_mezan as receiver
import provision267_purpose_host as host


ROOT = Path(__file__).resolve().parent
NOW = 1796860000
OWNER = "private-synthetic-owner"
PRIOR = {"stage": (b"1" * 32, b"fixture-stage"),
         "commercial": (b"2" * 32, b"fixture-commercial"),
         "offer-economics": (b"3" * 32, b"fixture-economics")}
NEW = {"product-commercial": (b"4" * 32, b"wa-pc-0123456789abcdef01"),
       "sales-handoff": (b"5" * 32, b"wa-sh-0123456789abcdef02")}


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def env_bytes():
    rows = ["UNRELATED_FIXTURE_SETTING=preserved"]
    for scope, name in receiver.ENV_SCOPE_NAMES.items():
        prefix = "AMASI_WHATSAPP_" + name + "_"
        key, key_id = PRIOR[scope]
        rows.extend(prefix + suffix + "=" + value for suffix, value in (
            ("ENABLED", "1"), ("OWNER_ID", OWNER), ("KEY_ID", key_id.decode()), ("KEY_HEX", key.hex())))
    return ("\n".join(rows) + "\n").encode()


def public_request(der, env=None):
    value = json.loads((ROOT / "AMASI-267-Purpose-Public-Request.json").read_bytes())
    value.update(created_at_unix=NOW - 30,
                 recipient_sha256=digest(der), public_key_der_base64=base64.b64encode(der).decode(),
                 workspace_env_sha256=digest(env or env_bytes()))
    value["owner_binding_sha256"] = digest(receiver.OWNER_DOMAIN + bytes.fromhex(value["nonce_hex"])
                                           + OWNER.encode())
    return value


@contextlib.contextmanager
def pins(request):
    with mock.patch.object(receiver, "REQUEST_SHA256", digest(receiver.canonical(request))), \
         mock.patch.object(receiver, "ENV_SHA256", request["workspace_env_sha256"]), \
         mock.patch.object(host, "REQUEST_SHA256", digest(receiver.canonical(request))):
        yield


def message(request, *, pairs=NEW, issued=NOW):
    return host.plaintext(request, issued, PRIOR, pairs)


def retag(raw, request):
    base = raw[:324]
    return base + b"".join(hmac.digest(PRIOR[scope][0], receiver.MAC_DOMAIN + scope.encode() + b"\0"
        + bytes.fromhex(digest(receiver.canonical(request))) + base, "sha256")
        for scope in receiver.PRIOR_SCOPES)


def transfer(request, ciphertext):
    return receiver.canonical({"schema": "amasi267_purpose_encrypted_transfer_v1",
        "source_sha": receiver.SOURCE, "request_sha256": digest(receiver.canonical(request)),
        "recipient_sha256": request["recipient_sha256"], "nonce_hex": request["nonce_hex"],
        "ciphertext_base64": base64.b64encode(ciphertext).decode()})


def workspace():
    return receiver.WorkspaceInputs({s: PRIOR[s] for s in receiver.PRIOR_SCOPES}, OWNER)


@contextlib.contextmanager
def file_fixture(key):
    with tempfile.TemporaryDirectory(prefix="receiver-test-", dir=ROOT) as temporary, \
         contextlib.ExitStack() as stack:
        root = Path(temporary)
        app, recipient, packet = (root / name for name in ("app", "recipient", "packet"))
        for path in (app, recipient, packet):
            path.mkdir(mode=0o700)
        (app / "backend").mkdir(mode=0o700)
        (app / "tracked-source.txt").write_bytes(b"fixture immutable source\n")
        commands = [(["init", "--quiet"]), (["add", "tracked-source.txt"]),
                    (["-c", "user.name=Fixture", "-c", "user.email=fixture.invalid@example.invalid",
                      "commit", "--quiet", "-m", "Synthetic read-only source"])]
        for args in commands:
            subprocess.run([receiver.GIT, "-C", str(app), *args], check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        commit = subprocess.check_output([receiver.GIT, "-C", str(app), "rev-parse", "HEAD"]).decode().strip()
        der = key.public_key().public_bytes(serialization.Encoding.DER,
                                           serialization.PublicFormat.SubjectPublicKeyInfo)
        request = public_request(der)
        request["mezan_source_sha"] = commit
        stack.enter_context(mock.patch.object(receiver, "MEZAN_SOURCE", commit))
        stack.enter_context(pins(request))
        ciphertext = key.public_key().encrypt(message(request), padding.OAEP(
            mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=receiver.OAEP_LABEL))
        paths = {"ENV_FILE": app / "backend/.env", "REQUEST_FILE": recipient / "request.json",
                 "PUBLIC_FILE": recipient / "recipient-public.der", "PRIVATE_FILE": recipient / "recipient-private.pem"}
        values = {"ENV_FILE": env_bytes(), "REQUEST_FILE": receiver.canonical(request), "PUBLIC_FILE": der,
                  "PRIVATE_FILE": key.private_bytes(serialization.Encoding.PEM,
                      serialization.PrivateFormat.PKCS8, serialization.NoEncryption())}
        for name, path in paths.items():
            path.write_bytes(values[name])
            path.chmod(0o600)
            stack.enter_context(mock.patch.object(receiver, name, path))
        packet_file = packet / receiver.TRANSFER_NAME
        packet_file.write_bytes(transfer(request, ciphertext))
        packet_file.chmod(0o600)
        original_lstat, original_fstat = Path.lstat, os.fstat
        def normalized(info, path):
            fields = ("st_dev", "st_ino", "st_mode", "st_uid", "st_gid", "st_nlink",
                      "st_size", "st_mtime_ns", "st_ctime_ns")
            data = {name: getattr(info, name) for name in fields}
            data["st_uid"] = 0
            if stat.S_ISDIR(data["st_mode"]) and path in root.parents:
                data["st_mode"] &= ~0o022
            return types.SimpleNamespace(**data)
        stack.enter_context(mock.patch.object(Path, "lstat", lambda path: normalized(original_lstat(path), path)))
        stack.enter_context(mock.patch.object(os, "fstat", lambda fd: normalized(original_fstat(fd),
            Path(os.readlink("/proc/self/fd/" + str(fd))))))
        stack.enter_context(mock.patch.object(os, "geteuid", return_value=0))
        stack.enter_context(mock.patch.object(receiver, "WORKSPACE", app))
        stack.enter_context(mock.patch.dict(os.environ, {}, clear=True))
        yield types.SimpleNamespace(root=root, app=app, recipient=recipient, transfer=packet_file,
                                    request=request, paths=paths, der=der)


class PrivateReceiverTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=4096)
        cls.der = cls.key.public_key().public_bytes(serialization.Encoding.DER,
                                                  serialization.PublicFormat.SubjectPublicKeyInfo)

    def setUp(self):
        self.request = public_request(self.der)

    def rejects(self, code):
        return self.assertRaisesRegex(receiver.InspectionRejected, "^" + code + "$")

    def test_real_recipient_source_and_env_request_pins(self):
        request = json.loads((ROOT / "AMASI-267-Purpose-Public-Request.json").read_bytes())
        self.assertEqual(receiver.validate_request(request, request["created_at_unix"]),
                         base64.b64decode(request["public_key_der_base64"]))
        for field in ("source_sha", "mezan_source_sha", "owner_binding_sha256", "workspace_env_sha256", "nonce_hex"):
            changed = dict(request, **{field: "0" * len(request[field])})
            with self.subTest(field=field), self.rejects("REQUEST_REJECTED"):
                receiver.validate_request(changed, request["created_at_unix"])

    def test_exact_host_framing_dual_macs_and_private_redaction(self):
        with pins(self.request):
            raw = message(self.request)
            expected_base = (b"AM267P1\0" + bytes.fromhex(receiver.SOURCE)
                + bytes.fromhex(self.request["recipient_sha256"]) + bytes.fromhex(self.request["nonce_hex"])
                + struct.pack(">Q", NOW) + b"".join(NEW[s][0] + NEW[s][1] for s in receiver.NEW_SCOPES))
            for scope in ("stage", "commercial", "offer-economics"):
                key, key_id = PRIOR[scope]
                expected_base += hashlib.sha256(b"AMASI267_PRIOR_PAIR_V1\0" + scope.encode() + b"\0"
                    + struct.pack(">H", len(key)) + key + struct.pack(">H", len(key_id)) + key_id).digest()
            expected_base += bytes.fromhex(self.request["owner_binding_sha256"])
            self.assertEqual(raw[:324], expected_base)
            self.assertEqual(raw, retag(expected_base, self.request))
            result = receiver.decode_private(raw, self.request, workspace(), now=NOW)
            self.assertEqual(result.private_pairs(), NEW)
            self.assertNotIn(OWNER, repr(workspace()) + repr(result))
            safe = json.dumps(result.report())
            for pair in (*NEW.values(), *PRIOR.values()):
                self.assertNotIn(pair[0].hex(), safe)
                self.assertNotIn(pair[1].decode(), safe)
            self.assertFalse(result.report()["stage_pair_verified"])
            self.assertFalse(result.report()["live_pair_verified"])
            result.private_pairs().clear()
            self.assertEqual(result.private_pairs(), NEW)

    def test_real_openssl_git_inspection_is_read_only_and_workspace_only(self):
        with file_fixture(self.key) as f:
            files = list(f.root.rglob("*"))
            before = {p: (p.read_bytes(), receiver.file_identity(p.lstat())) for p in files if p.is_file()}
            value, report = receiver.inspect_transfer(f.transfer, now=NOW)
            self.assertEqual(value.private_pairs(), NEW)
            self.assertTrue(report["ok"] and report["read_only"] and report["workspace_only"])
            self.assertEqual(report["origin_macs_verified"], 2)
            for name in ("env_modified", "provider_called", "activation_performed", "stage_pair_verified", "live_pair_verified"):
                self.assertIs(report[name], False)
            self.assertEqual(before, {p: (p.read_bytes(), receiver.file_identity(p.lstat())) for p in before})
            self.assertEqual(set(files), set(f.root.rglob("*")))

    def test_each_existing_key_authenticates_packet(self):
        with pins(self.request):
            raw = message(self.request)
            for offset in (324, 356):
                changed = raw[:offset] + bytes([raw[offset] ^ 1]) + raw[offset + 1:]
                with self.subTest(offset=offset), self.rejects("ORIGIN_AUTHENTICATION_FAILED"):
                    receiver.decode_private(changed, self.request, workspace(), now=NOW)
            for scope in receiver.PRIOR_SCOPES:
                values = workspace()
                values.pairs[scope] = (b"X" * 32, values.pairs[scope][1])
                with self.subTest(scope=scope), self.rejects("ORIGIN_AUTHENTICATION_FAILED"):
                    receiver.decode_private(raw, self.request, values, now=NOW)

    def test_authenticated_payload_still_rejects_wrong_source_recipient_nonce_owner_magic(self):
        with pins(self.request):
            raw = message(self.request)
            for offset in (0, 8, 28, 60, 292):
                changed = raw[:offset] + bytes([raw[offset] ^ 1]) + raw[offset + 1:]
                changed = retag(changed, self.request)
                with self.subTest(offset=offset), self.rejects("PAYLOAD_REJECTED"):
                    receiver.decode_private(changed, self.request, workspace(), now=NOW)

    def test_request_and_authenticated_payload_time_bounds(self):
        with pins(self.request):
            created = self.request["created_at_unix"]
            for now in (created - 1, created + 86401):
                with self.subTest(now=now), self.rejects("REQUEST_EXPIRED"):
                    receiver.validate_request(self.request, now)
            for issued in (created - 1, NOW + 1):
                with self.subTest(issued=issued), self.rejects("PAYLOAD_TIME_REJECTED"):
                    receiver.decode_private(message(self.request, issued=issued), self.request, workspace(), now=NOW)
            receiver.decode_private(message(self.request, issued=created + 86400), self.request,
                                    workspace(), now=created + 86400)

    def test_prior_pair_identifier_changes_rejected_even_with_valid_key_macs(self):
        with pins(self.request):
            for scope in receiver.PRIOR_SCOPES:
                values = workspace()
                values.pairs[scope] = (values.pairs[scope][0], b"different-existing-id")
                with self.subTest(scope=scope), self.rejects("PRIOR_PAIR_MISMATCH"):
                    receiver.decode_private(message(self.request), self.request, values, now=NOW)

    def test_new_pair_shapes_and_collisions_rejected(self):
        with pins(self.request):
            for key in (PRIOR["commercial"][0], PRIOR["offer-economics"][0], NEW["sales-handoff"][0]):
                pairs = dict(NEW, **{"product-commercial": (key, NEW["product-commercial"][1])})
                with self.subTest(key=key[:1]), self.rejects("PURPOSE_COLLISION"):
                    receiver.decode_private(message(self.request, pairs=pairs), self.request, workspace(), now=NOW)
            raw = message(self.request)
            raw = retag(raw[:116] + b"wa-xx-0123456789abcdef01" + raw[140:], self.request)
            with self.rejects("PAYLOAD_REJECTED"):
                receiver.decode_private(raw, self.request, workspace(), now=NOW)

    def test_transfer_rejects_unknown_duplicate_wrong_binding_and_noncanonical_ciphertext(self):
        with pins(self.request):
            good = transfer(self.request, b"C" * 512)
            self.assertEqual(receiver.transfer_ciphertext(good, self.request), b"C" * 512)
            unknown = json.loads(good)
            unknown["plaintext_key"] = "synthetic"
            with self.rejects("TRANSFER_REJECTED"):
                receiver.transfer_ciphertext(receiver.canonical(unknown), self.request)
            duplicate = good[:-1] + b',"nonce_hex":"duplicate"}'
            with self.rejects("PAYLOAD_REJECTED"):
                receiver.transfer_ciphertext(duplicate, self.request)
            for field in ("source_sha", "request_sha256", "recipient_sha256", "nonce_hex"):
                changed = json.loads(good)
                changed[field] = "0" * len(changed[field])
                with self.subTest(field=field), self.rejects("TRANSFER_REJECTED"):
                    receiver.transfer_ciphertext(receiver.canonical(changed), self.request)
            changed = json.loads(good)
            changed["ciphertext_base64"] = "!" + changed["ciphertext_base64"][1:]
            with self.rejects("TRANSFER_REJECTED"):
                receiver.transfer_ciphertext(receiver.canonical(changed), self.request)

    def test_real_dotenv_existing_pairs_and_owner_binding(self):
        with pins(self.request):
            value = receiver.workspace_inputs(env_bytes(), self.request, ambient={})
            self.assertEqual(value.owner, OWNER)
            self.assertEqual(value.pairs, workspace().pairs)
            with self.rejects("WORKSPACE_ENV_CHANGED"):
                receiver.workspace_inputs(env_bytes() + b"\n", self.request, ambient={})
            with self.rejects("AMBIENT_SCOPE_OVERRIDE"):
                receiver.workspace_inputs(env_bytes(), self.request, ambient={"AMASI_WHATSAPP_COMMERCIAL_KEY_HEX": "hidden"})

    def test_dotenv_duplicate_new_scope_interpolation_and_owner_mismatch_rejected(self):
        cases = [
            (env_bytes() + b"AMASI_WHATSAPP_COMMERCIAL_ENABLED=1\n", "ENV_DUPLICATE_SCOPE_SETTING"),
            (env_bytes() + b"AMASI_WHATSAPP_OUTCOME_ENABLED=0\n", "NEW_SCOPE_ALREADY_CONFIGURED"),
            (env_bytes().replace(b"COMMERCIAL_ENABLED=1", b"COMMERCIAL_ENABLED=${HIDDEN}"), "ENV_INTERPOLATION_REJECTED"),
            (env_bytes().replace(OWNER.encode(), b"different-owner"), "CURRENT_OWNER_MISMATCH"),
        ]
        for raw, code in cases:
            request = public_request(self.der, raw)
            with self.subTest(code=code), pins(request), self.rejects(code):
                receiver.workspace_inputs(raw, request, ambient={})

    def test_protected_file_permissions_symlink_hardlink_and_private_parent(self):
        for change in ("mode", "symlink", "hardlink", "parent"):
            with self.subTest(change=change), file_fixture(self.key) as f:
                if change == "mode":
                    f.transfer.chmod(0o644)
                elif change == "parent":
                    f.transfer.parent.chmod(0o755)
                elif change == "hardlink":
                    os.link(f.transfer, f.transfer.with_name("another-link"))
                else:
                    saved = f.transfer.with_name("saved-transfer")
                    f.transfer.rename(saved)
                    f.transfer.symlink_to(saved)
                with self.rejects("PRIVATE_INPUT_REJECTED"):
                    receiver.inspect_transfer(f.transfer, now=NOW)

    def test_protected_input_detects_replacement_and_in_place_changes(self):
        for change in ("replace", "rewrite"):
            with self.subTest(change=change), file_fixture(self.key) as f:
                with receiver.ProtectedInput(f.transfer, receiver.MAX_JSON, private_parent=True) as value:
                    if change == "replace":
                        saved = f.transfer.with_name("replacement")
                        saved.write_bytes(value.raw)
                        saved.chmod(0o600)
                        os.replace(saved, f.transfer)
                    else:
                        f.transfer.write_bytes(value.raw.replace(b"amasi267", b"amasi268"))
                    with self.rejects("INPUT_CHANGED"):
                        value.unchanged()

    def test_real_git_dirty_tree_and_source_mismatch_rejected(self):
        with file_fixture(self.key) as f:
            (f.app / "tracked-source.txt").write_bytes(b"changed\n")
            with self.rejects("TRACKED_TREE_DIRTY"):
                receiver.inspect_transfer(f.transfer, now=NOW)
        with file_fixture(self.key) as f, mock.patch.object(receiver, "MEZAN_SOURCE", "0" * 40):
            with self.rejects("SOURCE_REJECTED"):
                receiver.inspect_transfer(f.transfer, now=NOW)

    def test_real_openssl_rejects_wrong_private_recipient_and_wrong_oaep_label(self):
        second = rsa.generate_private_key(public_exponent=65537, key_size=4096)
        with file_fixture(self.key) as f:
            f.paths["PRIVATE_FILE"].write_bytes(second.private_bytes(serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
            with self.rejects("OPENSSL_RECIPIENT_MISMATCH"):
                receiver.inspect_transfer(f.transfer, now=NOW)
        with file_fixture(self.key) as f:
            wrong = self.key.public_key().encrypt(message(f.request), padding.OAEP(
                mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=b"wrong-origin"))
            f.transfer.write_bytes(transfer(f.request, wrong))
            with self.rejects("READ_COMMAND_FAILED"):
                receiver.inspect_transfer(f.transfer, now=NOW)

    def test_guard_denies_writes_network_and_unapproved_processes(self):
        reader = receiver.Reader()
        with tempfile.TemporaryDirectory(prefix="guard-test-", dir=ROOT) as temporary:
            path = Path(temporary) / "must-not-exist"
            with reader.guard():
                with self.rejects("READ_ONLY_VIOLATION"):
                    path.write_bytes(b"forbidden")
                with self.rejects("NETWORK_FORBIDDEN"):
                    socket.socket()
                with self.rejects("PROCESS_FORBIDDEN"):
                    subprocess.run(["/usr/bin/true"], env=dict(receiver.CHILD_ENV), cwd="/")
                with self.rejects("READ_COMMAND_REJECTED"):
                    reader.run(("/usr/bin/true",))
            self.assertFalse(path.exists())
            self.assertEqual(signal.getitimer(signal.ITIMER_REAL), (0.0, 0.0))

    def test_reader_bounds_output_and_timeout_without_private_stderr(self):
        for code, command, seconds in (
            ("READ_OUTPUT_LIMIT", "print('X'*10000)", 2),
            ("READ_TIMEOUT", "import time; time.sleep(2)", 0.05),
        ):
            reader = receiver.Reader()
            argv = ("/usr/bin/python3", "-I", "-B", "-c", command)
            reader.allow(argv)
            with self.subTest(code=code), mock.patch.object(receiver, "COMMAND_SECONDS", seconds), reader.guard():
                with self.rejects(code):
                    reader.run(argv, limit=128)

    def test_cli_unknown_exception_never_echoes_private_exception_text(self):
        output = io.StringIO()
        with mock.patch.object(receiver, "inspect_transfer", side_effect=ValueError("PRIVATE-KEY-DO-NOT-PRINT")), \
             contextlib.redirect_stdout(output):
            self.assertEqual(receiver.main(["--inspect-ciphertext", "/private/" + receiver.TRANSFER_NAME]), 1)
        report = json.loads(output.getvalue())
        self.assertNotIn("PRIVATE-KEY", output.getvalue())
        self.assertEqual(report["reason_code"], "INSPECTION_REJECTED")
        self.assertTrue(report["read_only"])
        self.assertFalse(report["env_modified"] or report["provider_called"] or report["activation_performed"])


if __name__ == "__main__":
    unittest.main()
