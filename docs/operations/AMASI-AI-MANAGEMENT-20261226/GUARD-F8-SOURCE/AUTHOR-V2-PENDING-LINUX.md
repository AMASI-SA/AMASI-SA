# Freeze v2: corrected cold fixture matrix; native verification pending

Status: **ready for independent static component review, not native acceptance**.
This supersedes v1's P1 coverage claim only. V1 files, report, patch and logs remain
unchanged in sibling accounting_map; its portable mechanism RED/GREEN remains
historical evidence. A raw v1 test snapshot is retained here. No CI, commit, push,
source intent, guard, app, lease, or deployment action occurred.

Checkout: C:/Users/amasi/.codex/worktrees/mezan-amasi-py311-cache-validator-fix-20261227/AMASI-SA.
Branch codex/amasi-py311-cache-validator-fix-20261227; HEAD/base remains
M2364c6186b9d7c78938e2db895b367c15964e496. Only the two authorized files changed.
Net diff from M:13 runtime lines plus253 test lines,266 insertions.

## Reason and exact v2 change

V1 P1 used only the rich fixture with a nested function. Its internal filename
sharing can make FLAG_REF present without an external filename reference, masking
the proven original cold rejection. It is a useful compatibility control, not
adequate evidence for that regression. Root authorized this test-only correction.

P1 now uses two literal-source variants at each optimize0/1/2 (six subtest
iterations): the ORIGINAL37-byte fixture from175511 and5e, plus the rich nested
fixture. The37-byte source SHA256 is
6829d66210403ce032019debb3bee7a548f23f55534228d26dacaf7f71e01d40.
It is exactly `# local UUID fixture only` newline `VALUE = 42` newline. Its sole
module code has no nested code object to share the filename internally.

The child constructs its own Path, passes a temporary resolved filename into
native py_compile, and does not retain a filename string across validator
serialization. The validator's first compile/serialize expressions remain
unchanged. Trusted module copies, isolated fresh-prefix child, unchanged source/
cache assertions, and all N1 rich-fixture mutations remain as in v1.

Static comparison proves P1 is the ONLY definition changed versus v1. Runtime
bytes are identical to v1. All48 other production definitions and32 original
test definitions remain AST-identical to M; no original assertion changed.

## Repair and native causal evidence retained

The runtime keeps original full-byte equality first. On mismatch only, retain
code.co_filename, serialize the SAME once-compiled CodeType with SAME timestamp/
size once more, compare full bytes, and delete the reference in finally. No
unknown decode/parser, bit patch, second compile, intern normalization, flag,
permission, source/header/path/opt/mode/symlink/manifest or strictFalse change.

The v1 report records raw5e's two-byte difference and reference-table analysis:
offset76 plain shortASCII FLAG_REF, and offset213 co_qualname's reference index
shift, with no later use of the new filename slot. Original175511 rejection,
5e held==py_compile/released==original, and successful original CI157 are separate
immutable evidence. Nothing here analyzes actual application cache bodies or
claims every legal marshal representation is admitted.

## Fresh v2 portable verification

Windows CPython3.13.15, existing numpy246 venv, checkout-root cwd; per-process
PYTHONPATH=backend;. and PYTHONDONTWRITEBYTECODE=1. Original unittest runner style:

`python -m unittest -v` with ReleaseIdentityTests methods
test_cold_timestamp_py_compile_cache_is_accepted_at_each_optimization,
test_cache_mismatch_serializes_same_trusted_code_once_more,
test_cache_alternative_serialization_error_remains_closed,
test_timestamp_cache_payload_header_and_name_mutations_fail_closed.

Result:4 parent tests PASS/0FAIL/0ERROR/0SKIP,3.152s, exit0. P1 executes six
subtest iterations, N1 executes23 mutation subtests, and the other two parents
check same-CodeType/native-serializer reuse and injected ValueError failclosure.
These are not31 separate unique parent cases or a Linux result. The real
serializer is wrapped for observation; target admission logic is never stubbed.

N2 (9subtests) and I1 (6subtests) remain present, unchanged, and NOT RUN LOCALLY.
Existing25 tests are not represented as rerun. Windows0600->0666,
directory0700->0777 and missing mkfifo prevent POSIX/full-package certification;
no skip or waiver was added. Native Linux execution of all affected cases and
original readiness neighbors is still required. The prior native failure is not
claimed to reproduce under313, where both P1 variants are compatibility controls.

Both files parse with AST feature_version3.11; git diff --check passes. The
initial missing ignored release_identity.json diagnostic in the local log is
the original failclosed bootstrap of an unbuilt checkout, not a test failure.

## Frozen bindings

Runtime raw: e67154c9668f0b58fbc92c72beae7ec37e23f03c4d51d5e82608f249bb30a60d.
Runtime LF:54ace456e6b04f825e5d0582962d754c115d6c8cd0d00e65c87e76a32b9cbd69.
Test v2 raw:4ff0dcfa46950c963115cfe02d2f651908cc6f5ff172b1d1214e0a5f25b3d5b8.
Test v2 LF:738cfe7a4e948d5cf1ce7676f4ebd9ad5471d1a876ba66793c594310545f6860.
Test v1 raw:e693eb74ffcc07105ad67b234c1799542ad36705cc3b2fef97ccedb233b0c313.

COMPONENT-V2.patch preserves the complete authorized source delta. The runtime
and test remain uncommitted pending root/static review and native verification
decision. The existing financial intent and all frozen source/CI artifacts remain
unchanged. No Linux, full-source, publication, cost-completeness or budget-cap
acceptance follows from this freeze.
