"""Pure local UUID filesystem tests. No /app, real repo, guard, DB or provider."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import py_compile
import stat
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import uuid

BASE = Path(__file__).resolve().parent
CREATED_FIXTURES = []
spec = importlib.util.spec_from_file_location('bytecode_helper', BASE/'bytecode_quarantine.py')
h = importlib.util.module_from_spec(spec)
spec.loader.exec_module(h)


class LocalCacheTests(unittest.TestCase):
    def setUp(self):
        files = {name.replace('.cpython-311.', '.'+sys.implementation.cache_tag+'.'): path for name,path in h.FILES.items()}
        self.file_patch = patch.object(h, 'FILES', files)
        self.file_patch.start()
        self.addCleanup(self.file_patch.stop)
        self.root = Path(tempfile.gettempdir())/('amasi-bc-'+uuid.uuid4().hex)
        self.root.mkdir(parents=True)
        CREATED_FIXTURES.append(str(self.root))
        for name in h.SCOPES:
            (self.root/name).mkdir()
        self.tracked = {p: {'mode': '100644', 'blob': '1'*40} for p in h.FILES.values()}
        for path in self.tracked:
            (self.root/path).write_bytes(b'# local UUID fixture only\nVALUE = 42\n')
            os.utime(self.root/path, ns=(1700000000000000000,1700000000000000000))
        self.cache = self.root/h.CACHE
        self.cache.mkdir()
        self.original = {}
        for i, name in enumerate(h.FILES):
            target = self.cache/name
            source = self.root/h.FILES[name]
            py_compile.compile(str(source), cfile=str(target), dfile=str(source.resolve()), doraise=True,
                               optimize=0,invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)
            os.utime(target, ns=(1700000000000000000+i, 1700000000000000100+i))
            self.original[name] = target.read_bytes()

    def plan(self):
        p = h.inventory(self.root, self.tracked)
        return Path(p['plan']), p['plan_sha256']

    def apply(self, plan, sha, recheck=lambda: None):
        return h.quarantine(self.root, plan, sha, self.tracked, recheck)

    def unchanged(self):
        self.assertTrue(self.cache.is_dir())
        for name, raw in self.original.items():
            self.assertEqual((self.cache/name).read_bytes(), raw)

    def test_inventory_is_complete_and_does_not_move(self):
        before = h.cache_manifest(self.cache)
        plan, sha = self.plan()
        self.assertEqual(hashlib.sha256(plan.read_bytes()).hexdigest(), sha)
        self.assertEqual(json.loads(plan.read_text())['before'], before)
        self.assertEqual(set(before['files']), set(self.original))
        self.assertTrue(all(row['exact_current_source_timestamp_pyc'] for row in json.loads(plan.read_text())['derivation'].values()))
        times=json.loads(plan.read_text())['atime_ctime_observations']
        self.assertEqual(set(times),{'before_final_derivation_read','after_final_derivation_read'})
        self.assertTrue({'atime_ns','ctime_ns'}<=set(times['before_final_derivation_read']['files'][next(iter(h.FILES))]))
        for name, row in before['files'].items():
            self.assertEqual(row['sha256'], hashlib.sha256(self.original[name]).hexdigest())
            self.assertTrue({'size','mode','mtime_ns','inode','device'} <= set(row))
        self.unchanged()
        self.assertFalse((plan.parent/'saved-cache').exists())

    def test_one_atomic_move_preserves_bytes_metadata_and_allows_nocollision_restore(self):
        before = h.cache_manifest(self.cache)
        plan, sha = self.plan()
        with patch.object(h.os, 'rename', wraps=os.rename) as move:
            result = self.apply(plan, sha)
        self.assertEqual(move.call_count, 1)
        self.assertEqual(result['outcome'], 'SAVED_AND_CACHE_SCAN_CLEAN')
        self.assertFalse(result['atime_ctime_preservation_claim'])
        self.assertFalse(self.cache.exists())
        saved = Path(result['destination'])
        self.assertEqual(h.cache_manifest(saved), before)
        for name, data in self.original.items():
            self.assertEqual((saved/name).read_bytes(), data)
        self.assertTrue((plan.parent/'RESTORE.txt').is_file())
        self.assertFalse(os.path.lexists(self.cache))
        os.rename(saved, self.cache)  # Test-owned explicit restore with empty destination only.
        self.assertEqual(h.cache_manifest(self.cache), before)

    def test_unknown_cache_file_refused_before_any_move(self):
        (self.cache/'unknown.bin').write_bytes(b'must remain')
        with self.assertRaises(h.Refusal):
            self.plan()
        self.unchanged()
        self.assertEqual((self.cache/'unknown.bin').read_bytes(), b'must remain')

    def test_other_cache_directory_refused(self):
        (self.root/'frontend'/'__pycache__').mkdir()
        with self.assertRaises(h.Refusal):
            self.plan()
        self.unchanged()

    def test_loose_bytecode_refused(self):
        (self.root/'scripts'/'loose.PYC').write_bytes(b'unknown')
        with self.assertRaises(h.Refusal):
            self.plan()
        self.unchanged()

    def test_missing_expected_cache_file_refused(self):
        name = next(iter(h.FILES))
        os.rename(self.cache/name, self.root/name)
        with self.assertRaises(h.Refusal):
            self.plan()
        self.assertTrue((self.root/name).is_file())

    def test_untracked_corresponding_python_source_refused(self):
        self.tracked.pop(next(iter(self.tracked)))
        with self.assertRaises(h.Refusal):
            self.plan()
        self.unchanged()

    def test_stale_source_timestamp_refused_without_moving_cache(self):
        path=self.root/next(iter(h.FILES.values()))
        os.utime(path, ns=(1700000002000000000,1700000002000000000))
        with self.assertRaises(h.Refusal):
            self.plan()
        self.unchanged()

    def test_nonderived_payload_with_correct_name_and_source_is_refused(self):
        name=next(iter(h.FILES))
        altered=self.original[name]+b'not-derived-trailing-bytes'
        (self.cache/name).write_bytes(altered)
        with self.assertRaises(h.Refusal):
            self.plan()
        self.assertEqual((self.cache/name).read_bytes(),altered)

    def test_hash_based_bytecode_is_refused_by_exact_timestamp_contract(self):
        name=next(iter(h.FILES))
        source=self.root/h.FILES[name]
        py_compile.compile(str(source),cfile=str(self.cache/name),dfile=str(source.resolve()),doraise=True,
                           invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH)
        raw=(self.cache/name).read_bytes()
        with self.assertRaises(h.Refusal):
            self.plan()
        self.assertEqual((self.cache/name).read_bytes(),raw)

    def test_bytecode_compiled_with_wrong_absolute_filename_is_refused(self):
        name=next(iter(h.FILES))
        source=self.root/h.FILES[name]
        py_compile.compile(str(source),cfile=str(self.cache/name),dfile=str(self.root/'wrong.py'),doraise=True,
                           invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)
        raw=(self.cache/name).read_bytes()
        with self.assertRaises(h.Refusal):
            self.plan()
        self.assertEqual((self.cache/name).read_bytes(),raw)

    def test_derived_validation_compiles_but_never_executes_source_or_cache(self):
        name=next(iter(h.FILES))
        source=self.root/h.FILES[name]
        marker=self.root/'MUST_NOT_BE_CREATED'
        source.write_text('from pathlib import Path\nPath('+repr(str(marker))+').write_bytes(b"executed")\n',encoding='utf-8')
        py_compile.compile(str(source),cfile=str(self.cache/name),dfile=str(source.resolve()),doraise=True,
                           invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)
        self.assertFalse(marker.exists())
        self.plan()
        self.assertFalse(marker.exists())

    def test_other_interpreter_cache_tag_refused(self):
        changed={}
        for name,path in h.FILES.items():
            wrong=name.replace('.'+sys.implementation.cache_tag+'.','.cpython-999.')
            os.rename(self.cache/name,self.cache/wrong)
            changed[wrong]=path
        with patch.object(h,'FILES',changed),self.assertRaises(h.Refusal):
            self.plan()
        self.assertEqual(set(p.name for p in self.cache.iterdir()),set(changed))

    def test_nonregular_source_tracking_mode_refused(self):
        self.tracked[next(iter(self.tracked))]['mode'] = '120000'
        with self.assertRaises(h.Refusal):
            self.plan()
        self.unchanged()

    def test_symlink_cache_file_refused_without_following_target(self):
        name = next(iter(h.FILES))
        saved = self.root/'original-cache-file'
        os.rename(self.cache/name, saved)
        target = self.root/'outside-target'
        target.write_bytes(b'foreign bytes remain')
        os.symlink(target, self.cache/name)
        with self.assertRaises(h.Refusal):
            self.plan()
        self.assertEqual(target.read_bytes(), b'foreign bytes remain')
        self.assertTrue((self.cache/name).is_symlink())

    def test_symlink_cache_directory_refused(self):
        actual = self.root/'real-cache'
        os.rename(self.cache, actual)
        os.symlink(actual, self.cache, target_is_directory=True)
        with self.assertRaises(h.Refusal):
            self.plan()
        self.assertEqual(set(p.name for p in actual.iterdir()), set(h.FILES))

    def test_symlink_scope_refused(self):
        actual = self.root/'real-scripts'
        os.rename(self.root/'scripts', actual)
        os.symlink(actual, self.root/'scripts', target_is_directory=True)
        with self.assertRaises(h.Refusal):
            self.plan()
        self.unchanged()

    def test_symlink_root_refused(self):
        alias = self.root.parent/(uuid.uuid4().hex+'-alias')
        os.symlink(self.root, alias, target_is_directory=True)
        with self.assertRaises(h.Refusal):
            h.inventory(alias, self.tracked)
        self.unchanged()

    def test_parent_traversal_root_refused(self):
        attempted = self.root/'backend'/'..'
        with self.assertRaises(h.Refusal):
            h.inventory(attempted, self.tracked)
        self.unchanged()

    def test_plan_outside_private_namespace_refused(self):
        plan, sha = self.plan()
        foreign = self.root/'foreign-plan.json'
        foreign.write_bytes(plan.read_bytes())
        with self.assertRaises(h.Refusal):
            self.apply(foreign, sha)
        self.unchanged()

    def test_tampered_plan_parent_escape_refused_even_with_matching_new_hash(self):
        plan, _ = self.plan()
        data = json.loads(plan.read_text())
        data['cache'] = '../escape'
        raw = json.dumps(data).encode()
        plan.write_bytes(raw)  # Own synthetic plan only.
        with self.assertRaises(h.Refusal):
            self.apply(plan, hashlib.sha256(raw).hexdigest())
        self.unchanged()

    def test_plan_hash_mismatch_refused(self):
        plan, _ = self.plan()
        with self.assertRaises(h.Refusal):
            self.apply(plan, '0'*64)
        self.unchanged()

    def test_destination_collision_refused_before_move(self):
        plan, sha = self.plan()
        saved = plan.parent/'saved-cache'
        saved.mkdir()
        (saved/'keep').write_bytes(b'never overwrite')
        with self.assertRaises(h.Refusal), patch.object(h.os, 'rename', wraps=os.rename) as move:
            self.apply(plan, sha)
        self.assertEqual(move.call_count, 0)
        self.unchanged()
        self.assertEqual((saved/'keep').read_bytes(), b'never overwrite')

    def test_changed_source_hash_refused_before_any_move(self):
        plan, sha = self.plan()
        name = next(iter(h.FILES))
        (self.cache/name).write_bytes(b'newly generated; must stay')
        with self.assertRaises(h.Refusal), patch.object(h.os, 'rename', wraps=os.rename) as move:
            self.apply(plan, sha)
        self.assertEqual(move.call_count, 0)
        self.assertEqual((self.cache/name).read_bytes(), b'newly generated; must stay')

    def test_tracked_identity_change_refused(self):
        plan, sha = self.plan()
        self.tracked[next(iter(self.tracked))]['blob'] = '2'*40
        with self.assertRaises(h.Refusal):
            self.apply(plan, sha)
        self.unchanged()

    def test_failure_before_rename_has_honest_journal_and_preserves_source(self):
        plan, sha = self.plan()
        with patch.object(h.os, 'rename', side_effect=OSError('owned synthetic rename failure')):
            result = self.apply(plan, sha)
        self.assertEqual(result['outcome'], 'PARTIAL_FAILURE_PRESERVED')
        self.assertFalse(result['moved'])
        self.unchanged()
        events=[json.loads(v)['event'] for v in (plan.parent/'journal.jsonl').read_text().splitlines()]
        self.assertEqual(events, ['move_intended','failure'])

    def test_failure_after_real_rename_keeps_quarantine_without_rollback(self):
        plan, sha = self.plan()
        original = h.cache_manifest
        def fail_after(path):
            if path.name == 'saved-cache':
                raise OSError('owned synthetic verification failure')
            return original(path)
        with patch.object(h, 'cache_manifest', side_effect=fail_after):
            result = self.apply(plan, sha)
        self.assertEqual(result['outcome'], 'PARTIAL_FAILURE_PRESERVED')
        self.assertTrue(result['moved'])
        self.assertFalse(self.cache.exists())
        for name, data in self.original.items():
            self.assertEqual((plan.parent/'saved-cache'/name).read_bytes(), data)
        self.assertFalse(result['automatic_rollback'])
        events=[json.loads(v)['event'] for v in (plan.parent/'journal.jsonl').read_text().splitlines()]
        self.assertEqual(events, ['move_intended','moved','failure'])

    def test_recreated_cache_is_detected_and_never_removed_or_overwritten(self):
        plan, sha = self.plan()
        name = next(iter(h.FILES))
        def recreate():
            self.cache.mkdir()
            (self.cache/name).write_bytes(b'new process cache: preserve')
        result = self.apply(plan, sha, recreate)
        self.assertEqual(result['outcome'], 'SAVED_CACHE_RECREATED_NOT_CLEAN')
        self.assertFalse(result['cache_scan_clean'])
        self.assertTrue(result['source_cache_recreated'])
        self.assertEqual((self.cache/name).read_bytes(), b'new process cache: preserve')
        for filename, data in self.original.items():
            self.assertEqual((plan.parent/'saved-cache'/filename).read_bytes(), data)

    def test_guard_recheck_failure_after_move_is_honest_and_preserved(self):
        plan, sha = self.plan()
        def revoked():
            raise h.Refusal('owned fixture gate changed')
        result = self.apply(plan, sha, revoked)
        self.assertTrue(result['moved'])
        self.assertEqual(result['outcome'], 'PARTIAL_FAILURE_PRESERVED')
        self.assertFalse(self.cache.exists())
        self.assertTrue((plan.parent/'saved-cache').is_dir())

    def test_quarantine_cannot_be_repeated_or_overwrite_a_prior_journal(self):
        plan, sha = self.plan()
        self.assertTrue(self.apply(plan, sha)['cache_scan_clean'])
        raw=(plan.parent/'journal.jsonl').read_bytes()
        with self.assertRaises(h.Refusal):
            self.apply(plan, sha)
        self.assertEqual((plan.parent/'journal.jsonl').read_bytes(), raw)

    def test_gate_uses_exact_original_status_and_rejects_each_bad_identity(self):
        calls=[]
        good={
            ('git','rev-parse','--show-toplevel'):str(self.root),
            ('git','rev-parse','HEAD'):h.HEAD,
            ('git','rev-parse','HEAD^{tree}'):h.TREE,
            ('git','branch','--show-current'):h.BRANCH,
            ('git','status','--porcelain=v1','--untracked-files=no'):'',
            (sys.executable,'-B','scripts/production_release_guard.py','status'):'{"active":false}',
            ('git','ls-files','--stage','--',*h.FILES.values()):'\n'.join(f'100644 {"1"*40} 0\t{p}' for p in h.FILES.values()),
        }
        def output(root,*args):
            self.assertEqual(root,self.root)
            calls.append(args)
            return good[args]
        source_blobs={p:(self.root/p).read_bytes() for p in h.FILES.values()}
        def blob(root,*args):
            self.assertEqual(args[:2],('git','show'))
            self.assertEqual(root,self.root)
            return source_blobs[args[2].removeprefix('HEAD:')]
        with patch.object(h,'run',side_effect=output),patch.object(h,'run_bytes',side_effect=blob):
            self.assertEqual(h.gate(self.root),self.tracked)
        self.assertIn((sys.executable,'-B','scripts/production_release_guard.py','status'),calls)
        changes=[
            (('git','rev-parse','--show-toplevel'),str(self.root.parent)),
            (('git','rev-parse','HEAD'),'0'*40),
            (('git','rev-parse','HEAD^{tree}'),'0'*40),
            (('git','branch','--show-current'),'codex/unrelated'),
            (('git','status','--porcelain=v1','--untracked-files=no'),' M tracked.py'),
            ((sys.executable,'-B','scripts/production_release_guard.py','status'),'{"active":true}'),
            ((sys.executable,'-B','scripts/production_release_guard.py','status'),'{"active":0}'),
            ((sys.executable,'-B','scripts/production_release_guard.py','status'),'{"active":false,"incomplete_lease_directory":true}'),
        ]
        for key,bad in changes:
            with self.subTest(key=key,bad=bad),patch.dict(good,{key:bad}),patch.object(h,'run',side_effect=output),patch.object(h,'run_bytes',side_effect=blob):
                with self.assertRaises(h.Refusal):
                    h.gate(self.root)
        first=next(iter(h.FILES.values()))
        with patch.dict(source_blobs,{first:b'not the actual source'}),patch.object(h,'run',side_effect=output),patch.object(h,'run_bytes',side_effect=blob):
            with self.assertRaisesRegex(h.Refusal,'bytes differ'):
                h.gate(self.root)
        key=('git','ls-files','--stage','--',*h.FILES.values())
        changed=good[key].replace('100644','100755',1)
        with patch.dict(good,{key:changed}),patch.object(h,'run',side_effect=output),patch.object(h,'run_bytes',side_effect=blob):
            with self.assertRaisesRegex(h.Refusal,'Git mode differs'):
                h.gate(self.root)


if __name__=='__main__':
    unittest.main(verbosity=2)
