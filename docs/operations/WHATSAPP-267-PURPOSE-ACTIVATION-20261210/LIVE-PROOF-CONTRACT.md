# #267 — minimal production purpose-pair proof

Scope: read-only contract research for deployment M
`3de3df2dc2f4f524bcde1ec43cf44c2e3e712e10` / accepted source A3
`63fc1ab62ca7dbb553ef0c822673f09e178fcfb1`. No Live request, credential access,
publication, service action or business mutation was performed by this review.

## Smallest useful proof

There is no dedicated signed readiness endpoint for sales handoff. Both scoped
POST endpoints can nevertheless prove authentication with the exact two ASCII
bytes `{}` as an intentionally invalid business payload. This cannot create a
handoff, order or financial record under the pinned source.

These requests are **not literally free of all writes**. Successful HMAC
authentication reserves a hashed nonce in `wa_order_stage_nonces_v1` (601-second
TTL). The sales request also increments `wa_assistant_rate_limit_v1` (per-minute
bucket, 180-second TTL). Neither is a handoff/order/financial write. The product
invalid-body probe stops before its rate counter and cache read.

| Probe | Expected exact acceptance | What it establishes |
|---|---|---|
| Product purpose: signed POST `{}` to `/api/internal/whatsapp/product-commercial/read` | HTTP200; JSON with exactly `schema`, `request_digest`, `as_of`, `status`, `products`; schema=`whatsapp_product_commercial_advisory_v1`; matching SHA256 of raw `{}`; timezone-aware fresh `as_of`; status=`unavailable`; products=`[]`; JSON MIME and `Cache-Control:no-store` | New product key/ID is accepted by the mounted scoped route. No product observation or data readiness is established. |
| Sales purpose: signed POST `{}` to `/api/internal/whatsapp/sales-handoffs/record` | HTTP400; JSON exactly `{"detail":{"code":"invalid_sales_handoff"}}`; JSON MIME and `Cache-Control:no-store` | Authentication and rate gate passed, then the pure handoff parser rejected before index inspection, any handoff DB access or insert. |
| Negative control for each route: same `{}` with fresh nonce and intentionally invalid64-hex signature | HTTP401 and no-store. Product body `{"detail":"service_unauthorized"}`; sales body `{"detail":{"code":"service_unauthorized"}}` | The observed success is credential-dependent. Invalid signatures stop before nonce/rate writes. |

Use at most these four scoped requests, each once. Every request gets a fresh
nonce; do not automatically retry a timeout. The two positive results establish
route/key pairing only. A timeout, redirect, HTML, wrong error code, unexpected
field, schema mismatch or response-size breach is not proof.

Prefer originating the signed proof on the real OVH host using its existing
root-protected source files. A Mezan-side signed check can prove the Live peer
accepts the transferred value, but does not independently prove OVH source-file
readback or the bot's loaded credentials. Final worker readback remains separate.

## Exact request authentication

Origin is fixed `https://mezansalla.com`; method POST; no query parameters.
Use normal TLS certificate validation, no redirect, no ambient proxy, a bounded
timeout and bounded response read. The reviewed existing product checker uses
10 seconds and32768 bytes. No raw response, signature, nonce, key ID, owner ID,
key bytes or environment values should enter diagnostics.

Headers: `Content-Type: application/json`, `Accept: application/json`,
`Cache-Control: no-store`, `x-amasi-timestamp`, `x-amasi-nonce`,
`x-amasi-key-id`, `x-amasi-signature`.

Signature is lowercase hexadecimal HMAC-SHA256 over these ASCII fields joined
with a single LF and no trailing LF:

1. `POST`
2. exact path from the table
3. Unix-second timestamp as10 or11 decimal digits
4. nonce matching `[A-Za-z0-9_-]{22,96}`
5. matching purpose key ID, `[A-Za-z0-9_-]{1,64}`
6. lowercase SHA256 of the raw two-byte body `{}`

The server accepts a clock difference of at most300 seconds and claims the nonce
only after constant-time signature comparison. Dedicated purpose keys are
required. A product key must not be substituted for the sales key.

## Existing authenticated-owner proof

Through the existing authorized owner session, read:

`GET /api/orders-v2/assisted-salla/manual-draft/handoffs/capability`

Expected HTTP200, JSON exactly `{"sales_handoff_enabled":true}`, no-store.
This GET does not create handoff records or inspect their contents. `_owner`
requires an active owner account; `configuration()` requires the sales owner to
equal `MEZAN_ASSISTED_SALLA_OWNER_ID` and every other configured scope owner,
including PRODUCT_COMMERCIAL. Capability true binds those configured owner
values to the authenticated owner without emitting the identifier.

This complements the two HMAC proofs: capability alone does not prove a key is
accepted, and HMAC responses alone do not expose/identify the merchant. The
official new-deployment/source verification must precede these probes. Results
are bounded observations of the responding processes, not a claim that every
load-balanced process was sampled.

## Why no business write is reachable

- `ProductCommercialReadService.read` authenticates first. `parse_request({})`
  raises before the rate limiter and `read_product_advisory`; the handler returns
  the authenticated unavailable envelope.
- `SalesHandoffRecordService.record` authenticates, then checks the rate limiter,
  then calls `record_handoff`. Its first substantive operation is the pure
  `parse_handoff`. `{}` raises `HandoffDenied('invalid_sales_handoff',400)` before
  `require_indexes` and the later `insert_one`.
- Do not create a syntactically valid handoff merely for readiness. Do not call
  select/link/release/outcome/certify routes. No OUTCOME credential, financial
  index installer or full sales-outcome readiness command is required here.

## Evidence and local check

The exact source files below were fetched at M via the connected GitHub app;
each content's Git blob SHA was independently reconstructed and matched.
Full source-cache input is `purpose-live-proof-sources.json` for review.

An offline experiment executed AST-selected exact service/auth/parser functions
with synthetic keys and business-access traps. It confirmed the two positive
results and two bad-signature rejections. Observed:2 synthetic nonce calls,
1 sales rate call,0 business reads,0 business writes,0 Live requests. This checks
the source mechanism; it is not a Live endpoint or full HTTP execution receipt.

Primary paths (all at M):

- `backend/order_engine/whatsapp_stage_service_auth.py`: shared HMAC/nonce contract.
- `backend/order_engine/whatsapp_product_commercial_service.py`: product route and parsing order.
- `backend/order_engine/whatsapp_stage_mount.py`: scoped mounting, owner equality, nonce/rate stores.
- `backend/salla_order_creation/manual_handoff_routes.py`: sales authentication, error envelope, owner capability.
- `backend/salla_order_creation/manual_handoff_contract.py`: pure invalid-payload rejection.
- `backend/salla_order_creation/manual_handoff.py`: parser precedes all handoff DB work.
- `backend/salla_order_creation/manual_draft.py`: active-owner and HTTP error shape.
- `backend/salla_order_creation/routes.py`, `manual_owner_order.py`, and `backend/server.py`: full route-prefix and mounting chain.

Source links:

- https://github.com/AMASI-SA/AMASI-SA/blob/3de3df2dc2f4f524bcde1ec43cf44c2e3e712e10/backend/order_engine/whatsapp_product_commercial_service.py
- https://github.com/AMASI-SA/AMASI-SA/blob/3de3df2dc2f4f524bcde1ec43cf44c2e3e712e10/backend/salla_order_creation/manual_handoff_routes.py
- https://github.com/AMASI-SA/AMASI-SA/blob/3de3df2dc2f4f524bcde1ec43cf44c2e3e712e10/backend/salla_order_creation/manual_handoff.py
- https://github.com/AMASI-SA/AMASI-SA/blob/3de3df2dc2f4f524bcde1ec43cf44c2e3e712e10/backend/salla_order_creation/manual_handoff_contract.py
- https://github.com/AMASI-SA/AMASI-SA/blob/3de3df2dc2f4f524bcde1ec43cf44c2e3e712e10/backend/order_engine/whatsapp_stage_service_auth.py

The separate reviewed product `connection_check.py` at
`d201fffc3ee043f252fe8963e993f1925083212e` is for useful data probing with1–5
previously observed product IDs. Its data-ready expectation is intentionally
different from this minimal invalid-body key-pair proof. Do not report
`data_ready:true` from the invalid-body probe.

## Exact source SHA256 pins

| Path | SHA256 |
|---|---|
| `backend/order_engine/whatsapp_stage_service_auth.py` | `5540ba721448e6e7c351d05fd4dea39c13edd63471aaa4bbb8596b1073f23efe` |
| `backend/order_engine/whatsapp_product_commercial_service.py` | `f07b3c7121a40ce2293b0fb970b1fa5b27dfe5ec2ba436528a3a884d63aa5b9e` |
| `backend/order_engine/whatsapp_product_commercial_cache.py` | `f2db7c0544fd71ac9ff8ace84ff3e55d9dfa26294ea14d0cf1e71a7c58b42950` |
| `backend/order_engine/whatsapp_stage_mount.py` | `f33518884941c574b265758b1160958838f93ee24714912664b11f6d444d9941` |
| `backend/salla_order_creation/manual_handoff_routes.py` | `8b48df0c9108fac4e4cc4940a8ec17400822faec4fe5684d76341e20ca99bd79` |
| `backend/salla_order_creation/manual_handoff_contract.py` | `019d10ba7ceeaf1e79ee83e109332b8b38d6c11f74d6c96c5238406ea841c7df` |
| `backend/salla_order_creation/manual_handoff.py` | `a81a1341fd0c28d3b1c902b9d7411f4310b18537431e505fab3e05ab423856f5` |
| `backend/salla_order_creation/manual_draft.py` | `83ed4b455fbb4e0f1331ff2182c6b1b1984e8dc5dac179d66c3c84079d3d222d` |
| `backend/salla_order_creation/routes.py` | `8693f86c41d8968d3bcc6eda59c346b231b1b905450f3cda1a70896fad2de9ed` |
| `backend/salla_order_creation/manual_owner_order.py` | `332d096cb3e9fdf73541efb6418559413f1b083af1b467a72f7899aa11be29b8` |
| `backend/server.py` | `6905ea85b3a09964ed7e6c4d7b3d2650f519011def5271f8d0101c7b73854e93` |
