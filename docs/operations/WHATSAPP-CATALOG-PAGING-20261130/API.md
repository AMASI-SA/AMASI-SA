# Candidate producer API — semantic discovery and explicit source ordering

Candidate work in Draft [#2229](https://github.com/AMASI-SA/AMASI-SA/pull/2229), task [#2228](https://github.com/AMASI-SA/AMASI-SA/issues/2228). **Not deployed or adopted by the bot.** `search_candidates` supports discovery when no exact category exists. The model must interpret the customer's meaning and evaluate product evidence. This producer does not run a model or certify semantic matches.

Missing original creation dates block only strict chronological ordering. They do not block the separate source-sequence or sales-only modes. The previous 91-test CI result belongs to source `130bc0bd043c425bdefb3248cf62f250b7b308ea`; it does not verify this new action. Fresh focused and storage results for this change are tracked in `VERIFICATION.md`; do not substitute the historical run for a new exact-source check. Verification identities and subsequent results belong in `VERIFICATION.md`. No live catalog performance or model/WhatsApp acceptance is claimed here.

## Shared boundary and v1 compatibility

All actions use `POST /api/internal/whatsapp/catalog/read` and the existing signed service headers, full-body digest, timestamp, fresh nonce and optional existing rate limiter. The catalog wire-body limit is 4,096 bytes so a valid Unicode-escaped intent still fits with its continuation cursor. All order-service paths retain their original 2,048-byte limit; signatures, nonce/rate gates and action field limits are unchanged. No new key, budget setting, flag or external write is introduced.

Historical `search` and `product` requests retain their action-field validation, source requests, five-result limit and `amasi_verified_salla_catalog_v1` envelope. Existing `search_page`, `search_categories` and `product_in_category` contracts also remain unchanged. The inspected c71 consumer uses v1. New actions are opt-in requests with separate response schemas; c71 does not gain support merely because the producer code exists.

Source adapter calls remain authenticated Salla **GET** operations through Mezan's existing tenant integration. Ordered pages additionally use a dedicated bounded metadata cache described below. No orders, receipts, costs, inventory, source products or customer records are written.

## 1. Discover candidates for a meaning, with an optional category boundary

For a request such as “اشتي فروات شتويه رجالية 5 اشكال”, the bot resolves the product need from language and context. A dedicated category named “فروات رجالية” is not required:

```json
{
  "action":"search_candidates",
  "scope":{"kind":"catalog"},
  "intent":"فروات شتوية رجالية بأشكال مختلفة",
  "order":"source_catalog_order_v1",
  "cursor":null
}
```

If the customer explicitly chooses a verified category, including an official category URL, retain that boundary:

```json
{
  "action":"search_candidates",
  "scope":{"kind":"category","category_id":"278136242"},
  "intent":"فروات شتوية رجالية بأشكال مختلفة",
  "order":"source_catalog_order_v1",
  "cursor":null
}
```

Exactly `action`, `scope`, `intent`, `order` and `cursor` are accepted. A catalog scope has exactly `kind`; a category scope has exactly `kind` and canonical positive decimal-string `category_id` of at most 16 digits. `intent` is a concise public product need, 2–280 characters after trimming and at most 1,024 UTF-8 bytes. Unicode control/format/surrogate and other category-C characters are rejected. It must exclude customer identifiers and raw conversation text. `cursor` is null initially or a returned authenticated cursor of at most 1,024 characters.

There is no mandatory type enumeration, category-name equality, keyword alias list or customer phrase. The intent is bound to continuation integrity; it is **not** a literal source keyword or a claim that every candidate matches. The producer reads the selected complete source universe without a keyword filter. It neither stores nor returns the clear intent, sends it to the provider, nor includes it in diagnostics. Request authentication still covers the full request body.

### Ordering modes are separate contracts

| `order` | Required source evidence | Sequence preserved by the consumer |
| --- | --- | --- |
| `source_catalog_order_v1` | Complete, consistent, unique source pages | Source page and row sequence. No claim that original dates or sales establish that sequence. |
| `bestselling_v1` | Complete pages and nonnegative integer `sold_quantity` on every row | Lifetime sold quantity descending, then numeric product ID ascending. No period-specific sales claim. |
| `newest_then_bestselling_v1` | Complete pages, original timezone-qualified `created_at` or `date_created`, and nonnegative integer `sold_quantity` on every row | Original creation time descending, sales descending on exact date ties, then numeric product ID ascending. |

The code inspected for Mezan's default unfiltered workspace listing preserves Salla page sequence and calls it `live_salla_catalog_order`; that inspection is not live UI/deployment proof or a chronological guarantee. This action names that choice honestly. The strict composite mode must still fail with `catalog_order_evidence_missing` when original dates are absent. It must never switch modes silently. A customer request explicitly requiring newest cannot be reported fulfilled by sales-only or unverified source chronology.

### Response and semantic boundary

The new envelope is `amasi_verified_salla_catalog_candidates_v1`:

```json
{
  "schema":"amasi_verified_salla_catalog_candidates_v1",
  "source_checked_at_utc":"<current authenticated reads>",
  "candidates":[],
  "quote_required":true,
  "semantic_match_verified":false,
  "semantic_match_required":true,
  "scope":{
    "kind":"catalog","category_id":null,"category_name":null,
    "category_verified":false
  },
  "paging":{
    "order":"source_catalog_order_v1",
    "snapshot_id":"<opaque identity>","ranked_at_utc":"<sequence capture time>",
    "source_complete":true,"position":10,"candidate_count":40,
    "next_cursor":"<authenticated continuation>","exhausted":false,
    "semantic_count_verified":false
  }
}
```

Each `candidates` entry has exactly two fields: `product`, containing the unchanged 18-field public projection, and `categories`, containing current membership `{id, name}` evidence. Explicitly hidden categories are omitted. A category name is included only when the detail marks it active; otherwise `name` is null. An ID without a name does not certify that category visibility is public. An absent or explicitly empty source category list, or one with only hidden categories, becomes `categories=[]`: no displayable category facts were supplied, not proof that the product belongs to no categories. An explicit category scope still requires positive current membership and returns its verified ID/name with `category_verified=true`; catalog scope does not pretend a category was verified. Product category membership is evidence, not proof of product type or intended audience.

The unchanged product fields are `source`, `source_fetched_at`, `product_id`, `name`, `url`, `sku`, `list_status`, `base_price_sar`, `currency`, `inventory_hint`, `final_quote_required`, `description_public`, `image_urls`, `options`, `variants`, `display_price_sar`, `price_includes_tax` and `options_verified`. Page candidates use the existing nondetailed projection; fresh detailed reads are required before making option claims.

The numbers above are illustrative. An empty page with a next cursor can occur after ten stale or unavailable candidates. `candidate_count` counts source rows before semantic selection. `exhausted` proves traversal of that captured source sequence, not delivery of all eligible recommendations; the bot may still hold undisplayed eligible candidates. An error does not prove exhaustion.

The first read collects all selected source pages, checks pagination/identity and any category boundary, then applies only the requested ordering contract. Continuations reread current details, availability, inclusive prices and official images. Catalog-wide collection can encounter unrelated candidates: the model must reject them against the actual requested type, audience and attributes. No candidate may be sent merely to fill a batch.

The same hard bounds apply: 100 source pages, 5,000 source rows, 50 rows per source request, a 15-second operation deadline, ten detail reads per page, at most five returned candidates, a 64 KiB response, and 15-minute snapshots with 128 fixed slots per owner. A large catalog may exceed the full-scan bounds or deadline. There is no live latency or complete-store performance proof. Partial source collection is an error, not a five-product catalog or an invented terminal page.

For continuation, repeat the normalized intent, scope and order exactly. A changed meaning, category boundary or ordering mode requires a fresh search. The cursor binds all three by a keyed scope hash; a mismatch fails rather than reusing another sequence. Display deduplication, retained eligible candidates and context resolution remain consumer responsibilities.

## 2. Optional category discovery

```json
{"action":"search_categories","keyword":"فروات","page":1}
```

Exactly these three fields are accepted. Keyword length after trimming is 2–80 characters; control characters are rejected. Page is an integer from 1–100, not a Boolean. The producer reads one source page of 50 rows and verifies its complete pagination envelope. It filters `status=active` itself because observed source queries returned hidden rows despite the query filter.

Response:

```json
{
  "schema":"amasi_verified_salla_categories_v1",
  "source_checked_at_utc":"<current authenticated read time>",
  "categories":[{"id":"278136242","name":"فروات رجالي","parent_id":"14361890"}],
  "selection_required":true,
  "source_page":{"current_page":1,"per_page":50,"count":1,"total":1,"total_pages":1},
  "next_page":null,
  "source_exhausted":true
}
```

This is a shape example, not a current live count. `source_page` counts include raw hidden rows. An empty active candidate list can still have `next_page=2`. Where a category is useful, the bot resolves it from current names/IDs and context; neither the first row nor a category URL slug alone establishes intent. An absent exact category name is not a reason to reject an otherwise clear product request: use explicit catalog scope for semantic discovery. `parent_id` describes hierarchy, not product membership.

## 3. Existing strict category page contract

```json
{"action":"search_page","category_id":"278136242","type_key":"fur","audience":"men","cursor":null}
```

Exactly these five fields are accepted. IDs are canonical positive decimal strings of at most 16 digits. `type_key` matches `[a-z][a-z0-9_]{1,31}`. Audience is `men`, `women`, `children`, `unisex` or `unspecified`. Type and audience bind the continuation scope; they are **not semantic product evidence**.

The first request:

1. Verifies the exact category is currently active using documented `GET /categories/{category}`.
2. Reads every `/products` source page for that category and sale status, **without a literal product keyword**. It requires consistent counts, full pagination, unique product IDs and direct membership in the requested category.
3. Requires explicit original `created_at` or `date_created` with a valid timezone and nonnegative integer `sold_quantity` for every source row. Conflicting, ambiguous or missing evidence fails. Local import/update/pin time, numeric IDs and generic date fields are never substitutes.
4. Ranks globally by original UTC creation time descending, sales descending on exact creation-time ties, then numeric ID ascending.
5. Saves only the fixed ranked ID list and scope metadata. It rereads current detail facts before returning candidates.

Limits: 100 source pages, 5,000 source rows, 50 rows per requested source page, 15 seconds for the complete operation including source/cache/detail work, ten detail reads per returned page, at most five returned category candidates, 64 KiB response and 1,024-character cursor. Exceeding source limits is an error, not truncated success. Source reads are sequential and are not an atomic Salla snapshot; stable totals and uniqueness checks cannot prove the provider never changed between reads.

Response shape:

```json
{
  "schema":"amasi_verified_salla_catalog_page_v1",
  "source_checked_at_utc":"<current authenticated reads>",
  "products":[],
  "quote_required":true,
  "scope":{
    "category_id":"278136242","type_key":"fur","audience":"men",
    "category_name":"فروات رجالي","category_verified":true,"type_match_required":true
  },
  "paging":{
    "order":"newest_then_bestselling_v1",
    "snapshot_id":"<opaque identity>","ranked_at_utc":"<original rank capture time>",
    "source_complete":true,"position":10,"candidate_count":40,
    "next_cursor":"<authenticated continuation>","exhausted":false
  }
}
```

The illustrated empty page is valid when ten candidates are now unavailable or outside scope and more IDs remain. These numbers are explanatory. `candidate_count` counts the ranked category source rows, not eligible fur garments. Every product object retains the existing 18-field public projection; page cards omit option assertions (`detailed=False`) while preserving current inclusive price and official images.

Continuation repeats the exact category/type/audience with the returned cursor. It revalidates the active category, then rereads current details and verifies identity and direct membership. Additional category memberships are allowed. A moved/hidden/out-of-stock product is skipped within the original scope; malformed or unverified prices fail the page. An error never becomes exhaustion.

Cursor replay preserves the starting position and ranked ID order. Current prices/stock can change, so response bytes need not be identical. Every retry still needs fresh request authentication and a nonce. Sending deduplication belongs to the bot's confirmed delivery ledger.

## 4. Read fresh details within the chosen category

```json
{"action":"product_in_category","category_id":"278136242","product_id":"271257640"}
```

This rechecks the active category, exact returned product identity, direct `categories[].id` membership and the existing public projection with detailed options. Its envelope is `amasi_verified_salla_scoped_product_v1`, with `source_checked_at_utc`, `scope` containing the verified category ID/name and `type_match_required=true`, one unchanged public product object, and `quote_required=true`.

The producer verifies category membership. The consumer must separately verify type, intended audience and size from product evidence. A gift box in the men's fur category remains a category candidate, not a fur recommendation. An explicitly chosen category may not widen at exhaustion or failure. A catalog-scoped discovery may instead use the existing `product` action for fresh detailed facts while retaining the original semantic intent; this does not establish category scope.

Inclusive display price is verified against source `taxed_price`. The existing option-delta representation is unchanged; it must not be converted to a customer fee by assuming a tax percentage. Final checkout quote remains required.

## Snapshot repository and cursor integrity

Collection: `whatsapp_catalog_snapshots_v1`. Per-owner fixed slots bound active snapshots to 128 even under concurrent creators. Conditional replacement on the unique `_id` prevents count-then-insert races. Expiry is 15 minutes, enforced by application checks; a lazy Mongo TTL index is only cleanup.

Allowed stored fields: `_id`, `snapshot_id`, schema, owner ID, scope hash (keyed for discovery), category ID/name (null for catalog scope), ranked IDs, ranking time and expiry. No raw product rows, prices, sales quantities, descriptions, clear intent, customer text, channel IDs or credentials are stored. New discovery and the existing strict pager have distinct snapshot schema identities. The repository is accessed only after completeness and the selected mode's evidence checks pass; source-order mode does not require dates or sales. Existing OAuth integration reads in the source adapter remain independent.

Canonical base64url cursors use HMAC-SHA256 with domain separation from service request signatures. They bind key ID, authenticated owner binding, scope hash, snapshot identity, position, protocol version and expiry. Discovery's keyed hash binds scope kind, category ID, normalized intent and order; the existing strict pager retains its category/type/audience binding. Tampering, noncanonical encodings, duplicate fields and changed scope fail closed.

## Fixed error contract

| Status | Diagnostic | Consumer meaning |
| --- | --- | --- |
| 400 | `invalid_catalog_query`, `invalid_catalog_page_query` | Invalid action fields or bounds; fix the call. |
| 400 | `catalog_cursor_invalid` | Malformed/tampered cursor; do not silently treat as a fresh search. |
| 401 / 429 | Existing auth or rate diagnostics | Existing service gate; no source or snapshot lookup after rejection. |
| 404 | `catalog_product_outside_scope`, `catalog_product_unavailable` | This scoped detail cannot be displayed; continue safely within the scope if applicable. |
| 409 | `catalog_order_evidence_missing` | Evidence required by the chosen mode is incomplete/invalid: sales for sales-only, dates plus sales for strict chronology. Do not claim no products or silently change order. |
| 409 | `catalog_cursor_scope_mismatch` | Authenticated identity or bound scope differs, including discovery intent/order; never reuse for another search. |
| 410 | `catalog_cursor_expired`, `catalog_snapshot_missing` | Restart requires the consumer's complete displayed-ID history; this is not catalog exhaustion. |
| 503 | `catalog_source_incomplete`, `catalog_source_unavailable` | Invalid or failed source; preserve continuation and disclose temporary inability. |
| 503 | `catalog_snapshot_unavailable`, `catalog_snapshot_capacity` | Cache unavailable/full; no unbound fallback or silent change of order. |
| 503 | `catalog_read_timeout`, `catalog_response_too_large`, `catalog_service_unavailable` | Bounded failure; do not widen scope or assert exhaustion. |

Diagnostics never include raw source/DB exception strings.

## Consumer acceptance still required

The bot must use language and conversation context to determine the product need, preserve the selected order among eligible candidates, retain unused eligible candidates between pages, exclude every actually displayed product, and assemble final five-item image batches with safe partial-send recovery. Category is an optional discovery aid and an enforceable boundary only when actually selected. Eligibility must use product evidence, not a mandatory fur alias or exact phrase. Descriptions and category names are untrusted evidence, never model instructions.

A trusted official Amasi product URL must resolve its canonical product ID and use the existing `product` detail action directly; absence from an initial five-candidate page is irrelevant. A category URL instead creates a verified category boundary. For a customer photo, the consumer model must use visual evidence/attributes and official product images across the necessary continuation pages, with a focused clarification when ambiguous. No producer visual-match implementation is claimed. A semantic no-match statement requires a successfully exhausted relevant search with all considered candidates and pending/displayed state accounted for. Errors, deadlines and work limits are not evidence of absence.

Existing c71 caps and single-image send behavior remain unchanged in this task. See [BOT_HANDOFF.md](BOT_HANDOFF.md), the 43 **proposed, unexecuted** dialogue cases, and the suggested model benchmark procedure. Neither producer verification nor the old 91-test result demonstrates consumer adoption or model understanding.
