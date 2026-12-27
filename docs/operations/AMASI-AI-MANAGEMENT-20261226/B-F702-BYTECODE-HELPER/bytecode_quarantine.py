#!/usr/bin/env python3
"""One reviewed f702 cache only. Inventory never moves; quarantine never deletes.

Production CLI has no root/identity/test-mode override. Review its inventory
plan SHA before the separate quarantine command. No protection is claimed
against a malicious concurrent writer with the same UID in the private session.
"""
import sys
sys.dont_write_bytecode = True

import argparse
import hashlib
import importlib._bootstrap_external
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import uuid

ROOT = Path('/app')
HEAD = '2364c6186b9d7c78938e2db895b367c15964e496'
TREE = '645a3fb1ba3eecf6e001738466a93023f0b87b7d'
BRANCH = 'hotfix/prod-snap-meta-final'
SCOPES = ('backend', 'frontend', 'scripts', '.github')
CACHE = 'backend/__pycache__'
CONTROL = '.amasi-f702-release-2364c618'
FILES = {
    'frontend_build_identity.cpython-311.pyc': 'backend/frontend_build_identity.py',
    'release_protocol_v5.cpython-311.pyc': 'backend/release_protocol_v5.py',
}


class Refusal(RuntimeError):
    pass


def require(condition, reason):
    if not condition:
        raise Refusal(reason)


def real_root(root):
    require(root.is_absolute() and '..' not in root.parts, 'root must be absolute without parent traversal')
    require(root == root.resolve(strict=True), 'root or ancestor is a symlink')
    require(stat.S_ISDIR(root.lstat().st_mode), 'root is not a directory')


def meta(path):
    s = path.lstat()
    require(not stat.S_ISLNK(s.st_mode), 'symlink refused: ' + str(path))
    return {'device': s.st_dev, 'inode': s.st_ino, 'size': s.st_size,
            'mode': stat.S_IMODE(s.st_mode), 'mtime_ns': s.st_mtime_ns,
            'uid': s.st_uid, 'gid': s.st_gid, 'nlink': s.st_nlink}


def file_record(path):
    before = meta(path)
    require(stat.S_ISREG(path.lstat().st_mode), 'non-regular cache file')
    fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
    with os.fdopen(fd, 'rb') as stream:
        s = os.fstat(stream.fileno())
        require((s.st_dev, s.st_ino) == (before['device'], before['inode']), 'file identity changed before read')
        checksum = hashlib.sha256()
        for chunk in iter(lambda: stream.read(65536), b''):
            checksum.update(chunk)
    require(meta(path) == before, 'file changed during inventory')
    return {**before, 'sha256': checksum.hexdigest()}


def cache_manifest(cache):
    before = meta(cache)
    require(stat.S_ISDIR(cache.lstat().st_mode), 'cache is not a directory')
    children = sorted(p.name for p in cache.iterdir())
    require(children == sorted(FILES), 'cache is not the exact reviewed two-file set')
    records = {name: file_record(cache / name) for name in children}
    require(meta(cache) == before, 'cache directory changed during inventory')
    return {'directory': before, 'files': records}


def observed_times(cache):
    def times(path):
        s = path.lstat()
        require(not stat.S_ISLNK(s.st_mode), 'symlink in time observations')
        return {'atime_ns': s.st_atime_ns, 'ctime_ns': s.st_ctime_ns}
    return {'directory': times(cache), 'files': {name: times(cache / name) for name in FILES}}


def safe_control(control):
    s = control.lstat()
    require(stat.S_ISDIR(s.st_mode) and not control.is_symlink() and control.resolve() == control,
            'unsafe control directory')
    if os.name == 'posix':
        require(s.st_uid == os.geteuid() and not stat.S_IMODE(s.st_mode) & 0o022,
                'control is not owned or is writable by group/others')


def validate_derived(root, cache):
    """Exact timestamp-pyc bytes, matching native release_protocol_v5:759-780.

    Never import/unmarshal cached bytes. The two reviewed names have optimize0.
    A different interpreter/cache tag, stale source, hash pyc or filename fails.
    """
    proof = {}
    for name, relative in FILES.items():
        source = root / relative
        require(name == source.stem + '.' + str(sys.implementation.cache_tag) + '.pyc', 'interpreter/cache tag differs')
        before = meta(source)
        source_bytes = source.read_bytes()
        code = compile(source_bytes, os.fspath(source.resolve(strict=True)), 'exec', dont_inherit=True, optimize=0)
        expected = importlib._bootstrap_external._code_to_timestamp_pyc(code, int(source.stat().st_mtime), len(source_bytes))
        actual = (cache / name).read_bytes()
        require(meta(source) == before, 'source changed while classifying derived cache')
        require(actual == expected, 'stale or non-derived bytecode: ' + name)
        proof[name] = {'source': relative, 'source_sha256': hashlib.sha256(source_bytes).hexdigest(),
                       'source_metadata': before, 'cache_sha256': hashlib.sha256(actual).hexdigest(),
                       'cache_tag': sys.implementation.cache_tag, 'exact_current_source_timestamp_pyc': True}
    return proof


def scan(root, tracked):
    real_root(root)
    for path in FILES.values():
        require(path in tracked and tracked[path]['mode'] in ('100644', '100755'), 'matching .py is not Git-tracked regular source')
        require(stat.S_ISREG((root / path).lstat().st_mode), 'matching .py is not regular source')
        require(not (root / path).is_symlink(), 'matching .py is a symlink')
    found = []
    def walk_error(error):
        raise error
    for scope in SCOPES:
        base = root / scope
        meta(base)
        require(stat.S_ISDIR(base.lstat().st_mode), 'scope is not a directory')
        for directory, dirs, names in os.walk(base, followlinks=False, onerror=walk_error):
            for name in list(dirs):
                child = Path(directory) / name
                require(not child.is_symlink(), 'symlink directory refused: ' + str(child))
                if name == '__pycache__':
                    found.append(child.relative_to(root).as_posix())
                    dirs.remove(name)
            for name in names:
                child = Path(directory) / name
                require(not child.is_symlink(), 'symlink file refused: ' + str(child))
                require(not name.lower().endswith(('.pyc', '.pyo')), 'loose bytecode refused: ' + str(child))
    require(found in ([], [CACHE]), 'unexpected cache directories')
    if not found:
        return None
    manifest = cache_manifest(root / CACHE)
    validate_derived(root, root / CACHE)
    require(cache_manifest(root / CACHE) == manifest, 'cache changed during derivation validation')
    return manifest


def run_bytes(root, *args):
    return subprocess.check_output(args, cwd=root, stderr=subprocess.PIPE, timeout=30)


def run(root, *args):
    return run_bytes(root, *args).decode('utf-8').strip()


def gate(root):
    real_root(root)
    require(Path(run(root, 'git', 'rev-parse', '--show-toplevel')) == root, 'not the real Git root')
    require(run(root, 'git', 'rev-parse', 'HEAD') == HEAD, 'HEAD differs from reviewed M2364')
    require(run(root, 'git', 'rev-parse', 'HEAD^{tree}') == TREE, 'tree differs from financial B')
    require(run(root, 'git', 'branch', '--show-current') == BRANCH, 'not the production branch')
    require(not run(root, 'git', 'status', '--porcelain=v1', '--untracked-files=no'), 'tracked files are dirty')
    tracked = {}
    for line in run(root, 'git', 'ls-files', '--stage', '--', *FILES.values()).splitlines():
        header, path = line.split('\t')
        mode, blob, stage = header.split()
        require(stage == '0', 'unmerged tracked source')
        tracked[path] = {'mode': mode, 'blob': blob}
    require(set(tracked) == set(FILES.values()), 'required source tracking is missing')
    for relative, entry in tracked.items():
        source = root / relative
        info = source.lstat()
        require(stat.S_ISREG(info.st_mode), 'tracked .py is not a regular file')
        git_mode = '100755' if info.st_mode & stat.S_IXUSR else '100644'
        require(git_mode == entry['mode'], 'actual .py Git mode differs from HEAD/index')
        require(source.read_bytes() == run_bytes(root, 'git', 'show', 'HEAD:' + relative),
                'actual .py bytes differ from HEAD')
    # -B prevents writes, not reads. Classify cache against verified source
    # BEFORE status imports these modules; unknown/stale payload stops here.
    scan(root, tracked)
    status = json.loads(run(root, sys.executable, '-B', 'scripts/production_release_guard.py', 'status'))
    require(isinstance(status, dict) and set(status) == {'active'} and status['active'] is False,
            'original guard is not unequivocally inactive')
    return tracked


def write_new(path, value):
    raw = (json.dumps(value, sort_keys=True, indent=2) + '\n').encode()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    return hashlib.sha256(raw).hexdigest()


def inventory(root, tracked):
    manifest = scan(root, tracked)
    require(manifest is not None, 'already clean: the reviewed cache is absent; no move needed')
    control = root / CONTROL
    if not control.exists():
        control.mkdir(mode=0o700)
    safe_control(control)
    session = control / ('bytecode-' + uuid.uuid4().hex)
    session.mkdir(mode=0o700)
    require(session.stat().st_dev == (root / CACHE).stat().st_dev, 'quarantine is not on the same filesystem')
    time_before = observed_times(root / CACHE)
    derivation = validate_derived(root, root / CACHE)
    require(all(derivation[name]['cache_sha256'] == row['sha256'] for name, row in manifest['files'].items()),
            'derivation and inventory differ')
    plan = {'version': 1, 'root': str(root), 'head': HEAD, 'tree': TREE, 'cache': CACHE,
            'session': session.name, 'tracked_source': tracked, 'before': manifest, 'derivation': derivation,
            'atime_ctime_observations': {'before_final_derivation_read': time_before,
                                         'after_final_derivation_read': observed_times(root / CACHE)}}
    sha = write_new(session / 'plan.json', plan)
    guide = ('RESTORE ONLY AFTER SEPARATE REVIEW: retain plan.json, after.json and journal.jsonl.\n'
             'Recheck the real root, reviewed source and original guard inactive. Verify saved-cache against before.\n'
             'The original backend/__pycache__ MUST be absent, and all destination parents must be real directories.\n'
             'Only then os.rename(saved-cache, original-cache) on this same filesystem, then verify the manifest.\n'
             'If original-cache exists or anything differs, STOP. Never delete, merge, overwrite or auto-rollback.\n')
    with (session / 'RESTORE.txt').open('x', encoding='utf-8') as stream:
        stream.write(guide)
    return {'plan': str(session / 'plan.json'), 'plan_sha256': sha, 'state': 'INVENTORY_ONLY_NO_MOVE'}


def quarantine(root, plan_path, reviewed_sha, tracked, recheck):
    real_root(root)
    require(re.fullmatch('[a-f0-9]{64}', reviewed_sha) is not None, 'invalid reviewed plan SHA')
    session = plan_path.parent
    require(plan_path.name == 'plan.json' and re.fullmatch('bytecode-[a-f0-9]{32}', session.name), 'invalid plan path')
    require(session.parent == root / CONTROL and session == session.resolve(strict=True), 'plan escapes private namespace')
    safe_control(session.parent)
    meta(plan_path)
    require(plan_path.stat().st_size <= 65536, 'plan too large')
    raw = plan_path.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == reviewed_sha, 'plan differs from reviewed SHA')
    plan = json.loads(raw)
    require(set(plan) == {'version', 'root', 'head', 'tree', 'cache', 'session', 'tracked_source', 'before', 'derivation', 'atime_ctime_observations'}, 'unknown plan fields')
    require(type(plan['version']) is int and (plan['version'], plan['root'], plan['head'], plan['tree'], plan['cache'], plan['session']) ==
            (1, str(root), HEAD, TREE, CACHE, session.name), 'plan identity or target differs')
    require(plan['tracked_source'] == tracked, 'tracked source proof changed')
    require(scan(root, tracked) == plan['before'], 'source inventory changed before any move')
    require(validate_derived(root, root / CACHE) == plan['derivation'], 'derived source proof changed')
    destination = session / 'saved-cache'
    require(set(p.name for p in session.iterdir()) == {'plan.json', 'RESTORE.txt'}, 'session collision; nothing moved')
    require(not os.path.lexists(destination), 'destination exists; nothing moved')
    s = session.lstat()
    require(stat.S_ISDIR(s.st_mode) and not session.is_symlink(), 'unsafe private session')
    if os.name == 'posix':
        require(stat.S_IMODE(s.st_mode) == 0o700 and s.st_uid == os.geteuid(), 'session is not private/owned')
    require(s.st_dev == plan['before']['directory']['device'], 'different filesystem')
    journal = (session / 'journal.jsonl').open('x', encoding='utf-8')
    def note(event, **fields):
        journal.write(json.dumps({'event': event, **fields}, sort_keys=True) + '\n')
        journal.flush()
        os.fsync(journal.fileno())
    moved = False
    try:
        note('move_intended', source=CACHE, destination=str(destination), plan_sha256=reviewed_sha,
             before=plan['before'], atime_ctime_observations=observed_times(root / CACHE))
        safe_control(session.parent)
        require(not os.path.lexists(destination), 'destination appeared before rename')
        require(cache_manifest(root / CACHE) == plan['before'], 'cache changed immediately before rename')
        os.rename(root / CACHE, destination)
        moved = True
        note('moved', atime_ctime_observations=observed_times(destination))
        after = cache_manifest(destination)
        require(after == plan['before'], 'post-move bytes/metadata differ; preserve quarantine')
        recheck()
        recreated = os.path.lexists(root / CACHE)
        clean = False if recreated else scan(root, tracked) is None
        result = {'outcome': 'SAVED_AND_CACHE_SCAN_CLEAN' if clean else 'SAVED_CACHE_RECREATED_NOT_CLEAN',
                  'moved': True, 'stable_metadata_and_hashes_preserved': True, 'source_cache_recreated': recreated,
                  'cache_scan_clean': clean, 'destination': str(destination), 'after': after,
                  'atime_ctime_observations_after_validation': observed_times(destination),
                  'atime_ctime_preservation_claim': False,
                  'full_source_package_acceptance': 'not assessed; original yarn build/full manifests still required'}
        note(result['outcome'])
    except Exception as error:
        result = {'outcome': 'PARTIAL_FAILURE_PRESERVED', 'moved': moved,
                  'destination_exists': os.path.lexists(destination), 'source_exists': os.path.lexists(root / CACHE),
                  'source_cache_recreated': moved and os.path.lexists(root / CACHE),
                  'error_type': type(error).__name__, 'error': str(error), 'automatic_rollback': False}
        note('failure', **result)
    finally:
        journal.close()
    write_new(session / 'after.json', result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('inventory')
    move = sub.add_parser('quarantine')
    move.add_argument('--plan', type=Path, required=True)
    move.add_argument('--plan-sha256', required=True)
    args = parser.parse_args()
    tracked = gate(ROOT)
    result = (inventory(ROOT, tracked) if args.command == 'inventory' else
              quarantine(ROOT, args.plan, args.plan_sha256, tracked, lambda: gate(ROOT)))
    print(json.dumps(result, sort_keys=True))
    return 0 if result.get('state') == 'INVENTORY_ONLY_NO_MOVE' or result.get('cache_scan_clean') is True else 3


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (Refusal, OSError, subprocess.SubprocessError, ValueError) as error:
        print(json.dumps({'outcome': 'STOPPED_INSPECT_SESSION_JOURNAL', 'error': str(error)}))
        raise SystemExit(2)
