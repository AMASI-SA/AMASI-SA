# Mezan MCP Gateway

`Mezan MCP Gateway` is a private, tool-only MCP resource server for interactive
ChatGPT diagnostics. It does not use `OPENAI_API_KEY`, run an autonomous agent,
or change the existing Mezan, Salla, or Qoyod write paths.

## Endpoint and protocol

- Streamable HTTP endpoint: `/api/ai/mcp`
- Production URL: `https://mezansalla.com/api/ai/mcp`
- Protected-resource metadata:
  `/.well-known/oauth-protected-resource`
- Ingress-safe metadata alias:
  `/api/.well-known/oauth-protected-resource`
- Transport methods: `POST` and `OPTIONS` only. Authenticated `GET` and
  `DELETE` return 405; unauthenticated requests retain the HTTP OAuth challenge.
- `initialize`, `notifications/initialized`, `ping`, and `tools/list` are
  public so ChatGPT can inspect the tool catalog before login. They do not
  touch Mongo, Salla, or Qoyod.
- Every `tools/call` authenticates first. With no bearer token it returns an
  MCP tool error containing `_meta["mcp/www_authenticate"]`. A supplied but
  invalid or expired token receives HTTP 401. No tool service or database read
  runs before those checks.
- All phase-one tools declare `readOnlyHint=true`.

## Phase-one tools

- `mezan_health`
- `mezan_get_system_status`
- `mezan_get_order`
- `mezan_compare_order_with_salla`
- `mezan_get_error_trace`
- `mezan_list_recent_failures`
- `mezan_qoyod_reconciliation`
- `mezan_get_database_schema`

## Security boundary

- OAuth 2.1 bearer tokens are validated using an external identity provider.
  Mezan browser-session tokens and static API keys are not accepted.
- Public discovery defaults to the eight tool names, descriptions, schemas,
  and read-only annotations. It never exposes Mezan data. Tool execution
  requires the exact `mezan:read` scope and configured tenant claim.
- The identity provider must support Authorization Code with PKCE S256 and
  issue an audience-restricted access token containing the `mezan:read` scope
  and a tenant claim.
- Diagnostic Mongo access is through an allowlisted read-only facade. Mutation methods
  throw before reaching Motor. Arbitrary SQL/Mongo queries are not exposed.
- Salla comparisons use one direct HTTPS `GET`. The gateway never refreshes or
  persists a Salla token and never calls a Salla mutation endpoint.
- Qoyod reconciliation reads local Mezan collections only. It does not create a
  Qoyod HTTP client or call create, send, retry, replay, update, or delete.
- Customer phone, email, address, coordinates, tokens, credentials, database
  URLs, and sensitive keys are removed from tool output and error text.
- Audit logs contain request id, tool, outcome, duration, and hashed identities;
  they never contain tool arguments, raw tenant ids, or OAuth subjects.
- A process-local rate limiter is enforced for authenticated tool execution.
  Production must also enforce a shared rate limit at the reverse proxy/WAF,
  including public discovery, when running multiple workers.

## Optional Google Ads read bridge

This extension is **off by default**. It adds four read tools to the same MCP
endpoint, reusing the existing Google workspace, account credential boundary,
campaign snapshots and conversion-goal reader. It does not create another
advertising connector or expose raw GAQL, credentials, arbitrary URLs or writes.

| Tool | Data |
| --- | --- |
| `mezan_google_ads_accounts` | Connected accounts in the bound user's store; local connection metadata, not a live provider readiness check |
| `mezan_google_ads_workspace` | Campaign/group/ad/asset performance and creative projections; explicit account, dates, entity filters and pagination |
| `mezan_google_ads_campaign` | One campaign's current settings, targeting, groups, creatives and conversion configuration |
| `mezan_google_ads_conversion_goals` | Account conversion categories, origins and bidding eligibility |

Enable only after deployment review and identity-provider configuration:

1. Register `mezan:google_ads:read` on the existing OAuth resource. The token
   must also retain the base `mezan:read` scope and the existing issuer,
   audience and signed tenant claim. Renew consent when adding the scope.
2. Provision an explicit operator-reviewed binding in
   `mezan_mcp_actor_bindings_v1`. No tool can create or modify a binding. Its
   fields are `issuer`, `subject`, `tenant_id`, `actor_id`, `enabled: true`;
   `_id` is `mezan_mcp.google_ads.binding_id(issuer, subject, tenant_id)`.
   This is SHA-256 of the UTF-8 JSON array `[issuer, subject, tenant_id]` with
   `ensure_ascii=True` and separators `(',', ':')`. The issuer must exactly
   match `MEZAN_MCP_OAUTH_ISSUER` after outer whitespace removal. The subject
   comes from the verified OAuth identity, never a model argument.
3. `tenant_id` must be the **Mezan owner user ID** used by the existing Google
   services. `actor_id` is a current user in that owner's store. The gateway
   rereads that user and existing `ads.view` permissions on every request,
   including disabled/deleted status and the staff user's owner. Binding an
   actor from another store is rejected; an OAuth tenant claim alone grants
   no Google access. Disable the stored binding to revoke it immediately.
   A disabled or mismatched stored binding always denies access, even when
   deployment configuration contains an owner mapping.
4. Set `MEZAN_MCP_GOOGLE_ADS_READ_ENABLED=true`. Leave it unset or false to
   preserve the original eight-tool catalog. Google tool discovery is public,
   but no account data is public. Existing diagnostic tools retain their
   original authorization contract.
5. In the secure deployment runner, run the existing verifier with
   `--google-ads`. It verifies twelve exact descriptors, scopes, OAuth, and a
   bound account-list read; it does **not** prove live provider performance.
   The bearer token belongs only in the runner's secret environment.
6. Before declaring ChatGPT integration ready, prove tools are visible in the
   intended ChatGPT account and compare a workspace read with the Mezan UI
   for the same account and dates. Server support alone does not establish
   client installation, subscription eligibility, consent or live access.

For a deployment without a narrowly scoped database provisioning interface,
an operator may instead configure one explicitly reviewed owner mapping in
`MEZAN_MCP_GOOGLE_ADS_OWNER_BINDING` as JSON with exactly these keys:
`schema_version: 1`, `issuer`, `subject`, `tenant_id`, `actor_id`, `enabled`
and `google_ads_write_enabled` (the last two must be JSON booleans).
Use the verified OAuth subject and exact configured issuer; `actor_id` must
equal the independently verified Mezan owner ID in `tenant_id`. This path is
owner-only, not a staff delegation mechanism. The live owner and native
permissions are still checked on every call. No email-derived identity or
wildcards are accepted. This configuration never writes a database record.

The database lookup takes precedence by binding ID, including disabled,
mismatched and write-revoked records. Removing the configuration revokes a
configuration-only mapping; setting a stored `enabled: false` record also
revokes it immediately. Deleting a stored override can re-expose the configured
mapping, so use explicit disable for revocation. Do not expose this deployment
setting through an MCP tool or copy actual identity configuration into Git.

Workspace dates are inclusive, interpreted in the account timezone, and limited
to 93 days. Page size is at most 100. The response preserves currency, timezone,
source, observation time, field gaps and upstream completeness. `totals_scope`
identifies campaign totals (optionally one campaign), while `daily_scope`
identifies the **whole account** time series even when reading an ad group.
They must not be interpreted as totals for the selected ad or group. Conversion
value is Google-attributed revenue, not reconciled Mezan sales or profit.

The Google read path suppresses workspace fact-cache publication. Existing
credential refresh may still renew and persist encrypted Google credentials;
it cannot mutate campaigns. There are no campaign/budget/accounting writes.
Output retains deep creative structures and provider IDs, removes sensitive
keys and textual personal data, and refuses oversized responses rather than
silently clipping arrays while claiming completeness (1 MiB, 2,000 elements
per array, 50,000 nodes, depth 20). A `google_ads_mcp_response_limit` error
requires a narrower entity read. The old diagnostic sanitizer is unchanged.

### Remaining work before replacing the paid integration

- Connect and verify the new tools from the intended ChatGPT account.
- Add search-term/keyword performance and the required optimization breakdowns
  through bounded existing provider services. Campaign configuration is not a
  search-term report. Cross-store sales/profit attribution is a separate proof.
- Activate and accept the separately opt-in write bridge below. Descriptor
  availability does not prove a client grant, identity binding or live execution.
- Compare native reporting against known account/date examples and test a
  specifically authorized reversible change before claiming full replacement.

## Optional Google Ads write bridge

This extension is **off by default**, independently of the read flag. It adds
five tools to the native Mezan gateway; it does not expose raw Google mutations,
credentials, arbitrary field masks, identity arguments or delegation management.

| Tool | Effect |
| --- | --- |
| `mezan_google_ads_save_draft` | Persist a typed, account-scoped Mezan draft; no Google campaign write |
| `mezan_google_ads_preview` | Persist a native proposal and run provider validate-only preflight |
| `mezan_google_ads_execute` | Execute the exact approved proposal and verify provider read-back |
| `mezan_google_ads_reconcile` | Read back an uncertain result and update local execution state; never resubmit |
| `mezan_google_ads_proposal` | Read the tenant-scoped proposal and its latest outcome |

All five require the base scope, `mezan:google_ads:read`, and the additional
`mezan:google_ads:write` scope. They also require both read and write runtime
flags and `google_ads_write_enabled: true` on the explicitly operator-reviewed
actor binding. Old read bindings do **not** acquire write access automatically.
The current actor is reloaded with the native `ads.manage` check on every call.
Do not accept the binding, role, tenant or permissions from model arguments.

Activation is a separate reviewed operation:

1. Finish the read bridge's issuer/subject/owner binding and live account proof.
2. Register and grant `mezan:google_ads:write` only to the intended authorized
   ChatGPT connection; renew owner consent. Registration alone is not a grant.
3. Explicitly enable `google_ads_write_enabled: true` on that binding and set
   `MEZAN_MCP_GOOGLE_ADS_WRITE_ENABLED=true` after reviewing this release.
4. Run `verify_mezan_mcp_gateway.py ENDPOINT --google-write` in the secure runner.
   It checks 18 exact descriptors (without optional finance tools), effect annotations, scope metadata and the
   existing read boundary. It **never** calls a write tool; it does **not** prove
   live write consent, write binding, execution, or provider readiness.
5. In the intended ChatGPT account, review a concrete proposal and perform one
   specifically authorized reversible acceptance change. Check native audit,
   final provider read-back and repeat-call idempotency before claiming readiness.

The input schemas reuse the native typed draft/action models. Preview additionally
requires an explicit idempotency key. New campaigns remain `PAUSED`; enabling a
campaign is a separate approved action. Existing campaign/group/ad actions and
budget, bidding, targeting and keyword changes remain subject to native builder
support and provider validation. Asset-file upload and standing autonomous
delegations are not exposed by this bridge. The 64 KiB MCP request limit remains.

Execution preserves the native confirmation digest, proposal expiry, draft
revision, credential epoch, current-state checks, delegated action/budget bounds,
durable account fence, idempotency, audit and provider read-back. After an unknown
provider outcome, inspect/reconcile the existing proposal; never create a new
mutation to retry it. The execute tool declares destructive effects, including
possible spending and entity removal. Saving/preflighting/reconciling are local
writes and are not mislabeled read-only. Legacy diagnostics stay read-only.

## Required secret configuration

### Google diagnostics and coverage

`mezan_google_ads_diagnostics` uses the existing Google read scope, live actor
binding and account ownership checks. Four fixed reports are supported:

- `conversion_actions`: current account-level action status, category,
  primary-for-goal, attribution model and lookback settings. The supplied dates
  do not turn current settings into historical settings; campaign filters are rejected.
- `conversion_daily`: campaign/day/action conversion and all-conversion values,
  by ad interaction date. Missing rows do not prove no sales: Google can omit
  all-zero conversion rows and reporting can lag.
- `search_terms`: ad-group search terms, excluding Performance Max.
- `pmax_search_terms`: campaign-level terms with an explicit Performance Max
  filter and no keyword/ad-group segmentation that could exclude PMax rows.

Dates are account-local, inclusive and limited to 93 days. Each request reads at
most 2,000 provider rows, returning pages of at most 100; a provider continuation
or cap is explicit (`truncated`, `narrow_period_or_campaign_required`). No
background work, cache writes, refresh, sync, arbitrary GAQL or mutations are
introduced. `complete` applies to requested fields/returned provider rows, not
to private search terms omitted by Google. Search-term resource names encode
raw queries and are omitted so text redaction cannot be bypassed.

Campaign configuration now reports child-field coverage as well as campaign
coverage. Nonselectable parents with selectable children are distinguished from
unavailable fields. Coverage is limited to requested fields, not an exhaustive
provider schema. The native mutation snapshot and confirmation digest are
unchanged. Canonical numeric metrics survive phone redaction only in projected
metric containers; free text and unknown fields retain PII filtering.

Official contracts: [conversion reporting](https://developers.google.com/google-ads/api/docs/conversions/reporting),
[v25 conversion actions](https://developers.google.com/google-ads/api/fields/v25/conversion_action),
[v25 search terms](https://developers.google.com/google-ads/api/fields/v25/search_term_view),
[v25 campaign search terms](https://developers.google.com/google-ads/api/fields/v25/campaign_search_term_view).

## Required secret configuration (continued)

Configure these values in the deployment secret manager. Never commit them or
paste them into ChatGPT:

```text
MEZAN_MCP_OAUTH_ISSUER
MEZAN_MCP_OAUTH_AUDIENCE
MEZAN_MCP_OAUTH_JWKS_URL
MEZAN_MCP_REQUIRED_SCOPE=mezan:read
MEZAN_MCP_TENANT_CLAIM=mezan_tenant_id
MEZAN_MCP_PUBLIC_BASE_URL
MEZAN_MCP_RESOURCE_URL
MEZAN_MCP_METADATA_URL
MEZAN_MCP_RATE_LIMIT_PER_MINUTE=60
```

Production uses these non-secret endpoint values:

```text
MEZAN_MCP_PUBLIC_BASE_URL=https://mezansalla.com
MEZAN_MCP_RESOURCE_URL=https://mezansalla.com/api/ai/mcp
MEZAN_MCP_OAUTH_AUDIENCE=https://mezansalla.com/api/ai/mcp
MEZAN_MCP_METADATA_URL=https://mezansalla.com/api/.well-known/oauth-protected-resource
```

The audience and resource must be exact. Copy the Auth0 issuer exactly as it
appears in its discovery document, including its trailing slash. The tenant
claim value must identify the same store/tenant used by Mezan's database
filters. A namespaced claim such as `https://mezansalla.com/tenant_id` is
recommended when the identity provider requires it.

### Split frontend/backend ingress requirement

The FastAPI router serves both the canonical root metadata path and its `/api`
alias. Mezan's deployment gateway routes `/api/*` to FastAPI and all other
paths to the React frontend, so the release configuration must add this
explicit backend rule before the general frontend fallback:

```text
/.well-known/oauth-protected-resource*
  -> Mezan FastAPI backend (preserve the original path)
```

Without that edge rule, React returns `index.html` even though the FastAPI
route and its tests are correct. Do not solve this with a hard-coded frontend
file: Preview and Production have different OAuth metadata. Keep advertising
the standards-compliant `/api` alias until the edge rule is deployed and the
root verifier passes. The release verifier requires the canonical root path to
return the same JSON before enabling the ChatGPT app; switching
`MEZAN_MCP_METADATA_URL` to the root path afterward is optional.

## OAuth provider contract

Configure a separate OAuth resource/API for Production. The provider may be
Auth0, Okta, Cognito, or another OAuth 2.1 implementation, but
it must publish its discovery document, support Authorization Code with PKCE
S256, accept the MCP `resource` parameter, and issue an audience-restricted
token with only `mezan:read` plus the configured tenant claim. If the provider
requires namespaced custom claims, set `MEZAN_MCP_TENANT_CLAIM` to that exact
claim name.

The provider/client choice must use one of ChatGPT's supported registration
methods: CIMD, DCR, or a predefined OAuth client. Store any predefined client
secret only in the relevant platform secret manager. Do not place it in Mezan,
GitHub, ChatGPT messages, command arguments, or logs.

For DCR, publish a registration endpoint, allow public clients with
`token_endpoint_auth_method=none`, and require Authorization Code with PKCE
`S256`. The authorization request's `resource` and the access token's audience
must both equal `https://mezansalla.com/api/ai/mcp`. Offline access may be
granted for refresh tokens, but it does not broaden the `mezan:read` scope.

Preview can validate transport, metadata JSON, static security tests, public
discovery, and the tool-level OAuth challenge without Production data or
Production OAuth credentials. Final OAuth, tenant isolation, and data checks
must run against Production after explicit authorization; never connect
Preview to the Production database merely to complete these checks.

## Release gates

Before enabling the private ChatGPT connection in Production, verify:

1. The canonical root metadata URL, `/api` alias, and advertised metadata URL
   return the same JSON with the correct Production resource and authorization
   server.
2. Authorization-server discovery advertises DCR, Authorization Code, public
   clients, and PKCE `S256`.
3. ChatGPT discovers exactly eight tools before OAuth.
4. An unauthenticated `tools/call` returns the MCP OAuth challenge and performs
   no database read.
5. ChatGPT completes OAuth and `mezan_health` succeeds.
6. One Production-safe order view contains no unnecessary customer PII.
7. The same order can be compared with Salla through GET-only access.
8. A sanitized trace and recent failures can be read.
9. Qoyod reconciliation reads local records and performs no Qoyod network call.
10. Security tests prove Mongo/Salla/Qoyod mutation paths are unavailable.
11. Existing Qoyod send behavior and financial data are unchanged.

Run the repository verifier from a trusted Production runner. Put the short-lived
access token in an environment secret; the verifier never prints it or any
tool payload:

```bash
export MEZAN_MCP_BEARER_TOKEN='set-in-the-runner-secret-manager'
python scripts/verify_mezan_mcp_gateway.py \
  https://mezansalla.com/api/ai/mcp \
  --order-number SAFE_TEST_ORDER_NUMBER
```

The verifier checks public initialization and the exact eight-tool catalog,
the tool-level OAuth challenge, all protected-resource metadata paths, DCR and
PKCE discovery, `mezan_health`, and—when an order number is provided—the order
view, Salla comparison, trace, and local-only Qoyod reconciliation. It reports
pass/fail only and deliberately does not print returned order data.

Enable the ChatGPT connection only after these gates pass. Rollback is the
normal application rollback to the previous build; this change has no database
migration or stored-data rollback.

## ChatGPT connection

Create a private tool-only app using the environment MCP URL. Configure OAuth
with the same external identity provider and request only `mezan:read`. GitHub
access remains a separate ChatGPT connection; no GitHub secret belongs in this
gateway.
