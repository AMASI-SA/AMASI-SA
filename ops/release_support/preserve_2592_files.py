"""Private file preservation before the separately authorized PR2592 release.

Fetch this file by its exact metadata commit; never merge its branch into the
frozen source/intent pair. Run only from /app after official inactive status.
This copies files, not database records, and prints no file contents or secrets.
"""
import argparse
import datetime
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tarfile


def digest(stream):
    result = hashlib.sha256()
    while chunk := stream.read(1024 * 1024):
        result.update(chunk)
    return result.hexdigest()


class BoundedArchive:
    """Stop a compressed copy before it consumes the workspace reserve."""
    def __init__(self, stream, root, reserve=256 * 1024 * 1024):
        self.stream, self.root, self.reserve = stream, root, reserve
        self.budget = shutil.disk_usage(root).free - reserve
        self.written = 0
        assert self.budget > 0, 'No room above preservation reserve.'

    def write(self, data):
        assert self.written + len(data) <= self.budget, 'Compressed copy budget exhausted.'
        assert shutil.disk_usage(self.root).free >= self.reserve + len(data)
        written = self.stream.write(data)
        assert written == len(data)
        self.written += written
        return written

    def flush(self):
        self.stream.flush()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-head', required=True)
    parser.add_argument('--name', required=True)
    args = parser.parse_args()
    assert re.fullmatch('[0-9a-f]{40}', args.expected_head)
    assert re.fullmatch('courier-created-at-2592-[a-z0-9-]+', args.name)
    root = Path('/app')
    assert Path.cwd() == root and root.resolve() == root

    def git(*argv):
        return subprocess.check_output(['git', *argv], cwd=root)

    def workspace_matches():
        assert git('branch', '--show-current').decode().strip() == 'hotfix/prod-snap-meta-final'
        assert git('rev-parse', 'HEAD').decode().strip() == args.expected_head
        assert not git('--no-optional-locks', 'status', '--porcelain', '--untracked-files=no')

    result = subprocess.run(['python', '-B', 'scripts/production_release_guard.py', 'status'],
                            cwd=root, capture_output=True, text=True, check=True)
    assert json.loads(result.stdout)['active'] is False
    workspace_matches()
    names = set(os.fsdecode(x) for x in git('ls-files', '--others', '--exclude-standard', '-z').split(b'\0') if x)
    env_names = [x for x in ('.env', 'backend/.env', 'frontend/.env') if (root / x).exists()]
    for name in env_names:
        assert (root / name).is_file() and not (root / name).is_symlink()
    names.update(env_names)
    adapter_paths = ('frontend/node_modules', 'frontend/build',
                     'frontend/.release/reproducible-build.json', 'backend/release_identity.json')
    for name in adapter_paths:
        original = root / name
        if original.is_symlink() or original.is_file():
            names.add(name)
        elif original.exists():
            assert original.is_dir()
            for directory, folders, files in os.walk(original, followlinks=False):
                for child in folders + files:
                    path = Path(directory) / child
                    if path.is_symlink() or path.is_file():
                        names.add(path.relative_to(root).as_posix())

    records = {}
    for name in sorted(names):
        relative = Path(name)
        assert not relative.is_absolute() and '..' not in relative.parts
        original = root / relative
        assert original.parent.resolve().is_relative_to(root), 'Escaping parent; no files copied.'
        mode = stat.S_IMODE(original.lstat().st_mode)
        if original.is_symlink():
            records[name] = dict(kind='symlink', target=os.readlink(original), mode=mode)
        else:
            assert original.is_file(), 'Unsupported file type; no files copied.'
            with original.open('rb') as stream:
                sha = digest(stream)
            records[name] = dict(kind='file', bytes=original.stat().st_size, sha256=sha, mode=mode)

    assert shutil.disk_usage(root).free > 256 * 1024 * 1024
    parent = root / '.release-preserved'
    assert not parent.is_symlink()
    os.umask(0o077)
    parent.mkdir(mode=0o700, exist_ok=True)
    target = parent / args.name
    target.mkdir(mode=0o700, exist_ok=False)
    packet_path = target / 'baseline.tar.gz'
    with packet_path.open('xb') as raw:
        bounded = BoundedArchive(raw, root)
        with gzip.GzipFile(filename='', mode='wb', fileobj=bounded, compresslevel=6) as compressed:
            with tarfile.open(fileobj=compressed, mode='w|', dereference=False) as packet:
                for name in sorted(records):
                    packet.add(root / name, arcname=name, recursive=False)

    with tarfile.open(packet_path, 'r:gz') as packet:
        assert set(packet.getnames()) == set(records)
        for member in packet:
            record = records[member.name]
            original = root / member.name
            assert stat.S_IMODE(original.lstat().st_mode) == record['mode']
            assert member.mode == record['mode']
            if record['kind'] == 'symlink':
                assert original.is_symlink() and member.issym()
                assert os.readlink(original) == member.linkname == record['target']
            else:
                assert not original.is_symlink() and member.isfile()
                assert original.stat().st_size == member.size == record['bytes']
                with original.open('rb') as stream:
                    assert digest(stream) == record['sha256']
                with packet.extractfile(member) as stream:
                    assert digest(stream) == record['sha256']
    workspace_matches()
    with packet_path.open('rb') as stream:
        archive_sha = digest(stream)
    payload = dict(observed_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
                   head=args.expected_head, guard_active=False, env_paths=env_names,
                   records=records, original_files_rechecked=True,
                   archive_members_verified=True, archive_sha256=archive_sha)
    manifest = target / 'baseline.json'
    with manifest.open('x', encoding='utf-8') as stream:
        json.dump(payload, stream, sort_keys=True, indent=2)
    print(json.dumps(dict(baseline_dir=str(target), head=args.expected_head,
                          files=len(records), env_count=len(env_names),
                          original_files_rechecked=True, archive_members_verified=True,
                          baseline_sha256=hashlib.sha256(manifest.read_bytes()).hexdigest(),
                          archive_sha256=archive_sha, archive_bytes=packet_path.stat().st_size)))


if __name__ == '__main__':
    main()
