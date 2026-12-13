# WhatsApp commercial readiness — final preparation handoff

Date: 2026-12-08 (Asia/Riyadh).
Status: **PREPARATION COMPLETE — isolated verification passed. Live activation belongs to the unified WhatsApp deployment owner.**

## Recoverable source

- Repository: `AMASI-SA/AMASI-SA`.
- Task branch: `ops/whatsapp-commercial-readiness-20261208`.
- Draft PR: https://github.com/AMASI-SA/AMASI-SA/pull/2335 (not merged or deployed).
- Verified tool source: `0faabe65bfdc775bb4f861908a27131e3fe0a07b`.
- Verified source tree: `45d66698d85be4c89a409deae215dae3b7ade32c`.
- Accepted Mezan production base: `fbfc103ef6a8941af4ef0ffa6b2dad545941a24f`.
- Bundle digest: `6d600156098fb4f8b054020690c81ea285804ac26138be5d7278a836b92f1302`.
- This status and the CI receipt may be added after the verified source. The
  manifest freezes all tools, tests, workflow and README; documentation-only
  receipt commits do not change those bytes.
- Initial WIP checkpoint: `4dc35e2a1c2aa532d4afb86f94192479f36be5f7`.

## Completed

1. Offline credential plan and explicit private bundle preparation. Existing
   pairs are preserved; output uses literal JSON settings and raw bot key bytes,
   private permissions and exclusive creation outside Git.
2. Offline configuration check and opt-in single signed product endpoint read,
   distinguishing authentication, response contract, product coverage and useful
   observations. Response time is not presented as underlying source freshness.
3. Bounded cache preview and explicit priming from one existing executive report
   and at most three completed independent product windows. Only the two derived
   caches can be written; partial completion and projected readback are explicit.
4. Six exact accepted-source hashes checked before importing/executing any
   publisher code; no server/mount import, report creation or inventory rebuild.
5. Operator README documenting source/runtime compatibility, secrets mapping,
   configuration loading, native inventory hooks and final bot-host acceptance.

## Verification

**70/70 tests passed, zero failures and zero skips**, including both real Mongo
integration tests, at 2026-12-08 21:26:16 Asia/Riyadh.

- Run: https://github.com/AMASI-SA/AMASI-SA/actions/runs/48130079794
- Job: https://github.com/AMASI-SA/AMASI-SA/actions/runs/48130079794/job/147703572513
- GitHub checked merge ref `3dbcfdd1b649c100dcfc87fb09fa274252ef0af6`, merging the
  verified source above into the accepted production base.
- Versions: Python 3.11, Mongo 8.0.26, Motor 3.7.1, PyMongo 4.18.3,
  python-dotenv 1.2.2.
- Breakdown: 30 connection tests, 16 credential tests, 22 cache unit/boundary
  tests and 2 actual isolated Mongo integration tests.
- Real Mongo confirmed bounded projection/field selection, zero preview write
  commands, four exact source publications with readback, and specific rejection
  of superseded generations. Test databases were synthetic and isolated.
- Local runs passed 68 tests and intentionally skipped the two unavailable Mongo
  integrations. The CI run above closes that local coverage gap.
- Independent review confirmed the source pins, secret boundaries, contract
  checks and preserved database time/scope/TTL limits.
- The initial run `48128992121` on `6e0503665d0b96f24e2a00e5f4ed399ab82f1575`
  found one index-read failure. The corrected exact-library signature and BSON
  SON mapping handling passed the final run. Its historical failure is retained
  in `validation-ci.json`; it is not represented as a passing run.

Command:

```bash
python3 -B -m unittest discover -s ops/whatsapp_commercial -p 'test_*.py' -v
```

See `validation-local.json`, `validation-ci.json`, and `bundle-manifest.json`.
These are operator-kit checks, not acceptance of a new Mezan application release.

## Deployment owner's next action

Use all bundle files from the verified commit outside `/app`. Reconcile the
actual accepted bot source and loaded runtime first. The reviewed WhatsApp
candidate `23f377083f6369b8efebe2a8fe46672bea12c142` has now merged in #242 as
`b29cf4c5b7558c7bf8685c067d5b270a30c196c8`; that is repository evidence, not proof
of OVH publication.

Retain existing commercial/economics keys. Prepare/install a distinct product
pair only if absent, activate the matching Mezan scope at startup and the bot's
accepted `v2_product_commercial_enabled` configuration. The reviewed
`evidence_composition` mode rejects these optional readers; follow the compatible
accepted commercial pilot path. Any configuration publication remains under the
current deployment owner and Mezan Release Guard.

Preview the current cache; prime only exact eligible completed reports if needed.
Allow the normal native inventory producer to publish stock; unknown/stale stock
must remain unknown. Prove a signed read from the actual bot host and controlled
bot use separately. The kit's HTTP test does not prove the bot invoked the tool.

Employee final-order approval, actual order attribution, retained sale after
returns and realized profit remain separate unfinished application work.

## Production and continuity

Production changed by this preparation: **no**. No live key was generated,
exported or replaced; no production config/cache write, restart, release lease,
publication, customer message, order, payment or accounting mutation occurred.
Only isolated test databases and the dedicated GitHub preparation/evidence
branches changed. No second deployment was started.

Issue #1006 was already at comment capacity. This task record and Draft PR
preserve the handoff; no new issue comment is claimed. The previous connection
evidence status is updated to the latest user instruction: the other conversation
owns unified publication, and this task is not waiting for user-side SSH output.

- [Operator instructions](README.md)
- [Earlier live connection evidence](https://github.com/AMASI-SA/AMASI-SA/tree/ops/whatsapp-mezan-connection-20261208/docs/operations/WHATSAPP-MEZAN-CONNECTION-20261208)
- [Published Mezan release #2334](https://github.com/AMASI-SA/AMASI-SA/pull/2334)
- [Unified WhatsApp #242](https://github.com/AMASI-SA/MEZAN-CUSTOMER-SERVICE/pull/242)
