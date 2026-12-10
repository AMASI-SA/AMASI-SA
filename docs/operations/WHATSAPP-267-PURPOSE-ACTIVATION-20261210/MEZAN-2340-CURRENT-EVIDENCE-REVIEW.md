## Current readback update — 10 December 2026

The authenticated publisher workspace is now accessible. Actual fixed-path reads prove both reported historical verifier stdout/stderr files are absent, while HEAD is exact M, tracked source is clean, and the exact reviewed intent/runtime hashes are present. The existing operation mutex was acquired without creation and the release lease was absent. The current public health has exact A2/runtime identity and a later boot; the owner capability returns `sales_handoff_enabled=true`. See `ACTUAL-MEZAN-2340-CURRENT-READBACK.json`. No production state changed.

The continuation remains unbound. A distinct current three-round observer and successor pairing contract are under review; no historical timestamp, stdout digest or verification receipt will be reconstructed. The owner outer handler was corrected to retain an unknown result if execution unexpectedly escapes. Root reran owner18 plus host11 tests, all29 passed. The following sections preserve the earlier review and its then-available evidence.

# Mezan 2340: current evidence acquisition review

## Status and scope

This is a design review, not an executable observer or an activation admission.
The Rubyopt revision has an owner-reported `PREPARE_PREFLIGHT_PASS` and profile
`1ec5371a31adcc32b882a8fe50a6a44ed9be233ce4ae09c51a464a63d9d7c939`.
That result did not activate the bot or attest Mezan publication.

At this review's latest GitHub read, PR 2340 still had six comments. Its newest
comment was the evidence request below, with no subsequent publisher response.
The reviewed task/draft branch trees did not contain the verifier output.
This establishes an evidence gap, not a failed Mezan deployment.

- Publisher's final report: https://github.com/AMASI-SA/AMASI-SA/pull/2340#issuecomment-7590620977
- Request for recoverable evidence: https://github.com/AMASI-SA/AMASI-SA/pull/2340#issuecomment-7594084127
- CSA coordination: https://github.com/AMASI-SA/MEZAN-CUSTOMER-SERVICE/issues/271#issuecomment-7592222506
- Historical official output reportedly retained at `/tmp/mezan2340-production-verify-2.json`, with stderr beside it as `/tmp/mezan2340-production-verify-2.err`.

The publisher reports an explicit successful deployment, official verification
exit zero with three rounds, and an inactive guard. These remain attributed
publisher observations. A new collector must not convert that report into an
independently observed historical stdout digest, completion timestamp, platform
UUID, or current lease state.

## Exact reviewed target and source authority

| Item | Exact value |
| --- | --- |
| Origin | `https://mezansalla.com` |
| Source A2 | `83006c0f0c42970a0a31e8d796f6ecf871267358` |
| Source base J | `3de3df2dc2f4f524bcde1ec43cf44c2e3e712e10` |
| Intent B2 | `cb3851b551c92fe5df4b8a6a0f7c2b86bfec2a65` |
| Reviewed merge M | `9fa90163cf70d0a660d5280d4b7959b90fa66eeb` |
| B2/M tree | `6f936066c7a5da0389617f2b0de28f59ca2ac79a` |
| Runtime release | `rg5-e27b43a52a808f51bff58ced0882736ce95ddb1bebe1f4bdd5173530cfda4fb9` |
| Frontend artifact tree | `da4a2a3bcd09b40776461ffde38987db711fe9ad679dc7978bd4dd8c4a90b652` |
| Intent Git blob | `44f6a9d63bf0ad61e0fd418091d868e464737b16` (1,656,599 UTF-8 bytes) |
| Official guard Git blob | `bc03ccfae879dcfcad3fa80a7dc5e63c5aa98252` |
| Official guard SHA256 | `4e56f1f60f5f79931658b8f95a0aeb2269471025ca84f7e5b651cd284806349a` (68,995 bytes) |

The A2 guard is byte-identical to the already reviewed local
`mezan-production-release-guard-M.py`. Its imported project dependencies are
`backend/frontend_build_identity.py` and `backend/release_protocol_v5.py`.
Their retrieved Git blobs are respectively
`e7be1fa9a21e9312544f38b0e5f5b309cbdc165d` and
`a68993d04a654c4fea62f0bf15b61620946b8080`.
Any eventual collector build must authenticate all three raw source files and
the exact intent bytes before compiling anything. Merely trusting an input's
self-declared digest is insufficient.

## Minimum useful current-state collector

Use one separately reviewed, versioned collector with a prospective schema such
as `amasi267_mezan_current_public_observation_v1`. It must have no `--publish`,
`--renew`, `--activate`, or lease-management operation. This document does not
create or authorize a new pairing schema.

1. Authenticate the exact intent and unchanged three-source dependency closure.
   Strictly parse JSON without duplicate fields or non-finite values. Compile
   authenticated bytes with bytecode disabled; never import ambient project
   modules or execute `main`.
2. Validate the embedded expected evidence using the unchanged pure helpers:
   `canonical_identity_core`, `deterministic_release_id`,
   `_validate_frontend_evidence`, and guard `_runtime_source_summaries`.
   Compare all target constants above. Do not call
   `_validated_runtime_identity` or `_read_reviewed_runtime_identity` on a
   different machine: those functions verify local package/Git files which an
   off-platform observer does not possess.
3. Reconstruct the exact health expectation as the official verifier does:
   identity kind/schema, release/source/base/branch/protocol, critical hashes,
   embedded frontend build/reproducibility proof, and the exact compact Backend
   and release-control source summaries. The expected value comes from the
   pinned reviewed intent, never from the response being checked.
4. Perform three complete rounds using unchanged `_health_payload` and
   `_verify_public_frontend`. Require health `ok=true`, exact source and alias,
   all five verification booleans, and exact expected identity fields. Require
   the exact frontend request list produced from the pinned intent, not only
   its count. The reviewed contract contains 772 frontend requests per round;
   all canonical/cache-busted hashes, build-meta JSON/MIME, shell cache rules
   and retirement-service-worker checks remain intact. Preserve the normal
   two-second separation. Record every round's actual boot, timestamps and
   complete sanitized frontend result. Repeated equal boot timestamps are
   valid; never invent three distinct boots.
5. Validate each boot as a timezone-aware actual response value, not in the
   future beyond the existing five-minute skew. The publisher-reported
   preparation time may be retained with its provenance, but must not be
   represented as a locally observed lease. A final health read can detect
   identity drift during the last frontend sweep. Report a changed boot
   explicitly; do not claim stable configuration merely from code identity.
6. Emit a bounded new receipt with real collector start/completion timestamps,
   actual completed rounds, target/source/intent/collector hashes, explicit
   omitted checks, and fixed failure codes. Save bytes once without overwriting
   prior artifacts. Hash the newly produced receipt; label that hash as this
   collector's output, never the historical official stdout hash.

The source functions issue only HTTPS GETs to the fixed origin, disable
redirects, and validate exact final URLs. No cookies, purpose keys, Authorization
headers, provider calls, order routes, POSTs, settings writes, or deployment
controls are needed. The original functions have per-request timeouts, but a
separate total deadline and progress output are needed because one official
three-round run was reported to take about 917 seconds. Do not truncate the
sweeps merely to meet a short wrapper timeout. The collector should report
partial completion on interruption, with no automatic retry.

The unchanged guard imports `fcntl`; run this version on Linux. An already
authorized Windows-to-OVH SSH transport could execute authenticated source from
stdin without changing the bot, but cannot read Emergent's `/app` lease or
platform settings. A direct Windows port would be a separate reviewed change.
“Read-only” means no application/configuration/deployment mutation; ordinary
HTTP access logging and locally saved evidence still occur.

## Evidence the public collector cannot establish

| Evidence | Status / legitimate acquisition |
| --- | --- |
| Current runtime and public frontend | Obtain from the complete collector above. |
| Historical official stdout and exact completion time | Read the actual retained files and surrounding owner execution receipt. File mtime or GitHub comment time is not verification completion time. |
| Platform deployment UUID and explicit platform event | Obtain from actual authorized platform readback; neither is exposed by the official guard's JSON. |
| Current inactive lease | Read actual `/app` guard state through its owner/workspace. Do not fabricate it from health or publisher silence. For strict read-only collection, inspect under the existing operation-lock inode; do not create a new mutex or call lifecycle functions. |
| Fresh sales-handoff owner capability | Authenticated owner GET described below. |
| Exact OVH-to-Mezan private pair compatibility | The separately reviewed bounded pairing operation, with actual current responses and unchanged private keys. |

The official `verify` function needs an active lease and removes it on success.
It is therefore not a read-only fallback when the publisher has already closed
the lease. It also deduplicates its three rounds' boot timestamps, and emits
neither `verified_at` nor a platform deployment UUID.

## Existing safe owner capability read

At A2, `backend/salla_order_creation/manual_handoff_routes.py` Git blob
`3b9c1b830413c560a0ef1be302fbdbdae8d57ce6` defines the authenticated owner GET:

`https://mezansalla.com/api/orders-v2/assisted-salla/manual-draft/handoffs/capability`

Its handler calls `_owner(user)` and the configuration validator, then returns
only `sales_handoff_enabled` with the shared no-store headers. It performs no
handoff operation and invokes no purpose nonce/rate hook. A current `true`
establishes this capability's valid configuration and owner match. It does not
establish product-commercial enablement or equality to OVH's private keys.
Earlier reads at 01:18:19Z and 13:45:01Z concerned the older deployment; neither
is fresh proof for A2. No fresh capability result was obtained in this review.

Correct/bad-signed empty-body pairing requests are different: the reviewed
routes may claim authentication nonces or rate-limit slots. Preserve that
bounded operational pairing and describe those effects honestly; do not fold
it into a supposedly mutation-free public observer.

## Policy versus old implementation fields

AGENTS protocol v5 requires the actual authorized publish, explicit successful
deployment, official three-round verification of the exact intended identity,
and closure/inactive status of the matching lease. It does not require a
platform UUID, a stdout SHA256, or independent historical timestamps as named
fields. Those are additional evidentiary fields in the old 267 pairing module.

This distinction permits a separately reviewed future interface without
inventing historic fields. It does not permit silently weakening the existing
gate or saying a public collector independently proved inactive lease status.
The existing v1/v2 publication validators and old journal must remain frozen.
A complete public observation can support a future pairing decision alongside
properly attributed actual publication evidence and fresh capability/private
pair checks; it cannot by itself satisfy the frozen old publication contract
or replace missing lease/deployment evidence. Until the review selects and
validates that evidentiary transition, any continuation scaffold must stay
unbound and unable to dispatch stages.

## Available access during this review

The linked Mezan manifest call returned `finance_mcp_capacity_exceeded`, not a
release identity. The available public retrieval tool could not access the
cache-busted health URL. Neither result establishes production health failure.
The available browser inventory had no publisher/Emergent tab and no terminal
connector was available. No publication, activation, settings change, other
production mutation, or historical-proof reconstruction was performed here.
