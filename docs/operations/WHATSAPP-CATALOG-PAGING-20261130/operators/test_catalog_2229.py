"""Synthetic stdlib tests. No /app, network, real guard, build, or publication."""
from contextlib import contextmanager, redirect_stdout
from datetime import datetime, timedelta, timezone
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('catalog_operator', Path(__file__).with_name('catalog_2229.py'))
h = importlib.util.module_from_spec(spec)
spec.loader.exec_module(h)


class FakeGuard:
    def __init__(self, root):
        self.LEASE_DIR = root / '.git/mezan-production-release.lock'
        self.LEASE_PATH = self.LEASE_DIR / 'lease.json'
        self.calls = []
        self.locked = False

    @contextmanager
    def _release_operation_lock(self):
        assert not self.locked
        self.locked = True
        try:
            yield
        finally:
            self.locked = False

    def _prepare_locked(self, actor):
        assert self.locked and not self.LEASE_DIR.exists()
        self.calls.append('prepare')
        lease = dict(source_git_sha=h.A, source_base_git_sha=h.J, deployment_git_sha=h.M,
                     release_id=h.RUNTIME, branch=h.BRANCH, protocol_version=5,
                     actor=actor, prepared_at=h.now())
        self.LEASE_DIR.mkdir(mode=0o700)
        h.private_json(self.LEASE_PATH, lease)
        return lease

    def _prepublish_locked(self):
        assert self.locked
        self.calls.append('prepublish')
        return dict(ready_to_publish=True, source_git_sha=h.A, deployment_git_sha=h.M,
                    release_id=h.RUNTIME, protocol_version=5)

    def _verify_locked(self, origin):
        assert self.locked
        self.calls.append('verify')
        shutil.rmtree(self.LEASE_DIR)
        return dict(verified=True, checks=3, source_git_sha=h.A, source_base_git_sha=h.J,
                    deployment_git_sha=h.M, release_id=h.RUNTIME, protocol_version=5, url=origin)


class FlowSession(h.Session):
    def __init__(self, intent):
        super().__init__()
        self.head = h.J
        self.remote_head = h.M
        self.intent = intent
        self.commands = []
        self.overrides = {}
        self.dirty = False
        self.fail_build = False

    def checkout(self, allowed=(h.J, h.M)):
        h.require(self.head in allowed, 'UNEXPECTED_LOCAL_HEAD')
        h.require(not self.dirty, 'TRACKED_WORKTREE_DIRTY')
        return self.head

    def remote(self):
        h.require(self.remote_head == h.M, 'REMOTE_HEAD_CHANGED')

    def git(self, name, *args):
        self.commands.append((name, args))
        if name in self.overrides:
            return self.overrides[name]
        if name == 'only-fast-forward':
            assert '--no-overwrite-ignore' in args and '--ff-only' in args
            self.head = h.M
            (h.ROOT / h.INTENT).write_bytes(h.encoded(self.intent))
            return b''
        values = {
            'merge-parents': h.J + ' ' + h.B, 'intent-parent': h.A,
            'merge-tree': h.TREE, 'fetched-head': h.M, 'tracking-head': h.M,
            'pre-ff-head': self.head,
        }
        if name in values:
            return values[name].encode()
        if name == 'accepted-intent':
            return h.encoded(self.intent)
        if name == 'intent-only':
            return h.INTENT.encode() + b'\0'
        if name == 'foreign-inventory':
            return b'backend/.env\0unrelated.txt\0ignored.txt\0'
        return b''

    def run(self, name, argv, *, cwd=None, timeout=120, capture=True):
        self.commands.append((name, tuple(argv)))
        if name == 'official-status':
            active = (h.ROOT / '.git/mezan-production-release.lock').exists()
            return h.encoded({'active': active})
        if name == 'canonical-adapter':
            if self.fail_build:
                raise h.Blocked('SYNTHETIC_BUILD_FAILED')
            (h.ROOT / h.TARGETS[2]).write_bytes(h.encoded(self.intent['runtime_identity']))
        return b''


class OperatorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='catalog-2229-tests-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'app'
        self.root.mkdir()
        for name in ('frontend', 'backend', '.git', 'release'):
            (self.root / name).mkdir()
        (self.root / 'unrelated.txt').write_bytes(b'keep me')
        (self.root / 'ignored.txt').write_bytes(b'keep ignored')
        (self.root / 'backend/.env').write_bytes(b'SYNTHETIC_SECRET_DO_NOT_READ')
        self.intent = dict(source_git_sha=h.A, source_base_git_sha=h.J, branch=h.BRANCH,
                           protocol_version=5, runtime_identity={'release_id': h.RUNTIME})
        (self.root / h.INTENT).write_bytes(h.encoded(self.intent))
        self.addCleanup(patch.stopall)
        patch.object(h, 'ROOT', self.root).start()
        patch.object(h, 'INTENT_SHA256', h.digest(h.encoded(self.intent))).start()
        self.guard = FakeGuard(self.root)
        patch.object(h, 'load_guard', return_value=self.guard).start()
        # A stray transport escape fails instead of reaching the network.
        patch('socket.socket', side_effect=AssertionError('network forbidden')).start()
        self.session = FlowSession(self.intent)
        self.output = io.StringIO()
        self.quiet = redirect_stdout(self.output)
        self.quiet.__enter__()
        self.addCleanup(self.quiet.__exit__, None, None, None)
        self.addCleanup(self.cleanup_stage)

    def cleanup_stage(self):
        if self.session.stage:
            shutil.rmtree(self.session.stage, ignore_errors=True)

    def generated(self):
        (self.root / 'frontend/build').mkdir()
        (self.root / 'frontend/build/index.html').write_bytes(b'original build')
        (self.root / 'frontend/build/index.html').chmod(0o640)
        (self.root / 'frontend/.release').mkdir()
        (self.root / 'frontend/.release/extra-proof').write_bytes(b'must preserve entire directory')
        (self.root / 'frontend/node_modules').mkdir()
        (self.root / 'frontend/node_modules/link').symlink_to('../../backend/.env')
        (self.root / h.TARGETS[2]).write_bytes(b'old identity')

    def test_plan_has_no_host_effects_or_free_pin_overrides(self):
        with patch.object(h.subprocess, 'Popen', side_effect=AssertionError('host process')):
            self.assertEqual(h.main(['plan']), 0)
        plan = h.command_plan()
        self.assertFalse(plan['automatic_publish'])
        self.assertFalse(plan['automatic_abort'])
        self.assertEqual(plan['targets'], list(h.TARGETS))

    def test_all_graph_pins_and_source_history_fail_closed(self):
        self.session.graph()
        cases = {'merge-parents': (h.B + ' ' + h.J).encode(), 'intent-parent': h.J.encode(),
                 'merge-tree': b'0' * 40, 'prior-intent-history': b'changed',
                 'prior-intent-bytes': b'changed', 'intent-only': b'backend/new.py\0',
                 'accepted-intent': b'{}'}
        for name, value in cases.items():
            with self.subTest(name=name):
                self.session.overrides = {name: value}
                with self.assertRaises(h.Blocked):
                    self.session.graph()
        self.session.overrides = {}

    def test_preflight_is_read_only_and_never_fetches_or_builds(self):
        h.preflight(self.session)
        names = [x[0] for x in self.session.commands]
        self.assertEqual(names, ['official-status'])
        self.assertEqual(self.session.receipt['object_validation'], 'required_after_prepare_fetch')
        self.assertFalse(self.session.receipt['ready_to_publish'])
        self.assertIsNone(self.session.stage)

    def test_foreign_active_or_incomplete_lease_blocks_before_backup(self):
        self.guard.LEASE_DIR.mkdir()
        with self.assertRaises(h.Blocked):
            h.prepare(self.session)
        self.assertIsNone(self.session.stage)
        self.assertEqual(self.guard.calls, [])
        self.assertTrue(self.guard.LEASE_DIR.exists())

    def test_remote_advance_or_dirty_source_blocks_before_writes(self):
        for setting in ('remote', 'dirty', 'head'):
            with self.subTest(setting=setting):
                s = FlowSession(self.intent)
                if setting == 'remote': s.remote_head = h.J
                if setting == 'dirty': s.dirty = True
                if setting == 'head': s.head = h.A
                with self.assertRaises(h.Blocked):
                    h.prepare(s)
                self.assertIsNone(s.stage)
        self.assertEqual(self.guard.calls, [])

    def test_complete_backup_preserves_modes_extra_release_and_links_without_env_reads(self):
        self.generated()
        stage = Path(self.temp.name) / 'backup'
        stage.mkdir(mode=0o700)
        original_open = os.open
        def reject_env(path, *args, **kwargs):
            if str(path).endswith('.env'):
                raise AssertionError('secret path opened')
            return original_open(path, *args, **kwargs)
        with patch.object(h.os, 'open', side_effect=reject_env):
            before = h.backup_generated(self.root, stage)
            h.assert_backups_unchanged(self.root, stage, before)
            self.session.foreign_snapshot()
        copy = stage / 'backups/frontend--build/index.html'
        self.assertEqual(copy.read_bytes(), b'original build')
        self.assertEqual(stat.S_IMODE(copy.stat().st_mode), 0o640)
        self.assertTrue((stage / 'backups/frontend--.release/extra-proof').is_file())
        self.assertEqual(os.readlink(stage / 'backups/frontend--node_modules/link'), '../../backend/.env')
        self.assertNotIn('SYNTHETIC_SECRET', (stage / 'backups.json').read_text())

    def test_absent_and_root_dangling_symlink_preserved(self):
        (self.root / 'frontend/node_modules').symlink_to('/missing/synthetic-catalog-target')
        stage = Path(self.temp.name) / 'backup'
        stage.mkdir()
        before = h.backup_generated(self.root, stage)
        self.assertIsNone(before['frontend/build'])
        self.assertEqual(os.readlink(stage / 'backups/frontend--node_modules'), '/missing/synthetic-catalog-target')
        (self.root / 'frontend/build').mkdir()
        with self.assertRaisesRegex(h.Blocked, 'GENERATED_STATE_CHANGED_BEFORE_BUILD'):
            h.assert_backups_unchanged(self.root, stage, before)

    def test_low_space_fails_before_copy_or_source_change(self):
        self.generated()
        stage = Path(self.temp.name) / 'backup'
        stage.mkdir()
        with patch.object(h.shutil, 'disk_usage', return_value=shutil._ntuple_diskusage(100, 99, 1)), \
             patch.object(h.shutil, 'copytree', side_effect=AssertionError('must not copy')):
            with self.assertRaisesRegex(h.Blocked, 'BACKUP_SPACE'):
                h.backup_generated(self.root, stage)
        self.assertEqual((self.root / 'frontend/build/index.html').read_bytes(), b'original build')

    def test_partial_copy_failure_preserves_originals_and_partial_evidence(self):
        self.generated()
        stage = Path(self.temp.name) / 'backup'
        stage.mkdir()
        with patch.object(h, 'copy_regular', side_effect=OSError('synthetic copy failure')):
            with self.assertRaises(shutil.Error):
                h.backup_generated(self.root, stage)
        self.assertTrue((stage / 'backups').is_dir())
        self.assertEqual((self.root / 'frontend/build/index.html').read_bytes(), b'original build')

    def test_changed_source_and_corrupt_copy_rejected(self):
        self.generated()
        stage = Path(self.temp.name) / 'backup'
        stage.mkdir()
        original = h.copy_regular
        def bad_copy(source, target):
            result = original(source, target)
            Path(target).write_bytes(b'bad')
            return result
        with patch.object(h, 'copy_regular', side_effect=bad_copy):
            with self.assertRaisesRegex(h.Blocked, 'BACKUP_MISMATCH'):
                h.backup_generated(self.root, stage)

    def test_hardlinks_and_special_files_fail_before_content_read(self):
        (self.root / 'frontend/build').mkdir()
        os.link(self.root / 'backend/.env', self.root / 'frontend/build/alias')
        with self.assertRaisesRegex(h.Blocked, 'HARDLINK'):
            h.snapshot_generated(self.root)
        (self.root / 'frontend/build/alias').unlink()
        os.mkfifo(self.root / 'frontend/build/pipe')
        with self.assertRaisesRegex(h.Blocked, 'SPECIAL_GENERATED'):
            h.snapshot_generated(self.root)

    def test_guard_state_symlinks_rejected_before_official_command(self):
        lock = self.root / '.git/.mezan-production-release.lock.operation.lock'
        lock.symlink_to(self.root / 'backend/.env')
        with self.assertRaisesRegex(h.Blocked, 'UNSAFE_GUARD_STATE_PATH'):
            h.status_inactive(self.session)
        self.assertEqual(self.session.commands, [])

    def test_prepare_plan_fast_forward_build_checks_then_original_guard(self):
        self.generated()
        h.prepare(self.session)
        self.assertEqual(self.guard.calls, ['prepare', 'prepublish'])
        names = [x[0] for x in self.session.commands]
        self.assertLess(names.index('only-fast-forward'), names.index('canonical-adapter'))
        self.assertLess(names.index('canonical-adapter'), names.index('verify-frontend'))
        self.assertLess(names.index('verify-frontend'), names.index('verify-packages'))
        self.assertEqual(self.session.receipt['state'], 'ready_to_publish')
        self.assertFalse(self.session.receipt['published'])
        self.assertFalse(self.session.receipt.get('official_verified', False))
        self.assertEqual((self.root / 'unrelated.txt').read_bytes(), b'keep me')
        self.assertEqual((self.root / 'ignored.txt').read_bytes(), b'keep ignored')
        self.assertEqual(stat.S_IMODE((self.session.stage / 'handoff.json').stat().st_mode), 0o600)

    def test_already_M_does_not_repeat_fast_forward(self):
        self.session.head = h.M
        h.prepare(self.session)
        self.assertNotIn('only-fast-forward', [x[0] for x in self.session.commands])

    def test_failed_build_after_ff_does_not_reset_clear_or_prepare(self):
        self.generated()
        self.session.fail_build = True
        with self.assertRaisesRegex(h.Blocked, 'SYNTHETIC_BUILD_FAILED'):
            h.prepare(self.session)
        self.assertEqual(self.session.head, h.M)
        self.assertEqual(self.guard.calls, [])
        self.assertTrue((self.session.stage / 'backups/frontend--build/index.html').exists())
        self.assertFalse(self.guard.LEASE_DIR.exists())
        self.assertFalse(any('reset' in args or 'clean' in args for _, args in self.session.commands))

    def test_ignored_collision_ff_failure_stops_before_adapter(self):
        original = self.session.git
        def git(name, *args):
            if name == 'only-fast-forward':
                self.assertIn('--no-overwrite-ignore', args)
                raise h.Blocked('IGNORED_COLLISION')
            return original(name, *args)
        with patch.object(self.session, 'git', side_effect=git):
            with self.assertRaisesRegex(h.Blocked, 'IGNORED_COLLISION'):
                h.prepare(self.session)
        self.assertEqual(self.session.head, h.J)
        self.assertNotIn('canonical-adapter', [x[0] for x in self.session.commands])

    def test_remote_advancing_before_preparation_preserves_no_lease(self):
        original = self.session.run
        def run(name, *args, **kwargs):
            value = original(name, *args, **kwargs)
            if name == 'verify-packages':
                self.session.remote_head = h.J
            return value
        with patch.object(self.session, 'run', side_effect=run):
            with self.assertRaisesRegex(h.Blocked, 'REMOTE_HEAD_CHANGED'):
                h.prepare(self.session)
        self.assertEqual(self.guard.calls, [])

    def test_owned_prepublish_retry_never_rebuilds_or_reprepares(self):
        h.prepare(self.session)
        count = len(self.session.commands)
        h.refresh_prepublish(self.session)
        self.assertEqual(self.guard.calls, ['prepare', 'prepublish', 'prepublish'])
        self.assertNotIn('canonical-adapter', [x[0] for x in self.session.commands[count:]])

    def test_foreign_or_replaced_saved_lease_cannot_verify_or_clear(self):
        h.prepare(self.session)
        for field, value in [('actor', 'someone-else'), ('source_git_sha', h.J),
                             ('deployment_git_sha', h.B), ('prepared_at', '2020-01-01T00:00:00+00:00')]:
            with self.subTest(field=field):
                original = self.guard.LEASE_PATH.read_bytes()
                lease = json.loads(original)
                lease[field] = value
                self.guard.LEASE_PATH.write_bytes(h.encoded(lease))
                with self.assertRaises(h.Blocked):
                    h.refresh_prepublish(self.session)
                self.assertNotIn('verify', self.guard.calls)
                self.assertTrue(self.guard.LEASE_PATH.exists())
                self.guard.LEASE_PATH.write_bytes(original)

    def test_foreign_lease_blocks_verifier_before_probe_or_removal(self):
        h.prepare(self.session)
        self.session.receipt['prepublish_checked_at'] = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
        lease = json.loads(self.guard.LEASE_PATH.read_bytes())
        lease['actor'] = 'foreign-owner'
        self.guard.LEASE_PATH.write_bytes(h.encoded(lease))
        with self.assertRaisesRegex(h.Blocked, 'FOREIGN_OR_MISMATCHED_LEASE'):
            h.verify(self.session, 'synthetic-id', h.now())
        self.assertEqual(self.guard.calls, ['prepare', 'prepublish'])
        self.assertTrue(self.guard.LEASE_PATH.exists())

    def test_failed_verify_retry_keeps_original_observation_and_never_republishes(self):
        h.prepare(self.session)
        self.session.receipt['prepublish_checked_at'] = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
        success_at = h.now()
        with patch.object(self.guard, '_verify_locked', side_effect=h.Blocked('SYNTHETIC_HEALTH_FAILURE')):
            with self.assertRaisesRegex(h.Blocked, 'SYNTHETIC_HEALTH_FAILURE'):
                h.verify(self.session, 'synthetic-id', success_at)
        self.assertEqual(self.session.receipt['state'], 'verification_pending')
        self.assertFalse(self.session.receipt['ready_to_publish'])
        self.assertTrue(self.guard.LEASE_PATH.exists())
        with self.assertRaisesRegex(h.Blocked, 'HANDOFF_NOT_PREPARED'):
            h.refresh_prepublish(self.session)
        with self.assertRaisesRegex(h.Blocked, 'PLATFORM_OBSERVATION_CHANGED'):
            h.verify(self.session, 'different-id', success_at)
        h.verify(self.session, 'synthetic-id', success_at)
        self.assertEqual(self.guard.calls, ['prepare', 'prepublish', 'verify'])

    def test_verify_requires_new_platform_observation_and_full_original_function(self):
        h.prepare(self.session)
        with self.assertRaises(h.Blocked):
            h.verify(self.session, 'synthetic-id', '2000-01-01T00:00:00Z')
        self.assertNotIn('verify', self.guard.calls)
        ready = datetime.now(timezone.utc) - timedelta(minutes=2)
        self.session.receipt['prepublish_checked_at'] = ready.isoformat()
        h.verify(self.session, 'synthetic-id', h.now())
        self.assertEqual(self.guard.calls, ['prepare', 'prepublish', 'verify'])
        self.assertEqual(self.session.receipt['state'], 'verified')
        self.assertTrue(self.session.receipt['final_guard_inactive'])
        self.assertFalse(self.session.receipt['operator_platform_evidence']['independently_observed_by_helper'])
        with self.assertRaisesRegex(h.Blocked, 'ALREADY_VERIFIED'):
            h.verify(self.session, 'synthetic-id', h.now())

    def test_dispatch_markers_only_are_removed(self):
        values = {x: 'synthetic' for x in h.DISPATCH_ENV}
        values.update(GITHUB_RUN_ID='retain', CUSTOM_UNRELATED='retain', REACT_APP_BACKEND_URL='wrong')
        with patch.dict(os.environ, values):
            env = h.child_environment()
        self.assertTrue(all(x not in env for x in h.DISPATCH_ENV))
        self.assertEqual(env['GITHUB_RUN_ID'], 'retain')
        self.assertEqual(env['CUSTOM_UNRELATED'], 'retain')
        self.assertEqual(env['REACT_APP_BACKEND_URL'], h.ORIGIN)

    def test_read_bytes_rejects_parent_symlink(self):
        link = Path(self.temp.name) / 'link'
        link.symlink_to(self.root / 'backend', target_is_directory=True)
        with self.assertRaises(OSError):
            h.read_bytes(link / '.env')

    def test_real_local_timeout_kills_descendants_and_records_failure(self):
        stage = Path(self.temp.name) / 'runner'
        stage.mkdir(mode=0o700)
        pid_path = stage / 'child.pid'
        session = h.Session()
        session.stage = stage
        program = (
            'import subprocess,sys,time,pathlib; '
            'p=subprocess.Popen([sys.executable,"-c",'
            '"import signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); time.sleep(30)"]); '
            'pathlib.Path(sys.argv[1]).write_text(str(p.pid)); time.sleep(30)'
        )
        with self.assertRaises(subprocess.TimeoutExpired):
            session.run('synthetic-timeout', [sys.executable, '-B', '-c', program, str(pid_path)],
                        cwd=self.root, timeout=0.3)
        self.assertEqual(session.receipt['steps'][-1]['status'], 'failed')
        self.assertEqual(json.loads((stage / 'handoff.json').read_text())['steps'][-1]['status'], 'failed')
        if pid_path.exists():
            child = Path('/proc') / pid_path.read_text() / 'stat'
            # A killed orphan can remain a zombie until the container reaper
            # collects it. It must not be an executing child after the timeout.
            end = time.monotonic() + 1
            while child.exists():
                state = child.read_text().rsplit(') ', 1)[1].split()[0]
                if state == 'Z':
                    break
                self.assertLess(time.monotonic(), end, 'timeout descendant still executing')
                time.sleep(0.01)


if __name__ == '__main__':
    unittest.main()
