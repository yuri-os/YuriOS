; The Windows installer (SPEC §45.9). Built by packaging\windows\build.py, which
; passes the staged program folder and the version:
;
;   ISCC /DVersion=0.2.0 /DAppDir=...\app-0.2.0 /DIcon=...\YuriOS.ico
;        /DOutDir=...\dist /DOutName=YuriOS-0.2.0-windows-x64-setup yurios.iss
;
; Per user, no administrator: everything goes under %LOCALAPPDATA%\Programs\YuriOS.
; Each version is a folder of its own, app-<version>, and `current` is a
; junction to the one in use: the Start menu entry, the login entry and the
; `yurios` command all go through it, so an update (`yurios update`) or a
; newer installer switches every one of them by re-pointing one link. Her data
; is %APPDATA%\YuriOS, which only the uninstaller's own question can delete.

#ifndef Version
  #error Pass /DVersion=<version>
#endif
#ifndef AppDir
  #error Pass /DAppDir=<the staged app-<version> folder>
#endif
#ifndef Icon
  #error Pass /DIcon=<YuriOS.ico>
#endif
#ifndef OutDir
  #define OutDir "dist"
#endif
#ifndef OutName
  #define OutName "YuriOS-" + Version + "-windows-x64-setup"
#endif

#define AppUserModelID "YuriOS.YuriOS"
; Every entry outside goes through `current` (SPEC §45.9)...
#define Pythonw "{app}\current\python\pythonw.exe"
; ...but Setup and Uninstall run under RedirectionGuard, which refuses to follow
; a junction a non-administrator made, in them and in what they start: inside
; them, a version folder itself, never the link.
#define SetupPython "{app}\app-" + Version + "\python\python.exe"

[Setup]
; Never change AppId: it is how a newer installer finds this one.
AppId={{6F0E4C3B-2D7A-4E8B-9C1F-5A3D8B7E2F14}
AppName=YuriOS
AppVersion={#Version}
AppVerName=YuriOS {#Version}
AppPublisher=YuriOS
AppPublisherURL=https://github.com/yuri-os/YuriOS
AppSupportURL=https://github.com/yuri-os/YuriOS/issues
DefaultDirName={autopf}\YuriOS
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableReadyPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.19041
OutputDir={#OutDir}
OutputBaseFilename={#OutName}
SetupIconFile={#Icon}
UninstallDisplayIcon={app}\YuriOS.ico
UninstallDisplayName=YuriOS
Compression=lzma2/normal
SolidCompression=yes
LZMANumBlockThreads=8
WizardStyle=modern
#ifdef WizardSide
WizardImageFile={#WizardSide}
WizardSmallImageFile={#WizardSmall}
#endif
ChangesEnvironment=yes
CloseApplications=no
RestartApplications=no
; The boxes show what is set on this computer now, never what an earlier Setup
; was told: `yurios autostart` or Windows' own settings may have changed it since.
UsePreviousTasks=no

[Tasks]
; One choice, off for a new install. Where the login entry is already there its
; box starts ticked, and unticking it removes the entry. An entry switched off in
; Windows' own settings, or one that isn't ours, gets no box and is left alone.
#define AutostartText "Start YuriOS when I sign in (she opens nothing; the tray icon shows she is there)"
Name: "autostart"; Description: "{#AutostartText}"; Flags: unchecked; Check: LoginEntryIs('off')
Name: "keepautostart"; Description: "{#AutostartText}"; Check: LoginEntryIs('on')
Name: "desktopicon"; Description: "Put a YuriOS shortcut on the desktop"; Flags: unchecked

[Files]
Source: "{#AppDir}\*"; DestDir: "{app}\app-{#Version}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#Icon}"; DestDir: "{app}"; DestName: "YuriOS.ico"; Flags: ignoreversion
Source: "yurios.cmd"; DestDir: "{app}\bin"; Flags: ignoreversion

[Icons]
Name: "{userprograms}\YuriOS"; Filename: "{#Pythonw}"; Parameters: "-X utf8 -m yurios open"; WorkingDir: "{app}"; IconFilename: "{app}\YuriOS.ico"; Comment: "Open YuriOS"; AppUserModelID: "{#AppUserModelID}"
Name: "{userdesktop}\YuriOS"; Filename: "{#Pythonw}"; Parameters: "-X utf8 -m yurios open"; WorkingDir: "{app}"; IconFilename: "{app}\YuriOS.ico"; Comment: "Open YuriOS"; AppUserModelID: "{#AppUserModelID}"; Tasks: desktopicon

[Registry]
; `yurios` in every new terminal.
Root: HKCU; Subkey: "Environment"; ValueType: expandsz; ValueName: "Path"; ValueData: "{olddata};{app}\bin"; Check: NeedsAddPath(ExpandConstant('{app}\bin'))

[Run]
; `current` first, for everything outside Setup that goes through it. [Run]
; comes before ssPostInstall, so the link is made here rather than there.
Filename: "{#SetupPython}"; Parameters: "-X utf8 -m yurios --version"; Flags: runhidden waituntilterminated; BeforeInstall: LinkCurrent
Filename: "{#SetupPython}"; Parameters: "-X utf8 -m yurios autostart on"; Flags: runhidden waituntilterminated; Tasks: autostart; Check: LoginEntryIs('off')
Filename: "{#SetupPython}"; Parameters: "-X utf8 -m yurios autostart off"; Flags: runhidden waituntilterminated; Tasks: not keepautostart; Check: LoginEntryIs('on')
; Through Explorer and her Start menu entry, not as Setup's child: what Setup
; starts inherits its RedirectionGuard, and her house runs on for days.
Filename: "{win}\explorer.exe"; Parameters: """{userprograms}\YuriOS.lnk"""; Description: "Open YuriOS now"; Flags: postinstall nowait skipifsilent

[UninstallDelete]
; Versions an update added after this installer ran, and what Python compiled.
Type: filesandordirs; Name: "{app}\app-*"
Type: dirifempty; Name: "{app}\bin"
Type: dirifempty; Name: "{app}"

[Code]
var
  LoginEntry: String;

{ The login entry as Setup found it, by the same rule as `login_state` in
  yurios/winsetup.py. Read once, before any page: [Run] changes the answer. }
function ReadLoginEntry(): String;
var
  Command: String;
  Approved: AnsiString;
begin
  Result := 'off';
  if not RegQueryStringValue(HKEY_CURRENT_USER,
      'Software\Microsoft\Windows\CurrentVersion\Run', 'YuriOS', Command) then
    exit;
  Result := 'on';
  if Pos('-m yurios start', Command) = 0 then
    Result := 'foreign'
  else if RegQueryBinaryValue(HKEY_CURRENT_USER,
      'Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run',
      'YuriOS', Approved) then
    if Length(Approved) > 0 then
      if Ord(Approved[1]) mod 2 = 1 then
        Result := 'switched-off';
end;

function InitializeSetup(): Boolean;
begin
  LoginEntry := ReadLoginEntry();
  Log('Login entry before Setup: ' + LoginEntry);
  Result := True;
end;

function LoginEntryIs(State: String): Boolean;
begin
  Result := LoginEntry = State;
end;

function NeedsAddPath(Folder: string): Boolean;
var
  Path: string;
begin
  if not RegQueryStringValue(HKEY_CURRENT_USER, 'Environment', 'Path', Path) then
    Path := '';
  Result := Pos(';' + Uppercase(Folder) + ';', ';' + Uppercase(Path) + ';') = 0;
end;

procedure RemovePath(Folder: string);
var
  Path: string;
  At: Integer;
begin
  if not RegQueryStringValue(HKEY_CURRENT_USER, 'Environment', 'Path', Path) then
    exit;
  Path := ';' + Path + ';';
  At := Pos(';' + Uppercase(Folder) + ';', Uppercase(Path));
  if At = 0 then
    exit;
  Delete(Path, At, Length(Folder) + 1);
  Path := Copy(Path, 2, Length(Path) - 2);
  RegWriteExpandStringValue(HKEY_CURRENT_USER, 'Environment', 'Path', Path);
end;

{ An installed version's own interpreter, found by name rather than through
  `current` (see SetupPython above). Any version can stop her or switch off
  her login entry: both act on her data folder, not on the program. '' when no
  version is installed. }
function InstalledPython(): String;
var
  Found: TFindRec;
  Candidate: String;
begin
  Result := '';
  if FindFirst(ExpandConstant('{app}\app-*'), Found) then
  try
    repeat
      Candidate := ExpandConstant('{app}\') + Found.Name + '\python\python.exe';
      if FileExists(Candidate) then
        Result := Candidate;
    until not FindNext(Found);
  finally
    FindClose(Found);
  end;
end;

procedure RunYuriOS(Arguments: String);
var
  Python: String;
  Code: Integer;
begin
  Python := InstalledPython();
  if Python <> '' then
    if not Exec(Python, '-X utf8 -m yurios ' + Arguments, '', SW_HIDE,
                ewWaitUntilTerminated, Code) then
      Log('Could not run yurios ' + Arguments + ': ' + SysErrorMessage(Code))
    else
      Log('yurios ' + Arguments + ' exited ' + IntToStr(Code));
end;

{ Stop her before anything is replaced: a reinstall of the same version
  writes into the folder she runs from. }
function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  RunYuriOS('stop');
end;

{ `current` is a junction (no administrator needed, unlike a symbolic link).
  RemoveDir on a junction removes the link, never what it points at. }
procedure PointCurrentAt(Target: string);
var
  Code: Integer;
begin
  RemoveDir(ExpandConstant('{app}\current'));
  if not Exec(ExpandConstant('{cmd}'),
              '/c mklink /J "' + ExpandConstant('{app}\current') + '" "' + Target + '"',
              '', SW_HIDE, ewWaitUntilTerminated, Code) or (Code <> 0) then
    RaiseException('Could not link ' + ExpandConstant('{app}\current') + ' to ' + Target);
end;

procedure LinkCurrent;
begin
  PointCurrentAt(ExpandConstant('{app}\app-{#Version}'));
end;

var
  KeptSizes: String;

{ Ask before the bundled interpreter goes away. A damaged installation
  must still be removable, and the silent path never asks about data. }
function DataEstimate(): String;
var
  Python, Script: String;
  Output: TExecOutput;
  Code: Integer;
begin
  Result := 'Storage estimate unavailable.';
  Python := InstalledPython();
  if Python = '' then exit;
  Script := 'from yurios import paths, firstrun; root = paths.platform_data_dir(); ' +
            'firstrun.environment(root); from yurios.storage import retained; print(retained(root))';
  try
    if ExecAndCaptureOutput(Python, '-X utf8 -c "' + Script + '"', '', SW_HIDE,
                            ewWaitUntilTerminated, Code, Output) then
      if (Code = 0) and (not Output.Error) and (GetArrayLength(Output.StdOut) = 1) then
        Result := Output.StdOut[0];
  except
    Log(GetExceptionMessage);
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Data: string;
begin
  if CurUninstallStep = usUninstall then
  begin
    { Here and not in [UninstallRun], which runs after this step: she is
      stopped before the link comes down and before any file is deleted (a
      running program's files can't be). }
    RunYuriOS('stop');
    RunYuriOS('autostart off');
    if not UninstallSilent then KeptSizes := DataEstimate();
    { The link goes next, so nothing deletes through it. }
    RemoveDir(ExpandConstant('{app}\current'));
  end;
  if CurUninstallStep = usPostUninstall then
  begin
    RemovePath(ExpandConstant('{app}\bin'));
    Data := ExpandConstant('{userappdata}\YuriOS');
    if DirExists(Data) and not UninstallSilent then
      if MsgBox('YuriOS is removed.' + #13#10#13#10 +
                'Her data is still in ' + Data + ': her memories, your conversations, ' +
                'characters, settings and downloaded models. Installing YuriOS again ' +
                'picks up where she left off.' + #13#10#13#10 + KeptSizes + #13#10#13#10 +
                'Choose No to keep your data. Other folders stay on this computer.' + #13#10 +
                'Delete her data too? This cannot be undone.',
                mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
        DelTree(Data, True, True, True);
  end;
end;
