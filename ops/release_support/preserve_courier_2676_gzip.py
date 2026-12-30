"""Exclusive file preservation in /app; no DB, source, lease or publish writes."""
import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tarfile

EXPECTED_HEAD = '84ca1ddebde82cb04aa2b4f11d9303d18f052953'
TARGET = '.release-preserved/courier-source-2676-original-files-20261230-02'
# /app is a separate small volume; stop compressed writes with 16 MiB free.
RESERVE = 16 * 1024 * 1024


def record(path):
    if path.is_symlink():
        return {'kind': 'symlink', 'target': os.readlink(path)}
    assert path.is_file()
    with path.open('rb') as stream:
        content_hash = hashlib.file_digest(stream, 'sha256').hexdigest()
    return {'kind': 'file', 'bytes': path.stat().st_size,
            'sha256': content_hash,
            'mode': stat.S_IMODE(path.stat().st_mode)}


class ReservedWriter:
    def __init__(self, raw, root):
        self.raw, self.root = raw, root

    def write(self, data):
        if shutil.disk_usage(self.root).free < RESERVE + len(data):
            raise OSError('Archive stopped before consuming the reserved free space')
        return self.raw.write(data)

    def flush(self):
        return self.raw.flush()

    def tell(self):
        return self.raw.tell()


def save_archive(root, paths, target):
    paths = sorted(set(paths))
    for name in paths:
        assert not Path(name).is_absolute() and '..' not in Path(name).parts
    records = {name: record(root / name) for name in paths}
    packet_path = target / 'baseline.tar.gz'
    with packet_path.open('xb') as raw:
        with tarfile.open(fileobj=ReservedWriter(raw, target), mode='w:gz') as packet:
            for name in paths:
                packet.add(root / name, arcname=name, recursive=False)
    with tarfile.open(packet_path, 'r:gz') as packet:
        members = packet.getmembers()
        assert len(members) == len(paths) and {m.name for m in members} == set(paths)
        for member in members:
            original = records[member.name]
            if original['kind'] == 'symlink':
                assert member.issym() and member.linkname == original['target']
            else:
                assert member.isfile() and member.size == original['bytes']
                assert member.mode == original['mode']
                with packet.extractfile(member) as source:
                    assert hashlib.file_digest(source, 'sha256').hexdigest() == original['sha256']
    assert all(record(root / name) == original for name, original in records.items())
    with packet_path.open('rb') as stream:
        archive_hash = hashlib.file_digest(stream, 'sha256').hexdigest()
    return records, archive_hash


def main(*, stage_in_tmp=False):
    root = Path('/app')
    assert Path.cwd() == root
    git = lambda *args: subprocess.check_output(['git', *args], cwd=root)
    status = subprocess.run(['python', '-B', 'scripts/production_release_guard.py', 'status'],
                            capture_output=True, text=True, check=True, timeout=60)
    assert json.loads(status.stdout)['active'] is False
    assert git('branch', '--show-current').decode().strip() == 'hotfix/prod-snap-meta-final'
    assert git('rev-parse', 'HEAD').decode().strip() == EXPECTED_HEAD
    assert not git('status', '--porcelain', '--untracked-files=no')
    paths = set(git('ls-files', '--others', '--exclude-standard', '-z').decode().rstrip('\0').split('\0'))
    paths.discard('')
    env_paths = [name for name in ('.env', 'backend/.env', 'frontend/.env') if (root / name).exists()]
    for name in env_paths:
        assert (root / name).is_file() and not (root / name).is_symlink()
    paths.update(env_paths)
    # A staged copy must be downloaded and hash-verified durably before /app changes.
    target = (Path('/tmp/courier-2676-original-files-20261230-03')
              if stage_in_tmp else root / TARGET)
    assert not target.exists(), 'Exclusive target exists; inspect it, never overwrite.'
    assert shutil.disk_usage(target.parent).free > RESERVE
    os.umask(0o077)
    target.mkdir(mode=0o700)
    records, archive_hash = save_archive(root, paths, target)
    payload = {'observed_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
               'head': EXPECTED_HEAD, 'guard_active': False, 'env_paths': env_paths,
               'records': records, 'original_files_rechecked': True,
               'archive_content_verified': True, 'archive_sha256': archive_hash}
    manifest = target / 'baseline.json'
    manifest.write_text(json.dumps(payload, sort_keys=True, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({'baseline_dir': str(target), 'files': len(records), 'env_count': len(env_paths),
                      'baseline_sha256': hashlib.sha256(manifest.read_bytes()).hexdigest(),
                      'archive_sha256': archive_hash, 'archive_bytes': (target / 'baseline.tar.gz').stat().st_size,
                      'destination_free': shutil.disk_usage(target).free,
                      'app_free': shutil.disk_usage(root).free, 'staged_only': stage_in_tmp,
                      'head': EXPECTED_HEAD,
                      'guard_active': False, 'original_files_rechecked': True, 'archive_content_verified': True}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--stage-in-tmp', action='store_true')
    main(stage_in_tmp=parser.parse_args().stage_in_tmp)
