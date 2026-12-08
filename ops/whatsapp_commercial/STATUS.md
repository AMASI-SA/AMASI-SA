# WhatsApp commercial readiness — preparation checkpoint

Date: 2026-12-08 (Asia/Riyadh).
Task: prepare the Mezan connection handoff while the other conversation publishes
the unified WhatsApp repair. This task does not own that deployment.

- Repository: `AMASI-SA/AMASI-SA`.
- Task branch: `ops/whatsapp-commercial-readiness-20261208`.
- Accepted production base: `fbfc103ef6a8941af4ef0ffa6b2dad545941a24f`.
- PR: https://github.com/AMASI-SA/AMASI-SA/pull/2335 (Draft, not merged).
- Recoverable initial checkpoint: `4dc35e2a1c2aa532d4afb86f94192479f36be5f7`.
- State: source preparation and independent review complete; corrected isolated
  Mongo CI pending. This is not an application release or merge/deployment approval.
- Production changes by this preparation: **no**. No live keys generated,
  exported or replaced; no config changes, cache writes, host restarts, customer
  messages, release leases or publication actions performed.

## Completed material work

- Offline scoped credential plan plus explicit new private bundle creation,
  with literal JSON Mezan mapping and exact raw-byte bot key encoding.
- Offline configuration validation and opt-in bounded signed product read;
  separate configuration, authentication, contract, product coverage and data
  readiness results. No response `as_of` claim about underlying source freshness.
- Bounded cache preview/optional priming from explicitly selected completed
  executive/product reports, projected readback and partial-write reporting.
- Six source hashes verified against the accepted production commit before any
  import; only the verified captured bytes execute in an isolated namespace.
- Operator README with exact scope, activation sequence and deployment acceptance.

## Validation at this checkpoint

All commands ran locally against synthetic data, with no production requests.

- `python3 -B -m unittest discover -s ops/whatsapp_commercial -p 'test_*.py' -v`
  — exit 0, 70 tests discovered: 68 passed and 2 deliberately skipped because
  no isolated Mongo opt-in is available locally.
- Breakdown: 30 connection, 16 private-credential and 22 cache unit/boundary
  tests passed. The remaining two tests require the isolated Mongo CI service.
- Independent review reproduced the passing local suite, confirmed all six
  source pins against `git show fbfc103...`, and found no remaining blocker
  for the source checkpoint. Its acceptance remains conditional on the real
  Mongo projection tests, and is not live host/production acceptance.
- The Mongo fixtures use the current Riyadh date at synthetic noon, so expiry
  remains in the future without midnight or fixed-date fixture failures.
- Initial real Mongo run `48128992121` on
  `6e0503665d0b96f24e2a00e5f4ed399ab82f1575` executed all 70 tests and failed one
  on the first index read. Exact Motor 3.7.1/PyMongo 4.18.3 inspection reproduced
  the unsupported `maxTimeMS` keyword in `list_indexes`; the call now uses the
  supported signature while keeping asyncio/socket/overall bounds. PyMongo's
  BSON `SON` index rows are accepted as mappings without loosening TTL checks.
  The fake signature and existing TTL test now catch both incompatibilities.
  The superseded-generation Mongo test also requires its specific source blocker,
  so it cannot pass because of an unrelated database-read error.

## Remaining and next safe action

Run bounded Mongo integration CI on the frozen candidate, then record its exact
remote source commit and run result. The bundle manifest freezes the tools,
tests, workflow and handoff README separately from this mutable status. The deployment owner consumes
the reviewed kit outside `/app`, retains existing keys, installs a new product
pair only if absent, primes only eligible completed observations if needed, and
verifies actual bot use under the accepted compatible runtime profile.

Canonical Issue #1006 was already at its comment capacity in the prior release
work. This task-specific record and the preparation Draft PR are the durable
handoff; do not claim a new issue comment was posted.

References:

- [Existing live connection evidence](https://github.com/AMASI-SA/AMASI-SA/tree/ops/whatsapp-mezan-connection-20261208/docs/operations/WHATSAPP-MEZAN-CONNECTION-20261208)
- [Published Mezan release #2334](https://github.com/AMASI-SA/AMASI-SA/pull/2334)
- [Unified WhatsApp candidate #242](https://github.com/AMASI-SA/MEZAN-CUSTOMER-SERVICE/pull/242)
