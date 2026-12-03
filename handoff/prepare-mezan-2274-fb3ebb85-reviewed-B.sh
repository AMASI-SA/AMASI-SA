#!/usr/bin/env bash
# Exact-source V5 intent preparation only. No protected branch update or deployment.
set -Eeuo pipefail
umask 077
trap 'echo "STOP_LINE=$LINENO — NO PRODUCTION PUBLISH" >&2' ERR
ROOT="${MEZAN_REPO_DIR:-/app}"
REPO='AMASI-SA/AMASI-SA'
SOURCE_BRANCH='codex/unified-staff-courier-received-refunds-20261203'
PROD='hotfix/prod-snap-meta-final'
A='fb3ebb852579f8bd7199b63b0f22ac704f267fa7'
J='8fe936f6abe96871555ab1a6f0564bad0be7cbce'
RUN='47003718597'
ARTIFACT='15670898232'
JSON_SHA='1798f10417550b19f8cfd00ac5ebbc11d6fbf541312404b84874beffd2420654'
RELEASE_ID='rg5-60df74471f4a471872d2de95ed749e037cc001a890a68bb2563fc52effb02464'
for tool in git gh python3 curl; do command -v "$tool" >/dev/null; done
gh auth token --hostname github.com >/dev/null
unset GIT_ASKPASS SSH_ASKPASS PYTHONOPTIMIZE
export GH_PROMPT_DISABLED=1 GIT_TERMINAL_PROMPT=0 PYTHONDONTWRITEBYTECODE=1
export A J RUN ARTIFACT JSON_SHA RELEASE_ID SOURCE_BRANCH PROD REPO
# Read every workflow run (including reruns); select the latest attempt per workflow.
# This step prepares only the server intent. All 31 applicable server workflows must be green.
TMP="$(mktemp -d "${MEZAN_STAGE_DIR:-/tmp}/mezan-2274-intent.XXXXXXXX")"
trap 'if [ -n "${WORKTREE:-}" ] && [ -d "$WORKTREE" ]; then git -C "$ROOT" worktree remove "$WORKTREE" >/dev/null 2>&1 || true; fi; echo "EVIDENCE_DIR=$TMP"' EXIT
check_ci() {
  local kind="$1" repo="$2" pr="$3" head="$4" base="$5"
  gh api "repos/$repo/pulls/$pr" > "$TMP/$kind-pr.json"
  gh api --paginate "repos/$repo/actions/runs?head_sha=$head&event=pull_request&per_page=100" > "$TMP/$kind-runs.json"
  python3 -B - "$kind" "$head" "$base" "$TMP" <<'PY'
import json, pathlib, sys
kind, head, base, tmp = sys.argv[1:]
p = pathlib.Path(tmp)
pr = json.loads((p/f'{kind}-pr.json').read_bytes())
assert pr['head']['sha'] == head, f'STOP: {kind} source changed'
assert pr['base']['sha'] == base and pr['state'] == 'open' and not pr['merged'], f'STOP: {kind} base/PR changed'
assert pr['draft'] is True, 'STOP: candidate PR must remain draft during intent preparation'
server={320915169,322299937,324730696,326474052,330728564,330739464,335759269,335797767,337444116,338211988,340804677,344971566,349475519,367883676,367907600,367946370,371458152,371587333,374252590,375509286,375607499,375747544,380812173,388542917,388861620,396364833,408710636,429352672,429561659,432887145,438850400}
mobile={325318950,388021367,394620937,404918591,406172742,406215044,410833970,413402541,428337971,431988699,432232464,432885449,438849729,438876101,438895636,438923863}
conditional={397261534,417877971,418439017} if kind=='mobile' else set()
required=server if kind=='server' else mobile
latest={}
# Old gh versions emit consecutive JSON objects instead of a slurped array.
# Decode every complete page, including adjacent objects with no newline.
def pages(raw):
    decoder=json.JSONDecoder()
    pos=0
    result=[]
    while True:
        while pos < len(raw) and raw[pos].isspace(): pos+=1
        if pos==len(raw): break
        page,pos=decoder.raw_decode(raw,pos)
        assert isinstance(page,dict) and isinstance(page.get('workflow_runs'),list), 'STOP: invalid workflow page'
        result.append(page)
    assert result, 'STOP: empty workflow response'
    total=result[0]['total_count']
    assert isinstance(total,int) and total>=0 and all(page['total_count']==total for page in result), 'STOP: workflow count changed during pagination'
    rows=[run for page in result for run in page['workflow_runs']]
    assert len(rows)==total and len({run['id'] for run in rows})==total, 'STOP: incomplete or duplicate workflow pages'
    return result
# Regression checks for both possible gh separators and malformed/truncated input.
sample1={'total_count':2,'workflow_runs':[{'id':1}]}
sample2={'total_count':2,'workflow_runs':[{'id':2}]}
for sep in ('','\n','\r\n'):
    assert pages(json.dumps(sample1)+sep+json.dumps(sample2))==[sample1,sample2]
for invalid in (json.dumps(sample1),json.dumps(sample1)+json.dumps(sample1),'',json.dumps(sample1)+'{'):
    try: pages(invalid)
    except (AssertionError,ValueError): pass
    else: raise AssertionError('STOP: workflow pagination parser accepted invalid input')
for page in pages((p/f'{kind}-runs.json').read_text(encoding='utf-8')):
    for run in page['workflow_runs']:
        if run['head_sha']!=head: continue
        key=run['workflow_id']; order=(run['id'],run.get('run_attempt',1))
        old=latest.get(key)
        if old is None or order>(old['id'],old.get('run_attempt',1)): latest[key]=run
missing=required-latest.keys()
blocked=[(r['name'],r['status'],r.get('conclusion')) for k,r in latest.items() if not (r['status']=='completed' and (r.get('conclusion')=='success' or (k in conditional and r.get('conclusion')=='skipped')))]
assert not missing, f'STOP: {kind} required checks absent: {sorted(missing)}'
assert not blocked, f'STOP: {kind} checks incomplete or failed: {blocked}'
print(f'{kind.upper()}_EXACT_CI_PASS required={len(required)}')
PY
}
check_ci server "$REPO" 2274 "$A" "$J"
# Mobile source has already passed and merged; server publication is independent of APK build.
# No worktree or branch write occurs until the exact CI checks pass.
GIT_ROOT="$(git -C "$ROOT" rev-parse --show-toplevel)"
test "$GIT_ROOT" = "$ROOT"
case "$(git -C "$ROOT" remote get-url origin)" in
 https://github.com/AMASI-SA/AMASI-SA|https://github.com/AMASI-SA/AMASI-SA.git|git@github.com:AMASI-SA/AMASI-SA.git) ;;
 *) echo 'STOP: unexpected origin' >&2; exit 2;;
esac
(cd "$ROOT"; python3 -B scripts/production_release_guard.py status) > "$TMP/guard.json"
python3 -B - "$TMP/guard.json" <<'PY'
import json,sys
x=json.load(open(sys.argv[1])); assert x.get('active') is False and not x.get('incomplete_lease_directory'), 'STOP: production guard busy'
print('GUARD_INACTIVE')
PY
# Confirm this terminal is on the currently reviewed release and the prior publication is live.
test "$(git -C "$ROOT" rev-parse HEAD)" = "$J"
test -z "$(git -C "$ROOT" status --porcelain --untracked-files=no)"
curl -fsS --max-time 30 https://mezansalla.com/api/health > "$TMP/current-health.json"
python3 -B - "$TMP/current-health.json" <<'PY'
import json,sys
x=json.load(open(sys.argv[1])); r=x.get('release') or {}
assert x.get('ok') is True, 'STOP: production health not OK'
assert r.get('source_git_sha')=='13b4bd506a6eb04536ce18b17ee143454c4403c2', 'STOP: previous release not live'
assert r.get('release_id')=='rg5-10a609b7802ac36e5aa24e354938ae2508eb918899ef2aa699a4acfd023e98f5', 'STOP: previous release identity mismatch'
for k in ('verified_identity_available','backend_runtime_source_verified','release_control_source_bound','critical_file_hashes_match','frontend_build_verified'):
    assert r.get(k) is True, f'STOP: previous release verification missing: {k}'
print('PREVIOUS_PRODUCTION_IDENTITY_PASS')
PY
gg() { git -c credential.helper= -c 'credential.helper=!gh auth git-credential' "$@"; }
test "$(gg -C "$ROOT" ls-remote origin "refs/heads/$PROD" | awk '{print $1}')" = "$J"
test "$(gg -C "$ROOT" ls-remote origin "refs/heads/$SOURCE_BRANCH" | awk '{print $1}')" = "$A"
gh api "repos/$REPO/actions/artifacts/$ARTIFACT" > "$TMP/artifact.json"
python3 -B - "$TMP/artifact.json" <<'PY'
import json,os,sys
x=json.load(open(sys.argv[1])); r=x['workflow_run']
assert str(x['id'])==os.environ['ARTIFACT'] and not x['expired']
assert x['name']=='release-v5-reviewed-intent-candidate'
assert str(r['id'])==os.environ['RUN'] and r['head_sha']==os.environ['A']
assert x.get('digest')=='sha256:31ada18bea36f1750c578857d07019bbaabc22845bf69bf176aa8d7eeb72110c'
PY
mkdir "$TMP/artifact"
gh run download "$RUN" -R "$REPO" -n release-v5-reviewed-intent-candidate -D "$TMP/artifact"
INTENT="$TMP/artifact/release-intent-v5.json"
export INTENT
python3 -B - <<'PY'
import os,json,hashlib,pathlib
p=pathlib.Path(os.environ['INTENT']); b=p.read_bytes(); x=json.loads(b)
assert hashlib.sha256(b).hexdigest()==os.environ['JSON_SHA']
assert x['source_git_sha']==os.environ['A'] and x['source_base_git_sha']==os.environ['J']
assert x['schema_version']==2 and x['protocol_version']==5 and x['runtime_identity']['release_id']==os.environ['RELEASE_ID']
assert hashlib.sha1(f'blob {len(b)}\0'.encode()+b).hexdigest()=='4fc35c6262dcd61242356b0753f7b7fb985e1a47'
print('EXACT_CI_INTENT_HASH_PASS')
PY
gg -C "$ROOT" fetch --no-tags origin "refs/heads/$PROD:refs/remotes/origin/$PROD" "refs/heads/$SOURCE_BRANCH:refs/remotes/origin/$SOURCE_BRANCH"
test "$(git -C "$ROOT" rev-parse "refs/remotes/origin/$PROD")" = "$J"
test "$(git -C "$ROOT" rev-parse "refs/remotes/origin/$SOURCE_BRANCH")" = "$A"
git -C "$ROOT" merge-base --is-ancestor "$J" "$A"
git -C "$ROOT" diff --quiet "$J" "$A" -- release/release-intent-v5.json
WORKTREE="$TMP/worktree"
git -C "$ROOT" worktree add --detach "$WORKTREE" "$A"
(
 cd "$WORKTREE"
 PYTHONPATH="$WORKTREE/backend:$WORKTREE" python3 -B - <<'PY'
import os
from pathlib import Path
from scripts.emergent_deployment_adapter import load_candidate_release_intent
x=load_candidate_release_intent(Path(os.environ['INTENT']), source_git_sha=os.environ['A'], source_base_git_sha=os.environ['J'])
assert x['runtime_identity']['release_id']==os.environ['RELEASE_ID']
print('OFFICIAL_CANDIDATE_ADAPTER_PASS')
PY
 cp -- "$INTENT" release/release-intent-v5.json
 test "$(git diff --name-only)" = 'release/release-intent-v5.json'
 git diff --check
 git add -- release/release-intent-v5.json
 test "$(git diff --cached --name-only)" = 'release/release-intent-v5.json'
 git commit -m 'release(v5): exact reviewed intent B for unified staff release #2274'
 B="$(git rev-parse HEAD)"
 test "$(git rev-parse HEAD^)" = "$A"
 test "$(git rev-parse HEAD:release/release-intent-v5.json)" = "4fc35c6262dcd61242356b0753f7b7fb985e1a47"
 test "$(git diff --name-only "$A" "$B")" = 'release/release-intent-v5.json'
 test -z "$(git status --porcelain)"
 PYTHONPATH="$WORKTREE/backend:$WORKTREE" python3 -B - <<'PY'
import os
from scripts.emergent_deployment_adapter import load_release_intent
x=load_release_intent(); assert x['runtime_identity']['release_id']==os.environ['RELEASE_ID']
print('OFFICIAL_REVIEWED_B_ADAPTER_PASS')
PY
 test "$(gg ls-remote origin "refs/heads/$PROD" | awk '{print $1}')" = "$J"
 test "$(gg ls-remote origin "refs/heads/$SOURCE_BRANCH" | awk '{print $1}')" = "$A"
 # Recheck the shared guard just before the non-production source branch write.
 (cd "$ROOT"; python3 -B scripts/production_release_guard.py status) > "$TMP/guard-before-push.json"
 python3 -B - "$TMP/guard-before-push.json" <<'PY'
import json,sys
x=json.load(open(sys.argv[1])); assert x.get('active') is False and not x.get('incomplete_lease_directory'), 'STOP: production guard busy'
PY
 # Fast-forward only, and only the existing source PR's branch.
 gg push origin "$B:refs/heads/$SOURCE_BRANCH"
 test "$(gg ls-remote origin "refs/heads/$SOURCE_BRANCH" | awk '{print $1}')" = "$B"
 echo "REVIEWED_B_SHA=$B"
 echo "RELEASE_ID=$RELEASE_ID"
 echo 'STOP: B only. Re-run exact B CI; no protected merge, no runtime staging or publish performed.'
)
