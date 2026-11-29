# Independent weekly reconciliation checkpoint

This generic code contains no merchant data and stays outside the repository.
The private production capture must remain in Emergent. The oracle is a pure
local JSON reader: it has no database or network capability and does not write.

## Run privately after the capture

```sh
python3 -B independent_week_oracle.py /tmp/PRIVATE_CAPTURE/reconciliation.json --expected-source LAST_SOURCE_SHA
```

Exit 2 means evidence is unknown/unsupported or a comparison differs; it never
authorizes release. Exit 0 is reserved for complete independent reconciliation.
At this checkpoint full net-profit reconciliation is deliberately unsupported,
so this draft cannot return an accepting result. The source SHA is a mandatory
parameter and must equal the capture identity.

## Independently derived at this checkpoint

* Match the saved date, report-status, payment-method and shipping filters.
  Explicit report-status slug overrides and unpaid-placeholder history require
  additional independent review; neither is silently treated as eligible.
* Require explicit `outcome=succeeded` on document reads. Failed, pending or
  missing outcomes cannot prove absence. Count/distinct/aggregate operations
  cannot substitute for a document export. Iteration must be exhausted;
  `to_list(0)` and any cap hit cannot establish a complete source.
* Merge repeated projections of the same source snapshot without treating
  repeated query batches as new orders or ad transactions. A conflicting
  projection, duplicate identity within one read, missing required export or
  reached general read cap blocks the calculation.
* Imported `payment_fee_status=actual` fees use `actual_payment_fee` plus
  `actual_payment_vat`, including zero and signed rebates. Missing VAT is
  unknown. This source overrides current settings and mixed-wallet estimates.
* A proved native SAR split exempts the customer-wallet amount and prices each
  external leg once. It requires native fully-paid and zero-remaining evidence,
  consistent primary method and current page version. Principal, order identity,
  native reference, owner cohort, provider, date interval and cross-order
  reference collisions are checked, including the wallet reference itself.
* Legacy card fees round commission and VAT separately per external payment.
  Other legacy methods retain their aggregate net-then-VAT rounding.
* Dated v1 provider terms require one applicable policy throughout the possible
  capture interval. A policy change without independent capture-time evidence
  blocks the estimate; a current order-page timestamp cannot prove that date.
* Canonical ad source proof is rebuilt with stdlib arithmetic/hash code.
  Provider-decimal to saved-float conversion is exact, with no epsilon. Missing
  account/day observations and explicit zero remain distinct. Provider days in
  another timezone do not establish exact Riyadh week boundaries.
* Exact allowlisted `provider_scope` query metadata is required to prove which
  account selector was read. Provider-less projections cannot create a known
  zero. Connected TikTok API accounts remain in scope even when their legacy
  `mezan_selected` flag is false. Explicit Google integration selection remains
  unsupported pending independent evaluation; it is never replaced with stale
  account flags. Conditional cost-metadata queries cannot prove account absence
  or missing-setting default commission.
* Bank commission history uses the frozen baseline before the first revision
  and the revision from its inclusive effective date. Each account's unrounded
  daily commissions are summed before the account is rounded. Google uses its
  saved `spend_sar`, not a new conversion of native spend. Google must first
  prove saved row FX/currency and cent consistency. The current account FX is
  never substituted. Ambiguous native six-decimal/float rounding cases remain
  unsupported rather than borrowing TikTok's storage contract.
* The pure profit primitive subtracts known payment fees and known ad bank
  commissions once. Unknown ad bank commission alone does not mask profit;
  unknown order fee or ad spend amount does. The captured candidate's product,
  payroll, shipping and recurring totals are never used as expected inputs.

## Explicit remaining evidence gaps

* Accepted operational statement events need independent frozen-event, claim,
  covered-fact, source fingerprint, reference and refund coverage validation.
  Their existence blocks falling back to legacy tariffs.
* Component fee models, independently captured dated split legs, refund and
  cancellation tariffs, statement-average fallbacks, and raw foreign-order FX
  are intentionally unsupported pending an actual evidence shape.
* Full net profit needs independent product/supplier/snapshot authority,
  shipping charges, Employee OS salary accrual and recurring-obligation accrual.
  These unchanged accounting contracts have not been rebuilt speculatively.
* The snapshot is labeled `as_of`; November 29 is not called closed before
  midnight following that business day in Asia/Riyadh.

Only aggregate amounts, comparison states, source counts and fixed diagnostic
codes leave the reader. Identifiers, source rows, exception details, paths and
customer contact fields are not emitted. The candidate response is read only
at the comparison stage, after independent amounts have been computed.

## Verification

Run the synthetic suite from this directory:

```sh
python3 -B -m unittest -q test_independent_week_oracle.py
```

The suite covers source projection deduplication and conflict, duplicate
identity, read caps, saved status/date selection, actual fee/VAT precedence,
accepted zero and rebates, missing VAT, wallet exemption, two external fixed
charges, unsupported accepted statement coverage, legacy rounding, a policy
effective-date crossing, dated bank rates, missing bank terms, Google saved
SAR, canonical native proof, precise float projection, underflow, explicit
zero, timezone mismatch, missing account/day and profit display arithmetic.
It also proves the full draft remains non-accepting while net cost authority
is unsupported and does not emit synthetic source identifiers.
