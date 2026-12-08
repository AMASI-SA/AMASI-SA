# WhatsApp–Mezan connection activation — current checkpoint

Date: 2026-12-08. Status: Mezan production reads verified; remaining operator kit completed and independently verified. The other conversation owns the unified WhatsApp deployment.
User instruction: activate the Mezan connection for the WhatsApp bot. Latest steering: the other conversation publishes the unified repair; this conversation prepares the remaining Mezan connection work.
Task branch: `ops/whatsapp-mezan-connection-20261208`.
This branch contains operational evidence only. Do not deploy it or merge it into the frozen release.

## Completed directly

- Read the production deployment configuration and the matching clean /app workspace at `fbfc103ef6a8941af4ef0ffa6b2dad545941a24f`; official release guard reported inactive.
- Existing COMMERCIAL and OFFER_ECONOMICS settings and purpose-bound credentials were already configured. No credential was generated, replaced, exported or changed by this task.
- A fresh signed request to Mezan production returned HTTP 200 and the commercial snapshot schema.
- At 2026-12-08T17:43:57Z the returned snapshot was for 2026-12-08, 552 seconds old, freshness recent. The measured request took 0.474 seconds from the Emergent workspace.
- Snapshot status partial reflects incomplete/unknown advertising evidence. It does not represent a broken authenticated connection or a verified final profit.
- An invalid-signature control returned HTTP 401.
- The economics endpoint accepted an authenticated deliberately incomplete body and returned HTTP 200/unavailable. This proves authentication reachability only; no valid priced estimate was requested.
- PRODUCT_COMMERCIAL settings were absent at inspection.

See [production-read-proof.json](production-read-proof.json). No monetary amounts, owner identifiers, keys, signatures, customer data or private environment values are stored in this checkpoint.

## OVH boundary

Historical accepted OVH configuration explicitly enabled `mezan_catalog_enabled`, `v2_commercial_enabled` and `v2_offer_economics_enabled`. Historical R8 acceptance preserved that configuration. This is not fresh proof of today's loaded process.

The last documented R8 source `1d35fbfada134aad5536b3caad4cce9b7807cd64` lacks `v2_product_commercial_enabled`. Unified PR #242 source `23f377083f6369b8efebe2a8fe46672bea12c142` contains it, but was still unmerged at this checkpoint. Its finite composition rehearsal rejects commercial/economics/product-commercial readers when evidence_composition is enabled. Respect the current OVH operational acceptance; do not run historical R7/R8 activation scripts against a different source.

This session has no configured SSH identity, Tailscale access or OVH connector. The earlier owner-side read-only preflight is retained for the deployment owner; the latest instruction assigns unified publication to the other conversation. This task is no longer waiting for the user to run the SSH preflight. It prepares the Mezan-side operator bundle and hands actual host/configuration acceptance to that conversation.

A full [read-only preflight script](ovh_readonly_preflight.py) is preserved here. Syntax was checked with Python ast.parse (exit 0). It has not executed on OVH and must not be labelled a host verification.

## Current preparation handoff

Draft PR: https://github.com/AMASI-SA/AMASI-SA/pull/2335
Branch: `ops/whatsapp-commercial-readiness-20261208`.
Final handoff checkpoint: `d201fffc3ee043f252fe8963e993f1925083212e`.
Verified tool source: `0faabe65bfdc775bb4f861908a27131e3fe0a07b`.
Bundle digest: `6d600156098fb4f8b054020690c81ea285804ac26138be5d7278a836b92f1302`.
Operator instructions: `ops/whatsapp_commercial/README.md`.
Canonical preparation status: `ops/whatsapp_commercial/STATUS.md`.

The kit provides an offline credential plan/private bundle preparer, a bounded signed product endpoint check, and read-only cache readiness with explicit bounded priming from existing completed jobs. It does not publish, restart, create reports, rebuild inventory, or alter live credentials. Its source import is pinned to six verified files from the accepted Mezan deployment.

Final isolated Mongo CI [48130079794](https://github.com/AMASI-SA/AMASI-SA/actions/runs/48130079794) executed **70/70 tests successfully with zero skips** on the verified tool source. The initial index-metadata incompatibility was corrected against exact Motor/PyMongo versions; the final regression includes the real Mongo projection, zero-write preview, bounded four-job apply/readback and specific superseded-generation rejection. Independent source review is complete. The final documentation commit adds only status/CI receipts after the tested source, preserving all manifest-bound bytes. This establishes operator-kit verification, not live bot activation.

Read-only GitHub refresh also confirmed unified WhatsApp #242 is merged at `b29cf4c5b7558c7bf8685c067d5b270a30c196c8`, retaining reviewed candidate head `23f377083f6369b8efebe2a8fe46672bea12c142`. This does not establish its OVH deployment state.

## Next exact action

1. Use the completed [operator handoff](https://github.com/AMASI-SA/AMASI-SA/blob/d201fffc3ee043f252fe8963e993f1925083212e/ops/whatsapp_commercial/README.md) and [verification record](https://github.com/AMASI-SA/AMASI-SA/blob/d201fffc3ee043f252fe8963e993f1925083212e/ops/whatsapp_commercial/STATUS.md). No additional owner-side SSH output is awaited by this preparation task.
2. The unified deployment owner consumes the reviewed handoff, verifies the actual accepted source/configuration, retains existing commercial/economics keys, and activates the new product pair only if absent on both sides.
3. Preview existing derived observations; prime only explicitly selected eligible completed jobs if needed, then prove a signed read from the actual bot host and controlled bot usage. An authenticated Mezan read is not proof that the bot invoked the tool.
4. Respect the active deployment ownership and Mezan release guard for any configuration publication. This preparation does not own publication and requires no new approval for its remaining offline work.

## Durable references

- Mezan production release: https://github.com/AMASI-SA/AMASI-SA/pull/2334
- Production probe checkpoint commit: `bfb6bce7f202c4fb2db895992ced1bc59cd3ba91`.
- Preflight script checkpoint commit: `839d5cbdd1267b3a596fbe261dda70db9dfa735f`.
- Historical OVH activation contract: https://github.com/AMASI-SA/MEZAN-CUSTOMER-SERVICE/blob/f00c31b0022b2dc62b71b8b9f21e6d36c382ec81/infra/ovh/chatwoot-v2-open/activate_open_test_target.py
- Historical signed reads: https://github.com/AMASI-SA/MEZAN-CUSTOMER-SERVICE/blob/f00c31b0022b2dc62b71b8b9f21e6d36c382ec81/infra/ovh/chatwoot-v2/MEZAN_READ_EVIDENCE.md
- Current integration candidate: https://github.com/AMASI-SA/MEZAN-CUSTOMER-SERVICE/pull/242

Production configuration changed by this task: **no**.
Authenticated read probes reserved normal security nonces/rate counters only.
User authorization remains valid; the blocker is current host access/state, not another approval.
