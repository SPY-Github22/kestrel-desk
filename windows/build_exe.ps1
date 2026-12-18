$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$Py = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Py)) {
    & (Join-Path $PSScriptRoot "setup.ps1")
}

& $Py -m pip install pyinstaller
& $Py -m PyInstaller --noconfirm --clean (Join-Path $PSScriptRoot "kestrel.spec")

$Iscc = "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe"
if (Test-Path $Iscc) {
    & $Iscc (Join-Path $PSScriptRoot "installer.iss")
    Write-Host "Installer built in windows\Output\KestrelDeskSetup.exe" -ForegroundColor Green
} else {
    Write-Host "Standalone folder built at dist\KestrelDesk\KestrelDesk.exe (install Inno Setup 6 to build Setup.exe)." -ForegroundColor Yellow
}
