# #267 continuation after paired-purpose provisioning

Design only, 2026-12-10. No executable continuation, deployment or Live request
is implemented by this document. Root reports the private Mezan workspace import
succeeded with exactly 8 settings; guarded publication and Live pairing remain
separate gates. The original OVH activation attempt still stopped at `prepare`.

## Decision: continue at the original prepare boundary

Use a new, explicitly named one-time owner wrapper. Load the original owner
module by its frozen SHA256 and reuse its authenticated host-stage, task,
backup-export, Windows-helper and final-proof functions. Do not call its `main`,
alter its duplicate-run check, modify the retained failure, or synthesize a
successful original `prepare` result.

The first allowed host stage is still **`prepare`**. The exact controller's
`prepare()` extracts/verifies the accepted bundle, installs/verifies the 101-file
worker, then calls `runtime_candidate()`. The reported missing-key failure was
at that last call, before helper/profile installation and image checking. After
the missing files are present, the same frozen stage can continue naturally:
`install_tree()` accepts existing exact bytes, and `extract_release()` verifies
an existing extraction rather than replacing it. No controller patch is needed.

Do not skip directly to `preflight` or `activate`: generated helpers, maintenance
units and the inactive profile have not yet been proved present.

Frozen local references, under `ops267/`:

| Source | SHA256 / role |
|---|---|
| `Activate-AMASI-267.py` | `586f1d8d906fd8c9228d6961950407c0ba0be7360e2a604c6dd62e3bf5b2717c`; `main`, `host_stage`, task/export/final-proof functions |
| `activate267_host.py` | `6d91df2e1490649c5ae6b5d60eba7fa4fbab4b09806cb7ce8325363660b017df`; `prepare`, `install_tree`, `extract_release`, `preflight`, `activate`, `finalize`, `safe_prior_task` |
| Original 20-member program ZIP | `f43430f8b96fe8c333dae7fc43d480715b0ce3d10e35bdf6feba44c2d20947bb` |
| `provision267_purpose_host.py` | `038307e1b07aeb0ddf37c2314c62bacca11524a15c7d93545eb21211597666f3`; exact purpose-journal semantics |
| `resume267_frontier_host.py` | `8315f3974a19eae394269994b58354892ed774510d80278a9e3d08349fad4291`; reusable read-only logic, **old inventory must not be used unchanged** |

All release checks bind SOURCE
`e478f1454ec6c8b28a5c9eb51e39ac53baf847dc`. Named paths are:

| Name | Exact path |
|---|---|
| Windows parent | `C:/Users/amasi/AppData/Local/AMASI/OVH-Setup/chatwoot-migration` |
| `NEW_WINDOWS` | Windows parent plus `/chatwoot-v2-267-e478f145` |
| `STAGE` | `/root/amasi-ovh-setup/stage-267-e478f145` |
| Original host program | STAGE plus `/program/activate267_host.py` |
| `PROFILE` | `/root/amasi-ovh-setup/profile-267-e478f145` |
| `TOOLS` | `/usr/local/lib/amasi-chatwoot-v2-267-e478f145` |
| `META_TOOLS` | `/usr/local/lib/amasi-chatwoot-meta-267` |
| Release worker | `/srv/amasi/chatwoot/runtime/accepted-e478f1454ec6c8b28a5c9eb51e39ac53baf847dc` |
| Activation switch journal | `/srv/amasi/chatwoot/unified-267-activation-e478f1454ec6c8b28a5c9eb51e39ac53baf847dc` |

The Windows backup task is `AMASI-OVH-Chatwoot-Active-Backup`. The new Meta units
are `amasi-meta-catalog-267.service` and `amasi-meta-catalog-267.timer` under the
original controller's unit directory.

## Immutable Windows admission evidence

Read the original
`activation-267-e478f145-owner-state.json` as protected regular single-link,
non-reparse bytes. Apply the strict `validate_owner_failure()` contract from the
frontier source: exact fields, source/package/image, `phase:inputs`, failed
`prepare`, `NO_SWITCH_STARTED`,
`ACCEPTED_RUNTIME_OR_PURPOSE_KEYS_REJECTED`, both activation flags false,
`safe_to_resume_old_task:true`, `partial_state_retained:false`, and no later
stage or prior-task-resume evidence. Preserve its exact bytes throughout.

Both Windows records are under the Windows parent above. Separately authenticate
`purpose-267-e478f145-owner-attempt.json`: phase complete,
original-record digest equal to the actual original bytes, expected request,
completed four-file host result and fresh 14-stage diagnostic. Compare its
ciphertext to the existing transfer file, SHA256
`17a0a78fc7feb2a19e5ece25640535506ea713a6b886f73e2d1a8ed4c507f640`.
Do not reinterpret a partial purpose attempt as complete.

Require the current Windows backup task exactly matches the retained original
snapshot, enabled and Ready, with original parent/helper pins and exporter.
If the scheduled backup is running, wait for its normal completion and obtain a
fresh check; do not disable it merely to satisfy admission. `NEW_WINDOWS` must
still be absent, including dangling links.

Create an exclusive **new** continuation record only after admission. It binds
the original-record hash, purpose-attempt hash, transfer hash, package/source,
fresh publication evidence and subsequent receipts. A proposed distinct name is
`activation-267-e478f145-continuation-v1.json`. Record intent before each external
operation. Any existing continuation record or uncertain SSH result requires
read-only diagnosis; there is no automatic repeat mode.

## Exact post-purpose OVH frontier

Authenticate host identity, all original 20 program members, predecessor profile,
90-file running worker, current loaded runtime, container/DB/ledger identities,
ownership and service state. Preserve observed 400 calls/$20 daily and 8 calls/
$1.50 per-turn limits and the approved 34-entry bank pins. Require no activation switch journal,
candidate-start marker, successor `PROFILE`, `TOOLS`, `META_TOOLS`, Meta units or
preserved 267 containers before the first new `prepare` call.

The old frontier admits five STAGE entries. The new admission must allow exactly
those five **plus the authenticated `purpose-provision-v1` directory**, not an
arbitrary extra path. Its exact successful inventory is:

| Entry | Required evidence |
|---|---|
| `lock` | Existing root-owned 0600 regular single-link file; nonbusy and unchanged |
| `intent.json` | Exact schema/source/request/recipient/nonce, exactly 4 target names, issuance within original request window; hashes of the original 6 credential files match current protected bytes |
| `sealed-payload.json` | Same binding and ciphertext; `installation_completed:false` is the intended durable-before-write format and must stay false |
| `sealed-transfer.json` | Closed successful host result: 4 files, old credentials preserved, original record untouched, no activation/provider call, no retry; ciphertext and bindings match the payload and owner packet |

The directory must be root-owned 0700 and every file root-owned 0600, regular, no symlink or
hardlink, with no extra entries. Reconstruct the canonical six-field owner
transfer from the completed host result and require its exact reported digest.
Retain the journal; never flip its sealed-payload flag or generate another key.

Run the unchanged 14-stage diagnostic again against all 10 credential files.
Maintain a private identity/content snapshot of those files through pairing and
the switch gates. Journal metadata is not, by itself, proof that current OVH
key bytes match Mezan Live; the signed probes below supply that missing link.

Read-only frontier work should use existing shared deployment/Meta locks and
bounded stdin-streamed source. Release those locks before invoking the original
controller, which acquires its own exclusive locks and repeats its stage guards.
Do not hold a shared lock while launching a stage that needs exclusive access.
Keep any new continuation proof/journal outside the exact 20-member `program`
directory and outside STAGE's reviewed six-entry inventory.

## Reuse the accepted cached inputs

Verify local `AMASI-267-Verified-Inputs` and remote STAGE copies before use:

- Bundle 760,793,248 bytes, SHA256
  `fdee68dcec631ef9af1b8f213dd2bd28a494ac92714cbfcd6fa8c5bef7956feb`.
- Manifest 680 bytes, SHA256
  `5fe65c8f632fe4158ddb616a69695c8e29aae2e058aab58a07231e953239aa8d`.
- Original package 130,423 bytes with its frozen pin; existing accepted extraction,
  receipt, image archive and 101-file worker/provenance must verify completely.

Skip the old `download_asset()` and `transfer()` calls. A missing or changed
cache is a review condition, not permission to silently download, rebuild or
replace another release. The original controller may load the exact cached image
if absent; that is not a source rebuild or republish.

## Fresh Live paired proof

First require the **new** Mezan deployment's official verifier and inactive
ReleaseGuard, still bound to M `3de3df2dc2f4f524bcde1ec43cf44c2e3e712e10` and A3
`63fc1ab62ca7dbb553ef0c822673f09e178fcfb1`. The workspace apply receipt alone is
insufficient. Through the existing authenticated owner session, require HTTP 200,
no-store and exactly `{"sales_handoff_enabled":true}` from
`/api/orders-v2/assisted-salla/manual-draft/handoffs/capability`.

Immediately before requesting the actual OVH activation, execute one bounded
four-request probe from OVH's current protected source credentials. Each scoped
POST uses the exact raw body `{}`, fixed TLS origin `https://mezansalla.com`,
separate purpose key/ID, fresh nonce and the reviewed HMAC framing:

| Route | Positive acceptance | Negative control |
|---|---|---|
| `/api/internal/whatsapp/product-commercial/read` | HTTP 200, exact advisory envelope, request digest matches `{}`, `status:unavailable`, `products:[]`, fresh timezone-aware `as_of` within accepted -10..30 second window | Fresh nonce/bad 64-hex signature: 401, exactly `{"detail":"service_unauthorized"}` |
| `/api/internal/whatsapp/sales-handoffs/record` | HTTP 400, exactly `{"detail":{"code":"invalid_sales_handoff"}}` | Fresh nonce/bad 64-hex signature: 401, exactly `{"detail":{"code":"service_unauthorized"}}` |

Require JSON MIME/no-store; reject redirects, unexpected fields/codes, HTML,
oversized responses, timeouts and ambiguous transport. No automatic retries.
Normal runtime clients reject `{}` locally, so this requires a separate bounded
operator probe using the same signing primitive, not their normal read/write API.

These checks are business-nonmutating, **not literally write-free**: positives
reserve hashed nonces (TTL 601 seconds), and sales increments a rate bucket (TTL 180 seconds).
They do not access/create handoff/order/financial records. They establish key/
route pairing, not useful product data, handoff insertion, all backend replicas
or loaded bot credentials. Never print signatures, nonces, key IDs, owner IDs,
private hashes or raw responses. See `PURPOSE-LIVE-PROOF-CONTRACT.md` and its
exact-M source cache; independent review confirmed those primary-source contracts.

Place this probe after lengthy preparation/backup/preflight work so success is a
fresh observation at the activation boundary. Bind its sanitized receipt to the
continuation attempt, publication identity and unchanged private credential
snapshot. A failed probe leaves Windows backups enabled and prevents activation.

## Preserve the original successful stage sequence

1. Original `prepare`; store its actual result in the new record only.
2. Original `capture-prior-backup`, then actual original Windows off-host export.
3. Original `windows-bundle` validation and original `preflight`.
4. Fresh task, expected prepared-state and credential checks, then the Live
   pairing probe above. The initial absence gate applies only before `prepare`;
   later checks must verify the exact newly created helpers/profile and stage
   receipts rather than reject those expected files.
5. Persist disable intent; disable the unchanged Windows task through the
   original task function. Persist activation intent before original `activate`.
6. Require actual loaded-runtime/Meta/new-backup proof. Install original generated
   Windows helpers; switch the still-disabled task; export actual new ciphertext.
7. Original `finalize`, original strict `final_proof`, then enable the preserved
   task. Original record bytes must still match at completion.

Retain original failure/rollback rules: do not automatically resume an old task
after an unknown activation outcome or any candidate-start intent. Resume is
allowed only by the original validated safe-prior proof and exact unchanged task
state. Finalize remains after verified off-host export; never release ingress
early. Handset verification remains false until the controlled WhatsApp test.

## Remaining implementation/evidence gaps

No continuation executable or post-purpose frontier implementation exists yet.
Before delivering one, test exact admitted records/journal, rejection of every
partial or extra state, cache reuse without network transfer, original-record
byte preservation, no repeated stages after ambiguous SSH, task preservation,
private paired proof/negative controls, and unchanged controller/final gates.

Actual new Mezan publication, owner capability and OVH signed pair proof are not
established by this plan. The original controller's `loaded_runtime()` already
compares all 10 worker-mounted purpose values against their protected source
files when the accepted successor release is running, and rechecks process and
runtime identity afterward. Reuse that exact proof with an unchanged private
source snapshot; no additional `/proc` credential reader is needed.
`verify_effective_credentials()` separately proves the effective path bindings.
Neither check alone proves Mezan Live accepts those values: retain the fresh
Live pairing gate and its separate evidence limits.
