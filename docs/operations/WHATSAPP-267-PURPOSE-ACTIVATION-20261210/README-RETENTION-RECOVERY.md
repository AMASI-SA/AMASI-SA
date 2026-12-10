# #267: one-time recovery after the backup count limit

## Current state

**Later owner execution:** archival completed on both devices, the original Windows task was restored, and fresh prior capture/off-host verification passed. The subsequent preflight stopped with NO_SWITCH_STARTED before activation. Do not run the historical command below again. The current next action is the read-only `Read-AMASI-267-Recovery-Preflight.ps1` projection; return its bounded failure code and record hash. See `ACTUAL-RECOVERY-267-PREFLIGHT-STOP.json`.

## Historical delivery state

The owner's read-only observation at 2026-12-10T15:10:38.875386+00:00 established
20 complete host ciphertexts, no host partials, and 2,118,776,092 ciphertext
bytes. The count limit is reached; physical disk space is available. The latest
expected-prior backup is stale by 136,615 seconds and cannot be reused. Windows
has 17 complete ciphertexts and one preserved partial. No #267 switch started.

The new recovery package is reviewed and ready for the owner to execute once.
No actual archival or activation was performed while building or testing it.
Root remains the sole activation coordinator. These files are operations
artifacts on a dedicated task branch, not a new Mezan deployment source.

## Download and run

Save these two files into the same original Windows Downloads directory:

| File | Bytes | SHA256 |
|---|---:|---|
| `Recover-AMASI-267-After-Retention.py` | 34740 | `af55de9964a408047cff81f06e331fb880fc17d50eb2ea7d3656deb91d171bef` |
| `AMASI-267-Retention-Recovery.zip` | 14241 | `3a4c33d18ca917ebe8ec97e78a895a6b8c6601816e9d70482e1fe9ca51a2bd1b` |

Keep the original activation owner/package, completed purpose transfer, renewed
continuation owner/package, and verified release cache in their existing
locations. In particular, the same directory must retain the exact
`Continue-AMASI-267-Renewed.py` and `AMASI-267-Continuation-Renewed.zip` already
used for the failed capture. The new owner authenticates these dependencies.
It reuses the verified release cache; it does not download the large release again.

Use the same Windows user and SSH configuration as the completed observation.
Do not extract the recovery ZIP. Run once:

```powershell
& {
    $ErrorActionPreference = 'Stop'

    $csaRecoveryOwner = Join-Path $env:USERPROFILE 'Downloads\Recover-AMASI-267-After-Retention.py'
    $csaRecoveryPackage = Join-Path $env:USERPROFILE 'Downloads\AMASI-267-Retention-Recovery.zip'

    if (-not (Test-Path -LiteralPath $csaRecoveryOwner -PathType Leaf)) {
        throw 'DOWNLOAD_RECOVERY_OWNER_TO_DOWNLOADS_FIRST'
    }
    if (-not (Test-Path -LiteralPath $csaRecoveryPackage -PathType Leaf)) {
        throw 'DOWNLOAD_RECOVERY_PACKAGE_TO_DOWNLOADS_FIRST'
    }

    if ((Get-FileHash -LiteralPath $csaRecoveryOwner -Algorithm SHA256).Hash -ne 'af55de9964a408047cff81f06e331fb880fc17d50eb2ea7d3656deb91d171bef') {
        throw 'RECOVERY_OWNER_FILE_HASH_MISMATCH'
    }
    if ((Get-FileHash -LiteralPath $csaRecoveryPackage -Algorithm SHA256).Hash -ne '3a4c33d18ca917ebe8ec97e78a895a6b8c6601816e9d70482e1fe9ca51a2bd1b') {
        throw 'RECOVERY_PACKAGE_FILE_HASH_MISMATCH'
    }

    python -X utf8 -B $csaRecoveryOwner --recover-reviewed-release

    if ($LASTEXITCODE -ne 0) {
        throw 'RECOVERY_STOPPED_SEND_OUTPUT_NO_RETRY'
    }
}
```

Return the final sanitized JSON, including any failure. Do not rerun an old
launcher or this new recovery attempt after it claims its exclusive record.
Publication freshness remains six hours and expires at
**2026-12-10 22:43:54 Asia/Riyadh**. The existing journal freshness and live pair
gate are also retained. An expired gate stops; timestamps are never rewritten.

## Scope and sequence

The tool verifies existing ciphertext and canonical metadata on both devices,
selects the oldest four to eight eligible historical groups, and preserves
them in private same-filesystem sibling vaults. Each vault is bounded to 1 GiB;
active plus vault storage is bounded to 4 GiB; at least 3 GiB physical free
space is required. The original active 20-snapshot / 3-GiB limits remain intact.
Current-source groups, anchors, the two newest host groups, partials and groups
with unknown suffix files are excluded. Renames do not delete payload bytes
or free physical disk space.

The original Windows backup task is paused only during separate archival
maintenance and verified restored before the original activation tail starts.
The new record binds the exact failed continuation hash and prepared profile,
while retaining the existing pairing attempt, publication and original records.
After archival proof it performs fresh prior capture and off-host export,
preflight, signed live pairing, original activation, mounted proof, new off-host
export, final loaded real34/Meta proof and successor-task enable in that order.

Progress markers are flushed at each material stage, including copy
verification, Windows archival, host archival, prior backup capture/export,
live pairing and activation. These are stage messages, not percentage estimates.
An interruption preserves its private intent/completion journals and stops.
Archive bytes are not a new decryption or application-restore attestation.

## Verification and reproducibility

Root and an independent reviewer observed 36 focused tests passing, exit 0:
13 host, 14 owner and 9 Windows/cross-module tests. The actual host planner,
Windows validator/local archive and host apply function were exercised together.
Host fixtures exercise real Linux no-overwrite rename. Windows fixtures use a
POSIX filesystem with a Windows rename shim and synthetic ACL/task/SSH responses;
live Windows/NTFS and OVH execution remain pending.

The deterministic package builder changes exactly three owner constants and
roundtrips both frozen modules. Independent fresh-directory rebuilds reproduced
all three generated outputs byte for byte. Source pins, test output and build
metadata are in `RETENTION-RECOVERY-STATUS.json`, `RETENTION-RECOVERY-TESTS.json`
and `delivery-recovery/AMASI-267-Retention-Recovery-Build.json`.

The frozen original dependency closure is retained in the earlier
`AMASI-267-Continuation-Renewed-Review.zip.gz` on this task branch. Its gzip
SHA256 is `56a96ec08b8bebcfb324c79ed0350347293d19f2bb45b298bb7834a62b866154`;
the contained ZIP SHA256 is
`fc978d383071fc3e4249b35bf2ac9965d3854648a681afa4e7afae038ea2b793`.
No credentials, private failed records, transfer payload or customer data are
included in the new delivery or review sources.

## Continuation ledger

Issue #1006 previously rejected additional comments because it exceeded 2500
comments. The durable task status and existing owned coordinator comments in
CSA #265 and Mezan #2335 record the exact resulting checkpoint SHA. The next
safe action is the single owner execution above followed by receipt review;
controlled WhatsApp handset testing follows only verified activation.
