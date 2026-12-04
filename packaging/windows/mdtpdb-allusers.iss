; All-users MDTPDB installer: Program Files + ProgramData + Windows service.
; Build with packaging\windows\build_installer.ps1.

#define MyAppName "MDTPDB"
#define MyAppVersion "0.1.0"
#define MyAppExeName "mdtpdb.exe"
#define ServiceName "MDTPDB"

[Setup]
AppId={{4C2E8F31-7A6D-4B1E-9E2A-6D4F1B8C3A72}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher=MDTPDB
DefaultDirName={autopf}\MDTPDB
DefaultGroupName=MDTPDB
DisableProgramGroupPage=yes
PrivilegesRequired=admin
OutputDir=..\..\dist\installer
OutputBaseFilename=MDTPDB-AllUsers-Setup-{#MyAppVersion}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayIcon={app}\{#MyAppExeName}
SetupLogging=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Files]
Source: "..\..\dist\mdtpdb\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "nssm.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\config\server.yaml"; DestDir: "{commonappdata}\MDTPDB"; Flags: onlyifdoesntexist
Source: "..\..\config\catalog_template.duckdb"; DestDir: "{commonappdata}\MDTPDB\config"; Flags: ignoreversion
Source: "..\..\README.md"; DestDir: "{app}"; Flags: ignoreversion

[Dirs]
Name: "{commonappdata}\MDTPDB\data"
Name: "{commonappdata}\MDTPDB\config"
Name: "{commonappdata}\MDTPDB\logs"

[Icons]
Name: "{commonprograms}\MDTPDB\MDTPDB data folder"; Filename: "{commonappdata}\MDTPDB\data"
Name: "{commonprograms}\MDTPDB\Services"; Filename: "{sys}\services.msc"
Name: "{commonprograms}\MDTPDB\Uninstall MDTPDB"; Filename: "{uninstallexe}"

[Code]
function RunNssm(Params: String): Integer;
var
  ResultCode: Integer;
begin
  if not Exec(ExpandConstant('{app}\nssm.exe'), Params, '', SW_HIDE,
              ewWaitUntilTerminated, ResultCode) then
    ResultCode := -1;
  Result := ResultCode;
end;

procedure StopOldService;
begin
  RunNssm('stop {#ServiceName}');
  RunNssm('remove {#ServiceName} confirm');
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Code: Integer;
  AppPath, ConfigPath, DataDir, LogPath: String;
begin
  if CurStep = ssPostInstall then
  begin
    StopOldService;

    AppPath := ExpandConstant('{app}\{#MyAppExeName}');
    ConfigPath := ExpandConstant('{commonappdata}\MDTPDB\server.yaml');
    DataDir := ExpandConstant('{commonappdata}\MDTPDB');
    LogPath := ExpandConstant('{commonappdata}\MDTPDB\logs\service.log');

    Code := RunNssm('install {#ServiceName} "' + AppPath +
                    '" --config "' + ConfigPath + '"');
    if Code <> 0 then
    begin
      MsgBox('MDTPDB files were installed, but the service could not be ' +
             'created (nssm exit code ' + IntToStr(Code) + ').',
             mbError, MB_OK);
      Exit;
    end;

    RunNssm('set {#ServiceName} AppDirectory "' + DataDir + '"');
    RunNssm('set {#ServiceName} Start SERVICE_AUTO_START');
    RunNssm('set {#ServiceName} AppStdout "' + LogPath + '"');
    RunNssm('set {#ServiceName} AppStderr "' + LogPath + '"');

    Code := RunNssm('start {#ServiceName}');
    if Code <> 0 then
      MsgBox('The MDTPDB service was installed but did not start. ' +
             'Check that ports 5432/8815 are free; see ' + LogPath + '.',
             mbInformation, MB_OK);
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then
    StopOldService;
end;
