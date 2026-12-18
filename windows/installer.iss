[Setup]
AppName=Kestrel Desk
AppVersion=1.0.2
DefaultDirName={localappdata}\KestrelDesk
DefaultGroupName=Kestrel Desk
OutputDir=Output
OutputBaseFilename=KestrelDeskSetup
Compression=lzma2
SolidCompression=yes
PrivilegesRequired=lowest

[Files]
Source: "..\dist\KestrelDesk\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\Kestrel Desk"; Filename: "{app}\KestrelDesk.exe"
Name: "{userstartup}\Kestrel Desk"; Filename: "{app}\KestrelDesk.exe"; Tasks: startup

[Tasks]
Name: "startup"; Description: "Start Kestrel Desk automatically when Windows starts"; Flags: checkedonce

[Run]
Filename: "{app}\KestrelDesk.exe"; Description: "Launch Kestrel Desk"; Flags: nowait postinstall skipifsilent
