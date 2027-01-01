# Marketplace Hub #2677 — phase 1, synthetic staging

## Current release authorization

The owner now explicitly requested completion, merge and publication. PM
[8285936112](https://github.com/AMASI-SA/AMASI-SA/pull/2680#issuecomment-8285936112)
accepted the catalog evidence and inventory-boundary slice atedbeaec7. The
current-base release is prepared separately on
`codex/marketplace-hub-release-6c357-linear`; the original development branch is
preserved for the next settlement-preview slice. See the current release record
in [MARKETPLACE-RELEASE-6C357](../operations/MARKETPLACE-RELEASE-6C357/STATUS.md).
Historical no-publication authorization statements below are superseded only
for the accepted code release. Channel network/write switches and every real
operational, financial or advertising action remain outside this release.

Branch: `codex/marketplace-hub-2677`. Base: `b3a5442b1bd5c7b1804ec22ac197799713f613d9`.
Production changed: **no**. No merge, deployment, synchronization or business write
is authorized. Private limited seller-console/read verification has a separate
owner approval; it does not activate the committed network or channel switches.
Latest fresh fetch observed production origin at
`0e42e04bd29ebad2734d4fc8abedffa865045391`. This isolated branch keeps
its reviewed b3a base; it has not been rebased, merged or prepared as a shared
release candidate. Coordination #2673 retains Qoyod #2692 as the next release
priority. We hold no release lease and do not access `/app` or another worker.

## Current PM follow-up — catalog preview and local Noon source recovery

### PM8238499517 /8251902794 /8282434196: evidence fix and inventory boundary

The owner resumed preparation/integration. Current work follows the latest
[evidence review](https://github.com/AMASI-SA/AMASI-SA/pull/2680#issuecomment-8238499517),
[positive counterpart](https://github.com/AMASI-SA/AMASI-SA/pull/2680#issuecomment-8251902794)
and [inventory coordination](https://github.com/AMASI-SA/AMASI-SA/pull/2680#issuecomment-8282434196).
The previous RED source remains remotely recoverable at
`db39c378de8b8390714a807e348c38e4f56c7905`. PM acceptance remains pending.

The collector now reconciles every supplied published row and observed-map
value before preparing drafts. Neither requested products nor successful
contexts establish coverage. Native identities and original BOM evidence are
retained, conflicts remain unknown, and complete coverage requires the explicit
qualified manifest. An unchanged/failed/unrequested listing cannot disappear.
Only the fixed constructed demo supplies an explicit closed-universe fixture;
the public planner no longer manufactures default observations.

Replay uses the reconciled union once. Only a single proved identity/BOM can be
overlaid with max(old, proposed); reductions alone never release capacity.
All-proved zero versions consume zero while their binding conflict still holds
the affected native draft. Equivalent rows deduplicate before the combined200
bound; overflow is rejected, never truncated with a complete flag.

Fresh coordinator integrated focused verification: **116 passed /exit0**, including
the15 evidence cases,11 inventory-boundary cases, prior exposure/batch/unit
cases and catalog HTTP access, in12.48 seconds.
The four original PM cases were first reproduced locally as **4 failed /exit1**
before the fix. Independent tests against the preserved db39 runtime reported
**13 failed /3 passed**, then **16 passed** on the new runtime (15 evidence cases
plus the existing unconfirmed-reduction regression). These counts are scoped
checks, not additional cases to add to the final broad run.

The new [inventory compatibility](INVENTORY-ATP-COMPATIBILITY.md) uses independent
synthetic snapshots only: net2 -> reservation/net1 -> delivery/net1, or the
alternative cancellation/net2. One existing offer remains counted, and at most
one additional unit is proposed to one approved synthetic target. Its author
reported11 passing cases, independently rerun in the116-case coordinator result.
Mezan/#2703 retains reservation/issue authority and must prove
generation freshness and option/component/location binding before mapping a
numeric component balance. An unqualified bridge remains held or supplies null.

Independent read-only review found no material issue and passed four separate
in-memory probes for old-BOM conflict, body-derived keys, restored capacity and
deduplicated200-record/overflow handling; these are not extra JUnit cases.

Verified source checkpoint: **`0036be925c8b86a978dc0c1e25ea41551a19b49d`**,
pushed and clean before the broad checks. Fresh coordinator full backend result:
**1264 passed /0 failures/errors/skips**, plus44 original unittest subtests,
in136.61 seconds. This includes **106 real Mongo cases** against the owned
disposable loopback Mongo8.0.12 fixture, all20 recovered local Noon identities
and the26 new evidence/inventory cases. No live database URI was used.

```powershell
$env:PYTHONPATH='backend'
$env:PYTHONDONTWRITEBYTECODE='1'
$env:PYTHON_DOTENV_DISABLED='1'
$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD='1'
$env:MARKETPLACE_HUB_REQUIRE_REAL_MONGO='1'
$env:MARKETPLACE_HUB_TEST_MONGOD=(Resolve-Path -LiteralPath '.venv/mongo-bin/mongod.exe').Path
Remove-Item Env:/MARKETPLACE_HUB_TEST_MONGO_URI -ErrorAction SilentlyContinue
$marketplaceFullTests = @(git ls-files -- 'backend/tests/test_marketplace_hub*.py')
.venv/Scripts/python.exe -m pytest --noconftest -p pytest_asyncio.plugin @marketplaceFullTests backend/tests/test_marketplace_channels_v1.py backend/tests/test_web_page_access.py -q --tb=short -o asyncio_default_fixture_loop_scope=function --junitxml=.venv/marketplace-evidence-final.xml
```

The exact committed workflow JUnit gate passed against that report, including
all old identities and four local Noon source hashes. All26 count-preserving
substitutions of the15 evidence and11 inventory names were rejected; these
gate probes are not additional application tests.

Fresh frontend: **175 passed /13 suites /0 skips**, in27.669 seconds. Initial
Windows `<rootDir>` testMatch substitution selected no tests (exit1); relative
glob selection below resolved the invocation without changing tests or timeouts.

```powershell
cd frontend
$env:CI='true'
node node_modules/react-scripts/scripts/test.js --resolver ./scripts/jest-package-exports.cjs --watchAll=false --runInBand --watchman=false --testMatch '**/Marketplace*.test.jsx' '**/MezanV2NavigationShell*.test.jsx' '**/OwnerOnlyRoute*.test.jsx' '**/App.operationalRoutes*.test.jsx'
$env:REACT_APP_BACKEND_URL='http://127.0.0.1:8899'
node node_modules/vite/bin/vite.js build --outDir ../.venv/frontend-evidence-review-build --logLevel warn
```

The full local Vite source build exited0. Existing CSS import order,
large-chunk, sidebar mixed-import and future native-config warnings remain
outside this change. This was a source-review build, not a governed release.

No Actions run was returned for this pushed source by either the connector or
`gh run list`. The active existing Marketplace workflow supports dispatch.
Next safe action: push the documentation-only verification handoff, dispatch
that existing workflow on the task branch once, and inspect exact-head CI,
logs and artifact. No broad result is inferred from historical085 CI.
Issue1006 still rejects new comments at its2500-comment limit; task/PR/STATUS
retain the continuation receipt instead. General frontend dependency and tree-comparison
failures remain shared-owner release blockers; no gate or other branch is changed.
All live channel switches remain off; no source is connected by these synthetic
tests. Production changed by this development task: **no**.

### Historical RED checkpoint before the current fix

The newer [PM review](https://github.com/AMASI-SA/AMASI-SA/pull/2680#issuecomment-8238499517)
accepts the Noon handover preview at085541d55647fd963f4179f639dab4903818a002,
but holds catalog quantity-increase acceptance. Earlier green evidence below
does not cover the two newly reproduced evidence-loss cases.

Fresh coordinator reproduction: **4 failed /exit1** in1.76 seconds in the new
`backend/tests/test_marketplace_hub_catalog_evidence.py`, parameterized for Noon
and Trendyol as the single policy beneficiary. A published quantity0 versus an
independently observed Amazon snapshot1 permits additional1/create; deleting
Amazon's context with no published manifest has the same unsafe result. The
regressions require a held increase, retained content diffs and stable replay.
This is an intentionally RED WIP checkpoint, not a completed fix. Runtime and
all previous tests remain unchanged from085.

Next authorized code action: collect every supplied existing listing before
draft construction, reconcile both evidence sources, preserve original binding
and BOM, and require explicit completeness proof. Unknown/conflicting evidence
must hold affected increases while retaining content and independently proved
resources. The independent reviewer also reproduced an unrequested existing
listing being dropped; cover this same collector boundary. No new catalog
features or re-delivery of the accepted Noon handover are needed.

The PM separately reports a general frontend dependency audit failure on085
(job163644920901); its shared owner retains that repair. Record and recheck it
before a later unified release rather than treating Marketplace CI as an
all-repository approval. A fresh fetch observes production origin6f37b4b3328ced92c1c1654beacb3f3694894d15;
this task branch remains isolated on its reviewed b3a base.

The owner has separately requested a private read-only inspection of published
Trendyol products. No seller/account/product information enters GitHub. This
inspection is independent of the synthetic regression work; no runtime,
operational, financial, advertising, production or release action is authorized.
Production changed: **no**.

PM [8236853840](https://github.com/AMASI-SA/AMASI-SA/pull/2680#issuecomment-8236853840)
accepted the prior isolated batch at
`a47565ac0baa5364377db98be4cfd829ccc58c55` and closed its page-overlap,
claim-hold, JUnit-identity and fulfillment/reconciliation observations. The
next requested slice is a synthetic single-product/bundle catalog preview for
the three Saudi channels, with one shared net-after-safety source and no send.
Receipt and scopes: PR comment8236908452. This is not production acceptance.

### Final coordinator verification of the catalog/exposure source

Verified source: **`b512c527631e0a333b152bec99f4bad84c163a01`**, pushed and
clean. It follows the catalog WIP0dc checkpoint and includes the requested
existing-offer acceptance in the same batch. The next handoff commit changes
only this status record; it does not alter the verified runtime or tests.

Fresh coordinator backend result: **1238 passed /0 failures/errors/skips**,
with44 original unittest subtests passed, in138.45 seconds. The1238 include
all20 byte-identical recovered Noon cases and **106 actual Mongo cases** against
the owned disposable loopback Mongo8.0.12 fixture. No user/production database
was used. `PYTHON_DOTENV_DISABLED=1`, `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`,
`MARKETPLACE_HUB_REQUIRE_REAL_MONGO=1` and the explicit local mongod path were set;
the shared Mongo URI was unset. Exact test selection:

```powershell
$catalogFullTests = @(git ls-files -- 'backend/tests/test_marketplace_hub*.py')
.venv/Scripts/python.exe -m pytest --noconftest -p pytest_asyncio.plugin @catalogFullTests backend/tests/test_marketplace_channels_v1.py backend/tests/test_web_page_access.py -q --tb=short -o asyncio_default_fixture_loop_scope=function --junitxml=.venv/marketplace-catalog-final.xml
```

The exact workflow JUnit gate passed against that report, including all old
Mongo identities, the recovered20 identities/four source hashes, catalog and
Noon assertions, and the11 final black-box exposure names. Eleven separate
count-preserving substitutions of those exposure names were all rejected;
these gate checks are not additional application test cases. Independent
review first reproduced the replay-reduction bug and coordinator review found
the unchanged-quantity/BOM-switch gap; targeted regressions were RED before
their corrections. The final black-box file has11 cases, helper unit file35,
and Catalog UI26, all included in the appropriate broad run.

Fresh coordinator frontend result: **175 passed /13 suites /0 skips** in33.27
seconds. The run used `CI=true`, `--watchAll=false --runInBand`, the repository
package-exports resolver, `--watchman=false` and testMatch patterns for all
Marketplace, MezanV2NavigationShell, OwnerOnlyRoute and App.operationalRoutes
tests. The earlier Windows cache-test timeouts did not recur in this fresh broad
run; their original cause remains unestablished and no timeout was raised.

The complete Vite source build exited0 with the review-only origin
`http://127.0.0.1:8899`, using
`node node_modules/vite/bin/vite.js build --outDir ../.venv/frontend-review-catalog-build --logLevel warn`.
Existing global font-import ordering, large-chunk, sidebar mixed-import and
Vite future-loader warnings remain outside this catalog change. No governed
release build, intent, lease or deployment was involved.

Local compiled-browser review used only the synthetic-owner loopback harness.
Before clicking, no catalog result was loaded. All five cases rendered:
create shared net9/existing0/additional9/total9/remaining0;
update and unchanged9/9/0/9/0; held9/0/0/0/9; independent-channel failure9/0/6/6/3.
Native identities remained6/6, or4/4 for the failed channel. Price/category/SKU/
variant/identifier/diff/official-reference fields rendered; catalog image-node
count was0, with image URLs shown only as text. The seven Noon scenarios were
present. Opened detail views showed old Drop-off revision1 retained after a
Pickup revision2 default, one batch trip10.00 plus parcel fees6.00 =16.00,
and unknown trip cost/total retained as unknown. Reload cleared catalog results;
manual reload reproduced unchanged9/9/0/9/0 and official reading remained
disabled. The temporary tab was closed and only the owned review server stopped.
This harness does not prove production authentication or any seller permission.

[Source CI52860666878](https://github.com/AMASI-SA/AMASI-SA/actions/runs/52860666878)
has a successful backend job163641068106 with **1230 passed**,44 subtests and
all workflow guards; its eight-case difference from the local run is the
additional local page-access file. The run is **completed/success** on the exact
b512 source. Frontend job163641068545 passed **153 tests /9 suites**, then
built7897 modules. [Artifact18285777375](https://github.com/AMASI-SA/AMASI-SA/actions/runs/52860666878/artifacts/18285777375)
has digest `sha256:6dc37d36fc43f4f4a14d04d233135f600f36f0fad6e49dad86608397985c6288`.
Both decoded logs were read. Exact-head handoff CI, its artifact and final review
state are recorded in the issue/PR to avoid a self-referential status commit.

The local Noon transfer is accepted separately by PM8237171812. Catalog and
exposure acceptance are ready for PM review inside the isolated phase, without
claiming completion of the eleven operational tracks. Next safe action: check
the final handoff's Marketplace workflow/logs/artifact and latest PM comments,
then follow the next authorized isolated slice. Account grants stay private and
all live switches stay disabled. No grant/key creation, operational/financial/
advertising writes, `/app`, intent, lease, rehearsal, merge or deployment.
**Production changed:no.**

### Previous source checkpoint, before the final coordinator run

PM [8237171812](https://github.com/AMASI-SA/AMASI-SA/pull/2680#issuecomment-8237171812)
closed the local Noon transfer blocker at55f30 and added existing-offer exposure
acceptance to this same catalog batch. WIP checkpoint
`0dc63cf53fbd977af16f6f46356b28ac10b81a8e` preserved the integrated catalog
before this acceptance. The current follow-up counts unchanged existing offers
before positive deltas, distinguishes physical/theoretical capacity from total
simultaneous exposure, and requires explicit synthetic distribution targets for
increases. Unknown affected exposure or absent policy holds increases while
retaining content diffs and independent components. No loop-order quota or
unacknowledged reduction supplies capacity. Public planner default policy is
None; only the fixed demonstration explicitly constructs synthetic targets.
The independent black-box acceptance file first passed8 cases; the coordinator's
focused batch/HTTP/page-access run passed60. Subsequent independent review
reproduced a same-quantity BOM binding change and a replay reduction incorrectly
freeing capacity. Both had RED regressions before correction. The new helper
holds changed bindings and the coordinator enforces every decision blocker;
replay retains max(old observed exposure, accepted scratch proposal) without
provider-confirmation inference. Fresh integrated focused verification passed
**208/208** across catalog/35 exposure-unit/9 black-box/Noon/HTTP/page access.
The UI owner passed123 tests across6 suites, including25 Catalog tests. A final
display check retains signed remaining quantity for already-overexposed stock.
Full verification remains pending
until the next remotely recoverable source checkpoint. No production change.

Resume parent is the independent recovered-bundle commit
`55f30fcf9cb783bd15facebca8877bcc6f3abb56`, already pushed and reported in
PR8237082173. The following WIP source adds the requested canonical catalog
comparison only; all sources, tests and UI scopes are frozen before the full
coordinator run. [CATALOG-PREVIEW](CATALOG-PREVIEW.md),
[CATALOG-CONTRACTS](CATALOG-CONTRACTS.md) and
[NOON-HANDOVER-PREVIEW](NOON-HANDOVER-PREVIEW.md) record the seams and limits.

The fixed page-read GET shows create/update/unchanged/held/channel-failure
comparisons for a standalone product and shared-component kit across the three
Saudi channels. It shows category, images as text only, scoped identifiers or
exemption evidence, price, requirements, diffs and public official sources.
Native schemas, actual identifier assignment and seller grants remain unproven;
every plan is synthetic, not sendable and without operational effects.

One source read supplies the already-net-after-safety snapshot for all five
comparisons/replays. Channel scratch projections do not allocate stock or write
listings. Native channel/seller/SKU identity prevents two internal products
silently creating duplicate native drafts. An independent review reproduced
that collision and an ordinary planner failure escaping its channel; root
added seven RED/GREEN regressions, changed the native key, isolated ordinary
exceptions and made the two physical product fixtures use distinct synthetic
GTINs. Root focused integrated result: **164 passed /0 failures/errors/skips**
for planner/batch/HTTP/Noon handover and the eight original page-access checks.

Noon handover has four independent stages, an immutable old-shipment snapshot,
and one trip cost per batch separate from parcel fees. No missing cost becomes
zero. The recovered20 originals remain unchanged and CI protects their names
and hashes, as well as all earlier106 Mongo cases and new source-once/native
SKU/failure/default-snapshot/trip-cost identities. Current public Noon guidance
explicitly permits Content API creation; its Saudi pricing/stock/QC and actual
seller/category permissions remain separate unproved qualifications.

The UI owner reports **121 passed /6 affected suites /0 skips**: the prior98
and23 new catalog/Noon cases, with actual fixture comparison and only import/
mount changes in the existing Hub. Three early Windows cache-path tests timed
out once; the cause was not established, timeouts were not raised, and the
failure did not recur in subsequent focused/combined runs. The coordinator's
fresh broad run and Linux CI remain required; earlier/local focused successes
are not substituted for those checks. Full backend, frontend, source build,
browser and exact-head CI verification follow this remote checkpoint.

No account report or identifiers were transferred. No live provider client,
API activation, grant/key change, operational/financial/ad write, `/app`, intent,
lease, rehearsal, merge or deployment. **Production changed:no.**

The first required action, resolving
[8236305628](https://github.com/AMASI-SA/AMASI-SA/pull/2680#issuecomment-8236305628),
found the reported local package and its20 tests. Its three library files and
test file were copied byte-for-byte after approval, with before/after hashes;
the original checkout was not changed. The account/registration report was
excluded. [LOCAL-NOON-BUNDLE](LOCAL-NOON-BUNDLE.md) contains the relative paths,
four source hashes, comparison with accepted a475 contracts and all20 exact
test identities. `scripts/testing/marketplace_hub/local-noon-bundle.json` pins
the machine-readable manifest. Four scoped LF attributes preserve those bytes
across Windows/Linux checkouts.

The distinct addition is a bounded signed-decimal Noon statement CSV parser.
Its support core remains isolated and unregistered: older boolean readiness,
SKU-only matching and inventory/order previews do not replace the stronger
official-read, variant, lifecycle or stock authorities. File/physical-line
identity is not economic deduplication across exports; `can_post` remains false.
No route, database, account configuration or operational client was attached.

Fresh root execution of the copied original test file: **20 passed /44 subtests
passed /0 failures/errors/skips** in2.29seconds with the task virtualenv, dotenv
and automatic plugins disabled. The independent agent also ran all20 directly
against the original source under an audit hook denying network/processes,
with zero attempts and identical source manifests. CI now explicitly includes
the original test path, protects all20 identities, checks the four file hashes
and preserves the earlier106 actual Mongo cases and their identity gates.

This checkpoint intentionally contains source recovery/CI/provenance only,
before the catalog implementation. Catalog public-contract research and the UI
prototype proceed in separate uncommitted scopes. Next: build the source-once
catalog comparison cases and the additional Noon handover/trip-cost acceptance,
then run the full combined matrix and exact-head CI. No account identifiers or
reports are published. All live, grant/key, operational, financial, advertising,
release and deployment gates stay off. **Production changed:no.**

## Accepted earlier follow-up — overlapping pages and fulfillment previews

PM [8236244927](https://github.com/AMASI-SA/AMASI-SA/pull/2680#issuecomment-8236244927)
accepted the prior shared-piece/cancellation/restart lab at
`c27a9c4f330c71ee9539e0aaaaa8fab96825c33d` in isolation only. This batch also
closes the remaining evidence in
[8235602282](https://github.com/AMASI-SA/AMASI-SA/pull/2680#issuecomment-8235602282).
Receipt and exclusive agent scopes are recorded in PR comment 8236315574.

### Verified integrated source

Exact runtime/test/workflow source:
`6791ef20a24089dbbbe5d08e899b2999fdcda025`. The following handoff commit
changes only this status document. Source, tests, dependencies and workflow
remain identical to the source just verified by the coordinator.

- Full backend: **1016 passed /0 failures/errors/skips** in149.52seconds:
  **1008 Marketplace** and eight original page-access regressions. Parsed JUnit
  `.venv/marketplace-followup-pages.xml` confirms **106 actual Mongo cases**:
  original9 + review30 + terminal36 + native-read9 + proposals5 + recovery4
  + overlapping-page/restart13. All previous cases remain present.
- Exact command: tracked `backend/tests/test_marketplace_hub*.py` paths and
  `backend/tests/test_web_page_access.py`, scoped Python with `--noconftest
  -p pytest_asyncio.plugin -q --tb=short
  -o asyncio_default_fixture_loop_scope=function`, dotenv and automatic plugins
  disabled. The owned loopback MongoDB8.0.12 binary and require-real-Mongo flag
  were supplied; no operational URI or provider network was used.
- The exact workflow JUnit gate accepted that full matrix. Replacing each of
  the two protected proposal names and13 new overlap Mongo identities with an
  unrelated passing name, while retaining every case count, failed the correct
  identity assertion in all15 variants. These negative checks are not additional
  application test cases and do not inflate the1016 result.
- Full frontend: **149 passed /12 suites /0 skips** in34.542seconds using the
  Marketplace/navigation/owner/operational-route patterns. Complete Vite source
  build exit0 with existing global CSS/import/chunk warnings only. Compile and
  diff checks passed. No lockfile, release or deployment entry point changed.
- The final compiled App was reloaded in an actual browser. Manual GET showed
  all seven fixed scenarios. Drop-off, Pickup and platform were distinct; COD
  due200 remained separate from unproved collection/net; partial refund100 gave
  synthetic net83 with no restock evidence; repeated cross-system observations
  kept invoice200/deductions17/net183 once; conflicting writer kept net unknown.
  Reload reset the view until explicit manual load. Saved lab read preserved
  units2/gross15.00 per channel and official readiness stayed unproved. Layout
  was inspected too. Owned review server on8898 was stopped after the check.
  Browser authentication/storage are synthetic, not production/account proof.
- Source [CI backend](https://github.com/AMASI-SA/AMASI-SA/actions/runs/52852991478/job/163615078678)
  succeeded: its log confirms **1008 passed /0skips** in39.58seconds and both
  new exact-identity gates. This is a backend result, not a claim that all
  source-run jobs completed. Final delivery-head CI and artifact identity are
  recorded in the task/PR handoff after this documentation-only commit.

New code is ready for PM review within the isolated phase; prior acceptance at
c27a remains limited to its earlier batch. [INTEGRATION-STATUS](INTEGRATION-STATUS.md)
lists every requested path and unified-release blocker; no full operational
system or real seller grant is claimed. Latest relevant comments were read
before this handoff. Fresh production ref remains
`7c0c0e46357ba5c0394bc149258341460cd7f689`; no production merge or change.
No `/app`, release intent, lease, rehearsal, deployment, account grant/key
change or live/stock/shipping/financial/ad write occurred. The safe next action
is PM review and the exact-head CI handoff, then only the remaining directed
isolated work. #1006 is at its comment limit, so #2677, Draft #2680 and this
document remain the durable continuation record. **Production changed: no.**

### Earlier WIP source checkpoint before full integrated verification

- Journey groups overlapping native snapshots by channel/seller/order/package,
  normalizes identical snapshots, and quarantines conflicting identity versions.
  A held request preserves old claims; unknown partial-cancellation evidence
  cannot release capacity. Summary exposes listed units and gross together,
  without representing either as stock or settlement. Aggregation is bounded at
  200 records; native page/HTTP limits remain unchanged. The independent agent
  reports 69 focused cases, including 13 actual Mongo restart cases, retaining
  all original28. These are focused evidence, not the final combined result.
- CI now protects both remaining proposal Mongo identities by exact name, in
  addition to its three existing races. Root ran the exact gate on the accepted
  JUnit, then replaced each protected identity while keeping the case count;
  each substitution failed the intended assertion. The 13 new overlap/restart
  Mongo identities are protected by name too.
- New pure fulfillment/settlement modules and fixed synthetic fixtures separate
  Drop-off, Pickup and platform execution, COD due from collected evidence,
  and a refund from stock restocking. Explicit effect aliases and one writer
  avoid counting an invoice/deduction in each of three systems. Root reproduced
  a same-total/per-line-refund mismatch; its owning agent added RED/GREEN proof
  comparing each refund amount with its line evidence. Focused contract tests:
  **99 passed** reported by the owning agent. Independent read-only review ran
  18 cross-channel and three return-proof checks with no remaining finding;
  these probes are not added to the durable-test count.
- Fixed `GET /api/marketplace-hub/fulfillment/preview` requires page read access,
  rejects body/query controls, and never initializes or mutates storage. Root
  fresh HTTP/page-grant run: **39 passed /0 skips**, including the existing lab
  and eight original page-access regressions. First absence proof was an HTTP
  404; the implemented endpoint passes and all account/business sentinels stay
  unchanged. Root summary UI regressions: **11 passed /1 suite /0 skips**,
  including two new RED/GREEN cases. The UI owner reports **98 passed /5
  affected suites /0 skips**, including 17 new fulfillment cases and an actual
  fixture-shape comparison. All three agent scopes are frozen. No full combined
  or exact-head CI claim is made at this checkpoint.
- [Integration status](INTEGRATION-STATUS.md) records all requested paths and
  blockers for any future unified release. Remaining real grants, native
  shipping/finance programs, operating authority, returns acceptance, bank
  evidence and release approval are not replaced by synthetic examples.

Next: freeze the three exclusive agent scopes, independently inspect the merged
result, then run complete backend/actual Mongo, frontend and source build,
followed by the final browser/CI handoff. Account observations remain private;
grant verification is limited to existing permission panels. No grant/key
creation, API activation, operational/financial/ad write, `/app`, release intent,
lease, rehearsal, merge or deployment. Production ref is preserved;
**Production changed: no.**

## Accepted earlier follow-up — impact proof before further integration

### Verified integrated source checkpoint

Exact runtime/test/workflow source:
`0cebce7ca3a1407d27e905fda0cc951c7b84a282`. The following handoff commit
changes only this status document; it does not change that verified source.
The PM-required independent impact fix precedes the integration at
`06fa322f1290bdbaa608ddf868e7c0aafca9665d`.

- Coordinator full backend run: **858 passed / 0 failures/errors/skips** in
  102.46 seconds: **850 Marketplace** cases plus eight existing page-access
  regressions. **93 actual Mongo cases** retain the original nine identities,
  review30, terminal36 and native-read9, then add shared-pool5 and lab-recovery4.
  The three shared-unit races launch separate Python workers and rotate the
  channel selling the kit. Foreign run tokens, cancellation/retry interruption,
  restart and post-commit receipt replay preserve the one net-available source.
- Command: explicit tracked `backend/tests/test_marketplace_hub*.py` paths plus
  `backend/tests/test_web_page_access.py`, scoped Python with
  `--noconftest -p pytest_asyncio.plugin -q --tb=short
  -o asyncio_default_fixture_loop_scope=function`. Owned MongoDB 8.0.12,
  `MARKETPLACE_HUB_REQUIRE_REAL_MONGO=1`, dotenv disabled and no operational URI.
  JUnit: `.venv/marketplace-followup-final.xml`; parsed cases confirm
  858 total, 850 Marketplace, 93 actual Mongo, zero bad outcomes.
- Coordinator frontend: **130 passed /11 suites /0 skips**, explicit
  Marketplace/navigation/owner/operational-route patterns. Complete Vite source
  build exited 0; existing global CSS/import/chunk warnings only. Compile and
  diff checks passed. No dependency lock or release file was changed.
- [Exact-source CI](https://github.com/AMASI-SA/AMASI-SA/actions/runs/52846257813)
  completed **success** at the full source SHA above. Both job logs were read:
  **850 backend passed /0 skips** in 36.90 seconds, with the mandatory exact-case
  Mongo gates, and **108 frontend passed /7 suites**, followed by a complete
  7,893-module build on Linux/Node22.23.2. CI and local counts have different
  explicit regression scopes; they are not added together.
- [JUnit artifact](https://github.com/AMASI-SA/AMASI-SA/actions/runs/52846257813/artifacts/18279789740):
  ID `18279789740`, digest
  `sha256:8f614c839dfc50b137768f3c43af13630fbcdc5decd4a3aee0f53d4cea6fa622`.
- Fresh actual browser review used the final compiled App. The single shared
  resource showed source/proposed/remaining `1/1/0` initially and on duplicate,
  `1/0/1` after partial cancellation, then `1/1/0` after another channel retried.
  The accessory remained proposed. Native-only missing fields remained held;
  the two kit colors and standalone variant matched only after labelled
  synthetic enrichment. Post-cancellation settlement stayed unknown. Reload
  required an explicit saved-result read; repeated Run reused the result.
  All five operational effect counters stayed zero and the three official
  readiness panels stayed unproved. The local server was stopped afterward.
  Browser fixture authentication and MongoMock are synthetic, not account or
  production authorization evidence.

PR #2680 remains Draft and unmerged; this new batch awaits PM review. Latest
task/PR comments were checked after verification, with no newer directive.
Known operational work still includes publishing, stock/reservation authority,
employee fulfillment, labels/returns, settlement/ERP/Qoyod and advertising;
this lab does not claim completion of those paths or live Saudi API grants.
Account-specific observations, blockers and next responsible actors remain
private. The safe next action is PM review of the impact-first source and
isolated lab; any account-read follow-up uses only the existing separate owner
approval and private configuration while write/sync gates stay off.

Fresh production ref remains `7c0c0e46357ba5c0394bc149258341460cd7f689`.
No production merge, `/app`, release intent, lease, rehearsal, deployment,
operational write, permission/key change or live connector activation occurred.
Issue #1006 remains unavailable at its comment limit; task #2677, Draft PR
#2680 and this document are the durable continuation record. **Production
changed: no.**

### Earlier integrated native-fake-read to shared-piece lab checkpoint

Resume parent is pushed WIP `433334045d686cf27a3a9ff4e692d551d360312f`;
the required impact-only commit remains independently reviewable at 06fa322f.
The integrated batch adds actual provider classes over fixed MockTransport,
explicitly labelled synthetic enrichment, exact matching/hold reasons, a shared
proposal pool, and authenticated fixed-body HTTP/UI lab. It never constructs
ReadBroker with mocked approval against the account database: official readiness
is read only for comparison and remains separate from simulation.

Four persisted phases show one shared unit allocated once, exact replay without
another claim, partial cancellation releasing only the shared item while its
accessory stays proposed, then another channel's new proposal revision retry.
Both kit color options and the separate product use one net-available synthetic
source. Native-only missing evidence is separately visible as held; known initial
financial estimates and unknown post-cancellation settlement are distinct views.
The endpoint accepts `{}` only; read grants cannot start it. Repeated full runs
return the saved result. Step checkpoints and durable proposal receipts permit
restart after a claim commits but before its phase checkpoint is written.

Fresh focused root HTTP/journey/page-grant verification: **98 passed**, then
**37 readiness/HTTP cases** after a three-case RED/GREEN correction binding proof
to each provider's exact orders version. Independent evidence: **79 frontend
cases /4 suites**, **28 journey cases**, and **4 new actual Mongo recovery cases**.
Independent review reproduced a stale-runner fence omission; the final source
checks run ownership before creating the pool too. Four Mongo recovery tests
are green, including post-apply cancel/retry interruption to exact pool revision
6 and foreign-token preservation. Combined with prior matrices, **93 actual
Mongo cases** are required by CI (original84 + shared-pool5 + recovery4).

Full integrated backend/frontend/build/browser and exact-head CI verification
are the next gate; the focused counts above are not substituted for it. All
remaining files are now reviewable at this checkpoint. Operational inventory,
Salla, ERP, Qoyod and financial sentinels remain untouched. Only labelled pool
and lab-run documents are writable in this path. No real account result or
secret, provider network activation, release lease, /app, merge or deployment.

### WIP checkpoint after independent impact commit

First required impact-only source was pushed at
`06fa322f1290bdbaa608ddf868e7c0aafca9665d`. The next WIP adds four separate
readiness evidence stages, orders-only successful-read scope/history and
per-channel UI refresh/isolation. Reference presence and legacy flags cannot
prove permission; stopping one channel does not erase another channel's preview.
Store-registration evidence can only come from a private operator record, not
the configuration form. POST preview returns the persisted readiness evidence.

`ProposalStore` adds one isolated synthetic pool document holding an immutable
net-available source snapshot and all proposed claims/receipts in one CAS.
Duplicate/stale/identity/version rules are explicit. Complete cancellation
replaces claims once; an ambiguous later update retains old capacity as a hold
instead of inventing a release. Unknown balance, platform and unmatched requests
never acquire new claims. Only this labelled lab collection is writable; it is
not an operating stock balance, reservation, Salla mirror or accounting ledger.

Fresh coordinator focused run: **134 passed /0 skips** (impact, scoped readiness,
proposal unit cases and existing default-provider/read broker integration).
Independent evidence: **70 frontend /3 suites** and **5 real-Mongo proposal
cases**, including three separately launched Python workers racing the last
shared unit with each channel serving as the bundle seller. Duplicate, partial
cancellation, restart and retry preserve the immutable source and eight protected
business sentinels. The original 84 Mongo cases remain unchanged and mandatory.
Full integrated backend/frontend/build/CI verification follows the pure journey
and runnable HTTP lab batch; these focused results do not replace that gate.

The native-read-to-match/hold journey is still in an exclusive agent scope and
is not part of this WIP checkpoint. Next: integrate its explicitly labelled
synthetic enrichment, run the last-shared-piece journey from fake native HTTP to
proposed allocation and known/unknown shipping/settlement, then capture the exact
source and complete verification. No live account/credential details, runtime
switch activation, operational import, /app, lease, merge or deployment.

PM [8234161171](https://github.com/AMASI-SA/AMASI-SA/pull/2680#issuecomment-8234161171)
accepted the prior ordering correction and native-read batch at
`3cca5d313f0eb2444a66f1acd5c452c271189bf2` within mocked transport only.
PM [8234724004](https://github.com/AMASI-SA/AMASI-SA/pull/2680#issuecomment-8234724004)
requires the impact fix in an independent commit first, then parallel per-channel
readiness and a cross-channel last-shared-piece proposal journey. Receipt of
both instructions is recorded in PR comment 8234894773.

First batch: `impact.py` now checks full-order state against all cumulative line
quantities before aggregating any proposed components or settlement. Unknown,
incomplete or contradictory evidence quarantines only that order; independent
proved demand remains. `impact_evidence.py` selects one exact SKU/variant/listing/
option binding. Unknown options are not empty options, and variant ambiguity
cannot fall back to SKU. Existing positive profit arithmetic is retained using
an explicitly exact synthetic mapping instead of an incomplete SKU-only fixture.

An independent reviewer reproduced all four PM defects against the original
3cca source, without changing the checkout, then added 31 passing regressions.
Coordinator focused verification: **155 passed / 0 skips**, comprising the new
impact tests, existing read broker/default-provider integration and accepted
lifecycle contract/ordering tests; compile and diff checks pass. All inputs are
synthetic. This first commit contains only impact evidence/calculation, its
tests and this continuity entry. No later readiness/allocator/journey edits are
included. Full-matrix/exact-head CI remains the gate for the integrated batch.

Next after this remote checkpoint: root owns readiness backend fields and one
isolated synthetic proposal pool with immutable net-available input; UI agent
owns Arabic readiness and preserving other channels on one channel's stop;
Noon/Trendyol agent owns pure native-read-to-match/hold journey with labelled
synthetic enrichment; Amazon agent owns independent proposal/Mongo regressions.
Real occupancy and existing active allocations remain inventory authority;
Salla is a mirror. No operational authority is called or copied as a new balance.
Readiness, last successful read and its orders-only scope stay separate from
reference presence and seller registration. Account-specific blockers and next
owner actions remain private. Production changed: **no**; no live transport,
business writes, lease, /app, merge or deployment.

## Current source candidate — symmetric evidence and gated native reads

### Verified source checkpoint

Exact runtime/test/workflow source:
`d7941f8ae2e04561dfc62b4ccd39aab5c2ab695b` on
`codex/marketplace-hub-2677`. The following handoff commit changes only this
status document; it does not alter that verified implementation.

- Coordinator full backend run: **725 passed / 0 failures/errors/skips** in
  110.40 seconds: 717 Marketplace cases plus eight existing page-access cases.
  **84 actual Mongo cases** comprise the original nine identities, 30 durable
  review cases, 36 symmetric terminal-evidence cases and nine native read
  control-plane cases, each distributed across all three Saudi channels.
- Command: explicit tracked `backend/tests/test_marketplace_hub*.py` paths plus
  `backend/tests/test_web_page_access.py`; scoped virtualenv Python with
  `--noconftest -p pytest_asyncio.plugin -q --tb=short
  -o asyncio_default_fixture_loop_scope=function`. Owned MongoDB 8.0.12 with
  `MARKETPLACE_HUB_REQUIRE_REAL_MONGO=1`, dotenv disabled and no operational URI.
  Local JUnit: `.venv/marketplace-final-native.xml`. Every collection mutation in
  these tests targets disposable synthetic databases; provider HTTP is mocked.
- Coordinator frontend: **112 passed / 10 suites / 0 skips**, frozen dependency
  install, explicit Marketplace/navigation/owner/operational-route patterns.
  Complete Vite source build exit 0; existing global CSS/chunk warnings only.
- The compiled App was reloaded after the final build. Actual browser date input
  accepted milliseconds with no step mismatch, saved a synthetic reference while
  native reads stayed disabled, and preserved that date after reload. STOP
  completed without redeployment/provider calls. An ordinary conflict was
  excluded, explicitly reviewed through HTTP and remained resolved after reload.
  Browser fixture authentication and MongoMock are synthetic, not production or
  live-provider proof. The fixture server is stopped after review.
- `compileall` and `git diff --check` pass. No dependency lock or existing
  inventory/Qoyod/accounting writer was modified. Production source 7c0c is
  preserved; there is no merge, lease, intent, /app change or deployment.

Exact-final-head CI, JUnit artifact/digest and the acceptance handoff are recorded
in [#2677](https://github.com/AMASI-SA/AMASI-SA/issues/2677) and
[Draft #2680](https://github.com/AMASI-SA/AMASI-SA/pull/2680) after the run finishes.
The Marketplace workflow requires every original and expanded real-Mongo case
and rejects any skip/error/failure. Local results do not substitute for it.
Acceptance remains the PM's decision. This is a source candidate for the current
isolated read/staging phase, not completion of all eleven operational integration
tracks or a governed v5 release. Provider grants and account compatibility remain
private and unproved by fixtures; product/inventory/shipping/finance/ads writes
and operational employee workflows require their remaining contracts and gates.

Resume: fetch this task branch, read the latest #2677/#2680 checkpoint and verify
its full SHA before editing; consult current PM comments. Follow the exact-head
CI evidence there. Keep native switches off and continue only within the owner's
approved scope. #1006 is unavailable at GitHub's comment limit. No other chat's
release, worker or monitoring state is owned by this task.

### Verification history for this candidate

Follow-up to exact pushed source `f5d0c11efc55aaa007b55c896600688433a2a5ed`:
the first complete root run executed 725 cases (717 Marketplace plus eight
original page-access cases), with 722 passed and only three obsolete staging
assertions failing. Source CI reproduced those same three expectations. They
now require `conflict_terminal_evidence`, full retained candidate, quarantine
and a blocked retain decision; the corrected staging file passes all 24 cases.
This changes test expectations to the PM's stricter policy, not runtime behavior.

The compiled browser successfully saved a synthetic private reference and
stopped that channel while official reads remained disabled; the synthetic
review warning and component exclusion remained visible. Initial `.fill`
automation did not establish an application defect: native date-key input
followed by save succeeded before the follow-up code change. Separately,
fractional date constraints and unchanged source microsecond precision were
corrected and covered; the three page suites now pass 61 cases under the UI
agent. Distinct Arabic guidance replaces duplicate generic approval gaps.
The next full run, build/browser check and exact-head CI must pass before this
candidate is handed back for acceptance.

This checkpoint follows pushed native-read WIP
`03491b34adf8267b5ada2c8d986289e5fe0862c5` and addresses PM 8232806154.
`line-evidence-v3` symmetrically quarantines the reported cancelled/confirmed,
returned/shipped and equal-counter shipped/cancelled pairs. Terminal cumulative
shipping evidence is protected too. A first-arrival retain decision cannot
discard cancellation/return evidence, regardless of the old conflict reason.
Full baseline and candidate payloads, source time, event receipts and invalidated
old decisions remain inspectable. Old v2 dispositions require exact replay;
valid ordinary review decisions keep their original baseline and audit.

Fresh root verification before this source checkpoint: **168 backend passed**,
including 75 actual Mongo cases plus the original page-access regressions;
**109 frontend passed / 10 suites**, zero skips; full Vite source build, compile
and diff checks exit 0. Existing global CSS import/chunk warnings remain.
Independent new-scope evidence: native-read Mongo **9 passed** (three/channel),
v2 upgrade **24 passed**, actual-provider MockTransport integration **31 passed**.
The complete backend run on the resulting pushed source and its fresh CI are
the next gate; these independently scoped results are not substituted for it.

CI preserves all original nine Mongo identities and race purposes. Their
newer-after-cancellation assertion is strengthened to require quarantine and
unchanged cancelled quantity, following the new PM rule. CI additionally
requires the original new-review 30, terminal-evidence 36 and native-read 9
real-Mongo cases, with per-channel minimums and no skips. The Arabic page shows
and blocks terminal reconciliation decisions even with a previously entered
note; a forged submit cannot bypass the control.

Native connection proof is withdrawn after authorization/permission failure;
credential presence alone remains separate. Settlement estimates require known
qualified lifecycle evidence; cancelled/returned/unknown orders cannot turn
listed price and generic fees into a known payout. STOP, retry, independent
worker leases, restart deduplication, no-PII storage and absence of operational
writes are covered through real default providers over isolated MockTransport.

Private console verification was authorized by the owner in this chat. Account
identities, grants, screenshots, authorization URLs and setup details are not
recorded here. No provider API verification or operational import was executed.
Provider/account readiness must therefore remain unproved in the public source.
No release intent, lease, /app change, rehearsal, merge or deployment. Production
source `7c0c0e46357ba5c0394bc149258341460cd7f689` and other projects are preserved.

Next safe action: execute the complete Marketplace matrix with explicit owned
Mongo, inspect exact-source CI and locally review the compiled Arabic connection
panel. Record the full source SHA and evidence links in #2677/#2680. The branch
is a Draft source candidate, not a governed v5 A/B deployment candidate. #1006
remains at GitHub's comment limit; this document and the task/PR are the ledger.

## History — native read transport WIP

Latest verified remote source before this WIP is
`7d7d074c8dd6fed0c2ec4d5a23eff96ec6ea5777`. Its fresh integrated backend
run passed **422 tests, zero skips**, including 39 real-Mongo cases; the
[source CI](https://github.com/AMASI-SA/AMASI-SA/actions/runs/52827285135)
also passed. Acceptance remains held by the subsequent
[PM review 8232806154](https://github.com/AMASI-SA/AMASI-SA/pull/2680#issuecomment-8232806154):
terminal cancellation/return evidence has asymmetric conflict dispositions.
The reducer, durable resolution guard and additional real-Mongo regressions
are being corrected in exclusive agent scopes. Prior successful cases are
retained; the newer-after-terminal disposition must now require quarantine.

This WIP adds operable injected HTTP transports for Amazon, Noon FBPI and
Trendyol Order V2; owner-only private-reference configuration and bounded
non-PII preview; no synthetic fallback; global and per-channel gates; atomic
generation/lease STOP; and proposed inventory/shipping/settlement arithmetic
without operational effects. [READINESS](READINESS.md) distinguishes implemented
code from seller/application grants and unproved provider capabilities. Saving
configuration disables the channel. There is no browser enable endpoint.

Fresh coordinator verification of the native providers and read broker:
`python -m pytest --noconftest backend/tests/test_marketplace_hub_readonly.py
backend/tests/test_marketplace_hub_provider_amazon.py
backend/tests/test_marketplace_hub_provider_noon_trendyol.py -q --tb=short
-o asyncio_default_fixture_loop_scope=function`: **156 passed**, exit 0.
The Arabic agent reports **52 passed / 3 page suites**; integrated frontend
verification and full-source build follow the terminal correction. This WIP
is reviewable and remotely recoverable, not a final acceptance or release intent.

PM comment 8232727501 requests private seller-console inspection. Public
comments alone are not account authorization; the original live-disabled
boundary remains in place while private owner confirmation is pending.
No seller session, credential or live read has been used. Source development
continues independently. Production was freshly fetched at
`7c0c0e46357ba5c0394bc149258341460cd7f689`; this branch neither changes that
source nor owns a release lease, /app workspace or release window. Observatory
coordination was recorded in #2673, comment 8232964430.

Next: integrate the symmetric terminal-evidence policy and guarded review,
run all Marketplace cases with owned real Mongo plus page/navigation tests,
push the resulting source checkpoint and follow exact-head CI in #2680/#2677.
No merge, release intent, lease, live connection, deployment or business write.
#1006 remains unavailable at GitHub's comment limit; this document and the task
and Draft PR are the continuation record.

## History — first PM correction 8232236532

New [PM priority 8232510920](https://github.com/AMASI-SA/AMASI-SA/pull/2680#issuecomment-8232510920)
was received while preparing this checkpoint: continue the correction and develop
operable official read connectors in parallel, with separate connection states,
private configuration, bounded non-PII previews and independent per-channel stop.
Live connections, operational writes, merge and deployment remain unauthorized.
The current checkpoint contains the correction and fake-transport read evidence;
real transport/auth wiring and the early readiness table are the next isolated
development batch, not a capability already delivered by these fixtures.

Acceptance is **pending**, following the [PM review](https://github.com/AMASI-SA/AMASI-SA/pull/2680#issuecomment-8232236532).
Resume base is the verified remote checkpoint `72605e1ae021c5526fd91bc45ff13468a5d7e958`.
The prior [Marketplace CI](https://github.com/AMASI-SA/AMASI-SA/actions/runs/52820599636)
passed, but did not cover the reported ordering defects; it is not acceptance of this correction.

Root reproduced all nine PM channel cases plus three incomparable-line cases:
12 focused tests failed for the expected reasons, then 24 contract/ordering tests passed.
The combined new review/legacy/overflow and existing contract/staging/HTTP suite
now passes **111 tests**, no skips. New official read and UI suites are integrated
next; real-Mongo expansion and exact-source CI are still pending this checkpoint.

Independent review found two further edge cases: partial cancellation combined
with backwards status could bypass the stale/equal-time check in reverse order,
and canonical cancelled status could hide nonzero return evidence. Seven focused
regressions failed before correction and passed afterward. The final focused
contract/ordering/review run passed 45 cases. Official read fixtures passed 126
cases under the coordinator, and the updated Arabic UI passed 33 cases. The
independent real-Mongo reviewer added 30 passing cases (10/channel) without
changing the original nine; fresh integrated execution is the next checkpoint.

- `line-evidence-v2` compares each line's cumulative shipped/cancelled/returned
  quantities. Equal-time strict progress may advance; IDs/arrival order never break ties.
- Explicit lifecycle edges reject `confirmed -> pending`. Incomparable evidence,
  unexplained newer quantity regression or unresolved equal-time metadata/state
  changes retain a durable candidate and mark the order for review.
- Unreviewed conflicts and legacy receipts awaiting exact replay are excluded
  from confirmed component previews. Both the stored snapshot and candidate,
  event dispositions and incomplete history remain visible in the Arabic page.
- A write-granted reviewer can reject a candidate with a required note and exact
  displayed revision, retaining the stored snapshot. This operation cannot edit
  quantities or accept an unsupported backwards lifecycle edge. CAS decisions
  and idempotent replays persist; old digest-only ignored events can be reprocessed
  under the new policy when their exact canonical payload is replayed.
- Account, mapping and order overflow have independent flags. Tests create 201
  actual mappings with one order, and 201 accounts with no orders.
- Official read fixtures use injected fake transports only. Public UK Amazon and
  non-SA Trendyol order examples remain non-Saudi; derived Saudi examples are
  explicitly synthetic. Noon samples instantiated from a published schema are
  identified as schema-derived, not literal seller responses. Missing native
  order counters/options/sequence never become invented canonical evidence.

The original nine real-Mongo cases remain unchanged. CI now requires all nine
exact identities plus the expanded per-channel review matrix, and zero skips.
See `OFFICIAL-READ-AMAZON.md` and `OFFICIAL-READ-NOON-TRENDYOL.md` for provenance
and the capability gaps. No `/app` or production action, provider connection,
inventory/reservation/accounting/Salla/advertising writer, merge or deployment.

## Acceptance and boundaries

First checkpoint establishes `mezan.marketplace.staging.v1`: full order snapshots,
Saudi currency, exact channel/seller/order/line identities, aware UTC event time,
cumulative shipped/cancelled/returned quantities, optional money and variant identity.
An immutable cancellation survives duplicate, stale and later active snapshots.
No operational module is imported. No accounting amount or stock quantity is inferred.

Root owns shared contracts, storage, routes, server registration, permissions and navigation.
Independent writers own Amazon adapter/tests/docs; Noon and Trendyol adapters/tests/docs;
Arabic page/tests. One Draft PR receives successive checkpoints.

## Related work

- ERP [#462](https://github.com/AMASI-SA/mezan-erp-core/issues/462): Mezan remains
  operational event owner; ERP valuation and original invoice writers remain independent.
  Staging emits no operational event, reservation, invoice, journal or ERP draft.
- Competitor observatory [#2673](https://github.com/AMASI-SA/AMASI-SA/issues/2673):
  separate namespace; no scraping or rank/movement inference in the marketplace importer.
- Advertising intelligence [#2679](https://github.com/AMASI-SA/AMASI-SA/pull/2679):
  no ad-account, spend, campaign or attribution changes in this phase.
- Active inventory and Qoyod work is preserved in the original checkout; all new
  work is in an isolated Git worktree. Shared integration edits stay narrow.

## Verification and next action

First checkpoint: run `python -m pytest --noconftest backend/tests/test_marketplace_hub_contract.py -q`.
Checkpoint 1: `6fe923534340a011a26fa8e98d3f47b520020fdb`, pushed; 2 passed, exit 0.
Checkpoint 2: `264b12a8e587bdb108d5d916c95996cf52aaa0ba`, pushed; 155 passed, exit 0.
Draft PR: [#2680](https://github.com/AMASI-SA/AMASI-SA/pull/2680).
Issue #1006 rejected the continuation comment with GitHub 403 (2,500-comment limit).
The same full checkpoint is recorded in [#2677](https://github.com/AMASI-SA/AMASI-SA/issues/2677#issuecomment-8231274463).
The exact SHA, result and PR URL are recorded in #2677 and the #1006 continuation ledger.
Next: persist isolated snapshots with atomic compare-and-swap, register authenticated
staging APIs and Arabic page, integrate provider fixtures, and execute the common
acceptance matrix separately for all three channels.

Seller authorization, current Saudi account permissions and real-account read
compatibility remain unverified. Synthetic fixtures never establish connection health.

## Checkpoint 2 — integrated staging in progress

All three adapters and their sources are present. Amazon uses the current official
Orders 2026-01-01 response shape inside an explicitly synthetic wrapper. Noon and
Trendyol use honest offline schemas; native Saudi account responses remain unverified.
Provider fixtures and core-generated shipment/return scenarios are identified separately.
See the three provider documents for current versions, permissions and contradictions.

Staging persists accounts, exact variant/listing mappings, snapshots and accepted/ignored
event fingerprints in three new Mongo collections only. One CAS commits an order with its
event receipt, across workers; retries cannot duplicate lines or reopen cancellations.
The Arabic page and API expose live-disabled status and unknown live totals explicitly.
Only the root modified server registration, page grants, App and navigation.

Fresh integrated adapter/core run: 143 passed before independent review. Eight regression
cases failed for the expected reasons (status without quantity evidence, option identity,
padded account identity, ignored-event fingerprint, platform warehouse separation).
After fixes the expanded core/storage suite passed 35 cases, exit 0.

## Final local acceptance — 30 December 2026

- **226 backend tests passed, zero failures/errors/skips**, including 9 real Mongo
  cases. Runtime test versions match the scoped requirement pins; Python 3.13 Windows.
  Command: collect `backend/tests/test_marketplace_hub*.py` with PowerShell
  `Get-ChildItem`, then `python -m pytest --noconftest <paths> -q
  -o asyncio_default_fixture_loop_scope=function --junitxml=<local-report>` with
  an explicit owned `MARKETPLACE_HUB_TEST_MONGOD` and REQUIRE_REAL_MONGO=1.
- Adapter cases: Amazon 37; Noon/Trendyol 83 (41 each plus one registry case).
  The common parameterized staging/HTTP/real-Mongo cases include **11 separately
  identified cases per channel** in the same run. Cross-channel, tenant and lifecycle
  cases are additional. Provider-specific results are synthetic, never live acceptance.
- Real MongoDB 8.0.12, own ephemeral loopback listener and disposable per-test
  `marketplace_hub_synthetic_<uuid>` databases. Eight separate Python processes per
  channel proved one persisted order/line/receipt. Cancellation races, restart reads,
  shared components, partial returns and protected sentinels passed. Fixture terminated
  only its owned process and dropped only its test databases.
- Test binary obtained from the official MongoDB Windows 8.0.12 archive over HTTPS,
  reading the mongod member with HTTP Range and ZIP CRC verification (not a claim
  of validating the entire 784,913,965-byte archive). Extracted executable SHA256:
  `bcedfd096af9c15f9c046aa83011f0d32b33d57c08a80426e87afc70a0abc67e`.
- **73 frontend tests / 9 suites passed**, zero skips, independently reviewed on
  `yarn install --frozen-lockfile --non-interactive` (exit 0). React/DOM 19.2.8,
  axios 1.23.0, react-scripts 5.0.1, Node 24.19.0 / Yarn 1.22.22. Includes 22 new
  page/real-route tests and 51 existing navigation/guard/operational-route regressions.
- Full local Vite 8.2.6 source compilation passed (7,891 modules, exit 0), using only
  the loopback review origin. Existing global CSS import/chunk-size/dynamic-import
  warnings remain; no unrelated CSS/dependency cleanup. This is not a release build.
- Browser inspected the actual compiled App and Arabic page against the local HTTP
  review fixture: Amazon partial shipment, Noon duplicate replay, Trendyol cancellation
  then old update, exact options/mappings and all three independent channel cards.
  Salla stayed uninspected; unknown live totals remained unknown. Synthetic auth/memory
  storage in this browser fixture does not prove production login or provider access.
- Independent root-contract review exposed/fixed status evidence, normalized account
  IDs, immutable option evidence, receipts for ignored events and platform warehouse
  separation. Independent HTTP review exposed/fixed return of the already shipped
  portion after cancellation of the remainder; cancellation quantities remain fixed.
- `compileall` for the new package/fixture and `git diff --check` passed.

CI workflow `.github/workflows/marketplace-hub.yml` runs the complete acceptance
with a disposable Mongo service, checks exactly 9 real cases and zero skips, and
checks the Arabic page plus source compilation on Linux. Remote exact-SHA outcome
will be reported in #2677/PR #2680; no remote success inferred from local results.

Coordination notices were posted to ERP #462, observatory #2673 and advertising
PR #2679. No shared project writer, balance, reservation or journal was modified.
All material source is checkpointed on the task branch; full checkpoint SHA and CI
links are recorded in #2677. #1006 remains blocked by GitHub's comment limit.

Next safe action: review the Draft PR and official capability gaps; seller-specific
native read qualification is a separate authorized phase. No intent-only release
commit, merge, lease, /app mutation, deployment, provider call or business write.
