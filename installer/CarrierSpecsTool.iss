#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif

[Setup]
AppId={{7C3A8D9A-4195-4A99-94F3-3C2C5F03A9D2}
AppName=Carrier Specs Converter
AppVersion={#AppVersion}
DefaultDirName={localappdata}\Programs\CarrierSpecsTool
DefaultGroupName=Carrier Specs Converter
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64
ArchitecturesInstallIn64BitMode=x64
OutputDir=..\build\installer
OutputBaseFilename=CarrierSpecsTool-Setup-x64
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayName=Carrier Specs Converter

[Languages]
Name: "korean"; MessagesFile: "compiler:Languages\Korean.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional shortcuts:"; Flags: unchecked

[Files]
Source: "..\build\dist\CarrierSpecsTool\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{userprograms}\Carrier Specs Converter"; Filename: "{app}\CarrierSpecsTool.exe"
Name: "{userdesktop}\Carrier Specs Converter"; Filename: "{app}\CarrierSpecsTool.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\CarrierSpecsTool.exe"; Description: "Launch Carrier Specs Converter"; Flags: postinstall nowait skipifsilent
