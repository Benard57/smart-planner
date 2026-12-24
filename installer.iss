; Script Inno Setup pour SmartPlanner (Windows)
; Les donnees/profils utilisateur dans %APPDATA%\SmartPlanner et %LOCALAPPDATA%\SmartPlanner
; ne sont jamais touchees ni supprimees lors d'une mise a jour ou desinstallation.

#ifndef MyAppVersion
  #define MyAppVersion "0.6.0-universal"
#endif

#define MyAppName "SmartPlanner"
#define MyAppPublisher "SmartPlanner"
#define MyAppExeName "SmartPlanner.exe"

[Setup]
AppId={{8F9E2B61-4C2D-4A78-9B3E-71A5F0D4C210}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\Programs\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=dist\installer
OutputBaseFilename=SmartPlanner-Setup-{#MyAppVersion}
SetupIconFile=assets\smartplanner.ico
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes

[Languages]
Name: "french"; MessagesFile: "compiler:Languages\French.isl"

[Tasks]
Name: "desktopicon"; Description: "Creer un raccourci sur le Bureau"; GroupDescription: "Raccourcis :"; Flags: unchecked

[Files]
; Binaires de l'application (PyInstaller onedir)
Source: "dist\SmartPlanner\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
; Script de mise a jour OTA embarque a cote de SmartPlanner.exe
Source: "updater\update.bat"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "Lancer {#MyAppName}"; Flags: nowait postinstall skipifsilent
