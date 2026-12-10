"""Narrow compatibility tests against the frozen #267 Meta host module.

All container/runner boundaries are synthetic. No Docker, SSH, service,
provider, database, activation, or environment-file operation is executed.
"""
import ast
import copy
import hashlib
from pathlib import Path
import random
import sys
import types
import unittest
from unittest import mock
import zipfile


ROOT = Path(__file__).resolve().parent
ORIGINAL_PIN = "dab8bb26c8bfe495c55e3e5598777e3587e46f458b3793cde397163bcce8e823"
PACKAGE_PIN = "f43430f8b96fe8c333dae7fc43d480715b0ce3d10e35bdf6feba44c2d20947bb"
REVIEWED_RUBYOPT = "-r/amasi-infra/ruby_proxy_route.rb"
CORRECTED_PATH = ROOT / "rubyopt-compat/meta267_host.py"


def modules():
    package = ROOT / "AMASI-267-Activation-Package.zip"
    assert hashlib.sha256(package.read_bytes()).hexdigest() == PACKAGE_PIN
    with zipfile.ZipFile(package) as archive:
        old_raw = archive.read("meta267_host.py")
        plan_raw = archive.read("meta267_plan.py")
        stack_raw = archive.read("host-source/fixed/activate_stack_target.py")
    assert hashlib.sha256(old_raw).hexdigest() == ORIGINAL_PIN
    plan = types.ModuleType("meta267_plan")
    exec(compile(plan_raw, "meta267_plan.py", "exec"), plan.__dict__)
    loaded = []
    with mock.patch.dict(sys.modules, {"meta267_plan": plan}):
        for name, raw in (("original_meta267_host", old_raw), ("corrected_meta267_host", CORRECTED_PATH.read_bytes())):
            module = types.ModuleType(name)
            module.__file__ = name + ".py"
            exec(compile(raw, module.__file__, "exec"), module.__dict__)
            loaded.append(module)
    stack = types.ModuleType("original_stack267")
    exec(compile(stack_raw, "activate_stack_target.py", "exec"), stack.__dict__)
    return *loaded, plan, stack, old_raw


def predecessor(module, ruby_count=2):
    # Exact observed shape: 54 entries / 53 keys with one repeated RUBYOPT.
    env = ["RAILS_ENV=production", "RUBYOPT=" + REVIEWED_RUBYOPT]
    env += ["SYNTHETIC_KEY_" + str(index) + "=synthetic-private-value" for index in range(51)]
    if ruby_count == 0:
        env.pop(1)
    elif ruby_count > 1:
        env += ["RUBYOPT=" + REVIEWED_RUBYOPT] * (ruby_count - 1)
    return {"Id": "a" * 64, "Name": "/" + module.plan.RAILS_CONTAINER, "Image": module.OLD_IMAGE,
            "State": {"Running": True, "Pid": 123, "StartedAt": "2026-12-10T01:02:03.000Z"},
            "RestartCount": 0, "Config": {"Env": env, "Hostname": "prior-host", "Image": "prior-alias",
                "Cmd": ["rails", "server"], "User": "1000:1000", "WorkingDir": "/app"},
            "HostConfig": {"NetworkMode": "amasi-cw-migration-isolated", "ReadonlyRootfs": True,
                "Memory": 1536 * 1024**2, "OomKillDisable": None, "RestartPolicy": {"Name": "unless-stopped"}}}


def candidate(module, old, *, ruby_count=None, isolated=False):
    new = copy.deepcopy(old)
    new["Id"] = "b" * 64
    new["Image"] = module.plan.IMAGE_ID
    new["Config"]["Hostname"] = "candidate-host"
    new["Config"]["Image"] = "candidate-alias"
    new["HostConfig"]["RestartPolicy"] = {"Name": "no"}
    env = [item for item in new["Config"]["Env"] if item.split("=", 1)[0] not in module.plan.ENVIRONMENT]
    if ruby_count is not None:
        env = [item for item in env if not item.startswith("RUBYOPT=")]
        env += ["RUBYOPT=" + REVIEWED_RUBYOPT] * ruby_count
    env += [key + "=" + value for key, value in module.plan.ENVIRONMENT.items()]
    new["Config"]["Env"] = env
    if isolated:
        new["HostConfig"]["NetworkMode"] = "none"
    return new


class RubyoptCompatibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.old, cls.new, cls.plan, cls.stack, cls.old_raw = modules()

    def test_source_diff_is_limited_to_three_functions_and_one_constant(self):
        changed = {"environment_map", "normalized_profile", "expected_candidate_profile"}
        def unchanged(raw, corrected):
            lines = raw.decode().splitlines(keepends=True)
            tree = ast.parse(raw)
            omit, found = set(), set()
            for node in tree.body:
                allowed = isinstance(node, ast.FunctionDef) and node.name in changed
                constant = (isinstance(node, ast.Assign) and any(isinstance(target, ast.Name)
                    and target.id == "REVIEWED_DUPLICATE_RUBYOPT" for target in node.targets))
                if allowed or (corrected and constant):
                    omit.update(range(node.lineno - 1, node.end_lineno))
                    if allowed:
                        found.add(node.name)
            self.assertEqual(found, changed)
            return "".join(line for index, line in enumerate(lines) if index not in omit)
        self.assertEqual(unchanged(self.old_raw, False), unchanged(CORRECTED_PATH.read_bytes(), True))
        self.assertEqual(self.new.REVIEWED_DUPLICATE_RUBYOPT, REVIEWED_RUBYOPT)

    def test_exact_observed_pair_is_the_only_new_duplicate_case(self):
        old_row = predecessor(self.new)
        env = old_row["Config"]["Env"]
        self.assertEqual(len(env), 54)
        with self.assertRaisesRegex(self.old.HostRejected, "environment_duplicate_or_invalid"):
            self.old.environment_map(env)
        result = self.new.environment_map(env)
        self.assertEqual(len(result), 53)
        self.assertEqual(result["RUBYOPT"], REVIEWED_RUBYOPT)
        self.assertEqual(env, old_row["Config"]["Env"])

    def test_third_conflicting_wrong_literal_and_other_duplicate_cases_still_reject(self):
        ruby = "RUBYOPT=" + REVIEWED_RUBYOPT
        bad = [[ruby] * 3, [ruby, "RUBYOPT="], ["RUBYOPT=", ruby],
               ["RUBYOPT="] * 2, ["RUBYOPT=-r/unreviewed.rb"] * 2,
               [ruby, ruby + " "], ["OTHER=x"] * 2, ["OTHER=x", "OTHER=y"], ["rubyopt=x"] * 2]
        bad += [[key + "=" + value] * 2 for key, value in self.plan.ENVIRONMENT.items()]
        for env in bad:
            with self.subTest(env=env), self.assertRaisesRegex(self.new.HostRejected, "environment_duplicate_or_invalid"):
                self.new.environment_map(env)

    def test_original_single_entry_behavior_is_preserved(self):
        for env in (["A="], ["A=x=y"], ["RUBYOPT="], ["RUBYOPT=arbitrary-single-value"],
                    ["RUBYOPT=" + REVIEWED_RUBYOPT], ["RUBYOPT=x", "rubyopt=y"], ["A=x", "a=y"]):
            self.assertEqual(self.new.environment_map(env), self.old.environment_map(env))

    def test_original_invalid_type_key_and_nul_checks_are_preserved(self):
        cases = [None, [], (), [1], ["NO_SEPARATOR"], ["=x"], ["1KEY=x"], ["BAD-KEY=x"],
                 ["RUBYOPT =" + REVIEWED_RUBYOPT], ["RUBYÖPT=x"], ["A\n=x"], ["A=x\0"],
                 ["A=x"] * 2049]
        for env in cases:
            with self.subTest(env=env):
                with self.assertRaises(self.old.HostRejected) as before:
                    self.old.environment_map(env)
                with self.assertRaises(self.new.HostRejected) as after:
                    self.new.environment_map(env)
                self.assertEqual(str(before.exception), str(after.exception))

    def test_input_bound_and_separated_pair_are_enforced(self):
        ruby = "RUBYOPT=" + REVIEWED_RUBYOPT
        env = [ruby] + ["K" + str(i) + "=v" for i in range(2046)] + [ruby]
        self.assertEqual(len(self.new.environment_map(env)), 2047)
        with self.assertRaisesRegex(self.new.HostRejected, "environment_invalid"):
            self.new.environment_map(env + ["LAST=v"])

    def test_profile_retains_every_occurrence_and_does_not_modify_input(self):
        row = predecessor(self.new)
        before = copy.deepcopy(row)
        profile = self.new.normalized_profile(row)
        self.assertEqual(set(profile), {"config", "host", "environment_occurrences"})
        self.assertEqual(set(profile["environment_occurrences"]), set(profile["config"]["Env"]))
        self.assertEqual(profile["environment_occurrences"]["RUBYOPT"], 2)
        self.assertTrue(all(count == 1 for key, count in profile["environment_occurrences"].items() if key != "RUBYOPT"))
        self.assertEqual(sum(profile["environment_occurrences"].values()), 54)
        self.assertEqual(row, before)

    def test_expected_candidate_adds_only_four_managed_counts_and_keeps_existing_counts(self):
        for existing_count in range(5):
            row = predecessor(self.new)
            row["Config"]["Env"] += [key + "=" + value for key, value in list(self.plan.ENVIRONMENT.items())[:existing_count]]
            before = self.new.normalized_profile(row)
            expected = self.new.expected_candidate_profile(row)
            self.assertEqual(expected["environment_occurrences"]["RUBYOPT"], 2)
            self.assertTrue(all(expected["environment_occurrences"][key] == 1 for key in self.plan.ENVIRONMENT))
            for key, count in before["environment_occurrences"].items():
                if key not in self.plan.ENVIRONMENT:
                    self.assertEqual(expected["environment_occurrences"][key], count)
            self.assertEqual(expected, self.new.normalized_profile(candidate(self.new, row)))

    def test_profile_comparison_detects_loss_and_addition_of_duplicate_occurrences(self):
        for old_count, new_count in ((2, 1), (1, 2), (2, 0), (0, 2)):
            for isolated in (False, True):
                old_row = predecessor(self.new, old_count)
                new_row = candidate(self.new, old_row, ruby_count=new_count, isolated=isolated)
                self.assertFalse(self.new.profiles_equal(old_row, new_row, isolated=isolated))
        for count in (0, 1, 2):
            for isolated in (False, True):
                old_row = predecessor(self.new, count)
                self.assertTrue(self.new.profiles_equal(old_row, candidate(self.new, old_row, isolated=isolated), isolated=isolated))

    def test_full_profile_environment_and_resource_drift_still_fail(self):
        old_row = predecessor(self.new)
        for change in (lambda row: row["Config"]["Env"].append("UNAPPROVED=x"),
                       lambda row: row["Config"]["Env"].__setitem__(0, "RAILS_ENV=development"),
                       lambda row: row["HostConfig"].update(Memory=1),
                       lambda row: row["Config"].update(User="0")):
            new_row = candidate(self.new, old_row)
            change(new_row)
            self.assertFalse(self.new.profiles_equal(old_row, new_row))

    def test_managed_conflict_remains_rejected(self):
        row = predecessor(self.new)
        row["Config"]["Env"].append("MEZAN_NATIVE_CART_CATALOG_ID=unreviewed")
        with self.assertRaisesRegex(self.new.HostRejected, "managed_environment_conflict"):
            self.new.expected_candidate_profile(row)

    def test_both_reviewed_create_commands_keep_all_existing_arguments(self):
        old_row = predecessor(self.new)
        for side in (False, True):
            with mock.patch.object(self.stack, "APP", self.plan.IMAGE_ID):
                args = self.stack.common_create("synthetic-candidate", "synthetic-owner", "172.30.244.4", side)
            before = list(args)
            rendered = self.new.with_meta_create_args(args, old_row["Config"]["Env"])
            offset = args.index("--entrypoint")
            additions = [part for key, value in self.plan.ENVIRONMENT.items() for part in ("--env", key + "=" + value)]
            self.assertEqual(rendered, args[:offset] + additions + args[offset:])
            self.assertEqual(args, before)
            self.assertEqual(rendered.count("RUBYOPT=" + REVIEWED_RUBYOPT), 1)
            unique_env = predecessor(self.new, 1)["Config"]["Env"]
            self.assertEqual(rendered, self.old.with_meta_create_args(args, unique_env))

    def test_checked_container_keeps_counts_for_prior_and_accepted_profiles(self):
        old_row = predecessor(self.new)
        new_row = candidate(self.new, old_row)
        for row, accepted in ((old_row, False), (new_row, True)):
            identity = self.new._checked_container(row, accepted=accepted)
            self.assertEqual(identity["profile"]["environment_occurrences"]["RUBYOPT"], 2)
            self.assertEqual(identity["profile"]["config"]["Env"]["RAILS_ENV"], "production")
            if accepted:
                self.assertTrue(all(identity["profile"]["environment_occurrences"][key] == 1 for key in self.plan.ENVIRONMENT))

    def test_runner_identity_detects_count_drift_before_and_after_mock_execution(self):
        for accepted in (False, True):
            prior = predecessor(self.new)
            row = candidate(self.new, prior) if accepted else prior
            for when in ("before", "after"):
                calls = [0]
                execute = mock.Mock(return_value=(0, b"synthetic-private-output"))
                def observe(identifier):
                    self.assertEqual(identifier, row["Id"])
                    calls[0] += 1
                    observed = copy.deepcopy(row)
                    if when == "before" or calls[0] == 2:
                        observed["Config"]["Env"].remove("RUBYOPT=" + REVIEWED_RUBYOPT)
                    return observed
                with self.assertRaisesRegex(self.new.HostRejected, "rails_identity_changed_" + when + "_operation"):
                    self.new._execute_bound(row, ("synthetic-not-executed",), b"synthetic", accepted=accepted,
                        execute=execute, observe=observe, timeout=1, limit=1024)
                if when == "before":
                    execute.assert_not_called()
                else:
                    execute.assert_called_once()

    def test_runner_accepts_unchanged_count_and_returns_same_private_output(self):
        row = predecessor(self.new)
        execute = mock.Mock(return_value=(0, b"synthetic-private-output"))
        observed = mock.Mock(side_effect=lambda _identifier: copy.deepcopy(row))
        output = self.new._execute_bound(row, ("synthetic-not-executed",), b"synthetic", accepted=False,
            execute=execute, observe=observed, timeout=1, limit=1024)
        self.assertEqual(output, (0, b"synthetic-private-output"))
        self.assertEqual(observed.call_count, 2)

    def test_candidate_start_intent_gate_is_unchanged(self):
        row = candidate(self.new, predecessor(self.new))
        execute = mock.Mock(side_effect=AssertionError("must not execute"))
        with self.assertRaisesRegex(self.new.HostRejected, "candidate_start_intent_required"):
            self.new.apply_bot_config(row, bot_id=1, expected_snapshot={}, start_intent=False,
                execute=execute, observe=mock.Mock())
        execute.assert_not_called()

    def test_generated_ruby_sources_commands_and_service_bytes_are_unchanged(self):
        calls = []
        def execute(argv, **kwargs):
            calls.append((argv, kwargs))
            return 0, b"Syntax OK\n"
        original_result = self.old.syntax_check(execute=execute)
        corrected_result = self.new.syntax_check(execute=execute)
        self.assertEqual(original_result, corrected_result)
        self.assertEqual(calls[0], calls[1])
        self.assertEqual(self.old.service_timer_content(), self.new.service_timer_content())

    def test_allowed_pair_extension_does_not_admit_other_duplicates_under_permutation(self):
        rng = random.Random(267)
        ruby = "RUBYOPT=" + REVIEWED_RUBYOPT
        for count in range(1, 30):
            env = ["K" + str(index) + "=v" for index in range(count)] + [ruby, ruby]
            rng.shuffle(env)
            result = self.new.environment_map(env)
            self.assertEqual(len(result), count + 1)
            with self.assertRaises(self.new.HostRejected):
                self.new.environment_map(env + [ruby])
            with self.assertRaises(self.new.HostRejected):
                self.new.environment_map(env + ["K0=v"])


if __name__ == "__main__":
    unittest.main()
