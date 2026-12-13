# Native Salla paid transaction → saved Mezan accounting effect review (draft)

## Purpose
User wants every order that was eligible to post but never reached Mezan to appear under monitoring, without a new entry gate, alternative writer or auto-retry.

The existing native Salla list-gap reader (#2389) finds original Salla order identities absent from Mezan, **but that alone cannot prove money was received**. The additional pure `operational_monitor_verified_paid_effects.py` classifies a *single authenticated and proven native provider capture* against its distinct **committed saved Mezan accounting effect**. It never reads Salla or Mongo itself, and never posts or mutates.

## Already-existing source contracts reused
- `operational_payment_evidence.normalize_payment`: actual provider vs bank/COD routing, paid/remaining, currencies, refunds/cancellations and split detection.
- `operational_provider_transaction_evidence.native_transaction_evidence`: exact native transaction reference, payment method, order binding, paid/captured status, amount, currency, and payment timestamp. **No** order-date fallback for a gateway capture.
- Existing operational `engine.facts["capture:<ref>"]` and `engine.obligations["provider:<order_id>"]`. A queued signed event or a writer's DONE marker is **not** a posted account balance.
- Historical opening/cutover rules remain unchanged; this is a source-monitor-only proof gate, never inserted into the current posting path.

## Safe status decisions
1. **Matched (no finding, partial monitor coverage)** only if both actual saved capture fact and corresponding provider receivable obligation have consistent owner-supplied original order, provider, SAR amount and identity. This verifies only that one effect, not all order sale/COGS/fees.
2. **Source unavailable/needs review** on missing original native transaction page, paid timestamp, wrong native order binding, conflicting amount, unknown provider, bank/COD, partial capture without existing-writer admission, refunds/cancellations, unknown currency/FX, preopening order, stale finance snapshot or any overlapping confirmed collection, provider order-page balance, split or allocated bank/statement movement.
3. **Not posted / partial posting** only if the independently authenticated owner worker has explicitly attested: original source binding, **complete native transactions for the order**, a valid saved financial snapshot at/after capture, **complete committed effect inventory**, **complete alternative financial path inventory**, and **existing writer eligibility** for this precise event. No flags may come from user input or a raw list response. If one actual component is already committed, only the other is `partial_posting`; no monetary double debit is permitted.
4. Even verified `not_posted` for one event returns `coverage:partial` and `count:null`. A per-order proof does not imply complete enumeration of all Salla orders. This module deliberately does not claim or post fees, VAT, inventory, returns, COD or supplier effects.

## Activation boundary
This module is UNMOUNTED / unscheduled / read-only. It does not receive traffic and does not write shared monitoring category findings until an independent, reviewed owner-bound source collector and **complete saved accounting effect inventory** can certify its input. No use of Salla GET or production Mongo in this PR. Proposed integration remains additive to source-audit #2389 and existing full monitoring UI #2384.

ADR-001 alignment: additive (1), disabled until reviewed (3), canonical normalization (4/6), single SSOT (9), idempotency (10), tenant bound (11), secrets never exposed (14).
