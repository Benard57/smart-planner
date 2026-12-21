<#
.SYNOPSIS
    Genere l'artefact de release (zip si mode onedir) et le manifeste `latest.json` avec SHA-256
    pour les mises a jour OTA de SmartPlanner.

.EXAMPLE
    .\scripts\make_release.ps1 -Version "0.2.0" -Notes "Correctifs et mise a jour OTA"
#>
param(
    [string]$Version = "",
    [string]$Repo = "Benard57/smart-planner",
    [string]$Notes = "",
    [string]$ArtifactPath = "",
    [string]$OutputPath = "dist\latest.json"
)

$ErrorActionPreference = "Stop"

$RootDir = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Push-Location $RootDir
try {
    if (-not $Version -or $Version.Trim().Length -eq 0) {
        $verLine = Select-String -Path "src\version.py" -Pattern '^APP_VERSION\s*=\s*"([^"]+)"' | Select-Object -First 1
        if (-not $verLine) {
            throw "Impossible de lire APP_VERSION dans src\version.py. Passez -Version."
        }
        $Version = $verLine.Matches[0].Groups[1].Value
    }
    $cleanVersion = $Version.Trim().TrimStart('v', 'V')
    $tag = "v$cleanVersion"

    if ($ArtifactPath -and $ArtifactPath.Trim().Length -gt 0) {
        if (-not (Test-Path $ArtifactPath)) {
            throw "Artefact introuvable : $ArtifactPath"
        }
        $resolvedArtifact = (Resolve-Path $ArtifactPath).Path
    } elseif (Test-Path "dist\SmartPlanner.exe") {
        $resolvedArtifact = (Resolve-Path "dist\SmartPlanner.exe").Path
    } elseif (Test-Path "dist\SmartPlanner\SmartPlanner.exe") {
        $zipPath = Join-Path $RootDir "dist\SmartPlanner-win64.zip"
        if (Test-Path $zipPath) {
            Remove-Item -Path $zipPath -Force
        }
        Compress-Archive -Path "dist\SmartPlanner" -DestinationPath $zipPath -Force
        $resolvedArtifact = $zipPath
        Write-Host "[make_release] Archive onedir creee : $resolvedArtifact"
    } else {
        throw "Aucun binaire trouve dans dist\ (lancez 'python build.py' d'abord)."
    }

    $assetName = [System.IO.Path]::GetFileName($resolvedArtifact)
    $sha256 = (Get-FileHash -Path $resolvedArtifact -Algorithm SHA256).Hash.ToLower()
    $downloadUrl = "https://github.com/$Repo/releases/download/$tag/$assetName"

    if (-not $Notes) {
        $Notes = "Release $tag"
    }

    $manifest = [ordered]@{
        version = $cleanVersion
        url     = $downloadUrl
        sha256  = $sha256
        notes   = $Notes
    }

    $outFull = if ([System.IO.Path]::IsPathRooted($OutputPath)) {
        $OutputPath
    } else {
        Join-Path $RootDir $OutputPath
    }
    $outDir = Split-Path -Parent $outFull
    if ($outDir -and -not (Test-Path $outDir)) {
        New-Item -ItemType Directory -Path $outDir -Force | Out-Null
    }

    $json = $manifest | ConvertTo-Json -Depth 4
    [System.IO.File]::WriteAllText($outFull, $json + "`n", [System.Text.UTF8Encoding]::new($false))

    Write-Host "[make_release] Manifeste genere : $outFull"
    Write-Host "[make_release]   version : $cleanVersion"
    Write-Host "[make_release]   asset   : $assetName"
    Write-Host "[make_release]   sha256  : $sha256"
    Write-Host "[make_release]   url     : $downloadUrl"
} finally {
    Pop-Location
}
