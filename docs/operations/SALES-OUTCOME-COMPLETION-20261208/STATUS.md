# Sales outcome completion — 8 December 2026

**REVIEW / application implementation complete; hosted verification pending.**

The owner instructed this conversation to finish its application work and leave
activation/publication to the other conversation. No runtime flag, production
key, customer order, accounting record, live message or deployment was changed.

## Sources and delivery

- Mezan base: `fbfc103ef6a8941af4ef0ffa6b2dad545941a24f`.
- Mezan Draft PR: [#2336](https://github.com/AMASI-SA/AMASI-SA/pull/2336).
- Private WhatsApp base: `b29cf4c5b7558c7bf8685c067d5b270a30c196c8`.
- Paired private WhatsApp Draft PR: [#245](https://github.com/AMASI-SA/MEZAN-CUSTOMER-SERVICE/pull/245).
- Existing commercial-readiness kit #2335 remains independently verified (70/70)
  and does not supply acceptance evidence for this new application source.

## Completed application behavior

The actual bot runtime records an acknowledged staff note in a durable,
retryable, purpose-signed handoff. Mezan's actual manual-order wizard selects
that reference, verifies the final quote and exact native cart, supports safe
recovery before dispatch, and stores unique explicit order attribution.
Private option applicability/text require human review; exact final text is
checked internally and committed with a purpose-derived HMAC.

The linked-order financial panel reconstructs posted/sealed revenue, refunds,
actual historical costs and fees. Payment fees are verified against the original
immutable statement and posted totals. The owner reviews an evidence digest,
not a manually entered profit amount. Changed cart/data, revocation, reversal,
expiry, old/future evidence and missing proof prevent a verified result.

## Local verification on the frozen implementation

| Suite | Result |
|---|---:|
| Mezan owner/auth/financial/cost and full native ledger regressions | 179 passed + 10 subtests |
| Existing manual-order UI, new handoff UI and financial panel | 21 passed in 3 suites |
| Private credential preparation / operator defaults | 8 passed |
| WhatsApp AI runtime full regression | 1,336 passed, zero skips |
| WhatsApp intelligence lab full regression | 320 passed, zero skips |
| WhatsApp accepted updater/publisher | 55 passed |
| New paired actual-application ASGI integration (development Mongo mock) | 4 passed |

The paired hosted workflow requires real isolated Mongo8.0.26 and a clean,
immutable pin of this public source. That hosted result is pending at this
checkpoint; local mock acceptance is not claimed as real-Mongo acceptance.

## Exact operational handover

The reviewed [activation package](../../../ops/whatsapp_sales_outcomes/README.md)
contains offline missing-key preparation, actual flag names, raw/hex key pairing,
owner prerequisites, read-only readiness and explicit idempotent index install.
Source changes require a fresh governed Mezan release identity and the combined
WhatsApp source's accepted artifact; do not reuse an older release intent or
compiled receipt. Publication remains with the other conversation.

## Financial evidence boundary

This is direct order contribution before advertising and shared operating
expenses. Actual refunds/net revenue are read, but contribution for refunded
orders stays unknown until native per-order inventory-value recovery is proven.
The current native system has no such authoritative source. Missing costs,
fees, source files or bounded evidence also stay unknown; none becomes zero.
No automatic strategy learning or cohort conversion rate was activated.

## Final source correction checkpoint

The prior actual paired run [48142350889](https://github.com/AMASI-SA/MEZAN-CUSTOMER-SERVICE/actions/runs/48142350889)
passed 4/4 tests on real isolated Mongo8.0.26 plus 193/193 runtime/updater tests
using CSA `86da4928f5e8f102e409c6d113631e92eec09a52` and Mezan
`27c4b342c44850cd2e82694e1f739bac5b5cdf6b`. The latter's two broad accounting CI
failures exposed the protected ledger-collection boundary. This correction
moves those bounded reads behind public APIs inside the sealed ledger core;
no guard or allowlist was relaxed. The literal-name guard and six bounded-core
API tests are now included in the focused workflow.

A second correction prevents posted recognition alone from upgrading unknown
payment to paid. Canonical verified payment or the reconciled original posted
settlement is required. Seven new negative/positive cases cover this boundary.

Corrected local backend result: 159 passed +10 subtests. UI remains 21 passed,
operator 8 passed; the changed source passed all four paired development tests.
The final immutable paired pin and hosted acceptance receipts are maintained in
the two PR descriptions, avoiding changes to a source after compiled acceptance.

The repository-wide private-access checker still reports seven pre-existing
violations in five unrelated modules. These were reproduced using the baseline
M's own checker in an isolated archive. No new consumer violates that checker;
this is not represented as a clean repository-wide checker result.

## Final Emkan identity correction

Final handover review found that Emkan originals identify payments by provider
UUID while imported order rows use the merchant order number. The native sealed
sale-recognition journal already carries that identity link. The adapter now
uses only that verified journal identity and requires the original/provider IDs
and all posted monetary totals to agree; mutable importer mappings cannot
authorize another order's fees. The identity enters the evidence digest.

The missing-support regression failed before the implementation change and
passed afterward. Financial tests: 46 passed, including 20 additional positive
and negative cases. Combined backend/ledger regression: 179 passed plus 10
subtests. Actual-application paired development tests: 4 passed. No new database
read, index, payment operation, or refund-profit assumption was introduced.

Predecessor pair CSA `e686fb51fe77a3fc2ff65adf8e958428ed286814` / Mezan
`ba6c3c1a1e2aa08622f36ff6116a525cd0299ad5` passed real-Mongo run
[48145444148](https://github.com/AMASI-SA/MEZAN-CUSTOMER-SERVICE/actions/runs/48145444148)
with 4 paired and 193 runtime/updater tests. Its compiled run was cancelled when
this concrete correction reopened source freeze; it is not a compiled receipt.
Final corrected source/run identities remain in the PR descriptions.
