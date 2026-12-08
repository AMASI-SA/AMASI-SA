# WhatsApp commercial readiness — preparation checkpoint

Date: 2026-12-08 (Asia/Riyadh).
Task: prepare the Mezan connection handoff while the other conversation publishes
the unified WhatsApp repair. This task does not own that deployment.

- Repository: `AMASI-SA/AMASI-SA`.
- Task branch: `ops/whatsapp-commercial-readiness-20261208`.
- Accepted production base: `fbfc103ef6a8941af4ef0ffa6b2dad545941a24f`.
- State: WIP operations bundle, independent review and isolated Mongo validation
  in progress. This is not an application release or merge/deployment approval.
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
- Operator README with exact scope, activation sequence and deployment acceptance.

## Validation at this checkpoint

All commands ran locally against synthetic data, with no production requests.

- `python3 -B -m unittest discover -s ops/whatsapp_commercial -p test_prepare_credentials.py -v`
  — exit 0, 16 tests.
- Connection tests — 30 focused tests passed in the author's run.
- Cache tests — 18 focused tests passed before the additional accepted-source
  identity and isolated Mongo checks. Do not treat the later work as verified yet.
- Independent review is active; final combined results will replace this WIP record.

## Remaining and next safe action

Complete the accepted-source import pin, independent review, combined focused
suite and bounded Mongo integration CI; then freeze the operations manifest and
record the exact remote commit/PR/check results. The deployment owner consumes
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
