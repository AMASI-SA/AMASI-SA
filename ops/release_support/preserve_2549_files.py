"""Preserve original files in official /app before the WhatsApp repair FF.

This performs no source update, release preparation, financial write or send.
The archive, raw manifest and environment contents must remain private.
"""
import datetime
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
from pathlib import Path


ROOT = Path('/app')
EXPECTED_HEAD = 'c6a40a9a17ced4efed7033b83ac98c48b8d9afe8'
TARGET = ROOT / '.release-preserved/whatsapp-settings-save-2549-files-20261221-01'


def digest_stream(stream):
    digest = hashlib.sha256()
    size = 0
    while block := stream.read(1024 * 1024):
        digest.update(block)
        size += len(block)
    return digest.hexdigest(), size


def digest_file(path):
    with path.open('rb') as stream:
        return digest_stream(stream)


def git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT)


def main():
    assert Path.cwd() == ROOT and ROOT.resolve() == ROOT, 'official_app_required'
    guard = subprocess.run(
        [sys.executable, '-B', 'scripts/production_release_guard.py', 'status'],
        cwd=ROOT, capture_output=True, text=True, check=True, timeout=60,
    )
    assert json.loads(guard.stdout)['active'] is False, 'release_lease_active'
    assert git('branch', '--show-current').decode().strip() == 'hotfix/prod-snap-meta-final', 'wrong_branch'
    assert git('rev-parse', 'HEAD').decode().strip() == EXPECTED_HEAD, 'unexpected_head'
    assert not git('status', '--porcelain', '--untracked-files=no'), 'tracked_changes'
    assert TARGET.parent.is_dir() and not TARGET.parent.is_symlink(), 'private_parent_required'
    assert TARGET.resolve().parent == TARGET.parent and not TARGET.exists(), 'new_private_target_required'
    paths = set(git('ls-files', '--others', '--exclude-standard', '-z').decode().split('\0'))
    paths.discard('')
    env_paths = [name for name in ('.env', 'backend/.env', 'frontend/.env') if (ROOT / name).exists()]
    for name in env_paths:
        assert (ROOT / name).is_file() and not (ROOT / name).is_symlink(), 'regular_environment_required'
    paths.update(env_paths)
    total_bytes = 0
    for name in paths:
        assert not Path(name).is_absolute() and '..' not in Path(name).parts, 'unsafe_original_path'
        info = (ROOT / name).lstat()
        assert stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode), 'unsupported_original_type'
        if stat.S_ISREG(info.st_mode):
            total_bytes += info.st_size
    free_bytes = shutil.disk_usage(ROOT).free
    assert free_bytes > total_bytes * 2 + max(256 * 1024 * 1024, len(paths) * 4096), 'insufficient_preservation_space'
    os.umask(0o077)
    TARGET.mkdir(mode=0o700)
    (TARGET / 'guard-status-before.json').write_text(guard.stdout, encoding='utf-8')
    records = {}
    archive = TARGET / 'baseline.tar'
    with tarfile.open(archive, 'x', dereference=False) as packet:
        for name in sorted(paths):
            path = ROOT / name
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode):
                record = {'kind': 'symlink', 'target': os.readlink(path), 'mode': stat.S_IMODE(info.st_mode)}
            else:
                assert stat.S_ISREG(info.st_mode), 'original_type_changed'
                digest, size = digest_file(path)
                record = {'kind': 'file', 'bytes': size, 'sha256': digest, 'mode': stat.S_IMODE(info.st_mode)}
            records[name] = record
            packet.add(path, arcname=name, recursive=False)
    with tarfile.open(archive, 'r') as packet:
        members = packet.getmembers()
        assert len(members) == len(records) and {member.name for member in members} == set(records), 'archive_members_differ'
        for member in members:
            record = records[member.name]
            assert member.mode == record['mode'], 'archive_mode_differs'
            if record['kind'] == 'symlink':
                assert member.issym() and member.linkname == record['target'], 'archive_symlink_differs'
            else:
                assert member.isfile() or member.islnk(), 'archive_file_type_differs'
                if member.islnk():
                    assert member.linkname in records and records[member.linkname]['kind'] == 'file', 'unsafe_archive_hardlink'
                stream = packet.extractfile(member)
                assert stream is not None, 'archive_file_missing'
                with stream:
                    digest, size = digest_stream(stream)
                assert digest == record['sha256'] and size == record['bytes'], 'archive_content_differs'
    for name, record in records.items():
        path = ROOT / name
        info = path.lstat()
        assert stat.S_IMODE(info.st_mode) == record['mode'], 'original_mode_changed'
        if record['kind'] == 'symlink':
            assert stat.S_ISLNK(info.st_mode) and os.readlink(path) == record['target'], 'original_symlink_changed'
        else:
            assert stat.S_ISREG(info.st_mode), 'original_file_type_changed'
            digest, size = digest_file(path)
            assert digest == record['sha256'] and size == record['bytes'], 'original_content_changed'
    assert git('rev-parse', 'HEAD').decode().strip() == EXPECTED_HEAD, 'head_changed_during_preservation'
    assert not git('status', '--porcelain', '--untracked-files=no'), 'tracked_changes_during_preservation'
    archive_sha, archive_bytes = digest_file(archive)
    payload = {
        'observed_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
        'head': EXPECTED_HEAD, 'guard_active': False, 'env_paths': env_paths,
        'records': records, 'archive_sha256': archive_sha, 'archive_bytes': archive_bytes,
        'archive_readback_verified': True, 'original_files_rechecked': True,
    }
    manifest = TARGET / 'baseline.json'
    manifest.write_text(json.dumps(payload, sort_keys=True, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({
        'baseline_dir': str(TARGET), 'files': len(records), 'env_count': len(env_paths),
        'baseline_sha256': digest_file(manifest)[0], 'archive_bytes': archive_bytes,
        'archive_sha256': archive_sha, 'head': EXPECTED_HEAD, 'guard_active': False,
        'archive_readback_verified': True, 'original_files_rechecked': True,
    }))


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        # Raw file names, environment values and manifest contents stay private.
        print(json.dumps({'preservation_completed': False, 'error_class': type(error).__name__,
                          'code': str(error) if isinstance(error, AssertionError) else 'preservation_failed'}))
        raise SystemExit(1)
