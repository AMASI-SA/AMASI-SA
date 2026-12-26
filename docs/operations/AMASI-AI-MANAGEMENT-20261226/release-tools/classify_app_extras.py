"""Read-only existing extras classification; never validates 14ff as B4."""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import stat
import subprocess
import sys

sys.dont_write_bytecode = True
ROOT = Path('/app')
B = '6c6613330906ceeaf68631d02439695115f66d60'
BASE = '14ff3e48641983090b51736b68c5cfc74ced8454'
INTENT_SHA = '28a9ad2b48e05c99f752ffe94b140eabc2b1f63972594055c3f99312ca1b0682'
HELPER_BLOB = 'a68993d04a654c4fea62f0bf15b61620946b8080'
CLEANUP = ('frontend/node_modules', 'frontend/build', 'frontend/.release', 'backend/release_identity.json')


def git(*arguments):
    result = subprocess.run(['git', '-C', str(ROOT), *arguments], capture_output=True)
    if result.returncode:
        raise RuntimeError('readonly_git_input_unavailable:' + arguments[0])
    return result.stdout


def hidden_env(path):
    return any(part.casefold() == '.env' or part.casefold().startswith('.env.') for part in PurePosixPath(path).parts)


def inside(path, prefix):
    return path == prefix or path.startswith(prefix + '/')


parser = argparse.ArgumentParser()
parser.add_argument('--category', default='')
parser.add_argument('--offset', type=int, default=0)
parser.add_argument('--limit', type=int, default=40)
args = parser.parse_args()
assert 0 <= args.offset <= 100000 and 1 <= args.limit <= 100
assert ROOT.resolve(strict=True) == ROOT and not ROOT.is_symlink()
assert git('rev-parse', 'HEAD').decode().strip() == BASE, 'current_HEAD_changed_recheck_phase'
assert git('hash-object', 'backend/release_protocol_v5.py').decode().strip() == HELPER_BLOB
raw = git('cat-file', 'blob', B + ':release/release-intent-v5.json')
assert hashlib.sha256(raw).hexdigest() == INTENT_SHA, 'B4_intent_hash_mismatch'
intent = json.loads(raw)
assert intent['source_git_sha'] == '9feab1e9f053b0c03422b56beba5b3fede7adcf1'
sys.path.insert(0, str(ROOT / 'backend'))
import release_protocol_v5 as native

expected = {'backend/' + row['path'] for row in intent['backend_runtime_source']['files']}
expected.update('frontend/' + row['path'] for row in intent['frontend_source']['files'])
expected.update(row['path'] for row in intent['release_control_source']['files'])
existing = {}
for ignored in (False, True):
    command = ['ls-files', '--others', '--exclude-standard', '-z']
    if ignored:
        command += ['--ignored', '--', 'backend', 'scripts', '.github', 'frontend']
        command += [':(exclude)' + path for path in CLEANUP]
    for entry in git(*command).split(b'\0'):
        if entry:
            relative = entry.decode('utf-8', errors='surrogateescape')
            existing[relative] = ignored
assert len(existing) <= 100000, 'inventory_too_large_stop_without_partial_claim'

# Git does not report empty directories. Record cache/symlink directories as
# additional markers without following them or reading any file contents.
directory_markers = set()
for scope in ('backend', *native.RELEASE_CONTROL_REQUIRED_DIRECTORIES, *native.RELEASE_CONTROL_OPTIONAL_DIRECTORIES):
    start = ROOT / scope
    if not start.exists() and not start.is_symlink():
        continue
    if any(parent.is_symlink() for parent in (start, *start.parents) if parent != ROOT.parent):
        directory_markers.add(scope)
        continue
    for current, directories, _ in os.walk(start, followlinks=False):
        for name in list(directories):
            path = Path(current) / name
            relative = path.relative_to(ROOT).as_posix()
            if hidden_env(relative):
                directories.remove(name)
            elif name == '__pycache__' or path.is_symlink():
                directory_markers.add(relative)
                directories.remove(name)

rows = []
hidden = 0
for relative in sorted(set(existing) | directory_markers):
    if hidden_env(relative):
        hidden += 1
        continue
    path = ROOT / relative
    if any(parent.is_symlink() for parent in path.parents if parent.is_relative_to(ROOT) and parent != ROOT):
        rows.append({'path': relative, 'category': 'source_parent_symlink_rejected', 'bytes': None, 'kind': 'not_followed'})
        continue
    try:
        info = path.lstat()
    except OSError:
        rows.append({'path': relative, 'category': 'metadata_unavailable', 'bytes': None, 'kind': 'unknown'})
        continue
    kind = 'symlink' if stat.S_ISLNK(info.st_mode) else 'directory' if stat.S_ISDIR(info.st_mode) else 'file' if stat.S_ISREG(info.st_mode) else 'special'
    ignored = existing.get(relative)
    scope = 'backend' if inside(relative, 'backend') else 'frontend' if inside(relative, 'frontend') else 'control' if any(inside(relative, prefix) for prefix in (*native.RELEASE_CONTROL_REQUIRED_DIRECTORIES, *native.RELEASE_CONTROL_OPTIONAL_DIRECTORIES)) else 'outside'
    category = 'outside_source_manifest_scope'
    if any(inside(relative, prefix) for prefix in CLEANUP):
        category = 'adapter_generated_cleanup_path'
    elif scope != 'outside':
        local = relative.removeprefix('backend/') if scope == 'backend' else relative
        try:
            native.validate_source_path(local, 'extras classification')
            if kind == 'file':
                native.validated_source_git_mode(info.st_mode, label='extras classification', path=local)
            elif kind == 'directory':
                native._assert_safe_directory_mode(info.st_mode, label='extras classification', path=local)
            else:
                raise ValueError('source_entry_type')
        except ValueError:
            category = 'source_path_type_or_mode_rejected'
        else:
            if scope in {'backend', 'control'} and ('__pycache__' in PurePosixPath(relative).parts or path.suffix.casefold() in {'.pyc', '.pyo'}):
                category = 'source_bytecode_rejected_by_adapter'
            elif relative in expected:
                category = 'untracked_path_collides_with_B4_source'
            elif scope == 'backend':
                category = 'backend_unreviewed_source' if native.backend_runtime_source_path_included(local) else 'backend_official_exclusion'
            elif scope == 'control':
                category = 'control_unreviewed_source'
            elif ignored is False:
                category = 'frontend_untracked_dirty_check'
            else:
                category = 'frontend_ignored_not_in_reviewed_source'
    rows.append({'path': relative, 'category': category, 'scope': scope, 'kind': kind,
                 'bytes': info.st_size if kind == 'file' else None, 'git_ignored': ignored,
                 'directory_marker': relative in directory_markers})

selected = [row for row in rows if not args.category or row['category'] == args.category]
print(json.dumps({'read_only': True, 'current_HEAD': BASE, 'compared_intent_commit': B,
    'intent_sha256': INTENT_SHA, 'native_helper_git_blob': HELPER_BLOB,
    'only_existing_extras_classified': True, 'missing_B4_files_not_checked': True,
    'full_source_validation_performed': False, 'untracked_file_contents_or_data_hashes_read': False,
    'env_paths_and_contents_omitted': True, 'hidden_env_entries_count': hidden,
    'git_untracked_entries': len(existing), 'additional_directory_markers': len(directory_markers - set(existing)),
    'counts': dict(Counter(row['category'] for row in rows)),
    'selected_count': len(selected), 'offset': args.offset, 'limit': args.limit,
    'next_offset': args.offset + args.limit if args.offset + args.limit < len(selected) else None,
    'rows': selected[args.offset:args.offset + args.limit]}, ensure_ascii=True, indent=2))
