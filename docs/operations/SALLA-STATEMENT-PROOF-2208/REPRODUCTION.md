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
select the previous test filename. Exact new frozen-B CI subsequently passed, including all10 new projected-read cases; STATUS.json records fresh evidence.

Focused command and current broader/CI/release state are recorded in STATUS.json.
At the reproduction checkpoint there was no lease, shared `/app` mutation, sync,
approval or Production change. The later separately authorized release is recorded below.

Production advanced separately through PR2211 to
`a5de96f14c5fbd6d63e43aeac351ff23a04c2bb4` during final preflight. The merge
stopped before its API call. The old frozen source2cb/intent93d and PR2209
remain preserved and superseded. The fresh task branch starts at a5de and
carries only the same source correction and tests, retaining all courier,
automation, webhook and frontend changes from PR2211. Their files and the
base intent have no diff from a5de; the affected correction and regression
are byte-identical to old source2cb. At that handoff fresh integrated verification and a new
V5 source-A/intent-only-B build were required before release.


The replacement candidate subsequently passed324 integrated cases and exact-B
CI (8175 backend and111 demand-read cases, no failures/skips). Source A
`a5b17adf26b57f099d864f13a9dfa700de382f9b` and intent-only B
`4cf1115840ee3cabd59d33af4a86f0f2c84545fe` were merged normally in PR2212 to
`12ef59c513eab74c0efdb2aafb6a456171ad392b`, whose tree equals tested B.
Actual shared adapter rehearsal passed before the matching owner lease and
fresh prepublish. The owner-authorized single publication finished on Nov29
at21:05 Riyadh. Official Production verification then passed3 consecutive
rounds (772 Frontend requests per round), exact reviewed identity/source,
Backend/control hashes, Frontend artifacts, metadata JSON bytes/MIME, cache
and service-worker contracts. The matching lease closed; actual status was
inactive. Unchanged generated result bytes and final evidence are preserved
in OFFICIAL-VERIFY.json and PRODUCTION.json on the evidence branch only.
No statement confirmation, provider sync, backfill or financial write occurred.
The UI exposes runtime logs rather than a complete Cloud Build transcript;
that platform evidence limitation is retained without inventing Cloud details.
