# Reviewed B deployment handoff - not publication authorization

Source A3: `19a4dbc21b48df3121d5941cf47aa3e0382065d0`, tree `b72ceec1241982b37a00a344c74e5942ef61bc10`.
Reviewed intent-only B: `dfecc31e357ff4033a08087cb9fde2aae2f78b65`, tree `ac914dbb5aaeffdb1ba4b9fb94dec08c66aac570`.
B parent is exactly A3; its sole changed path is `release/release-intent-v5.json`.
Runtime target: `rg5-3c51a3ab949f9b727b76d8073a090c98d1175f73c760b07a81c468ec162a0b09`.
Intent raw SHA256: `113881304eb971106ffc8f92bb5265360ee9abf31c91e0e321d88306ddd95397`.
Reviewed PR: https://github.com/AMASI-SA/AMASI-SA/pull/2574.

The current source and intent are immutable. Do not squash, rebase, amend, or add progress documentation to that branch. This file belongs to the separate WIP coordination branch; it is not part of the reviewed runtime package. Preserve the original dirty Qoyod checkout and unrelated worktrees.

## Preconditions and publication approval boundary

Read the current production `AGENTS.md` and fresh-fetch production before acting. Last observed production Git SHA was `9263e6b7e0badb1a23b01f172b1c6a97732de2c8`; a later source advance invalidates assumptions and must be reviewed, not overwritten.

A3 passed all77 source checks before B was created:74success+3 original conditional skips. B has its own independent required CI and actual clean-clone rehearsals on both Host Node20 and24. Consult current STATUS and the final B proof rather than substituting A3 results. Original conditional exclusions inside unchanged workflows remain explicitly recorded in the evidence.

AGENTS states: "After a separately authorized publish, success requires a newer explicit `Deployment Succeeded`". Implementation authorization does not supply that separate publication approval. Obtain approval for merging this exact reviewed B to the production branch, deploying it through the governed adapter, and executing the ordinary native financial report/export acceptance after official verification. No paid models, ad changes, or financial source writes are part of this approval request.

A read-only browser inspection found the shared Emergent `salla-analytics` page showing an existing `Publishing your website to cloud...` operation and a `Deployment Started` event, not a new success. No republish, Preview, workspace edit, remote command, or lease action was performed. This does not prove lease ownership or current remote source. Inspect current guard state and coordinate with the existing owner; never clear someone else's lease or start a concurrent deployment.

## Authorized deployment sequence

1. Re-read the latest ledger entry and task STATUS; verify remote B and all required results. If source changes or unexpected failures occur, stop the publication path and produce a new governed source/intent pair.
2. Inspect `/app` with `python scripts/production_release_guard.py status` before any workspace modification or rehearsal; require `active:false`. Older leases must be closed by their own owner using the original guard.
3. Only after separate approval, merge PR2574 using a merge commit matched to exact B; no squash/rebase. Fresh-fetch production M and prove its tree equals B, A3 is an ancestor, and the content difference after A3 changes only the intent. An unrelated production change requires a new reviewed source and intent, not a forced merge.
4. Synchronize the actual `/app` workspace to that clean production M while preserving unrelated/untracked files. Emergent publishes `/app`; it does not implicitly fetch GitHub. Do not use `git reset --hard`.
5. Perform the native v5 governed toolchain/adapter rehearsal against the intent before creating a lease. Preserve sanitized adapter output, real platform argv/cwd evidence, package boundary proofs and generated JSON identity. The CI package simulation is not proof of actual Cloud Build snapshot order.
6. After rehearsal matches, run `python scripts/production_release_guard.py prepare --actor "AMASI-AI-MANAGEMENT-20261226"` from `/app`. Immediately before the single authorized republish action, run `python scripts/production_release_guard.py prepublish`. If either gate fails, do not click republish.
7. Observe an explicit newer `Deployment Succeeded`; a button, publish number, or `Deployment Started` is insufficient. Then run `python scripts/production_release_guard.py verify --url https://mezansalla.com` with its three consecutive internal probes. Require exact A3/RG5, verified identity/critical hashes/frontend build, exact canonical and cache-busted build-meta JSON/MIME, valid timestamps, and lease closure (`active:false`). Do not skip replica consistency or substitute ad-hoc HTTP checks.
8. If an owned deployment fails, any abort must match both the exact prepared deployment SHA and release ID. Never abort another owner's lease.

## Financial read acceptance after verified publication

Follow `POST-DEPLOY-READ-ACCEPTANCE.md` (source-only reviewed map SHA256 `63937a763c5f956051601e1c4195029f1aa3c061e5a67f1df3db1837c8eb7a11`). It lists the eight tools, exact feature flags, owner binding/scopes and read-model prerequisites without credentials or environment values.

First verify the server catalogue at `https://mezansalla.com/api/ai/mcp`, then the actual tools exposed through the connected ChatGPT app. The verifier's `--check-data` is limited; it is not an all-eight-tools or financial-accuracy certification.

The ordinary owner workspace report/position GET can enqueue a persistent demand job and is stateful. Execute it only after verified publication and the accepted report/export authorization. A cached ready report does not generate a new export; use an ordinary successful native job after cache expiry, without cache clearing, forced jobs, or raised limits. Verify the current native finance and order-charge generations explicitly. Compare original cost/profit/inventory observations and requested product variants to actual financial screens; preserve unknown costs, expenses, attribution and FX as unknown.

AI-team worker activation is not required for this first financial benefit. Continuous paid models and campaign authority remain disabled. The global SAR15000 cap is not guaranteed until commitments, reporting-lag bounds and complete platform fences are proven.

## Independent R2 work

An isolated worktree `C:/Users/amasi/.codex/worktrees/mezan-amasi-r2-20261226/AMASI-SA`, branch `codex/amasi-ai-management-r2-20261226`, starts from B for independent next-stage work. Accounting agent is examining native commitment/lag evidence; memory agent is examining restart/claim/retry continuation gaps. Both start read-only and must agree exact file ownership/contracts with the lead before edits. Their work cannot alter this release's A3/B or authorize production writes.
