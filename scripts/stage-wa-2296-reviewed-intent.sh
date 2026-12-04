#!/usr/bin/env bash
# Stage only the exact reviewed-intent B in a separate worktree and draft PR.
# Never merge, publish, acquire the production lease, or modify /app's checkout.
set -Eeuo pipefail
export GH_CONFIG_DIR=/root/.config/gh GIT_TERMINAL_PROMPT=0
unset GIT_ASKPASS SSH_ASKPASS VSCODE_GIT_IPC_HANDLE
REPO=AMASI-SA/AMASI-SA
APP=/app
BASE=hotfix/prod-snap-meta-final
J=45829e74d971c39e1f55793ea2f1edcadb5fdd38
A=d0cea12e15cbe608ae5d6ffb9b68f83b9883ea36
RUN=47237171699
ARTIFACT=15787644557
INTENT_SHA=f8d05332c9b81fa474af910034eae23896c797b3f58141fbcd5736d04bfab587
INTENT_BLOB=e9164b73f7eb53cce7e9f400514ac22d828a59b8
RELEASE=rg5-c47212f1ca90c28341a9f7d2b61b92634473413916b25f14b3ec3cdd857d72f1
BR=review/wa-conditional-pricing-intent-2296-20261204
P=release/release-intent-v5.json
gg() { git -c credential.helper= -c 'credential.helper=!gh auth git-credential' "$@"; }
die() { echo "STOP: $*" >&2; exit 1; }
remote_base() { gg -C "$APP" ls-remote origin "refs/heads/$BASE" | awk '{print $1}'; }
test "$(remote_base)" = "$J" || die "PRODUCTION_BASE_CHANGED"
R="$(mktemp -d /tmp/mezan-wa2296.XXXXXX)"
W="$R/worktree"
cleanup() { if test -d "$W"; then git -C "$APP" worktree remove --force "$W" >/dev/null 2>&1 || true; fi; rm -rf -- "$R"; }
trap cleanup EXIT
gh api "repos/$REPO/pulls/2296" >"$R/pr.json"
gh api "repos/$REPO/actions/runs?head_sha=$A&event=pull_request&per_page=100" >"$R/runs.json"
gh api "repos/$REPO/actions/artifacts/$ARTIFACT" >"$R/artifact.json"
python3 - "$R" "$A" "$RUN" "$BASE" <<'PY'
import json,sys
from pathlib import Path
p=Path(sys.argv[1]); a,run,base=sys.argv[2:]
pr=json.loads((p/"pr.json").read_text())
assert pr["state"]=="open" and not pr["merged"] and pr["head"]["sha"]==a and pr["base"]["ref"]==base, "PR_CHANGED"
runs=json.loads((p/"runs.json").read_text())["workflow_runs"]
latest={}
for r in sorted(runs,key=lambda x:(x["created_at"],x["id"])):
    latest[r["name"]]=r
expected={"CodeQL","MZ2 Track F native shipping","G47 Focused Integration","Security Gate","Snapchat Direct Active Publication","Snapchat Settings Management V2","Mezan Release Readiness","Qoyod Payment Freshness","WhatsApp catalog scoped paging (isolated checks)","Operational Balance Web","Operational Stock Eligibility"}
assert set(latest)==expected, "WORKFLOW_SET_CHANGED"
assert all(r["head_sha"]==a and r["status"]=="completed" and r["conclusion"]=="success" for r in latest.values()), "EXACT_HEAD_CI_NOT_GREEN"
assert latest["Mezan Release Readiness"]["id"]==int(run), "ARTIFACT_RUN_CHANGED"
art=json.loads((p/"artifact.json").read_text())
assert not art["expired"] and art["name"]=="release-v5-reviewed-intent-candidate" and art["workflow_run"]["id"]==int(run) and art["workflow_run"]["head_sha"]==a, "ARTIFACT_BINDING_CHANGED"
assert art["digest"]=="sha256:2d2fa8c4aecccce78c332bb75ae716cc12b19805bdcad465fe423117a0758a48", "ARTIFACT_DIGEST_CHANGED"
print("SOURCE_CI_AND_ARTIFACT_PASS")
PY
test -z "$(gg -C "$APP" ls-remote origin "refs/heads/$BR")" || die "REVIEW_BRANCH_ALREADY_EXISTS"
gg -C "$APP" fetch --no-tags origin "refs/heads/draft/wa-conditional-pricing-2291-base-20261204"
test "$(git -C "$APP" rev-parse FETCH_HEAD)" = "$A" || die "SOURCE_CHANGED"
test "$(git -C "$APP" rev-parse "$A^")" = "$J" || die "SOURCE_PARENT_CHANGED"
git -C "$APP" worktree add --detach "$W" "$A"
mkdir "$R/intent"
gh run download "$RUN" --repo "$REPO" --name release-v5-reviewed-intent-candidate --dir "$R/intent"
F="$R/intent/release-intent-v5.json"
test -f "$F" && test ! -L "$F" || die "INTENT_MISSING"
echo "$INTENT_SHA  $F" | sha256sum -c -
test "$(git -C "$W" hash-object "$F")" = "$INTENT_BLOB" || die "INTENT_BLOB_CHANGED"
(
  cd "$W"
  PYTHONPATH=backend:. python3 -B - "$F" "$A" "$J" "$RELEASE" <<'PY'
from pathlib import Path
import sys
from scripts.emergent_deployment_adapter import load_candidate_release_intent
p,a,j,release=sys.argv[1:]
d=load_candidate_release_intent(Path(p),source_git_sha=a,source_base_git_sha=j)
assert d["runtime_identity"]["release_id"]==release
print("CANDIDATE_INTENT_PASS")
PY
  cp -- "$F" "$P"
  git add -- "$P"
  test "$(git diff --cached --name-only)" = "$P"
  git commit -m "Freeze exact reviewed V5 intent for WhatsApp catalog source #2296"
  test "$(git rev-parse HEAD^)" = "$A"
  test "$(git diff --name-only "$A" HEAD)" = "$P"
  test "$(git rev-parse "HEAD:$P")" = "$INTENT_BLOB"
  PYTHONPATH=backend:. python3 -B - <<'PY'
from scripts.emergent_deployment_adapter import load_release_intent,verify_release_intent_git
verify_release_intent_git(load_release_intent())
print("REVIEWED_B_VERIFIED")
PY
)
B="$(git -C "$W" rev-parse HEAD)"
test "$(remote_base)" = "$J" || die "PRODUCTION_BASE_CHANGED_BEFORE_PUSH"
gg -C "$W" push origin "$B:refs/heads/$BR"
test "$(gg -C "$APP" ls-remote origin "refs/heads/$BR" | awk '{print $1}')" = "$B" || die "REVIEW_BRANCH_MISMATCH"
test "$(remote_base)" = "$J" || die "PRODUCTION_BASE_CHANGED_BEFORE_PR"
gh pr create --repo "$REPO" --base "$BASE" --head "$BR" --draft --title "Reviewed V5 intent: WhatsApp catalog #2296" --body "Source A $A, base J $J, intent B $B. Artifact $ARTIFACT from run $RUN; exact intent SHA256 $INTENT_SHA; release $RELEASE. Source CI 11/11 successful; intent-only transition verified. Fresh B CI and guarded publication required. No production merge or deployment."
echo "REVIEWED_B=$B"
echo "STAGED_ONLY_NO_PRODUCTION_CHANGE"
