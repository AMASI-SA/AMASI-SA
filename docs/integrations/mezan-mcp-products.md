# Product management in the existing Mezan ChatGPT app

The product extension uses the existing `/api/ai/mcp` resource and the same
Mezan/Salla catalogue. It does not create a second app or another product
database. Native creation, content and media drafts remain visible to the
Mezan workflows. Completed provider option/variant changes refresh the affected
Mezan product projection without replacing its costs or inventory records.

## Observable behavior

| Tool | Behavior |
| --- | --- |
| `mezan_products_capabilities` | Supported fields, units, connection state and effective write availability |
| `mezan_search_products` | Literal name/SKU/barcode/ID search, hidden/status and category filters, bounded pagination |
| `mezan_get_product` | Stored or live title, description, prices, weight, media, options, conditional fields and IDs |
| `mezan_product_categories` | A page of current Salla categories and children |
| `mezan_product_variants` | A page of live SKU variants, prices, weights and option-value identities |
| `mezan_product_offers` | Existing special offers or one offer's configuration |
| `mezan_product_preview` | Strictly typed immutable proposal plus native draft; no Salla mutation |
| `mezan_product_option_values_preview` | Simple option-value replacement preview: product ID, option ID and ordered value-name list; no Salla mutation |
| `mezan_product_option_manage_preview` | Create, edit or delete a choice option on an existing product through a safe flat preview, followed by optional separate execute |
| `mezan_product_execute` | Execute the exact requested/approved proposal once and verify its result |
| `mezan_product_proposal` | Read the proposal, its effects, native blockers and current outcome |
| `mezan_product_reconcile` | Read provider evidence and repair only a missing local projection; never resend the provider mutation |

Creation supports title, SKU, description, subtitle, price, sale price/dates,
shipping weight in kilograms, category IDs, HTTPS images, optional GTIN,
SEO title/description, explicit hidden/visible status, size choices, text fields,
conditional gift fields and the existing fulfillment policy. Existing product
edits also support gram-to-kilogram conversion and documented brand ID mapping.

Existing options use dedicated typed create/update/delete operations. Existing
variants use their dedicated update endpoint for SKU, barcode, price, sale
price, weight, MPN and GTIN. Option updates that replace values disclose that
effect in the proposal; images must belong to the selected product.

### Add, edit and delete option choices on an existing product

The recommended public tool is `mezan_product_option_manage_preview` for new or
existing Salla/Mezan product IDs. Always read the current product with
`mezan_get_product(source="salla")`; use the precise live `option_id` for
updates/deletions. Do not use existing option names as identifiers.

**Add an option** (e.g. gift packaging):
```json
{"mode":"create","product_id":"458846001","option_name":"تغليف هدية",
 "required":false,"value_names":["بدون تغليف","بكج هدية"],
 "idempotency_key":"amasi_option_add_unique_v1"}
```

**Edit an option** (rename only, preserving values):
```json
{"mode":"update","product_id":"458846001","option_id":"2089044645",
 "option_name":"مقاس الطفل","idempotency_key":"amasi_option_rename_unique_v1"}
```

**Edit values** (full replacement; *not* an append):
```json
{"mode":"update","product_id":"458846001","option_id":"2089044645",
 "value_names":["6-9 أشهر","9-12 شهرًا","سنة","سنتان","12 سنة"],
 "idempotency_key":"amasi_option_sizes_unique_v1"}
```

**Delete an option** (may delete associated physical-product variants):
```json
{"mode":"delete","product_id":"458846001","option_id":"2089044645",
 "idempotency_key":"amasi_option_delete_unique_v1"}
```

On service/customizable products, pass optional `value_prices` as a
same-length numeric array alongside `value_names` to add a charge for each
choice. On physical products, Salla regenerates variants for new option
values and requires pricing through the *variant* path instead; the Mezan
native preflight blocks direct paid physical options. Always review existing
values/prices and the proposal's `effects` before a replacement or delete.
An omitted value list does not remove existing values; a specified list
replaces them and may change option-value IDs. All operations go through
Mezan's existing owner-scoped proposal fingerprint, provider preflight and
separate `mezan_product_execute` (never assume preview is publication).
The flat interface supports choice labels/required status and optional
service choice prices, **not** free-text entry fields or arbitrary option
config. The advanced native provider operation remains available for
supported conditional/image/color option settings.

### Editing an existing option's value names from ChatGPT

Read the exact Salla product/option IDs using `mezan_get_product(source="salla")`.
Use the flat `mezan_product_option_values_preview` tool rather than inventing
nested provider fields:

```json
{
  "product_id": "458846001",
  "option_id": "2089044645",
  "value_names": ["6–9 أشهر", "سنة", "سنتان", "3 سنوات", "12 سنة"],
  "idempotency_key": "size_preview_458846001_v1"
}
```

`value_names` is the **complete ordered replacement list**, not an append.
The tool rejects empty or duplicate names; it never changes the product during
preview. Its native operation is the existing, fully validated
`option_update`, which checks owner/product/option identity, fingerprints the
existing state, saves an immutable idempotent proposal, and reports
`effects.replaces_option_values=true`. New values have no extra fee or default
selection, and existing option-value IDs may be replaced. If the existing
values charge extra fees, read and review them before choosing replacement.
Only the separately requested `mezan_product_execute` publishes an approved
proposal. Do not execute a stale draft.

The advanced alternative remains `mezan_product_preview` with
`action="provider"` and an `operation` object containing
`kind="option_update"`, `product_id`, `option_id` and nested
`changes.values=[{"name":"..."}]`. For `action="provider"`, do **not** pass
a duplicate top-level `product_id`: the complete product identity belongs
inside `operation`. Do not use `type` in place of `kind`.

Scheduled product sale pricing and special offers are distinct. Special-offer
create/update/status operations currently support the documented product
`buy_x_get_y` percentage shape, including 100% gifts. Cart, tiered and other
offer types are not advertised. This is product administration; it does not
prove customer/cart eligibility or automatic application at checkout.

## Request flow and authorization

1. Read/search the product and capabilities. Use `source=salla` for a fresh
   provider view before planning a change. Saved catalogue data is explicitly
   labeled with its source and freshness.
2. Call preview with a new idempotency key and the complete requested change.
   A repeated identical request returns the same proposal. Changing a request
   while reusing its key fails. A blocked native draft has no execution digest.
3. Preserve the exact proposal ID and confirmation digest. Execute only within
   the user's existing request/approval. A new approval prompt is unnecessary
   when the user's instruction already authorizes the precise planned change.
4. Report the actual outcome: `completed` and `verified=true`, unknown,
   unverified, or a pending local projection. Never label a saved draft as a
   published product or retry an uncertain mutation under another key.

Each request verifies OAuth scope, explicit issuer/subject/store binding and a
fresh active owner record. The owner is not supplied by tool arguments. This
release exposes owner product administration; it does not confer new staff
permissions. Original diagnostic tools remain read-only, and Google and finance
tools retain their own scope/binding contracts.

Execution uses an immutable request fingerprint, native draft identity,
before-state fingerprint, expiry, proposal CAS and a durable per-product fence.
Native content, media and provider option/variant actions share the product
fence. Created provider IDs are recorded before subsequent network reads.
Unknown creation results are never rediscovered by fuzzy product/offer names.

If a publisher process is interrupted while the proposal is `executing`,
reconciliation may record read-only observations. It does not infer that the
publisher stopped from elapsed time, release its fence automatically, or
repeat a mutation. An operator must establish that the original execution is
terminal before resolving such an interrupted execution.

## Preserved boundaries and explicit limits

- Existing native inventory/fulfillment rules remain authoritative. Product
  creation does not record stock receipts. Stock quantities and accounting cost
  writes are rejected by the MCP product input contract.
- Salla physical-product paid options require updates to the generated SKU
  variants. Native create previews expose that blocker. The app must not
  silently change a physical product to `service` merely to bypass it.
- Existing service/customized-product option additions use the native supported
  option-price workflow, including gift wrapping and text fields.
- Creation accepts up to 20 HTTPS images; the current native media editor
  accepts 1–10 images with exactly one main image. Image URLs are data, not an
  arbitrary outbound HTTP endpoint. Private/credential-bearing image URLs are
  rejected at the MCP boundary.
- Embedded product variants can be partial. The separate variant reader exposes
  pagination rather than claiming that an embedded array is the full collection.
- Responses preserve nested option structures and numeric-looking identifiers.
  Oversize responses fail explicitly instead of silently truncating options.
- Provider-only success with a failed Mezan projection remains
  `local_projection_pending`. Reconciliation performs only GET/readback and the
  bounded local projection; no second provider write is sent.

## Activation in the existing connection

The extension is off by default. Deploy through the repository's normal v5
release process; this source change does not itself publish or modify the
production connection.

Register and consent these scopes on the existing OAuth resource:

```text
mezan:read
mezan:products:read
mezan:products:write
```

Read tools require the base/read scopes. Preview, execute and reconciliation
also require the write scope because they save local state or publish a change.
The server advertises precise effects and OAuth requirements per tool. A token
missing product scopes receives the product-specific OAuth challenge.

Enable the matching deployment settings after the reviewed release is deployed:

```text
MEZAN_MCP_PRODUCTS_READ_ENABLED=true
MEZAN_MCP_PRODUCTS_WRITE_ENABLED=true
```

Extend the exact verified actor record in `mezan_mcp_actor_bindings_v1` with
`products_read_enabled: true` and `products_write_enabled: true`, preserving
its existing issuer, subject, owner and unrelated permissions. Alternatively,
the existing owner-only deployment-configuration pattern is supported through
`MEZAN_MCP_PRODUCTS_OWNER_BINDING` with exactly these keys:

```json
{
  "schema_version": 1,
  "issuer": "<exact configured issuer>",
  "subject": "<verified OAuth subject>",
  "tenant_id": "<verified Mezan owner ID>",
  "actor_id": "<the same verified Mezan owner ID>",
  "enabled": true,
  "products_read_enabled": true,
  "products_write_enabled": true
}
```

Real identity configuration belongs in the deployment secret/configuration
manager, never in Git or chat. A stored record, including revocation or missing
product permission, takes precedence over an environment mapping. A mapping
cannot be manufactured from an email, caller-supplied role or tool argument.

The existing Salla integration must separately have `products.read_write` for
product writes, the category read scope for category listing, and
`specialoffers.read_write` for special-offer writes. OAuth product permission
does not broaden the Salla connection's granted scopes. Renew the relevant
connection consent when required, then refresh the existing ChatGPT app's tool
catalogue; do not create a duplicate app.

## Verification

Run the product boundary job in `.github/workflows/mezan-mcp-gateway-tests.yml`.
Tests exercise the authenticated MCP transport, real native product workflows,
typed provider endpoints and adversarial authorization/idempotency cases. Only
the Salla network boundary is simulated; no store products are created by CI.

The separate deployment verifier is read-only:

```bash
python scripts/verify_mezan_mcp_products.py \
  https://mezansalla.com/api/ai/mcp --write-catalog
```

It reads `MEZAN_MCP_BEARER_TOKEN` only from its environment, does not print it or
product data, and never calls preview/execute/reconcile. Use `--product-id` for
an explicitly selected real product read. Passing public descriptor checks is
not evidence of a live write grant or successful publication. Final acceptance
requires renewed owner consent, intended-host discovery and a specifically
authorized real change with readback.

## Provider references

- https://docs.salla.dev/product/create-product
- https://docs.salla.dev/product/update-product
- https://docs.salla.dev/product-options/create
- https://docs.salla.dev/product-options/update
- https://docs.salla.dev/product-variants/update
- https://docs.salla.dev/special-offer/create
- https://docs.salla.dev/special-offer/update
- https://docs.salla.dev/special-offer/change-offer-status

## ChatGPT conversation image attachments (new capability)

The existing Mezan MCP app exposes two additive file tools when product writes
are enabled:

- `mezan_product_upload_file_image` accepts one top-level `file` parameter
  declared under `_meta["openai/fileParams"]`. ChatGPT injects a short-lived,
  signed download URL and file ID for an uploaded or library-selected photo.
  The MCP service validates the issuer-linked owner, Salla `products.read_write`
  scope and live product ID, then streams up to 5 MiB of JPEG, PNG or WebP
  bytes from a trusted ChatGPT file host and sends the photo as multipart
  directly to Salla's `POST /products/{id}/images` endpoint.
- `mezan_product_file_image_receipt` performs a read-only Salla image-ID
  check for an earlier upload. It does not retransmit the photo. The upload
  stores a durable owner-scoped, idempotency-keyed receipt and never logs the
  signed download URL or the downloaded bytes.

Upload only the file by default: omit `is_main`, `sort`, and `alt`. They
are sent only when explicitly supplied; an explicit sort must be 1–10.
Salla selects its own default gallery metadata when these fields are absent.
Use a stable distinct
idempotency key for each file. Unknown upload results must not be retried with
a new key because the provider could already have created the image. An exact
receipt is the source of truth. The tool never edits prices, inventory or
accounting costs, and it cannot delete/reorder existing photos.

This extends, rather than replaces, the existing public HTTPS image URL
flow in `mezan_product_preview(action="media")` and the native Product V2
media approval workflow. There is no requirement to publish product photos on
a third-party public host or create a second ChatGPT/Mezan app.

Security: only signed HTTPS ChatGPT file-host URLs are downloaded; no redirects,
embedded credentials, custom ports, local/private IP addresses, unbounded
media, or unverified file signatures are allowed. Permitted server-owned exact host origins are `files.oaiusercontent.com`,
`files.openai.com`, `api.openai.com` and
`sdmntprindiasocentral.oaiusercontent.com`, the exact ChatGPT Work attachment
origin observed through the production connector. Deployments can add a separately
verified **exact** hostname through `MEZAN_MCP_CHATGPT_FILE_HOSTS`.
All HTTP requests reconstruct their HTTPS authority from the server-side
allowlist; URL-provided hosts never become network targets and redirects
remain disabled. Do not broadly wildcard cloud-hosted URLs.

If an authorized upload returns `products_mcp_chatgpt_file_host_not_allowed`,
inspect the corresponding `mezan_product_image_file_host_rejected` event in
the server audit log. The event records only a valid DNS hostname. Treat
that hostname as unverified input. Confirm it belongs to the ChatGPT file
delivery service before configuring the exact hostname. Keep unknown
origins blocked.

Deployment requirements: deploy the reviewed release, then refresh tools in
the EXISTING Mezan ChatGPT connection. The already consented
`mezan:products:read` and `mezan:products:write` grants suffice. Acceptance
requires seeing the new tool in ChatGPT and uploading a test image with a
verified image ID, Salla CDN URL and product readback.

### Recoverable image upload outcomes

The attachment tool uses a bounded three-attempt retry loop **only** when
HTTPX reports connection establishment or pool acquisition failure before the
product POST is transmitted. The durable receipt records total provider
attempts, a sanitized failure stage/code and a numeric provider HTTP status
when available. It never returns or logs the exception text, signed
attachment URL or response body.

- `completed` and `verified=true`: the exact image is present in the provider gallery.
- `not_sent` and `safe_to_retry=true`: all attempts failed before transmission.
  Resubmit the identical attachment, metadata and **same idempotency key**;
  the receipt checks exact file identity and bytes and atomically claims the
  next attempt. Do not change the key.
- `unknown` with `safe_to_retry=false`: a request may have arrived (HTTP rejection,
  read/write failure, missing response ID). Do not resubmit. The read-only
  receipt check can recover a unique new image ID only if its original bytes
  match the recorded SHA-256 from the upload. This bounded check uses the
  exact authenticated Salla gallery and the pinned `https://cdn.salla.sa`
  origin without redirects. Changed/transformed images, multiple new IDs,
  legacy receipts without a before snapshot or an empty gallery are
  inconclusive; no repeat provider write occurs.
- `unverified` with a known image ID: check the receipt; never post again.
- An interrupted `executing` receipt also remains non-retryable.

The initial provider image-ID snapshot and persisted receipt fence prevent
reconciliation from attributing a previously existing image or replaying an
ambiguous operation. A different key for the same owner/product and exact file
hash is also blocked while a prior receipt is unresolved. This is a check of
prior recorded requests, not a cross-key concurrency guarantee; retain the
original key. HTTP 422 is labeled `provider_validation_rejected` for new
receipts but remains unknown/non-retryable until verified. Old receipts remain
readable and fenced; legacy proven-not-sent requests retain their original
valid metadata and zero sort is rejected before any provider write.

### Customer product link for sharing or advertising

Use `mezan_get_product(product_id="...", source="salla")`. Its additive
`storefront` summary returns the provider's exact public HTTPS
`product_url` (customer URL, never the admin link), `provider_status`,
`status_is_live`, `has_images` and `ready_to_share`. The latter is true only
for a live `sale` product with a valid URL and an image gallery. Hidden,
out-of-stock, cached or incomplete products are not considered ready.
This metadata is based on provider readback, not a public HTTP page probe,
stock guarantee, ad-policy review or ad-platform approval.
