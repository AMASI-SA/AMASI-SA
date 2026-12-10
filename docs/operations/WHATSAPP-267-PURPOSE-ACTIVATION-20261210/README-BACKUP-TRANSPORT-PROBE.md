# Inspect the stopped backup transfer

The actual owner readout establishes a successful captured-backup stage, 107,220,139 expected bytes, and absent current Windows archive/sidecar/export receipt. The shared latest exporter receipt reports `ROUTINE_EXPORT_HASH_OR_TRANSPORT_FAILED` after 3,605.585836 seconds. That duration fits the 3,600-second transfer watchdog; it does not record that the timer fired. The combined error cannot separate SSH exit, received length or hash. The older successful snapshot has the same size but a different identity and cannot substitute.

The remote original exporter hashes the complete archive before emitting any ciphertext. Therefore a server read/hash stall and a transport/EOF stall can both look silent. The export path does not acquire the capture lock. Its ordinary failure cleanup removes its partial, so missing partials do not prove zero received bytes.

## Current diagnostic

`Inspect-AMASI-267-Backup-Transport.py` reads the exact stopped owner begin/state/result and correlates the capture binding. It uses existing noninteractive strict-known-host SSH to authenticate the host, frozen routine helper, exact snapshot sidecar and archive. The first call verifies the complete ciphertext hash on the host and reports its read duration, actual snapshot age and current-latest match. The second call transfers only a 1 MiB prefix to memory, validates its framed length/hash/nonce and binds it to the inspected stable archive identity.

There is no exporter invocation, backup capture, acknowledgement, decryption, owner retry, task control, activation or file write. Only fixed failure codes, booleans, finite bounded numeric values and sanitized timestamps are printed. Raw ciphertext, private IDs/hashes, commands and stderr are not printed.

Each remote call has a 25-second alarm. Each local exchange has a 40-second wait budget and bounded cleanup; OS process creation can have its own delay. A short progress message appears every 10 seconds of waiting. Pipe workers close only their own handles. Any incomplete cleanup prevents success and is reported.

The probe uses explicit reviewed SSH arguments, not the unobserved `ssh_args()` imported by the original exporter parent. Successful sampling proves only current bounded transport, not the full archive export or repair of the earlier failure.

## Verification

Final file: 22,963 bytes, SHA256 `6bac77b426ab73b05e59732599c2abd4599ae60fab310142407175f81a451a68`.
Root and independent reviewer each passed 12 focused offline tests. An independent execution of the actual embedded observer against temporary fixture files passed full hash, 1 MiB frame, corruption rejection and changed-archive rejection checks. Host identity/UID constraints were simulated only for fixtures. No live Windows, SSH or OVH execution is claimed.

Save the file in Downloads, verify that hash, then run `python -X utf8 -B <file> --inspect-backup-transport`. Return the sanitized output. Do not rerun the old owner or remove stopped records. A successful diagnostic is not activation readiness.
