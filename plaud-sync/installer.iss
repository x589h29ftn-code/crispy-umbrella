; Installer voor één gebruiker; er zijn geen beheerdersrechten nodig.
[Setup]
AppId={{6E0B7E0A-7B8C-4E0B-9C7D-5D1E4B6E2A31}
AppName=Syncer
AppMutex=PlaudSync-programma
AppVersion=0.5.0
DefaultDirName={localappdata}\Programs\Syncer
DisableProgramGroupPage=yes
DisableDirPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=dist
OutputBaseFilename=Syncer-setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\Syncer.exe

[Files]
Source: "dist\Syncer\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"
; Het programma heette eerst Plaud Sync.
Type: files; Name: "{app}\PlaudSync.exe"
Type: files; Name: "{autoprograms}\Plaud Sync.lnk"
Type: files; Name: "{autodesktop}\Plaud Sync.lnk"

[Icons]
Name: "{autoprograms}\Syncer"; Filename: "{app}\Syncer.exe"
Name: "{autodesktop}\Syncer"; Filename: "{app}\Syncer.exe"

[Run]
Filename: "{app}\Syncer.exe"; Description: "Syncer starten"; Flags: postinstall nowait skipifsilent
