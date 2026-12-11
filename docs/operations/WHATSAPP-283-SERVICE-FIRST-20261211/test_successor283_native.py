"""Offline adapter contracts using the actual accepted updater control API.

No host, Docker Engine, provider, SSH, service or credentials are accessed.
Trusted boundary callbacks below are deterministic synthetic observations.
"""
import copy
import hashlib
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

import successor283_native as native

# Explicit test-only checkout; no production environment or credentials are
# consulted. Production passes the receipt-verified top-level bundle updater.
_source_root = os.environ.get("CSA_ACCEPTED_SOURCE_ROOT")
if not _source_root:
    raise RuntimeError("test_requires_CSA_ACCEPTED_SOURCE_ROOT")
CHECKOUT = Path(_source_root)
if (not CHECKOUT.is_absolute() or not CHECKOUT.is_dir()
        or not (CHECKOUT / "deploy/persistent/agentbot_update.py").is_file()):
    raise RuntimeError("invalid_test_CSA_ACCEPTED_SOURCE_ROOT")
sys.path.insert(0, str(CHECKOUT))
from deploy.persistent import agentbot_update as update

NOW = 1800000000
CATALOG = "3340024236146750"
UPDATER = hashlib.sha256(Path(update.__file__).read_bytes()).hexdigest()
READER = "e" * 64
CANDIDATE = {"source_sha": "a" * 40, "receipt_sha256": "b" * 64,
             "image_id": "sha256:" + "c" * 64, "runtime_sha256": "d" * 64}
PRIOR = {"source_sha": "1" * 40, "receipt_sha256": "2" * 64,
         "image_id": "sha256:" + "3" * 64, "runtime_sha256": "4" * 64}
CHOICES = {"cards": True, "csat": True, "meta_cards": True, "native_cart": True}


def snapshot():
    return {"schema": update.NATIVE_SNAPSHOT_SCHEMA, "account": 1, "inbox": 2, "bot": 8,
        "link": 17, "stock_csat": False, "config": {"mezan_history_enabled": True,
        "mezan_history_inbox_id": 2, "reviewed_other": {"budget": 400, "secret": "SYNTHETIC-PRIVATE",
                                                     "وصف": "إعدادات أماسي الأصلية"}}}


def h0():
    literals = {
        "rails": ["RUBYOPT=" + native.REVIEWED_RUBYOPT, "RUBYOPT=" + native.REVIEWED_RUBYOPT,
                  "UNCHANGED=${KEEP:?missing} $$literal",
                  "MULTILINE=السطر الأول\nالسطر الثاني"],
        "sidekiq": ["UNCHANGED=worker", "MEZAN_NATIVE_CART_CATALOG_ID=123123"]}
    return {**PRIOR, "observed_at": NOW, "loaded_source_sha": PRIOR["source_sha"],
        "loaded_runtime_sha256": PRIOR["runtime_sha256"],
        "activation_sha256": "5" * 64, "profile_sha256": "6" * 64,
        "worker_files_sha256": "7" * 64, "helper_files_sha256": "8" * 64,
        "windows_task_sha256": "9" * 64,
        "containers": {name: {"id": ("5" if name == "rails" else "6") * 64,
            "image_id": PRIOR["image_id"], "profile_sha256": "7" * 64} for name in ("rails", "sidekiq")},
        "native_snapshot": snapshot(), "native_environment_literals": literals,
        "native_environment": {name: dict(row.split("=", 1) for row in rows) for name, rows in literals.items()}}


def h0_raw(value):
    # Controller contract uses UTF-8; native journal canonical form is ASCII.
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def h0_args(value):
    raw = h0_raw(value)
    return {"h0": value, "h0_raw": raw, "expected_h0_sha256": hashlib.sha256(raw).hexdigest()}


def runtime():
    return {"schema": native.RUNTIME_SCHEMA, **{k: CANDIDATE[k] for k in ("source_sha", "receipt_sha256", "image_id")},
        "updater_sha256": UPDATER, "reader_sha256": READER, "rails_container_id": "9" * 64,
        "account": 1, "inbox": 2}


def probe():
    return {"schema": native.PROBE_SCHEMA, "runtime": runtime(), "catalog_id": CATALOG,
        "channel": {"account": 1, "inbox": 2, "waba_id": "111222333", "phone_id": "444555666"},
        "binding": {"catalog_id": CATALOG, "waba_id": "111222333", "phone_id": "444555666", "checked_at": NOW}}


class NativeSuccessorTests(unittest.TestCase):
    def setUp(self):
        self.h0 = h0()
        self.now = NOW
        self.probe = Mock(return_value=probe())
        self.verify = Mock(return_value=copy.deepcopy(PRIOR))
        self.transition = self.prepare()
        self.expected = self.transition.private_sha256
        self.payload = json.loads(self.transition.private_bytes)
        self.state = {"bot": snapshot(), "runtime": runtime(), "unit": {"ActiveState": "inactive", "MainPID": "0"}}
        self.state["environment"] = native.environment_target(self.transition, update,
            expected_private_sha256=self.expected,
            current={key: copy.deepcopy(self.h0[key]) for key in native.ENV_STATE})
        self.writes = []

    def prepare(self, **changes):
        values = dict(**h0_args(self.h0), verify_predecessor=self.verify,
            probe_binding=self.probe, clock=lambda: self.now, updater_sha256=UPDATER,
            reader_sha256=READER, catalog_id=CATALOG)
        values.update(changes)
        return native.prepare_native(copy.deepcopy(CANDIDATE), copy.deepcopy(CHOICES), update, **values)

    def write(self, request, identity, api):
        self.assertIs(api, update)
        self.assertEqual(identity, self.state["runtime"])
        self.assertEqual(request["expected"], self.state["bot"])
        self.assertEqual(request["schema"], update.UNIFIED_NATIVE_PLAN_SCHEMA)
        self.writes.append(copy.deepcopy(request))
        self.state["bot"] = copy.deepcopy(request["candidate"])

    def kwargs(self, **changes):
        values = dict(expected_private_sha256=self.expected,
            read_runtime=lambda: copy.deepcopy(self.state["runtime"]),
            read_bot=lambda identity: copy.deepcopy(self.state["bot"]),
            read_environment=lambda: copy.deepcopy(self.state["environment"]),
            unit_state=lambda: copy.deepcopy(self.state["unit"]), write_bot=self.write,
            clock=lambda: self.now)
        values.update(changes)
        return values

    def test_service_first_has_no_graph_and_preserves_absent_or_existing_catalog_id(self):
        transition = native.prepare_native(CANDIDATE, native.SERVICE_FIRST, update,
            **h0_args(self.h0), verify_predecessor=self.verify, probe_binding=None,
            clock=lambda: self.now, updater_sha256=UPDATER, reader_sha256=READER, catalog_id=None)
        value = json.loads(transition.private_bytes)
        self.assertIsNone(value["catalog_probe"])
        self.assertIsNone(value["plan"]["catalog_binding"])
        self.assertIsNone(value["plan"]["catalog_binding_sha256"])
        maps = value["plan"]["after"]["environment"]
        self.assertNotIn("MEZAN_NATIVE_CART_CATALOG_ID", maps["rails"])
        self.assertEqual(maps["sidekiq"]["MEZAN_NATIVE_CART_CATALOG_ID"], "123123")
        for env in maps.values():
            for key in ("MEZAN_META_CATALOG_READ", "MEZAN_META_CATALOG_SEND",
                        "MEZAN_NATIVE_CART_INTAKE", "MEZAN_NEXT_MENU_SEND", "MEZAN_NEXT_MENU_INTAKE"):
                self.assertEqual(env[key], "0")
            self.assertEqual(env["MEZAN_NEXT_CSAT"], "1")
        expected = transition.private_sha256
        self.state["environment"] = native.environment_target(transition, update,
            expected_private_sha256=expected, current={k:copy.deepcopy(self.h0[k]) for k in native.ENV_STATE})
        self.state["bot"] = copy.deepcopy(self.h0["native_snapshot"])
        with patch.object(update, "catalog_binding", side_effect=AssertionError("no Graph binding")):
            result = native.apply_bot(transition, update, **self.kwargs(expected_private_sha256=expected))
        self.assertFalse(result["activation_performed"])
        self.assertIsNone(self.writes[-1]["catalog_binding"])
        self.now += 121
        with self.assertRaisesRegex(native.NativeBlocked, "fresh_service_first_admission_required"):
            native.admit_forward(transition, update, expected_private_sha256=expected, clock=lambda:self.now)
        native.restore_bot(transition, update, **self.kwargs(expected_private_sha256=expected))
        restored = native.environment_target(transition, update, expected_private_sha256=expected,
            current=self.state["environment"], restore=True)
        self.assertEqual(restored, {k:self.h0[k] for k in native.ENV_STATE})

    def test_service_first_rejects_probe_or_mixed_choices_before_callback(self):
        probe = Mock(side_effect=AssertionError("no Graph"))
        for choices, callback, catalog in (
            (native.SERVICE_FIRST, probe, None),
            (native.SERVICE_FIRST, None, CATALOG),
            (dict(native.SERVICE_FIRST, cards=True), None, None),
            (dict(native.SERVICE_FIRST, csat=False), None, None)):
            with self.subTest(choices=choices), self.assertRaises(native.NativeBlocked):
                native.prepare_native(CANDIDATE, choices, update, **h0_args(self.h0),
                    verify_predecessor=self.verify, probe_binding=callback, clock=lambda:self.now,
                    updater_sha256=UPDATER, reader_sha256=READER, catalog_id=catalog)
        probe.assert_not_called()

    def test_full_delta_uses_real_control_api_and_preserves_private_literals(self):
        self.verify.assert_called_once_with(self.h0)
        self.probe.assert_called_once_with(CANDIDATE)
        plan = self.payload["plan"]
        self.assertEqual(plan["before"], {"bot": snapshot(), "environment": self.h0["native_environment"]})
        self.assertTrue(all(plan["after"]["bot"]["config"][key] is True for key in update.UNIFIED_NATIVE_BOT_KEYS))
        self.assertEqual(plan["after"]["bot"]["config"]["reviewed_other"], snapshot()["config"]["reviewed_other"])
        for env in plan["after"]["environment"].values():
            self.assertTrue(all(env[key] == "1" for key in update.UNIFIED_NATIVE_ENV_KEYS))
            self.assertEqual(env["MEZAN_NATIVE_CART_CATALOG_ID"], CATALOG)
        self.assertEqual(self.state["environment"]["native_environment_literals"]["rails"][:4],
                         self.h0["native_environment_literals"]["rails"])
        with patch("subprocess.run", side_effect=AssertionError("no host command")), \
                patch("socket.getaddrinfo", side_effect=AssertionError("no network")):
            result = native.apply_bot(self.transition, update, **self.kwargs())
        self.assertEqual(len(self.writes), 1)
        self.assertEqual(result["phase"], "native_controls_applied")
        self.assertFalse(result["activation_performed"])
        for private in ("SYNTHETIC-PRIVATE", "RUBYOPT", "111222333", "444555666"):
            self.assertNotIn(private, json.dumps(result))

    def test_unknown_mixed_or_wrong_predecessor_cannot_reach_binding_probe(self):
        for invalid in (None, True, {"known": True}, dict(PRIOR, source_sha="f" * 40)):
            blocked = Mock(side_effect=AssertionError("must not read binding"))
            with self.subTest(invalid=invalid), self.assertRaises(native.NativeBlocked):
                self.prepare(verify_predecessor=lambda _: invalid, probe_binding=blocked)
            blocked.assert_not_called()
        changed = h0()
        changed["loaded_runtime_sha256"] = CANDIDATE["runtime_sha256"]
        with self.assertRaisesRegex(native.NativeBlocked, "loaded_predecessor"):
            self.prepare(**h0_args(changed))
        with self.assertRaisesRegex(native.NativeBlocked, "h0_digest"):
            self.prepare(expected_h0_sha256="0" * 64)

    def test_updater_module_and_accepted_runtime_reader_identity_are_independent(self):
        with self.assertRaisesRegex(native.NativeBlocked, "updater_changed"):
            self.prepare(updater_sha256="0" * 64)
        for key in ("source_sha", "receipt_sha256", "image_id", "reader_sha256", "updater_sha256"):
            value = probe()
            value["runtime"][key] = "wrong"
            with self.subTest(key=key), self.assertRaises(native.NativeBlocked):
                self.prepare(probe_binding=lambda _: value)

    def test_wrong_catalog_or_channel_and_future_or_old_binding_are_rejected(self):
        for change in (lambda p: p["binding"].update(catalog_id="999"),
                       lambda p: p["binding"].update(waba_id="999"),
                       lambda p: p["binding"].update(phone_id="999"),
                       lambda p: p["channel"].update(inbox=3),
                       lambda p: p["binding"].update(checked_at=NOW+1),
                       lambda p: p["binding"].update(checked_at=NOW-121),
                       lambda p: p["binding"].update(access_token="must-not-appear")):
            value = probe()
            change(value)
            with self.subTest(value=value), self.assertRaises(native.NativeBlocked):
                self.prepare(probe_binding=lambda _: value)

    def test_stale_h0_or_a_slow_probe_never_renews_the_observation(self):
        stale = h0()
        stale["observed_at"] = NOW-121
        with self.assertRaisesRegex(native.NativeBlocked, "fresh_native_h0"):
            self.prepare(**h0_args(stale))
        def delayed(_):
            self.now += 121
            return probe()
        with self.assertRaisesRegex(native.NativeBlocked, "fresh_native_h0"):
            self.prepare(probe_binding=delayed)

    def test_wrong_snapshot_nested_config_stock_or_link_blocks_without_write(self):
        original = snapshot()
        for change in (lambda s: s["config"]["reviewed_other"].update(budget=999),
                       lambda s: s.update(stock_csat=True), lambda s: s.update(link=18),
                       lambda s: s.update(bot=9), lambda s: s["config"].update(unreviewed=True)):
            self.state["bot"] = copy.deepcopy(original)
            change(self.state["bot"])
            with self.assertRaisesRegex(native.NativeBlocked, "snapshot_changed"):
                native.apply_bot(self.transition, update, **self.kwargs())
        self.assertEqual(self.writes, [])

    def test_stock_csat_already_disabled_is_a_dependency_not_a_delta(self):
        value = h0()
        value["native_snapshot"]["stock_csat"] = True
        with self.assertRaises(native.NativeBlocked):
            self.prepare(**h0_args(value))

    def test_freshness_checked_again_before_environment_and_at_bot_apply(self):
        self.now += 121
        with self.assertRaisesRegex(native.NativeBlocked, "fresh_native_catalog_binding"):
            native.admit_forward(self.transition, update, expected_private_sha256=self.expected, clock=lambda: self.now)
        with self.assertRaisesRegex(native.NativeBlocked, "fresh_native_catalog_binding"):
            native.apply_bot(self.transition, update, **self.kwargs())
        self.assertEqual(self.writes, [])
        self.now = NOW-1
        with self.assertRaisesRegex(native.NativeBlocked, "clock_reversed"):
            native.apply_bot(self.transition, update, **self.kwargs())

    def test_running_worker_or_changed_runtime_or_environment_never_writes(self):
        self.state["unit"] = {"ActiveState": "active", "MainPID": "42"}
        with self.assertRaisesRegex(native.NativeBlocked, "stopped_worker"):
            native.apply_bot(self.transition, update, **self.kwargs())
        self.state["unit"] = {"ActiveState": "inactive", "MainPID": "0"}
        self.state["runtime"]["image_id"] = PRIOR["image_id"]
        with self.assertRaisesRegex(native.NativeBlocked, "runtime_mismatch"):
            native.apply_bot(self.transition, update, **self.kwargs())
        self.state["runtime"] = runtime()
        self.state["environment"]["native_environment_literals"]["rails"][0] = "RUBYOPT=drift"
        with self.assertRaisesRegex(native.NativeBlocked, "environment_changed"):
            native.apply_bot(self.transition, update, **self.kwargs())
        self.assertEqual(self.writes, [])

    def test_lost_write_reply_or_mismatched_readback_is_unknown_without_retry(self):
        def lost(request, identity, api):
            self.write(request, identity, api)
            raise TimeoutError("SYNTHETIC-PRIVATE")
        with self.assertRaisesRegex(native.NativeOutcomeUnknown, "^native_write_outcome_unknown$"):
            native.apply_bot(self.transition, update, **self.kwargs(write_bot=lost))
        self.assertEqual(len(self.writes), 1)
        with self.assertRaisesRegex(native.NativeBlocked, "snapshot_changed"):
            native.apply_bot(self.transition, update, **self.kwargs())
        self.assertEqual(len(self.writes), 1)
        self.state["bot"] = snapshot()
        no_commit = Mock(return_value=self.payload["plan"]["after"]["bot"])
        with self.assertRaises(native.NativeOutcomeUnknown):
            native.apply_bot(self.transition, update, **self.kwargs(write_bot=no_commit))
        no_commit.assert_called_once()

    def test_restore_hours_later_needs_only_historical_integrity_and_exact_after_cas(self):
        native.apply_bot(self.transition, update, **self.kwargs())
        self.now += 7200
        self.probe.side_effect = AssertionError("Graph unavailable; restore must not call")
        restore_args = self.kwargs()
        restore_args.pop("clock")
        result = native.restore_bot(self.transition, update, **restore_args)
        self.assertEqual(result["phase"], "bot_restored_environment_pending")
        with self.assertRaisesRegex(native.NativeBlocked, "completion_readback"):
            native.verify_completed(self.transition, update, expected_private_sha256=self.expected,
                current_bot=self.state["bot"], current_environment=self.state["environment"], restored=True)
        original = native.environment_target(self.transition, update, expected_private_sha256=self.expected,
            current=self.state["environment"], restore=True)
        self.assertEqual(original, {key: self.h0[key] for key in native.ENV_STATE})
        self.assertEqual(original["native_environment_literals"]["rails"].count("RUBYOPT=" + native.REVIEWED_RUBYOPT), 2)
        self.assertNotIn("MEZAN_NEXT_CSAT", original["native_environment"]["rails"])
        self.assertEqual(original["native_environment"]["sidekiq"]["MEZAN_NATIVE_CART_CATALOG_ID"], "123123")
        result = native.verify_completed(self.transition, update, expected_private_sha256=self.expected,
            current_bot=self.state["bot"], current_environment=original, restored=True)
        self.assertEqual(result["phase"], "native_controls_restored")
        self.assertFalse(result["activation_performed"])
        self.assertEqual(self.probe.call_count, 1)

    def test_restore_rejects_journal_or_unrelated_state_drift(self):
        native.apply_bot(self.transition, update, **self.kwargs())
        with self.assertRaisesRegex(native.NativeBlocked, "journal_digest"):
            native.restore_bot(self.transition, update, **self.kwargs(expected_private_sha256="0" * 64))
        self.state["bot"]["config"]["reviewed_other"]["budget"] = 999
        with self.assertRaisesRegex(native.NativeBlocked, "snapshot_changed"):
            native.restore_bot(self.transition, update, **self.kwargs())
        self.assertEqual(len(self.writes), 1)
        changed = copy.deepcopy(self.state["environment"])
        changed["native_environment_literals"]["rails"] = changed["native_environment_literals"]["rails"][1:]
        with self.assertRaisesRegex(native.NativeBlocked, "environment_changed"):
            native.environment_target(self.transition, update, expected_private_sha256=self.expected,
                current=changed, restore=True)

    def test_duplicate_controlled_flags_and_literal_map_disagreement_fail(self):
        value = h0()
        value["native_environment_literals"]["rails"].extend(["MEZAN_NEXT_CSAT=0", "MEZAN_NEXT_CSAT=0"])
        value["native_environment"]["rails"]["MEZAN_NEXT_CSAT"] = "0"
        with self.assertRaisesRegex(native.NativeBlocked, "ambiguous_native_environment_duplicate"):
            self.prepare(**h0_args(value))
        value = h0()
        value["native_environment"]["rails"]["RUBYOPT"] = "wrong"
        with self.assertRaisesRegex(native.NativeBlocked, "literal_mismatch"):
            self.prepare(**h0_args(value))

    def test_original_utf8_h0_and_ascii_native_journal_have_separate_byte_bindings(self):
        raw = h0_raw(self.h0)
        self.assertIn("أماسي".encode("utf-8"), raw)
        self.assertNotIn("أماسي".encode("utf-8"), self.transition.private_bytes)
        self.assertEqual(self.payload["h0_raw_utf8"].encode("utf-8"), raw)
        self.assertEqual(self.payload["h0_sha256"], hashlib.sha256(raw).hexdigest())
        self.assertNotEqual(self.payload["h0_sha256"], native.digest(self.h0))
        with self.assertRaisesRegex(native.NativeBlocked, "h0_digest"):
            self.prepare(expected_h0_sha256=native.digest(self.h0))
        changed = copy.deepcopy(self.h0)
        changed["native_snapshot"]["config"]["reviewed_other"]["وصف"] = "تغيير"
        with self.assertRaisesRegex(native.NativeBlocked, "h0_content"):
            self.prepare(h0=changed)

    def test_only_two_identical_reviewed_rubyopts_may_be_duplicated(self):
        for rows in (["RUBYOPT=a", "RUBYOPT=b"], ["RUBYOPT=a"] * 2,
                     ["RUBYOPT=" + native.REVIEWED_RUBYOPT] * 3,
                     ["UNCHANGED=same", "UNCHANGED=same"]):
            value = h0()
            value["native_environment_literals"]["rails"] = rows
            value["native_environment"]["rails"] = dict(row.split("=", 1) for row in rows)
            with self.subTest(rows=rows), self.assertRaisesRegex(native.NativeBlocked, "environment_duplicate"):
                self.prepare(**h0_args(value))

    def test_environment_names_match_the_reviewed_host_contract(self):
        for key in ("BAD KEY", "1BAD", "BAD-NAME", "BAD\nNAME", "اسم"):
            value = h0()
            value["native_environment_literals"]["rails"].append(key + "=value")
            value["native_environment"]["rails"][key] = "value"
            with self.subTest(key=key), self.assertRaisesRegex(native.NativeBlocked, "environment_literal"):
                self.prepare(**h0_args(value))


if __name__ == "__main__":
    unittest.main()
