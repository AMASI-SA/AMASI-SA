# Reconciled monitoring review candidate — 2026-12-14

**Review candidate only. No merge, deployment, production permission change or financial posting is authorized by this file.**

- Current GitHub accounting release target: `hotfix/prod-snap-meta-final` @ `fc857990d91387d0a88869cdad3ef27ce767c8a6`.
- Former approved parent source: `53cad0edcb00a20dcc7254c227045f3dd4171d6c`. The newer release target is 34 commits and 38 changed file paths ahead of this base.
- Existing monitoring parent draft #2396 @ `b1b40b4758ca4c8dec0ab3093752b3c945e60bac`.
- Monitored owner-only continuation draft #2399 @ `b684457397b4b3b94c6f8649f1a0f32f6349ca38`.
- Per-file Git SHA comparison showed **no overlapping paths** between the 38 newer release-target paths and either the 89 parent or 55 monitoring changes. This is only a structural check; it does **not** prove compatibility.
- The new integration review tree copies all 38 newer release-target files **by their original exact Git blob SHA** into the monitored tree, preserving bank receipts, provider original statements, Emkan fees, ERP source fixes, access control, and `release/release-intent-v5.json` without modifying their bytes.
- A new single-parent commit is then based on the newer target SHA, and the resulting diff must contain only approved monitoring source, tests, UI, CI and documentation. If any financial writer, balance or release intent appears in the new diff, reject this candidate.
- The monitoring writer-boundary workflow accepts either the old nested-review base or the newer target base. Its separate release-lineage check must verify that the **current** release-target head remains an ancestor of the exact PR head; if that head advances again, the integration must be refreshed. Never disable this check to force a green status.

## Remaining independent acceptance

The resulting draft PR should be against `hotfix/prod-snap-meta-final`, not against the retired source-candidate branch. Require exact-head focused monitor tests, isolated real Mongo, provider parity, isolated React/Vite+DOM, Qoyod/stock/tracking and writer-boundary CI. Review cross-source changes in provider statements and access permissions, independently verify the current Codex writer state, and perform a real owner session test in an isolated stage **before any release approval**.

All receipt preview flags remain disabled by default. No background polling, ledger mutation, auto receipts, or monitor publication is allowed by this candidate.

## Later accounting baseline reconciliation — 2026-12-14 (new review candidate)

- A newer accounting release commit `1b7e9ac09a6f56b9badf0618cdd4f6e74763c867` descended from prior `962da517dd4da953900d609c8eb248ff45ee412c` by **18 commits**, including merged product-option management PR #2432. Its 9 changed paths are all disjoint from the 167 paths of unified monitoring draft #2431 (`0699a6dca1b3ed19021641494bbd449840a66607`).
- This new candidate is a fresh **single-parent** integration on the newer accounting commit, overlaying the exact 167 existing monitor blobs from #2431 with no financial writer/product-option/release-intent blob changes. This append-only reconciliation record is the single deliberate monitor-documentation blob change. The prior historical baseline bullets remain records of older reviews, **not** current release approval.
- This is not authorization to merge, deploy, activate workers or proof flags, or touch real owner data. Re-run all exact-head acceptance checks and independently confirm current approved accounting lineage again before any later deployment decision. Original customer/provider receipts, owner-authenticated isolated-stage before/after immutable ledger/bank/source fingerprints, revocation/other-owner isolation and separate owner approval remain mandatory.

## Approved accounting advanced again — latest review reconciliation

- Current approved accounting release parent: `e09c9f184d2d574b655170b454c3b7b01a75ff4f`, **3 commits ahead** of prior approved base `1b7e9ac09a6f56b9badf0618cdd4f6e74763c867`, merging Salla product readback fixes PR #2434. The exact five changed paths (Mezan MCP product provider/write source, two tests and the existing release-intent file) are disjoint from the **171 monitored paths** in prior #2433 exact head `e1a856d96cef6f528eb11564cc1ae4970b60d600`.
- This is a fresh single-parent review-only overlay on the newer accounting head. The source monitor blobs are preserved by Git object identity; only this monitor-base reconciliation paragraph is appended. There is **no** direct change to the newer accounting code, Salla product connectors, release intent, writer, receipt posting or balances.
- The prior #2433 GitHub CI result (18/18 green, focused 1304/1304, disposable Mongo including owner/cross-owner checks) applies **only to that previous exact head**, not to this new integration.
- All mandatory gates remain: full exact-head GitHub checks on the new PR, unmodified approved accounting ancestry, owner-authenticated isolated-stage proof with independent source/GL/bank/operational-balance/monitor before-and-after fingerprints, original receipts and pagination manifest, actual access-control checks and separate explicit owner release approval. Coverage remains partial, no certified missing-entry count. No merge, worker activation, financial posting or production stage contact.

## 15 Dec 2026 — current accounting courier receipt display-name fix integration

- Verified the approved release branch `hotfix/prod-snap-meta-final` advanced **5 commits** from `e09c9f184d2d574b655170b454c3b7b01a75ff4f` to `363414c509dcb4d299969df03c745c8eda8f6dce` through the **courier receipt responsibility display-name fix #2440**. The changed production paths are `backend/operational_driver_responsibility.py`, `backend/tests/test_operational_balance_driver_responsibility.py`, `backend/tests/test_operational_balance_driver_responsibility_names.py`, `docs/operations/COURIER-RECEIPT-RESPONSIBILITY-20261215/STATUS.json` and `release/release-intent-v5.json`.
- Against previous unified draft #2441 exact head `4581d41f3790355f69b2c05542eeb5d911b881fa` there are **178 monitor/test/CI/UI/docs changed paths**, and **zero** intersections with the 5 new approved accounting paths. Those 178 prior monitor blobs are preserved byte-for-byte by exact Git object identity, except this append-only reconciliation note. No finance writer, courier responsibility, ledger posting, approved release intent or financial balances are modified.
- This is a review-only, single-parent re-integration to the newly approved accounting commit. All earlier #2441 tests **18/18 PASSED** on its prior head; these results **do not transfer** to the new integration. Exact-head CI, owner-authenticated private isolated-stage evidence, source/GL/bank/monitor pre/post fingerprints, genuine access denial/revocation and explicit owner release approval remain mandatory.
- The 25 categories are **partial source candidates**, not complete merchant financial reconciliation. One native supplier payment proof includes the original Saudi business date -> canonical V2 UTC timestamp check; it does not prove bank statement clearing or overall supplier-payment completeness.
- Strict hard block: no merge, deploy, monitoring worker/flag activation, new source scan on production, accounting writer change, financial posting/retry/replay or production owner-DB contact under this monitoring development task.
