<#
.SYNOPSIS
    Read-only Docker & PostgreSQL 17 telemetry collector for VoiceGuard M3.3 benchmarks.

.DESCRIPTION
    - Resolves the PostgreSQL container dynamically via `docker compose ps -q postgres`
      and validates its hexadecimal container ID before use.
    - Discovers all Compose containers (postgres, api, and every scaled worker replica) dynamically.
    - Uses a SINGLE persistent `docker exec -i <pg_id> psql` session tagged with
      `application_name = 'voiceguard_telemetry'` and `default_transaction_read_only = on`.
    - Anchors each tick deadline to previous tick start + IntervalSeconds (no cumulative drift).
    - Catches PostgreSQL and Docker sampling errors independently, recording explicit
      timestamped error entries without fabricating values, and writes `telemetry_summary.json`.
    - Supports `-SelfTest` to verify container-ID validation, RFC-4180 CSV escaping, and
      deadline-anchored sleep calculations offline without touching Docker or PostgreSQL.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $false)]
    [string]$OutputDir = "",

    [Parameter(Mandatory = $false)]
    [int]$IntervalSeconds = 2,

    [Parameter(Mandatory = $false)]
    [string]$StopFile = "",

    [Parameter(Mandatory = $false)]
    [string]$DatabaseName = "voiceguard",

    [Parameter(Mandatory = $false)]
    [string]$PostgresUser = "voiceguard",

    [Parameter(Mandatory = $false)]
    [switch]$SelfTest
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

function Assert-ValidContainerId {
    param([string]$ContainerId)
    if ([string]::IsNullOrWhiteSpace($ContainerId)) {
        throw "Invalid Docker container ID: empty value."
    }
    $trimmed = $ContainerId.Trim()
    if ($trimmed -notmatch '^[0-9a-fA-F]{12,64}$') {
        throw "Invalid Docker container ID format: '$trimmed' (expected 12-64 hex characters)."
    }
    return $trimmed
}

function Format-CsvField {
    param([object]$Value)
    if ($null -eq $Value) {
        return ""
    }
    $text = [string]$Value
    if ($text.Contains('"') -or $text.Contains(',') -or $text.Contains("`n") -or $text.Contains("`r")) {
        $escaped = $text.Replace('"', '""')
        return '"' + $escaped + '"'
    }
    return $text
}

function Get-NextTickSleepMs {
    param(
        [double]$TickStartMs,
        [double]$NowMs,
        [double]$ExpectedIntervalMs
    )
    $deadlineMs = $TickStartMs + $ExpectedIntervalMs
    $remaining = $deadlineMs - $NowMs
    if ($remaining -le 0.0) {
        return 0.0
    }
    return [Math]::Round($remaining, 3)
}

if ($SelfTest) {
    # 1. Container ID validation tests
    $validId = Assert-ValidContainerId "a1b2c3d4e5f6"
    if ($validId -ne "a1b2c3d4e5f6") { throw "Valid 12-char ID failed" }
    foreach ($bad in @("", "   ", "abc; DROP TABLE;", "zzzzzzzzzzzz", "12345")) {
        $threw = $false
        try { [void](Assert-ValidContainerId $bad) } catch { $threw = $true }
        if (-not $threw) { throw "Malformed container ID was not rejected: '$bad'" }
    }

    # 2. RFC-4180 CSV quoting tests (commas, quotes, newlines)
    if ((Format-CsvField "plain") -ne "plain") { throw "Plain CSV field altered" }
    if ((Format-CsvField "a,b") -ne '"a,b"') { throw "Comma CSV field not quoted" }
    if ((Format-CsvField 'say "hi"') -ne '"say ""hi"""') { throw "Quote CSV field not escaped" }
    if ((Format-CsvField "x,`ny") -ne "`"x,`ny`"") { throw "Newline CSV field not quoted" }

    # 3. Deadline-anchored sleep calculation tests (normal, slow, over-deadline)
    if ((Get-NextTickSleepMs -TickStartMs 1000 -NowMs 1200 -ExpectedIntervalMs 2000) -ne 1800) {
        throw "Normal tick remaining sleep mismatch"
    }
    if ((Get-NextTickSleepMs -TickStartMs 1000 -NowMs 2600 -ExpectedIntervalMs 2000) -ne 400) {
        throw "Slow tick remaining sleep mismatch"
    }
    if ((Get-NextTickSleepMs -TickStartMs 1000 -NowMs 3500 -ExpectedIntervalMs 2000) -ne 0) {
        throw "Over-deadline tick should sleep 0ms"
    }

    Write-Output "Telemetry self-test passed (container ID validation, CSV quoting, deadline sleep)."
    exit 0
}

if ([string]::IsNullOrWhiteSpace($OutputDir) -or [string]::IsNullOrWhiteSpace($StopFile)) {
    throw "Both -OutputDir and -StopFile are required unless -SelfTest is specified."
}

New-Item -ItemType Directory -Path $OutputDir -Force | Out-Null

$pgConfigPath = Join-Path $OutputDir "pg_config.json"
$pgJsonlPath = Join-Path $OutputDir "pg_telemetry.jsonl"
$dockerCsvPath = Join-Path $OutputDir "docker_stats.csv"
$summaryPath = Join-Path $OutputDir "telemetry_summary.json"
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)

function Write-Utf8LfLine {
    param([string]$Path, [string]$Line)
    [System.IO.File]::AppendAllText($Path, "$Line`n", $utf8NoBom)
}

function Write-CsvRow {
    param([string]$Path, [object[]]$Fields)
    $formatted = @($Fields | ForEach-Object { Format-CsvField $_ })
    Write-Utf8LfLine -Path $Path -Line ($formatted -join ",")
}

if (-not (Test-Path $dockerCsvPath)) {
    Write-CsvRow -Path $dockerCsvPath -Fields @(
        "timestamp_utc", "actual_interval_ms", "delayed_sample", "docker_stats_ms",
        "container", "cpu_pct", "mem_usage", "mem_limit", "mem_pct",
        "net_io", "block_io", "pids", "sample_error"
    )
}

$script:psqlProc = $null
$script:pgContainerId = $null
$script:pgConfigCaptured = $false
$script:totalTicks = 0
$script:pgOkCount = 0
$script:dockerOkCount = 0
$script:pgErrorCount = 0
$script:dockerErrorCount = 0
$script:delayedSampleCount = 0
$script:lastPgError = $null
$script:lastDockerError = $null

function Close-PersistentPsql {
    if ($null -eq $script:psqlProc) { return }
    try {
        if (-not $script:psqlProc.HasExited) {
            $script:psqlProc.StandardInput.WriteLine("\q")
            $script:psqlProc.StandardInput.Flush()
            [void]$script:psqlProc.WaitForExit(3000)
        }
    } catch {
        # Best-effort graceful close.
    }
    try {
        if (-not $script:psqlProc.HasExited) {
            $script:psqlProc.Kill()
        }
    } catch {
        # Ignore already exited process.
    }
    $script:psqlProc.Dispose()
    $script:psqlProc = $null
}

function Invoke-PersistentPsqlJson {
    param([string]$SqlSingleLine)
    if ($null -eq $script:psqlProc -or $script:psqlProc.HasExited) {
        throw "Persistent psql process is not running."
    }
    $sentinel = "__VG_END_ROW__"
    $script:psqlProc.StandardInput.WriteLine($SqlSingleLine)
    $script:psqlProc.StandardInput.WriteLine("SELECT '$sentinel';")
    $script:psqlProc.StandardInput.Flush()

    $payloadLines = New-Object System.Collections.Generic.List[string]
    while ($true) {
        $line = $script:psqlProc.StandardOutput.ReadLine()
        if ($null -eq $line) {
            $errText = $script:psqlProc.StandardError.ReadToEnd().Trim()
            throw "Persistent psql session terminated unexpectedly: $errText"
        }
        if ($line -eq $sentinel) {
            break
        }
        if (-not [string]::IsNullOrWhiteSpace($line)) {
            $payloadLines.Add($line)
        }
    }
    return ($payloadLines -join "")
}

function Ensure-PersistentPsqlConnected {
    if ($null -ne $script:psqlProc -and -not $script:psqlProc.HasExited) {
        return
    }
    Close-PersistentPsql

    $rawIds = @(
        & docker compose ps -q postgres |
        Where-Object { -not [string]::IsNullOrWhiteSpace($_) }
    )
    if ($LASTEXITCODE -ne 0) {
        throw "docker compose ps -q postgres exited with code $LASTEXITCODE."
    }
    if ($rawIds.Count -eq 0) {
        throw "No running Compose postgres container discovered via 'docker compose ps -q postgres'."
    }
    $script:pgContainerId = Assert-ValidContainerId $rawIds[0]

    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = "docker"
    $psi.Arguments = "exec -i $($script:pgContainerId) psql -U `"$PostgresUser`" -d `"$DatabaseName`" -v ON_ERROR_STOP=1 -q -t -A"
    $psi.UseShellExecute = $false
    $psi.RedirectStandardInput = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.CreateNoWindow = $true

    $proc = New-Object System.Diagnostics.Process
    $proc.StartInfo = $psi
    [void]$proc.Start()
    $script:psqlProc = $proc

    $script:psqlProc.StandardInput.WriteLine("SET application_name = 'voiceguard_telemetry';")
    $script:psqlProc.StandardInput.WriteLine("SET default_transaction_read_only = on;")
    $script:psqlProc.StandardInput.Flush()

    if (-not $script:pgConfigCaptured) {
        $pgConfigSql = @"
SELECT json_build_object(
    'captured_at_utc', to_char(clock_timestamp() AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"'),
    'postgres_container_id', '$($script:pgContainerId)',
    'version', version(),
    'max_connections', current_setting('max_connections')::int,
    'superuser_reserved_connections', current_setting('superuser_reserved_connections')::int,
    'reserved_connections', COALESCE(NULLIF(current_setting('reserved_connections', true), ''), '0')::int,
    'shared_buffers', current_setting('shared_buffers'),
    'work_mem', current_setting('work_mem'),
    'max_wal_size', current_setting('max_wal_size'),
    'synchronous_commit', current_setting('synchronous_commit')
)::text;
"@ -replace "`r?`n", " "
        $pgConfigJson = Invoke-PersistentPsqlJson -SqlSingleLine $pgConfigSql
        [System.IO.File]::WriteAllText($pgConfigPath, "$pgConfigJson`n", $utf8NoBom)
        $script:pgConfigCaptured = $true
    }
}

$pgTickSql = @"
WITH act AS (
    SELECT
        COUNT(*) AS total_connections,
        COUNT(*) FILTER (WHERE application_name = 'voiceguard_telemetry') AS telemetry_connections,
        COUNT(*) FILTER (WHERE application_name <> 'voiceguard_telemetry') AS app_connections,
        COUNT(*) FILTER (WHERE application_name <> 'voiceguard_telemetry' AND state = 'active') AS active_app_connections,
        COUNT(*) FILTER (WHERE application_name <> 'voiceguard_telemetry' AND state = 'idle') AS idle_app_connections,
        COUNT(*) FILTER (WHERE application_name <> 'voiceguard_telemetry' AND state = 'idle in transaction') AS idle_in_tx_connections,
        COUNT(*) FILTER (WHERE application_name <> 'voiceguard_telemetry' AND wait_event_type = 'Lock') AS lock_wait_sessions,
        COUNT(*) FILTER (WHERE application_name <> 'voiceguard_telemetry' AND wait_event_type = 'LWLock') AS lwlock_wait_sessions,
        COUNT(*) FILTER (WHERE application_name <> 'voiceguard_telemetry' AND wait_event_type = 'IO') AS io_wait_sessions
    FROM pg_stat_activity
    WHERE datname = current_database()
),
lck AS (
    SELECT COUNT(*) AS ungranted_locks FROM pg_locks WHERE NOT granted
),
dbs AS (
    SELECT xact_commit, xact_rollback, blks_hit, blks_read, deadlocks, temp_bytes
    FROM pg_stat_database
    WHERE datname = current_database()
)
SELECT json_build_object(
    'total_connections', act.total_connections,
    'telemetry_connections', act.telemetry_connections,
    'app_connections', act.app_connections,
    'active_app_connections', act.active_app_connections,
    'idle_app_connections', act.idle_app_connections,
    'idle_in_tx_connections', act.idle_in_tx_connections,
    'lock_wait_sessions', act.lock_wait_sessions,
    'lwlock_wait_sessions', act.lwlock_wait_sessions,
    'io_wait_sessions', act.io_wait_sessions,
    'ungranted_locks', lck.ungranted_locks,
    'xact_commit', dbs.xact_commit,
    'xact_rollback', dbs.xact_rollback,
    'blks_hit', dbs.blks_hit,
    'blks_read', dbs.blks_read,
    'deadlocks', dbs.deadlocks,
    'temp_bytes', dbs.temp_bytes
)::text
FROM act, lck, dbs;
"@ -replace "`r?`n", " "

$cumulativeFields = @("xact_commit", "xact_rollback", "blks_hit", "blks_read", "deadlocks", "temp_bytes")
$script:prevPg = $null
$tickWatch = [System.Diagnostics.Stopwatch]::StartNew()
$script:lastTickStartMs = $null
$expectedIntervalMs = $IntervalSeconds * 1000.0

function Invoke-TelemetryTick {
    param(
        [double]$TickStartMs,
        [bool]$IsFinalTick = $false
    )

    $script:totalTicks += 1
    $actualIntervalMs = if ($null -eq $script:lastTickStartMs) {
        $null
    } else {
        [Math]::Round($TickStartMs - $script:lastTickStartMs, 3)
    }
    $delayedSample = if ($null -eq $actualIntervalMs) {
        $false
    } else {
        $actualIntervalMs -gt ($expectedIntervalMs * 1.5)
    }
    if ($delayedSample) {
        $script:delayedSampleCount += 1
    }
    $script:lastTickStartMs = $TickStartMs
    $tsUtc = [DateTime]::UtcNow.ToString("yyyy-MM-ddTHH:mm:ss.fffZ")

    # 1. Persistent PostgreSQL read-only sample (isolated try/catch).
    $pgSw = [System.Diagnostics.Stopwatch]::StartNew()
    try {
        Ensure-PersistentPsqlConnected
        $rawPgJson = Invoke-PersistentPsqlJson -SqlSingleLine $pgTickSql
        $pgSw.Stop()
        $pgObj = $rawPgJson | ConvertFrom-Json

        $pgRecord = [ordered]@{
            timestamp_utc            = $tsUtc
            actual_interval_ms       = $actualIntervalMs
            delayed_sample           = $delayedSample
            is_final_sample          = $IsFinalTick
            pg_ok                    = $true
            sample_error             = $null
            pg_query_ms              = [Math]::Round($pgSw.Elapsed.TotalMilliseconds, 3)
            total_connections        = [int]$pgObj.total_connections
            telemetry_connections    = [int]$pgObj.telemetry_connections
            app_connections          = [int]$pgObj.app_connections
            active_app_connections   = [int]$pgObj.active_app_connections
            idle_app_connections     = [int]$pgObj.idle_app_connections
            idle_in_tx_connections   = [int]$pgObj.idle_in_tx_connections
            lock_wait_sessions       = [int]$pgObj.lock_wait_sessions
            lwlock_wait_sessions     = [int]$pgObj.lwlock_wait_sessions
            io_wait_sessions         = [int]$pgObj.io_wait_sessions
            ungranted_locks          = [int]$pgObj.ungranted_locks
            xact_commit              = [int64]$pgObj.xact_commit
            xact_rollback            = [int64]$pgObj.xact_rollback
            blks_hit                 = [int64]$pgObj.blks_hit
            blks_read                = [int64]$pgObj.blks_read
            deadlocks                = [int64]$pgObj.deadlocks
            temp_bytes               = [int64]$pgObj.temp_bytes
            counter_reset_detected   = $false
            interval_cache_hit_ratio = $null
        }

        foreach ($field in $cumulativeFields) {
            $deltaKey = "delta_$field"
            if ($null -eq $script:prevPg) {
                $pgRecord[$deltaKey] = $null
            } else {
                $curVal = [int64]$pgRecord[$field]
                $prevVal = [int64]$script:prevPg[$field]
                if ($curVal -lt $prevVal) {
                    $pgRecord[$deltaKey] = $null
                    $pgRecord["counter_reset_detected"] = $true
                } else {
                    $pgRecord[$deltaKey] = $curVal - $prevVal
                }
            }
        }

        if ($null -ne $pgRecord["delta_blks_hit"] -and $null -ne $pgRecord["delta_blks_read"]) {
            $totalBlks = [int64]$pgRecord["delta_blks_hit"] + [int64]$pgRecord["delta_blks_read"]
            if ($totalBlks -gt 0) {
                $pgRecord["interval_cache_hit_ratio"] = [Math]::Round(
                    ([double]$pgRecord["delta_blks_hit"] / [double]$totalBlks), 6
                )
            }
        }

        $script:prevPg = $pgRecord
        Write-Utf8LfLine -Path $pgJsonlPath -Line ($pgRecord | ConvertTo-Json -Compress)
        $script:pgOkCount += 1
    } catch {
        $pgSw.Stop()
        $errMsg = $_.Exception.Message
        $script:pgErrorCount += 1
        $script:lastPgError = $errMsg
        Close-PersistentPsql
        $errRecord = [ordered]@{
            timestamp_utc      = $tsUtc
            actual_interval_ms = $actualIntervalMs
            delayed_sample     = $delayedSample
            is_final_sample    = $IsFinalTick
            pg_ok              = $false
            sample_error       = $errMsg
            pg_query_ms        = [Math]::Round($pgSw.Elapsed.TotalMilliseconds, 3)
        }
        Write-Utf8LfLine -Path $pgJsonlPath -Line ($errRecord | ConvertTo-Json -Compress)
    }

    # 2. Dynamic Compose container discovery & Docker stats (isolated try/catch).
    $dockerSw = [System.Diagnostics.Stopwatch]::StartNew()
    try {
        $containerIds = @(
            & docker compose ps -q |
            Where-Object { -not [string]::IsNullOrWhiteSpace($_) } |
            ForEach-Object { Assert-ValidContainerId $_ }
        )
        if ($LASTEXITCODE -ne 0) {
            throw "docker compose ps -q exited with code $LASTEXITCODE."
        }
        if ($containerIds.Count -eq 0) {
            throw "No running Compose containers discovered."
        }
        $statsLines = @(& docker stats --no-stream --format "{{json .}}" @containerIds)
        if ($LASTEXITCODE -ne 0) {
            throw "docker stats exited with code $LASTEXITCODE."
        }
        $dockerSw.Stop()
        $dockerMs = [Math]::Round($dockerSw.Elapsed.TotalMilliseconds, 3)

        foreach ($line in $statsLines) {
            if ([string]::IsNullOrWhiteSpace($line)) { continue }
            $s = $line | ConvertFrom-Json
            $memParts = ($s.MemUsage -split "\s*/\s*")
            $memUsed = if ($memParts.Count -ge 1) { $memParts[0].Trim() } else { "" }
            $memLim = if ($memParts.Count -ge 2) { $memParts[1].Trim() } else { "" }
            Write-CsvRow -Path $dockerCsvPath -Fields @(
                $tsUtc,
                $(if ($null -eq $actualIntervalMs) { "" } else { $actualIntervalMs }),
                $delayedSample.ToString().ToLowerInvariant(),
                $dockerMs,
                $s.Name,
                $s.CPUPerc,
                $memUsed,
                $memLim,
                $s.MemPerc,
                $s.NetIO,
                $s.BlockIO,
                $s.PIDs,
                ""
            )
        }
        $script:dockerOkCount += 1
    } catch {
        $dockerSw.Stop()
        $errMsg = $_.Exception.Message
        $script:dockerErrorCount += 1
        $script:lastDockerError = $errMsg
        Write-CsvRow -Path $dockerCsvPath -Fields @(
            $tsUtc,
            $(if ($null -eq $actualIntervalMs) { "" } else { $actualIntervalMs }),
            $delayedSample.ToString().ToLowerInvariant(),
            [Math]::Round($dockerSw.Elapsed.TotalMilliseconds, 3),
            "", "", "", "", "", "", "", "",
            $errMsg
        )
    }
}

try {
    # Initial t=0 baseline sample anchored to tick start.
    $tickStartMs = $tickWatch.Elapsed.TotalMilliseconds
    Invoke-TelemetryTick -TickStartMs $tickStartMs -IsFinalTick $false

    while (-not (Test-Path $StopFile)) {
        $remainingMs = Get-NextTickSleepMs -TickStartMs $tickStartMs -NowMs $tickWatch.Elapsed.TotalMilliseconds -ExpectedIntervalMs $expectedIntervalMs
        if ($remainingMs -gt 0.0) {
            $deadlineMs = $tickStartMs + $expectedIntervalMs
            while ((-not (Test-Path $StopFile)) -and ($tickWatch.Elapsed.TotalMilliseconds -lt $deadlineMs)) {
                $step = [Math]::Min(150, [int][Math]::Ceiling($deadlineMs - $tickWatch.Elapsed.TotalMilliseconds))
                if ($step -gt 0) {
                    Start-Sleep -Milliseconds $step
                }
            }
        }
        if (Test-Path $StopFile) {
            break
        }
        $tickStartMs = $tickWatch.Elapsed.TotalMilliseconds
        Invoke-TelemetryTick -TickStartMs $tickStartMs -IsFinalTick $false
    }

    # Final post-drain sample before shutdown.
    $finalTickStartMs = $tickWatch.Elapsed.TotalMilliseconds
    Invoke-TelemetryTick -TickStartMs $finalTickStartMs -IsFinalTick $true
} finally {
    Close-PersistentPsql
    $summaryObj = [ordered]@{
        completed_at_utc    = [DateTime]::UtcNow.ToString("yyyy-MM-ddTHH:mm:ss.fffZ")
        interval_seconds    = $IntervalSeconds
        total_ticks         = $script:totalTicks
        pg_ok_samples       = $script:pgOkCount
        docker_ok_samples   = $script:dockerOkCount
        delayed_samples     = $script:delayedSampleCount
        pg_errors           = $script:pgErrorCount
        docker_errors       = $script:dockerErrorCount
        last_pg_error       = $script:lastPgError
        last_docker_error   = $script:lastDockerError
        pg_config_captured  = $script:pgConfigCaptured
    }
    $summaryJson = $summaryObj | ConvertTo-Json -Depth 4
    [System.IO.File]::WriteAllText($summaryPath, "$summaryJson`n", $utf8NoBom)
    Write-Output (
        "Telemetry collector finished: ticks=$($script:totalTicks), " +
        "pg_ok=$($script:pgOkCount), docker_ok=$($script:dockerOkCount), " +
        "delayed=$($script:delayedSampleCount), pg_errors=$($script:pgErrorCount), " +
        "docker_errors=$($script:dockerErrorCount)"
    )
}
