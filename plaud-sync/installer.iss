; Installer voor één gebruiker; er zijn geen beheerdersrechten nodig.
[Setup]
AppId={{6E0B7E0A-7B8C-4E0B-9C7D-5D1E4B6E2A31}
AppName=Naslag
AppMutex=PlaudSync-programma
AppVersion=0.11.0
DefaultDirName={localappdata}\Programs\Naslag
DisableProgramGroupPage=yes
DisableDirPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=dist
OutputBaseFilename=Naslag-setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\Naslag.exe

[Files]
Source: "dist\Naslag\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"
; Het programma heette eerst Plaud Sync en daarna Syncer.
Type: files; Name: "{app}\PlaudSync.exe"
Type: files; Name: "{app}\Syncer.exe"
Type: files; Name: "{autoprograms}\Syncer.lnk"
Type: files; Name: "{autodesktop}\Syncer.lnk"
Type: files; Name: "{autoprograms}\Plaud Sync.lnk"
Type: files; Name: "{autodesktop}\Plaud Sync.lnk"

[Icons]
Name: "{autoprograms}\Naslag"; Filename: "{app}\Naslag.exe"
Name: "{autodesktop}\Naslag"; Filename: "{app}\Naslag.exe"

[Run]
Filename: "{app}\Naslag.exe"; Description: "Naslag starten"; Flags: postinstall nowait skipifsilent
