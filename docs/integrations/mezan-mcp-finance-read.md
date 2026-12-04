# Financial MCP read boundary — work in progress

Three opt-in tools expose stored evidence and ready balances without computing
or writing anything during an MCP call. Evidence readers and the internal copy
builder use `operational_balance_store.logical_state` with the original native
archive verification. Both `operational_balance_states_v1` and its referenced
`operational_balance_audit_pages_v1` are owner-scoped. Missing state is an error.
Unreferenced archive pages are never enumerated. Revision and owner authorization
are checked again after projection and serialization; changed revisions discard
the result. Pages require an explicit `expected_revision` from the manifest.

## Authorization and isolation

- Separate `mezan:finance:read` OAuth scope plus the existing base read scope.
- `MEZAN_MCP_FINANCE_READ_ENABLED=true` is required; default is off.
- `MEZAN_MCP_FINANCE_OWNER_BINDING` is an exact reviewed JSON mapping with
  `schema_version: 1`, issuer, subject, tenant_id, actor_id and `enabled: true`.
  Actor must equal tenant and remain an active owner. No email inference.
- A stored actor binding overrides configuration: it must explicitly grant
  `finance_read_enabled: true`; a disabled or incompatible record denies access.
- MCP has no financial/cache write scope, provider calls, database writes,
  refresh, reducer, synchronization, lease, freeze or operational pause.
- One active hydration per backend process, fail-fast admission, 15-second read
  deadline, Mongo CSOT/maxTimeMS, cancellation joined before admission release,
  up to 256 archive page reads and 32 MiB of serialized archive data. Native
  packed-field expansion retains its own validated size limits. Oversize state
  fails explicitly rather than returning a partial financial history.
- Output: at most 50 records and 1 MiB per response. No silent array truncation.
- Actual boot-captured governed release identity must be verified, otherwise
  financial reads fail closed. A checkout SHA is not a deployed release proof.

## Privacy and completeness

An explicit projection retains financial decimal strings, dates, bounded
financial classifications and supported nested records. Personal names, contact
details, IBANs, account numbers, free text, URLs and credentials are omitted.
Party identifiers and free-form references use stable tenant-scoped aliases.
Native financial movement digest/UUID identifiers are also returned unchanged.
`erpnext_source_key` is stable across pages, revisions and restarts; ERPNext must
deduplicate by it, and can compare `source_record_sha256` to detect changed
financial content. No ERPNext posting is performed. Unsupported fields and redactions are counted. This
projection is not yet certified to cover every financial field.

`mezan_finance_manifest` lists stored sections and their counts, freshness,
revision and release. `mezan_finance_records` exports a revision-pinned section
page. Follow `next_offset`; restart the export if any call reports a changed
revision. Stored openings, movements (including allocations), obligations,
facts, provider/courier reports, fees, salary/ad days and both audit histories
are supported. Presence is not proof that every requested party is covered.

## Approved ready-balance copy

The owner explicitly approved internal derived copy persistence and automatic
updates after original financial commits. `MEZAN_FINANCE_READ_MODEL_ENABLED=true`
starts one optional task in the existing **background process**, never inside
MCP or the web request process. It observes committed revisions every 15 seconds;
it never hooks, delays, changes or retries the source financial transaction.
Missed notifications and process restarts recover through revision comparison.

Only `operational_finance_read_models_v1` is writable by this module. It retains
the last successful privacy-projected snapshot, source revision/as-of, producer
release, update timestamps, safe failure status and sampled build metrics. It
uses the unchanged native report and report-only input shape after full archive
verification; no original accounting or balance rule is changed. A claim in
this **derived document only** admits one builder across replicas. Token/expiry
checks prevent a late builder from publishing over a new claim.

To protect normal work, the shared copy permits at most one build attempt every
60 seconds. Changes are coalesced into the latest observed revision. Optional
builds defer at the native governor's memory warning threshold, with less than
256 MiB container headroom, or when resource telemetry is unavailable. During
builds, cooperative checkpoints stop the work above 3 seconds of process CPU
or 128 MiB sampled process RSS growth. The native read deadline is 15 seconds.
These are cooperative/sampled guards, **not a hard OS memory quota**. Cancelled
decoder/report work is joined before admission is released. Maximum derived
document size is 8 MiB and 20,000 counterparties; overflow is an explicit error.

`mezan_finance_balances` reads status or up to 50 stored parties/summaries using
Mongo projections. It does not hydrate archives, compute balances, enqueue work
or renew a lease. It rechecks owner and source revision after response assembly.
Balances are returned only if the saved revision and verified producer release
match the current source/runtime. Otherwise it reports pending/building,
deferred, failed or delayed status, and balance-page requests fail explicitly.
`current_for_revision` is distinct from `data_complete` and `source_as_of`:
current saved Mezan evidence is not a claim of live provider completeness.

**Outstanding:** full inventory quantity/cost coverage, full financial-field
coverage certification, production performance acceptance, governed release,
deployment/configuration and live OAuth acceptance. The implementation remains
default-off until the governed deployment and scoped acceptance checks.

## Reproducible validation

`PYTHONPATH=backend python scripts/benchmark_finance_read_model.py` uses only
synthetic local data: 1,000 bank parties and 10,000 committed-shape movements.
Final local measurement: 0.2893 s wall time, 0.2883 s process CPU, 24,911,872 bytes
additional peak RSS, 2,843,792-byte input and 691,511-byte ready snapshot.
The original source remained byte-for-byte unchanged. This is synthetic
capacity evidence, not a production latency or load guarantee.
