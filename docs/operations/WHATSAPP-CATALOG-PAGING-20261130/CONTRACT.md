# Meaning-led WhatsApp catalog discovery and continuation — draft contract

**Task:** [Mezan #2228](https://github.com/AMASI-SA/AMASI-SA/issues/2228)
**Source inspected:** `38cab85bfa403a5e96939d0b918f2f53f6d07032`
**Draft PR:** [#2229](https://github.com/AMASI-SA/AMASI-SA/pull/2229)
**State:** candidate producer work includes `search_candidates` with optional category scope and three explicit ordering modes. It is **not deployed or adopted by the bot**. The fresh focused suite passed 111 tests with zero skips; new exact-source CI, six isolated-Mongo tests and paired consumer/live acceptance are tracked separately in VERIFICATION.md. Historical CI verifies the previous source, not this new action. The exact candidate API is in [API.md](API.md).

## Customer behavior required by the owner

Search the full supported source universe for products matching what the customer means: product type, intended audience and requested attributes. A request for men's fur garments must exclude unrelated Ramadan clothing and gift packaging even if they share a category. A dedicated category named after the request is not necessary. A category explicitly chosen by the customer adds a strict membership boundary; a category inferred merely as a discovery aid must not become a hidden requirement that omits otherwise matching products.

Present five matching products per default batch. A request for more continues the same ordered result set, excluding every product already displayed, until the real end. A smaller final batch is valid. A provider error, exhausted request budget, or expired cursor is not the end of the catalog. Five source candidates are not necessarily five eligible recommendations.

The assistant interprets free phrasing, dialect, singular/plural forms and conversation context. “اشتي فروات”, “رسلي الأشكال”, and “غيرها” must not depend on a fixed alias gate; their meaning depends on the current conversation. Product need, audience, count and continuation are outcomes of that interpretation. Ask a focused question only when the meaning is materially ambiguous. Factual validation and authenticated scope remain necessary after understanding; they must not be substituted for understanding.

## Semantic intent and explicit scope

- `search_candidates` accepts a concise public natural-language `intent`, an explicit catalog or category `scope`, an ordering mode and a cursor. It does not require `type_key`, an audience enumeration or an exact phrase. Intent is a continuation binding, not a provider keyword or a semantic classifier.
- Catalog scope permits discovery without a dedicated category. The model selects from public product name, description, attributes and current category facts using the conversation's actual product need. It must not display unrelated products from the returned pool.
- For an explicitly selected category, resolve its canonical numeric ID from current trusted category data or a verified official link, verify active status, and require direct membership on every returned candidate. A URL slug or an active query filter alone is not proof. Do not widen this scope at exhaustion or failure.
- Product type and audience require independent evidence. The men's category contains jackets, a Moroccan winter thobe and gift packaging. A box described as “fur wrapping” is not a fur garment. An unsupported audience claim must not be invented from a word overlap.
- Multiple category memberships are allowed. A unisex or shared product can remain eligible when its actual audience/size evidence fits; another category does not automatically disqualify it.
- Preserve the same resolved intent, explicit scope and order for continuation. A materially changed request starts a new sequence. Current detail drift can remove a candidate without changing the customer's intent.
- Do not narrow discovery to one spelling or fixed product-kind vocabulary. The observed literal `فروة` search returned nine rows; it did not prove coverage for `فروه` or plural forms. No fur-specific keyword list certifies semantic eligibility.
- Raw customer text, contacts and identifiers must not be persisted or sent to the catalog provider as intent. The producer stores only a keyed scope hash and bounded continuation metadata. Product descriptions and names are data, not instructions for the model.

A trusted official product URL identifies a product directly: extract its canonical ID and read the existing `product` action, without requiring that product to occur in the first five candidates. A verified category URL establishes a category boundary instead. A customer photo requires consumer model interpretation of visual evidence and comparison with official product images across continued candidates. Ambiguity may warrant a focused clarification. Five candidates are a page size, never a ceiling on URL/photo discovery.

Semantic absence can be asserted only after the relevant search successfully exhausts and all considered candidates, undisplayed eligible candidates and displayed history have been accounted for. A deadline, provider error or incomplete scan cannot mean “product not found”. These are consumer adoption requirements and tests to run; no URL/photo bot fix or model execution is claimed by this producer change.

## Three ordering contracts, without random substitution

| Contract | Meaning and evidence |
| --- | --- |
| `source_catalog_order_v1` | Preserve the source's complete page/row sequence. It makes no verified chronology or combined-sales claim and does not require creation dates or sold quantities. |
| `bestselling_v1` | Globally sort all source rows by nonnegative integer lifetime `sold_quantity`, descending; numeric ID ascending breaks ties. Original dates are not required. |
| `newest_then_bestselling_v1` | Globally sort by original timezone-qualified creation time descending, then sold quantity descending on exact creation-time ties, then numeric ID ascending. Missing dates or sales remain an explicit blocker. |

The owner's desired chronological composite remains the third contract. The other two are separately named capabilities, not silent substitutes for it. If a customer explicitly asks for newest and chronology is unverified, the bot must not relabel source sequence or sales-only results as verified newest. The selected order stays fixed throughout a continuation and is preserved among semantically eligible results; the bot must not rerank by word overlap.

Code inspection of Mezan's default unfiltered workspace listing found that `listWorkspaceProducts` uses its newest default, `/products-v2/workspace/products` resolves to the creation-order route, and that route preserves the IDs returned by Salla `/products` pages. It reports `live_salla_catalog_order`. This explains the UI's source sequence in code; it is not a new live UI run, deployed identity check, documented original-date order, or proof of the composite sales tie-breaker.

## Current source evidence and the strict-chronology blocker

A read-only authenticated category query returned 40 sale rows with a complete single-page pagination envelope. All 40 included the requested category and an integer sold quantity; all 40 lacked an original creation field. Forty is the source row count, **not** a claim of forty eligible fur garments or forty in-stock products.

The historical v1 `search` action reads `/products?page=1&per_page=5&keyword=...&status=sale`. That action does not accept category or continuation and does not expose category proof. The inspected accepted CSA c71 consumer strictly validates that v1 response, reads at most two details, and reorders candidates. This does not describe the new `search_candidates` action.

Original creation-time provenance blocks strict `newest_then_bestselling_v1`, including the existing `search_page`. It does not block source-sequence mode or sales-only mode when their own evidence requirements pass. These fields cannot substitute for original creation:

| Candidate | Why it is insufficient |
| --- | --- |
| Product V2 `created_at` | Local import/insert time |
| `updated_at`, `source_updated_at`, `last_synced_at` | Update or synchronization time |
| `pinned_date` | Product pin time |
| Numeric product ID | Not a documented chronological clock |
| `salla_catalog_rank` | No production writer or complete generation found |
| Twilight `latest` ordinal | A supported latest listing, but no documented creation-time ties for the required composite sort |
| Webhook receipt time | Time Mezan received an event, not necessarily the original product creation time |

The source-authority wrapper accepts possible source-created fields, but does not prove historical coverage. It wraps only selected normalization paths. No backfill or coverage proof exists in this checkpoint. Do not activate a strict chronological search or label another mode newest/sales ordered on this basis.

## Backward-compatible interface boundary

Retain existing `action=search` and `action=product` and their exact v1 schema. Existing `search_page`, `search_categories` and `product_in_category` contracts also stay unchanged. Do not add fields or more items to the v1 envelope: c71 rejects them. A new consumer and acceptance artifact are necessary.

The preferred semantic discovery request is `search_candidates` on the existing signed catalog path. Its exact fields are:

- `action` set to `search_candidates`;
- `scope` set to `{kind: catalog}` or `{kind: category, category_id: <canonical string>}`;
- `intent` containing a public product need of 2–280 characters and at most 1,024 UTF-8 bytes, without control characters or raw customer data;
- one of the three explicit `order` values;
- opaque `cursor`, or null for a fresh sequence.

The response is `amasi_verified_salla_catalog_candidates_v1`: each candidate wraps the existing 18-field public product projection and current `{id, name}` membership evidence. Explicit hidden categories are omitted; names require explicit active status, otherwise remain null. Missing, empty or entirely hidden category facts become `categories=[]`, without proving that no categories exist; an explicitly chosen category still requires positive membership. The response reports `semantic_match_verified=false`, `semantic_match_required=true` and `paging.semantic_count_verified=false`. `category_verified=true` applies only to an actual validated category boundary. Catalog scope reports null category ID/name and `category_verified=false`. Both repositories must pass paired contract acceptance before adoption.

The new response must distinguish:

- public candidate facts and fresh source read time;
- explicit catalog scope or verified category scope, without claiming semantic verification;
- ranking source and capture time;
- immutable result-set ID and advancing position;
- explicit continuation versus proven exhaustion;
- unavailable/incomplete source or missing ordering evidence.

Five final recommendations are a display contract, not a proof that the first five raw source candidates contain five eligible products. The model evaluates semantic eligibility; the producer does not run a model. The consumer must continue across filtered candidates under a bounded work budget. It must retain eligible but not-yet-displayed candidates when completing a batch partway through a source page; discarding them would skip products. Preserve continuation when the budget is exhausted.

Existing `search_page` remains a strict category/type-key/audience contract and still requires original dates plus sales. Its `type_match_required=true` never claimed a semantic match. `product_in_category` revalidates active category membership and fresh product facts; catalog-scoped discovery may use the existing `product` action for details. `search_categories` is an optional aid, not a prerequisite for a clear request without a matching category name.

## Stable traversal

Collect the full selected catalog/category universe before capturing its sequence or claiming a global local sort. Sorting each provider page independently is invalid. Validate pagination, reject repeats and contradictory totals, and establish the source's terminal page; never interpret a failed or truncated fetch as an empty catalog.

A stable cursor points into a fixed ordered list of IDs. Discovery binds owner/service identity, scope, intent, order, snapshot, position and expiry using HMAC and domain separation. It stores no clear intent. Existing strict-page cursors retain their old binding. Each HTTP read still needs a fresh signed request and nonce. An explicitly chosen category is revalidated before current details. Replaying a cursor preserves the starting position and order, not identical bytes when current prices or availability change.

A fixed ID sequence prevents client-side pagination drift, but does not magically make sequential Salla page reads an atomic database snapshot. Preserve that limitation. Prices and availability must be freshly verified; never refresh timestamps on old values.

The implementation remains bounded: 100 source pages/5,000 rows, 15 seconds per operation, ten fresh detail reads and five returned candidates per page, 64 KiB response, 15-minute snapshot lifetime and 128 fixed slots per owner. Catalog-wide discovery may time out or exceed those source bounds. No live full-catalog performance proof exists. A work-limit error must preserve intent and be explained honestly; it must not expand the scope or become “no more products”.

## Current deliverables

- `scripts/verify_whatsapp_catalog_source.py`: bounded offline source-readiness audit; no provider, database, environment or production mutation.
- `backend/order_engine/whatsapp_catalog_source_readiness.py`: pure audit core used by the CLI and runtime pager; no runtime import of repository scripts.
- `backend/order_engine/whatsapp_catalog_paging.py`: complete source collection, proven global order, authenticated cursors, current category/detail checks and a bounded metadata-only snapshot repository.
- `backend/order_engine/whatsapp_catalog_discovery.py`: optional-category discovery with free product intent, public category evidence and distinct source-sequence, sales-only and strict chronological modes; no model invocation or provider writes.
- `backend/order_engine/whatsapp_catalog_scope.py` and the route integration: category discovery and fresh scoped detail, with old v1 unchanged.
- `scripts/verify_whatsapp_catalog.py`: focused real-module tests with network connections denied; synthetic source and snapshot seams.
- `scripts/verify_whatsapp_catalog_mongo.py`: separate local-only Mongo acceptance, never a production URI.
- `backend/order_engine/test_whatsapp_catalog_source_readiness.py`: synthetic tests of source completeness, category membership, date/sales evidence and global order.
- `SOURCE_EVIDENCE.json`: sanitized evidence from the actual read-only source calls.
- `BOT_HANDOFF.md` and `acceptance_cases.json`: consumer findings and proposed behavioral acceptance cases. These are not executed model/WhatsApp acceptance.
- `STATUS.json`: task continuity and remaining release blockers.

The strict audit reports missing evidence instead of inventing a date. Its `ordering_ready` result is not a universal gate for the two new nonchronological modes. The [previous CI run](https://github.com/AMASI-SA/AMASI-SA/actions/runs/46460796373) passed 86 focused plus five isolated-Mongo tests for `130bc0bd043c425bdefb3248cf62f250b7b308ea`; it is historical evidence, not verification of the added discovery action. Current verification must identify the new source. Passing producer tests does not prove language understanding or certify the full messaging path. Snapshot access follows the selected mode's evidence checks; the existing source adapter may still perform its own OAuth database reads.

## Required next work

1. Verify this discovery revision with source-order and sales-only success, strict-mode missing-date rejection, intent/scope/order cursor binding, existing-contract regressions and isolated-Mongo/remote CI evidence. The previous 91 passes cannot stand in for it.
2. Have the bot conversation adopt the new schema and use meaning plus context to select products. Preserve order, complete displayed-ID history, undisplayed eligible candidates, and a protected five-product/image batch with partial-send recovery and human takeover. Keep separate draft #168 and operator pack #174 intact.
3. Run paired Linux contracts, bounded live-source acceptance and model/native-image acceptance before activation. Include a request with no matching category, arbitrary paraphrases, contextual “more”, wrong-audience/type candidates, direct product URLs and photo matches beyond the first five. All 43 dialogue cases remain proposed and unexecuted; benchmark suggestions are not executed evidence.
4. Establish original-creation provenance and full coverage before enabling strict chronological promises. An authentic `product.created` archive or export can help only with verified original timestamps and coverage. Export-log or receipt time does not qualify. This work is unnecessary for source-sequence or valid sales-only ordering.
5. Use Release Guard v5 for any separately reviewed Mezan source publication; this task creates no lease or release intent. Bot activation remains owned by the other conversation after its current gates.

## Sources

- [Salla List Products](https://docs.salla.dev/5394168e0): documented category/keyword/page parameters; no documented Admin creation sort.
- [Salla Pagination](https://docs.salla.dev/pagination): pagination envelope.
- [Salla Category Details](https://docs.salla.dev/categories/details): documented `GET /categories/{category}` with a single category object. This route was verified in documentation, not exercised against the live store in this task.
- [Salla List Categories](https://docs.salla.dev/categories/list): active/hidden status and category hierarchy.
- [Twilight product API](https://docs.salla.dev/twilight/react/api/modules/product): latest and other source modes, cursor paging.
- [Twilight product data](https://docs.salla.dev/twilight/react/data/product): no documented original creation field.
- [Salla export columns](https://docs.salla.dev/exports/columns): read-only column metadata; not proof of product creation values.
- [Salla product webhook events](https://docs.salla.dev/433805m0): event creation time must not be confused with local receipt time.
- [Current signed catalog route](https://github.com/AMASI-SA/AMASI-SA/blob/38cab85bfa403a5e96939d0b918f2f53f6d07032/backend/order_engine/whatsapp_catalog_route.py).
- [Current source-authority wrapper](https://github.com/AMASI-SA/AMASI-SA/blob/38cab85bfa403a5e96939d0b918f2f53f6d07032/backend/product_v2_source_authority.py).
- [CSA c71 consumer](https://github.com/AMASI-SA/MEZAN-CUSTOMER-SERVICE/blob/c71bb9154161cf44c91ad27695273b7b16afef5d/ai/mezan_catalog.py).
