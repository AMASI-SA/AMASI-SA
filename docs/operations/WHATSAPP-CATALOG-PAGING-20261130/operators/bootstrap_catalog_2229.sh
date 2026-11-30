#!/usr/bin/env bash
# Evidence-only bootstrap for the independently reviewed PR2229 operator.
# This downloads only pinned helper bytes; deployment source remains protected M.
set -euo pipefail
umask 077
cd /app
python3 -B - <<'PY'
import hashlib, json, os, pathlib, stat, subprocess
root = pathlib.Path('/app')
def stop(message):
    raise SystemExit(message)
if root.resolve() != root or not (root / '.git').is_dir() or (root / '.git').is_symlink():
    stop('STOP: run from the real /app checkout.')
def git(*args):
    return subprocess.check_output(['git', '-C', '/app', *args], stderr=subprocess.PIPE, timeout=45).decode().strip()
if git('rev-parse', '--show-toplevel') != '/app':
    stop('STOP: wrong checkout.')
if git('rev-parse', '--absolute-git-dir') != '/app/.git':
    stop('STOP: unexpected Git directory.')
if git('symbolic-ref', '--short', 'HEAD') != 'hotfix/prod-snap-meta-final':
    stop('STOP: unexpected source branch.')
if git('rev-parse', 'HEAD') not in {
    '5560fe3706ea78f8ae59b19565587abaf43ebe0c',
    'e4dd3b1604cc80908788a8294bb1fb4b74369f32',
}:
    stop('STOP: source head changed; do not reset it.')
if git('status', '--porcelain=v1', '--untracked-files=no'):
    stop('STOP: tracked files changed; preserve them.')
if git('remote', 'get-url', 'origin') not in {
    'https://github.com/AMASI-SA/AMASI-SA',
    'https://github.com/AMASI-SA/AMASI-SA.git',
    'git@github.com:AMASI-SA/AMASI-SA',
    'git@github.com:AMASI-SA/AMASI-SA.git',
}:
    stop('STOP: unexpected origin.')
trusted = {
    'scripts/production_release_guard.py': '4e56f1f60f5f79931658b8f95a0aeb2269471025ca84f7e5b651cd284806349a',
    'scripts/emergent_deployment_adapter.py': '17a15c0bbfeebed20b8bc3d17e7fc385684f7b4c345a4e805b7095bb12abd3e4',
    'backend/frontend_build_identity.py': '7896dfa2c9b4fea8c426b47c5b75e331380c0a4a3f947028aa4f5afa101f9d87',
    'backend/release_protocol_v5.py': '1961ac18a5363ec425ceec4f98f96f611d378b09e19380d4756bd6776987d8ef',
}
for relative, expected in trusted.items():
    path = root / relative
    if path.resolve() != path or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
        stop('STOP: reviewed release tooling changed.')
lease_dir = root / '.git/mezan-production-release.lock'
for path, directory in (
    (root / '.git/.mezan-production-release.lock.operation.lock', False),
    (lease_dir, True),
    (lease_dir / 'lease.json', False),
):
    if os.path.lexists(path):
        info = path.lstat()
        valid_kind = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
        if stat.S_ISLNK(info.st_mode) or not valid_kind or (not directory and info.st_nlink != 1):
            stop('STOP: unsafe release-state path; preserve it for review.')
result = json.loads(subprocess.check_output(
    ['python3', '-B', 'scripts/production_release_guard.py', 'status'],
    stderr=subprocess.PIPE, timeout=45))
if result.get('active') is not False or result.get('incomplete_lease_directory'):
    stop('STOP: a release lease is active or incomplete; do not clear it.')
print('Initial source and inactive guard checks passed.')
PY
catalog_ops_dir="$(mktemp -d /tmp/catalog-2229-ops.XXXXXX)"
catalog_helper_commit='51e95d69bb2882a6737f05aea7b3c8ecf289ca88'
catalog_helper_base='docs/operations/WHATSAPP-CATALOG-PAGING-20261130/operators'
git fetch --no-tags origin refs/heads/codex/whatsapp-catalog-publish-evidence-20261130
git merge-base --is-ancestor "$catalog_helper_commit" FETCH_HEAD
git show "$catalog_helper_commit:$catalog_helper_base/catalog_2229.py" > "$catalog_ops_dir/catalog_2229.py"
git show "$catalog_helper_commit:$catalog_helper_base/catalog_2229.sh" > "$catalog_ops_dir/catalog_2229.sh"
printf '%s  %s\n' \
  'a446f7347216b0f679bce9873ed178f27a912289bd18d5924f5791bd126c3b88' "$catalog_ops_dir/catalog_2229.py" \
  'ef27803ae5610c17f5ba380f571ef021bd759c5ee60cc0980df713a6f107d3e4' "$catalog_ops_dir/catalog_2229.sh" \
  | sha256sum --check
printf 'CATALOG_OPERATOR=%s/catalog_2229.sh\n' "$catalog_ops_dir"
bash "$catalog_ops_dir/catalog_2229.sh" prepare
