# MCP finance capacity and independent inventory — WIP

Base: 49fc8003f016ac447771a293ccf1e552ca2e293b (published #2302; do not republish).
Live authenticated MCP status: source_revision 17481, snapshot_revision null,
update_state failed, last_error_code finance_mcp_capacity_exceeded.
Manifest also failed with the same generic code. The exact failing capacity
predicate is not observable from the current API. No raw production data
or credentials were inspected.

Checkpoint 1: preserve capacity bounds, report a sanitized reason/actual/limit,
and use the existing native report-only decoder for the background balance
copy instead of hydrating historical audit and request archives. The complete
native ledger reader is not changed. Add regression tests for this separation.
No source accounting mutation, refresh, ERP transfer or Google change.

Pending: CI; native archive batch/resume design for manifest/records; independent
native physical-stock and authoritative valuation read model; real production
archive shape and resource measurement; exact A/B release intent; release guard
status on Emergent /app, rehearsal, CI, merge, publication and verification.
This is a draft source checkpoint, not a deployable release or approval of any
balances. Production changed: no.

Checkpoint 2: independent opt-in physical inventory snapshot generation, native read-only Mongo snapshot, fixed field projection, no customer text, authoritative and declared opening costs separate, nulls retained, derived 50-row pages and atomic generation pointer. MCP reads at most two pages with owner and generation checks. The producer shares the optional worker loop, resource admission and lease semantics, but uses separate derived collections and its own cadence. Inventory has no authoritative global source revision; its observed_at and generation do not prove live stock currency. Real source scale, replica-set support and resource use still need proof. Flag MEZAN_MCP_INVENTORY_READ_ENABLED is off by default. No deployment.

Checkpoint 3: incorporated latest protected base 3d688a0a668168ac6f5ecbf5655c1f7a7c2d0e88 (#2303, order-retention only; no overlap). CI on 91dd7965 exposed four incorrectly escaped Mongo system-variable references ($NOW instead of $$NOW) causing missing timestamps and retry-window failure; corrected them. Isolated gateway inventory tests now mock only the native projection entrypoint rather than importing the fulfillment stack; native stock integration must still be tested separately. Frontend release validation was blocked by prior base ancestry and stale intent, not a frontend code change. New exact-head CI required. Production changed by this task: no.

Checkpoint 4: one-shot metadata-only diagnostic script (scripts/diagnose_mcp_finance_capacity.py) and real-Mongo test. It measures original preflight predicates in order, excludes history in report-only root totals, checks the source revision before/after, and does not read archive payloads. It has not been run against Production because no authenticated /app terminal is available. Live MCP recheck: revision 17482, prior #2302 release still running, snapshot absent. At 660ffc5a both gateway jobs passed 211 tests each. Frontend candidate validation rejected mixed branch ancestry (prior intent changed along merged history); final source A must be recreated linearly from latest protected base, not bypass the v5 check.

Checkpoint 5: native immutable BSON batch reader and legacy audit page reader, fixed page/byte/record budgets, record-level projection and stable existing movement keys. The byte/ordinal cursor permits bounded resume from the same immutable root. A synthetic >32 MiB archive test and nested/corruption tests were added. This is a reader building block, not yet a fully staged manifest/export producer; legacy compressed-packet streaming and persisted revision-bound checkpoint integration remain pending. No activation or publication.

Checkpoint 6: legacy compressed financial packet streaming now validates owner, marker set, native uncompressed length/SHA and exact compressed identity using a 256 KiB decompressed window. A verified field index can be persisted for resume; a restarted slice may decompress the prefix again, so production CPU measurements remain necessary. Added synthetic >32 MiB packed-packet and corruption test. Still draft; no original data or production change.

## Resumable evidence integration (draft)
Added an opt-in revision-bound producer and consumer for manifest/records, with exact page IDs, persisted row/byte checkpoint, generation publication fence, cross-page movement identity validation, and bounded cleanup of retired derived generations. The evidence flag is disabled by default. The worker shares its existing serial poll; the source may change faster than a full evidence generation, so production completion/cadence and the actual relevant financial report size must be measured before enabling. Existing source and Google paths are untouched.

Prior archive batch checkpoint 381314068: both isolated Mongo gateway jobs passed 216 tests each. First integrated-generation run ae592172: 217 passed; four assertions falsely matched the legitimate `private_fields_omitted` counter. Corrected assertions to check actual private values. Added strict projection revalidation even if a derived page has a matching checksum, and skip unchanged generation claims. Exact new head requires CI again. Live source revision 17482; source release advanced independently to #2303 (07f4a2e5c1cee0c0c759c39ac69043ac2489da82); finance snapshot remains absent, capacity error persists on production. No deployment performed by this task.

## Verified #2306 and clean continuation
Official owner terminal verified=true, checks=3, source 903231cc3f7630b659594ea68933d9da9dc3ac48, deployment f3d2c22a7d304eb2322be1ccc45c7aac02c85e60, release rg5-b553ea34ed3cec607edf9b59bb581895eab9a65fa426bf881171bc0d7173837c. Live authenticated MCP revision 17484: paged_root_bytes actual 131960070 vs 33554432; required by old report-only reader 50405295 bytes/194 leaves, history excluded 81554775 bytes/312 leaves. Original #2305 is not deployable as-is. Preserve it and its successful tests. New clean linear source from verified base keeps published diagnostic metadata/revision/release fencing, adds copy-specific numeric root counts, and skips two health/recovery roots explicitly discarded by the native report itself. Original native read/report/accounting paths unchanged; if selected required roots still exceed limit, snapshot remains unavailable. This is an intermediate optimization, not a final bounded native report reducer. Archive evidence batching and independent inventory remain opt-in, off by default; no production activation. Next: CI, prove native report parity, implement resumable input reduction for still-required fields, benchmark actual 50+ MB required input shape and native inventory projection, recheck release guard and all V5 gates. Production changed by this checkpoint: no. No ERPNext transfer or original financial writes.

## Bounded multi-page evidence work (WIP)
Exact 76c6dfd8 MCP CI: 226 passed, one revision-fence test failed because its monkeypatch targeted the old native reader rather than the new MCP reader. Corrected injection point; production checks unchanged. Evidence worker now permits up to four immutable pages per claim, under a single CPU/RSS budget and 8s soft wall stop, with revision/identity fences and persisted checkpoint after every nonfinal page; final generation published atomically only after all sections. Movement duplicate markers and bounded cleanup use ordered bulk operations, same exact identity/ordinal guarantees. Added interruption/resume, one-claim budget and changing-revision tests. No financial source writes, Google changes or ERP transfer. This improves evidence path cadence only; native full balance computation over still-required 50.4MB roots remains unsolved pending exact bounded reduction. CI on this new head required.