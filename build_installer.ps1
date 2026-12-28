$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

Write-Host "=== 1/2 Empaquetando epub-search + aria2c.exe con PyInstaller ===" -ForegroundColor Cyan
pyinstaller --noconfirm --clean epub_search.spec

Write-Host "=== 2/2 Generando instalador con Inno Setup ===" -ForegroundColor Cyan
$iscc = @(
    (Get-Command ISCC -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source),
    "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
    "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
) | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1

if (-not $iscc) {
    Write-Host "ERROR: Inno Setup 6 no encontrado. Instálalo con:" -ForegroundColor Red
    Write-Host "  winget install JRSoftware.InnoSetup" -ForegroundColor Yellow
    exit 1
}

& $iscc installer.iss
Write-Host ""
Write-Host "✓ Instalador listo en: $PSScriptRoot\dist\installer\epub-search-Setup.exe" -ForegroundColor Green
