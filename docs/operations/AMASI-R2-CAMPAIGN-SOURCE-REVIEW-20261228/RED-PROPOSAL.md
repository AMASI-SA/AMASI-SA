# Proposed single reducer RED; not executed

Target: source `e460a10f014370d74519b512d5fa9bdb356e8c12`, existing
`backend/tests/test_mezan_mcp_ads_decision_marketing.py` harness. Reuse its
`DB`, `account`, `ledger`, `order`, `PERIOD`, `SCOPES` and existing complete
Meta daily-performance fixture shape. Do not add a finance reducer, provider
client, attribution ratio, FX conversion, writer or new data source.

1. Seed a current, owner/account-bound performance row with explicit SAR spend
   and complete period coverage, so the test cannot pass only because spend is
   missing. Supply one confirmed order fact with unknown product/execution cost,
   `complete=False` and `profit_before_ads_sar=None`. Give it no ledger claim
   (and optionally repeat the same case with conflicting claims).
2. Call the original `campaign_profitability` reducer. Require a nonempty entity
   row and the expected positive attribution-gap counter. Assert that the entity
   is not complete actual campaign profit: `complete=False`,
   `profitability_status="unknown"`, actual before/after-ad profit fields remain
   null and `eligible_to_scale=False`. No missing order is allocated to this
   campaign and no unknown cost is assigned zero. A separately qualified known
   attributed subtotal may remain visible.
3. Positive control: the existing no-source-orders fixture remains a distinct
   case. An empty owner-period cohort with no attribution gap is not equated
   with a nonempty but unassigned cohort.

Source-only prediction: the first case currently builds the entity from saved
performance, excludes the order at the attribution check, then evaluates
`all([])` as true and sums an empty confirmed bucket from Decimal(0). The entity
can therefore publish a complete-looking loss/exact profit amount although the
top-level result correctly says attribution coverage is incomplete. The
assertions above should fail; this prediction has not been executed.

A second, conditional contract case can reuse the existing fully known `order`
fixture plus another unknown, unattributed order. The first entity can currently
retain `eligible_to_scale=True` while top-level complete is false. This is a
reducer input-contract case: the current public native cost reader deliberately
does not certify other direct expenses, so it does not currently establish that
fully complete positive-profit fact. Do not label this a proven live expansion.

Smallest proposed direction, after RED confirms the intended output contract:
reuse the existing attribution coverage predicate for row-level actual-profit
completeness/status/scale eligibility; preserve native/known subtotals and gaps.
Do not redistribute ambiguous orders or infer campaign identity from names,
product links or provider conversion counts. Core first scope is the marketing
reducer plus its existing test module. Any separate dashboard label adjustment
in `ads_decision_reports.py` requires its own explicit scope decision.
