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
