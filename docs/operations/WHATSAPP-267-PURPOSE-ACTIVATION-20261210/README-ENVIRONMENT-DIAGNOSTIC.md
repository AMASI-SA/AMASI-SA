# #267 environment-shape companion

## Why this observation is needed

The owner's reviewed preflight diagnostic passed 38 checks, then rejected
Rails `Config.Env` with `environment_duplicate_or_invalid`. The exact parser
uses this error for invalid variable names and repeated names, including equal
values. The actual category is not yet known. Neither deleting variables nor
changing duplicate handling is justified by that combined code alone.

The companion reads both Rails and Sidekiq, both pinned image Env arrays and
the active env-file through the authenticated stack parser. It emits bounded
shape counts, fixed problem categories and private comparison results. It never
emits environment values, hashes of those values or arbitrary names. The
RUBYOPT comparison recognizes the exact existing env-file plus explicit adapter
construction without choosing a first-wins or last-wins rule.

## Owner dependency

Save the new `Inspect-AMASI-267-Environment.py` beside the already downloaded
`Diagnose-AMASI-267-Preflight.py`, original `Activate-AMASI-267.py` and original
`AMASI-267-Activation-Package.zip` in Windows Downloads. The existing diagnostic
must remain exactly 145724 bytes / SHA256
`a010bb9657f1e2c230214d303f4291d147f0f53cc32e0bfc9e38d187415151c8`.
No new activation ZIP is needed for this read-only observation.

New file: **106299 bytes**, SHA256
`e3569408bc40eb417e5e66fe06d3185ecdbfbda189c421b827ddc4103fc4f080`.

```powershell
& {
    $ErrorActionPreference = 'Stop'

    $csaEnvironmentFile = Join-Path $env:USERPROFILE 'Downloads\Inspect-AMASI-267-Environment.py'

    if (-not (Test-Path -LiteralPath $csaEnvironmentFile -PathType Leaf)) {
        throw 'DOWNLOAD_ENVIRONMENT_INSPECTOR_TO_DOWNLOADS_FIRST'
    }

    if ((Get-FileHash -LiteralPath $csaEnvironmentFile -Algorithm SHA256).Hash -ne 'e3569408bc40eb417e5e66fe06d3185ecdbfbda189c421b827ddc4103fc4f080') {
        throw 'ENVIRONMENT_INSPECTOR_FILE_HASH_MISMATCH'
    }

    python -X utf8 -B $csaEnvironmentFile --inspect-environment

    if ($LASTEXITCODE -ne 0) {
        throw 'ENVIRONMENT_INSPECTION_STOPPED_SEND_OUTPUT'
    }
}
```

The new companion pins that existing diagnostic before importing its read-only
admission and transport functions. It rechecks the dependency and immutable
private records before and after the one SSH operation. Host source travels via
stdin to isolated Python. No original activation or recovery entry point runs.

## Scope and interpretation

A successful `ok:true` report means the observation was collected and remained
stable. Its shape counts may still describe invalid or repeated entries. It is
not preflight acceptance or permission to activate. Return the full sanitized
JSON, including any failure report, rather than rerunning an old launcher.

Existing shared locks are opened without creation. Host/container identities,
prepared profile, original program and old profile are authenticated; full
container/image metadata and private frontier inputs are checked for stability.
No environment file is edited, no container is created or restarted, no backup
is captured/exported, and no Rails, Redis, HTTP, SQLite, provider or activation
operation is invoked. Completed archive and prior-backup work remains retained.

The next correction will be selected from actual evidence and separately
reviewed. Any parser change must preserve full-profile comparison, duplicate
occurrence information where applicable, and unambiguous managed Meta values.
The original frozen package and stopped records remain immutable.

## Build and verification

The reviewed generated-file pin and 27 passed focused tests (owner 13, host 14,
both exit 0) are recorded in `ENVIRONMENT-DIAGNOSTIC-STATUS.json`, the test report
and the build manifest. The builder binds exactly four owner constants and authenticates both
new sources plus the prior downloaded dependency. It derives the report
contract through AST literals without importing the host module, verifies
byte/AST reversal outside bindings and roundtrips the embedded host bytes.
Independent review accepted the final frozen sources and generated delivery;
a fresh-directory rebuild reproduced both files byte for byte. These are offline
checks. The actual environment-shape report from the owner remains pending.

Source #267 remains `e478f1454ec6c8b28a5c9eb51e39ac53baf847dc`.
Newer Mezan attestation and separately accepted successor #274 are coordinated
without being substituted into this retained #267 attempt.
