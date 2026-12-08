# PR #2334 — Mezan commercial release: published and verified

Date: 2026-12-08. Scope: authorized continuation, merge, and publication of the
Mezan commercial release. This is an evidence-only checkpoint; it must not be
added to the frozen release A/B history or used as a deployment source.

## Final acceptance — published and verified

**Release complete.** PR #2334 was merged normally and published once to Mezan.
The platform recorded a new deployment at **2026-12-08 19:53 Asia/Riyadh**.
Official Production verification finished successfully at
**2026-12-08T17:10:22.860655+00:00** (20:10 Asia/Riyadh), and fresh guard status
at 17:10:43Z reported **active=false**.

| Acceptance item | Result |
| --- | --- |
| A workflows | 24/24 applicable passed |
| B workflows | 24/24 applicable passed |
| M push workflows | 4/4 passed |
| Actual /app governed adapter | Exit 0; exact reviewed artifact/package identities |
| Prepare and prepublish | Same A/M/release identity; ready_to_publish=true |
| Emergent | One publication; new Published version 94e8df1; Deployment finished Dec 8, 07:53 PM |
| Official production verifier | Exit 0; verified=true; checks=3 |
| Frontend requests | 772 per probe, 2316 across all three probes |
| Release lease | Closed by successful verifier; fresh status active=false |

- Source A: `5c967cdda826c4a95d7f25d86a99d2a8b847e230`.
- Intent B: `8cec824943b9e471785fc55f583ed76180c97f04`.
- Production merge M: `fbfc103ef6a8941af4ef0ffa6b2dad545941a24f`.
- B/M tree: `0f32fa49227b9b666f87edd5bf3e3c70efa3775f`.
- Runtime release: `rg5-f311c90db934787e39d3f60ded7f69885ba3e04ab82892ecf138d38da8745863`.
- Observed boot: `2026-12-08T16:52:42.931605+00:00`.
- Frontend artifact tree: `270428672cf5195b4ef246f5cb23cae29a28580de2b9bef3cc514793eecf4523`.

The complete, unmodified [official Production receipt](production-verify.json)
is preserved alongside this record. It was transferred from the deployment
workspace and verified byte-for-byte:
**43197 bytes**, SHA256
`c9ddccdac4d434d00b8c10992659ea08bf7a6fef3c33203b6257f423c10cc515`,
Git blob `d9105eb06740894731a4ff439698ac6d0f37617c`.

An independent read-only review matched the receipt's source/control summaries
to the reviewed intent (Backend 1548 files, release-control 347 files), checked
metadata request variants, shell cache headers and retirement service-worker
proof, and found no missing release acceptance gate.

**Runtime scope:** publishing the reviewed code does not activate the optional
commercial/payment features or wire the manual staff-link helper. That helper
still needs its actual approval UI/caller, scoped key and index setup. Final
cart-to-order matching, retained sale evidence after cancellations/returns, and
realized profit after actual costs remain separate development/acceptance work.
No live test order was created by this release task.

**Next safe action:** release work is complete. Continue any functional
activation or remaining sales-outcome development in a separate task branch.
Do not republish this already verified release or deploy this evidence branch.

## Historical checkpoint trail

The sections below retain earlier observations in chronological order.
Statements such as “not yet published” describe those past checkpoints and are
superseded by the final acceptance above.

## Repository and immutable source

- Repository: `AMASI-SA/AMASI-SA`.
- Release PR: https://github.com/AMASI-SA/AMASI-SA/pull/2334
- Release branch: `release/whatsapp-commercial-mezan-20261208`.
- Production branch: `hotfix/prod-snap-meta-final`.
- Reviewed Production base J: `c6df3f9955e47d5800801062ed4ae320f1ffb713`.
- Source A: `5c967cdda826c4a95d7f25d86a99d2a8b847e230`.
- Intent commit B: **not yet created at this checkpoint**.
- Production merge M: **not yet performed at this checkpoint**.

The source combines the commercial knowledge/coupon work reviewed in #2331,
the audited dependency correction from #2332, and the manual staff attribution
verifier from #2333. Existing feature configuration is preserved. The separate
WhatsApp architecture/runtime work is outside this release.

## Verified candidate artifact

Readiness run: https://github.com/AMASI-SA/AMASI-SA/actions/runs/48097856260

- Artifact: `release-v5-reviewed-intent-candidate`, ID `16185027184`.
- Archive size: `471886` bytes.
- Archive SHA256: `4d8031bc06cf10cce932e0f19e3b4446a7b15016faeda5c11df97389ec5aab31`.
- Candidate intent SHA256: `9843385d55e1b9c7efcfbe80e25238114d8af76d52f1bac8c3bc62f1535cafd9`.
- Candidate Git blob: `288c977150550338d0735a131efa8db104ee4df4`.
- Intended runtime release ID: `rg5-f311c90db934787e39d3f60ded7f69885ba3e04ab82892ecf138d38da8745863`.
- Frontend artifact tree SHA256: `270428672cf5195b4ef246f5cb23cae29a28580de2b9bef3cc514793eecf4523`.
- Bound backend runtime source: `1548` files.
- Bound release-control source: `347` files.

The release owner verified the downloaded archive digest and successfully ran
the repository's `load_candidate_release_intent` against exact A/J. This proves
candidate validation; it does not prove B, merged-source acceptance, actual
Cloud publication, or live runtime identity.

## Verification and live state at this checkpoint

- Latest exact-A CI readback: **21 of 24 workflows succeeded**, three Mongo
  suites still running; no completed failure reported. Re-read live CI before
  proceeding; this checkpoint is not an all-green claim.
- Source-A Release Readiness succeeded. Its Node 20/24 clean-clone adapter
  rehearsals are conditional on reviewed B and are not accepted merely because
  the candidate-A workflow succeeded.
- Local repository readback: HEAD equals A; `git status --short` empty.
- Actual shared `/app` readback reported by the release owner: official guard
  `active=false`; HEAD equals J; tracked working tree clean.
- Live site still reports previous governed source
  `44fd9b8e46c908297f709b1bc25abd51a67c131a`, release
  `rg5-d9590cd6b397cc96bfe3f46d31fbdc61d87c8ffc68fc2848d32817dff77e65dc`.
- No new lease, publication, or live identity verification for this release has
  been performed. **Production runtime changed by this task: no.**

Direct local Git push has no configured authentication. The release owner is
using the authorized GitHub connector for repository mutations; no credentials
are recorded here.

## Required next actions

1. Require every applicable exact-A workflow to finish successfully and recheck
   the production branch remains J. Preserve any newer concurrent release.
2. Commit the reviewed candidate bytes as B, changing only
   `release/release-intent-v5.json`. Verify exact remote blob and A-to-B diff.
   Do not squash, rebase, or add source/documentation changes after A.
3. Require complete exact-B CI and both Host Node `20.20.2` and `24.19.0`
   clean-clone adapter rehearsals. The governed build toolchain remains Node
   `22.23.2` and Yarn `1.22.22`.
4. Merge normally with an expected-head check. Verify M preserves A/B ancestry,
   its tree equals B, and A-to-M changes only the reviewed intent.
5. In the actual shared `/app`, re-read official guard status and continue only
   with `active=false`. Preserve unrelated files; fast-forward the production
   branch to the reviewed merge. Never use `git reset --hard`.
6. Before creating a lease, run the actual configured adapter from
   `/app/frontend` with reviewed public client origin:
   `REACT_APP_BACKEND_URL=https://mezansalla.com yarn build`.
   Require exact intent, package-boundary and generated-artifact verification.
7. After that adapter succeeds, run official `prepare --actor <current-task>`,
   then `prepublish` immediately before the single authorized
   **Manage Publishing → Re-publish changes** action.
8. Preserve sanitized build evidence and observe an explicitly newer
   **Deployment Succeeded**. Do not treat the GitHub merge or CI as deployment.
9. Run `python scripts/production_release_guard.py verify --url https://mezansalla.com`.
   Require all three consecutive probes to match intended source and runtime
   identity, all required backend/control/frontend verification fields, and
   exact JSON bytes/MIME for canonical and cache-busted `/build-meta.json`.
   Then require official `status` to return `active=false`.

## Functional limits and retained work

The manual attribution addition is a verified helper with explicit owner
selection checks and bounded unique linkage. It does not add an authenticated
selection UI, launcher, route, runtime hook, key provisioning, index migration,
or activation. Publishing this source does not establish real order linkage.

Paid observation is not a retained sale or realized contribution. The complete
nonbuyer opportunity cohort, returns/cancellations and verified actual costs
remain necessary before claiming conversion or realized profit. No real test
order, financial/provider write, customer message, or optional feature
activation is authorized by this evidence record or performed by its author.

Continuation sources:

- Applicable source-A `AGENTS.md`: production Protocol v5 and continuity rules.
- `docs/operations/WHATSAPP-PRODUCT-COMMERCIAL-20261207/STATUS.md`.
- `docs/operations/WHATSAPP-MANUAL-STAFF-LINK-20261208.md`.
- `.github/workflows/mezan-production-release.yml`.
- `scripts/production_release_guard.py`.

Issue #1006 has reached its 2500-comment limit. Persist this checkpoint on an
evidence-only branch/appropriate task record and link it from the task PR.
Do not append it to another task's comment or alter the frozen release source.


## Source accepted and intent-only B frozen — 2026-12-08

The coordinator freshly re-read all 24 applicable source-A workflows: completed/success. The Production base remained J and the PR head remained A immediately before freezing B.

- B: `8cec824943b9e471785fc55f583ed76180c97f04`.
- B tree: `0f32fa49227b9b666f87edd5bf3e3c70efa3775f`.
- Exactly one changed path A..B: `release/release-intent-v5.json`.
- Remote candidate blob matches `288c977150550338d0735a131efa8db104ee4df4`.
- Local official `load_release_intent` and `verify_release_intent_git` completed successfully, exit 0, against fetched B. Worktree clean and intent SHA256 unchanged.
- The bootstrap import logs that the ignored local runtime identity has not yet been materialized. This is not an adapter-build acceptance; the intent validation itself passed.
- Final B Readiness: https://github.com/AMASI-SA/AMASI-SA/actions/runs/48101786142 (started, completion not yet established).
- All B gates and clean-clone rehearsals still require completion. No merge, lease, /app source change or publication yet.

Source-A completed evidence: Security Gate 500 suites/5792 tests with zero production dependency advisories; commercial facts 91 tests; manual link 5 tests; paired CSA run48092855925 used exact Mezan A and passed 12 tests. Operational Balance Backend 8799 tests/169 subtests, frontend1886 tests; Review Completion1682 tests/728 subtests; Stock Eligibility7167 tests/97 subtests. These counts are separate suites and may overlap; they are not a unique-test total.

Next: final B gates and clean adapter rehearsals, normal merge preserving the B tree, actual /app adapter, owned prepare/prepublish, one publication, explicit newer deployment success, three-probe verify and inactive guard. Evidence branch is `evidence/pr2334-whatsapp-commercial-20261208`; never deploy this documentation branch.


## Reviewed B rehearsal accepted; deployment host preflight

Readiness B run 48101786142 completed successfully. Both clean-clone jobs actually executed and passed: 147604654442 on Host Node20.20.2 and 147604654417 on Host Node24.19.0. The coordinator independently verified the downloaded evidence ZIP digests, parsed the package-boundary JSON, and checked exact source/release identity and artifact tree in both build logs. Results are retained in `ci-rehearsal-summary.json` beside this record.

The package proof verifies isolated Backend health without Git or a sibling Frontend; runtime package1549 files includes the generated identity in addition to1548 governed Backend source files. Frontend package1849 files serves the governed metadata as application/json. These are CI rehearsals, not an observed Emergent Cloud Build transcript or a live deployment.

Final B Security Gate run48101785817/job147602759257 passed500 suites/5792 tests and zero production dependency vulnerabilities, no audit exceptions. Latest observed B status21/24 applicable workflows successful; Stock, Review Completion and Operational Balance remain in progress. The branch-restricted TikTok candidate workflow is intentionally not applicable.

Fresh actual shared /app preflight in a separate terminal: guard inactive, HEAD=J, branch=hotfix/prod-snap-meta-final, tracked tree clean, Host Node=v24.19.0, Yarn1.22.22, free disk2401169408 bytes. No /app source change, lease, merge or publication occurred at this checkpoint.


## All B gates passed; normal production merge completed

The coordinator freshly verified all24 applicable B workflows completed successfully; the single branch-restricted TikTok workflow was the documented non-applicable skip. PR#2334 was open, mergeable/clean, exact B and base J immediately before merge. The actual /app guard was freshly inactive and tracked HEAD remained clean J.

Normal merge completed through GitHub with expected head B:
- M=`fbfc103ef6a8941af4ef0ffa6b2dad545941a24f`.
- Parents: J=`c6df3f9955e47d5800801062ed4ae320f1ffb713`, then B=`8cec824943b9e471785fc55f583ed76180c97f04`.
- M tree equals B=`0f32fa49227b9b666f87edd5bf3e3c70efa3775f`.
- A..M changes only the release-intent file. Official verify_release_intent_git with deployment_git_sha=M completed locally with exit0 after fetching the remote production branch. No source changes were introduced by merge.

Production branch changed=yes. Live Production runtime changed=no at this checkpoint; a GitHub merge alone is not a deployment. No lease or publication yet. Push Readiness48105837545 is running on M. Next: fresh /app status, fast-forward to exact M, actual adapter, official owned prepare/prepublish and one publication, then new explicit deployment success and three-probe verification.


## Actual deployment workspace checkpoint — 2026-12-08T16:31Z

- `/app` was fast-forwarded normally from J to exact merged commit `fbfc103ef6a8941af4ef0ffa6b2dad545941a24f`; tree equals reviewed B `0f32fa49227b9b666f87edd5bf3e3c70efa3775f` and tracked files were clean.
- Before source update, official Release Guard status was inactive. No lease has been prepared and no publication action has been taken.
- The actual `REACT_APP_BACKEND_URL=https://mezansalla.com yarn build` adapter refused before installing/building because the shared workspace contains generated Python `__pycache__` bytecode. Exit 1 at 2026-12-08T16:31:23Z. The fail-closed source-manifest guard was preserved.
- Next safe step: inventory and reversibly quarantine only untracked generated bytecode outside `/app`, run Python diagnostics with bytecode generation disabled, then retry the unchanged reviewed adapter. No source/intent/guard change is authorized by this housekeeping step.
- M push Readiness run 48105837545 independently verified successful: all seven jobs including both Node host clean-clone rehearsals and the manual redeploy handoff. Security and Legal also succeeded; CodeQL was still running at this checkpoint.
- Production branch changed: yes. Live production deployment changed: no.


## M acceptance and workspace housekeeping

- Root independently verified all four M push runs successful: Readiness 48105837545, Security 48105837455, CodeQL 48105837434, Public Legal Pages 48105837637.
- The actual runtime-source inventory found exactly two untracked generated files in `backend/__pycache__` (120563 bytes) and no additional bytecode locations in Backend/control scan roots. The directory was moved reversibly outside `/app` to `/tmp/mezan-pr2334-bytecode-24m8xs_c/backend__pycache__`; no tracked source was edited.
- The first rename-only attempt was rejected by the filesystem boundary (EXDEV) before any move; the subsequent standard move succeeded. Prior failed adapter log/result were retained with `.first-attempt` suffix.
- The same official adapter retry is now running at exact M, using `PYTHONDONTWRITEBYTECODE=1` to prevent diagnostic imports from recreating generated cache files. Guard status was inactive immediately before this retry. Publication has not started.


## Actual /app build accepted — 2026-12-08T16:36:01Z

The unchanged official adapter completed successfully at exact M after bounded bytecode housekeeping. Its deterministic source/release identity, frontend artifact digest, backend package digest and frontend package digest exactly match reviewed B and both accepted Node-host rehearsals. Tracked status remained clean. No lease or publish action had been taken at this checkpoint.

```json
{
  "observed_from": "Actual /app governed adapter output and result receipt",
  "execution": {
    "deployment_git_sha": "fbfc103ef6a8941af4ef0ffa6b2dad545941a24f",
    "build_exit_code": 0,
    "finished_at": "2026-12-08T16:36:01.641872+00:00",
    "yarn_elapsed_seconds": 96.65,
    "tracked_status_clean": true
  },
  "built": true,
  "protocol_version": 5,
  "source_git_sha": "5c967cdda826c4a95d7f25d86a99d2a8b847e230",
  "release_id": "rg5-f311c90db934787e39d3f60ded7f69885ba3e04ab82892ecf138d38da8745863",
  "frontend_artifact_tree_sha256": "270428672cf5195b4ef246f5cb23cae29a28580de2b9bef3cc514793eecf4523",
  "package_boundary": {
    "backend": {
      "file_count": 1549,
      "git_directory_present": false,
      "health_verified": true,
      "identity": {
        "bytes": 557395,
        "path": "release_identity.json",
        "sha256": "ecc69623f870b45fd0087df4aa82e5c03bd72677c2cae0720009676efeeafd24"
      },
      "isolated_verified": true,
      "package_tree_sha256": "9c02dddd835be58300f643b9d0453048ef3a9fbc3a5b185b86d2fc84222c8ca4",
      "runtime_root": "backend",
      "sibling_frontend_present": false
    },
    "frontend": {
      "artifact_tree_sha256": "270428672cf5195b4ef246f5cb23cae29a28580de2b9bef3cc514793eecf4523",
      "build_meta": {
        "bytes": 596529,
        "path": "build/build-meta.json",
        "sha256": "e4b3637e3318d6215484f9651602a1a011ccd4f5d1a841059df1fa98f8191ae1"
      },
      "content_type_contract": "application/json",
      "file_count": 1849,
      "isolated_runtime_artifact_verified": true,
      "package_tree_sha256": "ad82665bad5be1adbf366d9d57f4acc6b71575a62ccc408add13b8877ba088cc",
      "runtime_root": "frontend",
      "static_root": "frontend/build"
    }
  }
}
```

Next safe action: official `prepare --actor mezan-whatsapp-commercial-2334-20261208`, official `prepublish`, one authorized Emergent republish, explicit newer successful deployment, then official production `verify` and inactive guard status.


## Authorized publication started — 2026-12-08 19:38 Asia/Riyadh

- Official `prepare` succeeded after accepted actual build. Lease actor and exact identity:

```json
{
  "actor": "mezan-whatsapp-commercial-2334-20261208",
  "prepared_at": "2026-12-08T16:38:14.487645+00:00",
  "source_git_sha": "5c967cdda826c4a95d7f25d86a99d2a8b847e230",
  "deployment_git_sha": "fbfc103ef6a8941af4ef0ffa6b2dad545941a24f",
  "release_id": "rg5-f311c90db934787e39d3f60ded7f69885ba3e04ab82892ecf138d38da8745863",
  "protocol_version": 5
}
```

- Official `prepublish` returned `ready_to_publish: true` for the same A, M, deterministic release ID and protocol 5.
- Executed one Emergent `Publish changes` action, following the Republish confirmation dialog (displayed `Free republishes`). UI showed `Publishing…`, `Deployment Started Dec 8, 07:38 PM`, and `Packaging your latest changes…`.
- No resource/billing/feature setting was changed. No repeat publish was triggered.
- Live acceptance is still pending. The active lease belongs to this task; do not remove or supersede it. Next: observe explicit new deployment success, then run official `python -B scripts/production_release_guard.py verify --url https://mezansalla.com` and confirm inactive status.


## Cloud build completed; platform rollout pending

Emergent advanced from `Building your website…` to `Publishing your website to cloud…` for the same single publication started at 19:38 Asia/Riyadh. Expanded details explicitly showed `Website built`, `Database ready`, and `Keys & settings applied`. No second publication, setting edit or resource purchase was performed. Explicit deployment success and official live verification remain pending; the task-owned lease is retained for verification.


## New platform deployment observed — 2026-12-08 19:53 Asia/Riyadh

- The single publication advanced to a new `Deployment finished Dec 8, 07:53 PM` event.
- Emergent's newest entry under `Published versions` changed from the previous `2c20d95` to `94e8df1` (`Few seconds ago`, then `1 min ago`). The UI caps its display at `100th publish`; acceptance uses the new timestamp/version, not that ordinal.
- The current UI names the completion event `Deployment finished`; this record does not substitute a fabricated `Deployment Succeeded` literal.
- Runtime logs for the new release show Backend startup completing and `/health` returning 200 after readiness initialization. Transient pre-readiness 503/upstream messages preceded ready state.
- Official `verify --url https://mezansalla.com` is now running against this task's exact prepared A/M/release ID. It will close the matching lease only if all three probes and complete frontend/backend/control checks pass. No live acceptance claim is made yet.
