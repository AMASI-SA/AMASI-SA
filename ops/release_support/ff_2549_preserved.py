"""Exact reviewed fast-forward with private original-file verification only."""
import collections
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tarfile

ROOT = Path('/app')
OLD = 'c6a40a9a17ced4efed7033b83ac98c48b8d9afe8'
MERGED = '935a19c1d5fd50dac00ebb5a2111aa8c64f96c6f'
SOURCE = 'ed31239ddc9206de1f2800c039911d1177109ed4'
INTENT = 'e7fe90772dfcd9a73723234d8f362820c23eea39'
BASE = ROOT / '.release-preserved/whatsapp-settings-save-2549-files-20261221-01'
NAME_METADATA = '.emergent/stripped_env_names'


def sha(path):
    result = hashlib.sha256()
    with path.open('rb') as stream:
        while chunk := stream.read(1024 * 1024):
            result.update(chunk)
    return result.hexdigest()


def git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT, text=True).strip()


def originals(payload, phase):
    differences = []
    for name, record in payload['records'].items():
        path = ROOT / name
        info = path.lstat()
        assert stat.S_IMODE(info.st_mode) == record['mode'], 'original_mode_drift'
        if record['kind'] == 'symlink':
            assert stat.S_ISLNK(info.st_mode) and os.readlink(path) == record['target'], 'original_symlink_drift'
        else:
            assert stat.S_ISREG(info.st_mode), 'original_type_drift'
            if sha(path) != record['sha256']:
                differences.append(name)
    assert not differences or differences == [NAME_METADATA], 'material_original_content_drift'
    result = {'records': len(payload['records']), 'exact_records': len(payload['records']) - len(differences), 'actual_env_unchanged': True}
    if differences:
        with tarfile.open(BASE / 'baseline.tar', 'r') as packet:
            old = packet.extractfile(NAME_METADATA).read()
        current = (ROOT / NAME_METADATA).read_bytes()
        old_names = old.decode().split()
        new_names = current.decode().split()
        assert all(re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]*', name) for name in old_names + new_names), 'invalid_name_metadata'
        assert set(old_names) == set(new_names), 'metadata_name_set_drift'
        before, after = collections.Counter(old_names), collections.Counter(new_names)
        assert all(after[name] >= count for name, count in before.items()), 'metadata_entry_removed'
        copy = BASE / (phase + '-name-metadata.current')
        with copy.open('xb') as stream:
            stream.write(current)
        os.chmod(copy, 0o600)
        result.update(duplicate_only_name_metadata=True, old_entries=len(old_names), current_entries=len(new_names), current_copy_sha256=sha(copy))
    return result


def main():
    assert Path.cwd() == ROOT and ROOT.resolve() == ROOT, 'official_app_required'
    assert BASE.is_dir() and not BASE.is_symlink(), 'private_baseline_required'
    manifest, archive = BASE / 'baseline.json', BASE / 'baseline.tar'
    assert sha(manifest) == 'ef31957a61ca836ddfefbab2a831cbb68da166b0d2a8b2f7edba6987d678fb2f', 'baseline_manifest_drift'
    payload = json.loads(manifest.read_text())
    assert sha(archive) == payload['archive_sha256'] == 'a1c03565e568e9f6df948893b6c5a7c37fbd2e5a5ceea25910d9d5226b591df5', 'baseline_archive_drift'
    assert payload['head'] == OLD and len(payload['records']) == 1507 and len(payload['env_paths']) == 2, 'unexpected_baseline'
    status = subprocess.run([sys.executable, '-B', 'scripts/production_release_guard.py', 'status'], cwd=ROOT, capture_output=True, text=True, check=True)
    assert json.loads(status.stdout)['active'] is False, 'release_lease_active'
    assert git('branch', '--show-current') == 'hotfix/prod-snap-meta-final', 'wrong_branch'
    assert git('rev-parse', 'HEAD') == OLD and not git('status', '--porcelain', '--untracked-files=no'), 'workspace_changed'
    subprocess.run(['git', 'fetch', '--quiet', 'origin', 'hotfix/prod-snap-meta-final'], cwd=ROOT, check=True)
    assert git('rev-parse', 'origin/hotfix/prod-snap-meta-final') == MERGED, 'origin_advanced'
    assert git('rev-parse', MERGED + '^{tree}') == git('rev-parse', INTENT + '^{tree}'), 'unreviewed_merge_tree'
    subprocess.run(['git', 'merge-base', '--is-ancestor', SOURCE, MERGED], cwd=ROOT, check=True)
    assert git('diff', '--name-only', SOURCE, MERGED) == 'release/release-intent-v5.json', 'post_source_change'
    collisions = set(git('diff', '--name-only', OLD, MERGED).splitlines()).intersection(payload['records'])
    assert not collisions, 'original_file_collision'
    os.umask(0o077)
    before = originals(payload, 'before-ff')
    subprocess.run(['git', 'merge', '--ff-only', MERGED], cwd=ROOT, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert git('rev-parse', 'HEAD') == MERGED and not git('status', '--porcelain', '--untracked-files=no'), 'post_ff_workspace_changed'
    after = originals(payload, 'after-ff')
    proof = {'observed_at': datetime.datetime.now(datetime.timezone.utc).isoformat(), 'source_a': SOURCE, 'intent_b': INTENT, 'deployment_d': MERGED, 'tracked_clean': True, 'guard_active_before': False, 'merged_tree_equals_b': True, 'a_ancestor': True, 'post_a_intent_only': True, 'before_ff': before, 'after_ff': after, 'env_count': len(payload['env_paths']), 'baseline_sha256': sha(manifest), 'archive_sha256': sha(archive)}
    path = BASE / 'ff-proof.json'
    with path.open('x', encoding='utf-8') as stream:
        json.dump(proof, stream, indent=2)
        stream.write('\n')
    print(json.dumps(dict(proof, proof_path=str(path), proof_sha256=sha(path))))


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print(json.dumps({'fast_forward_complete': False, 'error_class': type(error).__name__, 'code': str(error) if isinstance(error, AssertionError) else 'fast_forward_failed'}))
        raise SystemExit(1)
