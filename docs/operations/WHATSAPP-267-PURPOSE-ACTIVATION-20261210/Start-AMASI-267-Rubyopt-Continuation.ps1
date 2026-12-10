& {
    $ErrorActionPreference = 'Stop'

    $csaRubyoptContinuation = Join-Path $env:USERPROFILE 'Downloads\Continue-AMASI-267-Rubyopt.py'

    if (-not (Test-Path -LiteralPath $csaRubyoptContinuation -PathType Leaf)) {
        throw 'DOWNLOAD_REVIEWED_RUBYOPT_CONTINUATION_FIRST'
    }

    if ((Get-FileHash -LiteralPath $csaRubyoptContinuation -Algorithm SHA256).Hash -ne 'f1bfa89676215686d41446ff8392374d838713c041f498dbca520bd10397f37e') {
        throw 'RUBYOPT_CONTINUATION_FILE_HASH_MISMATCH'
    }

    python -X utf8 -B $csaRubyoptContinuation --continue-reviewed-rubyopt-release

    if ($LASTEXITCODE -ne 0) {
        throw 'RUBYOPT_CONTINUATION_STOPPED_SEND_OUTPUT_NO_RETRY'
    }
}
