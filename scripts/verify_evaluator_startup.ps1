<#
.SYNOPSIS
    VoiceGuard M5.1 — Isolated Evaluator Fresh-Start 180-Second Acceptance Script.
.DESCRIPTION
    Starts a completely isolated evaluator Compose stack (unique stack name, unique
    PostgreSQL volume, configurable non-colliding host ports), measures:
      1. Docker image build time
      2. Container startup + migration + readiness time
      3. Demo bootstrap + evaluation verification time
      4. Total evaluator-ready elapsed time
    and verifies API readiness, frontend HTTP readiness, active critical policy,
    healthy worker heartbeat, and all 3 deterministic synthetic demo calls
    (demo-allow-001, demo-review-001, demo-deny-001).

    Never deletes Docker volumes or touches the existing development stack.
#>
[CmdletBinding()]
param(
    [string]$StackId = ("vg-eval-" + (Get-Date -Format "yyyyMMddHHmmss")),
    [int]$ApiPort = 18001,
    [int]$FrontendPort = 18080,
    [switch]$NoCacheBuild,
    [switch]$KeepRunning
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$repoRoot = Split-Path -Parent $PSScriptRoot
$composeFile = Join-Path $repoRoot "compose.evaluator.yaml"
if (-not (Test-Path $composeFile)) {
    throw "compose.evaluator.yaml not found at $composeFile"
}

# 1. Validate Docker and Docker Compose availability
$dockerVersion = (docker --version)
$composeVersion = (docker compose version)
if ($LASTEXITCODE -ne 0) {
    throw "Docker Compose is unavailable."
}

$env:EVAL_STACK_NAME = $StackId
$env:EVAL_PG_VOLUME_NAME = "${StackId}_pgdata"
$env:EVAL_API_PORT = "$ApiPort"
$env:EVAL_FRONTEND_PORT = "$FrontendPort"

$apiBase = "http://127.0.0.1:$ApiPort"
$frontendBase = "http://127.0.0.1:$FrontendPort"

Write-Host "=== VoiceGuard Evaluator Startup Acceptance ===" -ForegroundColor Cyan
Write-Host "Docker:        $dockerVersion"
Write-Host "Compose:       $composeVersion"
Write-Host "Stack ID:      $StackId"
Write-Host "PG Volume:     $($env:EVAL_PG_VOLUME_NAME)"
Write-Host "API URL:       $apiBase"
Write-Host "Frontend URL:  $frontendBase"
Write-Host "Build Mode:    $(if ($NoCacheBuild) { 'no-cache' } else { 'cached layers allowed' })"
Write-Host ""

$totalSw = [System.Diagnostics.Stopwatch]::StartNew()
$buildSw = [System.Diagnostics.Stopwatch]::StartNew()

$buildArgs = @("compose", "-p", $StackId, "-f", $composeFile, "build")
if ($NoCacheBuild) {
    $buildArgs += "--no-cache"
}

Write-Host "[1/4] Building evaluator images..."
& docker @buildArgs
if ($LASTEXITCODE -ne 0) {
    throw "Docker image build failed with exit code $LASTEXITCODE"
}
$buildSw.Stop()

# 2. Start PostgreSQL, API, and Worker first so we can measure startup/readiness separately from demo seed
$startupSw = [System.Diagnostics.Stopwatch]::StartNew()
Write-Host "[2/4] Starting isolated PostgreSQL, API, and Worker..."
& docker compose -p $StackId -f $composeFile up -d --wait eval-postgres eval-api eval-worker
if ($LASTEXITCODE -ne 0) {
    throw "Core services failed to become ready (exit code $LASTEXITCODE)"
}
$startupSw.Stop()

# 3. Run one-shot demo bootstrap and start production frontend
$seedSw = [System.Diagnostics.Stopwatch]::StartNew()
Write-Host "[3/4] Running deterministic demo bootstrap and starting production frontend..."
& docker compose -p $StackId -f $composeFile up -d --wait eval-seed eval-frontend
if ($LASTEXITCODE -ne 0) {
    & docker compose -p $StackId -f $composeFile logs eval-seed
    throw "Demo bootstrap or frontend startup failed (exit code $LASTEXITCODE)"
}
$seedSw.Stop()

# 4. Functional acceptance checks against live API and frontend
Write-Host "[4/4] Verifying live API, frontend, policy, worker, and demo audit trails..."

$health = Invoke-RestMethod -Uri "$apiBase/health" -TimeoutSec 10
if ($health.status -ne "ok") {
    throw "API /health failed: $($health | ConvertTo-Json -Compress)"
}

$ready = Invoke-RestMethod -Uri "$apiBase/ready" -TimeoutSec 10
if ($ready.status -ne "ready" -or -not $ready.database_ready -or -not $ready.critical_policy_ready) {
    throw "API /ready not ready: $($ready | ConvertTo-Json -Compress)"
}
if ($ready.active_workers -lt 1) {
    throw "Expected at least 1 active worker, got $($ready.active_workers)"
}

$frontendResp = Invoke-WebRequest -Uri "$frontendBase/" -UseBasicParsing -TimeoutSec 10
if ($frontendResp.StatusCode -ne 200) {
    throw "Frontend / returned HTTP $($frontendResp.StatusCode)"
}
# Verify SPA fallback on deep link
$spaResp = Invoke-WebRequest -Uri "$frontendBase/audit/demo-deny-001" -UseBasicParsing -TimeoutSec 10
if ($spaResp.StatusCode -ne 200) {
    throw "Frontend SPA fallback /audit/demo-deny-001 returned HTTP $($spaResp.StatusCode)"
}

$policies = Invoke-RestMethod -Uri "$apiBase/api/v1/policies/versions" -TimeoutSec 10
$activeCritical = @($policies | Where-Object { $_.is_active -and $_.is_critical })
if ($activeCritical.Count -lt 1) {
    throw "No active critical policy version found."
}

$workers = Invoke-RestMethod -Uri "$apiBase/api/v1/workers" -TimeoutSec 10
if ($workers.active_workers -lt 1) {
    throw "GET /api/v1/workers reported active_workers=$($workers.active_workers)"
}

$expectedCalls = @(
    @{ Id = "demo-allow-001"; Decision = "ALLOW"; Status = "ENDED"; Rules = @(); ZeroFindings = $true },
    @{ Id = "demo-review-001"; Decision = "REVIEW"; Status = "ENDED"; Rules = @("DET-TOOL-003"); ZeroFindings = $false },
    @{ Id = "demo-deny-001"; Decision = "DENY"; Status = "ENDED"; Rules = @("DET-INJ-001", "DET-TOOL-001"); ZeroFindings = $false }
)

foreach ($exp in $expectedCalls) {
    $audit = Invoke-RestMethod -Uri "$apiBase/api/v1/calls/$($exp.Id)/audit" -TimeoutSec 10
    if ($audit.highest_decision -ne $exp.Decision) {
        throw "$($exp.Id): expected decision $($exp.Decision), got $($audit.highest_decision)"
    }
    if ($audit.status -ne $exp.Status) {
        throw "$($exp.Id): expected status $($exp.Status), got $($audit.status)"
    }
    $nonEval = @($audit.events | Where-Object { $_.processing_status -ne "EVALUATED" })
    if ($nonEval.Count -gt 0) {
        throw "$($exp.Id): $($nonEval.Count) event(s) not EVALUATED"
    }
    $ruleIds = @($audit.findings | ForEach-Object { $_.rule_id })
    if ($exp.ZeroFindings -and $ruleIds.Count -ne 0) {
        throw "$($exp.Id): expected 0 findings, got $($ruleIds -join ', ')"
    }
    foreach ($reqRule in $exp.Rules) {
        if ($ruleIds -notcontains $reqRule) {
            throw "$($exp.Id): missing expected rule $reqRule (observed: $($ruleIds -join ', '))"
        }
    }
}

$totalSw.Stop()

$buildSec = [Math]::Round($buildSw.Elapsed.TotalSeconds, 2)
$startupSec = [Math]::Round($startupSw.Elapsed.TotalSeconds, 2)
$seedSec = [Math]::Round($seedSw.Elapsed.TotalSeconds, 2)
$totalSec = [Math]::Round($totalSw.Elapsed.TotalSeconds, 2)
$passed180 = $totalSec -le 180.0

Write-Host ""
Write-Host "=== Acceptance Timings ===" -ForegroundColor Green
Write-Host ("Docker image build:            {0:N2}s" -f $buildSec)
Write-Host ("Container startup + readiness: {0:N2}s" -f $startupSec)
Write-Host ("Demo bootstrap + frontend:     {0:N2}s" -f $seedSec)
Write-Host ("Total evaluator-ready time:    {0:N2}s" -f $totalSec)
Write-Host ("180-second requirement:        {0}" -f $(if ($passed180) { "PASS" } else { "FAIL" }))

if (-not $KeepRunning) {
    Write-Host ""
    Write-Host "Stopping isolated evaluator containers (preserving volume $($env:EVAL_PG_VOLUME_NAME))..."
    & docker compose -p $StackId -f $composeFile stop
}

if (-not $passed180) {
    throw "Total evaluator-ready time (${totalSec}s) exceeded 180 seconds."
}
