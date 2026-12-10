# #267 bounded paired-copy archival and recovery

Status: owner executed paired archival and fresh prior capture/export successfully; preflight then stopped before activation. Do not rerun the recovery owner. See ACTUAL-RECOVERY-267-PREFLIGHT-STOP.json and the current recovery status.
Task branch: `codex/whatsapp-267-purpose-activation-20261210`.
Verified remote base: `132e3814b94624d250720f85a0e378fe5a09e2b6`.

## Actual basis

Owner observation completed at 2026-12-10T15:10:38.875386+00:00. Host has exactly
20 complete ciphertexts, no partials, 2,118,776,092 counted bytes and
163,656,945,664 free disk bytes. Two filenames belong to the expected prior
release family, eighteen to older families. The active latest/export anchor
is one snapshot; it is stale by 136,615 seconds, giving FRESH_BACKUP_REQUIRED.
It has not been freshly hashed on the host because the original freshness
gate precedes hashing. Windows has 17 complete ciphertexts plus one retained
partial, 1,905,464,468 total file bytes and 15,387,815,936 free bytes. Its latest
106,697,771-byte saved ciphertext was actually hash verified by the observer.

The stopped continuation raw SHA256 is
`cdf5b8ab969fca4d680909861f58cc0124ba75998b08d05d735a021e3067d916`.
The prepared inactive manifest SHA256 is
`213a619d65029366f2bb051f248241d457dcd5c720727bffcec0c8756a67d7fd`.
The original pair journal contains exactly BASE_FILES; switch journal is absent.
All these facts are owner-returned metadata, not root direct host execution.

## Selected operational contract

Prepare a finite archival extension preserving every byte. Keep the frozen
active limits of 20 files and 3 GiB unchanged. Select the oldest four to eight
eligible historical complete groups for which both devices currently verify
matching ciphertext bytes and canonical metadata. Host export acknowledgment
must bind the same ciphertext. Exclude expected prior/current sources, all
latest/attempt/export/success anchors, the two newest complete host snapshots,
partials, unknown suffixes and unverified/orphan groups.

Use fixed sibling archive directories outside the active spools, on the same
filesystem: host `/var/lib/amasi-chatwoot-archive-267-e478f145`; Windows under
the existing private recovery root as `chatwoot-archive-267-e478f145`.
Each vault is limited to 1 GiB, and active plus vault storage to 4 GiB. Require
at least 3 GiB physical free space before operations. These finite bounds are
based on observed headroom; they do not modify the original helper or conceal
physical usage. Renames preserve payload bytes, device/inode/mtime identities
and existing per-file metadata; they do not free physical space.

Every mutation requires exact private prepared-frontier admission, a new
exclusive recovery claim bound to the failed record, fresh plan/hash checks,
root/owner private directories, absent destination names, same-device moves,
durable per-step journaling and final identity/hash readback. Existing source
helpers, failed records, purpose keys and original pair/switch journals remain
unchanged. No deletion, encryption/decryption, capacity increase, generic
cleanup or automatic retry is included. Preserve incomplete Windows ciphertext
as evidence; do not treat it as an eligible complete backup.

The old Windows backup task may be paused only for this independent archival
maintenance after an exact Ready/definition check, and must be restored and
verified before the ordinary activation tail begins. This temporary operation
has its own failure receipt; it does not skip the activation tail's later
capture/export/preflight/pair-before-disable order. Do not resume an unknown
task definition or fabricate a success result after uncertain transport.

## Continuation

The new owner must strictly validate the exact stopped record and prepared
profile, preserve original bytes, and use the same original attempt/publication
in the existing pairing journal. After verified archival and restored old task,
perform original prior capture/export, preflight, live pairing, activation,
mounted proof, new off-host export, final loaded real34/Meta proof and task
enable in the established order. No old launcher rerun or absent-frontier
admission is allowed. Preserve six-hour publication/journal freshness and the
120-second live pair gate. Current publication expires 19:43:54 UTC on Dec10.

The resulting archive is preserved ciphertext, not a new decryption/restore
attestation. Retain an exact private move manifest and documented reversible
restore-to-active procedure under the original capacity/identity checks.

Current owner-returned result: retention maintenance changed and completed; fresh prior capture/export verified. Production runtime activation has not been requested. Root is sole external writer. Earlier sections describe the reviewed operation that has now run.

## Verified delivery and interruption handling

See `RETENTION-RECOVERY-STATUS.json`, `RETENTION-RECOVERY-TESTS.json` and
`delivery-recovery/AMASI-267-Retention-Recovery-Build.json` for all frozen pins.
The three focused suites passed 36 tests, exit 0. The actual host planner,
Windows validator and host apply were exercised together on temporary fixtures.
This is not a live Windows/NTFS or OVH execution claim.

A partial move is preserved with its original plan, per-file intent, and
completion records. Do not delete a journal, rerun the recovery owner, invoke
the old launcher, or move files back by a generic command. Return the sanitized
owner receipt. A separate recovery must read both vault journals, identify each
file by its original name and hash, verify source/destination existence, retain
private metadata, and prove the unchanged active count/byte and original
profile/helper identity constraints before any no-overwrite same-filesystem
reverse rename. When active capacity does not admit a complete group, use the
original exact restore workflow with a separately verified preserved ciphertext;
do not overwrite an active anchor or bypass its gates. No automatic rollback of
archive files, deletion, decryption, or restore attestation is supplied here.
