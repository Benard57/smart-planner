@echo off
chcp 65001 >nul
setlocal EnableExtensions EnableDelayedExpansion

rem ============================================================================
rem SmartPlanner — Script de mise a jour OTA simple (Windows)
rem Usage :
rem   update.bat [MANIFEST_URL] [CURRENT_VERSION] [TARGET_PID]
rem
rem Garanties :
rem   - Telecharge dans %TEMP%\SmartPlannerUpdate
rem   - Verifie strictement l'empreinte SHA-256 avant tout remplacement
rem   - Attend la fermeture de SmartPlanner.exe
rem   - Cree une sauvegarde rapide du binaire courant avant remplacement
rem   - Ne touche JAMAIS aux profils / DB (%APPDATA%\SmartPlanner, %LOCALAPPDATA%\SmartPlanner)
rem ============================================================================

set "DEFAULT_MANIFEST_URL=https://github.com/Benard57/smart-planner/releases/latest/download/latest.json"
set "MANIFEST_URL=%~1"
if "%MANIFEST_URL%"=="" (
    if defined SMARTPLANNER_UPDATE_MANIFEST_URL (
        set "MANIFEST_URL=%SMARTPLANNER_UPDATE_MANIFEST_URL%"
    ) else (
        set "MANIFEST_URL=%DEFAULT_MANIFEST_URL%"
    )
)

set "CURRENT_VERSION=%~2"
set "TARGET_PID=%~3"
set "APP_DIR=%~dp0"
if "%APP_DIR:~-1%"=="\" set "APP_DIR=%APP_DIR:~0,-1%"
set "TARGET_EXE=%APP_DIR%\SmartPlanner.exe"
set "WORK_DIR=%TEMP%\SmartPlannerUpdate"
set "BACKUP_DIR=%APP_DIR%\backup_before_update"

if "%CURRENT_VERSION%"=="" (
    if exist "%APP_DIR%\VERSION" (
        set /p CURRENT_VERSION=<"%APP_DIR%\VERSION"
    ) else (
        set "CURRENT_VERSION=0.0.0"
    )
)

echo [SmartPlanner Update] Verification des mises a jour...
echo   URL manifeste   : %MANIFEST_URL%
echo   Version locale  : %CURRENT_VERSION%
echo   Dossier app     : %APP_DIR%

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ErrorActionPreference = 'Stop';" ^
  "$manifestUrl = $env:MANIFEST_URL;" ^
  "$curRaw = ($env:CURRENT_VERSION).Trim().TrimStart('v','V');" ^
  "$workDir = $env:WORK_DIR;" ^
  "$appDir = $env:APP_DIR;" ^
  "$targetExe = $env:TARGET_EXE;" ^
  "$backupDir = $env:BACKUP_DIR;" ^
  "$targetPid = $env:TARGET_PID;" ^
  "function Parse-Ver([string]$v) {" ^
  "  $clean = ($v -replace '^[vV]','').Split('-')[0].Split('+')[0].Trim();" ^
  "  $parts = $clean.Split('.');" ^
  "  $maj = if ($parts.Length -ge 1 -and $parts[0] -match '^\d+$') { [int]$parts[0] } else { 0 };" ^
  "  $min = if ($parts.Length -ge 2 -and $parts[1] -match '^\d+$') { [int]$parts[1] } else { 0 };" ^
  "  $pat = if ($parts.Length -ge 3 -and $parts[2] -match '^\d+$') { [int]$parts[2] } else { 0 };" ^
  "  return [version]::new($maj, $min, $pat);" ^
  "}" ^
  "if (Test-Path $workDir) { Remove-Item -Recurse -Force $workDir -ErrorAction SilentlyContinue };" ^
  "New-Item -ItemType Directory -Path $workDir -Force | Out-Null;" ^
  "$manifestPath = Join-Path $workDir 'latest.json';" ^
  "Invoke-WebRequest -Uri $manifestUrl -OutFile $manifestPath -UseBasicParsing -TimeoutSec 15;" ^
  "$manifest = Get-Content -Path $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json;" ^
  "if (-not $manifest.version -or -not $manifest.url -or -not $manifest.sha256) {" ^
  "  throw 'Manifeste latest.json incomplet (version, url, sha256 requis).';" ^
  "}" ^
  "$latestRaw = ([string]$manifest.version).Trim().TrimStart('v','V');" ^
  "$expectedSha = ([string]$manifest.sha256).Trim().ToLower();" ^
  "if ($expectedSha -notmatch '^[0-9a-f]{64}$') {" ^
  "  throw 'Empreinte SHA-256 invalide dans latest.json.';" ^
  "}" ^
  "$curVer = Parse-Ver $curRaw;" ^
  "$latVer = Parse-Ver $latestRaw;" ^
  "if ($latVer -le $curVer) {" ^
  "  Write-Host ('[SmartPlanner Update] Deja a jour (v' + $curRaw + ').');" ^
  "  Remove-Item -Recurse -Force $workDir -ErrorAction SilentlyContinue;" ^
  "  exit 0;" ^
  "}" ^
  "Write-Host ('[SmartPlanner Update] Nouvelle version disponible : v' + $latestRaw);" ^
  "$dlUrl = [string]$manifest.url;" ^
  "$fileName = [System.IO.Path]::GetFileName(([uri]$dlUrl).AbsolutePath);" ^
  "if (-not $fileName) { $fileName = 'SmartPlanner-update.exe' };" ^
  "$dlPath = Join-Path $workDir $fileName;" ^
  "Write-Host ('[SmartPlanner Update] Telechargement de ' + $fileName + '...');" ^
  "Invoke-WebRequest -Uri $dlUrl -OutFile $dlPath -UseBasicParsing -TimeoutSec 120;" ^
  "$actualSha = (Get-FileHash -Path $dlPath -Algorithm SHA256).Hash.ToLower();" ^
  "if ($actualSha -ne $expectedSha) {" ^
  "  Remove-Item -Force $dlPath -ErrorAction SilentlyContinue;" ^
  "  throw ('SHA-256 invalide ! Attendu: ' + $expectedSha + ' / Recu: ' + $actualSha);" ^
  "}" ^
  "Write-Host '[SmartPlanner Update] Empreinte SHA-256 validee.';" ^
  "Write-Host '[SmartPlanner Update] Attente de la fermeture de SmartPlanner.exe...';" ^
  "$waited = 0;" ^
  "while ($waited -lt 60) {" ^
  "  $running = $false;" ^
  "  if ($targetPid -and $targetPid -match '^\d+$') {" ^
  "    if (Get-Process -Id ([int]$targetPid) -ErrorAction SilentlyContinue) { $running = $true }" ^
  "  } else {" ^
  "    if (Get-Process -Name 'SmartPlanner' -ErrorAction SilentlyContinue) { $running = $true }" ^
  "  }" ^
  "  if (-not $running) { break }" ^
  "  Start-Sleep -Seconds 1;" ^
  "  $waited++;" ^
  "}" ^
  "Start-Sleep -Seconds 1;" ^
  "if (Test-Path $targetExe) {" ^
  "  New-Item -ItemType Directory -Path $backupDir -Force | Out-Null;" ^
  "  Copy-Item -Path $targetExe -Destination (Join-Path $backupDir 'SmartPlanner.exe.bak') -Force;" ^
  "  Write-Host ('[SmartPlanner Update] Sauvegarde creee dans ' + $backupDir);" ^
  "}" ^
  "$ext = [System.IO.Path]::GetExtension($dlPath).ToLower();" ^
  "if ($ext -eq '.zip') {" ^
  "  $extractDir = Join-Path $workDir 'extracted';" ^
  "  Expand-Archive -Path $dlPath -DestinationPath $extractDir -Force;" ^
  "  $srcRoot = $extractDir;" ^
  "  $children = @(Get-ChildItem -Path $extractDir);" ^
  "  if ($children.Count -eq 1 -and $children[0].PSIsContainer) { $srcRoot = $children[0].FullName };" ^
  "  $xf = @('config.json','token.json','profile.local.json','credentials.json','.env','*.db','*.db-wal','*.db-shm','*.sqlite','*.sqlite3');" ^
  "  $xd = @('cache','logs','browser_profile','EDT','profiles','backup_before_update');" ^
  "  & robocopy $srcRoot $appDir /E /IS /IT /R:5 /W:1 /XF $xf /XD $xd | Out-Null;" ^
  "  if ($LASTEXITCODE -ge 8) {" ^
  "    $bakExe = Join-Path $backupDir 'SmartPlanner.exe.bak';" ^
  "    if (Test-Path $bakExe) { Copy-Item -Path $bakExe -Destination $targetExe -Force };" ^
  "    throw ('Echec robocopy (code ' + $LASTEXITCODE + ').');" ^
  "  }" ^
  "} else {" ^
  "  $copied = $false;" ^
  "  for ($i = 0; $i -lt 10; $i++) {" ^
  "    try {" ^
  "      Copy-Item -Path $dlPath -Destination $targetExe -Force;" ^
  "      $copied = $true;" ^
  "      break;" ^
  "    } catch {" ^
  "      Start-Sleep -Seconds 1;" ^
  "    }" ^
  "  }" ^
  "  if (-not $copied) {" ^
  "    $bakExe = Join-Path $backupDir 'SmartPlanner.exe.bak';" ^
  "    if (Test-Path $bakExe) { Copy-Item -Path $bakExe -Destination $targetExe -Force };" ^
  "    throw 'Impossible de remplacer SmartPlanner.exe.';" ^
  "  }" ^
  "}" ^
  "Remove-Item -Recurse -Force $workDir -ErrorAction SilentlyContinue;" ^
  "Write-Host ('[SmartPlanner Update] Mise a jour v' + $latestRaw + ' terminee.');" ^
  "if (Test-Path $targetExe) { Start-Process -FilePath $targetExe -WorkingDirectory $appDir }"

if errorlevel 1 (
    echo [SmartPlanner Update] ECHEC de la mise a jour.
    exit /b 1
)

exit /b 0
