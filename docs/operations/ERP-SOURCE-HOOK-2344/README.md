# ERP source hook candidate — issue2344

This task prepares a Mezan release candidate for the already installed,
independently hosted accounting monitor. It does not activate the source.
Production has not changed, neither ERP endpoint is claimed to be available,
and no live service grant has been provisioned by this task.

## Reviewed source scope

The branch starts at Production `9fa90163cf70d0a660d5280d4b7959b90fa66eeb`
on `hotfix/prod-snap-meta-final`. Twenty producer, test and workflow files are
transplanted byte-for-byte from accepted Draft PR2343 commit
`3335ea3c61fed04e803a64d35e731476502721db`. The original full-order producer
from issue2341 is included. `PROVENANCE.json` pins their Git blobs and SHA256s.
Historical upstream docstrings describing a future/unmounted hook remain
unchanged so that the producer transplant is auditable.

The only existing production file modified is `backend/server.py`. Two explicit
mounts are placed after the existing WhatsApp and manual-handoff mounts and
before the real `app.include_router(api)` snapshot. Existing routes, session
security, integration binding, encrypted tokens, financial rules, release
controls and the tracked Release v5 intent remain unchanged.

| Setting | Default | Effect when fully configured |
| --- | --- | --- |
| `MEZAN_ERP_SOURCE_ENABLED` | `0` | Mount original-order read source |
| `MEZAN_ERP_PERIOD_SOURCE_ENABLED` | `0` | Mount independent period inventory; requires the original source grant |

With both flags unset or `0`, no source route is mounted and no database,
credential, provider or scheduler operation occurs. Enabling a scope with an
invalid or incomplete grant stops startup with a fixed configuration error.
Mounting valid scopes creates only router objects and Mongo collection handles;
it does not read the owner, decrypt a token or contact Salla during startup.

The resulting candidate routes are signed POST envelopes:
`/api/internal/erp/original-order` and `/api/internal/erp/order-period`.
They reject browser cookies and Authorization headers. The source service uses
only fixed Salla GET reads with the existing encrypted merchant token in Mezan.
It neither exports that token nor refreshes it. The only source-side writes are
bounded nonce/rate metadata in `erp_order_source_nonces` and
`erp_order_source_rates`. Period headers prove inventory coverage only; they
never prove a paid order or completed accounting effect.

## Acceptance scope and limits

The new mount suite parses and executes the exact top-level server statements,
including `app.include_router(api)`, using real FastAPI routing and isolated
synthetic dependencies. It verifies ordering, absent routes while disabled,
independent switches, invalid-config refusal, preserved existing API routing,
rejection of browser credentials and signed original/period reads. The signed
case exercises the actual production crypto helper, original source service,
source reader and period service; the original provider is a real local HTTP
server. No synthetic key, token or buyer marker may appear in diagnostics.

This focused test deliberately does not import the whole application startup,
which owns unrelated integrations and schedulers. It is not evidence of a live
production route or an actual-owner service binding. The new hosted workflow
uses the exact relevant pins from `backend/requirements.txt`, the unchanged
repository conftest, all accepted source tests and real MongoDB. It requires
at least130 executed cases, including the signed mount test, with no failures,
errors or skips. Historical118-test acceptance from PR2343 is separate evidence.

Local static regression: the actual-server ordering test failed before the hook
and passed after it. Both shape/provenance tests pass. This scratch environment
does not contain pytest, pymongo or motor; runtime/Mongo results must come from
the hosted candidate workflow, not from a local skip or substitute package.

Hosted acceptance on source `8f38291781a75ee6071e56a4005888dec8e35809`
passed run48814857577/job150087688157:130 tests and26 subtests, with zero
skips, errors or failures. The exact-source and production dependency checks,
signed actual-mount test and real Mongo cases all executed. The first run's
five new-harness failures were corrected by testing route presence through
HTTP401/404 and supplying the original verifier's required ISO timestamp;
producer and runtime bytes were unchanged. The independent period workflow
48814857589 also passed on that source. These results do not activate a route,
verify a real owner or freeze a Release v5 pair.

## Concrete source grant preparation — not executed

1. On an authorized Mezan host/session, verify the actual active owner by the
   canonical `users.id` and its one connected Salla integration. Verify the
   compiled tenant/company/store binding, nonexpired encrypted token and
   `token_revision`. Reject duplicate, revoked or ambiguous merchant bindings.
   Do not infer the owner ID from the ERP login email, a store number or a
   screenshot. Store only sanitized verification status in the task record.
2. Prepare a separate service-purpose key ID and32-byte random HMAC secret in
   the hosts' protected secret stores. The same purpose key is installed on
   Mezan and the independent monitor; no merchant access token, refresh token,
   OAuth client secret or Mezan encryption key crosses that boundary. Do not
   print the secret or put it in a repository, issue, command history or log.
3. Validate, while disabled, the required Mezan settings:
   `MEZAN_ERP_SOURCE_OWNER_ID`, `MEZAN_ERP_SOURCE_KEY_ID`,
   `MEZAN_ERP_SOURCE_HMAC_KEY` (64hex characters),
   `MEZAN_ERP_SOURCE_TENANT_ID`, `MEZAN_ERP_SOURCE_COMPANY`, and
   `MEZAN_ERP_SOURCE_STORE_ID`. Keep both enable flags at `0` until the exact
   governed source release and independent monitor grant are ready.
4. Prepare the monitor grant with the same verified owner/store/tenant/company
   and purpose key, pinned Mezan origin and distinct original/period paths.
   Preserve financial posting disabled. The shared source budget is six
   requests per60seconds across both endpoints, so the monitor must pace
   inventory/detail requests and defer429 responses instead of burning a
   per-order retry budget. A completed inventory is at most31days/5000orders;
   a long hydration run retains each verified source observation timestamp.
5. After a separately authorized, verified release and scoped configuration
   activation, run a small explicit period and complete-order source read.
   Verify signatures, exact scope, no browser credentials, fresh owner binding,
   no token export, bounded metadata and independent monitor evidence. An
   incomplete read stays incomplete; no source coverage or accounting result
   is inferred from merely opening the page. Reversal disables both source
   flags and the monitor worker without deleting saved reviews or source data.

No grant or enablement command is supplied here because the actual owner and
host secret configuration have not been privately verified by this task.

## Exact next Release v5 work

Keep this branch and PR Draft until the mount/real-Mongo gate and scoped review
pass on the exact head. Re-read Production, issue1006, this task and current
AGENTS before choosing a final source commit A; preserve any newer unrelated
production changes. This WIP source is not a frozen release pair.

Before changing `/app` or starting a release rehearsal, run the unchanged
`python scripts/production_release_guard.py status` there and require
`active:false`. Do not create or reuse a lease during dependency/toolchain
bootstrap or clean-clone rehearsal. Build the reviewed source A with the
governed Node22.23.2/Yarn1.22.22 path, validate the source and package artifacts,
then freeze `release/release-intent-v5.json` as intent-only commit B. Do not
squash, rebase or edit that frozen pair. Require exact-B CI and the official
configured adapter rehearsal before an authorized publication handoff.

This task does not authorize or perform merge, shared workspace change,
rehearsal, lease, deployment or grant activation. The subsequent release owner
must use the actual guard's prepare/prepublish sequence only when authorized;
a successful publication requires a newer explicit Deployment Succeeded,
the unchanged official three-probe verify command and inactive own lease.
Only then may the separate source-provisioning result be called live.
