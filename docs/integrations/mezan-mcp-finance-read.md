# Financial MCP read boundary — work in progress

The two opt-in tools expose **stored evidence**, not a newly calculated balance.
They use `operational_balance_store.logical_state` with the original native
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
- No financial write scope, provider calls, database writes, refresh, reducer,
  synchronization, lease, freeze or operational pause is available.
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
Identifiers use stable tenant-scoped aliases, preserving joins without exposing
raw party identifiers. Unsupported fields and redactions are counted. This
projection is not yet certified to cover every financial field.

`mezan_finance_manifest` lists stored sections and their counts, freshness,
revision and release. `mezan_finance_records` exports a revision-pinned section
page. Follow `next_offset`; restart the export if any call reports a changed
revision. Stored openings, movements (including allocations), obligations,
facts, provider/courier reports, fees, salary/ad days and both audit histories
are supported. Presence is not proof that every requested party is covered.

**Outstanding:** current ready-made balances, full inventory quantity/cost
coverage, production performance acceptance, deployment/configuration and live
OAuth acceptance. A future separately authorized derived read model can be
updated by Mezan while MCP remains read-only. It must carry source revision,
as-of time and explicit stale/pending state. It must never freeze the ledger or
repost financial movements. No such writer has been added in this change.
