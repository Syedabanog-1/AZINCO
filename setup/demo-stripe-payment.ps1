# demo-stripe-payment.ps1 - [MOCK] client + one [SANDBOX] card payment (ADR-0027, GAP-PAY-05).
#   cd "D:\syeda Gulzar Bano\azinco"
#   powershell -ExecutionPolicy Bypass -File .\setup\demo-stripe-payment.ps1
# First: setup\run-stripe-sandbox.ps1 must have ended with "Stripe [SANDBOX] is ready".
# It makes an invented client with an open invoice in the local database, opens Stripe's test
# payment page in the browser, and waits until Stripe's signed message marks the invoice Paid.
# Every run makes a new client. Output is logged to .data\stripe-demo-log.txt (git-ignored).

Set-Location (Split-Path -Parent $PSScriptRoot)
$root = (Get-Location).Path
$compose = @("compose", "--env-file", ".env", "-f", "infra/docker/compose.yml")
$log = Join-Path $root ".data/stripe-demo-log.txt"
New-Item -ItemType Directory -Force ".data" | Out-Null
function Section($t) { Write-Host ""; Write-Host "==== $t ====" }

# Runs one stage of azinco_api.devtools.demo_payment next to the running API.
function Invoke-Demo($stage) {
    $code = (Join-Path $root "services/api/azinco_api") + ":/app/azinco_api:ro"
    $dockerArgs = $compose + @("run", "--rm", "--no-deps", "-T", "-e", "DEMO_RUN", "-e", "DEMO_PASSWORD", "-v", $code,
        "api", "python", "-m", "azinco_api.devtools.demo_payment", $stage)
    & docker @dockerArgs | ForEach-Object {
        if ("$_" -match '^PAYLINK (https://\S+)') {
            $link = $Matches[1]
            Section "Pay now in the browser"
            Write-Host "Card 4242 4242 4242 4242   Expiry 12/30   CVC 123   any name and e-mail"
            Write-Host "If the page did not open, copy this link into the browser:"
            Write-Host $link
            Write-Host ""
            Write-Host "Waiting for the payment (20 minutes). Keep this window open."
            Start-Process $link
        }
        else { Write-Host $_ }
    }
}

try { Start-Transcript -Path $log -Force -ErrorAction Stop | Out-Null }
catch { Write-Host "This script is already running in another window. Use that one."; exit 1 }
$ok = $false
try {
    Section "Check"
    $running = (& docker @compose --profile stripe ps --status running --services) -join " "
    foreach ($svc in @("api", "web", "postgres", "mailpit", "stripe-cli")) {
        if (" $running " -notmatch " $svc ") { throw "$svc is not running. Run setup\run-stripe-sandbox.ps1 -SkipBuild first." }
    }
    Write-Host "PASS  the containers are running"

    # Made fresh for this run, kept in memory only.
    $env:DEMO_RUN = [Guid]::NewGuid().ToString("N").Substring(0, 8)
    $env:DEMO_PASSWORD = [Guid]::NewGuid().ToString("N") + "Aa9!"

    Section "[MOCK] accounts"
    Invoke-Demo "prepare"
    $prepared = $LASTEXITCODE
    if ($prepared -eq 3) {
        Section "Sanctions lists"
        $files = [ordered]@{ "un_consolidated" = "consolidated.xml"; "uk_sanctions_list" = "UK-Sanctions-List.csv" }
        $mount = (Join-Path $root ".data/sanctions") + ":/data/sanctions:ro"
        foreach ($source in $files.Keys) {
            $file = $files[$source]
            if (-not (Test-Path ".data/sanctions/$file")) { throw "$file is missing in .data\sanctions." }
            & docker @compose run --rm --no-deps -T -v $mount migrate python -m azinco_api.sanctions.importer --source $source --file "/data/sanctions/$file" --operator "Local setup script" | Write-Host
            if ($LASTEXITCODE -ne 0) { throw "Importing $file failed." }
        }
    }
    elseif ($prepared -ne 0) { throw "The [MOCK] accounts were not made." }

    Section "[MOCK] administrator role"
    & (Join-Path $PSScriptRoot "grant-local-admin.ps1") -Email "demo-admin-$($env:DEMO_RUN)@example.com"
    if ($LASTEXITCODE -ne 0) { throw "The administrator role was not granted." }

    Section "[MOCK] client and invoice"
    Invoke-Demo "pay"
    $ok = ($LASTEXITCODE -eq 0)
}
catch { Write-Host "SCRIPT ERROR: $_" }
finally {
    Remove-Item Env:DEMO_PASSWORD, Env:DEMO_RUN -ErrorAction SilentlyContinue
    Write-Host ""
    if ($ok) { Write-Host "RESULT: the [SANDBOX] card payment worked and the invoice is Paid" }
    else { Write-Host "RESULT: not done - see FAIL or SCRIPT ERROR above" }
    Stop-Transcript | Out-Null
    Write-Host "Log: $log"
}
if (-not $ok) { exit 1 }
