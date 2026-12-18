# Snapchat through the Mezan MCP connector

These tools reuse the existing Snapchat account selection, media upload,
publication, campaign-management, reporting and accounting paths. There is no
second campaign executor. Deploying source, enabling tools and authorizing the
owner are separate observable steps.

## Operator configuration

Enable `MEZAN_MCP_SNAPCHAT_READ_ENABLED=true` and, when authorized,
`MEZAN_MCP_SNAPCHAT_WRITE_ENABLED=true`. The resource server advertises the
separate scopes `mezan:snapchat_ads:read` and `mezan:snapchat_ads:write` in
addition to `mezan:read`. The OAuth issuer must actually issue those scopes;
an existing token with only Google/product scopes cannot write Snapchat.

Extend the owner's existing `mezan_mcp_actor_bindings_v1` record with explicit
boolean grants `snapchat_ads_read_enabled` and `snapchat_ads_write_enabled`.
The exact issuer/subject/tenant binding and a currently active Mezan owner are
checked on every tool invocation. A disabled binding overrides any operator
fallback. Alternatively, the existing deployment configuration pattern accepts
`MEZAN_MCP_SNAPCHAT_OWNER_BINDING` with exactly `schema_version:1`, `issuer`,
`subject`, `tenant_id`, `actor_id`, `enabled`, and the two explicit grant booleans.
`actor_id` must equal the bound tenant. Never infer ownership from an email.

The native `MEZAN_SNAPCHAT_CAMPAIGN_MUTATIONS_ENABLED` and
`MEZAN_SNAPCHAT_CAMPAIGN_ACTIVATION_ENABLED` gates remain in force. Enabling MCP
does not override them, provider roles, pixel eligibility or inventory checks.

## Available interfaces

All names have prefix `mezan_snapchat_`:

| Tools | Behavior |
| --- | --- |
| `capabilities`, `accounts` | Gates, selected/discovered accounts, account currency/timezone |
| `profiles`, `pixels` | Live account-linked identity/pixel evidence and actionable access diagnostics |
| `search_products` | Current Mezan catalogue; literal name/SKU/Salla ID, exact identity first, active service/unlimited products |
| `targeting_options` | Official country capabilities, demographics, geographies, interests and existing account segments; bounded pagination |
| `upload_file_video` | Private ChatGPT file bytes to the existing Snapchat media lifecycle, at most 32 MB |
| `media_status` | Provider processing/readback; never uploads bytes again |
| `save_draft`, `preview` | Same native publication collection/key; preview verifies dependencies without advertising mutations |
| `execute` | Owner-authorized exact plan; native campaign/group/creative/ad orchestration, including interrupted-plan continuation |
| `publication`, `review`, `reconcile` | Durable status, renewed review of remaining original steps, or uncertain provider-result reconciliation |
| `change_preview`, `change_execute`, `change_proposal`, `change_reconcile` | Existing native create-paused/update/pause/resume/budget/bid/targeting/creative approval and verification |
| `campaign` | Live bounded campaign/group/ad configuration and provider review/delivery state |
| `workspace` | Existing account-local saved performance reports; platform conversions and Salla attribution remain separate |

The file tool uses the same documented `_meta.openai/fileParams=["file"]`
extension as product images. The host supplies `file_id`/`download_url`; model
text cannot substitute a local path. Only approved exact file origins are
accepted. Redirects are refused and downloads are bounded. Neither the signed
URL nor video bytes is written to disk or the database. An opaque receipt maps
the stable owner/key/file identity to the native upload ID. A processing or
unknown provider result is read back, not retried under a new identity.

## Budget and schedule contract

Amounts are integer microcurrency: `50 USD = 50000000` on a USD account.
Use exactly one of `daily_budget_micro` or `lifetime_budget_micro`. A lifetime
plan requires `end_time`; its campaign receives an actual native
`lifetime_spend_cap_micro`, no larger than the approved total. The ad squad
receives `lifetime_budget_micro` and `delivery_constraint=LIFETIME_BUDGET`.
Daily pacing can also have an explicit campaign lifetime cap. The account's
currency is read back; there is no implicit USD/SAR conversion.

Supply timezone-aware ISO timestamps and optionally `account_timezone`, which
must match the live account. The UI converts account-local wall time and
rejects nonexistent/ambiguous daylight-saving times. Fees and taxes are shown
separately as unavailable when there is no authoritative estimate. The native
cap controls media spend; it is not evidence of a tax-inclusive invoice total.

Budget changes use the existing current-settings proof and provider reread.
Absence of a provider field never means a zero budget or permission to replace
it. Adding a previously absent lifetime cap to an old campaign remains blocked
until the existing resolver can prove its current settings.

## Identity and targeting limitations

Public Profile API access requires Snap allowlisting of the OAuth app; adding
a scope cannot grant this approval. `snapchat-profile-api` is requested only
after the operator enables `SNAPCHAT_PUBLIC_PROFILE_API_ENABLED=true` or adds
it explicitly to `SNAPCHAT_MARKETING_SCOPES`. Owner reauthorization uses the
existing signed-state/browser-binding cookie flow at
`POST /api/integrations-v2/snapchat/connect/start?public_profile=true`. Linking
the profile to the ad account and assigning its owner/admin role may still
require the owner's action in Snapchat. A 403 alone is not diagnosed as one
particular cause.

Use IDs returned by the provider for country-supported targeting. Existing
custom, lookalike, pixel and engagement segments can be selected. Geographic
coverage uses supported region/metro/postal/location-circle controls; no
invented `city_id` is sent. Snap Shopper segments are US-only; obsolete Oracle
segments must not be represented as Saudi purchase-behavior audiences.

`AUTO_BID` is available for purchase optimization; target-cost/max-bid options
require an explicit `bid_micro`. The publication optimizes `PIXEL_PURCHASE`.
Automatic placement is the default; custom positions must be valid for the
web creative and country. Account eligibility and provider approval remain
external evidence, even when local validation passes.

## Verification and release

Run `python scripts/verify_mezan_mcp_snapchat.py --url https://mezansalla.com`
after the governed release to verify discovery, annotations, file extension and
scope advertisement. It intentionally does not call any paid-write tool.
Authenticated account, profile/pixel and media checks are additional evidence.
Refresh the connector tool catalogue and authorize the new scopes when the
host requests them. An unrefreshed installed catalogue is not proof that the
deployed server lacks the new tools.

No paid ad is created or enabled by the automated tests. A real publish and
performance outcome cannot be claimed from mocked transport or discovery.

Official references:

- [Public Profile access](https://developers.snap.com/marketing-api/Public-Profile-API/GetStarted)
- [Profile/account sharing](https://developers.snap.com/marketing-api/Public-Profile-API/ProfileAssetManagement)
- [Campaign spend caps](https://developers.snap.com/marketing-api/Ads-API/campaigns)
- [Ad squads, bidding and placements](https://developers.snap.com/marketing-api/Ads-API/ad-squads)
- [Targeting capabilities](https://developers.snap.com/marketing-api/Ads-API/targeting)
- [Media processing](https://developers.snap.com/marketing-api/Ads-API/media)
