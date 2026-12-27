# Native bytecode validation: diagnosis before source change

Subject M: `2364c6186b9d7c78938e2db895b367c15964e496`.
Tree: `645a3fb1ba3eecf6e001738466a93023f0b87b7d`.
No validator, production source, flags, service, lease, or deployment change is included.

## Confirmed boundary

Original run 52115630895, attempt 1, GitHub-hosted Linux ARM64 CPython 3.11.18
executed the frozen probe 1755116491679bf8a248e5854d022f3389db9de8161a95efa77563cdb35b40ea.
It verified M and protocol source SHA1961ac18a5363ec425ceec4f98f96f611d378b09e19380d4756bd6776987d8ef,
then called the original M validator, which rejected its own timestamp/optimize0
py_compile fixture. Exit 1 was the product-boundary rejection, not setup failure.
The 17-member ZIP independently matches API digest
84b422160231902dc6cf00b519b6033a9c28f6c0df08009b0bdbe20f56269be3,
passes ZIP CRC, and matches every extracted member. This is not Emergent-native
or evidence about any actual application cache body.

The separate original CPython 3.11.18 CI positive remains material counterevidence:
157 tests passed, including normal Python boot with derived caches under umask077.
The defect is context dependent; it is not evidence that every 3.11 cache fails.

## Next discriminating experiment

`native_m311_marshal_reference_probe.py` is an isolated fixture-only diagnostic.
SHA256: 71606b09946d09546766d386cc5014bd5fb50b56c113c05c0876307a260f3e3e.
It requires exact 3.11.18, M/source hashes, -I -S -B, and an unused external prefix.
It preserves generated py_compile bytes and bytes from the exact original compile/
timestamp expressions, then tests one external filename reference on the SAME
compiled code object (before/held/released). It captures offsets/bytes, not only
an equality result. All raw captures precede any fixture decode. marshal.loads
can receive only byte packets generated there from the fixed literal fixture;
no external/application cache path or body can enter it. All resulting code fields
are compared as data, never executed. This asks a new causal question and retains
the original failed run unchanged. The probe has only local AST syntax validation;
it has not been executed on 3.11 yet.

The local Windows CPython 3.13.15 control did NOT change bytes when a filename
reference was held/released. That is a negative control, not a 3.11 explanation.
No local 3.11 runtime, WSL distribution, or Docker runtime was established.

## Candidate remedies, not approved implementation

1. Retaining a filename reference alone is NOT a sufficient repair. Even if it
   fixes this fixture, it does not establish independence from heap/interner state
   or preserve all healthy native compiler outputs. No such patch is proposed.
2. A narrow representation-only comparator may be appropriate if the native diff
   proves reference/interning serialization annotations are the sole differences.
   Keep exact original header, source, path, cache-tag, optimize, mode, symlink,
   sourceless, manifest, and build-time no-cache predicates. Compare every code
   field/constant/nested code/line and exception table to freshly compiled trusted
   source. Do not call marshal.loads, import, or construct executable code from an
   unknown cache. A bounded data-only wire matcher would need explicit supported
   CPython format, complete consumption, valid references, type preservation,
   rejection of cycles/forward references/unknown tags, and linear work/storage.
   Reference aliasing and interning equivalence must be specified from the new
   native evidence before this is an implementable design. Unsupported forms fail.
3. Finite expected byte variants remain a possible smaller remedy ONLY if a
   bounded, complete native representation domain can be proved. Trying variants
   until a test passes or accepting header/source metadata alone is insufficient.

Existing exact-byte acceptance should remain a fast path. Any proposed fallback
must reject changed bytecode, constants, nested code, filename, flags, line tables,
exception tables, appended data, malformed references, and mismatched headers.
No change may allow unknown cache content or treat a successful source-only status
probe as runtime cache acceptance. The original negative matrix is being reviewed
independently by release_checks.

## Decision gate

Wait for root/shared_memory review and one native run of the new frozen probe.
Only then propose the smallest demonstrated source contract and file ownership.
There is no source fix or publication acceptance in this document. Changing the
frozen validator would require reviewed new source A, new intent-only B, and fresh
native verification; the existing financial intent is not amended in place.
