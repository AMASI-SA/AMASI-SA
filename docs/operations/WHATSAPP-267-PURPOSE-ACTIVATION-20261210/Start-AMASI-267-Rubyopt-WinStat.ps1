& {
    $ErrorActionPreference = 'Stop'

    $csaWindowsContinuation = Join-Path $env:USERPROFILE 'Downloads\Continue-AMASI-267-Rubyopt-WinStat.py'

    if (-not (Test-Path -LiteralPath $csaWindowsContinuation -PathType Leaf)) {
        throw 'DOWNLOAD_WINDOWS_CONTINUATION_FIRST'
    }

    if ((Get-FileHash -LiteralPath $csaWindowsContinuation -Algorithm SHA256).Hash -ne '1a1f932b56ddcbaed8e448dc650f6c56ed9b8228cbe6c1dc9e30223e6d154c8b') {
        throw 'WINDOWS_CONTINUATION_FILE_HASH_MISMATCH'
    }

    python -X utf8 -B $csaWindowsContinuation --continue-reviewed-rubyopt-release

    if ($LASTEXITCODE -ne 0) {
        throw 'WINDOWS_CONTINUATION_STOPPED_SEND_OUTPUT_NO_RETRY'
    }
}
