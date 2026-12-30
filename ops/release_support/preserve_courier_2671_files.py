"""Run only in the official /app terminal after an inactive official guard status."""
import datetime
import hashlib
import json
import os
import stat
import subprocess
import tarfile
from pathlib import Path

root = Path('/app')
assert Path.cwd() == root
def git(*args):
    return subprocess.check_output(['git', *args], cwd=root)
status = subprocess.run(['python', '-B', 'scripts/production_release_guard.py', 'status'],
                        cwd=root, capture_output=True, text=True, check=True, timeout=60)
assert json.loads(status.stdout)['active'] is False
assert git('branch', '--show-current').decode().strip() == 'hotfix/prod-snap-meta-final'
assert git('rev-parse', 'HEAD').decode().strip() == '84ca1ddebde82cb04aa2b4f11d9303d18f052953'
assert not git('status', '--porcelain', '--untracked-files=no')
paths = set(git('ls-files', '--others', '--exclude-standard', '-z').decode().rstrip('\0').split('\0'))
paths.discard('')
env_paths = [p for p in ('.env', 'backend/.env', 'frontend/.env') if (root / p).exists()]
for p in env_paths:
    assert (root / p).is_file() and not (root / p).is_symlink()
paths.update(env_paths)
target = root / '.release-preserved/courier-preview-2671-original-files-20261230-01'
assert not target.exists(), 'Preservation directory exists; inspect it instead of overwriting.'
os.umask(0o077)
target.mkdir(mode=0o700)
records = {}
with tarfile.open(target / 'baseline.tar', 'x') as packet:
    for name in sorted(paths):
        p = root / name
        assert not Path(name).is_absolute() and '..' not in Path(name).parts
        if p.is_symlink():
            records[name] = {'kind': 'symlink', 'target': os.readlink(p)}
        else:
            assert p.is_file()
            data = p.read_bytes()
            records[name] = {'kind': 'file', 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest(),
                             'mode': stat.S_IMODE(p.stat().st_mode)}
        packet.add(p, arcname=name, recursive=False)
for name, record in records.items():
    p = root / name
    if record['kind'] == 'symlink':
        assert p.is_symlink() and os.readlink(p) == record['target']
    else:
        assert hashlib.sha256(p.read_bytes()).hexdigest() == record['sha256']
payload = {'observed_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
           'head': git('rev-parse', 'HEAD').decode().strip(), 'guard_active': False,
           'env_paths': env_paths, 'records': records, 'original_files_rechecked': True}
manifest = target / 'baseline.json'
manifest.write_text(json.dumps(payload, sort_keys=True, indent=2) + '\n', encoding='utf-8')
print(json.dumps({'baseline_dir': str(target), 'files': len(records), 'env_count': len(env_paths),
                  'baseline_sha256': hashlib.sha256(manifest.read_bytes()).hexdigest(),
                  'archive_bytes': (target / 'baseline.tar').stat().st_size,
                  'head': payload['head'], 'guard_active': False, 'original_files_rechecked': True}))
