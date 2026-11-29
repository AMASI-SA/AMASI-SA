# Salla statement source proof — issue2208

Reproduction baseline: `5fb3a2f646c74126a86354d22ca6f26cb7fec93a`.
The affected modules are unchanged from the previously verified Production8fc;
public build metadata still reported source2ad during read-only investigation.

The statement source reader fetched nested `payment.method` but omitted the
alternative root `payment_method`. It also fetched `refund_action` while
omitting `remaining_action`. The same reader then called the existing payment
normalizer to revalidate a saved capture. A partial projection changed that
normalizer's decision even though the complete saved source was correct or
contradictory.

The synthetic regression exercises actual projected Mongo-style reads and
`build_review`, using the existing synthetic order1001/amount100 fixtures.
Unmodified source produced5 failures/5 passes. After retaining the two fields,
all10 cases pass:

- complete root-only Salla routing permits a review proposal;
- conflicting root/nested routing rejects that proposal;
- conflicting paid amount or remaining amount rejects it;
- consistent remaining evidence survives the narrow projection;
- unrelated raw customer/cancellation fields remain excluded;
- independent native payments still prevent duplicate principal;
- foreign-order currency still cannot match SAR by amount or period alone;
- missing capture reference, date or amount remains unconfirmable.

Every case checks that review leaves its seeded database and inputs unchanged,
and disallows bank posting. No confirmation is invoked. No real customer data,
statement workbook, order identifier or amount was used or retained.

This correction does not establish the cause of every live unmatched row.
Salla's supported workbook columns declare settlement currency and lack an
event date/FX binding. Order creation cohorts, unavailable source refreshes,
independent transactions and genuine currency differences still require their
existing evidence. The fix preserves those checks.

Broader local verification passed324 cases across eight statement, payment,
access and confirmation suites after installing the repository-pinned missing
PDF dependencies into the owned test environment. An independent review found
no material issue and separately passed the10 focused cases.

The regression file is named
`test_operational_balance_statement_source_projection.py` so the existing
`test_operational_balance*.py` CI selection includes it. The runtime correction
is unchanged from source checkpointb355; that checkpoint's initial CI did not
select the previous test filename. Fresh latest-head CI remains required.

Focused command and current broader/CI/release state are recorded in STATUS.json.
No lease, shared `/app` mutation, sync, approval or Production change occurred
through this task.

Production advanced separately through PR2211 to
`a5de96f14c5fbd6d63e43aeac351ff23a04c2bb4` during final preflight. The merge
stopped before its API call. The old frozen source2cb/intent93d and PR2209
remain preserved and superseded. The fresh task branch starts at a5de and
carries only the same source correction and tests, retaining all courier,
automation, webhook and frontend changes from PR2211. Their files and the
base intent have no diff from a5de; the affected correction and regression
are byte-identical to old source2cb. Fresh integrated verification and a new
V5 source-A/intent-only-B build are required before release.
