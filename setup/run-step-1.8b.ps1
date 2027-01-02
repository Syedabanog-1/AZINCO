# run-step-1.8b.ps1 - Step 1.8b: Founder-only record (migration 0022), ingestion worker (0023).
#   cd "D:\syeda Gulzar Bano\azinco"
#   powershell -ExecutionPolicy Bypass -File .\setup\run-step-1.8b.ps1
# Output is logged to .data\step-1.8b-log.txt (git-ignored). Secrets are never printed.
# TIP: do not click inside this PowerShell window while it runs (QuickEdit mode pauses it).

$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
New-Item -ItemType Directory -Force ".data" | Out-Null
$log = Join-Path $root ".data\step-1.8b-log.txt"
Start-Transcript -Path $log -Force | Out-Null
function Section($t) { Write-Host ""; Write-Host "==== $t ====" }
$compose = @("compose", "--env-file", ".env", "-f", "infra/docker/compose.yml")
$failed = @()

try {
    Section ".env addition"
    if (-not (Select-String -Path ".env" -Pattern "^AZINCO_FOUNDER_DATA_KEY=.{44}" -Quiet)) {
        $bytes = New-Object byte[] 32
        $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
        $rng.GetBytes($bytes)
        $key = [Convert]::ToBase64String($bytes).Replace("+", "-").Replace("/", "_")
        Add-Content ".env" "`nAZINCO_FOUNDER_DATA_KEY=$key"
        Write-Host "Added AZINCO_FOUNDER_DATA_KEY (value not shown). Keep a copy in a password manager."
    }

    Section "Build images (retry once on network errors)"
    $built = $false
    foreach ($attempt in 1, 2) {
        & docker @compose --profile test build migrate api worker web api-test worker-test 2>&1 | Select-Object -Last 25
        if ($LASTEXITCODE -eq 0) { $built = $true; break }
        Write-Host "Build attempt $attempt failed (exit $LASTEXITCODE). Retrying in 20 s..."
        Start-Sleep -Seconds 20
    }
    if (-not $built) { throw "Docker build failed twice - read the first error above." }

    Section "Start everything"
    & docker @compose up -d 2>&1
    if ($LASTEXITCODE -ne 0) { throw "docker compose up failed" }

    Section "Database version (expect 0023)"
    & docker @compose run --rm migrate alembic current 2>&1 | Select-Object -Last 2

    Section "Worker tests"
    & docker @compose --profile test run --rm worker-test 2>&1 | Select-Object -Last 15
    if ($LASTEXITCODE -ne 0) { $failed += "worker-test" }

    Section "API tests"
    # The running worker would claim the documents these tests queue.
    & docker @compose stop worker 2>&1
    & docker @compose --profile test run --rm api-test 2>&1 | Select-Object -Last 25
    if ($LASTEXITCODE -ne 0) { $failed += "api-test" }
    & docker @compose start worker 2>&1

    Section "Ingestion worker log"
    & docker @compose logs --no-color --tail 10 worker 2>&1

    Write-Host ""
    if ($failed.Count -eq 0) { Write-Host "RESULT: Step 1.8b is ready" }
    else { Write-Host "RESULT: not ready - failed: $($failed -join ', ')" }
}
catch { Write-Host "SCRIPT ERROR: $_" }
finally {
    Stop-Transcript | Out-Null
    Write-Host "Log saved to $log"
}
