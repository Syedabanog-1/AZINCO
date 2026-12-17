# run-ocr-urdu-trial.ps1 - ADR-0010: free Urdu OCR trial on the synthetic golden sets (CPU).
#
#   cd "D:\syeda Gulzar Bano\azinco"
# Run ONE of these (the second one includes the first):
#   powershell -ExecutionPolicy Bypass -File .\setup\run-ocr-urdu-trial.ps1                 # PaddleOCR only
#   powershell -ExecutionPolicy Bypass -File .\setup\run-ocr-urdu-trial.ps1 -WithEasyOcr    # + EasyOCR pipeline (about 35-60 min)
#
# What it runs:
#   1. PaddleOCR (PP-OCRv5, Urdu) on the Urdu set and (English) on the English set.
#   2. Optional: EasyOCR pipeline - Urdu at 2x + Latin passes + field voting (same settings as ADR-0010).
#   3. For every Urdu report: a second "vendor master" view (supplier names matched, BS 7.3(4)).
#
# Urdu pages are read from goldens\pages\invoices-synthetic-ur-v1 (rendered once with correct Urdu
# shaping and checked by SHA-256). Pillow on Windows cannot shape Urdu (no Raqm/FriBiDi), so the
# pages are never drawn here.
# Needs: Python 3.10-3.13 on PATH; internet on the first run (models download once).
# Tesseract is optional: if tesseract.exe is found it is used as a second Latin pass for EasyOCR.
# Uses its own virtual environment .data\venv-ocr (git-ignored); the project's .venv is untouched.
# Synthetic golden sets only - no client document is read or sent anywhere.
# Log: .data\ocr-urdu-trial-log.txt   Reports: goldens\baselines\
# TIP: do not click inside this window while it runs (QuickEdit mode pauses it).

param([switch]$WithEasyOcr)

$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
New-Item -ItemType Directory -Force ".data" | Out-Null
$log = Join-Path $root ".data\ocr-urdu-trial-log.txt"
Start-Transcript -Path $log -Force | Out-Null
function Section($t) { Write-Host ""; Write-Host "==== $t ====" }

$venv = Join-Path $root ".data\venv-ocr"
$py = Join-Path $venv "Scripts\python.exe"
$urSet = "goldens\sets\invoices-synthetic-ur\v1"
$enSet = "goldens\sets\invoices-synthetic\v1"
$master = "goldens\master-data\suppliers-synthetic-ur.txt"
$urPages = "goldens\pages\invoices-synthetic-ur-v1"
$summary = "import json,sys; r=json.load(open(sys.argv[1],encoding='utf-8')); m=r['metrics']; print('overall:', m.get('field_accuracy.overall'), '| per field:', {k[15:]: v for k, v in m.items() if k.startswith('field_accuracy.') and k != 'field_accuracy.overall'}); print('by style:', {k: v.get('field_accuracy.overall') for k, v in r.get('by_style', {}).items()}); print('by difficulty:', {k: v.get('field_accuracy.overall') for k, v in r.get('by_difficulty', {}).items()}); print('errors:', len(r.get('errors') or []))"

function Run-Trial($title, $set, $out, [string[]]$engineArgs, [bool]$vendor) {
    Section $title
    $start = Get-Date
    & $py -m azinco_worker.ocr trial $set @engineArgs --out $out
    $code = $LASTEXITCODE
    Write-Host ("exit code: {0}  time: {1:N1} min" -f $code, ((Get-Date) - $start).TotalMinutes)
    if ($code -ne 0) { Write-Host "TRIAL FAILED: $title"; return }
    & $py -c $summary $out
    Write-Host "Report: $out"
    if ($vendor) {
        Write-Host "-- vendor master view --"
        & $py "setup\ocr_vendor_master.py" $out $master
    }
}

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

    Section "Install packages - first run takes a few minutes"
    $pkgs = @("paddlepaddle==3.3.1", "paddleocr==3.7.0", "pydantic>=2.9,<3", "pyyaml>=6.0.2,<7", "pillow>=13.0,<14")
    if ($WithEasyOcr) { $pkgs += "easyocr>=1.7.2,<2" }
    & $py -m pip install --quiet @pkgs
    if ($LASTEXITCODE -ne 0) { throw "pip install failed - read the error above (network or Python version)." }
    & $py -c "import paddle, paddleocr; print('paddlepaddle', paddle.__version__, '| paddleocr', paddleocr.__version__)"

    $env:PYTHONPATH = Join-Path $root "services\worker"
    $env:PYTHONIOENCODING = "utf-8"
    # Paddle looks for the optional ccache compiler cache on import; it is not used here.
    $env:PYTHONWARNINGS = "ignore::UserWarning:paddle.utils.cpp_extension.extension_utils"
    if (-not (Test-Path (Join-Path $urPages "pages.json"))) { throw "Pre-rendered Urdu pages not found: $urPages" }
    if (-not (Test-Path $master)) { throw "Vendor master not found: $master" }

    Run-Trial "PaddleOCR - Urdu set" $urSet "goldens\baselines\invoices-synthetic-ur-v1.ocr-paddleocr-ur.json" @("--engine", "paddleocr", "--ocr-langs", "ur", "--pages", $urPages) $true
    Run-Trial "PaddleOCR - English set" $enSet "goldens\baselines\invoices-synthetic-v1.ocr-paddleocr-en.json" @("--engine", "paddleocr", "--ocr-langs", "en") $false

    if ($WithEasyOcr) {
        $latin = "easyocr"
        $tess = Get-Command tesseract -ErrorAction SilentlyContinue
        if (-not $tess -and (Test-Path "C:\Program Files\Tesseract-OCR\tesseract.exe")) {
            $env:PATH = "C:\Program Files\Tesseract-OCR;" + $env:PATH
            $tess = Get-Command tesseract -ErrorAction SilentlyContinue
        }
        if ($tess) { $latin = "easyocr,tesseract"; Write-Host "Tesseract found: $($tess.Source)" }
        else { Write-Host "Tesseract not found - Latin pass uses EasyOCR only (results may differ from ADR-0010)." }
        $suffix = if ($latin -eq "easyocr") { "x2-latin-easyocr" } else { "x2-latin" }
        Run-Trial "EasyOCR pipeline (2x + Latin: $latin) - Urdu set" $urSet "goldens\baselines\invoices-synthetic-ur-v1.ocr-easyocr-ur-en-$suffix.local.json" @("--engine", "easyocr", "--ocr-langs", "ur,en", "--upscale", "2", "--latin-pass", $latin, "--pages", $urPages) $true
    }
}
catch { Write-Host "SCRIPT ERROR: $_" }
finally {
    Stop-Transcript | Out-Null
    Write-Host ""
    Write-Host "Log saved to $log - tell Claude: 'log parh lo'"
}
