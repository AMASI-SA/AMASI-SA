# Generic isolated Linux rehearsal plan — NOT EXECUTED

This is a root-only reviewed plan/runner, not build evidence, lease, publication approval or acceptance. Author did not run/import the runner/helper, access Emergent, call guard/build, or change source/B.

## Mandatory new release pins, no historical defaults

Root reported production82c0f8a123b215d04ea5b9e2f2c7de4cef44c75f through PR2575 (frontend changed). Source20 is being recomposed and needs a new candidate. Old50b/A373/RG/candidate are historical INPUT ONLY in HISTORICAL-50B.json. New release pins are not supplied yet. The runner has NO A/J/RG/candidate/B defaults.

Supply exact lowercase full40hex A, J and B (pairwise distinct), exact rg5 ID, new reviewed candidate-intent SHA256, and actual native Host version. J is both the intent source-base and expected current /app HEAD. Reviewed entrypoint hashes are historical code-review bindings, not historical release selection; changed entrypoints refuse before import pending root review/new bundle. Fresh target AGENTS and CI review remain required.

## Root future command — not executed

Transfer linux_rehearsal.py, proof_check.py and REVIEWED-ENTRYPOINTS.json into a NEW root-owned directory outside /app and verify each SHA256 against MANIFEST before running:

```bash
python3 /tmp/<owned-runner-directory>/linux_rehearsal.py --source-sha <new-A-full40hex> --source-base-sha <new-J-full40hex> --deployment-sha <new-B-full40hex> --runtime-release-id <new-rg5-id> --candidate-intent-sha256 <new-candidate-sha256> --expected-host-node 24.19.0
```

Use20.20.2 only if that real native Host version is installed. No global host activation/install or version emulation is performed. One invocation covers only its actual Host; governed compiler remains original Node22.23.2/Yarn1.22.22. Public repo/origin are literal HTTPS AMASI-SA/AMASI-SA and https://mezansalla.com. Keep generated own evidence; no wrapper cleanup.

## Main workspace boundaries

Before creating the clone, the runner requires real Linux/POSIX, native `fcntl`, supported real CPU architecture, native Python>=3.11, matching actual `python3`, no inherited GitHub/other enumerated conflicting environment markers, and a real `/app/.git` directory. GitHub markers are refused, including empty marker keys; none are deleted. Unexpected inherited Git/Python/Node/package-manager override keys are refused rather than repaired. A differing inherited public origin is also refused. Native Host Node/Yarn versions and architecture are read directly.

The only commands run from `/app` are:

```text
git --no-optional-locks rev-parse HEAD
git --no-optional-locks symbolic-ref --short HEAD
git --no-optional-locks rev-parse HEAD^{tree}
git --no-optional-locks status --porcelain=v1 --untracked-files=no
<same-native-python> scripts/production_release_guard.py status
```

Each observation brackets the guard status with HEAD and tracked-status checks. It requires HEAD J, the production branch, no tracked changes, `active=false`, and no incomplete lease directory. The original guard's `status` opens/creates `.git/.mezan-production-release.lock.operation.lock` and uses `fcntl.flock`; this is disclosed operational lock metadata, not a lease. It does not create, abort or clear a lease. No `/app` fetch, pull, checkout, reset, build, source edit or untracked-file enumeration is performed.

Before the clone, after every watched command, every10 seconds while a long owned command runs, and finally, the main state is observed again. Any observed active lease, HEAD/branch/tracked drift, malformed output, nonzero status check or unavailable check refuses the rehearsal. It can terminate only the invocation's own child process group, created with `start_new_session=True`; it never signals an existing process. This polling is observation, not a lease or atomic reservation. A transient change between observations cannot be ruled out and no right to publish is conferred.

## Exact original build path in the owned clone

The run root is a new private `mkdtemp` under `/tmp`, outside `/app`; all clone, HOME, cache, temporary build and logs are task-owned. Public Git clone uses no inherited user credential helper and no terminal prompt. If the commit is not public/reachable, stop; no authenticated-source substitute is attempted.

Outer install/build child processes receive the original adapter's literal HOST_ENV_ALLOWLIST (CI, proxy, locale, PATH, TLS, temp/timezone/cache), plus owned HOME/cache/temp and the reviewed public origin. Unrelated live server credentials are not forwarded to dependency lifecycle scripts. Main read-only status keeps its real environment. Every inherited GitHub marker was already refused before child-environment construction; no marker is removed to alter reality. This is an owned-child environment boundary, not a changed guard or source setting.

1. Full public `git clone --no-checkout --no-hardlinks`, then detach the exact B in that own clone.
2. Require an empty clone status and actual J/A/B commit objects. Prove J ancestor A, A ancestor B, nonempty J→A, **full-history no intent changes in J..A**, unchanged J→A intent, and **nonempty A→B intent-only diff**. Prove the exact reviewed intent SHA256 and A/J/RG. Call original `load_release_intent()` and `verify_release_intent_git()` through `PYTHONPATH=backend:.` in the clone only.
3. Require actual native selected Host Node and Yarn1.22.22. Require absent backend identity, frontend build/proof and frontend node_modules.
4. In owned `frontend`, execute the original adapter `evidence`, then actual `yarn install --frozen-lockfile --non-interactive`. Create the CI's sentinel inside own node_modules.
5. Move **only the owned clone's .git** into its owned run-root backup. Invoke **plain `yarn build`**, with no GitHub-marker clearing. No direct `build:release` substitute is used.
6. The unchanged build-entry selects the unchanged Python Emergent adapter. It materializes the reviewed backend requirements in the clone; removes own inherited dependencies/build/proof/identity; uses its original neutral HOME and external cache; runs its pinned `frontend_release_toolchain.py ensure`, governed frozen install, governed two-pass `build:release`, and original frontend verifier. Original generated-file atomic writes/modes and cleanup are left intact. The wrapper performs no chmod/chown/umask or mode repair.
7. Require real generated outputs and disappearance of the host sentinel. Run original `verify_frontend_build.py --expected-git-sha A --reviewed-intent-v5` and **original `emergent_deployment_adapter.py verify-packages`**. Run `proof_check.py`, which preserves the Host CI's filesystem identity/proof assertions, binds source/base/RG to the explicit reviewed parameters, and uses explicit requirements rather than optimization-sensitive `assert`.
8. Restore only the own clone's Git metadata; require unchanged B and a clean clone; prove generated outputs remain untracked/ignored. Record J/A/B trees. Copy the four generated/input JSON documents into own evidence, and archive the same generated output paths as CI with `tar -czf`.
9. Record final main observations and the final qualified result. An observed drift overrides any successful build result. Evidence includes exact argv/cwd/exit/UTC, full raw stdout/stderr, their hashes/sizes, command/process-group records, before/after state, tree pins, generated-output archive and a SHA256/size manifest. The large working clone/cache are explicitly outside the evidence manifest; the generated output archive is included.

The build's watched deadline is45 minutes, matching the original Host job's envelope: public clone5min, outer install15min, build30min, frontend/package checks5min each and assertion/archive checks3min. A new watched step cannot begin after the shared deadline. Short main reads also have individual30-second limits; in-progress main observations and the final state capture can add that explicitly bounded observation/teardown time. This is not an OS-enforced45-minute job kill. The wrapper preserves first failures and makes no retry/rerun/waiver attempt. A failed or interrupted clone remains available; restoring own .git after failure is attempted without overwriting any unexpected path.

## Import and startup audit

Historical source bindings and locations are in SOURCE-AUDIT.json. Current release A/J/RG/B and candidate are explicit mandatory parameters, with no defaults. The following audit is historical50b/a373 code provenance, never acceptance of a future release. REVIEWED-ENTRYPOINTS.json checks actual target bytes again before imports; any mismatch requires fresh root review and a new bundle:

- `production_release_guard.py` top-level imports standard library plus `frontend_build_identity` and `release_protocol_v5`. Their entrypoints are filesystem/Git identity readers. The guard/these imports are byte-identical J→A. Only its original `status` CLI is permitted here.
- `emergent_deployment_adapter.py` imports standard library plus `release_protocol_v5`. Its intent validators inspect JSON/Git/manifests. Its package verifier's backend subprocess imports only `release_identity`/`release_health_payload` and their filesystem validation dependencies, never `backend.server`, DB, finance, ads, model or synchronization startup.
- The package verifier's frontend subprocess `require(...start-governed-runtime.cjs).validateGovernedRuntimeArtifact()` validates files. The module's `require.main === module` guard keeps server startup inactive on import.
- Actual build scripts execute the governed Vite **build** twice. Vite configuration's preview plugin registers a callback, whose middleware is activated only by Preview serving; importing/configuring it during a build does not start a server. The public origin is build metadata/config, not a request to that site's financial API.
- The required frozen dependency installs can execute the reviewed dependency lifecycle scripts and access package/toolchain registries, with outputs in the owned clone/cache/HOME. This plan does not claim a separate dependency supply-chain audit or zero network I/O. No new pip/npm/system-wide installation, backend startup or application endpoint probe is added.

## Deliberate CI boundary and retained failure

The source Host CI is `.github/workflows/mezan-production-release.yml`, job `emergent-node20-rehearsal`, matrix20.20.2/24.19.0. Two differences are required by this task: a public isolated clone replaces CI's local clone; the native non-GitHub environment must already be real, so CI's marker-removal command is **not copied**.

The CI's later `yarn start` step is **not included**: the governed entrypoint actually starts Vite `preview --host 0.0.0.0 --port3000 --strictPort`. Preview and shared-port exposure are prohibited here. The original package verifier's non-starting artifact validation remains included. This runner cannot establish HTTP routing, Content-Type, cache headers, deployed frontend bytes, Emergent snapshot order or production success. Exact HostB CI and later separately authorized original production verification cover those distinct layers.

The prior original Windows isolated-loader failure caused by native `0666` permissions remains a failure/limitation. Neither the runner nor its author changes modes, emulates `fcntl`/POSIX, clears markers, bypasses the loader or treats source-CI success as the missing native Linux rehearsal. A real Linux execution of this exact B is still required.

## Stop and handoff

Stop on any mismatch, failed original command, capacity/resource problem or changed main state; preserve all outputs. Never abort/clear a lease, retry into green, relax gates, start Preview, call native finance/provider/model services, prepare/prepublish/verify, merge or publish. Root alone decides whether to run this reviewed plan; a successful run supplies build/package evidence only and still requires separate concrete owner publication authorization and the original production protocol.
