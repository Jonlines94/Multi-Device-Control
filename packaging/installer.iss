; Inno Setup script - Streaming Device Fleet Controller
; Built by .github/workflows/release.yml:  iscc /DMyAppVersion=0.14.0 packaging\installer.iss
;
; * Per-user install (no administrator prompt), so the in-app updater can run it silently.
; * Program files: %LOCALAPPDATA%\Programs\StreamingDeviceFleetController
; * Data, pairings, logs: %LOCALAPPDATA%\AppleTVFleetController  (never touched by install, update or uninstall)
; * In-app update runs:  Setup.exe /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CLOSEAPPLICATIONS /RELAUNCH

#define MyAppName "Streaming Device Fleet Controller"
#define MyAppExe "StreamingDeviceFleetController.exe"
#ifndef MyAppVersion
  #define MyAppVersion "0.0.0"
#endif

[Setup]
; Never change AppId: it is how an update finds the existing installation.
AppId={{8F3C2A9E-5B1D-4E7A-9C62-1D4F7B2E9A31}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher=Lines Dev Ltd
AppPublisherURL=https://linesdevltd.co.uk
DefaultDirName={localappdata}\Programs\StreamingDeviceFleetController
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
DisableDirPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=StreamingDeviceFleetController-Setup-{#MyAppVersion}
SetupIconFile=..\app\static\brand\lines-dev.ico
UninstallDisplayIcon={app}\{#MyAppExe}
UninstallDisplayName={#MyAppName}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=force
RestartApplications=no
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"

[InstallDelete]
; Remove the previous build's library folder so files dropped in a new version do not linger.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\dist\StreamingDeviceFleetController\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExe}"
Name: "{group}\{#MyAppName} (demo mode)"; Filename: "{app}\{#MyAppExe}"; Parameters: "--demo"
Name: "{userdesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExe}"; Tasks: desktopicon

[Run]
; Normal install: offer to start. In-app update (/RELAUNCH): start again; the open browser tab reloads itself.
Filename: "{app}\{#MyAppExe}"; Description: "Start {#MyAppName}"; Flags: nowait postinstall skipifsilent
Filename: "{app}\{#MyAppExe}"; Parameters: "--no-browser"; Flags: nowait; Check: IsRelaunch

[Code]
function IsRelaunch: Boolean;
begin
  Result := Pos('/RELAUNCH', UpperCase(GetCmdTail)) > 0;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
begin
  { The app stops itself before an in-app update; this also covers a manual install while it is running. }
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM {#MyAppExe}', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Sleep(800);
  Result := '';
end;
