# Two complete trusted serializer outputs: conditional design proof

## Verdict

No concrete admission of non-derived *content* is introduced by the stated two-output factory. This is a conditional design assessment, not implementation/source/release acceptance. It does not require a parser for candidate bytes or a theorem covering every healthy marshal representation.

## Small constructive argument

Let T be the exact fresh code object created by the existing compiler from authenticated source and original options/path. Let H be the existing captured header metadata. The original expected output E0 is the full native serializer output for T,H. Only after a mismatch, E1 is another successful full output of that same serializer for the same T,H while retaining its existing filename object. T and all its fields remain unchanged. If candidate A equals E0 or equals E1 byte-for-byte, then A equals a complete output actually generated from trusted T. No inverse decoder, serializer injectivity or arbitrary alias-normalization claim is needed. This proves content matching, not a historical attestation of who originally produced the cache file; the original exact check had that same limit.

The held reference is to the existing read-only co_filename object. It neither substitutes a filename nor interns/rebuilds a string. In pinned CPython3.11.18, w_ref consults reference counts/interning and uses a per-dump pointer-identity table; native writer emits all fields and coherent reference indices. Each dump creates then clears its own table. The loader follows its own reference table and constructs code with the serialized fields; the temporary filename reference is ownership bookkeeping. Reusing this trusted writer avoids reimplementing its alias/interning rules for unknown input.

An exact full equality cannot admit a changed opcode, constant, nested code, hidden localsplus kind, path, mode-bound header, or appended payload merely because selected values match. It must match a whole valid trusted output. The same external-reference pattern can leave some outputs unchanged, or fail to cover other healthy outputs; neither observation invalidates this narrow safety argument or proves completeness.

## Native controlled observation

Run52120493821/attempt1 at workflow head792e9a… executes frozen5e1c5… on native CPython3.11.18/aarch64 with subjectM2364/tree645a. All five raw packets are245bytes with an identical16-byte header. Full py_compile equals full same-code-held (SHA57cad476…). Full original-M-expressions equals same-code-before and released (SHAf37bba4e…). The only differences are offset76 7a/fa, and offset213 reference index6/7; the filename payload itself is identical. The module-name/qualname reference is coherently shifted, while the later reference to slot5 is unchanged. Holding then releasing the reference reversibly changes this same code object's wire output.

This establishes that mechanism for this fixture/context and demonstrates the potential utility of the two-output design there. The new diagnostic never called the original validator. Its original-expression reproduction and same-code control are distinct fresh code objects, whose complete observed outputs match as stated; the production helper itself has not been patched or exercised by this run. Selected decoded public fields in the artifact are supporting fixture observations only, not a general complete-code/alias oracle.

## Required boundaries

The original expected0 fast path runs before any newly held filename reference. expected1 must use the identical compiled object and captured source/header inputs, compare the whole original actual buffer, and release its temporary reference after the single dump. All failures stay refusals. Every strict-buildFalse/source/mode/path/cache predicate remains unchanged. This adds at most one native serialization and buffer on mismatch; no unlimited variants, budget increases or assertion changes.

This design differs from normalizing unknown marshal bytes: both admissible packets are produced in full by the trusted factory. The prior generic comparator safety contract remains frozen for that different proposal; its unknown-parser requirements are unnecessary here.

Original175511 remains an executed FAIL, native31 remains a historical FAIL, and historical157positive controls are unchanged. Actual opaque application cache bytes were not fetched, decoded, classified or admitted. The one successful observation run does not resolve every311cache, everysourcefield, allplatforms, actualpair provenance or publication. Root-authorized patch review and fresh original gates remain separate.

## Immutable references

- CPythonv3.11.18 commit26badd80b6dc7786cd8fb63c3608a31f04754219, Python/marshal.c:295,551,604,925,1358,1489,1639,1660.
- Objects/codeobject.c:289,446,1798; Lib/importlib/_bootstrap_external.py:740.
- M2364 backend/release_protocol_v5.py:723 and strict-source paths:783,890,943; existing strictFalse adapter calls remain governed.

All source/packet work in this review is read-only hashing/static inspection and byte equality. No marshal.loads, code object construction, target execution, test or rerun was performed by the reviewer.
