# run-stripe-sandbox.ps1 - [SANDBOX] Card payments through Stripe test mode (ADR-0027).
#   cd "D:\syeda Gulzar Bano\azinco"
#   powershell -ExecutionPolicy Bypass -File .\setup\run-stripe-sandbox.ps1
# Needs: Docker Desktop running and a test-mode STRIPE_SECRET_KEY in .env. Safe to run again.
# Output is logged to .data\stripe-sandbox-log.txt, and each step to .data\stripe-<step>.txt
# (git-ignored). Secrets are never printed. Every step has a time limit, so it cannot hang.
# -RefreshSecret asks Stripe for the webhook secret again (after changing STRIPE_SECRET_KEY).
# -SkipBuild uses the images already built (when only .env changed).

param([switch]$RefreshSecret, [switch]$SkipBuild)

$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
New-Item -ItemType Directory -Force ".data" | Out-Null
$log = Join-Path $root ".data\stripe-sandbox-log.txt"
$envFile = Join-Path $root ".env"
$utf8 = New-Object System.Text.UTF8Encoding($false)
$compose = @("compose", "--env-file", ".env", "-f", "infra/docker/compose.yml")
function Section($t) { Write-Host ""; Write-Host "==== $t ====" }

# Replaces NAME=... in .env, or adds it at the end. Every other line stays as it is.
function Set-EnvValue($name, $value) {
    $text = [IO.File]::ReadAllText($envFile)
    $pattern = "(?m)^$name=[^\r\n]*"
    if ([regex]::IsMatch($text, $pattern)) { $text = [regex]::Replace($text, $pattern, "$name=$value") }
    else { $text = $text.TrimEnd() + "`n`n$name=$value`n" }
    [IO.File]::WriteAllText($envFile, $text, $utf8)
    Write-Host "Saved $name in .env (value not shown)"
}

# Runs docker in the background with its output in .data\stripe-<step>.txt. Returns its exit code,
# or stops it and throws after the time limit.
function Invoke-Docker($step, $minutes, $dockerArgs) {
    $out = Join-Path $root ".data\stripe-$step.txt"
    $err = Join-Path $root ".data\stripe-$step-messages.txt"
    Write-Host "$(Get-Date -Format HH:mm:ss)  $step started (limit $minutes min)"
    $p = Start-Process -FilePath "docker" -ArgumentList $dockerArgs -NoNewWindow -PassThru -RedirectStandardOutput $out -RedirectStandardError $err
    $null = $p.Handle   # Windows PowerShell 5.1 loses the exit code without this
    $deadline = (Get-Date).AddMinutes($minutes)
    $next = (Get-Date).AddSeconds(30)
    while (-not $p.HasExited) {
        if ((Get-Date) -gt $deadline) {
            & taskkill.exe /PID $p.Id /T /F | Out-Null
            throw "$step did not finish in $minutes minutes."
        }
        if ((Get-Date) -gt $next) {
            Write-Host "$(Get-Date -Format HH:mm:ss)  $step still running"
            $next = (Get-Date).AddSeconds(30)
        }
        Start-Sleep -Milliseconds 500
    }
    $p.WaitForExit()
    Write-Host "$(Get-Date -Format HH:mm:ss)  $step finished (exit $($p.ExitCode))"
    return $p.ExitCode
}

try { Start-Transcript -Path $log -Force -ErrorAction Stop | Out-Null }
catch {
    Write-Host "This script is already running in another window (its log is in use). Wait for that one."
    exit 1
}
$ok = $false
try {
    Section "Check .env"
    if (-not (Select-String -Path $envFile -Pattern "^STRIPE_SECRET_KEY=(sk|rk)_test_\w+" -Quiet)) {
        throw "STRIPE_SECRET_KEY in .env must be a test-mode key (sk_test_...)."
    }
    Write-Host "STRIPE_SECRET_KEY is a test-mode key"
    if (-not (Select-String -Path $envFile -Pattern "^AZINCO_PAYMENTS_MOCK_SECRET=\S{32,}" -Quiet)) {
        $bytes = New-Object byte[] 32
        $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
        $rng.GetBytes($bytes)
        Set-EnvValue "AZINCO_PAYMENTS_MOCK_SECRET" (($bytes | ForEach-Object { $_.ToString("x2") }) -join "")
    }

    Section "Docker"
    if ((Invoke-Docker "docker-version" 5 @("version")) -ne 0) { throw "Docker Desktop is not running." }

    Section "Webhook signing secret from Stripe"
    $haveSecret = Select-String -Path $envFile -Pattern "^STRIPE_WEBHOOK_SECRET=whsec_\w+" -Quiet
    if ($haveSecret -and -not $RefreshSecret) { Write-Host "Already in .env" }
    else {
    # A background job keeps the answer in memory only: the secret is never written to a log file.
    Write-Host "Asking Stripe (limit 10 min; the first time also downloads the Stripe CLI)"
    $job = Start-Job -ArgumentList $root, $compose -ScriptBlock {
        param($folder, $composeArgs)
        Set-Location $folder
        & docker @composeArgs --profile stripe run --rm --no-deps -T stripe-cli listen --print-secret 2>&1 | Out-String
    }
    if (-not (Wait-Job $job -Timeout 600)) { Stop-Job $job; throw "Stripe did not answer in 10 minutes." }
    $answer = (Receive-Job $job) -join "`n"
    Remove-Job $job -Force
    $found = [regex]::Match($answer, "whsec_\w+")
    if (-not $found.Success) { throw "Stripe gave no signing secret. Check the key in the Stripe Dashboard (test mode) and your internet." }
    Set-EnvValue "STRIPE_WEBHOOK_SECRET" $found.Value
    }

    # One image at a time: building all three together can exhaust a small PC's memory.
    Section "Build"
    $services = @("api", "ledger", "web")
    if ($SkipBuild) { $services = @(); Write-Host "Skipped: using the images already built" }
    foreach ($svc in $services) {
        $code = Invoke-Docker "build-$svc" 30 ($compose + @("--progress", "plain", "build", $svc))
        if ($code -ne 0) { throw "Building $svc failed." }
    }

    Section "Start"
    # Only what a payment needs: web brings its own dependencies. The ingestion worker is left out,
    # so a worker image that is not built yet cannot stop this.
    $code = Invoke-Docker "start" 20 ($compose + @("up", "-d", "--no-build", "web", "clamav"))
    if ($code -ne 0) { throw "The stack did not start." }
    $code = Invoke-Docker "start-stripe-cli" 10 ($compose + @("--profile", "stripe", "up", "-d", "--no-build", "--force-recreate", "stripe-cli"))
    if ($code -ne 0) { throw "stripe-cli did not start." }

    Section "Check"
    # Runs the code in this folder, so the check is current even with -SkipBuild.
    $mount = "`"$(Join-Path $root 'services/api/azinco_api'):/app/azinco_api:ro`""
    $ok = ((Invoke-Docker "check" 10 ($compose + @("run", "--rm", "--no-deps", "-T", "-v", $mount, "api", "python", "-m", "azinco_api.payments.stripe_check"))) -eq 0)
    Get-Content ".data\stripe-check.txt" | Write-Host
    Start-Sleep -Seconds 8
    $logs = (& docker @compose --profile stripe logs --no-color stripe-cli 2>&1) -join "`n"
    if ($logs -match "Ready!") { Write-Host "PASS  stripe-cli is connected to Stripe" }
    else { Write-Host "FAIL  stripe-cli is not connected yet"; $ok = $false }
}
catch {
    Write-Host "SCRIPT ERROR: $_"
    # What Claude needs to find the cause. stripe-cli's log is left out: it shows the secret.
    try {
        $null = Invoke-Docker "diag-ps" 5 ($compose + @("ps", "-a"))
        $null = Invoke-Docker "diag-logs" 5 ($compose + @("logs", "--no-color", "--tail", "40", "migrate", "api", "ledger", "web", "postgres"))
    }
    catch { Write-Host "Docker does not answer: $_ Restart Docker Desktop and run this script again." }
}
finally {
    Write-Host ""
    if ($ok) { Write-Host "RESULT: Stripe [SANDBOX] is ready. Open http://localhost:3000" }
    else { Write-Host "RESULT: not ready yet - see FAIL or SCRIPT ERROR above" }
    Stop-Transcript | Out-Null
    Write-Host "Log: $log"
}
if (-not $ok) { exit 1 }
