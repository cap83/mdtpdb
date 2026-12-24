; Inno Setup script for the MDTPDB Windows installer.
; Build with packaging\windows\build_installer.ps1.

#define MyAppName "MDTPDB"
#define MyAppVersion "0.7.1"
#define MyAppPublisher "MDTPDB"
#define MyAppExeName "mdtpdb.exe"

[Setup]
AppId={{B6F8E5E4-3E0A-4B7A-9F6E-2B1C7D8E9F01}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\Programs\MDTPDB
DefaultGroupName=MDTPDB
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\..\dist\installer
OutputBaseFilename=MDTPDB-Setup-{#MyAppVersion}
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
Source: "..\..\config\server.yaml"; DestDir: "{app}\config"; Flags: ignoreversion
Source: "..\..\config\catalog_template.duckdb"; DestDir: "{app}\config"; Flags: ignoreversion
Source: "..\..\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\NOTICE"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\THIRD_PARTY_NOTICES.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\licenses\*"; DestDir: "{app}\licenses"; Flags: ignoreversion recursesubdirs createallsubdirs

[Dirs]
Name: "{app}\data"

[Icons]
Name: "{group}\MDTPDB Server"; Filename: "{app}\{#MyAppExeName}"; Parameters: "--config ""{app}\config\server.yaml"""; WorkingDir: "{app}"
Name: "{group}\MDTPDB data folder"; Filename: "{app}\data"
Name: "{group}\Uninstall MDTPDB"; Filename: "{uninstallexe}"

[Run]
Filename: "{app}\{#MyAppExeName}"; Parameters: "--config ""{app}\config\server.yaml"""; WorkingDir: "{app}"; Description: "Launch MDTPDB server"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; Keep user data (data\) and edited config on uninstall.
Type: filesandordirs; Name: "{app}\config\__pycache__"
