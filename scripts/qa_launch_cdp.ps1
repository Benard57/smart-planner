<#
.SYNOPSIS
    Lance SmartPlanner.exe en session QA locale isolée avec Chrome DevTools Protocol (CDP) sur WebView2.

.DESCRIPTION
    Script réservé UNIQUEMENT à la QA locale interactive ou automatisée (Playwright / agent-browser).
    Ne jamais activer --remote-debugging-port dans src/, main.py, build.py, SmartPlanner.spec ni en CI.

    Actions effectuées :
      1. Crée un dossier LOCALAPPDATA temporaire isolé (ne touche jamais au vrai profil utilisateur).
      2. Nettoie les variables d'environnement sensibles (clés API, tokens, chemins personnalisés).
      3. Définit temporairement WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS="--remote-debugging-port=<Port>"
         puis restaure immédiatement l'environnement du shell appelant.
      4. Lance dist\SmartPlanner\SmartPlanner.exe et vérifie la disponibilité de CDP sur 127.0.0.1:<Port>.

.PARAMETER Port
    Port TCP local pour CDP (par défaut : 9222).

.PARAMETER SandboxDir
    Dossier racine du sandbox LOCALAPPDATA (par défaut : dossier temporaire unique dans %TEMP%).

.PARAMETER WaitForCdpSeconds
    Délai maximum d'attente (secondes) pour que http://127.0.0.1:<Port>/json/version réponde (défaut : 15).

.PARAMETER Detach
    Rends la main dès que CDP est prêt (utile pour enchaîner avec Playwright / agent-browser).

.PARAMETER KeepSandbox
    Conserve le dossier sandbox LOCALAPPDATA après la fermeture de SmartPlanner.exe.

.EXAMPLE
    # Session QA interactive (bloque jusqu'à fermeture de la fenêtre)
    .\scripts\qa_launch_cdp.ps1

.EXAMPLE
    # Lancement détaché pour attacher Playwright / agent-browser sur http://127.0.0.1:9222
    .\scripts\qa_launch_cdp.ps1 -Port 9222 -Detach -KeepSandbox
    # Playwright : p.chromium.connect_over_cdp("http://127.0.0.1:9222")
    # agent-browser : agent-browser --cdp 9222 snapshot
#>
[CmdletBinding()]
param(
    [ValidateRange(1024, 65535)]
    [int]$Port = 9222,

    [string]$SandboxDir = "",

    [ValidateRange(1, 60)]
    [int]$WaitForCdpSeconds = 15,

    [switch]$Detach,

    [switch]$KeepSandbox
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $PSScriptRoot
$DistDir = Join-Path $RepoRoot "dist\SmartPlanner"
$ExePath = Join-Path $DistDir "SmartPlanner.exe"

if (-not (Test-Path -LiteralPath $ExePath -PathType Leaf)) {
    throw "Binaire packagé introuvable : $ExePath. Lancez d'abord `python build.py`."
}

$CreatedTempSandbox = $false
if ([string]::IsNullOrWhiteSpace($SandboxDir)) {
    $Stamp = Get-Date -Format "yyyyMMdd-HHmmss"
    $SandboxDir = Join-Path ([System.IO.Path]::GetTempPath()) "SmartPlanner-QA-CDP-$Stamp-$PID"
    $CreatedTempSandbox = $true
}

New-Item -ItemType Directory -Path $SandboxDir -Force | Out-Null
$ResolvedSandbox = (Resolve-Path -LiteralPath $SandboxDir).Path

$SensitiveEnvVars = @(
    "SMARTPLANNER_DATA_DIR",
    "SMARTPLANNER_PROFILE",
    "GEMINI_API_KEY",
    "DEFAULT_GEMINI_API_KEY",
    "SMARTPLANNER_AI_PROXY_URL",
    "SMARTPLANNER_TASKS_API_TOKEN",
    "TASKS_API_TOKEN",
    "PROMPTS_API_URL",
    "PROMPTS_API_TOKEN",
    "SMARTPLANNER_UPDATE_MANIFEST_URL",
    "LOCALAPPDATA",
    "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"
)

$SavedEnv = @{}
foreach ($Name in $SensitiveEnvVars) {
    $SavedEnv[$Name] = [Environment]::GetEnvironmentVariable($Name, "Process")
}

$Proc = $null
try {
    foreach ($Name in $SensitiveEnvVars) {
        [Environment]::SetEnvironmentVariable($Name, $null, "Process")
    }

    [Environment]::SetEnvironmentVariable("LOCALAPPDATA", $ResolvedSandbox, "Process")
    [Environment]::SetEnvironmentVariable(
        "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS",
        "--remote-debugging-port=$Port",
        "Process"
    )

    Write-Host "[QA-CDP] Lancement sandboxé : $ExePath"
    Write-Host "[QA-CDP] LOCALAPPDATA       : $ResolvedSandbox"
    Write-Host "[QA-CDP] Endpoint CDP       : http://127.0.0.1:$Port"

    $Proc = Start-Process -FilePath $ExePath -WorkingDirectory $DistDir -PassThru
}
finally {
    # Restaure immédiatement l'environnement du shell appelant (aucun port de debug résiduel).
    foreach ($Name in $SensitiveEnvVars) {
        [Environment]::SetEnvironmentVariable($Name, $SavedEnv[$Name], "Process")
    }
}

$CdpVersionUrl = "http://127.0.0.1:$Port/json/version"
$Deadline = (Get-Date).AddSeconds($WaitForCdpSeconds)
$CdpInfo = $null

while ((Get-Date) -lt $Deadline) {
    if ($Proc.HasExited) {
        throw "SmartPlanner.exe s'est fermé prématurément (code=$($Proc.ExitCode))."
    }
    try {
        $CdpInfo = Invoke-RestMethod -Uri $CdpVersionUrl -TimeoutSec 2
        if ($CdpInfo) {
            break
        }
    }
    catch {
        Start-Sleep -Milliseconds 300
    }
}

if ($CdpInfo) {
    Write-Host "[QA-CDP] Prêt (PID=$($Proc.Id)) — Browser: $($CdpInfo.Browser)"
    Write-Host "[QA-CDP] WebSocket: $($CdpInfo.webSocketDebuggerUrl)"
}
else {
    Write-Warning "[QA-CDP] PID=$($Proc.Id) démarré, mais CDP n'a pas encore répondu sur $CdpVersionUrl après ${WaitForCdpSeconds}s."
}

if ($Detach) {
    return
}

try {
    Write-Host "[QA-CDP] En attente de fermeture de SmartPlanner.exe (Ctrl+C pour quitter)..."
    Wait-Process -Id $Proc.Id
}
finally {
    if (-not $KeepSandbox -and $CreatedTempSandbox -and (Test-Path -LiteralPath $ResolvedSandbox)) {
        Remove-Item -LiteralPath $ResolvedSandbox -Recurse -Force -ErrorAction SilentlyContinue
        Write-Host "[QA-CDP] Sandbox nettoyé : $ResolvedSandbox"
    }
}
