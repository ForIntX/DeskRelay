[Setup]
AppId=DeskRelay.Desktop
AppName=DeskRelay
AppVersion=2.0.0-beta1
DefaultDirName={localappdata}\Programs\DeskRelay
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableWelcomePage=yes
DisableFinishedPage=yes
UninstallDisplayIcon={app}\DeskRelay.exe
OutputDir=..\artifacts
OutputBaseFilename=DeskRelay-Windows-x64-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Files]
Source: "..\dist\DeskRelay\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{userprograms}\DeskRelay"; Filename: "{app}\DeskRelay.exe"

[Run]
Filename: "{app}\DeskRelay.exe"; Flags: nowait skipifsilent
