#!/usr/bin/env python3
"""Fresh CURRENT observation of Mezan 2340, never a historical verification.

Only unchanged, authenticated official source readers are used. No lease
lifecycle, publication, settings update, credentials or business request is
invoked. The existing operation mutex is held throughout three complete sweeps.
Only a new exclusive private evidence directory outside /app is written.
Run with python -I -B and --observe-current-release.
"""
from __future__ import annotations
import argparse
import contextlib
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import time
import types
import urllib.parse

SCHEMA = "amasi267_mezan_current_observation_v1"
ORIGIN = "https://mezansalla.com"
SOURCE = "83006c0f0c42970a0a31e8d796f6ecf871267358"
BASE = "3de3df2dc2f4f524bcde1ec43cf44c2e3e712e10"
DEPLOYMENT = "9fa90163cf70d0a660d5280d4b7959b90fa66eeb"
BRANCH = "hotfix/prod-snap-meta-final"
RELEASE = "rg5-e27b43a52a808f51bff58ced0882736ce95ddb1bebe1f4bdd5173530cfda4fb9"
TREE = "da4a2a3bcd09b40776461ffde38987db711fe9ad679dc7978bd4dd8c4a90b652"
GUARD_SHA = "4e56f1f60f5f79931658b8f95a0aeb2269471025ca84f7e5b651cd284806349a"
INTENT_SHA = "d8e61c7dd55aa0d96844b472d384c15b19163dfd9cb767a71a8ba0062abf683f"
IDENTITY_SHA = "61d1b4a04bde1d8e97d79fc002e21e999ac85ae480909760478f5e875bb1afd0"
UNTRACKED_SHA = "65a8ba147eee1bca8b18aae236c8d500cfac905c62e53fd41afe610b0a8dc17b"
REQUESTS_SHA = "ddf9887ed31aa63fb9c661fa7b75e9c7fb52046fdafe2ccd79d8d416a52b2a57"
PUBLISHER_HANDOFF = "https://github.com/AMASI-SA/AMASI-SA/pull/2340#issuecomment-7590620977"
REPO = Path("/app")
PRIVATE_ROOT = Path("/root")
OUTPUT = PRIVATE_ROOT / "mezan2340-current-observation-20261210-v1"
MUTEX = REPO / ".git/.mezan-production-release.lock.operation.lock"
LEASE = REPO / ".git/mezan-production-release.lock"
EXPECTED_UID = 0
MAX_SECONDS = 3600
DEPENDENCY_SHA256 = {
    "backend/frontend_build_identity.py": "7896dfa2c9b4fea8c426b47c5b75e331380c0a4a3f947028aa4f5afa101f9d87",
    "backend/release_protocol_v5.py": "1961ac18a5363ec425ceec4f98f96f611d378b09e19380d4756bd6776987d8ef",
}
PINS = {"scripts/production_release_guard.py": GUARD_SHA, **DEPENDENCY_SHA256,
        "backend/release_identity.json": IDENTITY_SHA,
        "release/release-intent-v5.json": INTENT_SHA}
SOURCE_INPUTS = tuple(PINS) + ("frontend/build/build-meta.json", "frontend/.release/reproducible-build.json")
REPORT_FIELDS = frozenset({"schema", "origin", "source_sha", "source_base_sha", "deployment_sha", "release_id", "branch",
    "intent_sha256", "runtime_identity_sha256", "guard_source_sha256", "dependency_sha256", "untracked_inventory_sha256",
    "frontend_artifact_tree_sha256", "frontend_request_list_sha256", "started_at", "completed_at", "checks", "rounds",
    "boot_started_at_observations", "frontend_checked_requests_per_round", "guard_inactive_before", "guard_inactive_after",
    "source_unchanged", "local_runtime_verified", "read_only", "configuration_changed", "publication_performed",
    "activation_performed", "historical_verifier_stdout_available", "historical_verification_completed_at",
    "historical_verifier_exit_code", "publisher_handoff_url", "ok", "reason_code"})
ROUND_FIELDS = frozenset({"index", "started_at", "completed_at", "boot_started_at", "frontend_checked_requests",
                          "frontend_request_list_sha256", "frontend_verified"})

class ObservationBlocked(RuntimeError):
    """Only a fixed, nonsecret diagnostic code may leave this process."""

def require(condition, code):
    if not condition:
        raise ObservationBlocked(code)

def canonical(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"),
                       ensure_ascii=True, allow_nan=False) + "\n").encode("ascii")

def sha(raw):
    return hashlib.sha256(raw).hexdigest()

def strict_json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result, "DUPLICATE_JSON_FIELD")
            result[key] = value
        return result

    def invalid_constant(_):
        raise ObservationBlocked("NONFINITE_JSON_VALUE")

    value = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs,
                       parse_constant=invalid_constant)
    require(isinstance(value, dict), "JSON_OBJECT_REQUIRED")
    return value

def identity(value):
    return (value.st_dev, value.st_ino, value.st_mode, value.st_uid,
            value.st_gid, value.st_nlink, value.st_size,
            value.st_mtime_ns, value.st_ctime_ns)

def directories_safe(path):
    require(path.is_absolute() and ".." not in path.parts,
            "ABSOLUTE_PATH_REQUIRED")
    for directory in (path, *path.parents):
        entry = directory.lstat()
        require(stat.S_ISDIR(entry.st_mode) and entry.st_uid == EXPECTED_UID
                and not stat.S_IMODE(entry.st_mode) & 0o022,
                "DIRECTORY_METADATA_REJECTED")

def read_plain(path, expected_sha=None, *, private=False, maximum=8_000_000):
    directories_safe(path.parent)
    before = path.lstat()
    require(stat.S_ISREG(before.st_mode) and before.st_uid == EXPECTED_UID
            and before.st_nlink == 1 and not stat.S_IMODE(before.st_mode) & 0o022
            and (not private or stat.S_IMODE(before.st_mode) == 0o600)
            and 0 <= before.st_size <= maximum, "FILE_METADATA_REJECTED")
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        require(identity(os.fstat(descriptor)) == identity(before), "FILE_RACE")
        with os.fdopen(os.dup(descriptor), "rb") as stream:
            raw = stream.read(maximum + 1)
        require(len(raw) == before.st_size
                and identity(os.fstat(descriptor)) == identity(before)
                and identity(path.lstat()) == identity(before), "FILE_CHANGED")
    finally:
        os.close(descriptor)
    digest = sha(raw)
    require(expected_sha is None or digest == expected_sha, "FILE_HASH_REJECTED")
    return raw, (identity(before), digest)

def guard_inactive():
    directories_safe(LEASE.parent)
    try:
        LEASE.lstat()
    except FileNotFoundError:
        return True
    raise ObservationBlocked("RELEASE_LEASE_PRESENT")

@contextlib.contextmanager
def existing_operation_mutex():
    directories_safe(MUTEX.parent)
    before = MUTEX.lstat()
    require(stat.S_ISREG(before.st_mode) and before.st_uid == EXPECTED_UID
            and before.st_nlink == 1 and before.st_size == 0
            and stat.S_IMODE(before.st_mode) == 0o600,
            "OPERATION_MUTEX_METADATA_REJECTED")
    descriptor = os.open(MUTEX, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    locked = False
    try:
        require(identity(os.fstat(descriptor)) == identity(before), "MUTEX_RACE")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ObservationBlocked("OPERATION_MUTEX_BUSY") from exc
        locked = True

        def unchanged():
            require(identity(os.fstat(descriptor)) == identity(before)
                    and identity(MUTEX.lstat()) == identity(before),
                    "OPERATION_MUTEX_CHANGED")

        unchanged()
        yield unchanged
        unchanged()
    finally:
        if locked:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)

def git(*arguments):
    result = subprocess.run(
        ["git", "--no-optional-locks", "-C", str(REPO), *arguments],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        timeout=60, check=False)
    require(result.returncode == 0, "LOCAL_GIT_READ_FAILED")
    return result.stdout

def source_snapshot():
    require(git("rev-parse", "HEAD").strip() == DEPLOYMENT.encode(), "HEAD_CHANGED")
    require(git("branch", "--show-current").strip() == BRANCH.encode(),
            "BRANCH_CHANGED")
    require(not git("status", "--porcelain=v1", "--untracked-files=no",
                    "--ignore-submodules=none"), "TRACKED_SOURCE_DIRTY")
    files = {relative: read_plain(REPO / relative, PINS.get(relative))[1]
             for relative in SOURCE_INPUTS}
    files["untracked_inventory_sha256"] = sha(
        git("ls-files", "--others", "--exclude-standard", "-z"))
    return files

def load_authenticated_guard():
    # Compile already authenticated bytes. No import cache, bytecode writes,
    # source substitution, monkeypatching or guard lifecycle invocation.
    modules = (
        ("frontend_build_identity", "backend/frontend_build_identity.py"),
        ("release_protocol_v5", "backend/release_protocol_v5.py"),
        ("amasi267_frozen_guard", "scripts/production_release_guard.py"),
    )
    for name, relative in modules:
        require(name not in sys.modules, "DEPENDENCY_ALREADY_IMPORTED")
        raw, _ = read_plain(REPO / relative, PINS[relative])
        module = types.ModuleType(name)
        module.__file__ = str(REPO / relative)
        module.__package__ = ""
        sys.modules[name] = module
        exec(compile(raw, module.__file__, "exec"), module.__dict__)
    return sys.modules["amasi267_frozen_guard"]

def accepted_identity(guard):
    reviewed = guard._read_reviewed_runtime_identity()
    runtime = guard._read_runtime_identity()
    require(guard.exact_json_equal(reviewed, runtime), "RUNTIME_INTENT_MISMATCH")
    for field, expected in {
        "source_git_sha": SOURCE, "source_base_git_sha": BASE,
        "branch": BRANCH, "release_id": RELEASE, "protocol_version": 5,
    }.items():
        require(guard.exact_json_equal(reviewed.get(field), expected),
                "ACCEPTED_IDENTITY_REJECTED")
    require(reviewed["frontend_build"].get("artifact_tree_sha256") == TREE,
            "ACCEPTED_FRONTEND_REJECTED")
    guard._assert_reviewed_source_relation(source_base_git_sha=BASE,
                                          source_git_sha=SOURCE,
                                          deployment_git_sha=DEPLOYMENT)
    guard._assert_local_identity_binding(reviewed, expected_git_sha=SOURCE)
    return reviewed

def expected_health(guard, accepted):
    backend, control = guard._runtime_source_summaries(accepted)
    return {
        "identity_kind": accepted["kind"],
        "identity_schema_version": accepted["schema_version"],
        **{field: accepted[field] for field in (
            "release_id", "source_git_sha", "source_base_git_sha", "branch",
            "protocol_version", "critical_file_hashes", "frontend_build",
            "frontend_reproducibility")},
        "backend_runtime_source": backend, "release_control_source": control,
    }

def write_private(path, raw):
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        remaining = memoryview(raw)
        while remaining:
            written = os.write(descriptor, remaining)
            require(written > 0, 'PRIVATE_WRITE_INCOMPLETE')
            remaining = remaining[written:]
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


class ObservationDeadline(BaseException):
    pass


class ReadOnlyPolicy:
    """Audit defence for this new process; no mutation of official functions."""
    def __init__(self, directory, progress):
        self.directory, self.progress = directory, progress
        self.outputs = {directory / name for name in
                        ('started.json', 'frontend-requests.json', 'result.json', 'failure.json')}
        self.public_paths = set()
        self.public_requests = 0

    def audit(self, event, args):
        if event == 'open':
            path, mode, flags = args
            writes = flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)
            if writes:
                # subprocess's existing pipe descriptors are not filesystem
                # writes. Never allow wrapping an arbitrary regular-file fd.
                pipe = type(path) is int and stat.S_ISFIFO(os.fstat(path).st_mode)
                null = False
                if type(path) in (str, bytes) and os.fsdecode(path) == '/dev/null':
                    info = Path('/dev/null').lstat()
                    null = stat.S_ISCHR(info.st_mode) and info.st_rdev == os.makedev(1, 3) and not flags & (os.O_CREAT | os.O_TRUNC | os.O_APPEND)
                require(pipe or null or type(path) in (str, bytes) and Path(os.fsdecode(path)) in self.outputs
                        and flags & os.O_EXCL and flags & os.O_NOFOLLOW,
                        'FILESYSTEM_WRITE_REJECTED')
        elif event == 'os.mkdir':
            require(Path(os.fsdecode(args[0])) == self.directory and args[1] == 0o700
                    and args[2] == -1, 'DIRECTORY_WRITE_REJECTED')
        elif event in {'os.remove', 'os.rmdir', 'os.rename', 'os.link', 'os.symlink',
                       'os.chmod', 'os.chown', 'os.truncate', 'os.utime', 'os.system',
                       'os.exec', 'os.posix_spawn', 'sqlite3.connect'}:
            raise ObservationBlocked('MUTATION_OR_UNREVIEWED_EXECUTION_REJECTED')
        elif event == 'subprocess.Popen':
            executable, argv, cwd, env = args
            require(executable == 'git' and type(argv) in (list, tuple) and cwd is None,
                    'SUBPROCESS_REJECTED')
            if list(argv[:4]) == ['git', '--no-optional-locks', '-C', str(REPO)]:
                tail = list(argv[4:])
            elif list(argv[:3]) == ['git', '-C', str(REPO)]:
                tail = list(argv[3:])
            else:
                raise ObservationBlocked('GIT_ARGUMENTS_REJECTED')
            require(tail and all(type(item) is str for item in tail), 'GIT_ARGUMENTS_REJECTED')
            command, values = tail[0], tail[1:]
            full_sha = lambda item: re.fullmatch(r'[0-9a-f]{40}', item) is not None
            accepted = False
            if command == 'branch':
                accepted = values == ['--show-current']
            elif command == 'status':
                accepted = values in (['--porcelain=v1', '--untracked-files=no', '--ignore-submodules=none'],
                    ['--porcelain=v1', '-z', '--untracked-files=normal', '--', 'frontend'])
            elif command == 'cat-file':
                accepted = values == ['--batch']
            elif command == 'ls-files':
                accepted = values in (['--others', '--exclude-standard', '-z'],
                    ['--error-unmatch', '--', 'release/release-intent-v5.json'])
            elif command == 'hash-object':
                accepted = values == ['release/release-intent-v5.json']
            elif command == 'diff':
                accepted = len(values) == 3 and values[0] == '--name-only' and all(map(full_sha, values[1:]))
            elif command == 'merge-base':
                accepted = len(values) == 3 and values[0] == '--is-ancestor' and all(map(full_sha, values[1:]))
            elif command == 'show':
                accepted = len(values) == 1 and re.fullmatch(r'[0-9a-f]{40}:release/release-intent-v5.json', values[0]) is not None
            elif command == 'rev-list':
                accepted = len(values) == 4 and values[0] == '--full-history' and values[2:] == ['--', 'release/release-intent-v5.json'] and re.fullmatch(r'[0-9a-f]{40}\.\.[0-9a-f]{40}', values[1]) is not None
            elif command == 'rev-parse':
                accepted = len(values) == 1 and (values[0] in ('HEAD', '--show-object-format', 'HEAD:frontend') or
                    re.fullmatch(r'[0-9a-f]{40}(?::backend|:release/release-intent-v5.json|\^\{tree\})', values[0]) is not None)
            elif command == 'ls-tree':
                accepted = (values == ['-rz', '--full-tree', 'HEAD', '--', 'frontend'] or
                    len(values) >= 5 and values[:2] == ['-rz', '--full-tree'] and full_sha(values[2])
                    and values[3] == '--' and values[4:] in (['backend'], ['.github/workflows', '.github/actions', 'scripts']))
            require(accepted and env is None and os.environ.get('GIT_OPTIONAL_LOCKS') == '0',
                    'GIT_ARGUMENTS_REJECTED')
        elif event == 'urllib.Request':
            url, data, headers, method = args
            parsed = urllib.parse.urlsplit(url)
            query = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
            require(method == 'GET' and data is None and parsed.scheme == 'https'
                    and parsed.netloc == 'mezansalla.com' and not parsed.fragment
                    and parsed.path in self.public_paths
                    and (not query or len(query) == 1 and query[0][0] == 'release_check'
                         and re.fullmatch(r'[0-9a-f]{32}', query[0][1]) is not None)
                    and all(key.lower() in {'accept', 'accept-encoding', 'user-agent', 'cache-control', 'service-worker'}
                            for key in headers), 'PUBLIC_REQUEST_REJECTED')
            self.public_requests += 1
            require(self.public_requests <= 3 * 773, 'PUBLIC_REQUEST_LIMIT')
            if self.public_requests % 64 == 0:
                self.progress('AMASI267_CURRENT_PUBLIC_GETS=' + str(self.public_requests))


@contextlib.contextmanager
def observation_deadline():
    require(signal.getitimer(signal.ITIMER_REAL) == (0.0, 0.0), 'EXISTING_TIMER_REJECTED')
    prior = signal.getsignal(signal.SIGALRM)
    def expired(_number, _frame):
        raise ObservationDeadline()
    signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, MAX_SECONDS)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, prior)


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def historical_absent():
    for name in ('mezan2340-production-verify-2.json', 'mezan2340-production-verify-2.err'):
        try:
            (Path('/tmp') / name).lstat()
        except FileNotFoundError:
            continue
        raise ObservationBlocked('HISTORICAL_EVIDENCE_APPEARED_REVIEW')


def expected_requests(accepted):
    build = accepted['frontend_build']
    records = {'/build-meta.json': build['build_meta'],
               **{'/' + item['path']: item for item in build['public_files']},
               '/': build['index'], '/snapchat-accounts': build['index']}
    requests = []
    for path in records:
        for accept in (('application/json', '*/*') if path == '/build-meta.json' else ('*/*',)):
            for bust in (False, True):
                label = path + ('?release_check' if bust else '')
                if path == '/build-meta.json':
                    label += ' [accept=' + accept + ']'
                requests.append(label)
    require(len(requests) == len(set(requests)) == 772 and sha(canonical(requests)) == REQUESTS_SHA,
            'REVIEWED_REQUEST_LIST_REJECTED')
    return requests, set(records) | {'/api/health'}


def check_health(guard, payload, expected):
    require(type(payload) is dict and payload.get('ok') is True, 'PRODUCTION_HEALTH_REJECTED')
    release = payload.get('release')
    require(type(release) is dict, 'PRODUCTION_RELEASE_ABSENT')
    require(all(release.get(field) is True for field in (
        'verified_identity_available', 'backend_runtime_source_verified',
        'release_control_source_bound', 'critical_file_hashes_match', 'frontend_build_verified')),
        'PRODUCTION_VERIFICATION_FLAGS_REJECTED')
    require(release.get('source_git_sha') == SOURCE and release.get('git_sha') == SOURCE,
            'PRODUCTION_SOURCE_REJECTED')
    require(all(guard.exact_json_equal(release.get(field), value) for field, value in expected.items()),
            'PRODUCTION_IDENTITY_REJECTED')
    boot, parsed = guard._aware_timestamp(release.get('boot_started_at'), 'current production boot')
    require(parsed.utcoffset() == timedelta(0) and parsed <= guard._utc_datetime() + timedelta(minutes=5),
            'CURRENT_BOOT_REJECTED')
    # This is a current observation, so there is no invented prepared_at lower bound.
    return boot


def new_report(started_at):
    return {'schema': SCHEMA, 'origin': ORIGIN, 'source_sha': SOURCE, 'source_base_sha': BASE,
        'deployment_sha': DEPLOYMENT, 'release_id': RELEASE, 'branch': BRANCH,
        'intent_sha256': INTENT_SHA, 'runtime_identity_sha256': IDENTITY_SHA,
        'guard_source_sha256': GUARD_SHA, 'dependency_sha256': dict(DEPENDENCY_SHA256),
        'untracked_inventory_sha256': UNTRACKED_SHA, 'frontend_artifact_tree_sha256': TREE,
        'frontend_request_list_sha256': REQUESTS_SHA, 'started_at': started_at, 'completed_at': None,
        'checks': 0, 'rounds': [], 'boot_started_at_observations': [],
        'frontend_checked_requests_per_round': [], 'guard_inactive_before': False,
        'guard_inactive_after': False, 'source_unchanged': False, 'local_runtime_verified': False,
        'read_only': True, 'configuration_changed': False, 'publication_performed': False,
        'activation_performed': False, 'historical_verifier_stdout_available': False,
        'historical_verification_completed_at': None, 'historical_verifier_exit_code': None,
        'publisher_handoff_url': PUBLISHER_HANDOFF, 'ok': False, 'reason_code': 'CURRENT_OBSERVATION_INCOMPLETE'}


def rounds(guard, accepted, report, unchanged, requests, progress):
    expected = expected_health(guard, accepted)
    origin = guard._validated_production_origin(ORIGIN)
    for index in range(1, 4):
        unchanged()
        started = utc_now()
        progress('AMASI267_CURRENT_ROUND_' + str(index) + '_STARTED')
        boot = check_health(guard, guard._health_payload(origin), expected)
        frontend = guard._verify_public_frontend(origin, accepted['frontend_build'])
        require(frontend.get('artifact_tree_sha256') == TREE
                and frontend.get('checked_requests') == requests, 'FRONTEND_REQUESTS_REJECTED')
        unchanged()
        completed = utc_now()
        require(datetime.fromisoformat(completed) >= datetime.fromisoformat(started), 'OBSERVATION_CLOCK_REJECTED')
        row = {'index': index, 'started_at': started, 'completed_at': completed, 'boot_started_at': boot,
               'frontend_checked_requests': 772, 'frontend_request_list_sha256': REQUESTS_SHA,
               'frontend_verified': True}
        require(set(row) == ROUND_FIELDS, 'ROUND_SCHEMA_REJECTED')
        report['rounds'].append(row)
        report['checks'] = len(report['rounds'])
        report['boot_started_at_observations'] = sorted(set(report['boot_started_at_observations'] + [boot]))
        report['frontend_checked_requests_per_round'].append(772)
        progress('AMASI267_CURRENT_ROUND_' + str(index) + '_PASS_772_REQUESTS')
        if index < 3:
            time.sleep(2)


def create_output(directory):
    require(directory == OUTPUT and directory.parent == PRIVATE_ROOT, 'OUTPUT_DIRECTORY_REJECTED')
    directories_safe(PRIVATE_ROOT)
    require(stat.S_IMODE(PRIVATE_ROOT.lstat().st_mode) == 0o700, 'PRIVATE_ROOT_MODE_REJECTED')
    directory.mkdir(mode=0o700)
    directories_safe(directory)
    require(stat.S_IMODE(directory.lstat().st_mode) == 0o700, 'OUTPUT_MODE_REJECTED')


def observe(directory=OUTPUT, progress=lambda line: print(line, flush=True)):
    report = new_report(utc_now())
    created = False
    guard = None
    old_bytecode = sys.dont_write_bytecode
    old_optional_locks = os.environ.get('GIT_OPTIONAL_LOCKS')
    old_umask = os.umask(0o077)
    sys.dont_write_bytecode = True
    os.environ['GIT_OPTIONAL_LOCKS'] = '0'
    policy = ReadOnlyPolicy(directory, progress)
    try:
        require(os.geteuid() == EXPECTED_UID, 'ROOT_REQUIRED')
        require(directory == OUTPUT, 'OUTPUT_DIRECTORY_REJECTED')
        sys.addaudithook(policy.audit)
        with observation_deadline(), existing_operation_mutex() as mutex_unchanged:
            report['guard_inactive_before'] = guard_inactive()
            historical_absent()
            baseline = source_snapshot()
            require(baseline['untracked_inventory_sha256'] == UNTRACKED_SHA, 'UNTRACKED_INVENTORY_CHANGED')
            guard = load_authenticated_guard()
            accepted = accepted_identity(guard)
            requests, policy.public_paths = expected_requests(accepted)
            def unchanged():
                mutex_unchanged()
                guard_inactive()
                historical_absent()
                require(source_snapshot() == baseline, 'ACCEPTED_SOURCE_CHANGED')
            unchanged()
            create_output(directory)
            created = True
            write_private(directory / 'started.json', canonical(report))
            write_private(directory / 'frontend-requests.json', canonical(requests))
            progress('AMASI267_CURRENT_SOURCE_AND_LOCAL_IDENTITY_VERIFIED')
            rounds(guard, accepted, report, unchanged, requests, progress)
            require(guard.exact_json_equal(accepted_identity(guard), accepted), 'ACCEPTED_IDENTITY_CHANGED')
            unchanged()
            require(report['checks'] == 3 and policy.public_requests == 3 * 773,
                    'COMPLETE_OBSERVATION_REQUIRED')
            report['guard_inactive_after'] = guard_inactive()
            report['source_unchanged'] = report['local_runtime_verified'] = True
        # The deadline and existing lock must both close successfully before a
        # success receipt can be produced. Nothing is called between this point
        # and the new private evidence write that mutates the app or the lease.
        report['completed_at'] = utc_now()
        elapsed = datetime.fromisoformat(report['completed_at']) - datetime.fromisoformat(report['started_at'])
        require(timedelta(0) <= elapsed <= timedelta(seconds=MAX_SECONDS), 'OBSERVATION_CLOCK_REJECTED')
        report.update(ok=True, reason_code='CURRENT_OBSERVATION_PASS')
        require(set(report) == REPORT_FIELDS, 'REPORT_SCHEMA_REJECTED')
        write_private(directory / 'result.json', canonical(report))
    except BaseException as error:
        report['ok'] = False
        report['completed_at'] = utc_now()
        report['reason_code'] = (str(error) if type(error) is ObservationBlocked else
            'CURRENT_OBSERVATION_DEADLINE' if type(error) is ObservationDeadline else 'READ_ONLY_OBSERVATION_FAILED')
        if created:
            try:
                write_private(directory / 'failure.json', canonical(report))
            except BaseException:
                report['reason_code'] = 'READ_ONLY_EVIDENCE_WRITE_FAILED'
    finally:
        sys.dont_write_bytecode = old_bytecode
        if old_optional_locks is None:
            os.environ.pop('GIT_OPTIONAL_LOCKS', None)
        else:
            os.environ['GIT_OPTIONAL_LOCKS'] = old_optional_locks
        os.umask(old_umask)
    progress(canonical(report).decode('ascii').rstrip('\n'))
    return 0 if report['ok'] else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--observe-current-release', action='store_true', required=True)
    parser.parse_args()
    return observe()


if __name__ == '__main__':
    raise SystemExit(main())

