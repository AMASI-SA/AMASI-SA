# Read-only local observation. This script never contacts OVH or controls a process.
# Run in a SECOND PowerShell window while the original owner remains untouched.
#Requires -Version 5.1
$ErrorActionPreference = 'Stop'

$csaProbeAttempt = Join-Path $env:LOCALAPPDATA 'AMASI\OVH-Setup\chatwoot-migration\rubyopt-267-e478f145-activate-v1'
$csaProbeBackups = Join-Path $env:USERPROFILE 'AMASI-OVH-Recovery\chatwoot-active'
$csaProbeSource = 'e478f1454ec6c8b28a5c9eb51e39ac53baf847dc'

function Read-CsaProbeJson {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $null }
    $info = Get-Item -LiteralPath $Path -Force
    if (($info.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
        throw 'PROBE_LINK_REJECTED'
    }
    $share = [IO.FileShare]::ReadWrite -bor [IO.FileShare]::Delete
    $stream = [IO.File]::Open($Path, [IO.FileMode]::Open, [IO.FileAccess]::Read, $share)
    try {
        if ($stream.Length -lt 1 -or $stream.Length -gt 2097152) {
            throw 'PROBE_RECORD_SIZE_REJECTED'
        }
        $buffer = New-Object byte[] ([int]$stream.Length)
        $offset = 0
        while ($offset -lt $buffer.Length) {
            $count = $stream.Read($buffer, $offset, $buffer.Length - $offset)
            if ($count -le 0) { throw 'PROBE_RECORD_CHANGED' }
            $offset += $count
        }
        if ($stream.ReadByte() -ne -1) { throw 'PROBE_RECORD_CHANGED' }
    } finally {
        $stream.Dispose()
    }
    return ([Text.Encoding]::UTF8.GetString($buffer) | ConvertFrom-Json)
}

function Get-CsaProbeBool {
    param($Value)
    if ($Value -is [bool]) { return $Value }
    return $null
}

function Get-CsaProbeSample {
    $state = Read-CsaProbeJson (Join-Path $csaProbeAttempt 'state.json')
    if ($null -eq $state -or $state.schema -ne 'amasi267_rubyopt_activation_owner_v1' -or
        $state.source_sha -ne $csaProbeSource -or $state.phase -notmatch '^[a-z_]{1,80}$') {
        throw 'PROBE_OWNER_STATE_IDENTITY_REJECTED'
    }
    $capture = $state.'capture-prior-backup'
    $snapshot = $capture.controller_result.snapshot_id
    $expected = $capture.controller_result.cipher_bytes
    $captureMatched = ($snapshot -is [string] -and
        $snapshot -cmatch '^cw-v2open-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}$')
    if (-not $captureMatched -or (-not ($expected -is [int] -or $expected -is [long])) -or
        $expected -le 0 -or $expected -gt 3221225472) { $expected = $null }

    $fileRows = @()
    $fileObservationRaces = 0
    if (Test-Path -LiteralPath $csaProbeBackups -PathType Container) {
        $directory = Get-Item -LiteralPath $csaProbeBackups -Force
        if (($directory.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw 'PROBE_BACKUP_DIRECTORY_LINK_REJECTED'
        }
        $candidates = @(Get-ChildItem -LiteralPath $csaProbeBackups -File -Force |
            Where-Object { $_.Name -cmatch '^cw-(?:v2open|v2267)-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}(?:\.partial-[0-9a-f]{32}|\.tar\.age)$' })
        if ($candidates.Count -gt 128) { throw 'PROBE_FILE_COUNT_REJECTED' }
        $priorArchive = $snapshot + '.tar.age'
        $priorPartialPrefix = $snapshot + '.partial-'
        $selected = @($candidates | Where-Object {
            $_.Name.Contains('.partial-') -or ($captureMatched -and $_.Name -ceq $priorArchive)
        } | Sort-Object Name)
        if ($selected.Count -gt 16) { throw 'PROBE_PARTIAL_COUNT_REJECTED' }
        foreach ($file in $selected) {
            try {
                $file.Refresh()
                if (-not $file.Exists -or
                    ($file.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { continue }
                $isPrior = $captureMatched -and ($file.Name -ceq $priorArchive -or
                    $file.Name.StartsWith($priorPartialPrefix, [StringComparison]::Ordinal))
                $kind = 'partial'
                if ($file.Name.EndsWith('.tar.age', [StringComparison]::Ordinal)) { $kind = 'archive' }
                $fileRows += [ordered]@{
                    kind = $kind
                    matches_prior_capture = [bool]$isPrior
                    bytes = [long]$file.Length
                    mebibytes = [Math]::Round($file.Length / 1MB, 2)
                    last_write_utc = $file.LastWriteTimeUtc.ToString('o')
                }
            } catch {
                # A partial can disappear or become an archive during this observation.
                $fileObservationRaces += 1
            }
        }
    }

    $ownerCount = $null
    $unavailableCommandLines = $null
    $processObservation = 'unavailable'
    try {
        $pythonRows = @(Get-CimInstance -ClassName Win32_Process -Filter "Name LIKE 'python%.exe'" -OperationTimeoutSec 8)
        $unavailableCommandLines = @($pythonRows | Where-Object { [string]::IsNullOrWhiteSpace($_.CommandLine) }).Count
        $owners = @($pythonRows | Where-Object {
            $_.CommandLine -match '(?:^|[\\/\s"''])Continue-AMASI-267-Rubyopt-WinStat\.py(?:[\s"'']|$)'
        })
        $ownerCount = $owners.Count
        $processObservation = 'collected'
    } catch {
        $ownerCount = $null
    }

    $result = Read-CsaProbeJson (Join-Path $csaProbeAttempt 'result.json')
    $final = $null
    if ($null -ne $result) {
        if ($result.schema -ne 'amasi267_rubyopt_activation_owner_v1' -or
            $result.source_sha -ne $csaProbeSource -or
            $result.reason_code -notmatch '^[A-Z][A-Z0-9_]{1,120}$') {
            throw 'PROBE_RESULT_IDENTITY_REJECTED'
        }
        $final = [ordered]@{
            ok = Get-CsaProbeBool $result.ok
            reason_code = $result.reason_code
            activation_requested = Get-CsaProbeBool $result.activation_requested
            activation_performed = Get-CsaProbeBool $result.activation_performed
            activation_outcome_unknown = Get-CsaProbeBool $result.activation_outcome_unknown
        }
    }
    return [ordered]@{
        schema = 'amasi267_local_progress_observation_v1'
        read_only = $true
        observed_at_utc = [DateTime]::UtcNow.ToString('o')
        phase = $state.phase
        activation_requested = Get-CsaProbeBool $state.activation_requested
        activation_performed = Get-CsaProbeBool $state.activation_performed
        activation_outcome_unknown = Get-CsaProbeBool $state.activation_outcome_unknown
        capture_ok = Get-CsaProbeBool $capture.ok
        prior_expected_bytes = $expected
        prior_export_recorded = ($null -ne $state.prior_offhost_export)
        process_observation = $processObservation
        owner_process_count = $ownerCount
        python_commandlines_unavailable = $unavailableCommandLines
        local_files = $fileRows
        file_observation_races = $fileObservationRaces
        final_result = $final
    }
}

try {
    Write-Output 'AMASI267_PROGRESS_FIRST_SAMPLE'
    Get-CsaProbeSample | ConvertTo-Json -Depth 6
    Write-Output 'AMASI267_PROGRESS_WAITING_30_SECONDS_READ_ONLY'
    Start-Sleep -Seconds 30
    Write-Output 'AMASI267_PROGRESS_SECOND_SAMPLE'
    Get-CsaProbeSample | ConvertTo-Json -Depth 6
    Write-Output 'AMASI267_PROGRESS_OBSERVATION_COMPLETE'
} catch {
    Write-Output 'AMASI267_PROGRESS_OBSERVATION_FAILED'
    throw 'READ_ONLY_PROGRESS_PROBE_FAILED_SEND_OUTPUT'
}
