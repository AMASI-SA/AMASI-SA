#!/usr/bin/env bash
# PROPOSAL-02 DATA ONLY. ROOT REVIEW REQUIRED. NOT EXECUTED BY THE REVIEWER.
# External prerequisite: original /app guard status active=false, recorded by Root.
# No guard/lease/Preview/publish/server/provider/financial command is in this file.
set -euo pipefail
umask 077
test "$#" -eq 0
AMASI_B_SHA='a19fe68b564dc4725951ddbe696b5b4968e0bb0b'
AMASI_A_SHA='4db4ad270b273a0df12ea8aefa06e7f1e630e003'
AMASI_J_SHA='0e42e04bd29ebad2734d4fc8abedffa865045391'
AMASI_B_TREE='0b9cc42c7972ac270e0d4b03d609572b6b81d563'
AMASI_RG='rg5-66bb6a4a01c5ff08f5f1044bded20abcffb5a4ef78d179320ef0afb7011a5926'
AMASI_TASK_BRANCH='codex/amasi-finance-release-0e42-20261231'
# Source AGENTS records historical Native Host Node20.20.2. A mismatch stops;
# this is an expected input, not a claim of a current host observation.
AMASI_EXPECTED_HOST_NODE='20.20.2'
AMASI_CASE="$(mktemp -d /tmp/amasi-root-A19-native-v5.XXXXXXXX)"
if test ! -e /app/.release-preserved; then mkdir /app/.release-preserved; fi
test -d /app/.release-preserved
test ! -L /app/.release-preserved
AMASI_EVIDENCE="$(mktemp -d /app/.release-preserved/AMASI-AI-MANAGEMENT-20261226-root-A19-XXXXXXXX)"
AMASI_SEED="$AMASI_CASE/seed"
REHEARSAL_REPO="$AMASI_CASE/repo"
AMASI_SAVED_GIT="$AMASI_CASE/mezan-rehearsal-v5.git"
INTENT_SOURCE_SHA="$AMASI_A_SHA"
INTENT_SOURCE_BASE_SHA="$AMASI_J_SHA"
DEPLOYMENT_GIT_SHA="$AMASI_B_SHA"
mkdir "$AMASI_EVIDENCE/stages" "$AMASI_CASE/toolchain-cache" "$AMASI_CASE/outer-yarn-cache"
export PYTHONDONTWRITEBYTECODE=1
export REACT_APP_BACKEND_URL=https://mezansalla.com
export XDG_CACHE_HOME="$AMASI_CASE/toolchain-cache"
printf 'AMASI_CASE=%s\nAMASI_EVIDENCE=%s\n' "$AMASI_CASE" "$AMASI_EVIDENCE"
printf '%s\n' "$AMASI_CASE" > "$AMASI_EVIDENCE/case-path.txt"
printf '%s\n' "$BASHPID" > "$AMASI_EVIDENCE/launcher-pid.txt"
AMASI_LAST_STAGE='not_started'

amasi_finish() {
  AMASI_FINAL_RC=$?
  trap - EXIT
  set +e
  AMASI_RESTORE_RC=0
  if test -d "$AMASI_SAVED_GIT"; then
    if test ! -e "$REHEARSAL_REPO/.git"; then
      mv "$AMASI_SAVED_GIT" "$REHEARSAL_REPO/.git" \
        > "$AMASI_EVIDENCE/restore-git.stdout" 2> "$AMASI_EVIDENCE/restore-git.stderr"
      AMASI_RESTORE_RC=$?
    else
      AMASI_RESTORE_RC=2
    fi
  fi
  if test "$AMASI_FINAL_RC" -eq 0 && test "$AMASI_RESTORE_RC" -ne 0; then AMASI_FINAL_RC=2; fi
  printf '{"state":"NATIVE_PACKAGE_REHEARSAL_EXIT_RECORDED","exit_code":%s,"restore_git_exit_code":%s,"last_stage":"%s","B":"%s","A":"%s","local_http_phase":"NOT_EXECUTED","deployment":"NOT_PERFORMED"}\n' \
    "$AMASI_FINAL_RC" "$AMASI_RESTORE_RC" "$AMASI_LAST_STAGE" "$AMASI_B_SHA" "$AMASI_A_SHA" \
    > "$AMASI_EVIDENCE/NATIVE-RESULT.json"
  (
    cd "$AMASI_EVIDENCE" || exit
    find . -type f ! -name 'FILES.sha256' ! -name 'evidence.tar.gz' ! -name 'evidence.tar.gz.sha256' -print0 \
      | sort -z | xargs -0 -r sha256sum > FILES.sha256
    tar -czf evidence.tar.gz --exclude='./evidence.tar.gz' --exclude='./evidence.tar.gz.sha256' .
    sha256sum evidence.tar.gz > evidence.tar.gz.sha256
  ) > "$AMASI_CASE/evidence-seal.stdout" 2> "$AMASI_CASE/evidence-seal.stderr"
  AMASI_SEAL_RC=$?
  if test "$AMASI_FINAL_RC" -eq 0 && test "$AMASI_SEAL_RC" -ne 0; then AMASI_FINAL_RC=2; fi
  printf 'NATIVE_EXIT=%s EVIDENCE_SEAL_EXIT=%s EVIDENCE=%s\n' "$AMASI_FINAL_RC" "$AMASI_SEAL_RC" "$AMASI_EVIDENCE"
  # Retain seed, clone, cache, every stage and failed outputs. No deletion.
  exit "$AMASI_FINAL_RC"
}
trap amasi_finish EXIT

run_stage() {
  AMASI_LAST_STAGE="$1"
  shift
  set +e
  ( trap - EXIT; set -euo pipefail; "$@" ) \
    > "$AMASI_EVIDENCE/stages/$AMASI_LAST_STAGE.stdout" \
    2> "$AMASI_EVIDENCE/stages/$AMASI_LAST_STAGE.stderr"
  AMASI_STAGE_RC=$?
  set -e
  printf '%s\n' "$AMASI_STAGE_RC" > "$AMASI_EVIDENCE/stages/$AMASI_LAST_STAGE.exit"
  printf 'STAGE=%s EXIT=%s\n' "$AMASI_LAST_STAGE" "$AMASI_STAGE_RC"
  return "$AMASI_STAGE_RC"
}

stage_seed() {
  env GIT_TERMINAL_PROMPT=0 git clone --single-branch --branch "$AMASI_TASK_BRANCH" --no-hardlinks \
    https://github.com/AMASI-SA/AMASI-SA.git "$AMASI_SEED"
  git -C "$AMASI_SEED" checkout --detach "$AMASI_B_SHA"
  test "$(git -C "$AMASI_SEED" rev-parse HEAD)" = "$AMASI_B_SHA"
  test "$(git -C "$AMASI_SEED" rev-parse 'HEAD^{tree}')" = "$AMASI_B_TREE"
  cd "$AMASI_SEED"
  sha256sum -c "$AMASI_EVIDENCE/SOURCE-BODIES.sha256"
  printf '%s  %s\n' 14605b1c04e94fd0e28a64f3c14b5631997c68c48b6a970afece3c67e4b513db \
    release/release-intent-v5.json | sha256sum -c -
}

stage_original_git_and_clone() {
cd "$AMASI_SEED"
set -euo pipefail
deployment_git_sha="$(git rev-parse HEAD)"
source_git_sha="$(node -p 'require("./release/release-intent-v5.json").source_git_sha')"
source_base_git_sha="$(node -p 'require("./release/release-intent-v5.json").source_base_git_sha')"
[[ "$source_git_sha" =~ ^[0-9a-f]{40}$ ]]
[[ "$source_base_git_sha" =~ ^[0-9a-f]{40}$ ]]
test "$source_base_git_sha" != "$source_git_sha"
test "$source_git_sha" != "$deployment_git_sha"
git cat-file -e "${source_base_git_sha}^{commit}"
git cat-file -e "${source_git_sha}^{commit}"
git merge-base --is-ancestor "$source_base_git_sha" "$source_git_sha"
git merge-base --is-ancestor "$source_git_sha" "$deployment_git_sha"
! git diff --quiet "$source_base_git_sha" "$source_git_sha"
test -z "$(git rev-list --full-history \
  "${source_base_git_sha}..${source_git_sha}" -- \
  release/release-intent-v5.json)"
git diff --quiet \
  "$source_base_git_sha" "$source_git_sha" -- \
  release/release-intent-v5.json
git diff --quiet \
  "$source_git_sha" "$deployment_git_sha" -- \
  . ':(exclude)release/release-intent-v5.json'
! git diff --quiet \
  "$source_git_sha" "$deployment_git_sha" -- \
  release/release-intent-v5.json
PYTHONPATH=backend:. python - <<'PY'
from scripts.emergent_deployment_adapter import (
    load_release_intent,
    verify_release_intent_git,
)

intent = load_release_intent()
verify_release_intent_git(intent)
PY

test "$deployment_git_sha" = "$AMASI_B_SHA"
test "$source_git_sha" = "$AMASI_A_SHA"
test "$source_base_git_sha" = "$AMASI_J_SHA"
git clone --local --no-hardlinks "$AMASI_SEED" "$REHEARSAL_REPO"
git -C "$REHEARSAL_REPO" checkout --detach "$deployment_git_sha"
}

stage_absent() {
  node --version
  yarn --version
  test "$(node --version)" = "v$AMASI_EXPECTED_HOST_NODE"
  test "$(yarn --version)" = '1.22.22'
  test -f "$REHEARSAL_REPO/release/release-intent-v5.json"
  test ! -e "$REHEARSAL_REPO/backend/release_identity.json"
  test ! -e "$REHEARSAL_REPO/frontend/build"
  test ! -e "$REHEARSAL_REPO/frontend/.release/reproducible-build.json"
  test ! -e "$REHEARSAL_REPO/frontend/node_modules"
  worktree_status="$(git -C "$REHEARSAL_REPO" status --short)"
  test -z "$worktree_status"
}
stage_environment() {
  cd "$REHEARSAL_REPO/frontend"
  pwd
  node --version
  yarn --version
  python ../scripts/emergent_deployment_adapter.py evidence
}
stage_outer_install() {
  cd "$REHEARSAL_REPO/frontend"
  # Same original Host argv; its cache is confined to this owned case.
  env YARN_CACHE_FOLDER="$AMASI_CASE/outer-yarn-cache" yarn install --frozen-lockfile --non-interactive
  printf '%s\n' host-install-must-not-be-reused > node_modules/.host-install-sentinel
}
stage_hide_git() {
  test -d "$REHEARSAL_REPO/.git"
  test ! -e "$AMASI_SAVED_GIT"
  mv "$REHEARSAL_REPO/.git" "$AMASI_SAVED_GIT"
  test ! -e "$REHEARSAL_REPO/.git"
}
stage_package_entrypoint() {
  cd "$REHEARSAL_REPO/frontend"
  env -u GITHUB_ACTIONS -u GITHUB_SHA -u GITHUB_WORKSPACE yarn build
}
stage_outputs() {
  test -s "$REHEARSAL_REPO/frontend/build/index.html"
  test -s "$REHEARSAL_REPO/frontend/build/build-meta.json"
  test -s "$REHEARSAL_REPO/frontend/.release/reproducible-build.json"
  test -s "$REHEARSAL_REPO/backend/release_identity.json"
  test ! -e "$REHEARSAL_REPO/frontend/node_modules/.host-install-sentinel"
}
stage_frontend_verify() {
  cd "$REHEARSAL_REPO"
  python scripts/verify_frontend_build.py --expected-git-sha "$INTENT_SOURCE_SHA" --reviewed-intent-v5
}
stage_packages_verify() {
  cd "$REHEARSAL_REPO"
  python scripts/emergent_deployment_adapter.py verify-packages
}
stage_original_identity_assertions() {
cd "$REHEARSAL_REPO"
PYTHONPATH=backend:. python - <<'PY'
import json
from pathlib import Path

from frontend_build_identity import (
    read_frontend_build_identity,
    read_frontend_reproducibility_proof,
)
from release_identity import read_release_identity
from release_identity import release_health_payload
from release_protocol_v5 import (
    BACKEND_RUNTIME_SOURCE_SCOPE,
    RELEASE_CONTROL_SOURCE_SCOPE,
    source_manifest_summary,
)
from scripts.emergent_deployment_adapter import (
    _assert_isolated_backend_health,
)

root = Path.cwd()
intent = json.loads(
    (root / "release" / "release-intent-v5.json").read_text(encoding="utf-8")
)
metadata = json.loads(
    (root / "frontend" / "build" / "build-meta.json").read_text(
        encoding="utf-8"
    )
)
identity = json.loads(
    (root / "backend" / "release_identity.json").read_text(
        encoding="utf-8"
    )
)
frontend_build = read_frontend_build_identity(
    expected_git_sha=intent["source_git_sha"],
    require_git_source=False,
)
proof = read_frontend_reproducibility_proof(
    frontend_build=frontend_build,
)
health = read_release_identity()
health_payload = release_health_payload()
assert isinstance(metadata, dict)
assert frontend_build == intent["frontend_build"]
assert proof == intent["frontend_reproducibility"]
assert identity == intent["runtime_identity"]
assert identity["source_git_sha"] == intent["source_git_sha"]
assert identity["source_base_git_sha"] == intent["source_base_git_sha"]
assert identity["release_id"].startswith("rg5-")
assert identity["frontend_build"]["artifact_tree_sha256"] == intent["frontend_build"]["artifact_tree_sha256"]
assert identity["critical_file_hashes"] == intent["critical_file_hashes"]
assert frontend_build["toolchain"]["node"] == "22.23.2"
assert frontend_build["toolchain"]["yarn"] == "1.22.22"
assert health["verified_identity_available"] is True
assert health["backend_runtime_source_verified"] is True
assert health["release_control_source_bound"] is True
assert health["critical_file_hashes_match"] is True
assert health["frontend_build_verified"] is True
assert health["release_id"] == identity["release_id"]
assert health["source_git_sha"] == intent["source_git_sha"]
assert health["source_base_git_sha"] == intent["source_base_git_sha"]
assert health["backend_runtime_source"] == source_manifest_summary(
    intent["backend_runtime_source"],
    expected_scope=BACKEND_RUNTIME_SOURCE_SCOPE,
    label="Backend runtime source",
)
assert health["release_control_source"] == source_manifest_summary(
    intent["release_control_source"],
    expected_scope=RELEASE_CONTROL_SOURCE_SCOPE,
    label="Release control source",
)
assert "files" not in health["backend_runtime_source"]
assert "tombstones" not in health["backend_runtime_source"]
assert "files" not in health["release_control_source"]
assert "tombstones" not in health["release_control_source"]
_assert_isolated_backend_health(health, health_payload)
PY

}
stage_restore_and_clean() {
  cd "$REHEARSAL_REPO"
  test -d "$AMASI_SAVED_GIT"
  test ! -e .git
  mv "$AMASI_SAVED_GIT" .git
  worktree_status="$(git status --short)"
  tracked_generated="$(git ls-files -- backend/release_identity.json frontend/build frontend/.release)"
  test -z "$worktree_status"
  test -z "$tracked_generated"
  test "$(git rev-parse HEAD)" = "$AMASI_B_SHA"
}
stage_archive() {
  tar -czf "$AMASI_EVIDENCE/mezan-generated-release-v5.tar.gz" -C "$REHEARSAL_REPO" \
    frontend/build frontend/.release/reproducible-build.json \
    backend/release_identity.json release/release-intent-v5.json
  ( cd "$AMASI_EVIDENCE" && sha256sum mezan-generated-release-v5.tar.gz > mezan-generated-release-v5.sha256 )
  cp "$AMASI_EVIDENCE/stages/04_environment.stdout" "$AMASI_EVIDENCE/mezan-adapter-environment-v5.original"
  cp "$AMASI_EVIDENCE/stages/07_package_entrypoint.stdout" "$AMASI_EVIDENCE/mezan-adapter-build-v5.original.stdout"
  cp "$AMASI_EVIDENCE/stages/07_package_entrypoint.stderr" "$AMASI_EVIDENCE/mezan-adapter-build-v5.original.stderr"
  cp "$AMASI_EVIDENCE/stages/10_packages_verify.stdout" "$AMASI_EVIDENCE/mezan-package-boundary-v5.original.json"
  printf '%s\n' 'NOT_EXECUTED: native local HTTP route phase; no port was opened or changed.' > "$AMASI_EVIDENCE/LOCAL-HTTP-PHASE.txt"
}

cat > "$AMASI_EVIDENCE/SOURCE-BODIES.sha256" <<'AMASI_PINS'
b37ba3983251565476b953eb89f2f28078b4b4eb7cd1987dc0d557840672f017  frontend/package.json
bde39d8a0c6c7870f566de331b35f3c1f1978e879bda0f3825985783da59f6a8  frontend/scripts/build-entry.cjs
31583e3777ab2b899697085a34b9f55bb9fff9f79a82631468d28b1a7b24c80e  scripts/frontend_release_toolchain.py
dc05ee02ba8dc373d4d85f52f684dadcc59537fc6c019e427b09ffc7ca224e36  scripts/verify_frontend_build.py
4f32267f74505dc424f7a55af396ca817014d611b0752e0f76832bb1daab5461  AGENTS.md
68ec9e4760b56a40d36aacc82f4ff3842b690d28b4c80b61e5b7164671f8306c  .github/workflows/mezan-production-release.yml
17a15c0bbfeebed20b8bc3d17e7fc385684f7b4c345a4e805b7095bb12abd3e4  scripts/emergent_deployment_adapter.py
f0810a0ed8afee1d515c4b7f0db75409c2b7b388615b99c639a9d02eb9e3e5bf  frontend/scripts/build-release-frontend.cjs
AMASI_PINS
run_stage 01_seed stage_seed
run_stage 02_original_git_and_clone stage_original_git_and_clone
run_stage 03_absent stage_absent
run_stage 04_environment stage_environment
run_stage 05_outer_install stage_outer_install
run_stage 06_hide_git stage_hide_git
run_stage 07_package_entrypoint stage_package_entrypoint
run_stage 08_outputs stage_outputs
run_stage 09_frontend_verify stage_frontend_verify
run_stage 10_packages_verify stage_packages_verify
run_stage 11_original_identity_assertions stage_original_identity_assertions
run_stage 12_restore_and_clean stage_restore_and_clean
run_stage 13_archive stage_archive
