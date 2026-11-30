# Candidate producer API — category discovery, scoped details and ordered pages

Implemented in Draft [#2229](https://github.com/AMASI-SA/AMASI-SA/pull/2229), task [#2228](https://github.com/AMASI-SA/AMASI-SA/issues/2228). **Not deployed or adopted by the bot.** The real observed source lacks original creation dates, so ordered paging currently has an explicit evidence blocker. Synthetic passing tests are not live catalog acceptance.

## Shared boundary and v1 compatibility

All actions use `POST /api/internal/whatsapp/catalog/read` and the existing signed service headers, full-body digest, timestamp, fresh nonce and optional existing rate limiter. Body limit remains 2,048 bytes. No new key, budget setting, flag or external write is introduced.

Historical `search` and `product` requests retain their exact validation, source requests, five-result limit and `amasi_verified_salla_catalog_v1` envelope. The existing c71 consumer continues to use them. New actions are opt-in requests with separate response schemas; c71 does not gain support merely because the producer code exists.

Source adapter calls remain authenticated Salla **GET** operations through Mezan's existing tenant integration. Ordered pages additionally use a dedicated bounded metadata cache described below. No orders, receipts, costs, inventory, source products or customer records are written.

## 1. Resolve the intended category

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

This is a shape example, not a current live count. `source_page` counts include raw hidden rows. An empty active candidate list can still have `next_page=2`. The bot must resolve the user's category from these current names/IDs and context; neither the first row nor a category URL slug alone establishes intent. `parent_id` describes hierarchy, not product membership.

## 2. Start or continue the ordered category universe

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

## 3. Read fresh details within the chosen category

```json
{"action":"product_in_category","category_id":"278136242","product_id":"271257640"}
```

This rechecks the active category, exact returned product identity, direct `categories[].id` membership and the existing public projection with detailed options. Its envelope is `amasi_verified_salla_scoped_product_v1`, with `source_checked_at_utc`, `scope` containing the verified category ID/name and `type_match_required=true`, one unchanged public product object, and `quote_required=true`.

The producer verifies category membership. The consumer must separately verify type, intended audience and size from product evidence. A gift box in the men's fur category remains a category candidate, not a fur recommendation. No cross-category fallback is allowed at exhaustion or failure.

Inclusive display price is verified against source `taxed_price`. The existing option-delta representation is unchanged; it must not be converted to a customer fee by assuming a tax percentage. Final checkout quote remains required.

## Snapshot repository and cursor integrity

Collection: `whatsapp_catalog_snapshots_v1`. Per-owner fixed slots bound active snapshots to 128 even under concurrent creators. Conditional replacement on the unique `_id` prevents count-then-insert races. Expiry is 15 minutes, enforced by application checks; a lazy Mongo TTL index is only cleanup.

Allowed stored fields: `_id`, `snapshot_id`, schema, owner ID, scope hash, category ID/name, ranked IDs, ranking time and expiry. No raw product rows, prices, sales quantities, descriptions, customer text, channel IDs or credentials are stored. The snapshot repository is accessed only after ordering evidence passes; existing OAuth integration reads in the source adapter remain independent.

Canonical base64url cursors use HMAC-SHA256 with domain separation from service request signatures. They bind key ID, authenticated owner binding, category/type/audience hash, snapshot identity, position, protocol version and expiry. Tampering, noncanonical encodings, duplicate fields and changed scope fail closed.

## Fixed error contract

| Status | Diagnostic | Consumer meaning |
| --- | --- | --- |
| 400 | `invalid_catalog_query`, `invalid_catalog_page_query` | Invalid action fields or bounds; fix the call. |
| 400 | `catalog_cursor_invalid` | Malformed/tampered cursor; do not silently treat as a fresh search. |
| 401 / 429 | Existing auth or rate diagnostics | Existing service gate; no source or snapshot lookup after rejection. |
| 404 | `catalog_product_outside_scope`, `catalog_product_unavailable` | This scoped detail cannot be displayed; continue safely within the scope if applicable. |
| 409 | `catalog_order_evidence_missing` | Original creation or sales evidence is incomplete/invalid. Do not claim newest order or no products. |
| 409 | `catalog_cursor_scope_mismatch` | Owner/key/category/type/audience differs; never reuse for another scope. |
| 410 | `catalog_cursor_expired`, `catalog_snapshot_missing` | Restart requires the consumer's complete displayed-ID history; this is not catalog exhaustion. |
| 503 | `catalog_source_incomplete`, `catalog_source_unavailable` | Invalid or failed source; preserve continuation and disclose temporary inability. |
| 503 | `catalog_snapshot_unavailable`, `catalog_snapshot_capacity` | Cache unavailable/full; no source-order fallback. |
| 503 | `catalog_read_timeout`, `catalog_response_too_large`, `catalog_service_unavailable` | Bounded failure; do not widen scope or assert exhaustion. |

Diagnostics never include raw source/DB exception strings.

## Consumer acceptance still required

The bot must preserve this order, apply semantic category/type/audience eligibility, retain unused eligible candidates between pages, exclude every actually displayed product, and assemble final five-item image batches with safe partial-send recovery. Existing c71 caps and single-image send behavior remain unchanged in this task. See [BOT_HANDOFF.md](BOT_HANDOFF.md) and the 35 **proposed, unexecuted** dialogue cases.
