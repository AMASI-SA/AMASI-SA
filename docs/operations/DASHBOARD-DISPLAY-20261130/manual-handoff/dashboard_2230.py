#!/usr/bin/env python3
"""Pinned PR #2230 Emergent handoff. No publish action or production bypass options."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import uuid

APP = Path('/app')
REPOSITORY = 'AMASI-SA/AMASI-SA'
PULL_REQUEST = 2230
BRANCH = 'hotfix/prod-snap-meta-final'
CANDIDATE = 'fix/dashboard-refresh-tiktok-partial-20261130'
J = '38cab85bfa403a5e96939d0b918f2f53f6d07032'
A = '0e36a8eb6191471b2cff0f98a53b2e13ac5761c1'
B = '2accdbee964063c28edf71462ea1eb347c6426fc'
M = '5560fe3706ea78f8ae59b19565587abaf43ebe0c'
TREE = 'f02ecfe2e0d15fbaf8d02d8e3cc2ca528bec9238'
RUNTIME = 'rg5-8a226b7baeec44e425eedf72a7cd45ec7a2007fd5d55c5d41d25f3112d38847f'
INTENT = 'release/release-intent-v5.json'
INTENT_BLOB = '1c0cecbee5ce7df249be7df014d916d7e7a9df08'
INTENT_SHA256 = '9b3d23f37f802b9b0ad33abecb24b32df8b40ab8d12bcacb9a63b5c50e8c4da0'
PRIOR_DEPLOYMENT_ID = 'e1ca7dd'
ORIGIN = 'https://mezansalla.com'
GUARD = ['python3', '-B', 'scripts/production_release_guard.py']
BUILD = ['env', '-u', 'GITHUB_ACTIONS', '-u', 'GITHUB_SHA', '-u',
         'GITHUB_WORKSPACE', 'REACT_APP_BACKEND_URL=' + ORIGIN, 'yarn', 'build']
PINS = dict(source_git_sha=A, source_base_git_sha=J,
            deployment_git_sha=M, release_id=RUNTIME, protocol_version=5)


class Refused(RuntimeError):
    pass


def require(ok, reason):
    if not ok:
        raise Refused(reason)


def now():
    return datetime.now(timezone.utc)


def timestamp(value):
    require(isinstance(value, str), 'timestamp must be an ISO string')
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        raise Refused('invalid ISO timestamp') from None
    require(parsed.tzinfo is not None and parsed.utcoffset() is not None,
            'timestamp needs an explicit timezone')
    return parsed.astimezone(timezone.utc)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
                                    ensure_ascii=False).encode()).hexdigest()


def pin(payload, *, base=True):
    require(isinstance(payload, dict), 'official result is not an object')
    for key, value in PINS.items():
        if not base and key == 'source_base_git_sha':
            continue
        require(type(payload.get(key)) is type(value) and payload[key] == value,
                'official identity mismatch: ' + key)


def write_private(path, value):
    temporary = path.with_suffix('.new')
    with temporary.open('x', encoding='utf-8') as out:
        json.dump(value, out, ensure_ascii=False, indent=2)
        out.write('\n')
        out.flush()
        os.fsync(out.fileno())
    os.chmod(temporary, 0o600)
    os.replace(temporary, path)


class Runner:
    def __init__(self):
        os.umask(0o077)
        self.directory = Path(tempfile.mkdtemp(prefix='dashboard-2230-', dir='/tmp'))
        self.number = 0
        print('Private proof/log directory: ' + str(self.directory), flush=True)

    def run(self, label, argv, *, cwd=APP):
        self.number += 1
        stem = self.directory / ('%02d-%s' % (self.number, label))
        print('RUN ' + label + '  [full output: ' + str(stem) + '.*]', flush=True)
        with stem.with_suffix('.stdout').open('xb') as out, stem.with_suffix('.stderr').open('xb') as err:
            result = subprocess.run(argv, cwd=cwd, stdin=subprocess.DEVNULL,
                                    stdout=out, stderr=err, check=False)
        write_private(stem.with_suffix('.command.json'),
                      {'argv': argv, 'cwd': str(cwd), 'exit_code': result.returncode})
        require(result.returncode == 0,
                '%s failed (exit %s); full stdout/stderr retained at %s.*'
                % (label, result.returncode, stem))
        return stem.with_suffix('.stdout').read_text(encoding='utf-8').strip()

    def json(self, label, argv):
        raw = self.run(label, argv)
        try:
            result = json.loads(raw)
        except (ValueError, TypeError):
            raise Refused(label + ' did not return official JSON; inspect its private log') from None
        require(isinstance(result, dict), label + ' returned a non-object')
        return result

    def git(self, label, *args):
        return self.run(label, ['env', 'GIT_TERMINAL_PROMPT=0', 'git', *args])

    def guard(self, action, *args):
        return self.json('guard-' + action,
                         ['env', 'GIT_TERMINAL_PROMPT=0', *GUARD, action, *args])


def inactive(runner):
    state = runner.guard('status')
    require(state.get('active') is False and not state.get('incomplete_lease_directory'),
            'existing or incomplete release lease: stop; no lease is reused or aborted')


def clean_branch(runner, *, exact_head=False):
    require(runner.git('branch', 'symbolic-ref', '--quiet', '--short', 'HEAD') == BRANCH,
            'wrong branch or detached checkout')
    require(not runner.git('tracked-clean', 'status', '--porcelain', '--untracked-files=no'),
            'tracked worktree/index changes: stop without resetting')
    if exact_head:
        require(runner.git('head', 'rev-parse', 'HEAD') == M, 'local HEAD is not the pinned merge')


def remote_refs(runner):
    raw = runner.git('remote-pins', 'ls-remote', '--exit-code', '--heads', 'origin',
                     'refs/heads/' + BRANCH, 'refs/heads/' + CANDIDATE)
    rows = [line.split() for line in raw.splitlines()]
    require(len(rows) == 2 and all(len(row) == 2 for row in rows),
            'protected/candidate remote refs missing or ambiguous')
    require(dict((name, sha) for sha, name in rows) == {
        'refs/heads/' + BRANCH: M, 'refs/heads/' + CANDIDATE: B},
        'protected or candidate remote ref advanced: stop before release')


def merged_identity(runner):
    clean_branch(runner, exact_head=True)
    require(runner.git('merge-tree', 'rev-parse', M + '^{tree}') == TREE, 'merge tree mismatch')
    require(runner.git('candidate-tree', 'rev-parse', B + '^{tree}') == TREE, 'candidate tree mismatch')
    require(runner.git('merge-parents', 'show', '-s', '--format=%P', M) == J + ' ' + B,
            'merge ancestry mismatch')
    require(runner.git('intent-parent', 'show', '-s', '--format=%P', B) == A,
            'intent commit is not the direct child of reviewed source')
    require(runner.git('intent-only', 'diff', '--name-only', A, B) == INTENT,
            'intent commit changed more than the reviewed intent')
    require(runner.git('intent-blob', 'rev-parse', B + ':' + INTENT) == INTENT_BLOB,
            'reviewed intent Git blob mismatch')
    content = (APP / INTENT).read_bytes()
    require(hashlib.sha256(content).hexdigest() == INTENT_SHA256, 'tracked intent bytes mismatch')
    intent = json.loads(content)
    require(intent.get('source_git_sha') == A and intent.get('source_base_git_sha') == J
            and intent.get('branch') == BRANCH and intent.get('protocol_version') == 5,
            'tracked intent source/base/branch mismatch')
    identity = intent.get('runtime_identity', {})
    require(identity.get('release_id') == RUNTIME and identity.get('source_git_sha') == A
            and identity.get('source_base_git_sha') == J, 'tracked runtime identity mismatch')


def own_lease(runner, record):
    state = runner.guard('status')
    require(state.get('active') is True, 'expected owned release lease is not active')
    lease = {key: value for key, value in state.items() if key != 'active'}
    pin(lease)
    require(lease.get('actor') == record['actor'] and lease.get('branch') == BRANCH
            and digest(lease) == record['lease_sha256'], 'active lease is not this exact owned lease')


def emergent_context():
    require(not any(os.environ.get(key) for key in
                    ('GITHUB_ACTIONS', 'GITHUB_SHA', 'GITHUB_WORKSPACE')),
            'nonempty GitHub dispatcher marker: stop; run in the actual Emergent terminal')


def prepare(runner):
    emergent_context()
    inactive(runner)  # Original guard is the first repository operation.
    clean_branch(runner)
    runner.git('fetch-production', 'fetch', '--no-tags', 'origin', BRANCH)
    remote_refs(runner)
    require(runner.git('fetched-production', 'rev-parse', 'refs/remotes/origin/' + BRANCH) == M,
            'fetched protected ref is not the pinned merge')
    runner.git('ancestor', 'merge-base', '--is-ancestor', 'HEAD', M)
    inactive(runner)
    runner.git('fast-forward', 'merge', '--ff-only', '--no-overwrite-ignore', M)
    merged_identity(runner)
    remote_refs(runner)
    inactive(runner)
    runner.run('official-build', BUILD, cwd=APP / 'frontend')
    runner.run('official-frontend-verification', [
        'python3', '-B', 'scripts/frontend_release_toolchain.py', 'exec', '--',
        'python3', '-B', 'scripts/verify_frontend_build.py', '--expected-git-sha', A,
        '--reviewed-intent-v5'])
    runner.run('official-package-verification', [
        'python3', '-B', 'scripts/emergent_deployment_adapter.py', 'verify-packages'])
    merged_identity(runner)
    remote_refs(runner)
    inactive(runner)
    record = {'kind': 'dashboard_2230_manual_handoff_v1', **PINS,
              'repository': REPOSITORY, 'pull_request': PULL_REQUEST,
              'candidate_git_sha': B, 'tree': TREE,
              'actor': 'arafat-dashboard-2230-manual-' + uuid.uuid4().hex,
              'phase': 'preparing'}
    path = runner.directory / 'handoff.json'
    write_private(path, record)
    lease = runner.guard('prepare', '--actor', record['actor'])
    pin(lease)
    require(lease.get('actor') == record['actor'] and lease.get('branch') == BRANCH,
            'prepare returned a different actor/branch')
    timestamp(lease.get('prepared_at'))
    record.update(phase='prepared', lease_sha256=digest(lease), prepared_at=lease['prepared_at'])
    write_private(path, record)
    own_lease(runner, record)
    remote_refs(runner)
    result = runner.guard('prepublish')
    pin(result, base=False)
    require(result.get('ready_to_publish') is True, 'official prepublish did not accept release')
    own_lease(runner, record)
    record.update(phase='ready_to_publish', prepublish_completed_at=now().isoformat())
    write_private(path, record)
    print(json.dumps({'ready_to_publish': True, **PINS, 'repository': REPOSITORY,
                      'pull_request': PULL_REQUEST, 'handoff': str(path)}, indent=2))
    print('In Emergent, publish once. After the NEW Deployment Succeeded, run verify with this handoff path and that deployment ID/time.')


def read_handoff(path):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
            and stat.S_IMODE(info.st_mode) == 0o600, 'handoff must be your regular private 0600 file')
    record = json.loads(path.read_text(encoding='utf-8'))
    pin(record)
    require(record.get('kind') == 'dashboard_2230_manual_handoff_v1'
            and record.get('repository') == REPOSITORY
            and type(record.get('pull_request')) is int and record['pull_request'] == PULL_REQUEST
            and record.get('phase') == 'ready_to_publish' and record.get('candidate_git_sha') == B
            and record.get('tree') == TREE, 'handoff is not this ready release')
    require(re.fullmatch(r'arafat-dashboard-2230-manual-[0-9a-f]{32}', record.get('actor', ''))
            and re.fullmatch(r'[0-9a-f]{64}', record.get('lease_sha256', '')), 'invalid handoff lease binding')
    return record


def verify(runner, handoff, deployment_id, succeeded_at):
    emergent_context()
    record = read_handoff(handoff)
    require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,159}', deployment_id), 'invalid deployment ID')
    require(deployment_id.lower() != PRIOR_DEPLOYMENT_ID,
            'the prior #2206 deployment cannot prove this new #2230 publication')
    observed = timestamp(succeeded_at)
    require(timestamp(record['prepared_at']) <= timestamp(record['prepublish_completed_at'])
            < observed <= now(), 'Deployment Succeeded must be newer than this prepublish, not future')
    own_lease(runner, record)
    merged_identity(runner)
    own_lease(runner, record)
    result = runner.guard('verify', '--url', ORIGIN)  # Exactly one official verification attempt.
    state = runner.guard('status')
    pin(result)
    require(result.get('verified') is True and type(result.get('checks')) is int
            and result['checks'] == 3 and state.get('active') is False
            and not state.get('incomplete_lease_directory'), 'official verification/closed lease not proved')
    summary = {'verified': True, 'checks': 3, 'active': False, **PINS,
               'repository': REPOSITORY, 'pull_request': PULL_REQUEST,
               'deployment_id': deployment_id, 'deployment_succeeded_at': succeeded_at,
               'platform_status_evidence': 'operator-observed Deployment Succeeded',
               'verified_at': now().isoformat(), 'handoff': str(handoff)}
    write_private(runner.directory / 'verified-summary.json', summary)
    print(json.dumps(summary, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest='action', required=True)
    actions.add_parser('prepare')
    check = actions.add_parser('verify', help='only after observing NEW Deployment Succeeded')
    check.add_argument('--handoff', required=True, type=Path)
    check.add_argument('--deployment-id', required=True)
    check.add_argument('--deployment-succeeded-at', required=True,
                       help='observed success time, ISO 8601 with timezone, e.g. 2026-11-30T15:00:00Z')
    args = parser.parse_args()
    runner = Runner()
    try:
        require(APP.is_dir() and APP.resolve() == APP, 'run only in the actual /app checkout')
        if args.action == 'prepare':
            prepare(runner)
        else:
            verify(runner, args.handoff, args.deployment_id, args.deployment_succeeded_at)
        return 0
    except (Refused, OSError, ValueError, KeyError, TypeError) as exc:
        print('HANDOFF REFUSED: ' + str(exc), file=sys.stderr)
        print('No cleanup/abort/retry was attempted. Inspect private logs: ' + str(runner.directory), file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
