"""Synthetic continuation tests; no live host, HTTP, SSH, or provider calls.

The frozen pair journal implementation is exercised against temporary private
directories. Host/program authentication is substituted only at the explicit
fixture boundary. Production remains unbound without real publication proof.
"""
import contextlib
import copy
import fcntl
import io
import json
import os
from pathlib import Path
import stat
import time
import types
import unittest
from unittest import mock

import prepare267_rubyopt_host as receiver
import resume267_rubyopt_host as host
from test_prepare267_rubyopt_host import RootInfo

ROOT = Path(__file__).resolve().parent
REAL_LINEAGE = host.lineage


def binding(publication):
    return {"schema": host.BINDING_SCHEMA, "source_sha": host.SOURCE, "revision": "rubyopt-v1",
        "attempt_id": "a" * 32, "profile_sha256": host.PROFILE_SHA256,
        "controller_sha256": host.CONTROLLER_SHA256, "revision_package_sha256": host.PACKAGE_SHA256,
        "publication_sha256": host.sha(host.canonical(publication) + b"\n"), "prepare_begin_sha256": "b" * 64,
        "prepare_result_sha256": host.PREPARE_RESULT_SHA256, "original_record_sha256": "c" * 64,
        "failed_continuation_sha256": "d" * 64, "recovery_record_sha256": "e" * 64,
        "purpose_attempt_sha256": "f" * 64}


@contextlib.contextmanager
def synthetic_host():
    import tempfile
    raw_sources = {name: (ROOT / name).read_bytes() for name in receiver.DEPENDENCIES}
    _, _, diagnostic, _ = receiver.dependencies(raw_sources)
    pair = host.load_source((ROOT / "pair267_live_host.py").read_bytes(), "pair267_test.py")
    real_lstat, real_fstat, real_stat = Path.lstat, os.fstat, os.stat
    with tempfile.TemporaryDirectory(dir=ROOT) as temporary, contextlib.ExitStack() as patches:
        root = Path(temporary)
        prior = root / "original"
        prior.mkdir(mode=0o700)
        for name in ("profile", "pair", "credentials"):
            (prior / name).mkdir(mode=0o700)
        def put(path, raw):
            path.write_bytes(raw)
            path.chmod(0o600)
        for path in (prior / "stage.lock", prior / "meta.lock", prior / "capture.lock", prior / "pair/lock"):
            put(path, b"")
        put(prior / "profile/inactive-manifest.json", b"parent-profile")
        for name in ("begin.json", "begin-complete.json"):
            put(prior / "pair" / name, b"original-private-evidence")
        put(prior / "credentials/private-key", b"synthetic-private-key")
        runtime = root / "active-runtime.json"
        put(runtime, b"old-runtime")
        namespace = root / "new-continuation"
        state = {"active": False, "finalized": False, "ack": True, "interrupt": None, "calls": [], "safe": True}

        class Snapshot:
            def __init__(self):
                self.raw = (prior / "credentials/private-key").read_bytes()
            def assert_unchanged(self):
                if (prior / "credentials/private-key").read_bytes() != self.raw:
                    raise RuntimeError("private credential changed")
            def private_export(self):
                self.assert_unchanged()
                return {"schema": "amasi267_postpurpose_private_snapshot_v1", "synthetic": True}
            def private_pair(self, scope):
                self.assert_unchanged()
                return ((b"P" * 32, b"wa-pc-" + b"1" * 18) if scope == "product-commercial"
                        else (b"S" * 32, b"wa-sh-" + b"2" * 18))
        snapshot = Snapshot()
        def rebind(_state, _source):
            snapshot.assert_unchanged()
            return snapshot
        frontier = types.SimpleNamespace(rebind_snapshot=rebind)
        original = types.SimpleNamespace(PROFILE=prior / "profile", LOCK=prior / "stage.lock",
            host_guard=mock.Mock(), safe_prior_task=mock.Mock(side_effect=lambda: state["safe"] and not state["active"]))
        controller = types.SimpleNamespace(SOURCE=host.SOURCE, IMAGE=host.IMAGE, UNIT="mezan-csa-agentbot.service",
            RELEASE=root / "accepted", TOOLS=root / "new-tools", RUNTIME=runtime, JOURNAL=root / "switch",
            host_guard=mock.Mock(), verify_prepared=mock.Mock(), verify_effective_credentials=mock.Mock(),
            read=diagnostic.read_protected, loaded_runtime=mock.Mock(return_value={"loaded_readback_verified": True,
                "process_stable": True, "bank_entries": 34}), safe_prior_task=original.safe_prior_task,
            path_present=os.path.lexists)
        def stage_result(stage, ok=True, **extra):
            return {"schema": "amasi-267-owner-stage-v1", "stage": stage, "ok": ok,
                "source_sha": host.SOURCE, "image_id": host.IMAGE, "activation_performed": False,
                "safe_to_resume_old_task": False, "reason_code": stage.upper().replace("-", "_") + "_PASS", **extra}
        controller.result = stage_result
        def perform_stage(stage):
            state["calls"].append(stage)
            # Every stage executes under the wrapper locks. Capture itself must
            # remain available to the unchanged stage/backup implementation.
            for path in (prior / "stage.lock", prior / "meta.lock", prior / "pair/lock", namespace / "lock"):
                with path.open("rb") as stream:
                    try:
                        fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        pass
                    else:
                        raise AssertionError("wrapper lock absent")
            with (prior / "capture.lock").open("rb") as stream:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            if stage == "activate":
                state["active"] = True
                controller.JOURNAL.mkdir(mode=0o700)
                put(controller.JOURNAL / "candidate_start_intent.json", b"started")
                put(runtime, b"new-runtime")
                if state["interrupt"] == "activate":
                    raise KeyboardInterrupt("synthetic private interruption")
                return stage_result(stage, activation_performed=True, backup_capture_verified=True)
            if stage == "finalize":
                if not state["ack"]:
                    raise RuntimeError("NEW_OFFHOST_EXPORT_NOT_BOUND")
                state["finalized"] = True
                return stage_result(stage, activation_performed=True, offhost_export_verified=True, ingress_resumed=True)
            return stage_result(stage, safe_to_resume_old_task=True)
        controller.perform_stage = mock.Mock(side_effect=perform_stage)
        controller.main = mock.Mock(side_effect=AssertionError("must not reacquire stage locks"))
        controller.prepare = mock.Mock(side_effect=AssertionError("must not prepare again"))
        diagnostic.authenticate = mock.Mock(return_value=original)
        publication = {"verified_at": "2026-12-10T15:00:00Z", "owner_capability_observed_at": "2026-12-10T15:00:01Z",
                       "prepared_at": "2026-12-10T14:00:00Z"}
        bound = binding(publication)
        value = {"publication_sha256": bound["publication_sha256"], "profile_sha256": host.PROFILE_SHA256,
            "controller_sha256": host.CONTROLLER_SHA256, "revision_package_sha256": host.PACKAGE_SHA256,
            "prepare_result_sha256": host.PREPARE_RESULT_SHA256, "publication": publication,
            "publication_verified_at": publication["verified_at"],
            "owner_capability_observed_at": publication["owner_capability_observed_at"]}
        pair.JOURNAL, pair.TOOLS, pair.RELEASE, pair.RUNTIME = namespace / "pair", controller.TOOLS, controller.RELEASE, runtime
        pair.MEZAN_SOURCE, pair.MEZAN_DEPLOYMENT, pair.RELEASE_ID = host.MEZAN_SOURCE, host.MEZAN_DEPLOYMENT, host.MEZAN_RELEASE_ID
        pair.validate_publication = mock.Mock(return_value=host.timestamp(publication["prepared_at"]))
        pair.publication_freshness = lambda p: (p["verified_at"], p["owner_capability_observed_at"])
        class Transport:
            def __init__(self):
                self.calls = 0
            def request(self, method, path, headers, body):
                self.calls += 1
                response_headers = {"content-type": "application/json", "cache-control": "no-store"}
                if self.calls == 1:
                    response = {"ok": True, "release": {"source_git_sha": host.MEZAN_SOURCE, "git_sha": host.MEZAN_SOURCE,
                        "release_id": host.MEZAN_RELEASE_ID, "protocol_version": 5, "verified_identity_available": True,
                        "backend_runtime_source_verified": True, "release_control_source_bound": True,
                        "critical_file_hashes_match": True, "frontend_build_verified": True,
                        "boot_started_at": "2026-12-10T14:30:00Z"}}
                    status = 200
                elif self.calls == 2:
                    status, response = 200, {"schema": "whatsapp_product_commercial_advisory_v1", "request_digest": pair.BODY_DIGEST,
                        "as_of": "2026-12-10T15:01:00Z", "status": "unavailable", "products": []}
                elif self.calls == 3:
                    status, response = 401, {"detail": "service_unauthorized"}
                elif self.calls == 4:
                    status, response = 400, {"detail": {"code": "invalid_sales_handoff"}}
                else:
                    status, response = 401, {"detail": {"code": "service_unauthorized"}}
                return pair.WireResponse(status, response_headers, host.canonical(response))
        transport = Transport()
        run_pairing = pair.run_pairing
        pair.run_pairing = lambda *args: run_pairing(*args, transport=transport)
        pair.HttpsTransport = mock.Mock(side_effect=AssertionError("live HTTP forbidden"))
        context = types.SimpleNamespace(value=value, sources={"provision267_purpose_host.py": b"synthetic"},
            original_members={}, receiver=receiver, revision={}, diagnostic=diagnostic,
            preflight=types.SimpleNamespace(META_LOCK=prior / "meta.lock"), frontier=frontier,
            pair=pair, publication=publication)
        patches.enter_context(mock.patch.object(host, "contract", return_value=value))
        patches.enter_context(mock.patch.object(host, "authenticate_inputs", return_value=context))
        patches.enter_context(mock.patch.object(receiver, "new_controller", return_value=controller))
        patches.enter_context(mock.patch.object(host, "NAMESPACE", namespace))
        patches.enter_context(mock.patch.object(host, "OLD_PAIR", prior / "pair"))
        patches.enter_context(mock.patch.object(host, "PARENT_PROFILE_SHA256", host.sha(b"parent-profile")))
        def lineage(_context, _binding):
            snapshot.assert_unchanged()
            return host.original_frontier(context), snapshot
        patches.enter_context(mock.patch.object(host, "lineage", side_effect=lineage))
        patches.enter_context(mock.patch.object(Path, "lstat", lambda p, *a, **kw: RootInfo(real_lstat(p, *a, **kw))))
        patches.enter_context(mock.patch.object(os, "fstat", lambda fd: RootInfo(real_fstat(fd))))
        patches.enter_context(mock.patch.object(os, "stat", lambda *a, **kw: RootInfo(real_stat(*a, **kw))))
        patches.enter_context(mock.patch.object(os, "geteuid", return_value=0))
        patches.enter_context(mock.patch.object(host.time, "time", return_value=host.timestamp("2026-12-10T15:01:00Z")))
        yield types.SimpleNamespace(root=root, prior=prior, namespace=namespace, context=context, controller=controller,
            original=original, state=state, binding=bound, snapshot=snapshot, pair=pair, transport=transport)


def step(fixture, operation):
    return host.execute(operation, fixture.binding, {})


def through(fixture, final):
    rows = {}
    for operation in host.SEQUENCE[:host.SEQUENCE.index(final) + 1]:
        rows[operation] = step(fixture, operation)
        if not rows[operation]["ok"]:
            raise AssertionError((operation, rows[operation]))
    return rows


class ContinuationHostTests(unittest.TestCase):
    def test_unbound_contract_stops_before_authentication_and_any_dispatch(self):
        with mock.patch.object(host, "authenticate_inputs") as authenticated:
            result = host.execute("begin", {}, {})
        authenticated.assert_not_called()
        self.assertEqual(result["reason_code"], "CONTINUATION_CONTRACT_UNBOUND")
        self.assertFalse(result["controller_invoked"] or result["journal_created"])

    def test_actual_profile_or_prepare_result_binding_cannot_be_substituted(self):
        for field in ("profile_sha256", "prepare_result_sha256", "controller_sha256", "publication_sha256"):
            with self.subTest(field=field), synthetic_host() as f:
                changed = dict(f.binding, **{field: "0" * 64})
                result = host.execute("begin", changed, {})
                self.assertEqual(result["reason_code"], "BINDING_REJECTED")
                self.assertFalse(f.namespace.exists())
                f.controller.perform_stage.assert_not_called()

    def test_full_synthetic_chain_keeps_originals_and_only_dispatches_reviewed_stages(self):
        with synthetic_host() as f:
            old = {str(p): p.read_bytes() for p in f.prior.rglob("*") if p.is_file()}
            rows = through(f, "finalize")
            self.assertEqual(old, {str(p): p.read_bytes() for p in f.prior.rglob("*") if p.is_file()})
            self.assertEqual(f.state["calls"], ["capture-prior-backup", "windows-bundle", "preflight", "activate", "finalize"])
            self.assertEqual(f.transport.calls, 5)
            self.assertTrue(rows["activate"]["gate_completed"] and rows["finalize"]["gate_completed"])
            self.assertTrue(rows["mounted"]["proof"]["loaded_credentials_verified"])
            self.assertTrue(f.state["active"] and f.state["finalized"])
            self.assertFalse(rows["activate"]["activation_outcome_unknown"])
            self.assertTrue(all(row["old_records_untouched"] for row in rows.values()))
            self.assertNotIn("synthetic-private-key", json.dumps(rows))
            f.controller.main.assert_not_called()
            f.controller.prepare.assert_not_called()
            f.pair.HttpsTransport.assert_not_called()

    def test_partial_activation_is_unknown_retained_and_cannot_be_replayed(self):
        with synthetic_host() as f:
            through(f, "pair")
            f.state["interrupt"] = "activate"
            result = step(f, "activate")
            self.assertFalse(result["ok"] or result["gate_completed"])
            self.assertTrue(result["controller_invoked"] and result["activation_may_have_started"]
                            and result["activation_outcome_unknown"] and result["partial_state_retained"])
            self.assertEqual(result["reason_code"], "ACTIVATION_OUTCOME_UNKNOWN")
            retained = (f.namespace / "activate-result.json").read_bytes()
            self.assertEqual(host.parse(retained), result)
            count = f.state["calls"].count("activate")
            retry = step(f, "activate")
            self.assertFalse(retry["ok"])
            self.assertEqual(f.state["calls"].count("activate"), count)
            self.assertEqual((f.namespace / "activate-result.json").read_bytes(), retained)
            self.assertFalse(step(f, "safe-old")["safe_to_resume_old_task"])

    def test_finalize_requires_exact_successful_mounted_journal_proof(self):
        with synthetic_host() as f:
            through(f, "mounted")
            path = f.namespace / "pair/mounted-result.json"
            value = f.pair.parse(path.read_bytes())
            value["loaded_credentials_verified"] = False
            path.write_bytes(f.pair.canonical(value))
            result = step(f, "finalize")
            self.assertFalse(result["ok"] or result["controller_invoked"])
            self.assertNotIn("finalize", f.state["calls"])
            self.assertFalse(f.state["finalized"])

    def test_finalize_keeps_frozen_offhost_ack_gate_and_reports_known_failure(self):
        with synthetic_host() as f:
            through(f, "mounted")
            f.state["ack"] = False
            result = step(f, "finalize")
            self.assertFalse(result["ok"] or result["activation_outcome_unknown"])
            self.assertTrue(result["controller_invoked"] and result["gate_completed"])
            self.assertEqual(result["controller_result"]["failure_reason_code"], "NEW_OFFHOST_EXPORT_NOT_BOUND")
            self.assertFalse(f.state["finalized"])

    def test_missing_preceding_phase_or_changed_source_key_stops_before_switch(self):
        with synthetic_host() as f:
            through(f, "begin")
            self.assertFalse(step(f, "preflight")["ok"])
            f.controller.perform_stage.assert_not_called()
        with synthetic_host() as f:
            through(f, "pair")
            (f.prior / "credentials/private-key").write_bytes(b"changed-secret")
            result = step(f, "activate")
            self.assertFalse(result["ok"] or result["controller_invoked"])
            self.assertNotIn("activate", f.state["calls"])
            self.assertNotIn("changed-secret", json.dumps(result))

    def test_expired_publication_never_creates_new_journal_but_safe_old_remains_read_only(self):
        with synthetic_host() as f, mock.patch.object(host.time, "time", return_value=host.timestamp("2026-12-11T15:00:00Z")):
            result = step(f, "begin")
            self.assertEqual(result["reason_code"], "PUBLICATION_EXPIRED")
            self.assertFalse(f.namespace.exists())
            result = step(f, "safe-old")
            self.assertTrue(result["ok"] and result["safe_to_resume_old_task"])
            self.assertFalse(f.namespace.exists())
            f.controller.perform_stage.assert_not_called()
            f.state["safe"] = False
            result = step(f, "safe-old")
            self.assertFalse(result["ok"] or result["safe_to_resume_old_task"])
            self.assertEqual(result["reason_code"], "OLD_STATE_NOT_READY")

    def test_real_lineage_preserves_parent_and_credentials_without_binding_live_runtime(self):
        with synthetic_host() as f:
            stage, profile = f.root / "prepared-stage", f.root / "prepared-profile"
            stage.mkdir(mode=0o700)
            profile.mkdir(mode=0o700)
            def put(path, value):
                path.write_bytes(host.canonical(value))
                path.chmod(0o600)
            new_raw = host.canonical({"synthetic": "prepared-profile"})
            (profile / "inactive-manifest.json").write_bytes(new_raw)
            (profile / "inactive-manifest.json").chmod(0o600)
            pin = host.sha(new_raw)
            put(f.prior / "pair/begin.json", {"schema": "amasi267_pair_private_journal_v1", "source_sha": host.SOURCE,
                "original_record_sha256": f.binding["original_record_sha256"], "retry_permitted": False,
                "private_snapshot": f.snapshot.private_export()})
            f.context.original, f.context.controller = f.original, f.controller
            before = host.original_frontier(f.context)
            claim = {"schema": "amasi267_rubyopt_transition_v1", "revision_contract_sha256": host.sha(host.canonical(f.context.revision)),
                "source_sha": host.SOURCE, "parent_profile_sha256": host.PARENT_PROFILE_SHA256,
                "package_sha256": host.PACKAGE_SHA256, "controller_sha256": host.CONTROLLER_SHA256,
                "activation_requested": False, "retry_permitted": False, "original_frontier_sha256": host.sha(host.canonical(before))}
            put(stage / "transition.json", claim)
            put(stage / "complete.json", {"schema": "amasi267_rubyopt_prepare_host_v1", "source_sha": host.SOURCE,
                "profile_sha256": pin, "prepare_passed": True, "preflight_passed": True,
                "activation_requested": False, "activation_performed": False, "retry_permitted": False})
            put(stage / "prepare-complete.json", {"profile_sha256": pin})
            put(stage / "preflight-complete.json", {"profile_sha256": pin, "private_proof_sha256": "7" * 64})
            with mock.patch.object(host, "STAGE", stage), mock.patch.object(host, "PROFILE", profile), mock.patch.object(host, "PROFILE_SHA256", pin):
                observed, snapshot = REAL_LINEAGE(f.context, f.binding)
                self.assertEqual(observed, before)
                self.assertIs(snapshot, f.snapshot)
                f.controller.RUNTIME.write_bytes(b"intentional-new-active-runtime")
                self.assertEqual(REAL_LINEAGE(f.context, f.binding)[0], before)
                put(f.prior / "pair/begin-complete.json", {"changed": True})
                with self.assertRaisesRegex(host.ContinuationRejected, "ORIGINAL_FRONTIER_CHANGED"):
                    REAL_LINEAGE(f.context, f.binding)

    def test_unexpected_escape_has_no_false_no_claim_report(self):
        output = io.StringIO()
        with mock.patch.object(host, "execute", side_effect=KeyboardInterrupt("private")), contextlib.redirect_stdout(output):
            status = host.main("activate", {}, {})
        self.assertEqual(status, 2)
        self.assertEqual(output.getvalue(), "AMASI267_RUBYOPT_CONTINUATION_OUTCOME_UNKNOWN\n")

    def test_partial_intent_write_is_retained_without_dispatch_or_false_no_state(self):
        with synthetic_host() as f:
            through(f, "begin")
            real_write = f.context.receiver.write_exclusive
            def failed_write(path, raw, diagnostic):
                if path.name == "capture-prior-backup-intent.json":
                    with path.open("xb") as stream:
                        stream.write(raw[:9])
                    path.chmod(0o600)
                    raise OSError("synthetic private failure after create")
                return real_write(path, raw, diagnostic)
            with mock.patch.object(f.context.receiver, "write_exclusive", side_effect=failed_write):
                result = step(f, "capture-prior-backup")
            self.assertFalse(result["ok"] or result["controller_invoked"] or result["journal_created"])
            self.assertTrue(result["partial_state_retained"])
            path = f.namespace / "capture-prior-backup-intent.json"
            self.assertEqual(len(path.read_bytes()), 9)
            self.assertFalse((f.namespace / "capture-prior-backup-result.json").exists())
            self.assertFalse(step(f, "capture-prior-backup")["ok"])
            self.assertEqual(len(path.read_bytes()), 9)
            f.controller.perform_stage.assert_not_called()
