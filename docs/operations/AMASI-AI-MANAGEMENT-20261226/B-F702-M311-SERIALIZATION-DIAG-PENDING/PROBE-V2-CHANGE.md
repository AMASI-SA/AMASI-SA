# Diagnostic probe v2: static hardening only

Previous artifact (retained unchanged): `native_m311_marshal_reference_probe.py`.
SHA256: `71606b09946d09546766d386cc5014bd5fb50b56c113c05c0876307a260f3e3e` (9118 bytes).

New artifact: `native_m311_marshal_reference_probe_v2.py`.
SHA256: `5e1c5f01a56b0c2aac1b1ca153e2457b3fe31ae627c0798a9945ae787f6e7fce` (9801 bytes, 173 lines).

Root authorized only two diagnostic safety corrections after shared_memory review:

- Every Git read now uses `--no-optional-locks`, preventing optional index refresh.
- The new output path rejects traversal and symlink leaves, requires an existing
  canonical parent outside the subject before mkdir, checks the created root's
  canonical outside identity, and rechecks canonical root/fixture parent before
  the first fixture write. A symlink parent or `..` cannot silently redirect it.

Static validation used local CPython 3.13.15 with `-I -S -B` to parse AST and
compare source text only. Both ASTs parse. The helpers `need`, `sha`, `code_fields`,
the main function before output-path handling, and the complete fixture write /
serialization experiment tail are unchanged. The unified diff has only the Git
argument and output-path validation hunks. The original M validator, literal
fixture, intended question, and previous failed native evidence are unchanged.

Neither v1 nor v2 was executed in this revision. No validator, normalizer,
repository source, CI, guard, service, lease, or publication change is authorized
or included. Root/shared_memory review and separate native-run authorization
remain required. The v1 design document is retained as historical design input;
its v1 probe hash is not an assertion that v2 has run.
