"""Fixed-path, nonmutating inspection of existing Mezan 2340 evidence.

Run with python -B. No project code, subprocess, network or lease lifecycle is
executed. File access times may change. No stdout/stderr file contents or lease
contents are printed; reported file times are metadata, not completion times.
"""
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat

GUARD = Path('/app/scripts/production_release_guard.py')
PIN = '4e56f1f60f5f79931658b8f95a0aeb2269471025ca84f7e5b651cd284806349a'
MUTEX = Path('/app/.git/.mezan-production-release.lock.operation.lock')
LEASE_DIR = Path('/app/.git/mezan-production-release.lock')
STDOUT = Path('/tmp/mezan2340-production-verify-2.json')
STDERR = Path('/tmp/mezan2340-production-verify-2.err')
EXPECTED = {
    'verified': True, 'checks': 3, 'protocol_version': 5,
    'source_git_sha': '83006c0f0c42970a0a31e8d796f6ecf871267358',
    'git_sha': '83006c0f0c42970a0a31e8d796f6ecf871267358',
    'source_base_git_sha': '3de3df2dc2f4f524bcde1ec43cf44c2e3e712e10',
    'deployment_git_sha': '9fa90163cf70d0a660d5280d4b7959b90fa66eeb',
    'release_id': 'rg5-e27b43a52a808f51bff58ced0882736ce95ddb1bebe1f4bdd5173530cfda4fb9',
    'url': 'https://mezansalla.com',
    'frontend_artifact_tree_sha256': 'da4a2a3bcd09b40776461ffde38987db711fe9ad679dc7978bd4dd8c4a90b652',
}


class Blocked(Exception):
    pass


def need(value, code):
    if not value:
        raise Blocked(code)


def identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
            info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def parents(path):
    for item in (path.parent, *path.parent.parents):
        info = item.lstat()
        need(stat.S_ISDIR(info.st_mode) and info.st_uid == 0,
             'DIRECTORY_REJECTED')
        need(not info.st_mode & 0o022 or
             (item == Path('/tmp') and info.st_mode & stat.S_ISVTX),
             'DIRECTORY_WRITABLE')


def read_fixed(path, maximum):
    parents(path)
    before = path.lstat()
    need(stat.S_ISREG(before.st_mode) and before.st_uid == 0
         and before.st_nlink == 1 and not before.st_mode & 0o022
         and 0 <= before.st_size <= maximum, 'FILE_REJECTED')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        need(identity(os.fstat(fd)) == identity(before), 'FILE_CHANGED')
        chunks, total = [], 0
        while True:
            chunk = os.read(fd, min(65536, maximum + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            need(total <= maximum, 'FILE_TOO_LARGE')
        need(total == before.st_size and identity(os.fstat(fd)) == identity(before)
             == identity(path.lstat()), 'FILE_CHANGED')
        raw = b''.join(chunks)
        return raw, identity(before), {
            'bytes': total, 'sha256': hashlib.sha256(raw).hexdigest(),
            'file_mtime_utc': dt.datetime.fromtimestamp(before.st_mtime_ns / 1e9,
                dt.timezone.utc).isoformat(), 'mtime_is_verification_completion': False,
        }
    finally:
        os.close(fd)


def lease_state():
    parents(LEASE_DIR)
    try:
        info = LEASE_DIR.lstat()
    except FileNotFoundError:
        return {'active': False, 'lease_directory_present': False}, None
    need(stat.S_ISDIR(info.st_mode) and info.st_uid == 0
         and not info.st_mode & 0o077, 'LEASE_DIRECTORY_REJECTED')
    try:
        leaf = (LEASE_DIR / 'lease.json').lstat()
    except FileNotFoundError:
        return {'active': False, 'lease_directory_present': True,
                'incomplete_lease_directory': True}, identity(info)
    need(stat.S_ISREG(leaf.st_mode) and leaf.st_uid == 0
         and leaf.st_nlink == 1 and not leaf.st_mode & 0o022, 'LEASE_FILE_REJECTED')
    return {'active': True, 'lease_directory_present': True}, (identity(info), identity(leaf))


def parse_public(raw):
    def unique(pairs):
        value = {}
        for key, item in pairs:
            need(key not in value, 'JSON_DUPLICATE_FIELD')
            value[key] = item
        return value
    def bad_constant(_):
        raise Blocked('JSON_NONFINITE')
    value = json.loads(raw, object_pairs_hook=unique, parse_constant=bad_constant)
    need(type(value) is dict, 'STDOUT_NOT_JSON_OBJECT')
    matches = {key: type(value.get(key)) is type(expected) and value[key] == expected
               for key, expected in EXPECTED.items()}
    result = {'expected_field_matches': matches,
              'all_expected_fields_match': all(matches.values())}
    # Print only known expected values that actually matched, never arbitrary
    # server strings. Timestamp strings are parsed and emitted normalized.
    result['verified_fields'] = {key: expected for key, expected in EXPECTED.items() if matches[key]}
    boots = value.get('boot_started_at_observations')
    need(type(boots) is list and 1 <= len(boots) <= 3, 'BOOT_LIST_REJECTED')
    parsed = []
    for boot in boots:
        need(type(boot) is str and len(boot) <= 40, 'BOOT_TIMESTAMP_REJECTED')
        stamp = dt.datetime.fromisoformat(boot.replace('Z', '+00:00'))
        need(stamp.tzinfo is not None and stamp.utcoffset() == dt.timedelta(0), 'BOOT_TIMESTAMP_REJECTED')
        parsed.append(stamp.isoformat())
    result['boot_started_at_observations'] = parsed
    requests = value.get('frontend_checked_requests')
    need(type(requests) is list and len(requests) <= 1000
         and all(type(item) is str and len(item) <= 2048 for item in requests), 'REQUEST_LIST_REJECTED')
    result['frontend_checked_requests_count'] = len(requests)
    result['frontend_checked_requests_unique_count'] = len(set(requests))
    result['historical_verifier_exit_observed'] = False
    result['historical_verification_completion_observed'] = False
    return result


def main():
    result = {'schema': 'mezan2340_existing_publication_inspection_v1',
              'read_only': True, 'publication_performed': False,
              'activation_performed': False, 'settings_changed': False, 'ok': False}
    fd = None
    try:
        guard_raw, guard_identity, guard_meta = read_fixed(GUARD, 200000)
        need(hashlib.sha256(guard_raw).hexdigest() == PIN, 'GUARD_HASH_MISMATCH')
        result['guard_source_sha256'] = PIN
        parents(MUTEX)
        before = MUTEX.lstat()
        need(stat.S_ISREG(before.st_mode) and before.st_uid == 0
             and before.st_nlink == 1 and before.st_size == 0
             and stat.S_IMODE(before.st_mode) == 0o600, 'MUTEX_REJECTED')
        fd = os.open(MUTEX, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        need(identity(os.fstat(fd)) == identity(before), 'MUTEX_CHANGED')
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        need(identity(os.fstat(fd)) == identity(before) == identity(MUTEX.lstat()), 'MUTEX_CHANGED')
        state_before, state_identity = lease_state()
        result['guard_before'] = state_before
        out, out_identity, result['stdout_file'] = read_fixed(STDOUT, 2 * 1024**2)
        err, err_identity, result['stderr_file'] = read_fixed(STDERR, 2 * 1024**2)
        result['stdout_summary'] = parse_public(out)
        need(identity(STDOUT.lstat()) == out_identity and identity(STDERR.lstat()) == err_identity
             and identity(GUARD.lstat()) == guard_identity, 'EVIDENCE_CHANGED')
        state_after, after_identity = lease_state()
        need((state_after, after_identity) == (state_before, state_identity), 'LEASE_CHANGED')
        need(identity(os.fstat(fd)) == identity(before) == identity(MUTEX.lstat()), 'MUTEX_CHANGED')
        result['guard_after'] = state_after
        result['guard_inactive_observed'] = state_after['active'] is False and not state_after['lease_directory_present']
        result['observed_at_utc'] = dt.datetime.now(dt.timezone.utc).isoformat()
        result['ok'] = True
        result['reason_code'] = 'EXISTING_EVIDENCE_COLLECTED'
    except Blocked as error:
        result['reason_code'] = str(error)
    except FileNotFoundError:
        result['reason_code'] = 'FIXED_FILE_ABSENT'
    except BlockingIOError:
        result['reason_code'] = 'EXISTING_MUTEX_BUSY'
    except (ValueError, UnicodeError, TypeError, OverflowError):
        result['reason_code'] = 'EVIDENCE_FORMAT_REJECTED'
    except BaseException:
        result['reason_code'] = 'READ_ONLY_INSPECTION_BLOCKED'
    finally:
        if fd is not None:
            os.close(fd)
    print(json.dumps(result, sort_keys=True, separators=(',', ':'), allow_nan=False))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
