param(
    [string]$Version = "",
    [switch]$Publish,
    [string]$Notes = "",
    [switch]$NoSign
)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if ($Version) {
    $Version = $Version.TrimStart("v", "V")
    if ($Version -notmatch '^\d+\.\d+\.\d+$') {
        Write-Host "ERROR: Formato de versión inválido '$Version'. Usa SemVer (ej. 0.6.0)." -ForegroundColor Red
        exit 1
    }
    Write-Host "=== Actualizando versión a $Version ===" -ForegroundColor Cyan

    # webapp.py
    $webappPath = "src\epub_search\webapp.py"
    $webapp = Get-Content -Raw -Encoding UTF8 $webappPath
    $webapp = $webapp -replace 'APP_VERSION\s*=\s*"[^"]+"', "APP_VERSION = `"$Version`""
    Set-Content -Path $webappPath -Value $webapp -NoNewline -Encoding UTF8

    # installer.iss
    $issPath = "installer.iss"
    $iss = Get-Content -Raw -Encoding UTF8 $issPath
    $iss = $iss -replace '#define MyAppVersion\s+"[^"]+"', "#define MyAppVersion `"$Version`""
    Set-Content -Path $issPath -Value $iss -NoNewline -Encoding UTF8

    # pyproject.toml
    $tomlPath = "pyproject.toml"
    $toml = Get-Content -Raw -Encoding UTF8 $tomlPath
    $toml = $toml -replace '(?m)^version\s*=\s*"[^"]+"', "version = `"$Version`""
    Set-Content -Path $tomlPath -Value $toml -NoNewline -Encoding UTF8

    Write-Host "✓ Versión actualizada en webapp.py, installer.iss y pyproject.toml" -ForegroundColor Green
} else {
    # Leer versión actual desde webapp.py para el flujo -Publish
    $webapp = Get-Content -Raw -Encoding UTF8 "src\epub_search\webapp.py"
    if ($webapp -match 'APP_VERSION\s*=\s*"([^"]+)"') {
        $Version = $Matches[1]
    }
}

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

$setupPath = "$PSScriptRoot\dist\installer\epub-search-Setup.exe"

if (-not $NoSign) {
    Write-Host "=== Firmando instalador con SignTool ===" -ForegroundColor Cyan
    $signTool = Get-ChildItem -Path "C:\Program Files (x86)\Windows Kits\10\bin" -Filter "signtool.exe" -Recurse -ErrorAction SilentlyContinue |
        Where-Object { $_.FullName -match '\\x64\\' } |
        Sort-Object FullName -Descending |
        Select-Object -First 1 -ExpandProperty FullName
    if (-not $signTool) {
        Write-Host "AVISO: No se encontró signtool.exe (Windows SDK). Continuando sin firmar." -ForegroundColor Yellow
    } else {
        $cert = Get-ChildItem Cert:\CurrentUser\My |
            Where-Object { ($_.Subject -match 'Jaime Le' -or $_.Subject -match $env:USERNAME) -and $_.HasPrivateKey } |
            Sort-Object NotAfter -Descending |
            Select-Object -First 1
        if (-not $cert) {
            $cert = New-SelfSignedCertificate -Subject "CN=Jaime León" -Type CodeSigningCert -CertStoreLocation "Cert:\CurrentUser\My"
            Write-Host "✓ Certificado autofirmado creado para CN=Jaime León" -ForegroundColor Green
        }
        & $signTool sign /sha1 $cert.Thumbprint /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 $setupPath
        if ($LASTEXITCODE -eq 0) {
            Write-Host "✓ Instalador firmado correctamente ($($cert.Subject))" -ForegroundColor Green
        } else {
            Write-Host "AVISO: Falló la firma con SignTool (código $LASTEXITCODE)." -ForegroundColor Yellow
        }
    }
}

$hash = (Get-FileHash $setupPath -Algorithm SHA256).Hash

Write-Host ""
Write-Host "✓ Instalador listo en: $setupPath" -ForegroundColor Green
Write-Host "SHA-256: $hash" -ForegroundColor Yellow

if ($Publish) {
    $ghExe = @(
        (Get-Command gh -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source),
        "$env:ProgramFiles\GitHub CLI\gh.exe",
        "${env:ProgramFiles(x86)}\GitHub CLI\gh.exe",
        "$env:LOCALAPPDATA\Programs\GitHub CLI\gh.exe"
    ) | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1

    if (-not $ghExe) {
        Write-Host "ERROR: GitHub CLI (gh) no encontrado. Instálalo con:" -ForegroundColor Red
        Write-Host "  winget install GitHub.cli" -ForegroundColor Yellow
        exit 1
    }
    $tag = "v$Version"

    # Si no se pasó -Notes, pedir los cambios de forma interactiva (Enter vacío termina)
    if (-not $Notes) {
        Write-Host ""
        Write-Host "Escribe los cambios para la Release $tag (una línea por cambio; Enter vacío para terminar):" -ForegroundColor Cyan
        $lines = @()
        while ($true) {
            $line = Read-Host "-"
            if ([string]::IsNullOrWhiteSpace($line)) { break }
            $lines += "- $line"
        }
        $Notes = if ($lines.Count -gt 0) { "### Novedades`n" + ($lines -join "`n") } else { "" }
    }

    $fullNotes = if ($Notes) {
        "$Notes`n`n### Instalación`nDescarga y ejecuta ``epub-search-Setup.exe`` (no requiere Python ni terminal).`n`n**SHA-256:** ``$hash``"
    } else {
        "### Instalación`nDescarga y ejecuta ``epub-search-Setup.exe`` (no requiere Python ni terminal).`n`n**SHA-256:** ``$hash``"
    }

    $notesFile = Join-Path $env:TEMP "epub-search-release-$tag.md"
    Set-Content -Path $notesFile -Value $fullNotes -Encoding UTF8

    Write-Host "=== Publicando $tag en GitHub ===" -ForegroundColor Cyan
    git add -A
    $status = git status --porcelain
    if ($status) {
        git commit -m "release: $tag"
        git push origin main
    }

    # Crear Release (o actualizar notas + binario si el tag ya existía)
    $existing = & $ghExe release view $tag 2>$null
    if ($LASTEXITCODE -eq 0) {
        Write-Host "La Release $tag ya existe; actualizando notas e instalador..." -ForegroundColor Yellow
        & $ghExe release edit $tag --notes-file $notesFile
        & $ghExe release upload $tag $setupPath --clobber
    } else {
        & $ghExe release create $tag $setupPath --title "$tag" --notes-file $notesFile
    }

    Remove-Item $notesFile -ErrorAction SilentlyContinue
    Write-Host "✓ Release $tag publicada con epub-search-Setup.exe" -ForegroundColor Green
}
