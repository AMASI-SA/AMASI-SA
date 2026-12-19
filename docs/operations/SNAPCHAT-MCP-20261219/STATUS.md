# Snapchat MCP management — 2026-12-19

Task branch: `codex/snapchat-mcp-release-2524`, repository AMASI-SA/AMASI-SA.
Reviewed Production base J: `95236d502080171e8c8892ff25b68bacbd57600a`
(#2524, including source #2522 and inventory #2519/#2520).
Production changed by this task: **no**. No paid advertising or financial writes.

## Completed source

The existing native Snapchat paths now expose20 separately scoped MCP tools:
accounts/profiles/pixels, exact current product lookup, official targeting,
private ChatGPT MP4 upload and processing, complete draft/preview/publication,
readback/recovery, governed pause/resume/settings and saved performance reports.
Daily/lifetime budgets, a real Snapchat campaign lifetime cap, account currency
and timezone, dates, targeting, purchase optimization, bids and placements reuse
the existing native executor and accounting boundaries.

SKU100/Salla1632717766 service/unlimited products are supported and exact
matches rank before fuzzy100-* results. Parent unlimited inventory uses current
parent evidence when no variant is selected; tracked/variant safety stays strict.
Public Profile failures now retain scope/HTTP/account-link evidence and expose
an explicit existing signed-state reauthorization flow. Snap app allowlisting
and actual owner roles are not inferred from an isolated403 or local tests.
See `docs/integrations/mezan-mcp-snapchat.md` for the operator/tool contract.

## Verified evidence

- Fresh combined run on the current #2524 baseline: **481 passed,29 skipped**,
  exit0,29.80s across the17 workflow backend suites. Skips require optional
  external setup; the six warnings are inherited deprecations. No paid writes.
- Final integrated backend:408 passed, exit0,28.39s; six inherited deprecation
  warnings. Frontend:137 passed in7 suites, exit0. Existing MCP/Google/product
  boundary:148 passed,29 optional external-setup skips, exit0.
- The complete native MCP SKU100/service/unlimited/maleSaudi/total50 scenario
  passes forUSD andSAR using a synthetic provider; dedicated real-Mongo variants
  passed publication CI at a72f2e99da. No live paid acceptance ad was created.
- Native publication, settings, media, authorization, retry and approval checks,
  and both clean-clone Host20.20.2/24.19.0 rehearsals passed at a72f2e99da in
  release workflow50408662492. This identity is now superseded by newer source.
- Current Snapchat application source compares identical to2be4d3e000. The
  current branch carries only source commits777712e6eb andf4cb79d88a onto J;
  previous intent commits were not carried or rewritten.

Live read-only product evidence: SKU100,1632717766, active/sale, service,
unlimited_quantity=true, quantity=null,82.41SAR, image and customer URL.
Both USD America/Los_Angeles and SAR Asia/Riyadh accounts are visible.
Connected ChatGPT grants were inspected read-only: existing Google/product/
finance scopes are present; Snapchat scopes are absent. New owner OAuth consent
and an explicit Snapchat actor binding remain required after source deployment.

## Release and continuation

Superseded checkpoints: closed PR#2521 (source3a6234e61/intent a528b08674)
and PR#2523 (source2be4d3e000/intent a72f2e99da). Concurrent source/intent
releases #2520 and #2522/#2524 require the current fresh pair. Never publish
an old identity above the newer Production source.

Shared `/app` was observed clean and later updated by its lease owner to5f608.
The active lease `stock-review-2519` and its Publishing job belong to another
conversation and were not changed/cleared. The old isolated3a6234e61 rehearsal
finished successfully but cannot qualify the new source SHA. The ignored
Preview environment has two appended feature-discovery keys with existing-key
preservation; no owner binding, OAuth scope, provider role or Live secret value
was changed. Preview database has no selected Snapchat accounts and is not
accepted as Production permission evidence.

Next safe action: create the current Draft PR, pass exact-source CI and build a
fresh candidate intent, commit only the intent as B without squash/rebase,
pass exact-B checks and both rehearsals. Wait for active:false before shared
workspace changes or local rehearsal. Then fresh fetch, clean Production branch,
merge, adapter rehearsal, prepare/prepublish, one authorized publication,
newer explicit Deployment Succeeded, official verify3 and statusfalse.
Recheck the remote baseline before freezing/merging. Never clear another lease,
reset shared files, connect Preview to Production or run a paid test ad.

Issue#1006 rejects new comments after GitHub's2500-comment limit. This tracked
record and the current PR body are the recoverable continuation records. The
new source/intent SHAs and runtime identity must be recorded in that PR body;
this source record cannot contain its own commit SHA.
