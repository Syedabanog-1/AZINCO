# run-ocr-paddle-trial.ps1 - ADR-0010 free-engine trial: PaddleOCR (CPU) on both synthetic golden sets.
#   cd "D:\syeda Gulzar Bano\azinco"
#   powershell -ExecutionPolicy Bypass -File .\setup\run-ocr-paddle-trial.ps1
# Needs: Python 3.10-3.13 on PATH, internet on the first run (PaddleOCR downloads its models once).
# Uses a separate virtual environment in .data\venv-ocr (git-ignored); the project's own .venv is untouched.
# Synthetic golden sets only - no client document is read or sent anywhere.
# Output is logged to .data\ocr-paddle-trial-log.txt. Reports go to goldens\baselines\.
# TIP: do not click inside this PowerShell window while it runs (QuickEdit mode pauses it).

$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
New-Item -ItemType Directory -Force ".data" | Out-Null
$log = Join-Path $root ".data\ocr-paddle-trial-log.txt"
Start-Transcript -Path $log -Force | Out-Null
function Section($t) { Write-Host ""; Write-Host "==== $t ====" }

$venv = Join-Path $root ".data\venv-ocr"
$py = Join-Path $venv "Scripts\python.exe"
$sets = @(
    @{ Name = "Urdu";    Set = "goldens\sets\invoices-synthetic-ur\v1"; Lang = "ur"; Out = "goldens\baselines\invoices-synthetic-ur-v1.ocr-paddleocr-ur.json" },
    @{ Name = "English"; Set = "goldens\sets\invoices-synthetic\v1";    Lang = "en"; Out = "goldens\baselines\invoices-synthetic-v1.ocr-paddleocr-en.json" }
)

try {
    Section "Python version"
    $ver = python -c "import sys;print('%d.%d' % sys.version_info[:2])"
    if ($LASTEXITCODE -ne 0) { throw "Python not found on PATH - install Python 3.12 from python.org and tick 'Add to PATH'." }
    $minor = [int]($ver.Split(".")[1])
    if ($ver -notlike "3.*" -or $minor -lt 10 -or $minor -gt 13) { throw "Python $ver found; PaddlePaddle needs Python 3.10-3.13." }
    Write-Host "Python $ver"

    Section "Virtual environment (.data\venv-ocr)"
    if (-not (Test-Path $py)) { python -m venv $venv }
    if (-not (Test-Path $py)) { throw "Could not create the virtual environment." }
    & $py -m pip install --upgrade pip --quiet

    Section "Install PaddleOCR (CPU) + trial harness dependencies - first run takes a few minutes"
    & $py -m pip install --quiet "paddlepaddle==3.3.1" "paddleocr==3.7.0" "pydantic>=2.9,<3" "pyyaml>=6.0.2,<7" "pillow>=13.0,<14"
    if ($LASTEXITCODE -ne 0) { throw "pip install failed - read the error above (network or Python version)." }
    & $py -c "import paddle, paddleocr; print('paddlepaddle', paddle.__version__, '| paddleocr', paddleocr.__version__)"

    $env:PYTHONPATH = Join-Path $root "services\worker"
    $env:PYTHONIOENCODING = "utf-8"

    foreach ($s in $sets) {
        Section "Trial - $($s.Name) set ($($s.Set)), language $($s.Lang)"
        & $py -m azinco_worker.ocr trial $s.Set --engine paddleocr --ocr-langs $s.Lang --out $s.Out
        Write-Host "exit code: $LASTEXITCODE"
        if ($LASTEXITCODE -eq 0) {
            & $py -c "import json,sys; r=json.load(open(sys.argv[1],encoding='utf-8')); print('by style:', {k: v.get('field_accuracy.overall') for k, v in r.get('by_style', {}).items()}); print('by difficulty:', {k: v.get('field_accuracy.overall') for k, v in r.get('by_difficulty', {}).items()}); print('errors:', r.get('errors'))" $s.Out
            Write-Host "Report: $($s.Out)"
        }
    }
}
catch { Write-Host "SCRIPT ERROR: $_" }
finally {
    Stop-Transcript | Out-Null
    Write-Host ""
    Write-Host "Log saved to $log - tell Claude: 'log parh lo'"
}
