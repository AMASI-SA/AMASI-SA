# Snapchat MCP — production acceptance, 2026-12-20

Repository AMASI-SA/AMASI-SA. Software publication completed through PR #2532:
https://github.com/AMASI-SA/AMASI-SA/pull/2532.
Documentation branch: `codex/snapchat-mcp-production-report-2532`.
This branch records acceptance only; do not deploy it using the frozen intent.

## Exact published identity

- Reviewed base J: `711d8046982a4067ff5c3917c7b342a2bd90b7e3`.
- Frozen source A: `c2351a1cb0e546863cb9c3a31ab5750549185a40`.
- Intent-only B: `47d03978576d762086068139a9a013c04491f0b1`.
- Production merge M: `1575e6d1f23ca54b3f36e30c2cfbc5078a41397b`.
- Runtime: `rg5-a2d33b9a280512d4ccff6d03ef5954d3099b9656483ac4b82da52048ef77ba2d`.
- M tree equals B; A..M changes only `release/release-intent-v5.json`.

Source A readiness run50627917572 SUCCESS, candidate17367065750. Exact-B
readiness run50628240357 SUCCESS, including BOTH Host20.20.2/24.19.0
clean-clone adapter/package/public JSON-route rehearsals. All48 final checks
passed, none pending or failed. Post-merge automated runs:3/3 SUCCESS.
Local combined backend481 passed/29 optional Google real-Mongo setup skips;
separate Google boundary CI passed. Affected frontend137 passed in7 suites.

## Actual production proof

Independent shared statusfalse preceded rehearsal, merge and safe /app FF.
Official isolated Linux and actual /app adapters passed with full intent and
materialized runtime identity equality. The task used its own lease actor
`snapchat-mcp-2532-01a28b43`; prepare succeeded at
`2026-12-20T13:20:38.078648+00:00`. Immediate prepublish passed for the exact
identity above. Publish changes was pressed once, Dec20 16:23 Asia/Riyadh.
A newer explicit green Deployment finished was observed Dec20 16:35.

The official guard verify command completed with verified=true/checks=3.
Each round checked782 frontend requests (full canonical/cache-busted artifact,
metadata bytes/MIME, cache and worker contracts), with exact prepared backend,
frontend and release-control identity. Healthy replica boot observations:
`2026-12-20T13:34:20.062896+00:00` and
`2026-12-20T13:34:42.722823+00:00`, both valid relative to preparation.
Actual official guard status returned active:false after verification and again
before handoff; /app remained exact M on the production branch, tracked clean.

Original full receipt remains at
`/app/.release-preserved/snapchat-2532/verified.json`, SHA256
`34c432efc2f05e60bf07568091888086ffefa7d429b65693131e1b548fc8929e`.
A compact durable acceptance record accompanies this status in
`production-acceptance.json`; the complete artifact contract is tracked at B.
The remote rehearsal clone also holds an additional receipt-copy commit on its
local evidence branch. Its GitHub push required a new VSCode sign-in and was
cancelled without entering credentials or granting access. The canonical
report is pushed with the existing authenticated workstation Git connection.

## Live acceptance and capability boundaries

Production discovery verifier exit0 confirms all20 Snapchat tools, separate
read/write scope advertisement, paid-write annotations and ChatGPT file-upload
metadata. This proves deployment/discovery, not an authenticated owner grant.
See `docs/integrations/mezan-mcp-snapchat.md` for the full tool contract.

Authenticated native UI checked both accounts: USD America/Los_Angeles and SAR
Asia/Riyadh, with daily/lifetime budgets, campaign cap and local schedule labels
in the correct currency/timezone. Actual product search by SKU100 returned the
exact product first; Salla1632717766 and the complete Arabic name each returned
that product alone. Selecting it filled its customer URL and82.41SAR price.
Direct Salla GET at2026-12-20T13:38:00.117849Z confirmed sale/service/unlimited,
quantity null, current image and customer URL; Mezan's saved catalogue agrees.
The original USD view was restored. No test draft was saved or ad/video posted.

The native SKU100/service/unlimited/male-Saudi/total50 flow passes for USD and
SAR through the real native orchestration with synthetic provider transport,
including real-Mongo CI variants. This is not a live paid-ad acceptance test.
No real video was supplied for this software release; provider video processing
and a real paid publication remain untested on user media.

## Owner actions still required

Both native account panels report Snapchat Public Profile denial and explicit
missing Public Profile scope in the saved OAuth grant. App allowlisting and
profile/account role/link status were not independently established. Verify
Snap's Public Profile API approval for the Mezan app, then enable its approved
profile integration configuration, reauthorize through the signed-state flow,
and complete owner/profile/account linking as needed. A403 alone is not called
proof of a particular app or ownership problem.

The installed Primary ChatGPT Mezan connection was inspected after deployment:
it has existing base/Google/product/finance grants but neither Snapchat scope.
Reconnect/authorize `mezan:snapchat_ads:read` and `mezan:snapchat_ads:write`;
the issuer must actually issue them, and the existing owner binding needs its
explicit Snapchat grants. Those are independent from ChatGPT permission
preferences and from native per-plan approval. Authenticated Snapchat MCP
account/profile/pixel/video/execute calls are not claimed verified yet.

Targeting uses supported official fields and account/country-returned IDs;
Saudi gifting interests or US-only shopper segments are not fabricated.
Existing audiences can be selected; eligibility and provider approval remain
external. Native caps constrain media spend; fees/taxes remain separate and
unknown without an authoritative estimate. No implicit USD/SAR conversion.
Reporting preserves the distinction between platform purchases and Salla sales.

## Preservation, coordination and next action

The user explicitly authorized coordination with monitoring and stock chats;
their prior windows were verified closed, and no foreign lease was cleared.
All1432 non-platform-metadata baseline files, including environment files and
prior release receipts, remain byte-identical. Of1433 baseline files, only
`.emergent/stripped_env_names` changed during the update. Current bytes and
old/new hashes were preserved; only the old hash was captured, so old bytes are
not claimed preserved. No source or environment value was changed to conceal
that difference. All new proof files are under the task's own preserved folder.

No advertising mutation, paid launch, budget/bid write, financial posting,
bulk send or manual sync was executed during acceptance. The original worktree
and unrelated/untracked Emergent content were retained. Frozen source/intent
branches and superseded PR evidence remain recoverable.

Issue #1006 rejects further comments at its2500-comment limit. This report
branch and the final PR #2532 description are the durable continuation fallback.
Report checkpoint `eee24237351dc4e6a683352d563c9d59f82e8f7c` is remotely
recoverable. The completed window has been handed back to both coordinated
chats with GREEN + officialverify3 + actualstatusfalse. Monitoring PR #2533 is
the next announced independent window; stock was informed of that ordering.
This task will make no further /app, Live, Production-source or lease change.
No new Snapchat software publication is needed. The next action is the owner's
authorization work above, followed by authenticated MCP/provider acceptance.
Do not reuse the closed lease or publish this documentation branch.

## Authorization progress — 2026-12-20

The owner signed in to the existing Auth0 tenant and explicitly authorized
saving both Snapchat permission definitions on the existing Mezan MCP API
(identifier https://mezansalla.com/api/ai/mcp, API id6a5f87192c9bd11b9b44eb51).
Both `mezan:snapchat_ads:read` and `mezan:snapchat_ads:write` were added in the
Permissions UI and verified again after a page reload. The API now lists8
permissions; the6 existing base/Google/product/finance definitions remain.

This is registration of the two API scopes, not proof they have been issued to
the installed ChatGPT connection. Owner binding grants, connection
reauthorization and authenticated Snapchat MCP acceptance remain pending.
No user role, RBAC setting, signing algorithm, token lifetime, credential,
application access policy, Production source, /app, Live environment, release
lease or Public Profile approval was changed by this operation. No advertising
or financial operation was performed. The updated Auth0 Permissions page was
left open for the owner's review.

## Owner binding activation attempt — 2026-12-20T15:01Z

The user explicitly requested enabling `snapchat_ads_read_enabled` and
`snapchat_ads_write_enabled` on the owner's existing Mezan binding. The
coordinated monitoring chat confirmed that it held no release lease and had no
ongoing Live database invariance capture; this narrow permission change does
not authorize changes to monitoring, financial records or release controls.

Read-only native Mezan MCP access still returns the selected Amasi Google
account. The published Emergent management panel identifies salla-analytics
and mezansalla.com, but its official database-viewer link returns
`Session Ended` / `Token has expired`, including from a fresh portal session.
The existing code-server URL also returns `The editor failed to load` in a new
tab. Copy Mongo URL displays a success toast, but the documented browser
clipboard does not receive a Mongo URI. Credentials were not displayed,
exported or supplied to a different service.

The Production binding collection and owner user record have therefore not
been read or modified. Neither Snapchat binding flag is claimed enabled.
No owner role, OAuth subject mapping, existing Google/product/finance grant,
environment value, /app file, Production source, lease, advertisement or
financial record was changed. The next step is to restore the existing
Emergent authenticated database-viewer session, verify the exact current
issuer/subject/tenant/actor and active owner record, then update only the two
explicit flags with read-back proof. Issued connector scopes still require
reauthorization, and Snapchat Public Profile approval remains independent.

## Owner identity verified; new-key activation blocked — 2026-12-20T15:22Z

The owner restored the native MongoDB Viewer session. Production was explicitly
selected after its initial Preview view. The connected published project is
salla-analytics and its Production database is salla-analytics-test_database.
The loaded inventory lists450 collections; `mezan_mcp_actor_bindings_v1` is
absent. No database binding was created or changed.

A read-only users filter returned2 owner records. The active owner record
matching the existing Live Google MCP operator binding was verified by exact
actor ID; the configured actor equals tenant and its issuer matches the
current OAuth issuer. No identity was inferred from email. The existing Live
binding is enabled and its schema has the expected7 Google fields. Its Test
value is an empty object; it must not be copied as a Live owner mapping.
Identity values and credentials are intentionally absent from this report.

The existing configuration therefore uses the supported operator fallback.
Both Snapchat feature gates are enabled in Live, but the Snapchat owner-binding
key is absent. For this installation the least disruptive activation is one
`MEZAN_MCP_SNAPCHAT_OWNER_BINDING` configuration object with exactly8 fields:
schema_version, issuer, subject, tenant_id, actor_id, enabled,
snapchat_ads_read_enabled and snapchat_ads_write_enabled. Reuse only the exact
verified Live owner tuple and the native schema, with both Snapchat grants
explicitly approved. Creating a common database binding without preserving
all existing grants would shadow the current Google/product/finance fallbacks.
Earlier chat guidance about using only a database record is superseded by
this verified installation-specific finding; the2 flags are not separate
environment keys.

Emergent's Add custom key dialog explicitly requires adding the key in Preview
before its Live/Test values can be edited here. The existing Google-key editor
was opened only for inspection, left unchanged and dismissed. New-key help
was also closed without a save. The users New Document form was inspected and
canceled without submission; do not reopen it for this task because its
inferred schema contains unrelated sensitive user fields.

Code remains the concrete blocker. The existing editor retains the unrelated
unsaved Untitled buffer, but new-terminal controls do not produce a connected
shell. No shell command, release status, prepare or mutation was executed.
A fresh editor at the observed project URL reports The editor failed to load;
a hard refresh did not restore it. The duplicate editor was closed, and the
original editor and current database/portal sessions were preserved.

Next safe action after restoring Code: read actual Release Guard status with
python -B and inherited PYTHONDONTWRITEBYTECODE=1. Proceed with an /app change
only on active:false; never clear a foreign lease. Preserve the current env
bytes and unrelated files, then register only an empty Preview placeholder for
the missing Snapchat binding key. Re-read the current Live owner tuple from
the existing binding UI, prepare the exact8-field Live object, and obtain the
browser-policy action-time approval before saving its expanded permissions.
Read back the Live mapping and retain the existing Test and all other keys.
If Emergent requires a republish, coordinate a new protocol-v5 release window;
do not reuse the completed Snapchat lease or assume a saved key is active.
Then reauthorize the connector's2 scopes and verify authenticated read tools.
No paid ad should be launched as this acceptance check.

Production changed: no. No owner role, subject mapping, database document,
environment value, /app file, Production source, lease, advertising entity or
financial record was changed. The2 Snapchat owner grants remain pending;
Public Profile approval and Snapchat reauthorization remain separate gates.

## Authorized placeholder handoff; Preview still unavailable — 2026-12-20T15:54Z

The owner returned browser control. The exact8-field Snapchat Live mapping
has been prepared in the browser from the current, explicitly labeled Google
Live binding. Checks passed for schema size, issuer, subject presence, exact
previously verified owner ID, actor/tenant equality and string bounds. No
mapping value is committed here and the prepared mapping has not been saved.

The coordinated monitoring chat independently read the owner's direct
instruction, "طيب ضيفه وفعله", in this chat's turn
01a293e7-447b-77c2-845e-d9248b29f135 and its preceding field explanation in
01a293e4-ea0a-7862-93b2-45ec8dc573ce. It accepted the empty Preview placeholder
as a necessary, reversible implementation step within that authorization.
Only that blank-key registration was requested from its functioning editor;
no Live mapping, role, database, source, lease or publish action was delegated.

Its last actual shell/status evidence remains15:26Z, active:false, /app at
the previously published Snapchat merge. After inactivity the editor lost
connection. The official wake action reached emergent-notice=resuming and
then Preview not available; reopening Code from the current project controls
is still in progress. No placeholder command has executed and no env change
or preservation receipt exists yet. The blocker is Preview availability,
not a missing owner authorization for the blank placeholder.

The fresh Secrets UI loads the existing keys but still does not list the
Snapchat owner-binding key. Wait for a new actual shell/statusfalse and the
limited placeholder's safe before/after receipt, then reload the key list,
populate only Live and obtain the required browser action-time confirmation
before saving expanded permissions. Preserve Test and all unrelated keys.
Do not infer Live activation from preparation or from a sleeping editor.
No Production configuration, DB, financial or advertising write occurred.

## Empty Preview key registered — 2026-12-20T17:10Z

The retry restored a functioning project terminal in the coordinated
monitoring chat. After its new actual Guard statusfalse within the same
command, that operator registered only the previously absent empty Snapchat
owner-binding key in the real backend/.env loaded by server.py. The original
7570 bytes remain an identical prefix of the7606-byte result; addition_only
and mode/uid/gid preservation passed. No existing key was changed or moved.
The delegated evidence, safe hashes, byte counts and retained receipt paths
are recorded in `owner-binding-placeholder.json`. This is a projection of
the coordinated operator's receipt, not an independent workstation read of
the remote env file or a copy of its secret contents.

The complete before-file backup and raw receipt are retained under
/app/.release-preserved/snapchat-owner-binding-20261220. Root's separate
Code20 terminal attempted only a read-only marker; it did not establish a
timestamp/status result and made no env or source write. Ownership of the
single placeholder step was explicitly handed back before the successful
operator command, so no second registration is authorized or needed.

Only Preview configuration changed. The placeholder grants no Snapchat
access. Live mapping and connector reauthorization remain unsaved/pending.
At15:56Z the existing authenticated Mezan MCP Google connection still read
the selected Amasi SAR account; this is connection metadata, not proof of
Google provider availability. The current Primary link still recorded7
scopes and neither Snapchat scope. No permission preference was modified.

The monitoring operator will capture its baseline after this limited change
and proceed with its own release. No Live save was ready before its prepare
window, so the agreed next safe action is to wait for its explicit handoff:
new GREEN, official verify3 and actual statusfalse. The announced candidate
is D18991e65d212df06e1074098f10660861a5424c0, but do not assume it is Live or
substitute it for the final verified identity. Do not hold up that window
for a separate Live approval, reuse its lease, or save Live during it.

After handoff, check the new key in Secrets, re-read the current Google Live
owner tuple and verify the native owner boundary, prepare exactly8 fields,
and obtain action-time confirmation before saving only the Live Snapchat
mapping. Preserve Test and every unrelated key. Verify whether the platform
requires another governed publication; a saved key alone is not proof of
runtime activation. Then reauthorize the2 connector scopes and test the
authenticated Snapchat read tools. Public Profile approval remains separate.
No advertising mutation, paid launch, financial posting, database change,
governed source update or release lease was performed in this registration.

## Shared release result read-only check — 2026-12-20T18:09Z

Within the authorized release coordination, the monitoring operator paused
its browser interactions and requested only a read of its adapter2 result.
Root opened the exact metadata path through Code20's File > Open File UI;
the existing nonempty result was displayed. No terminal, adapter, source,
env, database, Live, restart, lease, prepare, publish or verify command was
executed for this check, and the unrelated unsaved Untitled buffer remained.
Browser control was returned immediately after the selected fields were read.

The result records adapter_exit0 and completion at17:42:36.027309Z for the
announced D18991/A c273/RG3319 identity. Materialized identity equals intent,
all1456 inventoried original entries are retained, tracked_clean is true and
unexpected_drift_paths is empty. all_original_bytes_and_modes_same is false;
do not describe this as an unqualified full-byte preservation pass. Its
documented .emergent/stripped_env_names metadata has original745803,
anchor746518 and current747233 bytes:715 beyond the anchor and1430 beyond
the original inventory. These exact values were sent to the release owner.

The UI captured selected visible fields; the final root brace was outside
the rendered portion. No full-document parse or raw-file SHA256 was claimed.
`shared-adapter2-ui-readback.json` preserves this limited evidence and its
scope. The result's lease_created/publish_started false values describe that
completed attempt; they are not a fresh Guard status or deployment proof.

During the read the coordinator reported origin Production had advanced to
2cd727749ec1e0f07e192942386af219e1664eca and was auditing that change locally.
Root did not independently fetch that branch in this check. Success of the
older D adapter does not authorize preparing or publishing it against a new
origin, and no build was rerun. Snapchat Live binding remains deferred until
the final actual release's new GREEN + official verify3 + statusfalse handoff.

## Actual shared publication formally verified — 2026-12-20

The authorized monitoring chat relayed the WhatsApp publisher's formal
completion receipt for the actual newer release: A393c8e9c15cf805b80e3e712b66e753bdd223bfc,
D2cd727749ec1e0f07e192942386af219e1664eca and RG00f6becc7333f9617d8edc3ba66858b2f8c299ad8e24ff9b8a1228bdf05f7f8c.
The reported event5a8ef7e8 displayed GREEN21:25 Asia/Riyadh, platform2bd653f.
The unchanged official verify exited0 at18:52:54Z with verified=true,
checks=3 and784 frontend requests per round, followed by actual active:false.
`shared-publication-2cd727749e.json` records the exact identities, safe hashes,
receipt location and evidence source. Root did not run verify or claim a
separate filesystem read of that receipt.

Root independently fetched the Snapchat authorization contract at the exact
published source A393, lines142-195, via GitHub. Blob
f01b6062ec67c5bb1b0bc210adc6a7ad10c48d6a confirms the same strict8-field
operator schema, stored-binding precedence, actor/tenant equality and active
owner requirement. The installed code therefore still requires checking
whether a database binding now exists before relying on an env fallback.

The formal publication proof is not yet a CUA/Live handoff: the monitoring
operator reserved a short Native/worker acceptance window, with the publisher
also holding browser interactions. Root acknowledged it and made no browser,
/app, env, database or Live change. Wait for its explicit acceptance/handoff
and coordination with the next publisher before opening or saving Live.
The empty Preview key is complete once; it must not be added again. Rebuild
the current owner mapping from its source at execution time and request the
required action-time approval before saving expanded permissions. Connector
Snapchat reauthorization, authenticated acceptance and Public Profile remain
separate pending steps; no paid ad was launched.

## Live save attempted; no value submitted — 2026-12-20T19:28Z

The monitoring coordinator explicitly returned CUA control and relayed the
next publisher's agreement to wait before baseline, adapter or prepare. Root
then executed the actual official Guard status command from /app in its own
Code20/Terminal2 with PYTHONDONTWRITEBYTECODE=1 and python -B. The command
reported active:false and returned to a fresh shell prompt. No precise remote
timestamp was captured for this observation; the coordinator's earlier
19:12:21Z result is separate, delegated evidence, not the time of Root's check.

The current Secrets UI now lists MEZAN_MCP_SNAPCHAT_OWNER_BINDING; its Live
value is unset. Root re-read the explicitly labeled Google Live binding,
checked its seven-field schema, expected issuer, enabled state and exact
previously verified owner boundary, then prepared the strict eight-field
Snapchat candidate in browser memory only. No identity values or candidate
payload are retained in this checkpoint. Test and all other keys were left
untouched. The blank Preview registration must not be repeated.

The More actions menu eventually displayed Edit. Opening Edit, subsequent
AX/DOM reads and the bounded screenshot attempt failed with CDP focus or
snapshot timeouts. A single page reload did not restore the edit flow. No
candidate value was entered or submitted and no Save action occurred. This
is a concrete interface blocker, not successful Live activation or an owner
permission denial. The official Production viewer opened through Database
reported Token has expired; no new stored-binding or worker record was read.
Stored-binding precedence therefore remains unverified for the current DB.

Root explicitly released CUA and the unsuccessful save window back to the
authorized coordinator, allowing its short acceptance window and the next
publisher to proceed. No manual takeover is pending. Root made no Production
configuration, database, governed source, lease, financial or advertising
write. The original unsaved editor buffer was preserved. Metadata and the
exact safe next steps are in live-binding-save-attempt-20261220.json.

Next, wait for the next actual publisher's new GREEN, official verify3 and
actual statusfalse handoff. Reacquire a coordinated configuration window,
check current Guard status again, rebuild the mapping from current labeled
Live data, check the current stored-binding boundary, and obtain the required
browser action-time confirmation before saving expanded permissions. Verify
saved versus runtime-effective configuration separately, then reauthorize
the two connector scopes and run authenticated read-only Snapchat acceptance.
No old release identity, foreign lease or stale prepared payload may be reused.

## Retry requested; current publisher owns the window — 2026-12-20T19:45Z

The owner requested another attempt. Fresh read-only chat status shows the
next publisher actively using CUA and preparing its /app baseline; no final
GREEN/verify3/statusfalse handoff has been received. Root has not opened CUA,
changed /app or saved Live during that window. The authorized monitoring
coordinator was asked to provide its actual completion/handoff and arrange a
limited Snapchat configuration window afterward, without interrupting it.

A fresh Plugin Management permission read still records seven Primary OAuth
scopes, with neither Snapchat read nor write. Existing app permission settings
were inspected only, not modified. The available management tools expose no
connector reauthorization operation; their permission preference is not an
OAuth scope grant. No alternative plugin or binding store was created.

Live saving, required action-time approval, runtime verification, connector
reauthorization and Public Profile remain pending. Continue from the explicit
next-publisher handoff; do not treat a statusfalse read during its baseline as
permission to interfere with its browser/configuration window. Production
changed by Root in this retry: no. This is a waiting checkpoint, not completion.

## Authenticated product reads during release wait — 2026-12-20T19:51Z

The existing Mezan product tools were exercised read-only while CUA remained
reserved by the publisher. Search by SKU100, Salla1632717766 and the literal
Arabic product name all returned the requested product first. ID/name searches
each returned one complete result; the SKU query returned a partial25-item
page of141 declared matches, with the exact SKU first. No full catalogue or
remaining-page claim is made. Saved detail confirmed service type, unlimited
quantity with null quantity, image and storefront URL presence, and82.41SAR.

These responses explicitly identify mezan_saved_catalogue, not a live Salla
observation. Detail completeness, embedded variant completeness and
ready_to_share were false; the target's last_synced_at was14:20:36.838 on the
same date. No direct Salla GET, token refresh, product/media write or Snapchat
tool was invoked for this check. Compact field and pagination evidence is in
connector-product-read-20261220.json. It validates the existing authenticated
product route only; it does not establish Snapchat caller grants or Live save.

Official Snap documentation was rechecked during the wait. Public Profile
access requires app allowlisting; its OAuth app is created through Business
Details and authorized with snapchat-profile-api. The current integration
uses the documented account sharing-policies GET and keeps scope diagnostics
separate from provider permission denial. No app approval was inferred or
profile flag enabled. References: [Get Started](https://www.developers.snap.com/marketing-api/Public-Profile-API/GetStarted),
[Authentication](https://www.developers.snap.com/marketing-api/Ads-API/authentication)
and [Profile Asset Management](https://developers.snap.com/marketing-api/Public-Profile-API/ProfileAssetManagement).

The retry still awaits the publisher's actual completion and coordinated
configuration window. Root continues without CUA or any Production mutation.

## Tool refresh exposes Snapchat; incremental scope request pending — 2026-12-20

The owner clarified that the first reconnect had completed; the earlier
Continue window came from a second click. Root did not treat that screenshot
as an unfinished first login. The connection permission read still recorded
the seven earlier scopes without either Snapchat scope. No further generic
reconnect was prescribed as a verified remedy.

Fresh public GET discovery advertises both Snapchat scopes among eight
resource scopes. An unauthenticated, read-only MCP tools/list probe returned
55 descriptors, including20 Snapchat descriptors with the expected OAuth
scope metadata. These are capability discovery checks, not account access,
release verification or publication evidence. No token was used or exported.

The owner's next screenshot exposed the existing Update tools control. After
the owner reported using Update tools and then reconnecting, all20 Snapchat
tools became available in this chat. The new discovery milestone is complete.
The permission record nevertheless still listed the seven earlier scopes.

The first connected mezan_snapchat_capabilities call returned UNAUTHORIZED
with action TRIGGER_REAUTHENTICATION, reason www_authenticate_reauth and
requested_scopes [mezan:read, mezan:snapchat_ads:read]. No native account
data was returned and neither Snapchat grant is claimed issued. This is a
concrete incremental OAuth request, distinct from merely reconnecting the
previous tool set. Root asked whether the actual reauthorization prompt is
visible; wait for that answer rather than repeating generic reconnects.

Compact facts and limits are in connector-scope-refresh-20261220.json. Root
has made no Live binding, database, governed source, lease, ad or financial
write and has not entered the publisher's CUA window. Owner binding and the
Public Profile provider approval remain separate pending gates. The next safe
action is to finish the new scope request if surfaced, re-read granted scopes,
and retry only the read capability call. If no prompt appears, inspect the
current app's OAuth scope request/settings before asking for another reconnect.

The owner then confirmed no new prompt appeared and supplied successful
return-to-ChatGPT settings screenshots. Looking up the exact app reference
visible in that UI confirmed the same Primary link and unchanged seven scopes;
the name lookup was not selecting a different connection. Do not ask for more
generic reconnects or treat missing consent UI alone as the defect: Auth0 may
skip first-party consent, while RBAC/client grant policy can constrain scopes.
The actual authorize request, API RBAC state and applicable owner/client grants
have not yet been inspected. [Auth0 scopes](https://auth0.com/docs/get-started/apis/scopes)
and [Auth0 authorization guide](https://auth0.com/blog/auth0-authorization-guide-scopes-roles-client-grants/)
are the diagnostic references, not evidence of this tenant's current settings.

Root requested a short, explicitly coordinated Auth0 read-only CUA window at
the publisher's next suitable pause or final handoff. No grant or Live write
was included in that request. Continue the tenant/client inspection there;
do not alter RBAC or substitute permissions claims to bypass required scopes.

## Requested Auth0 inspection: public checks complete, admin window pending

On the owner's next explicit inspection request, Root rechecked the shared
window. Publishing2547 was handed to the WhatsApp publisher before its lease;
the coordinator explicitly deferred both monitoring and Auth0 CUA until the
actual newer GREEN + official verify3 + actual statusfalse handoff. Root has
not opened CUA or relied on a historical inactive lease result in this step.

The public issuer discovery GET succeeded and matches the configured issuer,
authorization endpoint and token endpoint. It advertises standard OIDC scopes,
omitting existing working Google/product API scopes as well as Snapchat; this
list is not evidence that the custom Snapchat API permissions are absent.
A targeted source search found no Auth0 provisioning/action/client-grant
configuration in .github, scripts, docs or backend. No source edit or scope
policy workaround was made. Administrative RBAC, client access policy, owner
permissions and the real authorize request remain uninspected pending the
coordinated window. The requested inspection is not claimed complete.

The scope/binding error separation was subsequently checked against the last
formally verified shared source A393c8e9c15cf805b80e3e712b66e753bdd223bfc,
not only an old checkout. GitHub returned snapchat.py blob
f01b6062ec67c5bb1b0bc210adc6a7ad10c48d6a and gateway.py blob
d600ee14ba4a61f51fa6ff28b0e397af577a3f76; both exactly match the local Git blobs.
The actor resolver checks OAuth scopes before binding lookup. The gateway
attaches incremental OAuth challenges only to Snapchat read/write scope
failures; owner-binding failures remain distinct. No source/security change
is warranted from that check alone. Root requested a bounded two-minute
Auth0-only read pause if the publisher can explicitly yield CUA; the
coordinator acknowledged the request but has not yet granted a start time.

## Publisher manual browser takeover pending; Auth0 pause declined

The publisher explicitly declined the bounded Auth0 pause. The coordinator
reports its lease prepared20:29:57Z and last successful prepublish20:40:40Z,
but no Publish click/new deployment proof. These are delegated historical
gate results, not a new Root Guard read or permission to reuse the lease.

Root independently read the publisher chat's tool history and verified a
successful requestUserTakeover('other') following markHandoff on its Portal
tab. The publisher asks the owner to restore/open Code and return browser
control. Manual takeover is pending; Root must make no CUA calls while that
step is outstanding and must not operate Portal, Code or Auth0 during it.
Root has made no browser or Production write in this inspection turn.

The exact next dependency is the owner's requested browser restoration in the
publisher chat, then that publisher's actual verified completion and explicit
coordinated Auth0 window. A generic reconnect or Root chat continuation does
not clear the foreign lease or establish that handoff. Administrative Auth0
inspection remains incomplete; all completed evidence and pending grant checks
are preserved in connector-scope-refresh-20261220.json.

## Publisher financial review hold — 2026-12-21 Asia/Riyadh

The coordinator reports an owner balance-discrepancy complaint and a hold on
additional publishing/activation pending diagnosis. Manual browser takeover
remains pending, the present lease state is unread, and no newer GREEN,
verify3/statusfalse or CUA handoff has been received. The coordinator's limited
read of an older runtime/snapshot is not financial acceptance or replica-wide
proof. Root has not restored the browser, operated a guard, touched the foreign
lease or read/written financial data in response.

The only new functional check was Plugin Management permission inspection at
2026-12-20T21:01:57Z (Dec21 Asia/Riyadh): the same Primary link still records
seven scopes without Snapchat read/write, and20 Snapchat tools remain exposed.
No connected Snapchat call was repeated without a grant change.

Continue only after the publisher's manual takeover is returned and an
explicit coordinated handoff establishes a safe current lease state. If a
new publication actually occurs, require its formal completion proof; if the
publisher instead closes its unstarted window, do not invent a need to publish
merely to unblock an Auth0 read. Root must not close or restore that window on
its behalf. Administrative Auth0 inspection and Live binding remain pending;
no additional generic reconnect is requested from the owner.

## Publication-only authorization restored — 2026-12-21 Asia/Riyadh

The coordinator independently verified the owner's newer approval in the
publisher chat to publish the frozen bundle for statement printing/review.
Only the publication hold was lifted. The balance investigation and limits
on financial actions, activation and sending remain in force. This relayed
authorization is not a new Root deployment instruction or authority over the
publisher's lease, and no duplicate publication approval is requested.

Manual takeover still has not returned according to the publisher; no CUA or
Live window, newer GREEN/verify/statusfalse or fresh lease state was handed
to Root. Auth0 administrative reads and Live binding therefore remain pending.
Root has made no browser, grant, environment, source, lease or Production write.
Await the explicit safe handoff; do not restore/abort or publish on its behalf.

## Manual control returned to publisher; exclusive release window continues

The owner returned browser control to the publisher. The coordinator relayed
its new actual Guard status at2026-12-20T21:24:14Z: active=true for that
publisher's same prepared bundle. This supersedes the earlier unread lease
state and pending-manual-return condition; Root did not run the status command.

The window remains exclusive to its final gate, single publication and
verification. It is not an Auth0 or Live configuration handoff. Root continues
without CUA or configuration changes until the explicit newer GREEN,
official verify3 and actual statusfalse handoff. No additional owner browser
restoration or publication approval is requested by Root.

## Shared2547 formally published; Auth0 read window queued

The authorized coordinator relayed the publisher's successful full verification
and actual statusfalse for event96f337d4-d36f-5cfe-8112-dd3e6ae9f4b6. New GREEN
was Dec21 00:40 Asia/Riyadh/platform2e4b4e2; unchanged official verify finished
2026-12-20T22:00:38.630366Z with exit0/verified=true/checks3 and784 frontend
requests per round. The exact identity is A27a80a12c7b674d8ae03873efc6ce58ff0cd2d7a /
Dc6a40a9a17ced4efed7033b83ac98c48b8d9afe8 /
rg5-e851bd189d9907c7a587bc8035b7ddbce7103ca9059a336a90f7cf6db900bc77.

Root independently read GitHub PR2547's natural merge and tracked release
intent, and the coordinator's exact safe receipt comment. These corroborate
the identities and reported receipt metadata. Root did not rerun Guard verify,
read the remote receipt file or recompute its filesystem hash. The new source
manifest retains the reviewed gateway and Snapchat blobs, so the scope/binding
diagnostic boundary is unchanged. Metadata and limits are retained in
shared-publication-c6a40a9a-20261221.json.

Formal release completion does not establish balance/statement acceptance or
permission to activate sending, make financial corrections or launch paid ads.
The coordinator scheduled an explicit-release functional reader window, then
a five-minute monitoring Native window, then a separately coordinated five-
minute Auth0 read-only window. Root requested/acknowledged its place but has
not received a start cue. Do not start CUA or save Live until that cue; no
Root source, environment, database, grant, financial or advertising write occurred.

## Auth0 read window returned after connection failure — 2026-12-21

The coordinator explicitly granted Auth0-only read access from
2026-12-20T22:22:06Z through22:27:06Z. Root received the cue after continuity
restoration, checked the clock at22:25:26Z and attempted the existing tab
immediately. rewriteDocumentation reported an inactive-kernel reset without
execution. Two standalone getTab calls for the known Auth0 tab then timed out
after20 and15 seconds, resetting the kernel without returning any initial UI.
No RBAC state, access policy, requested authorize scopes or user/client grant
was read. No new cause is established from those failures.

Root closed its CUA activity and explicitly returned the window to the
authorized coordinator at22:26:15Z, before its end. No Portal/Code operation,
grant, Live/environment, database, source, lease, financial or advertising
write occurred. Do not start another browser action in the returned window;
the next read requires restored browser connectivity and a new explicit cue.

An independent existing-connection metadata read at22:21:54.653370Z succeeded:
mezan_google_ads_accounts returned one expected store account from
mezan_google_ads_connections. This establishes that the current caller can
resolve the existing approved store context. It does not independently reveal
the exact OAuth subject, distinguish database binding from environment fallback,
prove Google provider availability or accept the separate Snapchat binding.
No account identifiers or identity tuple values are stored in this checkpoint.

Twenty Snapchat tools remain exposed, while the last Primary scope read still
lacks both Snapchat scopes. The next substantive action remains direct Auth0
administrative inspection, followed only by an evidenced minimal correction.
No additional generic reconnect or paid test was requested. The chronological
manual-control/lease entries above are superseded by formal2547 completion and
this explicitly closed read attempt; they are retained as historical evidence.

## Direct Auth0 inspection and staged two-permission correction

On2026-12-21 Asia/Riyadh the owner explicitly stopped coordination with the
other chat. Root sent no further cross-chat message and performed no further
cross-chat wait. The Snapchat task continued directly. The Auth0 browser/tab
was successfully recovered using its known URL; no Portal/Code, source,
environment, database or release-lease operation was needed.

Direct settings show the correct Mezan MCP API with eight definitions, RBAC
disabled, User-delegated Access set to Per-app authorization and Client Access
set to No apps allowed. The existing ChatGPT user-delegated grant with the six
previous Mezan API permissions lacks exactly the two Snapchat permissions.
Other visible ChatGPT grants have one permission each. No API policy, RBAC
toggle, global third-party default or machine-to-machine setting was changed.

The selected client's latest login and code-exchange logs correlate to its
recent reconnect flow, with identical subjects and the expected MCP audience.
The code-exchange log's scope field is null: it does not independently prove
the actual authorize-request scopes or an unscoped current tool token. The
selected-client correlation is not a substitute for matching the current
caller to the Live owner tuple before any later binding write. Raw log
credentials, identities and tuple values were not recorded.

Root staged only mezan:snapchat_ads:read and mezan:snapchat_ads:write in that
existing User-delegated Access form. All six previous permission selections
are unchanged; the eight selected chips were visually verified and Always
grant all permissions remains unchecked. Save is enabled but has NOT been
clicked: the persisted grant still reports six of eight. Tab9 was marked for
continuation at the ready Save action. Browser action-time confirmation is
required before this access expansion, even with the earlier general request.

Details and limits are in auth0-client-grant-review-20261221.json. The next
step is that specific save after confirmation, its persisted readback, then
verification of newly issued scopes and authenticated Snapchat reads. Live
owner binding and Snapchat Public Profile app/provider authorization remain
incomplete. No paid ad, budget, financial, source, database, Live/Test or
release write occurred. The old scheduling dependency is superseded by the
owner's explicit stop-coordination instruction.

## Owner reconnect retry: scopes accepted; native binding still blocks

The owner reported Snapchat connected and requested a fresh readiness check
on2026-12-21. The same Primary connection now records nine scopes, including
both mezan:snapchat_ads:read and mezan:snapchat_ads:write. This supersedes the
earlier unsaved Auth0 staging as the current activation blocker. Root did not
click that historical Save or claim the owner's external actions as its own.

The new connected mezan_snapchat_capabilities call passes the prior OAuth
scope gate and returns snapchat_mcp_binding_required / INVALID_ARGUMENT.
Existing Google connection metadata still resolves the expected store, but
does not prove the current exact subject or whether its binding came from
the database or environment. No further identical Snapchat call was made
without a binding change, and no upload or advertising write was attempted.

A fresh Git fetch of Production head860d903b9c844705a2370c164a285b68bf5759e2
shows the unchanged reviewed Snapchat blobf01b6062ec67c5bb1b0bc210adc6a7ad10c48d6a.
The resolver checks a stored binding before its environment fallback. The
observed error can represent an absent, disabled or mismatched binding; it
does not independently prove that a record or Secret is missing. This source
read is not deployed identity verification, and /app was not changed.

Root opened the correct project's Database page and its official viewer.
The viewer has no active Production connection. Its app name was prepared,
but its Mongo URL password field is empty. The page explicitly says app-name
access is for Preview and a Mongo URL is needed for live data. Root did not
substitute Preview for Production. One Copy Mongo URL attempt left the
documented browser clipboard empty; no URI was read, printed or persisted.
The Portal Database page and viewer form were marked for continuation.

The next safe step is the owner's manual connection in this official viewer,
followed by an exact binding/owner inspection. Any later write must preserve
unrelated grants, check current release status and obtain applicable browser
action-time confirmation. No current Guard status was run by Root. No Live,
Test, DB, source, release-lease, financial or advertising write occurred, and
no further cross-chat coordination was performed. No video file has been
supplied in this request. Full compact evidence is retained in
connector-binding-retry-20261221.json.

## Production login completed; complete binding catalog reviewed

The owner completed the requested database connection and returned control.
Root explicitly switched from the viewer's initial Preview mode to Production.
The first post-switch snapshot was still empty while loading; it was not used
as absence proof. The settled Production page shows one database and452
collections. After clearing the collection filter, a bounded DOM metadata read
returned all452 collection names. mezan_mcp_actor_bindings_v1 is not in that
complete visible catalog; three existing MCP product-operation collections are
visible. No binding collection or record was created, and unrelated records
were not exported or stored in this repository.

The remaining preparation requires current labeled Live Google/Snapchat binding
values and exact owner matching. Root attempted Secrets navigation and native
and DOM reads, but repeated CDP frame/evaluation/focus timeouts prevented the
current values from being read. A fresh same-browser Portal tab also failed;
its close attempt failed at focus emulation. The connected Production viewer
and existing Portal were marked for continuation. This is Portal control
failure, not a new OAuth or database-login failure; do not ask the owner to
repeat completed database authentication.

No current Guard status was read and no grant change is ready for Save. No
Live/Test, DB, source, release-lease, financial or advertising write occurred.
Evidence and limits are retained in production-binding-catalog-20261221.json.
Recover the existing Portal and open Manage > Secrets, then privately match
the current Live tuple and prepare only the documented Snapchat binding. Do
not guess a subject or create a new shared record that might shadow existing
Google/product grants. Cross-chat coordination remains stopped by the owner.

## Native owner and Guard reads recovered; Live save still pending

The native Portal path recovered after the owner's browser restoration. Root
privately read the labeled Live Finance owner binding: its exact six core
fields pass schema/enabled/actor-equals-tenant checks and match the previously
verified issuer/native owner. This is Finance evidence, not a read of Google's
different seven-field binding. No subject or other private value is stored.
The private in-memory values were later lost on browser reset and must be
reread from the current labeled Live row before preparing a save.

An authenticated mezan_finance_balances(section="status") call succeeded with
read_only=true. The source authorizer validates the exact current principal
tuple and active native owner role. No balances, parties or summaries were
requested, and no financial/cache write was performed. Returned single-read
runtime metadata identifies source df86102d76c056a9fe100857cead70ceba92ca72 and
release rg5-fe090bec7df3acd1d4c7c4f17021898407823849632f8914a713bd13cece792e.
This is not Root's official three-probe deployment verification or financial
acceptance. The original software release proof remains historical evidence.

Root opened its own Code terminal without touching existing terminals or user
buffers. A real read started at2026-12-21T19:49:19.897037+00:00: the unchanged
Guard status child exited0 with active=false, followed by a completed metadata
probe proving backend/.env exists and MEZAN_MCP_SNAPCHAT_OWNER_BINDING occurs
exactly once with an empty Preview value. Parent and child disabled Python
bytecode. No remote receipt file/hash was created; evidence is native terminal
output/readback. This status is historical and must be refreshed before save.
Do not append the completed placeholder again.

Add-custom-key navigation then stalled in focus/input timeouts and browser
resets. No current Live Snapchat value or ready-save form was verified, and no
Save was clicked. Current nine OAuth scopes remain sufficient to reach the
native binding gate; the latest Snapchat error is binding_required. Root has
not changed Live/Test, DB, source, lease, budgets, financial or advertising
state. No video was supplied/uploaded and no campaign was created.

Bounded evidence is in owner-binding-readiness-20261222.json. Next recover the
existing Secrets form, reread its labeled Live Finance tuple privately, prepare
only the eight-field Snapchat environment fallback, recheck current Guard
status, and obtain required browser action-time confirmation at the ready Save
action. Preserve Test and every unrelated grant; do not create a shadowing
common binding record or repeat completed OAuth/database authentication. Then
verify persisted and runtime-effective binding before provider reads/upload.
Cross-chat coordination remains stopped. Production changed by Root: no.
This documentation-only continuation branch MUST NOT be merged or deployed.
