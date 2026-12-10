& {
    $ErrorActionPreference = 'Stop'

    $csaStateFile = Join-Path $env:LOCALAPPDATA 'AMASI\OVH-Setup\chatwoot-migration\activation-267-e478f145-continuation-v1.json'

    if (-not (Test-Path -LiteralPath $csaStateFile -PathType Leaf)) {
        throw 'CONTINUATION_STATE_FILE_MISSING'
    }

    try {
        $csaState = Get-Content -LiteralPath $csaStateFile -Raw | ConvertFrom-Json
    } catch {
        throw 'CONTINUATION_STATE_READ_REJECTED'
    }
    $csaCapture = $csaState.'capture-prior-backup'

    if (
        $csaState.schema -ne 'amasi267_owner_continuation_v1' -or
        $csaState.source_sha -ne 'e478f1454ec6c8b28a5c9eb51e39ac53baf847dc' -or
        $null -eq $csaCapture -or
        $csaCapture.schema -ne 'amasi-267-owner-stage-v1' -or
        $csaCapture.stage -ne 'capture-prior-backup'
    ) {
        throw 'CONTINUATION_CAPTURE_STATE_REVIEW_REQUIRED'
    }

    [ordered]@{
        phase                   = $csaState.phase
        prepare_ok              = $csaState.prepare.ok
        stage                   = $csaCapture.stage
        ok                      = $csaCapture.ok
        activation_requested    = $csaState.activation_requested
        activation_performed    = $csaCapture.activation_performed
        reason_code             = $csaCapture.reason_code
        failure_reason_code     = $csaCapture.failure_reason_code
        safe_to_resume_old_task = $csaCapture.safe_to_resume_old_task
    } | ConvertTo-Json
}
