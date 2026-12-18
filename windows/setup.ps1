$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

Write-Host "=== Kestrel Desk Windows Setup ===" -ForegroundColor Cyan

if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    throw "Python 3.10+ is required on PATH."
}

if (-not (Test-Path ".venv")) {
    python -m venv .venv
}

$Py = Join-Path $Root ".venv\Scripts\python.exe"
& $Py -m pip install --upgrade pip
& $Py -m pip install -r requirements-windows.txt

# Tesseract OCR (try winget first, then direct UB-Mannheim installer fallback)
if (-not (Get-Command tesseract -ErrorAction SilentlyContinue)) {
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        Write-Host "Installing Tesseract OCR via winget..."
        winget install --id UB-Mannheim.TesseractOCR --silent --accept-package-agreements --accept-source-agreements
    } else {
        Write-Host "winget not found; downloading Tesseract OCR installer..."
        $TessUrl = "https://github.com/UB-Mannheim/tesseract/releases/download/v5.4.0.20240606/tesseract-ocr-w64-setup-5.4.0.20240606.exe"
        $TessExe = Join-Path $env:TEMP "tesseract-setup.exe"
        Invoke-WebRequest -Uri $TessUrl -OutFile $TessExe
        Start-Process -FilePath $TessExe -ArgumentList "/S" -Wait
    }
}

# Download Vosk wake-word model if missing
$ModelsDir = Join-Path $Root "models"
New-Item -ItemType Directory -Force -Path $ModelsDir | Out-Null
$VoskDir = Join-Path $ModelsDir "vosk-model-small-en-us-0.15"
if (-not (Test-Path $VoskDir)) {
    Write-Host "Downloading Vosk wake-word model..."
    $VoskZip = Join-Path $ModelsDir "vosk.zip"
    Invoke-WebRequest -Uri "https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip" -OutFile $VoskZip
    Expand-Archive -Path $VoskZip -DestinationPath $ModelsDir -Force
    Remove-Item $VoskZip -Force
}

# Download Piper offline neural TTS voice if missing
$PiperDir = Join-Path $ModelsDir "piper"
New-Item -ItemType Directory -Force -Path $PiperDir | Out-Null
$PiperOnnx = Join-Path $PiperDir "en_US-amy-medium.onnx"
if (-not (Test-Path $PiperOnnx)) {
    Write-Host "Downloading Piper en_US-amy-medium voice..."
    Invoke-WebRequest -Uri "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/amy/medium/en_US-amy-medium.onnx" -OutFile $PiperOnnx
    Invoke-WebRequest -Uri "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/amy/medium/en_US-amy-medium.onnx.json" -OutFile "$PiperOnnx.json"
}

Write-Host "Setup complete! Start with: .\.venv\Scripts\python.exe -m src.daemon" -ForegroundColor Green
