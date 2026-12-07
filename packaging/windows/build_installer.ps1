# Build the portable MDTPDB bundle and the Inno Setup installer.
#
# Prerequisites:
#   .\.venv\Scripts\python.exe -m pip install pyinstaller
#   ISCC.exe from Inno Setup 6 (https://jrsoftware.org/isdl.php)
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File packaging\windows\build_installer.ps1

param(
    [string]$Python = "$PSScriptRoot\..\..\.venv\Scripts\python.exe",
    [string]$Iscc = ""
)

$ErrorActionPreference = "Stop"

$root = (Resolve-Path "$PSScriptRoot\..\..").Path
$python = (Resolve-Path $Python).Path

if (-not $Iscc) {
    $candidates = @(
        (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe"),
        "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
        "C:\Program Files\Inno Setup 6\ISCC.exe"
    )
    $Iscc = $candidates | Where-Object { Test-Path $_ } | Select-Object -First 1
}

if (-not $Iscc) {
    throw "ISCC.exe not found. Install Inno Setup 6 or pass -Iscc."
}

Write-Host "==> Building PyInstaller bundle"
Push-Location $root
try {
    & $python -m PyInstaller `
        --noconfirm `
        --clean `
        --name mdtpdb `
        --onedir `
        --console `
        --paths "$root\src" `
        --add-data "$root\config;config" `
        --hidden-import riffq._riffq `
        "$PSScriptRoot\mdtpdb_entry.py"

    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller failed with exit code $LASTEXITCODE"
    }

    Write-Host "==> Building per-user installer"
    & $Iscc "$PSScriptRoot\mdtpdb.iss"
    if ($LASTEXITCODE -ne 0) {
        throw "Inno Setup failed with exit code $LASTEXITCODE"
    }

    if (-not (Test-Path "$PSScriptRoot\nssm.exe")) {
        throw "packaging\windows\nssm.exe is missing (NSSM service wrapper)."
    }

    Write-Host "==> Building all-users installer"
    & $Iscc "$PSScriptRoot\mdtpdb-allusers.iss"
    if ($LASTEXITCODE -ne 0) {
        throw "Inno Setup failed with exit code $LASTEXITCODE"
    }

    Write-Host "==> Done:"
    Write-Host "    dist\installer\MDTPDB-Setup-0.1.10.exe"
    Write-Host "    dist\installer\MDTPDB-AllUsers-Setup-0.1.10.exe"
}
finally {
    Pop-Location
}
