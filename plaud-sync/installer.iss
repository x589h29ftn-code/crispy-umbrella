; Installer voor één gebruiker; er zijn geen beheerdersrechten nodig.
[Setup]
AppId={{6E0B7E0A-7B8C-4E0B-9C7D-5D1E4B6E2A31}
AppName=Plaud Sync
AppVersion=0.2.2
DefaultDirName={localappdata}\Programs\Plaud Sync
DisableProgramGroupPage=yes
DisableDirPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=dist
OutputBaseFilename=PlaudSync-setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\PlaudSync.exe

[Files]
Source: "dist\PlaudSync\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"

[Icons]
Name: "{autoprograms}\Plaud Sync"; Filename: "{app}\PlaudSync.exe"
Name: "{autodesktop}\Plaud Sync"; Filename: "{app}\PlaudSync.exe"

[Run]
Filename: "{app}\PlaudSync.exe"; Description: "Plaud Sync starten"; Flags: postinstall nowait skipifsilent
