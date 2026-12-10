# Read the stopped prior-export failure

The owner returned `OFFHOST_BACKUP_EXPORT_REVIEW_REQUIRED`, with activation requested/performed/outcome-unknown all false and retry forbidden. The frozen source reaches this wrapper after a successful prior capture and before Windows task disable or activation. The actual state file has not yet been read back.

The wrapper combines subprocess exceptions (including timeout), nonzero exporter exit, and empty/oversized output. The public error does not identify which occurred. The 3600-second transfer watchdog and 3900-second outer timeout are configured ceilings, not observed durations.

## Diagnostic

`Read-AMASI-267-Export-Failure.ps1` is a bounded, local, read-only projection. It reads begin/state/result and the shared exporter latest-attempt/latest-success receipts, privately correlates the capture, and reports only flags, byte counts, fixed error codes and timestamps. It performs no writes, SSH, process control, export, acknowledgement, ACL mutation or ciphertext hashing.

The owner records are correlated using their exact source/profile, phase, error, flags and attempt/binding fields. Latest exporter receipts are explicitly **not owner-specific**: the scheduled backup can replace them. Compare their timestamps with the owner start and the observed result-file modification time, treating the association as tentative. Successful receipt snapshot matching is a separate boolean, not proof of which process produced it.

Ordinary transfer failure deletes its own partial file. Missing partials do not prove that no transfer occurred. An archive at the expected size does not prove its hash or remote acknowledgement. This diagnostic never resumes the stopped operation.

## Delivery and review

- File: `Read-AMASI-267-Export-Failure.ps1`
- Bytes: 9361
- SHA256: `5714ec6d1d266cea789c96297e6b26d1b924f64596bba06f280be4c0dda10841`
- Root and independent final-source review accepted; PowerShell 5.1 semantics reviewed.
- PowerShell is not installed in this execution environment: no executed PowerShell or live Windows verification is claimed.
- Current owner is preserved byte-for-byte at SHA256 `1a1f932b56ddcbaed8e448dc650f6c56ed9b8228cbe6c1dc9e30223e6d154c8b`.

## Owner action

Save the diagnostic in Downloads. Verify its exact hash and execute it once in PowerShell. Return the sanitized output. Do not rerun the previous activation owner/exporter or remove any attempt record. A further continuation needs evidence-based review from this stopped frontier.

## Checkpoint

Operations-only task branch `codex/whatsapp-267-purpose-activation-20261210` in `AMASI-SA/AMASI-SA`. Parent checkpoint `7cfbec26c3535ae8303f7079fd9b83bb747c44b0`. Resulting commit is recorded in owned CSA #265/#271 comments. No release-source merge, hosted CI, production change, or direct Windows/OVH execution was performed for this readout.
