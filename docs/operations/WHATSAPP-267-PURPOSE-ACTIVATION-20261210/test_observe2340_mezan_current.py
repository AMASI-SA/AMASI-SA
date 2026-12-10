"""Isolated tests only; no Mezan/OVH/Emergent request or production access."""
import ast
import contextlib
import copy
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

import observe2340_mezan_current as observer

ROOT = Path(__file__).resolve().parent
FRONTEND = json.loads((ROOT / 'mezan2340-review-sources/frontend-contract.json').read_bytes())['frontend_build']


def accepted():
    return {'kind': 'test-identity', 'schema_version': 1, 'release_id': observer.RELEASE,
        'source_git_sha': observer.SOURCE, 'source_base_git_sha': observer.BASE, 'branch': observer.BRANCH,
        'protocol_version': 5, 'critical_file_hashes': {}, 'frontend_build': copy.deepcopy(FRONTEND),
        'frontend_reproducibility': {}}


class Guard:
    def __init__(self, identity):
        self.identity = identity
        self.requests, _ = observer.expected_requests(identity)
        self.health_calls = self.frontend_calls = 0
        self.bad_health = self.bad_frontend = 0
        self.boot = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    exact_json_equal = staticmethod(lambda a, b: type(a) is type(b) and a == b)
    _utc_datetime = staticmethod(lambda: datetime.now(timezone.utc))
    _aware_timestamp = staticmethod(lambda value, label: (value, datetime.fromisoformat(value)))
    _runtime_source_summaries = staticmethod(lambda value: ({'backend': 'fixed'}, {'control': 'fixed'}))
    _validated_production_origin = staticmethod(lambda value: value)
    def _health_payload(self, origin):
        self.health_calls += 1
        value = {'ok': True, 'release': {**observer.expected_health(self, self.identity),
            'git_sha': observer.SOURCE, 'boot_started_at': self.boot,
            **{key: True for key in ('verified_identity_available', 'backend_runtime_source_verified',
                'release_control_source_bound', 'critical_file_hashes_match', 'frontend_build_verified')}}}
        if self.health_calls == self.bad_health:
            value['release']['release_id'] = 'private-error-sentinel'
        return value
    def _verify_public_frontend(self, origin, expected):
        self.frontend_calls += 1
        requests = self.requests[:-1] if self.frontend_calls == self.bad_frontend else self.requests
        return {'artifact_tree_sha256': observer.TREE, 'checked_requests': requests}


class ObserverTests(unittest.TestCase):
    def test_reviewed_dependency_bytes_and_original_primitives_match(self):
        for relative, pin in observer.DEPENDENCY_SHA256.items():
            raw = (ROOT / 'mezan2340-review-sources' / Path(relative).name).read_bytes()
            self.assertEqual(hashlib.sha256(raw).hexdigest(), pin)
        guard = (ROOT / 'mezan-production-release-guard-M.py').read_bytes()
        self.assertEqual(hashlib.sha256(guard).hexdigest(), observer.GUARD_SHA)
        def functions(path):
            raw = path.read_text(); lines = raw.splitlines(keepends=True)
            return {node.name: ''.join(lines[node.lineno-1:node.end_lineno]) for node in ast.parse(raw).body
                    if isinstance(node, (ast.FunctionDef, ast.ClassDef))}
        old = functions(ROOT / 'revalidate267_mezan_readonly.py')
        new = functions(ROOT / 'observe2340_mezan_current.py')
        for name in ('ObservationBlocked', 'require', 'canonical', 'sha', 'strict_json', 'identity',
                     'directories_safe', 'read_plain', 'guard_inactive', 'existing_operation_mutex', 'git',
                     'source_snapshot', 'load_authenticated_guard', 'accepted_identity', 'expected_health'):
            self.assertEqual(new[name], old[name], name)

    def test_actual_frontend_request_list_exact_order_digest_and_count(self):
        requests, paths = observer.expected_requests(accepted())
        self.assertEqual(len(requests), 772)
        self.assertEqual(len(set(requests)), 772)
        self.assertEqual(observer.sha(observer.canonical(requests)), observer.REQUESTS_SHA)
        self.assertIn('/api/health', paths)
        changed = accepted(); changed['frontend_build']['public_files'].reverse()
        with self.assertRaisesRegex(observer.ObservationBlocked, 'REVIEWED_REQUEST_LIST_REJECTED'):
            observer.expected_requests(changed)

    def test_three_full_rounds_repeat_boot_honestly_without_history(self):
        identity = accepted(); guard = Guard(identity); report = observer.new_report(observer.utc_now())
        unchanged = mock.Mock(); progress = mock.Mock()
        with mock.patch.object(observer.time, 'sleep') as sleep:
            observer.rounds(guard, identity, report, unchanged, guard.requests, progress)
        self.assertEqual((guard.health_calls, guard.frontend_calls), (3, 3))
        self.assertEqual(report['checks'], 3)
        self.assertEqual(report['frontend_checked_requests_per_round'], [772, 772, 772])
        self.assertEqual(report['boot_started_at_observations'], [guard.boot])
        self.assertEqual([r['index'] for r in report['rounds']], [1, 2, 3])
        self.assertEqual(unchanged.call_count, 6)
        self.assertEqual(sleep.call_args_list, [mock.call(2), mock.call(2)])
        self.assertFalse(report['historical_verifier_stdout_available'])
        self.assertIsNone(report['historical_verification_completed_at'])
        self.assertIsNone(report['historical_verifier_exit_code'])
        self.assertEqual(set(report), observer.REPORT_FIELDS)

    def test_incomplete_second_sweep_preserves_only_first_pass(self):
        identity = accepted(); guard = Guard(identity); guard.bad_frontend = 2
        report = observer.new_report(observer.utc_now())
        with mock.patch.object(observer.time, 'sleep'), self.assertRaisesRegex(observer.ObservationBlocked, 'FRONTEND_REQUESTS_REJECTED'):
            observer.rounds(guard, identity, report, lambda: None, guard.requests, lambda _: None)
        self.assertEqual(report['checks'], 1)
        self.assertEqual(len(report['rounds']), 1)

    def test_wrong_health_and_future_boot_never_receive_frontend_pass(self):
        identity = accepted(); guard = Guard(identity); guard.bad_health = 1
        report = observer.new_report(observer.utc_now())
        with self.assertRaisesRegex(observer.ObservationBlocked, 'PRODUCTION_IDENTITY_REJECTED'):
            observer.rounds(guard, identity, report, lambda: None, guard.requests, lambda _: None)
        self.assertEqual(guard.frontend_calls, 0)
        guard.bad_health = 0; guard.boot = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        with self.assertRaisesRegex(observer.ObservationBlocked, 'CURRENT_BOOT_REJECTED'):
            observer.check_health(guard, guard._health_payload(observer.ORIGIN), observer.expected_health(guard, identity))

    def test_audit_exact_frontend_git_shapes_and_public_only_gets(self):
        policy = observer.ReadOnlyPolicy(Path('/root/test-current-output'), lambda _: None)
        raw = (ROOT / 'mezan2340-review-sources/frontend_build_identity.py').read_text()
        tree = ast.parse(raw)
        frontend_function = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == '_tracked_frontend_source')
        segment = ast.get_source_segment(raw, frontend_function)
        for token in ('"--untracked-files=normal"', 'f"HEAD:{frontend_prefix}"', '"--full-tree"'):
            self.assertIn(token, segment)
        with mock.patch.dict(os.environ, {'GIT_OPTIONAL_LOCKS': '0'}):
            for tail in (['status', '--porcelain=v1', '-z', '--untracked-files=normal', '--', 'frontend'],
                         ['rev-parse', 'HEAD:frontend'], ['ls-tree', '-rz', '--full-tree', 'HEAD', '--', 'frontend']):
                policy.audit('subprocess.Popen', ('git', ['git', '-C', '/app', *tail], None, None))
            for tail in (['fetch', 'origin'], ['reset', '--hard'], ['hash-object', '-w', 'anything']):
                with self.assertRaises(observer.ObservationBlocked):
                    policy.audit('subprocess.Popen', ('git', ['git', '-C', '/app', *tail], None, None))
        policy.public_paths = {'/api/health'}
        policy.audit('urllib.Request', ('https://mezansalla.com/api/health?release_check=' + 'a'*32, None, {'Accept': 'application/json'}, 'GET'))
        for args in (('https://evil.invalid/api/health', None, {}, 'GET'),
                     ('https://mezansalla.com/api/health', b'{}', {}, 'POST'),
                     ('https://mezansalla.com/api/health', None, {'Authorization': 'private'}, 'GET')):
            with self.assertRaises(observer.ObservationBlocked):
                policy.audit('urllib.Request', args)

    def test_real_fresh_process_audit_writes_only_new_output_and_reads_git(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp); repo = base / 'repo'; repo.mkdir(); output = base / 'evidence'
            subprocess.run(['git', 'init', '--quiet', str(repo)], check=True)
            (repo / 'frontend').mkdir()
            (repo / 'frontend/example.txt').write_text('synthetic frontend source\n')
            subprocess.run(['git', '-C', str(repo), 'add', 'frontend/example.txt'], check=True)
            subprocess.run(['git', '-C', str(repo), '-c', 'user.name=review-fixture', '-c', 'user.email=review-fixture@invalid',
                '-c', 'commit.gpgsign=false', '-c', 'core.hooksPath=/dev/null', 'commit', '--quiet', '-m', 'fixture'], check=True)
            code = r'''
import os, pathlib, sys, types, subprocess
path = pathlib.Path(sys.argv[1]); root = pathlib.Path(sys.argv[2]); repo = root/'repo'
m = types.ModuleType('reviewed_observer'); m.__file__ = str(path)
exec(compile(path.read_bytes(), str(path), 'exec'), m.__dict__)
dep = path.parent/'mezan2340-review-sources/frontend_build_identity.py'
frontend = types.ModuleType('reviewed_frontend'); frontend.__file__ = str(dep)
exec(compile(dep.read_bytes(), str(dep), 'exec'), frontend.__dict__)
m.REPO = repo; m.PRIVATE_ROOT = root; m.OUTPUT = root/'evidence'; m.EXPECTED_UID = os.getuid()
os.environ['GIT_OPTIONAL_LOCKS'] = '0'
policy = m.ReadOnlyPolicy(m.OUTPUT, lambda _:None); sys.addaudithook(policy.audit)
m.create_output(m.OUTPUT); m.write_private(m.OUTPUT/'result.json', b'{}\n')
assert m.git('rev-parse','--show-object-format').strip() == b'sha1'
result = subprocess.run(['git','-C',str(repo),'cat-file','--batch'],input=b'',stdout=subprocess.PIPE,stderr=subprocess.PIPE)
assert result.returncode == 0
assert frontend._tracked_frontend_source(repo_root=repo, frontend_root=repo/'frontend')['file_count'] == 1
try: (root/'forbidden').write_text('private')
except m.ObservationBlocked: pass
else: raise AssertionError('outside write accepted')
try: m.write_private(m.OUTPUT/'result.json',b'replacement')
except FileExistsError: pass
else: raise AssertionError('overwrite accepted')
print('REAL_AUDIT_PASS')
'''
            result = subprocess.run([sys.executable, '-I', '-B', '-c', code,
                str(ROOT / 'observe2340_mezan_current.py'), str(base)], capture_output=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr.decode())
            self.assertEqual(result.stdout, b'REAL_AUDIT_PASS\n')
            self.assertEqual((output / 'result.json').read_bytes(), b'{}\n')
            self.assertFalse((base / 'forbidden').exists())

    def test_existing_mutex_never_creates_missing_lock_and_rejects_busy(self):
        with tempfile.TemporaryDirectory() as temp, mock.patch.object(observer, 'EXPECTED_UID', os.getuid()):
            base = Path(temp); path = base / 'existing.lock'
            with mock.patch.object(observer, 'MUTEX', path):
                with self.assertRaises(FileNotFoundError):
                    with observer.existing_operation_mutex(): pass
                self.assertFalse(path.exists())
                path.write_bytes(b''); path.chmod(0o600)
                with observer.existing_operation_mutex() as current:
                    current()
                    with self.assertRaisesRegex(observer.ObservationBlocked, 'OPERATION_MUTEX_BUSY'):
                        with observer.existing_operation_mutex(): pass
                self.assertEqual(path.read_bytes(), b'')

    def test_current_boot_has_no_fabricated_historical_preparation_lower_bound(self):
        identity = accepted(); guard = Guard(identity)
        guard.boot = '2026-12-10T16:05:22.726672+00:00'
        with mock.patch.object(guard, '_utc_datetime', return_value=datetime(2026,12,10,18,tzinfo=timezone.utc)):
            self.assertEqual(observer.check_health(guard, guard._health_payload(observer.ORIGIN),
                observer.expected_health(guard, identity)), guard.boot)

    def test_synthetic_whole_observation_saves_only_new_evidence(self):
        self._observe_fixture(False)

    def test_guard_exit_failure_cannot_leave_success_receipt(self):
        self._observe_fixture(True)

    def _observe_fixture(self, fail_exit):
        identity = accepted(); guard = Guard(identity)
        @contextlib.contextmanager
        def mutex():
            yield lambda: None
            if fail_exit: raise observer.ObservationBlocked('MUTEX_CHANGED')
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
            base = Path(temp); output = base / 'evidence'; lines = []
            policy = observer.ReadOnlyPolicy(output, lines.append); policy.public_requests = 3*773
            for target, name, value in ((observer, 'OUTPUT', output), (observer, 'PRIVATE_ROOT', base),
                (observer, 'EXPECTED_UID', os.getuid())):
                stack.enter_context(mock.patch.object(target, name, value))
            stack.enter_context(mock.patch.object(observer.sys, 'addaudithook'))
            stack.enter_context(mock.patch.object(observer, 'ReadOnlyPolicy', return_value=policy))
            stack.enter_context(mock.patch.object(observer, 'existing_operation_mutex', mutex))
            stack.enter_context(mock.patch.object(observer, 'guard_inactive', return_value=True))
            stack.enter_context(mock.patch.object(observer, 'historical_absent'))
            stack.enter_context(mock.patch.object(observer, 'source_snapshot', return_value={'untracked_inventory_sha256':observer.UNTRACKED_SHA}))
            stack.enter_context(mock.patch.object(observer, 'load_authenticated_guard', return_value=guard))
            stack.enter_context(mock.patch.object(observer, 'accepted_identity', return_value=identity))
            stack.enter_context(mock.patch.object(observer.time, 'sleep'))
            code = observer.observe(output, lines.append)
            report = json.loads(lines[-1])
            self.assertEqual(code, 1 if fail_exit else 0)
            self.assertIs(report['ok'], not fail_exit)
            self.assertEqual(set(report), observer.REPORT_FIELDS)
            self.assertEqual(report['checks'], 3)
            expected_file = output / ('failure.json' if fail_exit else 'result.json')
            self.assertEqual(expected_file.read_bytes(), observer.canonical(report))
            if fail_exit:
                self.assertFalse((output / 'result.json').exists())
                self.assertEqual(report['reason_code'], 'MUTEX_CHANGED')
            else:
                self.assertEqual(report['reason_code'], 'CURRENT_OBSERVATION_PASS')
                self.assertEqual(observer.sha((output/'frontend-requests.json').read_bytes()), observer.REQUESTS_SHA)


if __name__ == '__main__':
    unittest.main()
