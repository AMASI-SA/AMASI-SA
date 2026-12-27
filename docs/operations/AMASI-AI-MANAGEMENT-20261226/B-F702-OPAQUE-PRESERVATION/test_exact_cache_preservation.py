"""UUID data-only core tests; no /app, real Git project/guard or provider."""
import sys
sys.dont_write_bytecode=True
import ast
import hashlib
import importlib._bootstrap_external
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest

BASE=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location('exact_cache_wrapper',BASE/'preserve_exact_cache_pair.py')
w=importlib.util.module_from_spec(spec)
spec.loader.exec_module(w)
V1=BASE/'bytecode_quarantine.py'
if not V1.exists():V1=BASE.parent/'release_checks_bytecode_helper'/'bytecode_quarantine.py'
v=w.load_v1(V1)
CREATED_FIXTURES=[]


class ExactDataTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(tempfile.mkdtemp(prefix='amasi-ep-',dir='/tmp' if os.name=='posix' else None))
        CREATED_FIXTURES.append(str(self.root))
        for name in ('backend','frontend','scripts','.github'):(self.root/name).mkdir()
        self.cache=self.root/w.CACHE;self.cache.mkdir()
        self.data={name:(b'OPAQUE_FIXTURE_ONLY\x00'+bytes([i])*127) for i,name in enumerate(w.PINS)}
        for name,raw in self.data.items():
            (self.cache/name).write_bytes(raw)
            os.utime(self.cache/name,ns=(1700000000000000000,1700000000000000000))
        self.pins={name:{'sha256':hashlib.sha256(raw).hexdigest(),'bytes':len(raw)} for name,raw in self.data.items()}
        self.context={'M':w.M,'tree':w.TREE,'branch':w.BRANCH,'source_proof':{'fixture':'not live Git proof'},
                      'source_only_original_status':{'status':{'active':False},'fixture_only':True}}

    def plan(self):
        result=w.inventory(self.root,v,self.pins,self.context)
        return Path(result['plan']),result['plan_sha256']

    def preserve(self,p,sha,recheck=lambda:{'fixture_only':True}):
        return w.preserve(self.root,v,self.pins,self.context,p,sha,recheck)

    def original_present(self):
        for name,raw in self.data.items():self.assertEqual((self.cache/name).read_bytes(),raw)

    def test_inventory_is_data_labelled_and_never_moves(self):
        p,sha=self.plan()
        plan=json.loads(p.read_bytes())
        self.assertEqual(plan['purpose'],w.PURPOSE)
        self.assertEqual(plan['pins'],self.pins)
        self.assertEqual(hashlib.sha256(p.read_bytes()).hexdigest(),sha)
        self.assertFalse((p.parent/'untrusted-cache-data').exists())
        self.original_present()

    def test_actual_atomic_preservation_keeps_bytes_stable_metadata_and_no_code_claim(self):
        before=v['cache_manifest'](self.cache)
        p,sha=self.plan();result=self.preserve(p,sha)
        self.assertTrue(result['cache_scan_clean'])
        self.assertFalse(result['derivation_or_code_acceptance_asserted'])
        self.assertTrue(result['original_full_build_and_manifests_still_required'])
        self.assertFalse(result['atime_ctime_preservation_claim'])
        self.assertEqual(result['after'],before)
        self.assertFalse(self.cache.exists())
        for name,raw in self.data.items():self.assertEqual((Path(result['destination'])/name).read_bytes(),raw)
        self.assertTrue((p.parent/'journal.jsonl').is_file())

    def test_wrong_exact_pin_refuses_before_new_session_or_move(self):
        self.pins[next(iter(self.pins))]['sha256']='0'*64
        with self.assertRaisesRegex(RuntimeError,'SHA differs'):self.plan()
        self.original_present()
        self.assertFalse((self.root/w.CONTROL).exists())

    def test_unknown_entry_is_not_moved(self):
        (self.cache/'unknown.bin').write_bytes(b'preserve this unknown in place')
        with self.assertRaises(v['Refusal']):self.plan()
        self.original_present()
        self.assertEqual((self.cache/'unknown.bin').read_bytes(),b'preserve this unknown in place')

    def test_namespace_collision_does_not_overwrite_or_move(self):
        p,sha=self.plan()
        destination=p.parent/'untrusted-cache-data';destination.mkdir()
        (destination/'marker').write_bytes(b'existing')
        with self.assertRaisesRegex(RuntimeError,'collision'):self.preserve(p,sha)
        self.original_present()
        self.assertEqual((destination/'marker').read_bytes(),b'existing')

    def test_pair_changed_since_inventory_is_refused_without_move(self):
        p,sha=self.plan();name=next(iter(self.data))
        (self.cache/name).write_bytes(b'new bytes stay here')
        with self.assertRaises(RuntimeError):self.preserve(p,sha)
        self.assertEqual((self.cache/name).read_bytes(),b'new bytes stay here')
        self.assertFalse((p.parent/'journal.jsonl').exists())

    def test_post_move_error_is_journaled_without_rollback_or_loss(self):
        p,sha=self.plan()
        def changed_gate():raise RuntimeError('fixture fence changed after rename')
        result=self.preserve(p,sha,changed_gate)
        self.assertTrue(result['moved'])
        self.assertFalse(result['automatic_rollback'])
        self.assertEqual(result['outcome'],'PARTIAL_PRESERVATION_STOP_INSPECT_JOURNAL')
        self.assertFalse(self.cache.exists())
        for name,raw in self.data.items():self.assertEqual((p.parent/'untrusted-cache-data'/name).read_bytes(),raw)
        events=[json.loads(x)['event'] for x in (p.parent/'journal.jsonl').read_text().splitlines()]
        self.assertEqual(events,['preservation_intended','moved_as_untrusted_data','failure'])

    def test_regenerated_cache_is_retained_and_not_mislabeled_clean(self):
        p,sha=self.plan();name=next(iter(self.data))
        def regenerate():
            self.cache.mkdir();(self.cache/name).write_bytes(b'new cache must remain')
            return {'fixture_only':True}
        result=self.preserve(p,sha,regenerate)
        self.assertFalse(result['cache_scan_clean'])
        self.assertEqual(result['remaining_cache_paths'],[w.CACHE])
        self.assertEqual((self.cache/name).read_bytes(),b'new cache must remain')
        for filename,raw in self.data.items():self.assertEqual((p.parent/'untrusted-cache-data'/filename).read_bytes(),raw)

    def test_changed_plan_with_matching_new_hash_cannot_escape(self):
        p,_=self.plan();plan=json.loads(p.read_bytes());plan['cache']='../escape'
        raw=json.dumps(plan).encode();p.write_bytes(raw)
        with self.assertRaises(RuntimeError):self.preserve(p,hashlib.sha256(raw).hexdigest())
        self.original_present()

    def test_same_plan_cannot_be_repeated(self):
        p,sha=self.plan();self.assertTrue(self.preserve(p,sha)['cache_scan_clean'])
        journal=(p.parent/'journal.jsonl').read_bytes()
        with self.assertRaises(RuntimeError):self.preserve(p,sha)
        self.assertEqual((p.parent/'journal.jsonl').read_bytes(),journal)

    def test_frozen_v1_has_not_changed_and_classifier_gate_scan_are_never_called(self):
        self.assertEqual(hashlib.sha256(V1.read_bytes()).hexdigest(),w.V1_SHA)
        tree=ast.parse((BASE/'preserve_exact_cache_pair.py').read_bytes())
        calls=[n.func.slice.value for n in ast.walk(tree) if isinstance(n,ast.Call) and isinstance(n.func,ast.Subscript) and isinstance(n.func.slice,ast.Constant)]
        self.assertFalse(set(calls)&{'gate','scan','validate_derived'})
        args=[n for n in ast.walk(tree) if isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute) and n.func.attr=='add_argument']
        options=[n.args[0].value for n in args if n.args and isinstance(n.args[0],ast.Constant)]
        self.assertFalse(set(options)&{'--root','--pins','--allow-unknown','--test-mode','--allow-derived'})

    def test_wrapper_source_only_status_builder_ignores_own_fixture_poison_cache(self):
        module=self.root/'scripts'/'fixture_status_module.py'
        module.write_bytes(b'ACTIVE = False\n')
        cache=Path(importlib.util.cache_from_source(str(module)));cache.parent.mkdir()
        marker=self.root/'SHOULD_NOT_EXIST'
        code=compile('from pathlib import Path\nPath('+repr(str(marker))+').write_bytes(b"cache ran")\nACTIVE = True\n',str(module),'exec')
        payload=importlib._bootstrap_external._code_to_timestamp_pyc(code,int(module.stat().st_mtime),module.stat().st_size)
        cache.write_bytes(payload)
        (self.root/'scripts'/'production_release_guard.py').write_text('import json,fixture_status_module\nprint(json.dumps({"active":fixture_status_module.ACTIVE}))\n',encoding='utf-8')
        receipt=w.source_only_status(self.root)  # Synthetic guard only, never actual M/app.
        self.assertEqual(receipt['status'],{'active':False})
        self.assertEqual(receipt['argv'][1:3],['-B','-X'])
        self.assertTrue(receipt['prefix_nonexistent_before_and_after'])
        self.assertFalse(marker.exists())
        self.assertEqual(cache.read_bytes(),payload)


if __name__=='__main__':unittest.main(verbosity=2)
