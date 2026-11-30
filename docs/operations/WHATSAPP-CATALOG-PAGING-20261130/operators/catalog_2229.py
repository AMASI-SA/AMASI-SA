#!/usr/bin/env python3
"""Evidence-only, fixed-release PR2229 operator; never a deployment input.

Run the reviewed copy outside /app. `plan` has no host effects; `preflight`
reads current source/remote/status only. `prepare` preserves generated state,
fast-forwards J to M if necessary, rehearses, and delegates the original guard's
prepare/prepublish. It never publishes. `verify` requires the operator's actual
new Deployment Succeeded ID/time and delegates the full original verifier.
Failures preserve backups and any owned lease. No automatic rollback or abort.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode = True
ROOT = Path('/app')
BRANCH = 'hotfix/prod-snap-meta-final'
REPOSITORY = 'AMASI-SA/AMASI-SA'
ORIGIN = 'https://mezansalla.com'
ACTOR = 'codex-catalog-2229-20261130'
A = 'de23783f6b250bc6121e1139f6a895801f142acd'
B = '1dcf4bcdb4c3a84769f9948c0e2168ac849ebfba'
J = '5560fe3706ea78f8ae59b19565587abaf43ebe0c'
M = 'e4dd3b1604cc80908788a8294bb1fb4b74369f32'
TREE = '638a014f1bc59a1c3effc6ce211458f4ba9e5dc2'
RUNTIME = 'rg5-d00e42b7d769b7bbfe8393850b00686560604c5c4b953b4bb81336010697f6e8'
INTENT_SHA256 = '9d501a7064c883d61842c5b91c829b936cf9d40c80cd743e1280cda9a94c7c6e'
INTENT = 'release/release-intent-v5.json'
TARGETS = ('frontend/build', 'frontend/.release',
           'backend/release_identity.json', 'frontend/node_modules')
DISPATCH_ENV = ('GITHUB_ACTIONS', 'GITHUB_SHA', 'GITHUB_WORKSPACE',
                'GITHUB_EVENT_NAME', 'GITHUB_EVENT_PATH')
TRUSTED = {
    'scripts/production_release_guard.py': '4e56f1f60f5f79931658b8f95a0aeb2269471025ca84f7e5b651cd284806349a',
    'scripts/emergent_deployment_adapter.py': '17a15c0bbfeebed20b8bc3d17e7fc385684f7b4c345a4e805b7095bb12abd3e4',
    'backend/frontend_build_identity.py': '7896dfa2c9b4fea8c426b47c5b75e331380c0a4a3f947028aa4f5afa101f9d87',
    'backend/release_protocol_v5.py': '1961ac18a5363ec425ceec4f98f96f611d378b09e19380d4756bd6776987d8ef',
}
RESERVE = 256 * 1024 * 1024
MAX_CAPTURE = 8 * 1024 * 1024
MAX_ENTRIES = 1_000_000
VISIBLE_STEPS = frozenset(('official-status', 'fetch-exact-remote', 'only-fast-forward',
                           'canonical-adapter', 'verify-frontend', 'verify-packages'))


class Blocked(RuntimeError):
    pass


def require(ok, code):
    if not ok:
        raise Blocked(code)


def now():
    return datetime.now(timezone.utc).isoformat()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode()


def pins():
    return dict(repository=REPOSITORY, branch=BRANCH, source_sha=A, intent_sha=B,
                source_base_sha=J, deployment_sha=M, tree=TREE,
                release_id=RUNTIME, intent_sha256=INTENT_SHA256, actor=ACTOR,
                protocol_version=5, origin=ORIGIN)


def safe_fd(path, flags=os.O_RDONLY):
    """Reject symlinks in every parent as well as the opened leaf."""
    path = Path(path)
    require(path.is_absolute() and '..' not in path.parts, 'UNSAFE_PATH')
    fd = os.open('/', os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.parts[1:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        return os.open(path.name, flags | os.O_NOFOLLOW, dir_fd=fd)
    finally:
        os.close(fd)


def read_bytes(path, limit=MAX_CAPTURE):
    with os.fdopen(safe_fd(path), 'rb') as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, 'UNSAFE_REGULAR_FILE')
        data = stream.read(limit + 1)
        require(len(data) <= limit, 'FILE_TOO_LARGE')
        return data


def private_json(path, value):
    fd, name = tempfile.mkstemp(prefix='.receipt-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(encoded(value) + b'\n')
            stream.flush()
            os.fsync(stream.fileno())
        require(not path.is_symlink(), 'RECEIPT_SYMLINK')
        os.replace(name, path)
        directory = safe_fd(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.lexists(name):
            os.unlink(name)


def identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns)


def fingerprint(path):
    before = path.lstat()
    item = {'mode': stat.S_IMODE(before.st_mode)}
    require(not item['mode'] & 0o7000, 'SPECIAL_PERMISSION_BITS')
    if stat.S_ISLNK(before.st_mode):
        item.update(type='symlink', link=os.readlink(path))
    elif stat.S_ISDIR(before.st_mode):
        item.update(type='directory')
    elif stat.S_ISREG(before.st_mode):
        require(before.st_nlink == 1, 'GENERATED_HARDLINK_UNSUPPORTED')
        h = hashlib.sha256()
        with os.fdopen(safe_fd(path), 'rb') as stream:
            require(identity(os.fstat(stream.fileno())) == identity(before), 'FILE_RACED')
            for block in iter(lambda: stream.read(1024 * 1024), b''):
                h.update(block)
            require(identity(os.fstat(stream.fileno())) == identity(before), 'FILE_RACED')
        item.update(type='file', bytes=before.st_size, sha256=h.hexdigest())
    else:
        raise Blocked('SPECIAL_GENERATED_FILE')
    require(identity(path.lstat()) == identity(before), 'FILE_RACED')
    return item


def generated_manifest(root):
    records, todo = {}, [(root, '.')]
    deadline = time.monotonic() + 900
    while todo:
        path, key = todo.pop()
        require(time.monotonic() < deadline and len(records) < MAX_ENTRIES,
                'BACKUP_INSPECTION_LIMIT')
        item = records[key] = fingerprint(path)
        if item['type'] == 'directory':
            fd = safe_fd(path, os.O_RDONLY | os.O_DIRECTORY)
            try:
                names = sorted(os.listdir(fd), reverse=True)
            finally:
                os.close(fd)
            for name in names:
                todo.append((path / name, name if key == '.' else key + '/' + name))
    return records


def reject_mounts(path):
    for line in Path('/proc/self/mountinfo').read_text().splitlines():
        point = re.sub(r'\\([0-7]{3})', lambda m: chr(int(m[1], 8)), line.split()[4])
        require(point != str(path) and not point.startswith(str(path) + '/'),
                'GENERATED_TARGET_CONTAINS_MOUNT')


def copy_regular(source, destination):
    before = Path(source).lstat()
    require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1, 'UNSAFE_COPY_SOURCE')
    with os.fdopen(safe_fd(source), 'rb') as src:
        require(identity(os.fstat(src.fileno())) == identity(before), 'COPY_SOURCE_RACED')
        fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'wb') as dst:
            shutil.copyfileobj(src, dst, length=1024 * 1024)
            dst.flush()
            os.fchmod(dst.fileno(), stat.S_IMODE(before.st_mode))
            os.fsync(dst.fileno())
        require(identity(os.fstat(src.fileno())) == identity(before), 'COPY_SOURCE_RACED')
    return destination


def snapshot_generated(root):
    result = {}
    for relative in TARGETS:
        path = root / relative
        reject_mounts(path)
        if not os.path.lexists(path):
            result[relative] = None
            continue
        mode = path.lstat().st_mode
        expected = stat.S_ISREG if relative == TARGETS[2] else stat.S_ISDIR
        require(stat.S_ISLNK(mode) or expected(mode), 'GENERATED_ROOT_TYPE')
        result[relative] = generated_manifest(path)
    return result


def backup_generated(root, stage):
    require(root not in stage.resolve().parents and stage.resolve() != root,
            'BACKUP_INSIDE_WORKTREE')
    before = snapshot_generated(root)
    required = sum(item.get('bytes', 0) + 4096
                   for records in before.values() if records for item in records.values())
    require(shutil.disk_usage(stage).free >= required + RESERVE, 'BACKUP_SPACE_INSUFFICIENT')
    backup = stage / 'backups'
    backup.mkdir(mode=0o700)
    for relative, records in before.items():
        if records is None:
            continue
        src, dst = root / relative, backup / relative.replace('/', '--')
        kind = records['.']['type']
        if kind == 'symlink':
            os.symlink(records['.']['link'], dst)
        elif kind == 'directory':
            shutil.copytree(src, dst, symlinks=True, copy_function=copy_regular)
        else:
            copy_regular(src, dst)
        require(generated_manifest(dst) == records == generated_manifest(src), 'BACKUP_MISMATCH')
        for key, item in records.items():
            if item['type'] == 'directory':
                fd = safe_fd(dst / key, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
    require(snapshot_generated(root) == before, 'GENERATED_STATE_CHANGED')
    fd = safe_fd(backup, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    private_json(stage / 'backups.json', before)
    return before


def assert_backups_unchanged(root, stage, before):
    require(snapshot_generated(root) == before, 'GENERATED_STATE_CHANGED_BEFORE_BUILD')
    for relative, records in before.items():
        if records is not None:
            require(generated_manifest(stage / 'backups' / relative.replace('/', '--')) == records,
                    'BACKUP_CHANGED_BEFORE_BUILD')


def child_environment(stage=None):
    env = os.environ.copy()
    for key in DISPATCH_ENV:
        env.pop(key, None)
    env.update(PYTHONDONTWRITEBYTECODE='1', GIT_TERMINAL_PROMPT='0',
               GIT_OPTIONAL_LOCKS='0', GIT_NO_LAZY_FETCH='1',
               REACT_APP_BACKEND_URL=ORIGIN)
    if stage is not None:
        env['XDG_CACHE_HOME'] = str(stage / 'cache')
    return env


def terminate_group(process):
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait(timeout=5)


class Session:
    def __init__(self):
        self.stage = None
        self.receipt = dict(pins=pins(), state='starting', steps=[], published=False,
                            automatic_rollback=False, started_at=now())

    def save(self):
        if self.stage is not None:
            private_json(self.stage / 'handoff.json', self.receipt)

    def run(self, name, argv, *, cwd=None, timeout=120, capture=True):
        row = {'step': name, 'status': 'running'}
        self.receipt['steps'].append(row)
        self.save()
        if name in VISIBLE_STEPS:
            print('STEP=' + name, flush=True)
        with tempfile.TemporaryFile() as output:
            log = None
            if not capture and self.stage is not None:
                log = self.stage / (str(len(self.receipt['steps'])) + '-' + name + '.log')
                output.close()
                output = os.fdopen(os.open(log, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb')
            process = subprocess.Popen(argv, cwd=cwd or ROOT, env=child_environment(self.stage),
                                       stdin=subprocess.DEVNULL, stdout=output, stderr=output,
                                       start_new_session=True)
            try:
                process.wait(timeout=timeout)
                require(process.returncode == 0, 'COMMAND_FAILED_' + name)
                row['status'] = 'pass'
                if capture:
                    output.seek(0)
                    data = output.read(MAX_CAPTURE + 1)
                    require(len(data) <= MAX_CAPTURE, 'COMMAND_OUTPUT_LIMIT')
                    return data
                return b''
            except BaseException:
                terminate_group(process)
                row['status'] = 'failed'
                raise
            finally:
                if log is not None:
                    output.close()
                self.save()

    def git(self, name, *args):
        return self.run(name, ['git', '-C', str(ROOT), *args])

    def textgit(self, name, *args):
        return self.git(name, *args).decode().strip()

    def checkout(self, allowed=(J, M)):
        require(ROOT.resolve() == ROOT and Path.cwd() == ROOT, 'RUN_FROM_REAL_APP')
        for parent in (ROOT, ROOT / 'frontend', ROOT / 'backend', ROOT / '.git'):
            require(parent.is_dir() and not parent.is_symlink(), 'UNSAFE_WORKSPACE_ROOT')
        require(self.textgit('git-root', 'rev-parse', '--show-toplevel') == str(ROOT), 'WRONG_GIT_ROOT')
        require(self.textgit('git-dir', 'rev-parse', '--absolute-git-dir') == str(ROOT / '.git'), 'WRONG_GIT_DIR')
        require(self.textgit('branch', 'symbolic-ref', '--short', 'HEAD') == BRANCH, 'WRONG_BRANCH')
        head = self.textgit('head', 'rev-parse', 'HEAD')
        require(head in allowed, 'UNEXPECTED_LOCAL_HEAD')
        require(not self.git('tracked-clean', 'status', '--porcelain=v1', '--untracked-files=no'),
                'TRACKED_WORKTREE_DIRTY')
        url = self.textgit('repository', 'remote', 'get-url', 'origin')
        require(url in ('https://github.com/' + REPOSITORY, 'https://github.com/' + REPOSITORY + '.git',
                        'git@github.com:' + REPOSITORY, 'git@github.com:' + REPOSITORY + '.git'),
                'UNEXPECTED_REPOSITORY')
        for relative, expected in TRUSTED.items():
            require(digest(read_bytes(ROOT / relative)) == expected, 'REVIEWED_GUARD_SOURCE_CHANGED')
        return head

    def remote(self):
        expected = M + '\trefs/heads/' + BRANCH
        require(self.textgit('remote-pin', 'ls-remote', '--exit-code', 'origin',
                             'refs/heads/' + BRANCH) == expected, 'REMOTE_HEAD_CHANGED')

    def graph(self):
        require(self.textgit('merge-parents', 'show', '-s', '--format=%P', M).split() == [J, B], 'MERGE_PARENTS')
        require(self.textgit('intent-parent', 'show', '-s', '--format=%P', B).split() == [A], 'INTENT_PARENT')
        for value in (M, B):
            require(self.textgit('merge-tree', 'rev-parse', value + '^{tree}') == TREE, 'MERGE_TREE')
        self.git('base-ancestor', 'merge-base', '--is-ancestor', J, A)
        self.git('source-ancestor', 'merge-base', '--is-ancestor', A, M)
        require(not self.git('prior-intent-history', 'rev-list', '--full-history', J + '..' + A, '--', INTENT),
                'PRIOR_INTENT_HISTORY_CHANGED')
        require(not self.git('prior-intent-bytes', 'diff', '--name-only', J, A, '--', INTENT),
                'PRIOR_INTENT_CHANGED')
        require(self.git('intent-only', 'diff', '--name-only', '-z', A, M, '--') == INTENT.encode() + b'\0',
                'SOURCE_CHANGED_AFTER_FREEZE')
        data = self.git('accepted-intent', 'show', M + ':' + INTENT)
        validate_intent(data)

    def boundary(self, allowed=(M,), *, materialized=True):
        self.checkout(allowed)
        self.remote()
        self.graph()
        if materialized:
            validate_intent(read_bytes(ROOT / INTENT))

    def foreign_snapshot(self):
        # Names and lstat metadata only. Never open/hash/copy backend/.env or
        # any other unrelated file. Generated output is covered separately.
        paths = set()
        for args in (('--others', '--exclude-standard'),
                     ('--others', '--ignored', '--exclude-standard')):
            paths.update(self.git('foreign-inventory', 'ls-files', *args, '-z').split(b'\0'))
        records = {}
        for raw in paths:
            if not raw:
                continue
            name = os.fsdecode(raw)
            require(not Path(name).is_absolute() and '..' not in Path(name).parts, 'UNSAFE_FOREIGN_PATH')
            if name == 'backend/.env' or any(name == p or name.startswith(p + '/') for p in TARGETS):
                continue
            records[name] = identity((ROOT / name).lstat())
        return records

    def preserve_foreign(self, before):
        require(self.foreign_snapshot() == before, 'UNRELATED_PATH_METADATA_CHANGED')


def validate_intent(data):
    require(digest(data) == INTENT_SHA256, 'INTENT_DIGEST')
    item = json.loads(data)
    require(item.get('source_git_sha') == A and item.get('source_base_git_sha') == J
            and item.get('branch') == BRANCH and item.get('protocol_version') == 5,
            'INTENT_PINS')
    require(item.get('runtime_identity', {}).get('release_id') == RUNTIME, 'INTENT_RUNTIME')
    return item


def load_guard():
    for path, expected in TRUSTED.items():
        require(digest(read_bytes(ROOT / path)) == expected, 'REVIEWED_GUARD_SOURCE_CHANGED')
    sys.path.insert(0, str(ROOT))
    spec = importlib.util.spec_from_file_location('catalog_2229_original_guard', ROOT / 'scripts/production_release_guard.py')
    require(spec is not None and spec.loader is not None, 'GUARD_IMPORT')
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    require(module.REPO_ROOT == ROOT and module.GIT_DIR == ROOT / '.git', 'GUARD_ROOT_CHANGED')
    return module


def guard_paths_safe():
    lock = ROOT / '.git/.mezan-production-release.lock.operation.lock'
    lease_dir = ROOT / '.git/mezan-production-release.lock'
    for path, directory in ((lock, False), (lease_dir, True), (lease_dir / 'lease.json', False)):
        if os.path.lexists(path):
            info = path.lstat()
            require(not stat.S_ISLNK(info.st_mode)
                    and (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)),
                    'UNSAFE_GUARD_STATE_PATH')


def alarm(signum, frame):
    raise Blocked('OPERATION_TIMEOUT_OR_INTERRUPT')


@contextmanager
def timed(seconds):
    previous = signal.signal(signal.SIGALRM, alarm)
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


@contextmanager
def guard_lock(guard):
    guard_paths_safe()
    manager = guard._release_operation_lock()
    with timed(30):
        manager.__enter__()
    try:
        yield
    finally:
        manager.__exit__(None, None, None)


def lease_absent(guard):
    require(not os.path.lexists(guard.LEASE_DIR) and not os.path.lexists(guard.LEASE_PATH),
            'ACTIVE_OR_INCOMPLETE_LEASE_REQUIRES_OWNER_REVIEW')


def lease_pins(lease):
    require(type(lease) is dict and lease.get('actor') == ACTOR
            and lease.get('source_git_sha') == A and lease.get('source_base_git_sha') == J
            and lease.get('deployment_git_sha') == M and lease.get('release_id') == RUNTIME
            and lease.get('branch') == BRANCH and lease.get('protocol_version') == 5,
            'FOREIGN_OR_MISMATCHED_LEASE')
    stamp = datetime.fromisoformat(lease.get('prepared_at', ''))
    require(stamp.tzinfo is not None, 'INVALID_PREPARE_TIME')


def owned_lease(guard, handoff):
    require(guard.LEASE_DIR.is_dir() and not guard.LEASE_DIR.is_symlink(), 'LEASE_DIRECTORY_INVALID')
    lease = json.loads(read_bytes(guard.LEASE_PATH))
    lease_pins(lease)
    require(digest(encoded(lease)) == handoff.get('lease_sha256')
            and lease['prepared_at'] == handoff.get('prepared_at'), 'SAVED_LEASE_CHANGED')
    return lease


def status_inactive(session):
    guard_paths_safe()
    data = session.run('official-status', [sys.executable, '-B', 'scripts/production_release_guard.py', 'status'], timeout=45)
    result = json.loads(data)
    require(result.get('active') is False and not result.get('incomplete_lease_directory'),
            'ACTIVE_OR_INCOMPLETE_LEASE_REQUIRES_OWNER_REVIEW')


def preflight(session):
    head = session.checkout()
    session.remote()
    status_inactive(session)
    # Read-only preflight does not fetch missing Git objects or claim their
    # validation. Prepare fetches and validates all pins before the sole ff.
    if head == M:
        session.graph()
        validate_intent(read_bytes(ROOT / INTENT))
    session.receipt.update(state='preflight_pass', initial_head=head,
                           object_validation='complete' if head == M else 'required_after_prepare_fetch',
                           lease_created=False, ready_to_publish=False)
    return session.receipt


def official_frontend_checks(session):
    session.run('verify-frontend', [sys.executable, '-B', 'scripts/verify_frontend_build.py',
                '--expected-git-sha', A, '--reviewed-intent-v5'], timeout=300, capture=False)
    session.run('verify-packages', [sys.executable, '-B', 'scripts/emergent_deployment_adapter.py',
                'verify-packages'], timeout=600, capture=False)
    intent = validate_intent(read_bytes(ROOT / INTENT))
    require(json.loads(read_bytes(ROOT / TARGETS[2])) == intent['runtime_identity'], 'MATERIALIZED_IDENTITY_CHANGED')


def ready_result(result):
    require(result.get('ready_to_publish') is True and result.get('source_git_sha') == A
            and result.get('deployment_git_sha') == M and result.get('release_id') == RUNTIME
            and result.get('protocol_version') == 5, 'OFFICIAL_PREPUBLISH_RESULT_MISMATCH')


def prepublish_locked(session, guard):
    require(session.receipt.get('state') in ('prepared', 'ready_to_publish'), 'HANDOFF_NOT_PREPARED')
    session.boundary()
    owned_lease(guard, session.receipt)
    print('STEP=official-prepublish', flush=True)
    with timed(300):
        result = guard._prepublish_locked()
    ready_result(result)
    owned_lease(guard, session.receipt)
    session.boundary()
    session.receipt.update(state='ready_to_publish', ready_to_publish=True,
                           prepublish_checked_at=now(), lease_created=True)
    session.save()


def prepare(session):
    preflight(session)
    session.stage = Path(tempfile.mkdtemp(prefix='mezan-catalog-2229-', dir='/tmp'))
    session.stage.chmod(0o700)
    session.receipt.update(state='preparing', helper_sha256=digest(read_bytes(Path(__file__).resolve())))
    session.save()
    print('HANDOFF_PATH=' + str(session.stage / 'handoff.json'), flush=True)
    guard = load_guard()
    with guard_lock(guard):
        lease_absent(guard)
        session.checkout()
        session.remote()
        session.git('fetch-exact-remote', 'fetch', '--no-tags', 'origin', BRANCH)
        require(session.textgit('fetched-head', 'rev-parse', 'FETCH_HEAD') == M
                and session.textgit('tracking-head', 'rev-parse', 'origin/' + BRANCH) == M,
                'FETCHED_HEAD_CHANGED')
        session.boundary((J, M), materialized=False)
        foreign = session.foreign_snapshot()
        print('STEP=backup-generated', flush=True)
        with timed(1800):
            before = backup_generated(ROOT, session.stage)
        session.receipt.update(backup_verified=True,
                               backup_manifest_sha256=digest(read_bytes(session.stage / 'backups.json', 64 * 1024 * 1024)))
        session.save()
        session.boundary((J, M), materialized=False)
        lease_absent(guard)
        head = session.textgit('pre-ff-head', 'rev-parse', 'HEAD')
        if head == J:
            session.git('only-fast-forward', '-c', 'core.hooksPath=/dev/null', 'merge', '--ff-only',
                        '--no-edit', '--no-overwrite-ignore', M)
        else:
            require(head == M, 'UNEXPECTED_LOCAL_HEAD')
        session.boundary()
        session.preserve_foreign(foreign)
        assert_backups_unchanged(ROOT, session.stage, before)
        lease_absent(guard)
        session.run('canonical-adapter', ['yarn', 'build'], cwd=ROOT / 'frontend', timeout=3600, capture=False)
        official_frontend_checks(session)
        session.boundary()
        session.preserve_foreign(foreign)
        lease_absent(guard)
        session.receipt.update(state='rehearsed', rehearsal_passed=True)
        session.save()
        # Same original operation lock, FULL original implementation. No
        # alternative identity check, local lease creation, abort, or reset.
        print('STEP=official-prepare', flush=True)
        with timed(300):
            lease = guard._prepare_locked(ACTOR)
        lease_pins(lease)
        session.receipt.update(state='prepared', lease_created=True,
                               prepared_at=lease['prepared_at'], lease_sha256=digest(encoded(lease)))
        session.save()
        prepublish_locked(session, guard)
    return session.receipt


def load_handoff(session, path):
    path = Path(path)
    require(path.is_absolute() and path.name == 'handoff.json'
            and path.parent.parent == Path('/tmp')
            and path.parent.name.startswith('mezan-catalog-2229-')
            and path.resolve() == path, 'UNSAFE_HANDOFF_PATH')
    info, parent = path.lstat(), path.parent.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) == 0o600 and parent.st_uid == os.geteuid()
            and stat.S_IMODE(parent.st_mode) == 0o700, 'UNSAFE_HANDOFF_PERMISSIONS')
    data = json.loads(read_bytes(path))
    require(data.get('pins') == pins() and data.get('helper_sha256') == digest(read_bytes(Path(__file__).resolve())),
            'HANDOFF_PINS_CHANGED')
    require(data.get('backup_verified') is True and data.get('rehearsal_passed') is True,
            'HANDOFF_NO_SUCCESSFUL_REHEARSAL')
    require(digest(read_bytes(path.parent / 'backups.json', 64 * 1024 * 1024)) == data.get('backup_manifest_sha256'),
            'BACKUP_RECEIPT_CHANGED')
    session.stage, session.receipt = path.parent, data


def refresh_prepublish(session):
    session.boundary()
    guard = load_guard()
    with guard_lock(guard):
        prepublish_locked(session, guard)
    return session.receipt


def platform_evidence(deployment_id, succeeded_at, handoff):
    require(type(deployment_id) is str and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{2,127}', deployment_id),
            'PLATFORM_ID_REQUIRED')
    require(type(succeeded_at) is str and re.fullmatch(
        r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:\d{2})', succeeded_at),
        'PLATFORM_TIME_MUST_HAVE_TIMEZONE')
    stamp = datetime.fromisoformat(succeeded_at.replace('Z', '+00:00'))
    minute = re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?:Z|[+-]\d{2}:\d{2})', succeeded_at) is not None
    last_ready = datetime.fromisoformat(handoff['prepublish_checked_at'])
    upper = stamp + (timedelta(minutes=1) if minute else timedelta(0))
    require(upper > last_ready and stamp <= datetime.now(timezone.utc) + timedelta(minutes=1),
            'PLATFORM_SUCCESS_NOT_NEWER_THAN_PREPUBLISH')
    return dict(deployment_id=deployment_id, succeeded_at=succeeded_at,
                timestamp_precision='minute' if minute else 'second_or_finer',
                source='operator_observed_new_Deployment_Succeeded', independently_observed_by_helper=False)


def verify(session, deployment_id, succeeded_at):
    require(session.receipt.get('state') in ('ready_to_publish', 'verification_pending'),
            'HANDOFF_NOT_READY_OR_ALREADY_VERIFIED')
    evidence = platform_evidence(deployment_id, succeeded_at, session.receipt)
    prior = session.receipt.get('operator_platform_evidence')
    require(prior is None or prior == evidence, 'PLATFORM_OBSERVATION_CHANGED_DURING_VERIFY_RETRY')
    session.boundary()
    guard = load_guard()
    with guard_lock(guard):
        owned_lease(guard, session.receipt)
        session.boundary()
        session.receipt['operator_platform_evidence'] = evidence
        session.receipt.update(state='verification_pending', ready_to_publish=False)
        session.save()
        print('STEP=official-production-verify', flush=True)
        with timed(1800):
            result = guard._verify_locked(ORIGIN)
        require(result.get('verified') is True and result.get('checks') == 3
                and result.get('source_git_sha') == A and result.get('source_base_git_sha') == J
                and result.get('deployment_git_sha') == M and result.get('release_id') == RUNTIME
                and result.get('protocol_version') == 5 and result.get('url') == ORIGIN,
                'OFFICIAL_VERIFY_RESULT_MISMATCH')
        lease_absent(guard)
        session.receipt.update(state='verified', official_verified=True, checks=3, verified_at=now(),
                               ready_to_publish=False, published='operator_reported_and_runtime_verified',
                               official_verify=result)
        session.save()
    status_inactive(session)
    session.boundary()
    session.receipt['final_guard_inactive'] = True
    session.save()
    return session.receipt


def command_plan():
    return dict(pins=pins(), deployment_input=False, stages=[
        'read-only preflight: exact /app/branch/J-or-M/trusted guard/remote M/inactive status',
        'prepare: original operation lock; fetch M; all A/B/J/M/intent graph checks',
        'four generated-target backups outside /app; verify bytes/modes/links and capacity',
        'git merge --ff-only --no-edit --no-overwrite-ignore M only when at J',
        'canonical cd frontend && yarn build; official frontend + package checks',
        'full original guard prepare(actor) then final original prepublish under its lock',
        'operator performs one publication and observes a NEW Deployment Succeeded',
        'verify: exact saved owned lease + actual ID/time, full original verify, inactive status',
    ], automatic_publish=False, automatic_abort=False, automatic_rollback=False,
        targets=list(TARGETS), excludes='backend/.env is never opened/hashed/copied/logged',
        retry='Failure keeps private backups and lease; inspect handoff. Use prepublish only for an owned saved lease.')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    for action in ('plan', 'preflight', 'prepare'):
        sub.add_parser(action)
    for action in ('prepublish', 'verify'):
        item = sub.add_parser(action)
        item.add_argument('--handoff', required=True)
        if action == 'verify':
            item.add_argument('--deployment-id', required=True)
            item.add_argument('--succeeded-at', required=True)
    args = parser.parse_args(argv)
    if args.action == 'plan':
        print(json.dumps(command_plan(), ensure_ascii=True, indent=2))
        return 0
    session = Session()
    try:
        require(ROOT not in Path(__file__).resolve().parents, 'HELPER_MUST_STAY_OUTSIDE_APP')
        signal.signal(signal.SIGINT, alarm)
        signal.signal(signal.SIGTERM, alarm)
        if args.action in ('prepublish', 'verify'):
            load_handoff(session, args.handoff)
        if args.action == 'preflight':
            preflight(session)
        elif args.action == 'prepare':
            prepare(session)
        elif args.action == 'prepublish':
            refresh_prepublish(session)
        else:
            verify(session, args.deployment_id, args.succeeded_at)
        print(json.dumps({'result': session.receipt['state'], 'pins': pins(),
                          'ready_to_publish': session.receipt.get('ready_to_publish', False),
                          'official_verified': session.receipt.get('official_verified', False),
                          'final_guard_inactive': session.receipt.get('final_guard_inactive', False),
                          'handoff': str(session.stage / 'handoff.json') if session.stage else None}, sort_keys=True))
        return 0
    except BaseException as exc:
        code = str(exc) if isinstance(exc, Blocked) else type(exc).__name__
        session.receipt.update(last_failure=code, ready_to_publish=False, failure_at=now())
        try:
            session.save()
        except BaseException:
            pass
        print(json.dumps({'result': 'blocked', 'diagnostic': code, 'automatic_rollback': False,
                          'automatic_lease_clear': False,
                          'handoff': str(session.stage / 'handoff.json') if session.stage else None}, sort_keys=True))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
