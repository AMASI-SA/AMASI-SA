# Mezan 2 accounting monitoring — integration and activation gates
Date: 2026-12-13. **Draft-only; no release or background task installed.**

## User-approved architecture
1. A financial event follows the **existing** successful Mezan posting path, with no extra monitoring check, no new validation gate, no second writer, no automatic retry. Recorded ledger values continue appearing in assets and reports without waiting for monitor source scans.
2. Monitoring is isolated in the existing Operational Balances navigation. It reads only immutable saved exception snapshots with owner-only authorization, no-store headers, bounded 25-category pages, unknown instead of a fabricated zero and no PII.
3. Original source eligibility, actual bank/provider of a refund, approval of courier POS receipts, supplier receipt provenance and committed financial effects must all be separately evidenced. A source hint and a ledger posting are not equivalent.
4. Faults in persisted accounting data, balance snapshot integrity, currency conversion or storage capacity remain real errors; hiding unposted-source warnings must never force a broken balance to look valid or "100%".

## Implementation tracks already staged, all unmerged
- UI, owner monitor endpoints, category navigation and cached-reader count checks: #2375.
- Verified original source-effect matcher, receiving invoice and driver-review projections: #2376.
- Full/partial customer refund classification incl. unknown payout bank/platform: #2378.
- Saving immutable owner/category finding generations with CAS: #2380.
- Saved Salla refund-action candidates even with no local accountant refund case: #2383.
- Saved POS/bank receipt metadata, waiting accountant approval vs missing proof: #2387.
- Source-health isolation of assets, accounts, ledger, parties and reports: #2385.
- **Combined candidate** with owner-scoped worker, supplier receiving comparisons and read-only staging: #2384.

## Current source scope (NOT 25 live connected monitors)
| Source | Candidate | Certified complete? | Approval / posting |
|---|---|---|---|
| Saved Salla refunds and existing Mezan refund cases | Yes, partial; documented missing bank/gateway only | No | Existing accountant refund workflow; no new debit |
| Store-driver POS and bank-transfer receipts | Yes, partial; awaiting approval or missing evidence | No | Existing driver-accountant approval flow |
| Saved supplier invoice receiving comparison | Yes, partial; exact receipt-component missing/conflicting | No | Existing approved receiving/posting flow |
| Existing saved shipping source exceptions | Yes, partial; known fee/shipment issues need review; silent missing postings still require full source matching | No | Existing shipping posting and review flows |
| Existing saved electronic-payment evidence exceptions | Yes, partial; pending Salla electronic payment review only, NOT proven paid/unposted cash | No | Existing authenticated capture and payment-review flow |
| Signed Salla order payment event holds | Yes, partial; explicitly held or conflicting durable receipts only, not all paid orders | No | Existing signed Salla inbox and prospective capture writer |
| Held store-driver cash-delivery job | Yes, partial; failed source proof review, not proof money was unposted | No | Existing cash delivery/driver custody writer |
| Held store-driver noncash delivery job | Yes, partial; source or fee review, pending jobs not treated as failure | No | Existing noncash delivery writer and receipt approval |
| Saved provider settlement statements and their review summaries | Yes, partial; unmatched/missing/blocked statement rows or missing review only | No | Existing provider statement reconciliation and fee confirmation |
| Saved physical item-return cases | Yes, partial; pending customer returns and historically inconsistent payout account | No | Existing customer-return workflow; no duplicate bank refund |
| Return-shipping cases | Yes, partial; incomplete shipping or missing return-shipment evidence | No | Existing return shipping and fee workflow |
| Imported courier bank statement receipts | Yes, partial; verified sealed incoming bank rows still unclassified | No | Existing courier bank receipt review and approval |
| Other 13 taxonomy sections | UI structure/contract only | No | Existing posting rules unchanged |

## Source worker gate
The source worker library is `backend/operational_monitor_saved_worker.py`; **no FastAPI route, startup hook, scheduler, cron, service, or Docker worker has been installed**. It requires explicit `MEZAN_MONITOR_SAVED_SCAN_ENABLED=true`, a trusted owner-bound service call, bounded source collection and a saved-snapshot-only writer.
- It reads one category at a time so it cannot saturate the financial database with parallel scans.
- The candidate worker now recognizes twelve categories: `refund_sources`, `driver_receipts`, `suppliers`, `shipping`, `order_payments`, `orders`, `cash_receipts`, `drivers`, `settlements`, `returns`, `return_shipping`, and `bank_transfers`; all remain partial source hints, NOT a complete verified live inventory.
- It refuses to overwrite an already fully certified generation with weaker saved-source evidence.
- It preserves a newer generation and retains prior verified results on source failure.
- It records only owner-scoped, redacted findings in `operational_accounting_monitor_headers_v1` and `operational_accounting_monitor_items_v1`.
- No verified full original-source/committed-effect reconciliation has been activated. Count remains **null** until that proof exists.

## Before any production activation
- The combined PR #2384 **and its base PR #2375** must pass fresh focused Python tests, focused frontend navigation tests, ASGI permission tests, full Operational Balance Web security/browser acceptance; review actual workflow job conclusions for latest exact head SHAs. A successful older head is not current proof.
- Run real Mongo replica-set integration with immutable generation CAS and indexed pagination; verify open revision, source owner and expected source/financial effect digests. Avoid auto-approval and re-posting when existing proof is uncertain.
- Confirm the web read routes carry `Cache-Control: no-store` and do not expose customer/employee receipt data.
- Profile opening home, assets, reports and navigation with monitor not connected; confirm new monitors never query original sources during report requests.
- The current server-generated financial position still uses source coverage to gate some totals. A **separate** reviewed recorded-only report implementation is required before claiming these reports are complete within their narrower recorded scope. Do not bypass storage-integrity errors.
- Investigate preexisting finance read-model packet capacity separately; independent monitor does not repair this condition.

**Neither the monitor, nor its worker, nor a new source search has been deployed to the active Amasi service.**

## Electronic payment review scope
The fifth saved-only source is the existing `payment_evidence_review_inbox` stored in the Mezan operational aggregate. It catches **already documented** Salla electronic capture exceptions without reading or posting any payment. Every such record remains `needs_review` or `source_unavailable`, not `not_posted`: an unverified payment or paid-looking order status alone never proves that a payment ledger entry was due. A separate independently verified original Salla capture inventory, with actual committed effect identity and cutover evidence, is required to classify a silent missed order as definitely unposted.


## Signed inbox / driver cash and noncash jobs
The saved signed Salla `salla_payment_update_inbox` is a sixth **partial-only** source. It exposes *explicit holds or conflicting durable posting markers* to review without loading signed payloads and without labeling a normal queued/completed order as due money. No global enumeration of orders that never reached the inbox is claimed. Genuine missing sales must still be proved by an independently complete Salla inventory matched to committed accounting effects.

The seventh/eighth partial sources are `store_delivery_events` embedded `operational_cash_job` and `operational_noncash_job`. A held source with a stored reason is reviewable, a completed job with matching posted marker is not booked again, and a pending/processing/retry job is not misclassified as a failed journal. Read-only metadata excludes customer contact, driver receipt image bytes and private signed events. Missing silent deliveries/receipts still need authoritative source enumeration and exact posted-effect comparison.

These modules require the independently owner-bound, default-off worker; no automatic posting, driver approval, or historical backfill is authorized.

## Provider settlement review monitoring
The ninth optional saved-only source is `operational_provider_statements_v1` combined with the existing Mezan `provider_statement_reconciliation.statement_summaries` metadata. It verifies owner, statement identity, stored metadata digest and a bounded count of source rows. It surfaces unreviewed statements, mismatched/blocked/missing rows or inconsistent saved summaries as review cases, never as evidence that an external fee or bank payment was booked. Original XLSX cells, uploaded files, customer contact and bank information are never included in the monitor result. An independently complete provider/bank reconciliation is still needed for a certified missing-fees count or a zero.

## Physical return and return-shipping distinction
The optional `returns` source reads only existing `customer_returns` metadata for `case_type=item_return`. A pending return is `awaiting_execution`, not `not_posted`; a confirmed refund with missing real bank/provider account is `awaiting_account_source` and must be fixed through the existing authorized refund workflow. `return_shipping` is a separate review candidate for incomplete return shipment evidence. Neither source guesses a refund amount, shipping liability or posted effect from order status. The existing `refund_sources` monitor handles Salla refund actions and compensation separately, preventing two debits from one returned item.


## Imported courier bank receipts / bank_transfers (twelfth partial source)
The independent `operational_monitor_saved_bank_receipts.py` reads only
already imported `operational_driver_bank_movements_v1` metadata for the
correct owner, operational bank financial source, **unclassified incoming SAR
movement** after the recorded opening date. It recreates the existing bank
statement `seal` from immutable projected metadata, without reading XLSX
bytes, customer names, bank-reference/description text or receipt images.
Tampering, wrong owner, overlarge scans or malformed money fail closed.

Only a sealed unclassified receipt is displayed as `needs_review`, with its
verified saved amount/date and fixed diagnostic; there is no inference that
its owner is a courier, that a missing journal is due, or that this covers all
bank transfers. This source is **bank_transfers** (12 of the 25 categories);
driver receipt approval is a different earlier source. The same owner-only
default-off worker and partial-only snapshot publisher apply. No bank statement
import, receipt approval, accounting movement, bank allocation or Qoyod write
is performed by monitoring.

## Owner authorization on every one-record observation result

The six standalone observers for operational/manual/native V2 courier receipts,
legacy expenses, native INPUT_VAT and supplier payments must recheck their
server-bound owner permission immediately before every source-derived result.
This includes early `source_unavailable`, `awaiting_approval`, queued or pending
acknowledgement, and `needs_review` outcomes as well as a matching journal.
Revocation rejects the result; an unavailable authorization callback propagates
its failure instead of being converted into a successful or review result.

Initial owner binding, the intermediate permission check before the second
observation, bounded reads, immutable evidence comparisons and partial coverage
remain in place. The default-OFF path performs no authorization or source read.
These observers have no HTTP route, worker startup or financial write.

`test_operational_monitor_owner_result_authorization.py` uses existing synthetic
source contracts with deterministic hooks after the final asynchronous read.
Its 64 cases cover 20 early-result paths and 12 final-evidence scenarios, each
with revocation and authorization unavailability; every case first checks the
same authorized control result and preserves saved source data. Existing
disposable Mongo success cases require the additional final permission check;
their intermediate-revocation denials retain their earlier stopping point.
These checks do not perform original-owner acceptance or authorize activation.

## Saved page content and generation continuity

Saved category pages verify every displayed row and the one-row pagination
lookahead against a private content manifest published in the category header.
Each digest includes the owner, category, generation, exact row position and all
17 allowlisted finding fields. A changed amount, reason, source reference or
position makes the entire page `invalid_projection`; it never becomes a valid
empty result. The existing whole-generation `items_digest` remains available
to consumers that independently read the full saved generation.

The internal `operational-monitor-row-content-v2` marker participates in new
generation identities. Legacy headers without this marker or their required
content seal are unknown, including an old claimed zero. No automatic backfill,
source scan or production migration runs. A fresh snapshot needs its existing
independently authorized producer; these changes do not enable that producer.

The overview remains header-only and does not certify individual row contents.
A category GET reads one private header (at most 2,000 digests) and at most 25
rows plus one lookahead using the existing owner/generation/order index; it
does not read the entire saved generation or any original financial source.
The digest array and whole-generation digest never enter public page responses.

Continuation offsets require the generation returned by the first page. If
the current header changes, `generation_changed` returns no rows or certified
count before reading items. The UI pins both next and previous requests, clears
prior request results during navigation, ignores aborted responses, and offers
a refresh from the latest first page when the generation changes. A refresh
does not restart a live scan. Missing generation returns `generation_required`.

Synthetic tests cover every finding field, row locators/order, malformed and
legacy headers, empty content seals, maximum-size bounded pagination and late
UI responses. Disposable Mongo acceptance also changes saved-only amount/reason
fields and replaces a header between pages. None of this constitutes original
owner-data acceptance, financial posting, activation or release approval.
