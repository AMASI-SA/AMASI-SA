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
