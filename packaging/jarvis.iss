; Jarvis installer (Inno Setup 6). Built by .github/workflows/package.yml, or by hand:
;   iscc /DBundleDir=..\dist\Jarvis /DAppVersion=1.0.0 packaging\jarvis.iss
; The bundle folder comes from packaging/build_bundle.py, which also runs the privacy check.
;
; Installs for the current user only (no admin prompt) into %LOCALAPPDATA%\Programs\Jarvis.
; After copying, install.ps1 sets up Python and Jarvis's packages with the bundled uv and downloads
; the free voice and the speech model. Upgrades keep config.toml, state, logs and models.

#ifndef BundleDir
  #define BundleDir "..\dist\Jarvis"
#endif
#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{6B0E2C1A-4F3D-4E8B-9C47-2A9D1F5E7B30}
AppName=Jarvis
AppVersion={#AppVersion}
AppVerName=Jarvis {#AppVersion}
AppPublisher=Jarvis
DefaultDirName={localappdata}\Programs\Jarvis
DisableProgramGroupPage=yes
DisableDirPage=auto
UsePreviousAppDir=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
WizardStyle=modern
SetupIconFile={#BundleDir}\jarvis.ico
UninstallDisplayIcon={app}\jarvis.ico
UninstallDisplayName=Jarvis
OutputBaseFilename=Jarvis-Setup-{#AppVersion}
Compression=lzma2/max
SolidCompression=yes
CloseApplications=no
LicenseFile={#BundleDir}\THIRD-PARTY-NOTICES.md

[Messages]
LicenseLabel3=Jarvis downloads and uses the parts below. Most are free for any use; the wake word and some voices are free for personal, non-commercial use only. Please read and accept to continue.

[InstallDelete]
; A new version replaces the program files completely, so nothing stale is left behind.
Type: filesandordirs; Name: "{app}\jarvis"

[Files]
Source: "{#BundleDir}\*"; DestDir: "{app}"; Excludes: "config.toml"; Flags: recursesubdirs ignoreversion
; Your settings survive upgrades: config.toml is only written on the first install.
Source: "{#BundleDir}\config.toml"; DestDir: "{app}"; Flags: onlyifdoesntexist uninsneveruninstall

[Icons]
Name: "{userprograms}\Jarvis"; Filename: "{app}\.venv\Scripts\pythonw.exe"; Parameters: "-m jarvis run"; WorkingDir: "{app}"; IconFilename: "{app}\jarvis.ico"; Comment: "Start Jarvis"
Name: "{userprograms}\Jarvis setup"; Filename: "{app}\.venv\Scripts\pythonw.exe"; Parameters: "-m jarvis setup"; WorkingDir: "{app}"; IconFilename: "{app}\jarvis.ico"; Comment: "Microphone, apps, voice and accounts"

[Run]
Filename: "{app}\.venv\Scripts\pythonw.exe"; Parameters: "-m jarvis setup"; WorkingDir: "{app}"; Description: "Set up Jarvis now (microphone, apps, voice, accounts)"; Flags: postinstall nowait skipifsilent; Check: JarvisReady and not SetupDone
Filename: "{app}\.venv\Scripts\pythonw.exe"; Parameters: "-m jarvis run"; WorkingDir: "{app}"; Description: "Start Jarvis now"; Flags: postinstall nowait skipifsilent; Check: JarvisReady and SetupDone

[UninstallRun]
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\uninstall.ps1"""; Flags: runhidden waituntilterminated; RunOnceId: "JarvisCleanup"

[UninstallDelete]
; Everything Jarvis made in its folder: Python, packages, models, your settings, recordings and logs.
Type: filesandordirs; Name: "{app}"
; What the tile keeps outside the folder: its own settings and its web view's data.
Type: filesandordirs; Name: "{localappdata}\Jarvis"
Type: filesandordirs; Name: "{localappdata}\dev.jarvis.tile"

[Code]
procedure StopRunningJarvis();
var
  ResultCode: Integer;
  Prefix: String;
begin
  Prefix := AddBackslash(ExpandConstant('{app}'));
  // The path goes inside a single-quoted PowerShell string: double any apostrophe (O'Brien).
  StringChangeEx(Prefix, '''', '''''', True);
  Exec('powershell.exe',
    '-NoProfile -ExecutionPolicy Bypass -Command "Get-Process -ErrorAction SilentlyContinue | ' +
    'Where-Object { $_.Path -and $_.Path.StartsWith(''' + Prefix + ''', [System.StringComparison]::OrdinalIgnoreCase) } | ' +
    'Stop-Process -Force -ErrorAction SilentlyContinue"',
    '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
end;

function JarvisReady(): Boolean;
begin
  // Only offer "Set up Jarvis now" when install.ps1 managed to set up Python.
  Result := FileExists(ExpandConstant('{app}\.venv\Scripts\pythonw.exe'));
end;

function SetupDone(): Boolean;
begin
  // An upgrade of an install that already went through the setup screen.
  Result := FileExists(ExpandConstant('{app}\state\setup.json'));
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  // An upgrade can't replace Python files a running Jarvis has open.
  if DirExists(ExpandConstant('{app}')) then
    StopRunningJarvis();
  Result := '';
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  ResultCode: Integer;
  Params: String;
begin
  if CurStep = ssPostInstall then
  begin
    WizardForm.StatusLabel.Caption := 'Setting up Python, Jarvis''s parts, the voice and the speech model (a few minutes)...';
    Params := '-NoProfile -ExecutionPolicy Bypass -File "' + ExpandConstant('{app}\install.ps1') + '"';
    if ExpandConstant('{param:skipmodels|0}') = '1' then
      Params := Params + ' -SkipModels';
    if not Exec('powershell.exe', Params, ExpandConstant('{app}'), SW_SHOWMINIMIZED, ewWaitUntilTerminated, ResultCode)
       or (ResultCode <> 0) then
    begin
      SuppressibleMsgBox('Jarvis''s files are in place, but setting up Python and its packages didn''t finish ' +
        '(usually no internet connection). Run the installer again to retry. Details are in ' +
        ExpandConstant('{app}\logs\install.log') + '.', mbError, MB_OK, IDOK);
    end;
  end;
end;
