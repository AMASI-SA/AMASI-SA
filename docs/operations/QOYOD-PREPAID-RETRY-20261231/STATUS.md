# Prepaid retry — source work in progress

Base: production7c0c0e46357ba5c0394bc149258341460cd7f689, fetched before checkout.
Branch: codex/qoyod-prepaid-retry-20261231. Root owns source writes.

The previous math fix2678 is published and its original verify passed three
complete probes. Original44121B JSON is preserved outside Emergent, SHA256
8d4cca56846c04d4ed2caa45bcd7534eb64154f54386390c8baa6a176c75af73.
Original status is inactive; this work creates no release lease or live write.
Ten new invoice/payment pairs remain the confirmed manual task total.

## Change contract

- Surface known prewrite amount refusals as explicit per-order actions in the
  existing prepaid mode; ordinary bulk selection keeps its current boundary.
- Use the existing send_prepaid operation and existing refused-job CAS. Held
  unknown outcomes and reference-review jobs keep their current restrictions.
- Require a fresh read-only Salla payment result with exact paid==total,
  remaining==0, known currency and nonCOD before invoking the sender.
- Bind those facts to the reviewed current accounting snapshot and SAR target
  using the existing verification and sender fences. A changed fact refuses.
- Confirm invoice/payment receipts before reporting prepaid completion. If a
  matching old math hold is resolved, preserve any changed or unknown hold.
- Add rejection and concurrency/idempotency regression coverage, and preserve
  current rounding, duplicate and source-clock guards.

## Evidence and next step

Native UI and source establish the gap: prepaid-mode filtering hides retryable
rows, while generic retry-failed does not carry prepaid_only. Current send_prepaid
can rearm a definite refused job with a fresh request; no endpoint is missing.
Added a regression through the real job runner at the sender boundary for partial
payment. Against unchanged source it FAILED as expected: job status succeeded
instead of refused (1 failed,4.03s). This establishes the missing orchestration
precondition; it is not a claim of an observed production partial-payment write.

Root owns Backend and this status file. A bounded collaborator owns only the four
Qoyod order-table/client Frontend files and their tests. Existing dependencies
are linked read-only for local Jest; no package/lockfile or production source
materialization has changed. Node24.19.0 and the private task Python environment
provide the focused checks. Source is WIP and not a deployable A/B candidate.

Next: run the focused regression, implement the smallest prepaid orchestration
and separate amount-retry UI, then run affected suites and independent review.
Any later publication requires its own exact reviewed A/B artifact and approval;
the owner's completed2678 authorization is not treated as a new-source approval.
