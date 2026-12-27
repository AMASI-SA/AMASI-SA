# Original source-f8 CI collection: completed archive

Target: f8a04de5c3fe76fd0d7f64e81f92d30354b96d1c / tree
d358530bb8490eff9217923f4fb08a4470d4fc9e, original pull_request/attempt1 on
Draft same-repository PR2588, base M2364c6186b9d7c78938e2db895b367c15964e496.
Final raw snapshot: snapshots/20261227T154755024393Z. Production was still M.
Synthetic c9ba58f67c3578dacfa66872ca0d65b8f7e41efb has M+f8 parents and the
exact f8 tree. Source CI or artifacts from another SHA were not reused.

## Original results and checkout proof

All9 workflows SUCCESS, all original attempt1.25 checks:19SUCCESS,6 original
conditionalSKIP; required4 each SUCCESS.24 native jobs:18SUCCESS,6 conditional
SKIP. All18 completed executable jobs have an actual stdout checkout bound to
f8 (13 jobs) or its exact-tree synthetic merge c9ba (5 jobs). Skipped jobs have
no invented checkout or test pass. Per-run original API/jobs/steps/artifacts and
raw stdout are under runs/<run-ID>/; all nine original run-log ZIPs pass CRC.

The six skips are two downstream Settings suites, two downstream Direct Active
Publication suites (original scope-not-applicable branches), and source-A's
Readiness clean-clone/manual-redeploy jobs. Scope guards themselves succeeded.
These are not pytest skips or author-created waivers. Host20.20.2 and24.19.0
engine/dispatcher contracts actually ran,10 tests per host; Frontend source
build's dispatcher/toolchain57 ran. Source-A's skipped clean-clone cannot stand
in for the later required B clean-clone or deployed verification.

## Directly affected native suite

Backend preflight job161182350936 checked out f8, set up Linux CPython3.11.18
x64, and ran the original unfiltered five-module unittest command. Actual
stdout:163 tests,5.207s,OK,0F/E/S. Exact raw log16811B has SHA256
e645fde5313ce302e06e31795cfd78398ad0d91b989bd8517e4f0732f6b82d88.
The separate immutable terminal companion contains that log, exact GitLF source
and the31-method/default-loader binding, manifest
a884dcf61d418feb006eb8f2042daf5e061775b89f30aa60000263fddd72b31e.

This covers all31 test_release_identity parents, including corrected minimal/
rich P1 times optimize0/1/2, N2 native shape/mode/FIFO/symlinks, I1 full source
binding/strictFalse/excluded caches, two factory/error checks, and all25 old
methods including normal Python boot caches. The original runner is nonverbose:
no successful per-method/subtest names or individual unittest XML exist. Coverage
is actual native whole-module command + exact source + successful163 total,
not fabricated per-node XML or a Windows substitute. P1's6, N2's9 and I1's6
subtest iterations are not counted as extra unique parent tests.

## Other actual original results (not summed as unique tests)

- Operational Backend:9641 passed,151 subtests,1054.98s. Its XML advertises9792
  including those subtests. Demand115 passed/60.15s; worker4 passed/18.25s;
  additional backend contracts16 passed with18 subtests.
- Stock Eligibility:7794 passed,97 subtests,782.20s; XML advertises7891. The
  raw XML classnames differ by the backend. prefix from Main. Removing ONLY
  that literal prefix yields7544 repeated parent IDs, so totals are not added.
- G47: projection262/98subtests, native359/127subtests, inventory68,
  supplier-bundle120, order-cost436; frontend241 and337 in separate commands.
- Security:88 passed with1 original deselection,83 passed,216 passed with29
  subtests,57 passed; Node210; frontend6002 tests/515 suites. These commands
  and their existing selection remain original, not new skips or thresholds.
- Operational Frontend2016/126suites; Qoyod168. Browser acceptance succeeded
  with original artifacts retained; it is not a live production browser probe.

Nine original JUnit XML files were parsed as data: all0 failure/error/skip nodes.
Suite header counts and actual testcase nodes are separately recorded in
FULL-VALIDATION.json to avoid inflating parent counts with subtests. Commands
and suites overlap; no grand unique-test total is claimed.

The original demand benchmark reports cold first HTTP200 at1654.443979ms and
first_useful_target_met=true; ready p95=10.059795ms. It uses isolated loopback
Mongo/ASGI with200 suppliers/5000 movements, not browser paint, production load,
or financial acceptance of live orders. Original thresholds were not modified.

## Artifact and transport integrity

14 locally archived original artifact ZIPs have matching API SHA256 digests,
ZIP CRC, and all extracted member hashes. Nine run-log ZIPs have independent
hashes/CRC records; run-log endpoints provide no artifact API digest, so none
is invented.15 artifact API records are retained in total: candidate17982957435
is the ONE delegated download/independent byte audit, owned by release_checks.
Its immutable34-member review is separately at
amasi-guard-f8-candidate-byte-review-20261227/release_checks (REPORT89a5a2428dfddc02f8cda1f2f8830f3a343f22f0306749915ef64edb8f011fe5,
MANIFEST31a6331eefd809894d9308de96e960a22643433787f54808c65920ea6f6803e0).
No local duplicate candidate ZIP or generated-assets byte audit is claimed.

One original retrieval failed: Stock attempt1 logs ZIP GET returned TLS handshake
timeout. The first JSON/error and original raw stderr copy are preserved under
runs/52126242966 (FIRST raw SHA256
0b36754009683d43a91f8d17574448762c4852cd83a9171789bf037cf56386b8).
After classification, the same read-only archive request recovered normally;
the original CI attempt remained1 and SUCCESS. The collector stayed in its
original sorted run order. No TLS/auth/proxy/timeout configuration, CI rerun,
test assertion, workflow, threshold or source was changed to obtain green.
Raw console escape bytes were saved only to files and never displayed.

## Freeze and decision boundary

The terminal13-member companion remains unchanged. This full folder now includes
the historical WIP snapshots and first transport failure as well as final API,
all original job/run logs, artifact APIs/ZIPs/members, XML/benchmark validation,
collector source and this report. MANIFEST.json binds every retained file except
itself. No collector will continue writing after this freeze.

I authored the repair/tests/probe; this is external CI evidence collection, not
an independent self-approval of the patch. Independent qualified source-input
review was performed separately by shared_memory/root. No merge, new B, B CI,
app/guard/service/lease/provider/financial operation or publication was performed
by this collection. This source's success does not certify every legal marshal
representation, actual unknown application cache bodies, complete live costs,
ad authority, or the15000SAR hard cap. The independently managed B/R11 work
and their evidence remain separate.
