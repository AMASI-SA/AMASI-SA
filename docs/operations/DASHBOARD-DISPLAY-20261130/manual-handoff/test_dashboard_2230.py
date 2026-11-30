"""Synthetic-only protocol tests. Never touches /app, real remotes, or production."""
from contextlib import redirect_stdout
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import dashboard_2230 as h


class FakeRunner(h.Runner):
    def __init__(self, directory):
        self.directory = directory
        self.calls = []
        self.lease = None
        self.overrides = {}
        self.fail_label = None
        self.foreign_after_build = False
        self.built = False

    def run(self, label, argv, *, cwd=h.APP):
        self.calls.append((label, argv, cwd))
        if label == self.fail_label:
            raise h.Refused('synthetic command failed: ' + label)
        if label in self.overrides:
            return self.overrides[label]
        if label == 'official-build':
            self.built = True
        if label == 'guard-status':
            if self.foreign_after_build and self.built and self.lease is None:
                return json.dumps({'active': True, 'actor': 'another-task'})
            return json.dumps({'active': False} if self.lease is None
                              else {'active': True, **self.lease})
        if label == 'guard-prepare':
            self.lease = {**h.PINS, 'git_sha': h.A, 'branch': h.BRANCH,
                          'actor': argv[-1], 'prepared_at': '2026-11-30T14:59:00+00:00',
                          'runtime_identity': {'proof': 'synthetic-only'}}
            return json.dumps(self.lease)
        if label == 'guard-prepublish':
            return json.dumps({'ready_to_publish': True, **h.PINS})
        if label == 'guard-verify':
            self.lease = None
            return json.dumps({'verified': True, 'checks': 3, **h.PINS})
        return {
            'branch': h.BRANCH, 'head': h.M,
            'remote-pins': h.M + '\trefs/heads/' + h.BRANCH + '\n' +
                           h.B + '\trefs/heads/' + h.CANDIDATE,
            'fetched-production': h.M, 'merge-tree': h.TREE,
            'candidate-tree': h.TREE, 'merge-parents': h.J + ' ' + h.B,
            'intent-parent': h.A, 'intent-only': h.INTENT, 'intent-blob': h.INTENT_BLOB,
        }.get(label, '')


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.app = self.root / 'app'
        (self.app / 'release').mkdir(parents=True)
        content = json.dumps({'source_git_sha': h.A, 'source_base_git_sha': h.J,
                              'branch': h.BRANCH, 'protocol_version': 5,
                              'runtime_identity': {'release_id': h.RUNTIME,
                                                   'source_git_sha': h.A,
                                                   'source_base_git_sha': h.J}}).encode()
        (self.app / h.INTENT).write_bytes(content)
        for target, value in [('APP', self.app),
                              ('INTENT_SHA256', hashlib.sha256(content).hexdigest()),
                              ('now', lambda: datetime(2026, 11, 30, 15, 0, tzinfo=timezone.utc))]:
            p = patch.object(h, target, value)
            p.start()
            self.addCleanup(p.stop)
        self.runner = FakeRunner(self.root)
        self.output = redirect_stdout(io.StringIO())
        self.output.__enter__()
        self.addCleanup(self.output.__exit__, None, None, None)

    def labels(self):
        return [row[0] for row in self.runner.calls]

    def prepare(self):
        h.prepare(self.runner)
        return self.root / 'handoff.json'

    def test_exact_official_order_and_no_publish_cleanup_or_install_commands(self):
        path = self.prepare()
        names = self.labels()
        self.assertEqual(names[0], 'guard-status')
        self.assertLess(names.index('fast-forward'), names.index('official-build'))
        self.assertLess(names.index('official-build'), names.index('official-frontend-verification'))
        self.assertLess(names.index('official-package-verification'), names.index('guard-prepare'))
        self.assertLess(names.index('guard-prepare'), names.index('guard-prepublish'))
        build = next(call for call in self.runner.calls if call[0] == 'official-build')
        self.assertEqual(build[1], h.BUILD)
        self.assertEqual(build[2], self.app / 'frontend')
        ff = next(call for call in self.runner.calls if call[0] == 'fast-forward')
        self.assertIn('--ff-only', ff[1])
        self.assertIn('--no-overwrite-ignore', ff[1])
        for _, argv, _ in self.runner.calls:
            self.assertFalse({'reset', 'clean', 'abort', 'push', 'install', 'publish'} & set(argv))
        self.assertEqual(h.read_handoff(path)['phase'], 'ready_to_publish')
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_any_initial_lease_including_own_or_incomplete_stops_before_git(self):
        for state in [{'active': True, 'actor': 'foreign'},
                      {'active': True, 'actor': 'arafat-dashboard-2230-manual-' + 'a' * 32},
                      {'active': False, 'incomplete_lease_directory': True}]:
            with self.subTest(state=state):
                self.runner.calls.clear()
                self.runner.overrides['guard-status'] = json.dumps(state)
                with self.assertRaises(h.Refused):
                    h.prepare(self.runner)
                self.assertEqual(self.labels(), ['guard-status'])

    def test_nonempty_dispatcher_marker_is_rejected_without_erasing_context(self):
        for key in ('GITHUB_ACTIONS', 'GITHUB_SHA', 'GITHUB_WORKSPACE'):
            with self.subTest(key=key), patch.dict(h.os.environ, {key: 'unexpected-marker'}):
                with self.assertRaises(h.Refused):
                    h.prepare(self.runner)
                self.assertEqual(h.os.environ[key], 'unexpected-marker')
                self.assertEqual(self.labels(), [])

    def test_dirty_wrong_branch_changed_or_missing_refs_and_divergence_stop(self):
        scenarios = [('branch', 'other'), ('tracked-clean', ' M tracked.py'),
                     ('remote-pins', h.B + '\trefs/heads/' + h.CANDIDATE),
                     ('remote-pins', '0' * 40 + '\trefs/heads/' + h.BRANCH + '\n' +
                      h.B + '\trefs/heads/' + h.CANDIDATE),
                     ('remote-pins', h.M + '\trefs/heads/' + h.BRANCH + '\n' +
                      '0' * 40 + '\trefs/heads/' + h.CANDIDATE),
                     ('fetched-production', '0' * 40)]
        for label, value in scenarios:
            with self.subTest(label=label, value=value):
                self.runner.calls.clear()
                self.runner.overrides = {label: value}
                with self.assertRaises(h.Refused):
                    h.prepare(self.runner)
                self.assertNotIn('fast-forward', self.labels())
                self.assertNotIn('guard-prepare', self.labels())
        self.runner.overrides = {}
        self.runner.fail_label = 'ancestor'
        with self.assertRaises(h.Refused):
            h.prepare(self.runner)
        self.assertNotIn('guard-prepare', self.labels())

    def test_identity_or_build_or_verification_failure_never_creates_lease(self):
        for label in ['merge-tree', 'candidate-tree', 'merge-parents', 'intent-parent', 'intent-only', 'intent-blob']:
            with self.subTest(label=label):
                self.runner.calls.clear()
                self.runner.overrides = {label: 'wrong'}
                with self.assertRaises(h.Refused):
                    h.prepare(self.runner)
                self.assertNotIn('official-build', self.labels())
                self.assertNotIn('guard-prepare', self.labels())
        self.runner.overrides = {}
        for label in ['official-build', 'official-frontend-verification', 'official-package-verification']:
            self.runner.calls.clear()
            self.runner.fail_label = label
            with self.assertRaises(h.Refused):
                h.prepare(self.runner)
            self.assertNotIn('guard-prepare', self.labels())
        self.runner.fail_label = None
        (self.app / h.INTENT).write_text('{}')
        with self.assertRaises(h.Refused):
            h.prepare(self.runner)
        self.assertNotIn('guard-prepare', self.labels())

    def test_lease_appearing_during_rehearsal_stops_without_abort(self):
        self.runner.foreign_after_build = True
        with self.assertRaises(h.Refused):
            self.prepare()
        self.assertNotIn('guard-prepare', self.labels())
        self.assertNotIn('guard-prepublish', self.labels())

    def test_prepublication_failure_retains_owned_lease_and_receipt(self):
        self.runner.fail_label = 'guard-prepublish'
        with self.assertRaises(h.Refused):
            self.prepare()
        self.assertIsNotNone(self.runner.lease)
        record = json.loads((self.root / 'handoff.json').read_text())
        self.assertEqual(record['phase'], 'prepared')
        self.assertEqual(record['lease_sha256'], h.digest(self.runner.lease))

    def test_verify_requires_new_success_and_exact_actor_and_entire_lease(self):
        path = self.prepare()
        original = dict(self.runner.lease)
        self.runner.calls.clear()
        for time in ['2026-11-30T15:00:00Z', '2026-11-30T15:02:00Z', '2026-11-30T15:01:00']:
            with self.subTest(time=time), self.assertRaises(h.Refused):
                h.verify(self.runner, path, 'new-deployment', time)
        self.assertNotIn('guard-verify', self.labels())
        with patch.object(h, 'now', lambda: datetime(2026, 11, 30, 15, 2, tzinfo=timezone.utc)):
            for field, value in [('actor', 'foreign'), ('prepared_at', '2026-11-30T14:59:01Z'),
                                 ('runtime_identity', {'different': 'proof'})]:
                self.runner.lease = {**original, field: value}
                with self.subTest(field=field), self.assertRaises(h.Refused):
                    h.verify(self.runner, path, 'new-deployment', '2026-11-30T15:01:00Z')
        self.assertNotIn('guard-verify', self.labels())

    def test_success_runs_original_verify_once_then_status_and_closes(self):
        path = self.prepare()
        self.runner.calls.clear()
        # A later remote advance must not block closing this exact already-published lease.
        self.runner.overrides['remote-pins'] = 'later remote commits'
        with patch.object(h, 'now', lambda: datetime(2026, 11, 30, 15, 2, tzinfo=timezone.utc)):
            h.verify(self.runner, path, 'new-deployment', '2026-11-30T15:01:00Z')
        self.assertNotIn('remote-pins', self.labels())
        self.assertEqual(self.labels().count('guard-verify'), 1)
        self.assertEqual(self.labels()[-2:], ['guard-verify', 'guard-status'])
        summary = json.loads((self.root / 'verified-summary.json').read_text())
        self.assertEqual((summary['verified'], summary['checks'], summary['active']), (True, 3, False))
        self.assertIsNone(self.runner.lease)

    def test_prior_publication_id_is_refused_even_with_new_success_timestamp(self):
        path = self.prepare()
        self.runner.calls.clear()
        with patch.object(h, 'now', lambda: datetime(2026, 11, 30, 15, 2, tzinfo=timezone.utc)):
            for deployment_id in ('e1ca7dd', 'E1CA7DD'):
                with self.subTest(deployment_id=deployment_id), self.assertRaises(h.Refused):
                    h.verify(self.runner, path, deployment_id, '2026-11-30T15:01:00Z')
        self.assertEqual(self.labels(), [])
        self.assertIsNotNone(self.runner.lease)
        self.assertFalse((self.root / 'verified-summary.json').exists())

    def test_old_handoff_namespace_and_wrong_repository_or_pr_are_refused(self):
        path = self.prepare()
        record = json.loads(path.read_text())
        self.runner.calls.clear()
        for field, value in [('kind', 'unified_2206_manual_handoff_v1'),
                             ('actor', 'arafat-unified-2206-manual-' + 'a' * 32),
                             ('repository', 'another/repository'),
                             ('pull_request', 2206), ('pull_request', '2230')]:
            h.write_private(path, {**record, field: value})
            with self.subTest(field=field, value=value), self.assertRaises(h.Refused):
                h.verify(self.runner, path, 'new-deployment', '2026-11-30T15:01:00Z')
        self.assertEqual(self.labels(), [])
        self.assertIsNotNone(self.runner.lease)

    def test_bad_official_verify_result_or_active_lease_is_not_success(self):
        path = self.prepare()
        for bad in [{'verified': False, 'checks': 3}, {'verified': True, 'checks': 2},
                    {'verified': True, 'checks': 3}]:
            self.runner.overrides['guard-verify'] = json.dumps({**h.PINS, **bad})
            with patch.object(h, 'now', lambda: datetime(2026, 11, 30, 15, 2, tzinfo=timezone.utc)):
                with self.assertRaises(h.Refused):
                    h.verify(self.runner, path, 'new-deployment', '2026-11-30T15:01:00Z')
            self.assertFalse((self.root / 'verified-summary.json').exists())

    def test_git_ff_flag_preserves_ignored_file_collision(self):
        repo = self.root / 'git-fixture'
        repo.mkdir()
        def git(*args, check=True):
            return subprocess.run(['git', '-C', str(repo), *args], check=check,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        git('init', '-b', 'base')
        git('config', 'user.name', 'Synthetic Test')
        git('config', 'user.email', 'test@example.invalid')
        (repo / '.gitignore').write_text('private.txt\n')
        git('add', '.gitignore')
        git('commit', '-m', 'base')
        git('checkout', '-b', 'target')
        (repo / 'private.txt').write_text('tracked future file')
        git('add', '-f', 'private.txt')
        git('commit', '-m', 'target')
        target = git('rev-parse', 'HEAD').stdout.strip()
        git('checkout', 'base')
        (repo / 'private.txt').write_text('preserve local private content')
        result = git('merge', '--ff-only', '--no-overwrite-ignore', target, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((repo / 'private.txt').read_text(), 'preserve local private content')


if __name__ == '__main__':
    unittest.main()
