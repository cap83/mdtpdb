; All-users MDTPDB installer: Program Files + ProgramData + Windows service.
; Build with packaging\windows\build_installer.ps1.

#define MyAppName "MDTPDB"
#define MyAppVersion "0.0.4"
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
LicenseFile=..\..\LICENSE
SetupLogging=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Files]
Source: "..\..\dist\mdtpdb\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "nssm.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\config\server.yaml"; DestDir: "{commonappdata}\MDTPDB"; Flags: onlyifdoesntexist
Source: "..\..\config\catalog_template.duckdb"; DestDir: "{commonappdata}\MDTPDB\config"; Flags: ignoreversion
Source: "..\..\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\NOTICE"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\THIRD_PARTY_NOTICES.md"; DestDir: "{app}"; Flags: ignoreversion

[Dirs]
Name: "{commonappdata}\MDTPDB\data"
Name: "{commonappdata}\MDTPDB\config"
Name: "{commonappdata}\MDTPDB\logs"

[Icons]
Name: "{commonprograms}\MDTPDB\MDTPDB data folder"; Filename: "{commonappdata}\MDTPDB\data"
Name: "{commonprograms}\MDTPDB\Services"; Filename: "{sys}\services.msc"
Name: "{commonprograms}\MDTPDB\Uninstall MDTPDB"; Filename: "{uninstallexe}"

[Code]
var
  PortsPage: TInputQueryWizardPage;
  PgPort, FlightPort: Integer;

function GetParamValue(const Name: String): String;
var
  I: Integer;
  Param: String;
begin
  Result := '';
  for I := 1 to ParamCount do
  begin
    Param := ParamStr(I);
    if Pos(Name + '=', Param) = 1 then
    begin
      Result := Copy(Param, Length(Name) + 2, Length(Param));
      Exit;
    end;
  end;
end;

procedure ReadConfigPorts(const ConfigPath: String);
var
  Lines: TArrayOfString;
  I: Integer;
  Line: String;
begin
  if not FileExists(ConfigPath) then
    Exit;
  if not LoadStringsFromFile(ConfigPath, Lines) then
    Exit;

  for I := 0 to GetArrayLength(Lines) - 1 do
  begin
    Line := Trim(Lines[I]);
    if Pos('pg_port:', Line) = 1 then
      PgPort := StrToIntDef(
        Trim(Copy(Line, Length('pg_port:') + 1, Length(Line))),
        PgPort)
    else if Pos('flight_port:', Line) = 1 then
      FlightPort := StrToIntDef(
        Trim(Copy(Line, Length('flight_port:') + 1, Length(Line))),
        FlightPort);
  end;
end;

procedure UpdateConfigPorts(const ConfigPath: String);
var
  Lines: TArrayOfString;
  I: Integer;
  Line: String;
  FoundPg, FoundFlight: Boolean;
begin
  if not FileExists(ConfigPath) then
  begin
    if not CopyFile(ExpandConstant('{app}\_internal\config\server.yaml'),
                    ConfigPath, False) then
    begin
      MsgBox('MDTPDB config file was not found: ' + ConfigPath,
             mbError, MB_OK);
      Exit;
    end;
  end;

  if not LoadStringsFromFile(ConfigPath, Lines) then
  begin
    MsgBox('Cannot read MDTPDB config: ' + ConfigPath, mbError, MB_OK);
    Exit;
  end;

  FoundPg := False;
  FoundFlight := False;
  for I := 0 to GetArrayLength(Lines) - 1 do
  begin
    Line := Trim(Lines[I]);
    if Pos('pg_port:', Line) = 1 then
    begin
      Lines[I] := 'pg_port: ' + IntToStr(PgPort);
      FoundPg := True;
    end
    else if Pos('flight_port:', Line) = 1 then
    begin
      Lines[I] := 'flight_port: ' + IntToStr(FlightPort);
      FoundFlight := True;
    end;
  end;

  if not FoundPg then
  begin
    SetArrayLength(Lines, GetArrayLength(Lines) + 1);
    Lines[GetArrayLength(Lines) - 1] := 'pg_port: ' + IntToStr(PgPort);
  end;
  if not FoundFlight then
  begin
    SetArrayLength(Lines, GetArrayLength(Lines) + 1);
    Lines[GetArrayLength(Lines) - 1] := 'flight_port: ' + IntToStr(FlightPort);
  end;

  if not SaveStringsToFile(ConfigPath, Lines, False) then
    MsgBox('Cannot write MDTPDB config: ' + ConfigPath, mbError, MB_OK);
end;

procedure RunNetsh(const Params: String);
var
  ResultCode: Integer;
begin
  Exec(ExpandConstant('{sys}\netsh.exe'), Params, '', SW_HIDE,
       ewWaitUntilTerminated, ResultCode);
end;

procedure RemoveFirewallRules;
begin
  RunNetsh('advfirewall firewall delete rule name="MDTPDB PostgreSQL"');
  RunNetsh('advfirewall firewall delete rule name="MDTPDB Flight"');
end;

procedure AddFirewallRules;
var
  ResultCode: Integer;
  Failed: Boolean;
begin
  RemoveFirewallRules;
  Failed := False;

  if not Exec(ExpandConstant('{sys}\netsh.exe'),
       'advfirewall firewall add rule name="MDTPDB PostgreSQL" ' +
       'dir=in action=allow protocol=TCP localport=' + IntToStr(PgPort),
       '', SW_HIDE, ewWaitUntilTerminated, ResultCode) or (ResultCode <> 0) then
    Failed := True;

  if not Exec(ExpandConstant('{sys}\netsh.exe'),
       'advfirewall firewall add rule name="MDTPDB Flight" ' +
       'dir=in action=allow protocol=TCP localport=' + IntToStr(FlightPort),
       '', SW_HIDE, ewWaitUntilTerminated, ResultCode) or (ResultCode <> 0) then
    Failed := True;

  if Failed then
    MsgBox('The Windows Firewall rules could not be created. ' +
           'Add inbound TCP rules for ports ' + IntToStr(PgPort) + ' and ' +
           IntToStr(FlightPort) + ' manually if remote access is needed.',
           mbInformation, MB_OK);
end;

function RunNssm(const Params: String): Integer;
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

procedure InitializeWizard;
var
  Value: String;
  ConfigPath: String;
begin
  PgPort := 5432;
  FlightPort := 8815;

  ConfigPath := ExpandConstant('{commonappdata}\MDTPDB\server.yaml');
  ReadConfigPorts(ConfigPath);

  Value := GetParamValue('/PGPORT');
  if Value <> '' then
    PgPort := StrToIntDef(Value, PgPort);
  Value := GetParamValue('/FLIGHTPORT');
  if Value <> '' then
    FlightPort := StrToIntDef(Value, FlightPort);

  PortsPage := CreateInputQueryPage(
    wpSelectDir,
    'Server ports',
    'Which ports should MDTPDB listen on?',
    'The installer updates server.yaml and opens these TCP ports in Windows Firewall.'
  );
  PortsPage.Add('PostgreSQL port:', False);
  PortsPage.Add('Flight port:', False);
  PortsPage.Values[0] := IntToStr(PgPort);
  PortsPage.Values[1] := IntToStr(FlightPort);
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  Pg, Flight: Integer;
begin
  Result := True;
  if CurPageID <> PortsPage.ID then
    Exit;

  Pg := StrToIntDef(Trim(PortsPage.Values[0]), -1);
  Flight := StrToIntDef(Trim(PortsPage.Values[1]), -1);

  if (Pg < 1) or (Pg > 65535) then
  begin
    MsgBox('PostgreSQL port must be between 1 and 65535.', mbError, MB_OK);
    Result := False;
    Exit;
  end;

  if (Flight < 1) or (Flight > 65535) then
  begin
    MsgBox('Flight port must be between 1 and 65535.', mbError, MB_OK);
    Result := False;
    Exit;
  end;

  if Pg = Flight then
  begin
    MsgBox('PostgreSQL and Flight ports must be different.', mbError, MB_OK);
    Result := False;
    Exit;
  end;

  PgPort := Pg;
  FlightPort := Flight;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  StopOldService;
  Result := '';
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Code: Integer;
  AppPath, ConfigPath, DataDir, LogPath: String;
begin
  if CurStep = ssPostInstall then
  begin
    AppPath := ExpandConstant('{app}\{#MyAppExeName}');
    ConfigPath := ExpandConstant('{commonappdata}\MDTPDB\server.yaml');
    DataDir := ExpandConstant('{commonappdata}\MDTPDB');
    LogPath := ExpandConstant('{commonappdata}\MDTPDB\logs\service.log');

    UpdateConfigPorts(ConfigPath);
    AddFirewallRules;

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
             'Check that ports ' + IntToStr(PgPort) + '/' +
             IntToStr(FlightPort) + ' are free; see ' + LogPath + '.',
             mbInformation, MB_OK);
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then
  begin
    StopOldService;
    RemoveFirewallRules;
  end;
end;
