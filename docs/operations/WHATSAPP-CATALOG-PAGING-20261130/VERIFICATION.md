# Verification — candidate producer, no production activation

## Executed on 2026-11-30

### Linux focused tests

```bash
python -B scripts/verify_whatsapp_catalog.py
```

**Exit 0; 86 tests passed; no skips.** The root reran the final 86-test candidate after the continuation-category and unavailable-stock corrections (0.546 seconds); an independent reviewer also passed all 86 (0.543 seconds). The wrapper imports the real focused modules while skipping unrelated application router registration, and denies network connections. Tests mock provider responses and snapshot storage; they do not certify the full application mount or live source.

Coverage comprises 3 existing service-auth tests, 11 existing route/projection tests, 29 source-readiness tests, 26 pager tests and 17 new signed-route/scope tests. It includes global order across multiple source pages, 5+5+2 without duplicate IDs, complete/contradictory pagination, original timestamps and timezones, actual-shape missing-date rejection before the snapshot store, active category revalidation on continuation, membership drift, fresh prices, scoped public detail, hidden-category pagination, HMAC/nonce/rate gates, cursor owner/scope/key/tamper/expiry, bounded metadata storage, source errors versus exhaustion and v1 compatibility.

The original audit-only checkpoint `b004caf6d67c5d3cca4b79ddbc3978f20b533a0d` had 29 local passes and its [offline CI job](https://github.com/AMASI-SA/AMASI-SA/actions/runs/46456633631/job/141981332810) passed. That older CI result does not certify the new producer code.

### Real Mongo acceptance gate

```bash
python -B scripts/verify_whatsapp_catalog_mongo.py
```

Five tests were authored and syntax-checked locally; **not run locally**, because no Mongo daemon or container runtime is available in this workspace. They subsequently **passed on real isolated Mongo in CI** as recorded below. The dedicated CI job provisions an isolated Mongo 8.0.12 service. The runner only permits `127.0.0.1:27017`, uses a fresh UUID-prefixed synthetic database per test, validates ownership before cleanup, and fails rather than skips when Mongo is absent. It exercises conditional-upsert contention, the three-slot/nine-request bound, lazy TTL index, expired-slot reuse without cursor aliasing, tenant isolation, and the actual pager/projector's 5+5+2 traversal with changed-price reread. An unrelated synthetic sentinel must remain unchanged.

The TTL test verifies index configuration and application expiry/reuse gates, not the timing of Mongo's asynchronous TTL deletion cycle. Remote execution passed on the exact source checkpoint below.

### Actual source evidence audit

```bash
python -B scripts/verify_whatsapp_catalog_source.py <local-sanitized-category-capture.json>
```

**Exit 2, expected:** the authenticated read-only source capture is structurally complete, but not ordering-ready:

- `source_complete=true`
- `category_scope_valid=true`
- `products_checked=40`
- `missing_creation_dates=40`
- `missing_sold_quantities=0`
- `diagnostics=["missing_creation_date"]`
- no ranked IDs or batches emitted

The capture supplied only IDs, category IDs, creation fields if present, sales counts and the pagination envelope; no costs, descriptions, customer data or credentials were written into the report. See `SOURCE_READINESS_REPORT.json` and `SOURCE_EVIDENCE.json`. This report evaluates captured data; it is not an authentication or freshness certificate.

### Review and scope

- Root reviewed audit, route/scope, snapshot and Mongo-test implementation. Independent code review reported no remaining blocking findings after category continuation revalidation was added. The review explicitly distinguishes snapshot-store access from existing OAuth database reads performed by the source adapter.
- A separate read-only consumer review exercised existing phrase-normalization functions and documented the results in BOT_HANDOFF.md.
- Handoff JSON files parse successfully.
- `git diff --check` passed before staging; will be repeated for the final staged patch.
- A narrow Linux GitHub Actions workflow now checks focused modules and handoff JSON, plus a separate disposable Mongo job. Exact source CI results are tracked in the PR, not inferred from a previous commit.

## Not executed / not claimed

New actions are wired in candidate source only. No deployed feature flag, provider credentials, bot runtime, host, production database, order, receipt/OCR, budget or operational ledger was modified. No release lease or production publication was started. No live source request was made through the new actions. No new model acceptance, native-image batch acceptance, customer sending or paired paged producer/consumer acceptance ran. The 35 dialogue cases remain proposed, with zero executed.

The source-date and consumer-contract blockers in STATUS.json remain open. A passing offline test suite is not release approval.

## Exact-source remote result

Source `130bc0bd043c425bdefb3248cf62f250b7b308ea`, tree `4e677929209c23358a23d8dbe996e8200e719911`: [workflow run 46460796373](https://github.com/AMASI-SA/AMASI-SA/actions/runs/46460796373) completed successfully. Root read back the workflow head SHA, both job steps, and decoded logs.

- [Focused Linux job](https://github.com/AMASI-SA/AMASI-SA/actions/runs/46460796373/job/141996146674): **86 tests**, 0.458 seconds, `OK`; Python 3.11, network denied.
- [Real isolated Mongo job](https://github.com/AMASI-SA/AMASI-SA/actions/runs/46460796373/job/141996147234): **5 tests**, 0.412 seconds, `OK` and `WHATSAPP_CATALOG_REAL_MONGO_ACCEPTANCE_PASS`; only the disposable localhost service was allowed.

See `CI_EVIDENCE.json` for exact IDs, scope and limits. This certifies the candidate producer's tested contracts, not production activation or language/image delivery acceptance. The subsequent evidence-only checkpoint leaves all tested runtime, test and workflow bytes unchanged.
