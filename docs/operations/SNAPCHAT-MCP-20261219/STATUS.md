# Snapchat MCP management — 2026-12-20

Repository: AMASI-SA/AMASI-SA. Current task branch:
`codex/snapchat-mcp-release-2531`.
Reviewed Production base J: `711d8046982a4067ff5c3917c7b342a2bd90b7e3`
(PR #2531, local physical inventory classification).
Source checkpoints: `aeb6105245b8de7cfe122e359e2265259d9ac7a5` and
`d3aaaf380610029d1b07010ba5eab345cbad3398`; the next source checkpoint only
refreshes this continuation record before freezing the v5 candidate.

Production changed by this task: **no**. No paid advertising, media upload,
accounting posting, production financial or budget write has been performed.
The user explicitly authorized merge and software publication ("انشر").

## Implemented behavior

Twenty opt-in, issuer/subject/tenant-bound Snapchat MCP tools reuse the existing
native draft, preview, approval, execution, reconciliation and reporting paths.
They cover accounts, profiles, pixels, exact product lookup, official targeting,
private ChatGPT MP4 transfer/processing, full drafts, approved publication,
pause/resume/settings and results. Native idempotency and provider readback
remain authoritative; Google/product scopes cannot grant Snapchat access.

Product search ranks exact SKU and Salla ID before fuzzy matches, supports
ordinary/service and unlimited products, and returns fresh link/image/price.
Public Profile diagnostics distinguish scope evidence, HTTP authorization,
account sharing and external app/profile permissions. Reauthorization uses the
existing signed-state/browser-bound flow; a generic 403 is not attributed to a
single unproved cause.

Daily or lifetime group budgets, native campaign lifetime caps, account-local
aware schedules, USD/SAR, purchase bidding and provider-valid placements use the
existing financial controls. Taxes/fees remain separate and unknown without an
authoritative estimate. Targeting uses only supported official fields/options;
no invented Saudi shopper or gifting-interest category is substituted.

## Fresh verification

- Current base J, 17 combined Snapchat/MCP/Google boundary suites: **481 passed,
  29 skipped**, exit 0, 51.68 seconds. The skips are existing Google write tests
  requiring the optional official disposable Mongo binary; separate real-Mongo
  Google boundary CI previously passed.
- Unchanged affected frontend: **137 passed in 7 suites**, exit 0. Windows Jest
  used an ignored existing dependency junction, not a governed release build.
- Full native SKU100/service/unlimited/male-Saudi/total50 scenario passes for USD
  and SAR with synthetic provider transport, with real-Mongo variants in the
  dedicated publication workflow. This is not live paid-ad acceptance.
- Snapchat implementation bytes match preserved source
  `5ab8c2145461d2f95893704a8b4d96bcd66d39f8` (excluding this status document).
  `git diff --check` passed. New exact-A/B CI must still pass on current J.

Live read-only evidence previously confirmed product SKU100/Salla1632717766,
"سلسال وردة ولؤلؤة من أماسي", service/active/sale, unlimited quantity,
quantity null, price82.41SAR and current customer URL/image. USD
America/Los_Angeles and SAR Asia/Riyadh accounts were visible. External profile
403 cause and actual post-deployment owner-authorized reads remain unverified.

## Coordinated release window

The user explicitly authorized coordination with both monitoring and stock
chats. Monitoring handed off after its GREEN + official verify3 + statusfalse;
its preserved receipts must remain untouched. Stock subsequently published J
above and confirmed GREEN + verify3 + statusfalse, actor local-physical-2530.
Stock explicitly holds further source merges and publication until Snapchat
returns its final verified release handoff. No foreign lease was cleared.

Current browser VSCode session required reconnection and now shows Starting IDE.
No fresh shared status or /app update is claimed yet. Before any change or local
rehearsal, run official status and require active:false. Preserve every existing
env/untracked file, including monitoring/stock release receipts and unsaved IDE
buffers. Inherit PYTHONDONTWRITEBYTECODE=1 and use python -B for all guard/adapter
subprocesses to avoid packaged bytecode.

Old frozen pairs/PRs #2521 and #2523 are closed; #2525 is superseded by the next
PR above J and must not be merged. Its A5ab8c2145461d2f95893704a8b4d96bcd66d39f8,
B8602a1b4b173dfb9123bcc8ce7e220c16bb6e940 and passed CI are preserved, not
rebased or reused. No old intent is cherry-picked into this new source branch.

## Remaining work and exact next action

Push this source checkpoint, create its draft PR, obtain the official exact-A
candidate, validate provenance/J/identity, copy only release/release-intent-v5.json
and create intent-only B. Require exact-B checks and BOTH Host20.20.2/24.19.0
clean-clone adapter rehearsals. Do not squash or rebase the frozen pair.

Then recheck official shared status and remote J, merge with exact-head guard,
prove merge tree equals B and A..merge changes only intent. Safely fast-forward
/app, run official local adapter, prepare with this chat's actor, immediate
prepublish, one actual UI publish, newer explicit GREEN, official verify3 and
actual statusfalse. Verify public 20-tool discovery without any paid write.

The installed ChatGPT connection currently lacks Snapchat OAuth scopes. Runtime
flags, issuer issuance of the new scopes, an explicit owner binding and owner
consent are independent gates. External Snapchat app allowlisting/profile roles
may require its owner. Do not infer these from deployment or broaden another
connector's grant. See docs/integrations/mezan-mcp-snapchat.md.

Issue #1006 rejects further entries at GitHub's 2500-comment limit. This tracked
status and the current PR description are the durable continuation fallback.
Record frozen A/B/CI/merge/publication proof in that PR, then preserve final
post-release evidence separately without mutating the reviewed A/B pair.
