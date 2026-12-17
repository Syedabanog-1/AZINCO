# run-ocr-urdu-trial.ps1 - ADR-0010: free Urdu OCR trial on the synthetic golden sets (CPU).
#
#   cd "D:\syeda Gulzar Bano\azinco"
# Run ONE of these (each later one includes the earlier ones). -WithEnglish adds the 100-page
# English set (about 50 min on CPU; English already has Tesseract 0.996, so it is optional):
#   powershell -ExecutionPolicy Bypass -File .\setup\run-ocr-urdu-trial.ps1                 # PaddleOCR only
#   powershell -ExecutionPolicy Bypass -File .\setup\run-ocr-urdu-trial.ps1 -WithEasyOcr    # + EasyOCR pipeline (about 35-60 min)
#   powershell -ExecutionPolicy Bypass -File .\setup\run-ocr-urdu-trial.ps1 -WithEasyOcr -WithEnglish
#
# What it runs:
#   1. PaddleOCR (PP-OCRv5, Urdu) on the Urdu set and (English) on the English set.
#   2. Optional: EasyOCR pipeline - Urdu at 2x + Latin passes + field voting (same settings as ADR-0010).
#   3. For every Urdu report: a second "vendor master" view (supplier names matched, BS 7.3(4)).
#
# Urdu pages are read from goldens\pages\invoices-synthetic-ur-v1 (rendered once with correct Urdu
# shaping and checked by SHA-256 of their pixels). Pillow on Windows cannot shape Urdu (no Raqm/FriBiDi), so the
# pages are never drawn here.
# Needs: Python 3.10-3.13 on PATH; internet on the first run (models download once).
# Tesseract is optional: if tesseract.exe is found it is used as a second Latin pass for EasyOCR.
# Two virtual environments (git-ignored); the project's .venv is untouched:
#   .data\venv-ocr      PaddleOCR only
#   .data\venv-easyocr  EasyOCR (PyTorch)
# They are kept apart because PaddlePaddle and PyTorch load conflicting DLLs on Windows
# (torch then fails with "WinError 127 ... shm.dll").
# Synthetic golden sets only - no client document is read or sent anywhere.
# Log: .data\ocr-urdu-trial-log.txt   Reports: goldens\baselines\
# Each page prints one line, e.g. "[12/60] ur-0012 4.2 s 4/5 fields", so you can see it is working.
# TIP: do not click inside this window and do not press Ctrl+C while it runs - a click pauses
# it (QuickEdit mode) and Ctrl+C stops it (also when used to copy text). For a picture of the
# screen use Win+Shift+S. PaddleOCR uses its lighter "mobile" text detector
# (PP-OCRv5_mobile_det) on CPU; the first run downloads it once.

param([switch]$WithEasyOcr, [switch]$WithEnglish)

$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
New-Item -ItemType Directory -Force ".data" | Out-Null
$log = Join-Path $root ".data\ocr-urdu-trial-log.txt"
Start-Transcript -Path $log -Force | Out-Null
function Section($t) { Write-Host ""; Write-Host "==== $t ====" }

$venv = Join-Path $root ".data\venv-ocr"
$py = Join-Path $venv "Scripts\python.exe"
$venvEasy = Join-Path $root ".data\venv-easyocr"
$pyEasy = Join-Path $venvEasy "Scripts\python.exe"
$urSet = "goldens\sets\invoices-synthetic-ur\v1"
$enSet = "goldens\sets\invoices-synthetic\v1"
$master = "goldens\master-data\suppliers-synthetic-ur.txt"
$urPages = "goldens\pages\invoices-synthetic-ur-v1"
$summary = "import json,sys; r=json.load(open(sys.argv[1],encoding='utf-8')); m=r['metrics']; print('overall:', m.get('field_accuracy.overall'), '| per field:', {k[15:]: v for k, v in m.items() if k.startswith('field_accuracy.') and k != 'field_accuracy.overall'}); print('by style:', {k: v.get('field_accuracy.overall') for k, v in r.get('by_style', {}).items()}); print('by difficulty:', {k: v.get('field_accuracy.overall') for k, v in r.get('by_difficulty', {}).items()}); print('errors:', len(r.get('errors') or []))"

function New-Venv($path, $python) {
    if (-not (Test-Path $python)) { python -m venv $path }
    if (-not (Test-Path $python)) { throw "Could not create the virtual environment $path." }
    & $python -m pip install --upgrade pip --quiet
}

function Run-Trial($title, $set, $out, [string[]]$engineArgs, [bool]$vendor, $python) {
    Section $title
    $start = Get-Date
    & $python -m azinco_worker.ocr trial $set @engineArgs --out $out
    $code = $LASTEXITCODE
    Write-Host ("exit code: {0}  time: {1:N1} min" -f $code, ((Get-Date) - $start).TotalMinutes)
    if ($code -ne 0) { Write-Host "TRIAL FAILED: $title"; return }
    & $python -c $summary $out
    Write-Host "Report: $out"
    if ($vendor) {
        Write-Host "-- vendor master view --"
        & $python "setup\ocr_vendor_master.py" $out $master
    }
}

try {
    # Paddle looks for the optional ccache compiler cache on import; it is not used here.
    $env:PYTHONWARNINGS = "ignore::UserWarning:paddle.utils.cpp_extension.extension_utils"

    Section "Python version"
    $ver = python -c "import sys;print('%d.%d' % sys.version_info[:2])"
    if ($LASTEXITCODE -ne 0) { throw "Python not found on PATH - install Python 3.12 from python.org and tick 'Add to PATH'." }
    $minor = [int]($ver.Split(".")[1])
    if ($ver -notlike "3.*" -or $minor -lt 10 -or $minor -gt 13) { throw "Python $ver found; PaddlePaddle needs Python 3.10-3.13." }
    Write-Host "Python $ver"

    $common = @("pydantic>=2.9,<3", "pyyaml>=6.0.2,<7", "pillow>=13.0,<14")

    Section "PaddleOCR environment (.data\venv-ocr) - first run takes a few minutes"
    New-Venv $venv $py
    # An earlier version of this script put EasyOCR/PyTorch here; remove it (DLL conflict).
    & $py -c "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('torch') else 1)"
    if ($LASTEXITCODE -eq 0) {
        Write-Host "Removing PyTorch/EasyOCR from the PaddleOCR environment (DLL conflict on Windows)"
        & $py -m pip uninstall --yes --quiet easyocr torch torchvision
    }
    & $py -m pip install --quiet "paddlepaddle==3.3.1" "paddleocr==3.7.0" @common
    if ($LASTEXITCODE -ne 0) { throw "pip install failed - read the error above (network or Python version)." }
    & $py -c "import paddle, paddleocr; print('paddlepaddle', paddle.__version__, '| paddleocr', paddleocr.__version__)"
    if ($LASTEXITCODE -ne 0) { throw "PaddleOCR does not import - read the error above." }

    $env:PYTHONPATH = Join-Path $root "services\worker"
    $env:PYTHONIOENCODING = "utf-8"
    if (-not (Test-Path (Join-Path $urPages "pages.json"))) { throw "Pre-rendered Urdu pages not found: $urPages" }
    if (-not (Test-Path $master)) { throw "Vendor master not found: $master" }

    # The committed pages must match their hashes before any engine runs.
    $check = "import sys; from pathlib import Path; from azinco_worker.goldens.core import load_set; from azinco_worker.ocr.pages import PageStore; from azinco_worker.ocr.trial import RENDER_VERSION; bad = PageStore(Path(sys.argv[2]), load_set(Path(sys.argv[1])), RENDER_VERSION).check_all(); print('pages checked (pixels) | changed:', bad or 'none'); sys.exit(1 if bad else 0)"
    & $py -c $check $urSet $urPages
    if ($LASTEXITCODE -ne 0) { throw "Urdu pages differ from pages.json - get the files again from the repository (do not re-render on Windows)." }

    Run-Trial "PaddleOCR - Urdu set" $urSet "goldens\baselines\invoices-synthetic-ur-v1.ocr-paddleocr-ur.json" @("--engine", "paddleocr", "--ocr-langs", "ur", "--pages", $urPages) $true $py
    if ($WithEnglish) { Run-Trial "PaddleOCR - English set" $enSet "goldens\baselines\invoices-synthetic-v1.ocr-paddleocr-en.json" @("--engine", "paddleocr", "--ocr-langs", "en") $false $py }

    if ($WithEasyOcr) {
        Section "EasyOCR environment (.data\venv-easyocr) - first run downloads PyTorch (~200 MB)"
        New-Venv $venvEasy $pyEasy
        & $pyEasy -m pip install --quiet "easyocr>=1.7.2,<2" @common
        if ($LASTEXITCODE -ne 0) { throw "pip install failed for EasyOCR - read the error above." }
        & $pyEasy -c "import torch, easyocr; print('torch', torch.__version__, '| easyocr', easyocr.__version__)"
        if ($LASTEXITCODE -ne 0) { throw "EasyOCR/PyTorch does not import - install the Microsoft Visual C++ Redistributable (x64) and run again." }
        $latin = "easyocr"
        $tess = Get-Command tesseract -ErrorAction SilentlyContinue
        if (-not $tess -and (Test-Path "C:\Program Files\Tesseract-OCR\tesseract.exe")) {
            $env:PATH = "C:\Program Files\Tesseract-OCR;" + $env:PATH
            $tess = Get-Command tesseract -ErrorAction SilentlyContinue
        }
        if ($tess) { $latin = "easyocr,tesseract"; Write-Host "Tesseract found: $($tess.Source)" }
        else { Write-Host "Tesseract not found - Latin pass uses EasyOCR only (results may differ from ADR-0010)." }
        $suffix = if ($latin -eq "easyocr") { "x2-latin-easyocr" } else { "x2-latin" }
        Run-Trial "EasyOCR pipeline (2x + Latin: $latin) - Urdu set" $urSet "goldens\baselines\invoices-synthetic-ur-v1.ocr-easyocr-ur-en-$suffix.local.json" @("--engine", "easyocr", "--ocr-langs", "ur,en", "--upscale", "2", "--latin-pass", $latin, "--pages", $urPages) $true $pyEasy
    }
}
catch { Write-Host "SCRIPT ERROR: $_" }
finally {
    Stop-Transcript | Out-Null
    Write-Host ""
    Write-Host "Log saved to $log - tell Claude: 'log parh lo'"
}
