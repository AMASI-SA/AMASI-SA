& {
    $ErrorActionPreference = 'Stop'

    $csaRecoveryStateFile = Join-Path $env:LOCALAPPDATA 'AMASI\OVH-Setup\chatwoot-migration\activation-267-e478f145-retention-recovery-v1.json'

    if (-not (Test-Path -LiteralPath $csaRecoveryStateFile -PathType Leaf)) {
        throw 'RECOVERY_STATE_FILE_MISSING'
    }

    $csaRecoveryHash = (Get-FileHash -LiteralPath $csaRecoveryStateFile -Algorithm SHA256).Hash
    try {
        $csaRecoveryState = Get-Content -LiteralPath $csaRecoveryStateFile -Raw | ConvertFrom-Json
    } catch {
        throw 'RECOVERY_STATE_READ_REJECTED'
    }
    if ((Get-FileHash -LiteralPath $csaRecoveryStateFile -Algorithm SHA256).Hash -ne $csaRecoveryHash) {
        throw 'RECOVERY_STATE_CHANGED_DURING_READ'
    }

    $csaPreflight = $csaRecoveryState.preflight
    if (
        $csaRecoveryState.schema -ne 'amasi267_retention_recovery_owner_v1' -or
        $csaRecoveryState.source_sha -ne 'e478f1454ec6c8b28a5c9eb51e39ac53baf847dc' -or
        $csaRecoveryState.phase -ne 'preflight_requested' -or
        $null -eq $csaPreflight -or
        $csaPreflight.schema -ne 'amasi-267-owner-stage-v1' -or
        $csaPreflight.stage -ne 'preflight' -or
        $csaPreflight.reason_code -cnotmatch '^[A-Z][A-Z0-9_]{1,120}$' -or
        $csaPreflight.failure_reason_code -cnotmatch '^[A-Z][A-Z0-9_]{1,120}$'
    ) {
        throw 'RECOVERY_PREFLIGHT_STATE_REVIEW_REQUIRED'
    }

    [ordered]@{
        phase                   = $csaRecoveryState.phase
        stage                   = $csaPreflight.stage
        ok                      = $csaPreflight.ok
        reason_code             = $csaPreflight.reason_code
        failure_reason_code     = $csaPreflight.failure_reason_code
        safe_to_resume_old_task = $csaPreflight.safe_to_resume_old_task
        activation_requested    = $csaRecoveryState.activation_requested
        activation_performed    = $csaPreflight.activation_performed
        partial_state_retained  = $csaPreflight.partial_state_retained
        retention_completed     = $csaRecoveryState.retention_receipt.retention_completed
        record_sha256           = $csaRecoveryHash.ToLowerInvariant()
    } | ConvertTo-Json
}
