"""Pure parser differential and synthetic read-only observation tests."""
import contextlib
import copy
import hashlib
import io
import json
from pathlib import Path
import random
import sys
import types
import unittest
from unittest import mock
import zipfile

import inspect267_environment_host as host
import test_diagnose267_preflight_host as fixture


ROOT = Path(__file__).resolve().parent
PREFLIGHT = (ROOT / "diagnose267_preflight_host.py").read_bytes()
PREPARE = (ROOT / "diagnose267_prepare_host.py").read_bytes()
SECRET_KEY = "UNKNOWN_PRIVATE_VARIABLE_NAME"
SECRET = "private-customer-environment-value-do-not-print"


def frozen_meta():
    with zipfile.ZipFile(ROOT / "AMASI-267-Activation-Package.zip") as archive:
        plan_raw, meta_raw = archive.read("meta267_plan.py"), archive.read("meta267_host.py")
    assert hashlib.sha256(meta_raw).hexdigest() == "dab8bb26c8bfe495c55e3e5598777e3587e46f458b3793cde397163bcce8e823"
    plan = types.ModuleType("meta267_plan")
    exec(compile(plan_raw, "meta267_plan.py", "exec"), plan.__dict__)
    meta = types.ModuleType("frozen_meta267_host")
    with mock.patch.dict(sys.modules, {"meta267_plan": plan}):
        exec(compile(meta_raw, "meta267_host.py", "exec"), meta.__dict__)
    return meta


@contextlib.contextmanager
def synthetic_observation():
    with fixture.synthetic_flow() as (controller, probe, stack, new, unused_meta, root), contextlib.ExitStack() as patches:
        preflight = fixture.host
        envdir = root / "env"
        envdir.mkdir()
        envpath = envdir / "chatwoot-active.env"
        envpath.write_text("RUBYOPT=\nSAFE=" + SECRET + "\n")
        stack.OLD_CONFIG = envdir
        stack.parse_env = lambda path: dict(line.split("=", 1) for line in path.read_text().splitlines())
        controller.DOCKER = list(preflight.DOCKER)
        controller.meta_module = frozen_meta
        ruby = host.REVIEWED_RUBYOPT
        state = {"role_calls": {}, "command_calls": [], "drift_role": None, "drift_image": False}
        role_env = {
            "rails": ["RUBYOPT=", "RUBYOPT=" + ruby, SECRET_KEY + "=" + SECRET, SECRET_KEY + "=" + SECRET],
            "sidekiq": ["RUBYOPT=", "RUBYOPT=" + ruby, "SAFE=" + SECRET],
        }
        images = {
            controller.OLD_IMAGE: {"Id": controller.OLD_IMAGE, "Os": "linux", "Architecture": "amd64",
                "Config": {"Env": [SECRET_KEY + "=" + SECRET, SECRET_KEY + "=" + SECRET]}},
            controller.IMAGE: {"Id": controller.IMAGE, "Os": "linux", "Architecture": "amd64", "Config": {"Env": None}},
        }
        def inspect(name):
            role = next(role[0] for role in controller.ROLES if role[1] == name)
            count = state["role_calls"].get(role, 0) + 1
            state["role_calls"][role] = count
            row = {"Id": host.sha(name.encode()), "Name": "/" + name, "Image": controller.OLD_IMAGE,
                   "State": {"Running": True, "Pid": 100 + len(name), "StartedAt": "2026-12-10T01:02:03.000Z"},
                   "RestartCount": 0, "Config": {"Env": list(role_env[role]), "User": "1000:1000"},
                   "HostConfig": {"ReadonlyRootfs": True}, "NetworkSettings": {"Networks": {"private": {}}}, "Mounts": []}
            if count > 1 and state["drift_role"] == role:
                row["Config"]["Env"].append("PRIVATE_DRIFT=" + SECRET)
            return row
        controller.inspect = inspect
        def command(argv, **kwargs):
            assert preflight.ReadOnlyCommands().allowed(argv), argv
            assert kwargs == {}
            assert argv[:5] == list(preflight.DOCKER) + ["image", "inspect"]
            state["command_calls"].append(tuple(argv))
            row = copy.deepcopy(images[argv[-1]])
            if state["drift_image"] and len(state["command_calls"]) > 2:
                row["Config"]["Env"] = ["PRIVATE_DRIFT=" + SECRET]
            return json.dumps([row]).encode()
        controller.command = command
        patches.enter_context(mock.patch.object(host, "load_preflight", return_value=preflight))
        yield controller, probe, stack, new, root, state, images, preflight


class EnvironmentInspectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.meta = frozen_meta()

    def test_exact_dependencies_cannot_be_substituted(self):
        module = host.load_preflight(PREFLIGHT)
        self.assertEqual(module.SOURCE_SHA, host.SOURCE_SHA)
        for raw in (PREFLIGHT + b"\n", b"raise Exception('secret')"):
            with self.assertRaisesRegex(host.EnvironmentRejected, "environment_dependency_changed"):
                host.load_preflight(raw)
        with module.ReadOnlyCommands().guard():
            with self.assertRaisesRegex(module.DiagnosticRejected, "diagnostic_dependency_changed"):
                module.dependency(PREPARE + b"\n", module.Frames())

    def test_all_malformed_and_duplicate_categories_match_frozen_parser(self):
        cases = [None, {}, "A=x", [], ["A=x"] * 2049, [1], ["MISSING"], ["A=x\0"], ["\0NOSEPARATOR"],
                 ["=empty"], ["1BAD=x"], ["BAD-KEY=x"], ["A\n=x"], ["é=x"], ["Aé=x"],
                 ["A="], ["A=x=y"], ["a=x", "A=y"], ["A=x", "A=x"], ["A=x", "A=y"],
                 ["A=x", "A=x", "A=y"], ["A=x", "=bad", "A=x"], ["A=x", "B=y", None]]
        for values in cases:
            with self.subTest(values=values):
                shape = host.checked_classification(values, self.meta)
                try:
                    self.meta.environment_map(values)
                except self.meta.HostRejected:
                    self.assertFalse(shape["original_parser_accepts"])
                else:
                    self.assertTrue(shape["original_parser_accepts"])
                self.assertEqual(set(shape), set(host.SHAPE_FIELDS))
                self.assertTrue(all(type(shape[k]) is int and 0 <= shape[k] <= 2048 for k in host.SHAPE_COUNT_FIELDS))

    def test_seeded_parser_differential_and_first_rejection_index(self):
        rng = random.Random(267)
        choices = ["A=x", "A=y", "B=", "a=z", "BAD-NAME=x", "1BAD=x", "=x", "MISSING", None, 7, "C=x\0"]
        for _ in range(150):
            values = [rng.choice(choices) for _ in range(rng.randint(1, 16))]
            shape = host.checked_classification(values, self.meta)
            earliest = None
            for index in range(len(values)):
                try:
                    self.meta.environment_map(values[:index + 1])
                except self.meta.HostRejected:
                    earliest = index
                    break
            self.assertEqual(shape["first_rejection_index"], earliest)

    def test_first_equal_duplicate_does_not_hide_later_conflict(self):
        shape = host.checked_classification(["A=x", "A=x", "A=y"], self.meta)
        self.assertEqual(shape["first_rejection_index"], 1)
        self.assertEqual(shape["first_rejection_category"], "duplicate_identical")
        self.assertEqual(shape["duplicate_conflicting_groups"], 1)
        self.assertEqual(shape["duplicate_identical_groups"], 0)
        self.assertEqual(shape["duplicate_extra_entries"], 2)

    def test_oversize_and_nonlist_inputs_are_bounded_without_scanning(self):
        for value, category in ((["A=x"] * 3000, "too_many_entries"), (None, "not_list"), ([], "empty_list")):
            shape = host.checked_classification(value, self.meta)
            self.assertEqual(shape["first_rejection_category"], category)
            self.assertIsNone(shape["first_rejection_index"])
            self.assertEqual(shape["scanned_entry_count"], 0)
            self.assertLessEqual(shape["entry_count"], 2048)

    def test_provenance_never_returns_unknown_keys_values_or_value_hashes(self):
        values = [SECRET_KEY + "=" + SECRET, SECRET_KEY + "=" + SECRET, "1PRIVATE=" + SECRET]
        rows = host.provenance(values, values, list(reversed(values)), {})
        text = json.dumps(rows)
        for secret in (SECRET_KEY, SECRET, "1PRIVATE", host.sha(SECRET.encode())):
            self.assertNotIn(secret, text)
        self.assertEqual([row["label"] for row in rows], list(host.PROVENANCE_LABELS))
        other = rows[-1]
        self.assertEqual(other["problem_groups"], 2)
        self.assertEqual(other["problem_entries"], 3)
        self.assertEqual(other["invalid_key_groups"], 1)
        self.assertEqual(other["old_image_same_sequence_groups"], 2)
        self.assertEqual(other["duplicate_identical_groups"], 1)

    def test_rubyopt_construction_is_compared_without_selecting_precedence(self):
        ruby = host.REVIEWED_RUBYOPT
        cases = [(["RUBYOPT=", "RUBYOPT=" + ruby], {"RUBYOPT": ""}, True, True, True),
                 (["RUBYOPT=" + ruby] * 2, {"RUBYOPT": ruby}, True, True, True),
                 (["RUBYOPT=" + ruby], {}, True, True, True),
                 (["RUBYOPT=" + ruby] * 3, {"RUBYOPT": ruby}, True, True, False),
                 (["RUBYOPT=" + SECRET, "RUBYOPT=" + ruby], {"RUBYOPT": ""}, True, False, False),
                 ([], {"RUBYOPT": ""}, False, False, False)]
        for values, env, present, explained, sequence in cases:
            rows = host.provenance(values, [], [], env)
            row = rows[0]
            self.assertEqual(tuple(row[k] for k in host.PROVENANCE_BOOL_FIELDS), (present, explained, sequence))
            self.assertTrue(all(not r[k] for r in rows[1:] for k in host.PROVENANCE_BOOL_FIELDS))
            self.assertNotIn(SECRET, json.dumps(rows))

    def test_complete_observation_can_collect_rejected_environments_without_mutation(self):
        with synthetic_observation() as (controller, probe, stack, _, root, state, _, _):
            before = {str(path): path.read_bytes() for path in root.rglob("*") if path.is_file()}
            result = host.observe({}, PREFLIGHT, PREPARE)
            after = {str(path): path.read_bytes() for path in root.rglob("*") if path.is_file()}
            for name in ("preflight", "isolated_scan", "rehearse_meta", "owner_current", "event_counts", "execute", "write_new"):
                getattr(controller, name).assert_not_called()
            for name in ("idle", "current_native", "queue_state"):
                getattr(probe, name).assert_not_called()
        self.assertTrue(result["ok"], result)
        self.assertEqual(tuple(row["stage"] for row in result["checks"]), host.STAGES)
        self.assertEqual(tuple(row["subject"] for row in result["observations"]), host.SUBJECTS)
        self.assertEqual(tuple(row["subject"] for row in result["provenance"]), host.ROLE_SUBJECTS)
        shapes = {row["subject"]: row["shape"] for row in result["observations"]}
        self.assertFalse(shapes["rails"]["original_parser_accepts"])
        self.assertEqual(shapes["rails"]["duplicate_conflicting_groups"], 1)
        self.assertEqual(shapes["rails"]["duplicate_identical_groups"], 1)
        self.assertEqual(shapes["new_image"]["first_rejection_category"], "not_list")
        self.assertTrue(shapes["active_env_file"]["original_parser_accepts"])
        self.assertEqual(before, after)
        self.assertEqual(len(state["command_calls"]), 4)
        self.assertEqual(state["role_calls"], {"rails": 2, "sidekiq": 2})
        text = json.dumps(result)
        for secret in (SECRET_KEY, SECRET, host.sha(SECRET.encode())):
            self.assertNotIn(secret, text)
        self.assertLess(len(text), host.MAX_REPORT)

    def test_role_or_image_profile_drift_fails_collection_with_sanitized_reason(self):
        for category in ("rails", "sidekiq", "image"):
            with self.subTest(category=category), synthetic_observation() as (_, _, _, _, _, state, _, _):
                if category == "image":
                    state["drift_image"] = True
                else:
                    state["drift_role"] = category
                result = host.observe({}, PREFLIGHT, PREPARE)
            self.assertFalse(result["ok"])
            self.assertEqual(result["checks"][-1]["stage"], "stable_observation")
            self.assertEqual(result["checks"][-1]["error_code"], "environment_profile_changed")
            self.assertNotIn(SECRET, json.dumps(result))

    def test_existing_guard_blocks_accidental_write_inside_invoked_helper(self):
        with synthetic_observation() as (_, _, stack, _, root, _, _, _):
            target = root / "must-not-exist"
            stack.environment_guard.side_effect = lambda: target.write_text(SECRET)
            result = host.observe({}, PREFLIGHT, PREPARE)
            self.assertFalse(target.exists())
        self.assertFalse(result["ok"])
        self.assertEqual(result["checks"][-1]["stage"], "environment_file")
        self.assertEqual(result["checks"][-1]["error_code"], "read_only_violation")
        self.assertEqual(result["observations"], [])
        self.assertEqual(result["provenance"], [])

    def test_current_file_and_frontier_drift_are_rejected(self):
        for category in ("file", "frontier"):
            with self.subTest(category=category), synthetic_observation() as (_, _, _, _, root, _, _, preflight):
                if category == "frontier":
                    preflight.frontier.side_effect = ({"synthetic": "fixed"}, {"synthetic": "changed"})
                else:
                    diagnostic = preflight.dependency.return_value
                    original = diagnostic.read_protected
                    calls = [0]
                    def changed(path, *a, **kw):
                        raw = original(path, *a, **kw)
                        if Path(path).name == "chatwoot-active.env":
                            calls[0] += 1
                            if calls[0] > 2:
                                return raw + b"changed"
                        return raw
                    diagnostic.read_protected = changed
                result = host.observe({}, PREFLIGHT, PREPARE)
            self.assertFalse(result["ok"])
            self.assertEqual(result["checks"][-1]["error_code"],
                             "environment_frontier_changed" if category == "frontier" else "environment_file_changed")

    def test_private_parser_exception_is_not_returned_as_message(self):
        with synthetic_observation() as (controller, _, _, _, _, _, _, _):
            meta = frozen_meta()
            meta.environment_map = mock.Mock(side_effect=ValueError(SECRET))
            controller.meta_module = lambda: meta
            result = host.observe({}, PREFLIGHT, PREPARE)
        self.assertFalse(result["ok"])
        self.assertEqual(result["checks"][-1]["stage"], "classify_rails")
        self.assertEqual(result["checks"][-1]["exception_class"], "ValueError")
        self.assertEqual(result["checks"][-1]["error_code"], "unclassified_exception")
        self.assertNotIn(SECRET, json.dumps(result))

    def test_late_deadline_never_reports_collection_success(self):
        @contextlib.contextmanager
        def late_deadline(_runner):
            yield
            raise fixture.host.DiagnosticDeadline("diagnostic_time_limit")
        with synthetic_observation() as (_, _, _, _, _, _, _, preflight), mock.patch.object(
                preflight.ReadOnlyCommands, "guard", late_deadline):
            result = host.observe({}, PREFLIGHT, PREPARE)
        self.assertEqual(tuple(row["stage"] for row in result["checks"][:-1]), host.STAGES)
        self.assertFalse(result["ok"])
        self.assertEqual(result["checks"][-1]["stage"], "diagnostic_guard")

    def test_main_emits_one_json_on_dependency_failure(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = host.main({}, PREFLIGHT + b"\n", PREPARE)
        self.assertEqual(status, 1)
        self.assertEqual(len(output.getvalue().splitlines()), 1)
        result = json.loads(output.getvalue())
        self.assertEqual(result["schema"], host.SCHEMA)
        self.assertEqual(result["checks"][-1]["error_code"], "environment_dependency_changed")
        self.assertTrue(result["read_only"] and result["record_untouched"])
        self.assertFalse(result["activation_performed"] or result["provider_called"])


if __name__ == "__main__":
    unittest.main()
