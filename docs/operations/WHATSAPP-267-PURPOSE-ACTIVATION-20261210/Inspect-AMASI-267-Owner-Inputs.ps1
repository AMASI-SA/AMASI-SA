& {
    $ErrorActionPreference = 'Stop'

    $csaOwnerInputProbe = Join-Path $env:USERPROFILE 'Downloads\Diagnose-AMASI-267-Owner-Inputs.py'

    if (-not (Test-Path -LiteralPath $csaOwnerInputProbe -PathType Leaf)) {
        throw 'DOWNLOAD_OWNER_INPUT_DIAGNOSTIC_FIRST'
    }

    if ((Get-FileHash -LiteralPath $csaOwnerInputProbe -Algorithm SHA256).Hash -ne 'edf49763a7958961cb6e3bf80142e214523722393cd23e3fd5b8d3ebd53e4729') {
        throw 'OWNER_INPUT_DIAGNOSTIC_HASH_MISMATCH'
    }

    python -X utf8 -B $csaOwnerInputProbe --inspect-owner-inputs

    if ($LASTEXITCODE -ne 0) {
        throw 'LOCAL_DIAGNOSTIC_STOPPED_SEND_OUTPUT'
    }
}
