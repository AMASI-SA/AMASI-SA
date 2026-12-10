# CSA267 owner input admission failure

The exact delivered continuation is 1,175,819 bytes, SHA256 `f1bfa89676215686d41446ff8392374d838713c041f498dbca520bd10397f37e`. Its remotely verified checkpoint is `6cb64f9142685bfa5f9c446db273a9bbd6705056`, tree `6588dacd710487de7126bab014f5660235757dae`. The task branch and owned coordination ledger agree. Local files are a connector-backed staging directory, not a Git checkout; local Git cleanliness is not claimed.

## Actual user result

The user returned the short admission-only schema `amasi267_rubyopt_activation_owner_v1`, `ok=false`, `reason_code=OWNER_INPUT_CHANGED`, and activation requested/performed/outcome-unknown all false. The receipt is preserved in `ACTUAL-RUBYOPT-267-OWNER-INPUT-FAILURE.json`. No execution timestamp, file contents, local metadata values or activation-attempt directory state were supplied.

The short result shape is emitted by the admission exception branch in `main()`. An `execute()` result additionally includes revision, profile, task outcome and final proof. Therefore this invocation did not enter the claim, remote stages or activation sequence. It does not independently prove that another attempt directory is absent; the diagnostic checks presence without altering it.

## Exact source boundary

`OWNER_INPUT_CHANGED` occurs at one site: the new owner's `read_plain()` equality of initial path metadata, opened descriptor metadata, descriptor metadata after reading, final path metadata and returned length. It is not a generic import exception or a demonstrated SHA256 mismatch.

The first possible input is `Prepare-AMASI-267-Rubyopt-Revision.py`. Later possibilities are preparation begin/result, four retained records and five original backup helpers, a total of twelve fixed inputs. The previously successful preparer uses the same stable metadata fields but omits `st_ctime_ns`; the new owner includes it in the cross-API comparison.

The existing successful preparation directory is expected. New admission imports the original read-only preparation helpers and does not invoke the old `claim()` or `main()`. There is no source evidence that simply retaining successful preparation is this failure's cause.

## Primary-source compatibility lead

CPython issue https://github.com/python/cpython/issues/157671 documents that Windows pathname `stat().st_ctime_ns` and descriptor `fstat().st_ctime_ns` can have different meanings for the same file: creation time versus metadata change time. Its example reproduces on official Python 3.14.7 builds; the discussion recommends consistent APIs when comparing change times.

This is a plausible compatibility defect in the new reader. It does **not** establish this user's Python version, filesystem values, affected filename or actual cause. The fixed-input diagnostic must return actual equality and expected-hash results before that conclusion is used for this stopped attempt.

## Next safe action

Run only the reviewed local diagnostic. It reads bounded fixed inputs and reports equality booleans, mismatch field names, expected size/hash matches, Python version and attempt/target presence. It must not emit private content, absolute paths or raw timestamps; import project programs; call SSH/network/subprocesses; query or change scheduled tasks; or create, delete, rename or rewrite records.

If actual results show exact file hashes and stable metadata within each API, with `st_ctime_ns` as the sole cross-API difference, the narrow repair should preserve full path-before/path-after and descriptor-before/descriptor-after change-time checks, while comparing only compatible fields across APIs. The activation program's content pins, path safety, limits, single-link checks, journals, evidence freshness, host code and activation gates remain required. This document does not authorize bypassing any failed check or retrying the current launcher.

Production changed by this invocation and diagnostic preparation: **no**. Actual OVH activation, signed purpose-pair verification, loaded knowledge and handset acceptance remain pending.
