# Post-publication ChatGPT financial/inventory QA

**PREPARATION ONLY / actual calls: 0.** PR2637 owner approval is pending. Execute only after Root separately assigns this QA following both a newer visible Deployment Succeeded and the original guard verify's three successful exact-identity checks. Native2's qualified rehearsal acceptance is not either production proof; native1 remains LOST_UNKNOWN.

Expected response identity on EVERY successful call: `release.source_git_sha=b0d0f8e57cbf71ea7f3e5a8204b8767d7eb2f182`, `release.release_id=rg5-aaa12e7b07837829e465e6ac0b8bbb4cef19bfcccd135a8474141e7cea5a286c`, protocol5, `verified_identity_available=true`, `read_only=true`. Record Root's actual prepared/deployed merge SHA separately: API source A is not deployment B/M. Old d750/RGc30 responses fail this new identity check. Stop on auth/identity/schema mismatch; do not reconnect, inject schema or change flags.

## Fixed small sequence

Default cap: FIVE calls, no automatic pagination or retry. R and G below are typed values copied from NEW responses, not literal strings, old baseline tokens or guessed IDs.

1. `mezan_finance_manifest({})`. Preserve revision, release, consistency, sections/native_read_scope and coverage/gap metadata. Bind `R=manifest.revision` only if it is a nonnegative integer. A storage_manifest/empty paths/selected_content_verified=false is a header, not full verified ledger evidence.
2. `mezan_finance_balances({section:"status"})`. Preserve `source_revision`, `snapshot_revision`, `current_for_revision`, update_state, data_complete, coverage/capacity/error reasons and source_as_of. Require source_revision=R for this small cross-response cohort; mismatch => stop, not zero or corruption. The balances cache need not be current to inspect the independent original-records page below, but its state must remain explicitly reported.
3. ONE financial page, chosen primary branch:
   `mezan_finance_records({section:"movements",expected_revision:R,offset:0,limit:2})`.
   Check response revision=R, section and returned count<=2; retain read scope, projection omissions, continuation metadata and original error if any. An empty or partial page does not establish a zero ledger/balance. Record returned scope, not raw money/customer values, in the public summary.
   If Root chooses the cached-balances branch BEFORE execution, REPLACE step3 with `mezan_finance_balances({section:"summaries",expected_revision:R,offset:0,limit:2})` only when step2 is current_for_revision=true/ready. Do not call both or fall back after a refused records request. Preserve snapshot revision/content digest, completeness and partial/unknown values.
4. `mezan_inventory_snapshot({section:"status"})`. Bind `G=status.snapshot_generation` only if it matches 32 lowercase hex characters. Preserve observed_at/age, snapshot_complete, observation_complete, within_observation_age_limit, update/error state, source_consistency and data_complete. Do NOT require financial_revision=R: inventory's observed generation is a separate contract and financial_revision/source_current may be null. If no valid/fresh ready observation, mark items NOT_RUN and stop this phase.
5. `mezan_inventory_snapshot({section:"items",expected_generation:G,offset:0,limit:2})`. Require the same generation and correct release; preserve at most two projected records privately, continuation and unknown-cost/availability reasons. Null cost/availability is unproven, not zero. Complete snapshot/observation does not imply live stock, authoritative valuation or full physical inventory coverage.

After each call retain original tool result privately on D, exact args, invocation ordinal, elapsed tool time, response revision/generation/identity and hash. Keep row/alias/amount/quantity/customer/private generation data out of Git/public summaries. Public-safe result: success/error, runtime source/RG, read_only, readiness/coverage booleans, controlled reasons and bounded returned-row count. Stop the entire sequence on unexpected failure. Do not treat a failed/absent receipt as success.

## Freshness refusal: existing contract, not a new live negative test

Do not deliberately send old R/G or mutate anything to test rejection. Existing `test_mezan_mcp_finance_read.py::test_missing_and_stale_state_are_not_zero` (181), `test_change_during_hydration_discards_result` (164), `test_final_fence_runs_after_consumer_projection` (252) expect `finance_mcp_revision_changed`. Existing `test_mezan_mcp_inventory_snapshot.py::test_independent_pages_and_no_original_writes` (46, wrong-generation assertion65) expects `finance_mcp_inventory_generation_changed`; unknown-cost test70 preserves null/not-valuation.

On a naturally occurring revision/generation refusal, preserve the first result and STOP with QA incomplete. Any later Root-authorized resampling is bounded to ONE fresh manifest/status cohort before a newly pinned page; never a producer refresh/rebuild or a retry with the old token. No resampling is authorized by this document itself. Never mix pages across tokens. A future explicitly expanded records read must use next_cursor WITHOUT offset (same section/revision/limit); otherwise use next_offset. next_offset=null while next_cursor exists is not terminal; neither a single page nor a continuation token proves full coverage.

## Code/schema bounds and provenance

ALL_TOOLS metadata only was inspected; no connector call was made. All planned arguments exist in both observed tool schemas and frozen B. Observed inventory metadata presently exposes status/items; B also has product_evidence/selector fields. This runbook uses ONLY status/items and does not inject or claim refreshed ChatGPT discovery of the additional schema.

Frozen-B runtime files were matched to the original intent's canonical LF bytes without Git/import/execution:
- `backend/mezan_mcp/finance_read.py`: SHA256 `7e96d8b5ce1afcedf95ef5aa325725d75498be15374ac13838a587b6a9eb69a4`; descriptors109-142, response154-178, before/after revision fences424-476. Limit1..50/default25; offset0..100000; cursor1..1024 chars. Native archive reader budget256 pages/32MiB/15s, not a promised tool latency.
- `backend/mezan_mcp/inventory_read.py`: SHA256 `b95d89a06e979282ef44f79af5c4e7bcce4e6010c0b528e6e20b8d7c035ef99a`; descriptor50-67; token fence376-380, fresh-items410-432 and final pointer fence443-445. Page limit1..50/default25; offset<=20000; page<=512KiB; reader at most two pages; observation age limit600s, separate producer cadence300s. This run starts offset0/limit2.
- `backend/operational_finance_read_model.py`: SHA256 `a9f8983d4671508beaed18283969f3d2d60ce5071966740bbcb47db387921713`; read_ready693-824 is find_one-only, not build/enqueue/renew. Missing expected_revision for a non-status page refuses; not-current snapshot refuses; response cap1MiB and15s read budget.

Existing test LF hashes: finance reader `3e1f9d2fb20907f5792b6f47db51b0cf04ecbb50b3f349aa914c7c6ba74d0536`, inventory snapshot `664c50cd44b14de86a4ffb9110b10cf2577097d27fe483b91cebf5e4fe811e95`. Tests were READ, not collected/run by this preparation. Physical CRLF runtime copies matched the canonical intent LF hashes; no files were changed.

## What this first access can and cannot establish

Useful evidence is the correct new release reaching the existing read tools and one bounded revision/generation-pinned financial and stock projection, with original coverage/refusal reasons. Reader_busy/read_timeout/capacity/not-ready/unknown remain explicit; do not increase limits, force background work or replace unknown with zero.

Full financial/inventory coverage requires a separately scoped pagination/selected-root witness plan. Campaign actual profit requires qualified order/campaign attribution plus historical actual costs/fees/tax/refunds; a movements or summaries page does not prove these. Inventory valuation/availability requires original physical stock/receipt/reservation/cost witnesses, not a completed disposable snapshot alone. No provider refresh, model/financial/ad write, worker activation, memory write or source/config/build/lease/Code action is part of QA.

Prior baseline report7835 and its6193/3674/5490ms tool timings describe old runtime observations only. New elapsed times must be retained if QA is later authorized; a single page is neither a benchmark nor coverage/performance acceptance.
