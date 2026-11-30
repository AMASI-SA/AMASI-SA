# Category-scoped WhatsApp catalog continuation — draft contract

**Task:** [Mezan #2228](https://github.com/AMASI-SA/AMASI-SA/issues/2228)
**Source inspected:** `38cab85bfa403a5e96939d0b918f2f53f6d07032`
**State:** source evidence and consumer handoff prepared; new runtime contract is **not implemented, mounted, enabled or deployed** by this checkpoint.

## Customer behavior required by the owner

Search all products matching the requested category **and** product type. Present five matching products per batch. A request for more continues the same ordered result set, excluding every product already displayed, until the real end. A smaller final batch is valid. A provider error, exhausted request budget, or expired cursor is not the end of the catalog.

Newest means original source product creation, descending. Source `sold_quantity` breaks equal creation-time ties, descending. Numeric product ID ascending is only the final deterministic tie-breaker. This is the explicit interpretation explained to the owner; it is not a weighted popularity algorithm, last-modified order or random sampling.

The assistant must understand natural-language requests and context. Product category, type, intended audience, requested count and continuation intent are structured outputs of that understanding; the customer must not memorize a keyword or command.

## Scope is an invariant

- Resolve a numeric category ID from current trusted category data or a verified store category link. Preserve the actual category name and hierarchy as evidence. A URL slug alone is not category membership.
- Check the returned category status. The observed categories response contained hidden rows even with an active query filter; filter parameters alone are not proof.
- Validate membership for each candidate against the actual returned `categories` IDs.
- Validate product type independently. The men's fur category contains jackets, a Moroccan winter thobe and gift packaging. A box described as “fur wrapping” must not be recommended as a fur garment.
- Respect category membership where an item is legitimately shared across categories; verify the requested audience/size from product evidence rather than rejecting a unisex product merely because it has another category too.
- Preserve the same scope in every continuation and modern detail read. If a product moves out of scope, skip it and continue within the same scope.
- Do not substitute another category at exhaustion. A broader alternative requires the customer's agreement.
- Do not restrict the source universe to one literal spelling. The observed `فروة` keyword query returns nine rows, while the category also contains garments spelled `فروه`. Semantic matching must recognize singular/plural and spelling variants and exclude accessories or packaging despite matching a word.

## Current source evidence and blocker

A read-only authenticated category query returned 40 sale rows with a complete single-page pagination envelope. All 40 included the requested category and an integer sold quantity; all 40 lacked an original creation field. Forty is the source row count, **not** a claim of forty eligible fur garments or forty in-stock products.

The current signed route reads `/products?page=1&per_page=5&keyword=...&status=sale`. It does not accept category or continuation and does not expose category proof. The accepted CSA c71 consumer strictly validates that v1 response, reads at most two details, and reorders candidates.

Original creation-time provenance is a release blocker. These fields cannot substitute:

| Candidate | Why it is insufficient |
| --- | --- |
| Product V2 `created_at` | Local import/insert time |
| `updated_at`, `source_updated_at`, `last_synced_at` | Update or synchronization time |
| `pinned_date` | Product pin time |
| Numeric product ID | Not a documented chronological clock |
| `salla_catalog_rank` | No production writer or complete generation found |
| Twilight `latest` ordinal | A supported latest listing, but no documented creation-time ties for the required composite sort |
| Webhook receipt time | Time Mezan received an event, not necessarily the original product creation time |

The source-authority wrapper accepts possible source-created fields, but does not prove historical coverage. It wraps only selected normalization paths. No backfill or coverage proof exists in this checkpoint. Do not activate a new search and label it newest/sales ordered on this basis.

## Backward-compatible interface boundary

Retain existing `action=search` and `action=product` and their exact v1 schema. Do not add fields or more items to their envelope: c71 rejects them. A new consumer and acceptance artifact are necessary.

A prospective new action is `search_page` on the same signed read-only catalog path. It must bind at least:

- verified category ID;
- canonical product type and its general search terms, with no customer identifiers;
- ordering contract version;
- opaque continuation cursor, or null for a fresh search.

The source/page schema and type ontology are **not frozen by this document**. Before code is mounted, both repositories must agree on exact fields, size limits, source evidence and error codes. Avoid deploying an endpoint whose only live outcome is an undocumented fallback.

The new response must distinguish:

- public candidate facts and fresh source read time;
- verified category scope;
- ranking source and capture time;
- immutable result-set ID and advancing position;
- explicit continuation versus proven exhaustion;
- unavailable/incomplete source or missing ordering evidence.

Five final recommendations are a display contract, not a proof that the first five raw source candidates contain five eligible products. Internal traversal must continue across filtered candidates under a bounded work budget. Preserve continuation when the budget is exhausted.

A category-scoped modern detail action or equivalent attestation is also required: v1 product detail has no category proof. Fresh detail must revalidate scope, status, availability and inclusive price before display.

## Stable traversal

Collect the full necessary category universe before claiming a global local sort. Sorting each provider page independently is invalid. Validate pagination, reject repeats and contradictory totals, and establish the source's terminal page; never interpret a failed or truncated fetch as an empty catalog.

A stable cursor should point into a fixed ranked list of IDs. Bind it to the owner/service identity, category, product type, ranking version and expiry, and authenticate it using the existing key material with domain separation. Each HTTP read still needs a fresh signed request and nonce.

A fixed ID sequence prevents client-side pagination drift, but does not magically make sequential Salla page reads an atomic database snapshot. Preserve that limitation. Prices and availability must be freshly verified; never refresh timestamps on old values.

## Current deliverables

- `scripts/verify_whatsapp_catalog_source.py`: bounded offline source-readiness audit; no provider, database, environment or production mutation.
- `backend/order_engine/test_whatsapp_catalog_source_readiness.py`: synthetic tests of source completeness, category membership, date/sales evidence and global order.
- `SOURCE_EVIDENCE.json`: sanitized evidence from the actual read-only source calls.
- `BOT_HANDOFF.md` and `acceptance_cases.json`: consumer findings and proposed behavioral acceptance cases. These are not executed model/WhatsApp acceptance.
- `STATUS.json`: task continuity and remaining release blockers.

The audit reports missing evidence instead of inventing a date. Passing an offline audit is necessary evidence only; it does not implement the endpoint, prove language understanding, or certify the full messaging path.

## Required next work

1. Establish a supported original-creation source with coverage for all candidates. An existing authentic `product.created` event archive could help only if its original event timestamp and coverage are proved. Any export source needs a verified product-created field; export-log time is unrelated.
2. Finalize the new producer/consumer schema and implement category-scoped stable traversal.
3. Have the bot conversation implement semantic scope/count/continuation, preserve source order, and accept a protected five-product/image batch with partial-send recovery and human takeover.
4. Run paired Linux contract tests and end-to-end acceptance before activation.
5. Use Release Guard v5 for any separately reviewed Mezan source publication; this task creates no lease or release intent.

## Sources

- [Salla List Products](https://docs.salla.dev/5394168e0): documented category/keyword/page parameters; no documented Admin creation sort.
- [Salla Pagination](https://docs.salla.dev/pagination): pagination envelope.
- [Twilight product API](https://docs.salla.dev/twilight/react/api/modules/product): latest and other source modes, cursor paging.
- [Twilight product data](https://docs.salla.dev/twilight/react/data/product): no documented original creation field.
- [Salla export columns](https://docs.salla.dev/exports/columns): read-only column metadata; not proof of product creation values.
- [Salla product webhook events](https://docs.salla.dev/433805m0): event creation time must not be confused with local receipt time.
- [Current signed catalog route](https://github.com/AMASI-SA/AMASI-SA/blob/38cab85bfa403a5e96939d0b918f2f53f6d07032/backend/order_engine/whatsapp_catalog_route.py).
- [Current source-authority wrapper](https://github.com/AMASI-SA/AMASI-SA/blob/38cab85bfa403a5e96939d0b918f2f53f6d07032/backend/product_v2_source_authority.py).
- [CSA c71 consumer](https://github.com/AMASI-SA/MEZAN-CUSTOMER-SERVICE/blob/c71bb9154161cf44c91ad27695273b7b16afef5d/ai/mezan_catalog.py).
