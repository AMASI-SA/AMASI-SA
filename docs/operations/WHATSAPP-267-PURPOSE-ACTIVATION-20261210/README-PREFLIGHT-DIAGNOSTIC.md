# Read-only #267 preflight diagnosis

## Current evidence

The owner completed paired archival, restored the original Windows backup task,
captured a fresh prior backup and verified its off-host copy. The following
preflight stopped before any activation request. The saved inner code is
`STAGE_REJECTED_REVIEW_PRIVATE_STATE`, with safe prior task true and no partial
activation state. Exact recovery record SHA256:
`2d68ff3e0de90aab089743acac0388e6ee151d1ab1e4467ea859efc106e29ac3`.

That generic code can hide ordinary exceptions or fixed lowercase Meta codes.
It does not identify the live root cause. This new diagnostic reads current
state and emits a bounded stage, reviewed code/class and authenticated source
frame projection. It does not replay the original preflight or any activation.

## One-file owner delivery

Save `Diagnose-AMASI-267-Preflight.py` from `delivery-preflight/` into the same
Windows Downloads directory that contains the original `Activate-AMASI-267.py`
and `AMASI-267-Activation-Package.zip`. Keep all previous private records intact.

Delivery: **145724 bytes**.
SHA256: `a010bb9657f1e2c230214d303f4291d147f0f53cc32e0bfc9e38d187415151c8`.

```powershell
& {
    $ErrorActionPreference = 'Stop'

    $csaPreflightDiagnostic = Join-Path $env:USERPROFILE 'Downloads\Diagnose-AMASI-267-Preflight.py'

    if (-not (Test-Path -LiteralPath $csaPreflightDiagnostic -PathType Leaf)) {
        throw 'DOWNLOAD_PREFLIGHT_DIAGNOSTIC_TO_DOWNLOADS_FIRST'
    }

    if ((Get-FileHash -LiteralPath $csaPreflightDiagnostic -Algorithm SHA256).Hash -ne 'a010bb9657f1e2c230214d303f4291d147f0f53cc32e0bfc9e38d187415151c8') {
        throw 'PREFLIGHT_DIAGNOSTIC_FILE_HASH_MISMATCH'
    }

    python -X utf8 -B $csaPreflightDiagnostic --diagnose-preflight

    if ($LASTEXITCODE -ne 0) {
        throw 'PREFLIGHT_DIAGNOSTIC_STOPPED_SEND_OUTPUT'
    }
}
```

Return the entire sanitized JSON, including `ok:false` if a check fails.
The owner process returns exit 0 for a valid collected diagnostic, even when
that diagnostic finds a failure. Admission/transport/report failures return 2.
Neither result admits retrying an old launcher or activation state machine.

## What it checks

The host verifies the frozen 20-member program and its own identity, takes only
existing locks without creation, and performs up to 48 ordered read checks.
These cover prepared and prior profiles, required files/helpers, service state,
runtime planning, purpose credential validation, acknowledged backup/ciphertext,
capacity, image/container metadata and loaded prior runtime. It stops at the
first failing check and outputs only allowlisted status metadata.

The owner authenticates the exact original owner/package and failed recovery
record. It binds and compares the original activation, stopped continuation
and completed purpose records before and after the single SSH operation.
The embedded source is streamed on stdin to isolated Python, never placed in
the process command line. No private payload is in the downloadable file.

Commands are restricted to exact inspect/systemctl read shapes. Filesystem
mutations, unapproved child processes, sockets and SQLite connections are
rejected. No service/task change, archive move, capture/export, provider call,
pairing, activation or publication renewal is performed. The host observation
has a 240-second deadline; owner transport has a separate 600-second ceiling
and a 64-KiB stdout limit. Stderr is discarded rather than published.

## Explicit limits

Every result includes the same nine omitted checks: isolated image schema scan,
Meta container rehearsal, live SQLite ledger queries, HTTP health, Redis exec,
Rails owner watermark, Rails bot snapshot, stability checks requiring those
queries, and preflight proof-directory creation. These can cause writes or
require mutable execution, so they are not performed by this observer.

`ok:true` means all implemented read checks passed. It is not activation
readiness, a successful full preflight, or proof of the historical failed
attempt's exact cause. A current condition may differ from the earlier failure.
Safe frame metadata excludes private paths, source lines, locals, exception
payloads, environment values and customer information.

## Verification and next continuation

Root and independent reviewer passed 27 tests, exit 0: owner 12 and host 15.
The reviewer also checked the actual 48-check / nine-omission contract,
localized private errors and late-deadline reports. The deterministic builder
binds only five constants; reversing those lines restores the template bytes
and AST. Embedded source roundtrip and independent fresh-directory rebuilding
reproduce the delivery and manifest byte for byte. Live observation is pending.

See `PREFLIGHT-DIAGNOSTIC-TESTS.json`, `PREFLIGHT-DIAGNOSTIC-STATUS.json` and the
delivery build manifest for exact pins and evidence. Original reviewed sources
and fixtures remain on this operations branch; the prior 52-member review
closure is unchanged.

Root also read the newer Mezan #2340 publication handoff. Its backend identity
differs from the earlier #267 pairing proof, so a separately reviewed compatible
attestation is required before later pairing. This is not the current OVH
preflight error. See `MEZAN-2340-LATER-PAIRING-GATE.json` and the coordination
comment in CSA #271. Do not substitute #274's successor profile into #267 or
republish Mezan as a diagnostic step.

Next: collect this observation, fix only an evidenced cause, then review a
continuation from the preserved current frontier with compatible live backend
evidence. Root remains the sole first-release activation coordinator. Actual
activation, loaded real34/Meta/new backup proof and handset verification remain
pending. No activation or host observation occurred while building these files.
