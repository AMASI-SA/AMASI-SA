"""Synthetic network, real protected files and existing loaded-runtime code.

Only fixture ancestor writability and expected root UID are normalized for the
nonroot executor. Real file modes/inodes, flock, fsync and exclusive creation
remain exercised. No request reaches Mezan or OVH.
"""
import ast
import contextlib
import datetime as dt
import fcntl
import hashlib
import hmac
import json
import os
from pathlib import Path
import shutil
import signal
import ssl
import stat
import tempfile
import types
import unittest
from unittest import mock

import pair267_live_host as pair


NOW = 1796865000
HERE = Path(__file__).resolve().parent
RENEWED_NOW = 1796910000
ORIGINAL = "a" * 64
ATTEMPT = "b" * 32
NEW_KEYS = {
    "product-commercial": (b"product-purpose-secret-fixture!!", b"wa-pc-0123456789abcdef01"),
    "sales-handoff": (b"handoff-purpose-secret-fixture!!", b"wa-sh-0123456789abcdef02"),
}


def iso(value):
    return dt.datetime.fromtimestamp(value, dt.timezone.utc).isoformat()


def renewed_publication(now=1796910000):
    """Synthetic renewal around the immutable, public original attestation."""
    original = json.loads((HERE / "mezan-publication-proof.json").read_bytes())
    pin = "974e16352ee2d81fb95625889e6303a35a9c00e45dd40384d5497e6094944a65"
    stdout = "95d48d3e55a7406281e39c6df6de2278a5508791bc5f118f7359430ca59af484"
    return {"schema": "amasi267_mezan_purpose_publication_v2", "origin": original["origin"],
        "publication": original, "publication_sha256": pin, "official_stdout_sha256": stdout,
        "owner_capability_verified": True, "owner_capability_observed_at": iso(now - 5),
        "revalidation": {"schema": "amasi267_mezan_readonly_revalidation_v1",
            "original_publication_sha256": pin, "original_official_stdout_sha256": stdout,
            "source_sha": original["mezan_source_sha"], "deployment_sha": original["mezan_deployment_sha"],
            "release_id": original["release_id"], "prepared_at": original["prepared_at"],
            "started_at": iso(now - 100), "completed_at": iso(now - 10),
            "boot_started_at_observations": list(original["boot_started_at_observations"]),
            "frontend_artifact_tree_sha256": "da4a2a3bcd09b40776461ffde38987db711fe9ad679dc7978bd4dd8c4a90b652",
            "frontend_checked_requests_per_round": [772, 772, 772],
            "guard_inactive_before": True, "guard_inactive_after": True,
            "guard_source_sha256": "4e56f1f60f5f79931658b8f95a0aeb2269471025ca84f7e5b651cd284806349a",
            "read_only": True, "configuration_changed": False, "publication_performed": False,
            "activation_performed": False, "ok": True}}


def publication():
    return {"schema": pair.PUBLICATION_SCHEMA, "origin": pair.ORIGIN,
        "mezan_source_sha": pair.MEZAN_SOURCE, "mezan_deployment_sha": pair.MEZAN_DEPLOYMENT,
        "release_id": pair.RELEASE_ID, "prepared_at": iso(NOW - 1200),
        "verified_at": iso(NOW - 20), "boot_started_at_observations": [iso(NOW - 600)],
        "official_verified": True, "official_checks": 3, "guard_inactive": True,
        "platform_version": "abcdef0", "platform_deployment_id": "89ccc0e2-fe3c-5319-b6f3-63daa2354e25",
        "owner_capability_verified": True, "owner_capability_observed_at": iso(NOW - 10)}


def response(status, body, headers=None):
    return pair.WireResponse(status, {"content-type": "application/json; charset=utf-8",
        "cache-control": "no-store", **(headers or {})},
        body if isinstance(body, bytes) else json.dumps(body).encode())


def health():
    return {"ok": True, "release": {"source_git_sha": pair.MEZAN_SOURCE,
        "git_sha": pair.MEZAN_SOURCE, "release_id": pair.RELEASE_ID, "protocol_version": 5,
        "verified_identity_available": True, "backend_runtime_source_verified": True,
        "release_control_source_bound": True, "critical_file_hashes_match": True,
        "frontend_build_verified": True, "boot_started_at": iso(NOW - 300)}}


class FixtureSnapshot:
    def __init__(self, directory, expected=None):
        self.directory = directory
        self.expected = expected if expected is not None else self.current()

    def current(self):
        return {"schema": "amasi267_postpurpose_private_snapshot_v1", "files": {
            p.name: {"identity": list(pair.identity(p.lstat())), "sha256": pair.sha(p.read_bytes())}
            for p in sorted(self.directory.iterdir())}}

    def assert_unchanged(self):
        if self.current() != self.expected:
            raise ValueError("PRIVATE_ERROR_DO_NOT_DISPLAY")

    def private_export(self):
        self.assert_unchanged()
        return self.expected

    def private_pair(self, scope):
        self.assert_unchanged()
        key = (self.directory / ("mezan." + scope + ".key")).read_bytes()
        key_id = (self.directory / ("mezan." + scope + ".key-id")).read_bytes()
        return bytes.fromhex(key.decode().strip()), key_id.strip()

    def __repr__(self):
        return "<FixtureSnapshot redacted>"


class FixtureFrontier:
    def __init__(self, directory):
        self.directory = directory

    def rebind_snapshot(self, state, provision_source):
        if provision_source != b"authenticated-frozen-fixture":
            raise ValueError("wrong fixture source")
        result = FixtureSnapshot(self.directory, state)
        result.assert_unchanged()
        return result


class SyntheticServer:
    """Independently authenticate request framing and distinguish invalid bodies."""
    def __init__(self, callback=None, *, keys=None):
        self.calls = []
        self.nonces = set()
        self.callback = callback
        self.good = self.bad = 0
        self.keys = NEW_KEYS if keys is None else keys

    def request(self, method, path, headers, body):
        self.calls.append((method, path, dict(headers), body))
        if self.callback is not None:
            replacement = self.callback(len(self.calls), method, path, headers, body)
            if replacement is not None:
                return replacement
        if method == "GET":
            assert path.startswith("/api/health?release_check=") and body is None
            return response(200, health())
        assert method == "POST" and body == b"{}"
        scope = next(k for k, v in pair.PATHS.items() if v == path)
        key, key_id = self.keys[scope]
        assert headers["x-amasi-key-id"] == key_id.decode()
        nonce = headers["x-amasi-nonce"]
        assert nonce not in self.nonces
        self.nonces.add(nonce)
        message = ("POST\n" + path + "\n" + headers["x-amasi-timestamp"] + "\n"
                   + nonce + "\n" + key_id.decode() + "\n"
                   + hashlib.sha256(b"{}").hexdigest()).encode("ascii")
        signature = hmac.new(key, message, hashlib.sha256).hexdigest()
        if headers["x-amasi-signature"] != signature:
            self.bad += 1
            return response(401, {"detail": "service_unauthorized"} if scope == "product-commercial"
                            else {"detail": {"code": "service_unauthorized"}})
        self.good += 1
        if scope == "sales-handoff":
            return response(400, {"detail": {"code": "invalid_sales_handoff"}})
        return response(200, {"schema": "whatsapp_product_commercial_advisory_v1",
            "request_digest": hashlib.sha256(b"{}").hexdigest(), "as_of": iso(NOW),
            "status": "unavailable", "products": []})


@contextlib.contextmanager
def fixture():
    with tempfile.TemporaryDirectory(prefix="pair267-test-", dir=Path(__file__).parent) as temporary:
        root = Path(temporary).absolute()
        root.chmod(0o700)
        source = root / "credentials"
        source.mkdir(mode=0o700)
        for index, scope in enumerate(("stage", "commercial", "offer-economics",
                                       "product-commercial", "sales-handoff")):
            key, key_id = NEW_KEYS.get(scope, (bytes([index + 1]) * 32, ("fixture-" + scope).encode()))
            for suffix, raw in ((".key", key.hex().encode() + b"\n"), (".key-id", key_id + b"\n")):
                p = source / ("mezan." + scope + suffix)
                p.write_bytes(raw)
                p.chmod(0o600)
        real_stat, real_fstat = os.stat, os.fstat
        def normalized(info, actual):
            if actual not in root.parents:
                return info
            values = {k: getattr(info, k) for k in dir(info) if k.startswith("st_")}
            values["st_mode"] &= ~0o022
            return types.SimpleNamespace(**values)
        def actual_path(path, dir_fd=None):
            if isinstance(path, int):
                return Path(os.readlink("/proc/self/fd/" + str(path)))
            if dir_fd is not None:
                return Path(os.readlink("/proc/self/fd/" + str(dir_fd))) / path
            return Path(path).absolute()
        def mock_stat(path, *, dir_fd=None, follow_symlinks=True):
            return normalized(real_stat(path, dir_fd=dir_fd, follow_symlinks=follow_symlinks),
                              actual_path(path, dir_fd))
        def mock_fstat(fd):
            return normalized(real_fstat(fd), actual_path(fd))
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(pair, "JOURNAL", root / "continuation"))
            stack.enter_context(mock.patch.object(pair, "OWNER_UID", os.geteuid()))
            stack.enter_context(mock.patch.object(os, "stat", side_effect=mock_stat))
            stack.enter_context(mock.patch.object(os, "fstat", side_effect=mock_fstat))
            stack.enter_context(mock.patch.object(pair.time, "time", return_value=NOW))
            pub = publication()
            pub_sha = pair.sha(pair.canonical(pub))
            f = types.SimpleNamespace(root=root, source=source, snapshot=FixtureSnapshot(source),
                frontier=FixtureFrontier(source), provision=b"authenticated-frozen-fixture",
                pub=pub, pub_sha=pub_sha, args=(pub, pub_sha, ORIGINAL, ATTEMPT))
            yield f


def start(f):
    result = pair.begin(f.snapshot, *f.args)
    if result["ok"] is not True:
        raise AssertionError(result)
    return result


def paired(f, server=None):
    result = pair.run_pairing(f.frontier, f.provision, *f.args, transport=server or SyntheticServer())
    if result["ok"] is not True:
        raise AssertionError(result)
    return result


def controller_fixture(f):
    """Execute the exact frozen loaded_runtime function with fake systemd/proc IO."""
    original = Path(__file__).with_name("activate267_host.py").read_bytes()
    assert pair.sha(original) == "6d91df2e1490649c5ae6b5d60eba7fa4fbab4b09806cb7ce8325363660b017df"
    tree = ast.parse(original)
    fn = next(x for x in tree.body if isinstance(x, ast.FunctionDef) and x.name == "loaded_runtime")
    bank = {"entries": [{"fixture": i} for i in range(34)]}
    bank_hash = hashlib.sha256(json.dumps(bank, sort_keys=True, separators=(",", ":"),
                                        ensure_ascii=False).encode()).hexdigest()
    runtime = json.dumps({"history_coaching": {"approved_sha256": bank_hash, "bank": bank}}).encode()
    mounted = f.root / "mounted"
    mounted.mkdir(mode=0o700)
    for src in f.source.iterdir():
        shutil.copyfile(src, mounted / src.name)
    (mounted / "runtime.json").write_bytes(runtime)
    state = {"ActiveState": "active", "MainPID": "1234", "WorkingDirectory": str(pair.RELEASE)}
    identity = {"pid": 1234, "ticks": 1000, "cwd": str(pair.RELEASE), "uid": 999}
    observed = []
    def mounted_file(pid, name):
        assert pid == 1234
        observed.append(name)
        return (mounted / name).read_bytes()
    def read(path, limit=65536):
        if path == pair.RUNTIME:
            return runtime
        return (f.source / path.name).read_bytes()
    def proc(path, limit):
        if path.name == "cmdline":
            return b"\0".join((b"/usr/bin/python3", b"-I", b"-B",
                               str(pair.TOOLS / "native_launch.py").encode(), b""))
        if path.name == "environ":
            return b"CREDENTIALS_DIRECTORY=/run/credentials/mezan-csa-agentbot.service\0"
        raise AssertionError("unexpected proc read")
    namespace = {"props": lambda *args: dict(state), "UNIT": pair.UNIT,
        "process_identity": lambda pid: dict(identity), "need": pair.need,
        "read_proc": proc, "Path": Path, "mounted_file": mounted_file,
        "read": read, "RUNTIME": pair.RUNTIME, "parse": json.loads,
        "RELEASE": pair.RELEASE, "BANK_CANONICAL": bank_hash, "sha": pair.sha, "json": json}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), "<frozen-loaded-runtime>", "exec"), namespace)
    return types.SimpleNamespace(SOURCE=pair.SOURCE, UNIT=pair.UNIT, RELEASE=pair.RELEASE,
        TOOLS=pair.TOOLS, RUNTIME=pair.RUNTIME, verify_effective_credentials=mock.Mock(),
        read=read, loaded_runtime=namespace["loaded_runtime"], mounted=mounted, observed=observed)


class PairingTests(unittest.TestCase):
    def test_fresh_renewal_preserves_expired_original_and_old_prepare_boot_floor(self):
        value = renewed_publication()
        original_raw = pair.canonical(value["publication"])
        with mock.patch.object(pair.time, "time", return_value=RENEWED_NOW):
            with self.assertRaisesRegex(pair.PairRejected, "PUBLICATION_EXPIRED"):
                pair.validate_publication(value["publication"], pair.ORIGINAL_PUBLICATION_SHA256)
            prepared = pair.validate_publication(value, pair.sha(pair.canonical(value)))
            self.assertEqual(prepared, pair.utc_timestamp(value["publication"]["prepared_at"]))
            observed = health()
            observed["release"]["boot_started_at"] = value["publication"]["boot_started_at_observations"][0]
            pair.verify_health(response(200, observed), value)
            observed["release"]["boot_started_at"] = iso(prepared - 301)
            with self.assertRaisesRegex(pair.PairRejected, "HEALTH_REJECTED"):
                pair.verify_health(response(200, observed), value)
        self.assertEqual(pair.sha(original_raw), pair.ORIGINAL_PUBLICATION_SHA256)
        self.assertEqual(pair.canonical(value["publication"]), original_raw)

    def test_renewal_strict_contract_rejects_before_creating_private_journal(self):
        changes = (
            ((), {"publication_sha256": "0" * 64}),
            ((), {"official_stdout_sha256": "0" * 64}),
            ((), {"owner_capability_verified": 1}),
            ((), {"owner_capability_observed_at": iso(RENEWED_NOW + 1)}),
            ((), {"owner_capability_observed_at": iso(RENEWED_NOW - 11)}),
            ((), {"extra": True}),
            (("publication",), {"verified_at": iso(RENEWED_NOW - 1)}),
            (("publication",), {"owner_capability_observed_at": iso(RENEWED_NOW - 1)}),
            (("revalidation",), {"schema": "wrong"}),
            (("revalidation",), {"deployment_sha": "0" * 40}),
            (("revalidation",), {"source_sha": "0" * 40}),
            (("revalidation",), {"guard_source_sha256": "0" * 64}),
            (("revalidation",), {"frontend_artifact_tree_sha256": "0" * 64}),
            (("revalidation",), {"original_publication_sha256": "0" * 64}),
            (("revalidation",), {"read_only": 1}),
            (("revalidation",), {"guard_inactive_before": False}),
            (("revalidation",), {"guard_inactive_after": False}),
            (("revalidation",), {"configuration_changed": True}),
            (("revalidation",), {"publication_performed": True}),
            (("revalidation",), {"activation_performed": True}),
            (("revalidation",), {"ok": False}),
            (("revalidation",), {"frontend_checked_requests_per_round": [772, 772]}),
            (("revalidation",), {"frontend_checked_requests_per_round": [772, True, 772]}),
            (("revalidation",), {"started_at": "2026-12-10T13:00:00+03:00"}),
            (("revalidation",), {"completed_at": iso(RENEWED_NOW - 21601)}),
            (("revalidation",), {"started_at": iso(RENEWED_NOW - 21700)}),
            (("revalidation",), {"boot_started_at_observations": []}),
            (("revalidation",), {"boot_started_at_observations": [iso(RENEWED_NOW + 400)]}),
            (("revalidation",), {"boot_started_at_observations": [iso(RENEWED_NOW - 12), iso(RENEWED_NOW - 12)]}),
            (("revalidation",), {"boot_started_at_observations": [iso(RENEWED_NOW - 11), iso(RENEWED_NOW - 12)]}),
            (("revalidation",), {"lease_mutated": False}),
        )
        for path, change in changes:
            value = renewed_publication(); target = value
            for name in path:
                target = target[name]
            target.update(change)
            with self.subTest(path=path, change=change), mock.patch.dict(globals(), {"NOW": RENEWED_NOW}), fixture() as f:
                out = pair.begin(f.snapshot, value, pair.sha(pair.canonical(value)), ORIGINAL, ATTEMPT)
                self.assertFalse(out["ok"])
                self.assertFalse(out["mezan_network_called"])
                self.assertFalse(pair.JOURNAL.exists())

    def test_renewal_six_hour_expiry_remains_exact_before_journal_creation(self):
        boundary = renewed_publication(RENEWED_NOW - 21600 + 10)
        with mock.patch.object(pair.time, "time", return_value=RENEWED_NOW):
            pair.validate_publication(boundary, pair.sha(pair.canonical(boundary)))
        for value in (renewed_publication(RENEWED_NOW - 21601), renewed_publication(RENEWED_NOW + 60)):
            with mock.patch.dict(globals(), {"NOW": RENEWED_NOW}), fixture() as f:
                out = pair.begin(f.snapshot, value, pair.sha(pair.canonical(value)), ORIGINAL, ATTEMPT)
                self.assertFalse(out["ok"])
                self.assertEqual(out["reason_code"], "PUBLICATION_EXPIRED")
                self.assertFalse(pair.JOURNAL.exists())
        with mock.patch.object(pair.time, "time", return_value=RENEWED_NOW + 1), \
             self.assertRaisesRegex(pair.PairRejected, "PUBLICATION_EXPIRED"):
            pair.validate_publication(boundary, pair.sha(pair.canonical(boundary)))

    def test_fresh_renewal_keeps_full_pair_activation_mounted_path_and_120_second_gate(self):
        for age in (120, 121):
            with self.subTest(age=age), mock.patch.dict(globals(), {"NOW": RENEWED_NOW}), fixture() as f:
                f.pub = renewed_publication(); f.pub_sha = pair.sha(pair.canonical(f.pub))
                f.args = (f.pub, f.pub_sha, ORIGINAL, ATTEMPT)
                start(f); paired(f); controller = controller_fixture(f)
                self.assertEqual(pair.MAX_PAIR_AGE, 120)
                with mock.patch.object(pair.time, "time", return_value=RENEWED_NOW + age):
                    if age == 121:
                        with self.assertRaisesRegex(pair.PairRejected, "PAIR_PROOF_EXPIRED"):
                            with pair.activation_gate(f.frontier, f.provision, controller, *f.args):
                                self.fail("stale pair reached controller")
                        self.assertFalse((pair.JOURNAL / "activation-intent.json").exists())
                    else:
                        with pair.activation_gate(f.frontier, f.provision, controller, *f.args):
                            pass
                        out = pair.verify_mounted(f.frontier, f.provision, controller, *f.args)
                        self.assertTrue(out["ok"], out)
                        self.assertTrue(out["loaded_credentials_verified"])
        self.assertEqual(str(pair.JOURNAL), "/root/amasi-ovh-setup/continuation-267-e478f145-v1")

    def test_closed_publication_receipt_required_before_creating_journal(self):
        cases = [dict(official_verified=False), dict(official_checks=True), dict(owner_capability_verified=False),
                 dict(platform_version="c35a3d6"), dict(mezan_deployment_sha="f" * 40),
                 dict(extra="unreviewed"), dict(boot_started_at_observations=[iso(NOW - 99999)])]
        for change in cases:
            with self.subTest(change=change), fixture() as f:
                pub = dict(f.pub, **change)
                out = pair.begin(f.snapshot, pub, pair.sha(pair.canonical(pub)), ORIGINAL, ATTEMPT)
                self.assertFalse(out["ok"])
                self.assertFalse(pair.JOURNAL.exists())
        with fixture() as f:
            wrong_digest = hashlib.sha256(pair.canonical(f.pub).rstrip(b"\n")).hexdigest()
            self.assertFalse(pair.begin(f.snapshot, f.pub, wrong_digest, ORIGINAL, ATTEMPT)["ok"])
            self.assertFalse(pair.JOURNAL.exists())

    def test_begin_is_exclusive_private_durable_and_contains_no_plaintext_keys(self):
        with fixture() as f:
            result = start(f)
            self.assertTrue(result["journal_created"])
            self.assertEqual(set(p.name for p in pair.JOURNAL.iterdir()), pair.BASE_FILES)
            self.assertEqual(stat.S_IMODE(pair.JOURNAL.stat().st_mode), 0o700)
            data = b"".join(p.read_bytes() for p in pair.JOURNAL.iterdir())
            for p in pair.JOURNAL.iterdir():
                self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600)
            for key, key_id in NEW_KEYS.values():
                self.assertNotIn(key.hex().encode(), data)
                self.assertNotIn(key_id, data)
            baseline = {p.name: p.read_bytes() for p in pair.JOURNAL.iterdir()}
            again = pair.begin(f.snapshot, *f.args)
            self.assertFalse(again["ok"])
            self.assertEqual(again["reason_code"], "JOURNAL_EXISTS")
            self.assertEqual(baseline, {p.name: p.read_bytes() for p in pair.JOURNAL.iterdir()})

    def test_existing_safe_0755_parent_accepts_new_private_0700_journal(self):
        with fixture() as f:
            f.root.chmod(0o755)
            result = start(f)
            self.assertTrue(result["journal_created"])
            self.assertEqual(stat.S_IMODE(f.root.stat().st_mode), 0o755)
            self.assertEqual(stat.S_IMODE(pair.JOURNAL.stat().st_mode), 0o700)
            paired(f)
            self.assertEqual(stat.S_IMODE(pair.JOURNAL.stat().st_mode), 0o700)
            self.assertTrue(all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in pair.JOURNAL.iterdir()))

    def test_writable_or_symlink_journal_parent_rejects_before_creation(self):
        for kind in ("group-writable", "other-writable", "symlink"):
            with self.subTest(kind=kind), fixture() as f, contextlib.ExitStack() as stack:
                if kind == "symlink":
                    parent = f.root / "real-parent"
                    parent.mkdir(mode=0o700)
                    alias = f.root / "redirected-parent"
                    alias.symlink_to(parent, target_is_directory=True)
                    stack.enter_context(mock.patch.object(pair, "JOURNAL", alias / "continuation"))
                else:
                    f.root.chmod(0o775 if kind == "group-writable" else 0o757)
                result = pair.begin(f.snapshot, *f.args)
                self.assertFalse(result["ok"])
                self.assertEqual(result["reason_code"], "JOURNAL_REJECTED")
                self.assertFalse(result["journal_created"])
                self.assertFalse(result["mezan_network_called"])
                self.assertFalse(pair.JOURNAL.exists())

    def test_happy_path_has_five_fixed_requests_and_independent_authentication(self):
        with fixture() as f:
            start(f)
            server = SyntheticServer()
            result = paired(f, server)
            self.assertEqual((result["checks_passed"], result["http_requests_attempted"]), (5, 5))
            self.assertTrue(result["mezan_network_called"])
            self.assertTrue(result["security_bookkeeping_may_have_occurred"])
            self.assertFalse(result["business_writes_performed"])
            self.assertEqual((server.good, server.bad, len(server.nonces)), (2, 2, 4))
            self.assertEqual([v[1] for v in server.calls[1:]], [pair.PATHS["product-commercial"]] * 2
                             + [pair.PATHS["sales-handoff"]] * 2)
            self.assertTrue(all(v[3] == b"{}" for v in server.calls[1:]))
            self.assertEqual(set(p.name for p in pair.JOURNAL.iterdir()), pair.PAIR_FILES)
            displayed = json.dumps(result)
            for key, key_id in NEW_KEYS.values():
                self.assertNotIn(key.hex(), displayed)
                self.assertNotIn(key_id.decode(), displayed)

    def test_timeout_stops_after_one_attempt_and_cannot_be_retried(self):
        with fixture() as f:
            start(f)
            def fail(*_args):
                raise TimeoutError("PRIVATE_NETWORK_ERROR")
            server = SyntheticServer(fail)
            out = pair.run_pairing(f.frontier, f.provision, *f.args, transport=server)
            self.assertFalse(out["ok"])
            self.assertEqual(len(server.calls), 1)
            self.assertTrue((pair.JOURNAL / "pair-intent.json").exists())
            self.assertTrue((pair.JOURNAL / "pair-result.json").exists())
            again = pair.run_pairing(f.frontier, f.provision, *f.args, transport=server)
            self.assertFalse(again["ok"])
            self.assertEqual(len(server.calls), 1)
            self.assertNotIn("PRIVATE_NETWORK_ERROR", json.dumps(out))

    def test_source_change_before_or_during_requests_denies_pair_proof(self):
        for during in (False, True):
            with self.subTest(during=during), fixture() as f:
                start(f)
                target = f.source / "mezan.product-commercial.key"
                if not during:
                    target.write_bytes(b"ff" * 32 + b"\n")
                def change(n, *_args):
                    if during and n == 2:
                        target.write_bytes(b"ff" * 32 + b"\n")
                server = SyntheticServer(change)
                out = pair.run_pairing(f.frontier, f.provision, *f.args, transport=server)
                self.assertFalse(out["ok"])
                self.assertEqual(out["reason_code"], "SOURCE_CREDENTIALS_CHANGED")
                self.assertEqual(len(server.calls), 2 if during else 0)

    def test_health_old_boot_bad_source_or_missing_verified_flags_stops_before_signed_posts(self):
        for change in ({"source_git_sha": "f" * 40}, {"boot_started_at": iso(NOW - 99999)},
                       {"critical_file_hashes_match": False}, {"release_control_source_bound": False}):
            with self.subTest(change=change), fixture() as f:
                start(f)
                h = health()
                h["release"].update(change)
                server = SyntheticServer(lambda *_args: response(200, h))
                out = pair.run_pairing(f.frontier, f.provision, *f.args, transport=server)
                self.assertFalse(out["ok"])
                self.assertEqual(len(server.calls), 1)
                self.assertFalse(out["security_bookkeeping_may_have_occurred"])

    def test_response_contract_rejects_redirect_html_duplicates_oversize_and_stale_advisory(self):
        cases = [response(302, {}, {"location": "https://elsewhere.invalid"}),
                 response(200, b"<html>private</html>", {"content-type": "text/html"}),
                 response(200, b'{"schema":1,"schema":2}'),
                 response(200, b"x" * (pair.MAX_RESPONSE + 1)),
                 response(200, {"schema": "whatsapp_product_commercial_advisory_v1",
                    "request_digest": pair.BODY_DIGEST, "as_of": iso(NOW - 31),
                    "status": "unavailable", "products": []}),
                 response(200, {"schema": "whatsapp_product_commercial_advisory_v1",
                    "request_digest": pair.BODY_DIGEST, "as_of": iso(NOW),
                    "status": "unavailable", "products": []}, {"cache-control": "public"})]
        for broken in cases:
            with self.subTest(broken=repr(broken)), fixture() as f:
                start(f)
                server = SyntheticServer(lambda n, *_args: broken if n == 2 else None)
                out = pair.run_pairing(f.frontier, f.provision, *f.args, transport=server)
                self.assertFalse(out["ok"])
                self.assertEqual(len(server.calls), 2)

    def test_negative_controls_must_reject_and_sales_positive_must_reach_exact_parser_error(self):
        for request_number, wrong in ((3, response(200, {})),
                                      (4, response(401, {"detail": {"code": "service_unauthorized"}})),
                                      (4, response(400, {"detail": {"code": "different"}})),
                                      (5, response(401, {"detail": "service_unauthorized"}))):
            with self.subTest(number=request_number), fixture() as f:
                start(f)
                server = SyntheticServer(lambda n, *_args: wrong if n == request_number else None)
                out = pair.run_pairing(f.frontier, f.provision, *f.args, transport=server)
                self.assertFalse(out["ok"])
                self.assertEqual(len(server.calls), request_number)

    def test_journal_lock_contention_and_unsafe_file_are_rejected_without_network(self):
        for mode in ("busy", "symlink", "hardlink", "permissions", "extra", "partial"):
            with self.subTest(mode=mode), fixture() as f:
                start(f)
                lock = None
                target = pair.JOURNAL / "begin-complete.json"
                if mode == "busy":
                    lock = (pair.JOURNAL / "lock").open("rb")
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                elif mode == "symlink":
                    target.unlink()
                    target.symlink_to(f.root / "missing")
                elif mode == "hardlink":
                    os.link(target, f.root / "copy")
                elif mode == "permissions":
                    target.chmod(0o644)
                elif mode == "extra":
                    (pair.JOURNAL / "unapproved").write_text("x")
                else:
                    target.unlink()
                server = SyntheticServer()
                try:
                    out = pair.run_pairing(f.frontier, f.provision, *f.args, transport=server)
                finally:
                    if lock is not None:
                        lock.close()
                self.assertFalse(out["ok"])
                self.assertEqual(server.calls, [])

    def test_fsync_failure_cannot_reach_any_network_and_retains_partial_attempt(self):
        with fixture() as f:
            start(f)
            server = SyntheticServer()
            with mock.patch.object(os, "fsync", side_effect=OSError("PRIVATE_FAILURE")):
                out = pair.run_pairing(f.frontier, f.provision, *f.args, transport=server)
            self.assertFalse(out["ok"])
            self.assertEqual(server.calls, [])
            self.assertTrue((pair.JOURNAL / "pair-intent.json").exists())
            self.assertNotIn("PRIVATE_FAILURE", json.dumps(out))

    def test_existing_timer_is_not_displaced(self):
        with fixture() as f:
            start(f)
            server = SyntheticServer()
            with mock.patch.object(signal, "getitimer", return_value=(60.0, 0.0)), \
                 mock.patch.object(signal, "setitimer") as timer:
                out = pair.run_pairing(f.frontier, f.provision, *f.args, transport=server)
            self.assertFalse(out["ok"])
            self.assertEqual(out["reason_code"], "EXISTING_TIMER_REJECTED")
            timer.assert_not_called()
            self.assertEqual(server.calls, [])

    def test_pair_deadline_is_redacted_and_not_retried(self):
        with fixture() as f:
            start(f)
            def expire(*_args):
                raise pair.PairDeadline()
            server = SyntheticServer(expire)
            out = pair.run_pairing(f.frontier, f.provision, *f.args, transport=server)
            self.assertFalse(out["ok"])
            self.assertEqual(out["reason_code"], "PAIR_DEADLINE")
            self.assertEqual(len(server.calls), 1)
            self.assertEqual(signal.getitimer(signal.ITIMER_REAL), (0.0, 0.0))

    def test_gate_requires_fresh_proof_and_keeps_exclusive_lock_across_original_activation(self):
        with fixture() as f:
            start(f)
            paired(f)
            controller = controller_fixture(f)
            with pair.activation_gate(f.frontier, f.provision, controller, *f.args):
                self.assertTrue((pair.JOURNAL / "activation-intent.json").exists())
                with (pair.JOURNAL / "lock").open("rb") as lock:
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertTrue((pair.JOURNAL / "activation-gate-complete.json").exists())
            with self.assertRaises(pair.PairRejected):
                with pair.activation_gate(f.frontier, f.provision, controller, *f.args):
                    self.fail("second gate allowed")
        with fixture() as f:
            start(f)
            paired(f)
            controller = controller_fixture(f)
            with mock.patch.object(pair.time, "time", return_value=NOW + 121):
                with self.assertRaisesRegex(pair.PairRejected, "PAIR_PROOF_EXPIRED"):
                    with pair.activation_gate(f.frontier, f.provision, controller, *f.args):
                        self.fail("expired gate allowed")
            self.assertFalse((pair.JOURNAL / "activation-intent.json").exists())

    def test_gate_postreturn_source_drift_does_not_mark_completed(self):
        with fixture() as f:
            start(f)
            paired(f)
            controller = controller_fixture(f)
            with self.assertRaisesRegex(pair.PairRejected, "SOURCE_CREDENTIALS_CHANGED"):
                with pair.activation_gate(f.frontier, f.provision, controller, *f.args):
                    (f.source / "mezan.sales-handoff.key").write_bytes(b"ff" * 32 + b"\n")
            self.assertFalse((pair.JOURNAL / "activation-gate-complete.json").exists())
            self.assertTrue((pair.JOURNAL / "activation-intent.json").exists())

    def test_slow_rebind_or_intent_fsync_cannot_start_controller_after_pair_expiry(self):
        for late_stage in ("rebind", "record"):
            with self.subTest(late_stage=late_stage), fixture() as f:
                start(f)
                paired(f)
                controller = controller_fixture(f)
                real_rebind = f.frontier.rebind_snapshot
                real_record = pair.Journal.record
                with mock.patch.object(pair.time, "time", return_value=NOW + 119) as clock:
                    def slow_rebind(*args):
                        value = real_rebind(*args)
                        if late_stage == "rebind":
                            clock.return_value = NOW + 121
                        return value
                    def slow_record(journal, name, value):
                        result = real_record(journal, name, value)
                        if late_stage == "record" and name == "activation-intent.json":
                            clock.return_value = NOW + 121
                        return result
                    with mock.patch.object(f.frontier, "rebind_snapshot", side_effect=slow_rebind), \
                         mock.patch.object(pair.Journal, "record", slow_record):
                        with self.assertRaisesRegex(pair.PairRejected, "PAIR_PROOF_EXPIRED"):
                            with pair.activation_gate(f.frontier, f.provision, controller, *f.args):
                                self.fail("expired proof reached controller")
                self.assertEqual((pair.JOURNAL / "activation-intent.json").exists(), late_stage == "record")
                self.assertFalse((pair.JOURNAL / "activation-gate-complete.json").exists())

    def test_gate_rejects_malformed_or_misleading_pair_intent_and_safe_receipt(self):
        cases = [("pair-intent.json", {}), ("pair-intent.json", {"maximum_requests": True}),
                 ("pair-intent.json", {"created_at_unix": NOW - 1}),
                 ("pair-result.json", {"started_at_unix": True}),
                 ("pair-result.json", {"mezan_network_called": False}),
                 ("pair-result.json", {"security_bookkeeping_may_have_occurred": False}),
                 ("pair-result.json", {"business_writes_performed": True}),
                 ("pair-result.json", {"checks_passed": True}),
                 ("pair-result.json", {"completed_at_unix": NOW - 1}),
                 ("pair-result.json", {"started_at_unix": NOW + 1})]
        for name, change in cases:
            with self.subTest(name=name, change=change), fixture() as f:
                start(f)
                paired(f)
                target = pair.JOURNAL / name
                value = json.loads(target.read_bytes())
                value = dict(value, **change) if change else {}
                target.write_bytes(pair.canonical(value))
                controller = controller_fixture(f)
                with self.assertRaisesRegex(pair.PairRejected, "JOURNAL_PHASE_REJECTED"):
                    with pair.activation_gate(f.frontier, f.provision, controller, *f.args):
                        self.fail("malformed phase evidence accepted")
                self.assertFalse((pair.JOURNAL / "activation-intent.json").exists())

    def test_mounted_rejects_malformed_activation_intent_or_gate_completion(self):
        cases = [("activation-intent.json", {}), ("activation-gate-complete.json", {}),
                 ("activation-intent.json", {"paired_at_unix": True}),
                 ("activation-intent.json", {"created_at_unix": NOW - 1}),
                 ("activation-intent.json", {"automatic_retry": True}),
                 ("activation-gate-complete.json", {"source_credentials_unchanged": False}),
                 ("activation-gate-complete.json", {"completed_at_unix": NOW - 1}),
                 ("activation-gate-complete.json", {"controller_result_not_attested": False})]
        for name, change in cases:
            with self.subTest(name=name, change=change), fixture() as f:
                start(f)
                paired(f)
                controller = controller_fixture(f)
                with pair.activation_gate(f.frontier, f.provision, controller, *f.args):
                    pass
                target = pair.JOURNAL / name
                value = json.loads(target.read_bytes())
                target.write_bytes(pair.canonical(dict(value, **change) if change else {}))
                out = pair.verify_mounted(f.frontier, f.provision, controller, *f.args)
                self.assertFalse(out["ok"])
                self.assertEqual(out["reason_code"], "JOURNAL_PHASE_REJECTED")
                self.assertFalse((pair.JOURNAL / "mounted-intent.json").exists())
                controller.verify_effective_credentials.assert_not_called()

    def test_in_process_journal_tampering_stops_requests_or_gate_completion(self):
        with fixture() as f:
            start(f)
            def tamper(n, *_args):
                if n == 1:
                    target = pair.JOURNAL / "begin-complete.json"
                    target.write_bytes(target.read_bytes())
            server = SyntheticServer(tamper)
            out = pair.run_pairing(f.frontier, f.provision, *f.args, transport=server)
            self.assertFalse(out["ok"])
            self.assertEqual(out["reason_code"], "JOURNAL_CHANGED")
            self.assertEqual(len(server.calls), 1)
            self.assertFalse((pair.JOURNAL / "pair-result.json").exists())
            self.assertFalse(pair.run_pairing(f.frontier, f.provision, *f.args, transport=server)["ok"])
            self.assertEqual(len(server.calls), 1)
        with fixture() as f:
            start(f)
            paired(f)
            controller = controller_fixture(f)
            with self.assertRaisesRegex(pair.PairRejected, "JOURNAL_CHANGED"):
                with pair.activation_gate(f.frontier, f.provision, controller, *f.args):
                    target = pair.JOURNAL / "pair-result.json"
                    target.write_bytes(target.read_bytes())
            self.assertFalse((pair.JOURNAL / "activation-gate-complete.json").exists())

    def test_real_postpurpose_private_export_and_rebind_are_used_without_exposing_keys(self):
        import test_resume267_postpurpose_host as post
        for changed in (None, "source-replaced", "provision-journal"):
            with self.subTest(changed=changed), post.fixture() as f, contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.object(pair, "JOURNAL", f.root / "continuation"))
                stack.enter_context(mock.patch.object(os, "geteuid", return_value=0))
                stack.enter_context(mock.patch.object(pair.time, "time", return_value=NOW))
                admitted, snapshot = post.invoke(f)
                self.assertTrue(admitted["ok"], admitted)
                pub = publication()
                args = (pub, pair.sha(pair.canonical(pub)), pair.sha(f.owner), ATTEMPT)
                keys = {scope: snapshot.private_pair(scope) for scope in pair.PATHS}
                started = pair.begin(snapshot, *args)
                self.assertTrue(started["ok"], started)
                if changed == "source-replaced":
                    target = f.private / "mezan.product-commercial.key"
                    replacement = f.private / "replacement"
                    replacement.write_bytes(target.read_bytes())
                    replacement.chmod(0o600)
                    replacement.replace(target)
                elif changed == "provision-journal":
                    target = f.journal / "sealed-transfer.json"
                    target.write_bytes(target.read_bytes() + b"\n")
                server = SyntheticServer(keys=keys)
                result = pair.run_pairing(post.host, post.PROVISION, *args, transport=server)
                self.assertEqual(result["ok"], changed is None, result)
                self.assertEqual(len(server.calls), 5 if changed is None else 0)
                if changed is not None:
                    self.assertEqual(result["reason_code"], "SOURCE_CREDENTIALS_CHANGED")
                displayed = json.dumps(result).encode()
                private_journal = (pair.JOURNAL / "begin.json").read_bytes()
                for key, key_id in keys.values():
                    for raw in (key, key_id, key.hex().encode()):
                        self.assertNotIn(raw, displayed)
                        self.assertNotIn(raw, private_journal)

    def test_mounted_check_executes_original_all_ten_byte_comparisons_and_detects_mismatch(self):
        for mismatch in (False, True):
            with self.subTest(mismatch=mismatch), fixture() as f:
                start(f)
                paired(f)
                controller = controller_fixture(f)
                with pair.activation_gate(f.frontier, f.provision, controller, *f.args):
                    pass
                if mismatch:
                    (controller.mounted / "mezan.sales-handoff.key").write_bytes(b"ff" * 32 + b"\n")
                out = pair.verify_mounted(f.frontier, f.provision, controller, *f.args)
                self.assertEqual(out["ok"], not mismatch)
                self.assertEqual(out["loaded_credentials_verified"], not mismatch)
                self.assertFalse(out["mezan_network_called"])
                controller.verify_effective_credentials.assert_called_once_with()
                if not mismatch:
                    self.assertEqual(len(controller.observed), 11)
                    self.assertEqual(set(controller.observed), {p.name for p in f.source.iterdir()} | {"runtime.json"})
                again = pair.verify_mounted(f.frontier, f.provision, controller, *f.args)
                self.assertFalse(again["ok"])

    def test_https_transport_is_direct_tls_validated_bounded_and_does_not_follow_redirect(self):
        class RawResponse:
            status = 302
            def getheaders(self):
                return [("Content-Type", "application/json"), ("Location", "https://attacker.invalid")]
            def read(self, amount):
                self.amount = amount
                return b"{}"
        raw = RawResponse()
        conn = mock.Mock()
        conn.getresponse.return_value = raw
        with mock.patch.dict(os.environ, {"HTTPS_PROXY": "https://attacker.invalid"}), \
             mock.patch.object(http_client := pair.http.client, "HTTPSConnection", return_value=conn) as ctor:
            value = pair.HttpsTransport().request("POST", pair.PATHS["product-commercial"], {}, b"{}")
        self.assertEqual(ctor.call_count, 1)
        args, kwargs = ctor.call_args
        self.assertEqual(args, ("mezansalla.com", 443))
        self.assertEqual(kwargs["timeout"], 10)
        self.assertTrue(kwargs["context"].check_hostname)
        self.assertEqual(kwargs["context"].verify_mode, ssl.CERT_REQUIRED)
        self.assertEqual(raw.amount, pair.MAX_RESPONSE + 1)
        self.assertEqual(value.status, 302)
        conn.request.assert_called_once()
        conn.close.assert_called_once()
        with self.assertRaises(pair.PairRejected):
            pair.response_json(value, no_store=True)

    def test_transport_errors_and_oversized_or_duplicate_headers_are_sanitized(self):
        class RawResponse:
            status = 200
            def getheaders(self):
                return self.rows
            def read(self, amount):
                return b"{}"
        for rows in ([("Content-Length", "999999")],
                     [("Content-Type", "application/json"), ("Content-Type", "text/html")]):
            raw = RawResponse()
            raw.rows = rows
            conn = mock.Mock()
            conn.getresponse.return_value = raw
            with mock.patch.object(pair.http.client, "HTTPSConnection", return_value=conn):
                with self.assertRaisesRegex(pair.PairRejected, "RESPONSE_REJECTED"):
                    pair.HttpsTransport().request("POST", pair.PATHS["sales-handoff"], {}, b"{}")
        conn = mock.Mock()
        conn.request.side_effect = TimeoutError("PRIVATE_SIGNATURE_VALUE")
        with mock.patch.object(pair.http.client, "HTTPSConnection", return_value=conn):
            with self.assertRaisesRegex(pair.PairRejected, "^TRANSPORT_FAILED$"):
                pair.HttpsTransport().request("POST", pair.PATHS["sales-handoff"], {}, b"{}")


if __name__ == "__main__":
    unittest.main()
