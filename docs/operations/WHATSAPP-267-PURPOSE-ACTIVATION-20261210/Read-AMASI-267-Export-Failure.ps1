# Read-only local failure receipt. No SSH, exporter invocation, or file writes.
#Requires -Version 5.1
$ErrorActionPreference = 'Stop'
$csaFailureAttempt = Join-Path $env:LOCALAPPDATA 'AMASI\OVH-Setup\chatwoot-migration\rubyopt-267-e478f145-activate-v1'
$csaFailureBackups = Join-Path $env:USERPROFILE 'AMASI-OVH-Recovery\chatwoot-active'
$csaFailureSource = 'e478f1454ec6c8b28a5c9eb51e39ac53baf847dc'
$csaFailureSchema = 'amasi267_rubyopt_activation_owner_v1'

function Read-CsaFailureJson {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $null }
    $info = Get-Item -LiteralPath $Path -Force
    if (($info.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
        throw 'FAILURE_READ_LINK_REJECTED'
    }
    $share = [IO.FileShare]::ReadWrite -bor [IO.FileShare]::Delete
    $stream = [IO.File]::Open($Path, [IO.FileMode]::Open, [IO.FileAccess]::Read, $share)
    try {
        if ($stream.Length -lt 1 -or $stream.Length -gt 2097152) {
            throw 'FAILURE_READ_SIZE_REJECTED'
        }
        $buffer = New-Object byte[] ([int]$stream.Length)
        $offset = 0
        while ($offset -lt $buffer.Length) {
            $count = $stream.Read($buffer, $offset, $buffer.Length - $offset)
            if ($count -le 0) { throw 'FAILURE_READ_CHANGED' }
            $offset += $count
        }
        if ($stream.ReadByte() -ne -1) { throw 'FAILURE_READ_CHANGED' }
    } finally {
        $stream.Dispose()
    }
    return ([Text.Encoding]::UTF8.GetString($buffer) | ConvertFrom-Json)
}

function Get-CsaFailureBool {
    param($Value)
    if ($Value -is [bool]) { return $Value }
    return $null
}

function Get-CsaFailureTime {
    param($Value)
    if ($Value -isnot [string] -or $Value.Length -gt 40 -or
        $Value -cnotmatch '^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,7})?(?:Z|[+-]\d{2}:\d{2})$') { return $null }
    try {
        return ([DateTimeOffset]::Parse($Value, [Globalization.CultureInfo]::InvariantCulture)).UtcDateTime.ToString('o')
    } catch { return $null }
}

function Get-CsaFailureReceipt {
    param($Value, [string]$Snapshot)
    if ($null -eq $Value) { return [ordered]@{ present = $false } }
    if ($Value.schema -ne 1 -or $Value.scope -cne 'chatwoot-active-v2-open-owner-test') {
        return [ordered]@{ present = $true; identity_matches = $false }
    }
    $code = $null
    if ($Value.error -is [string] -and $Value.error -cmatch '^[A-Z][A-Z0-9_]{1,120}$') {
        $code = $Value.error
    }
    $matches = $null
    if ($Snapshot -and $Value.snapshot_id -is [string]) { $matches = ($Value.snapshot_id -ceq $Snapshot) }
    $bytes = $null
    if (($Value.cipher_bytes -is [int] -or $Value.cipher_bytes -is [long]) -and
        $Value.cipher_bytes -gt 0 -and $Value.cipher_bytes -le 3221225472) { $bytes = $Value.cipher_bytes }
    return [ordered]@{
        present = $true
        identity_matches = $true
        success = Get-CsaFailureBool $Value.success
        error = $code
        error_present_but_not_projected = ($null -ne $Value.error -and $null -eq $code)
        attempted_at_utc = Get-CsaFailureTime $Value.attempted_at
        completed_at_utc = Get-CsaFailureTime $Value.completed_at
        snapshot_matches_prior_capture = $matches
        cipher_bytes = $bytes
        ciphertext_export_verified = Get-CsaFailureBool $Value.ciphertext_export_verified
        remote_export_acknowledged = Get-CsaFailureBool $Value.remote_export_acknowledged
    }
}

try {
    foreach ($directoryPath in @($csaFailureAttempt, $csaFailureBackups)) {
        if (Test-Path -LiteralPath $directoryPath) {
            $directory = Get-Item -LiteralPath $directoryPath -Force
            if (-not $directory.PSIsContainer -or
                ($directory.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
                throw 'FAILURE_DIRECTORY_REJECTED'
            }
        }
    }
    $begin = Read-CsaFailureJson (Join-Path $csaFailureAttempt 'begin.json')
    $state = Read-CsaFailureJson (Join-Path $csaFailureAttempt 'state.json')
    $resultPath = Join-Path $csaFailureAttempt 'result.json'
    $result = Read-CsaFailureJson $resultPath
    foreach ($record in @($begin, $state, $result)) {
        if ($null -eq $record -or $record.schema -cne $csaFailureSchema -or $record.source_sha -cne $csaFailureSource) {
            throw 'FAILURE_OWNER_RECORD_IDENTITY_REJECTED'
        }
    }
    if ($result.ok -isnot [bool] -or $result.ok -ne $false -or
        $result.reason_code -cne 'OFFHOST_BACKUP_EXPORT_REVIEW_REQUIRED' -or
        $result.profile_sha256 -cne '1ec5371a31adcc32b882a8fe50a6a44ed9be233ce4ae09c51a464a63d9d7c939' -or
        $state.phase -cne 'prior_offhost_export_requested') {
        throw 'FAILURE_OWNER_FRONTIER_REJECTED'
    }
    foreach ($record in @($state, $result)) {
        foreach ($key in @('activation_requested', 'activation_performed', 'activation_outcome_unknown', 'retry_permitted')) {
            if ($record.$key -isnot [bool] -or $record.$key -ne $false) { throw 'FAILURE_OWNER_FLAGS_REJECTED' }
        }
    }
    $startedAt = $null
    if (($begin.started_at_unix -is [int] -or $begin.started_at_unix -is [long]) -and
        $begin.started_at_unix -gt 0 -and $begin.started_at_unix -lt 253402300799) {
        $startedAt = ([DateTime]::SpecifyKind([DateTime]'1970-01-01', [DateTimeKind]::Utc)).AddSeconds($begin.started_at_unix).ToString('o')
    }
    $capture = $state.'capture-prior-backup'
    $attemptId = $begin.binding.attempt_id
    if ($attemptId -isnot [string] -or $attemptId.Length -lt 1 -or $attemptId.Length -gt 200 -or
        $state.binding.attempt_id -cne $attemptId -or $capture.attempt_id -cne $attemptId -or
        $begin.binding_sha256 -isnot [string] -or $begin.binding_sha256 -cnotmatch '^[0-9a-f]{64}$' -or
        $capture.binding_sha256 -cne $begin.binding_sha256 -or
        $capture.schema -cne 'amasi267_rubyopt_continuation_host_v1' -or
        $capture.operation -cne 'capture-prior-backup' -or $capture.source_sha -cne $csaFailureSource -or
        $capture.profile_sha256 -cne $result.profile_sha256 -or
        $capture.ok -isnot [bool] -or $capture.ok -ne $true -or
        $capture.controller_result.backup_capture_verified -isnot [bool] -or
        $capture.controller_result.backup_capture_verified -ne $true) {
        throw 'FAILURE_CAPTURE_BINDING_REJECTED'
    }
    $snapshot = $capture.controller_result.snapshot_id
    $expected = $capture.controller_result.cipher_bytes
    if ($snapshot -isnot [string] -or $snapshot -cnotmatch '^cw-v2open-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}$') { $snapshot = $null }
    if (-not $snapshot -or (-not ($expected -is [int] -or $expected -is [long])) -or
        $expected -le 0 -or $expected -gt 3221225472) { $expected = $null }
    $archivePresent = $null
    $sidecarPresent = $null
    $archiveBytes = $null
    if ($snapshot) {
        $archivePath = Join-Path $csaFailureBackups ($snapshot + '.tar.age')
        $sidecarPath = Join-Path $csaFailureBackups ($snapshot + '.json')
        $archivePresent = Test-Path -LiteralPath $archivePath -PathType Leaf
        $sidecarPresent = Test-Path -LiteralPath $sidecarPath -PathType Leaf
        if ($archivePresent) {
            $archive = Get-Item -LiteralPath $archivePath -Force
            if (($archive.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw 'FAILURE_ARCHIVE_LINK_REJECTED' }
            $archiveBytes = [long]$archive.Length
        }
    }
    $latestAttempt = Read-CsaFailureJson (Join-Path $csaFailureBackups 'attempt.latest.json')
    $latestSuccess = Read-CsaFailureJson (Join-Path $csaFailureBackups 'success.latest.json')
    [ordered]@{
        schema = 'amasi267_local_export_failure_readout_v1'
        read_only = $true
        observed_at_utc = [DateTime]::UtcNow.ToString('o')
        phase = $state.phase
        owner_reason = $result.reason_code
        activation_requested = $false
        activation_performed = $false
        activation_outcome_unknown = $false
        retry_permitted = $false
        owner_started_at_utc = $startedAt
        owner_result_file_last_write_utc = (Get-Item -LiteralPath $resultPath -Force).LastWriteTimeUtc.ToString('o')
        capture_ok = Get-CsaFailureBool $capture.ok
        backup_capture_verified = Get-CsaFailureBool $capture.controller_result.backup_capture_verified
        original_local_records_untouched = Get-CsaFailureBool $result.original_local_records_untouched
        windows_task_outcome_unknown = Get-CsaFailureBool $result.windows_task_outcome_unknown
        prior_expected_bytes = $expected
        prior_export_recorded = ($null -ne $state.prior_offhost_export)
        prior_archive_present = $archivePresent
        prior_sidecar_present = $sidecarPresent
        prior_archive_bytes = $archiveBytes
        latest_attempt = Get-CsaFailureReceipt $latestAttempt $snapshot
        latest_success = Get-CsaFailureReceipt $latestSuccess $snapshot
        receipt_attribution = 'SHARED_LATEST_RECEIPTS_NOT_OWNER_SPECIFIC'
        ciphertext_hash_checked_by_this_readout = $false
        remote_state_checked = $false
    } | ConvertTo-Json -Depth 5
    Write-Output 'AMASI267_EXPORT_FAILURE_READOUT_COMPLETE'
} catch {
    Write-Output 'AMASI267_EXPORT_FAILURE_READOUT_FAILED'
    throw 'READ_ONLY_EXPORT_FAILURE_READOUT_FAILED_SEND_OUTPUT'
}
