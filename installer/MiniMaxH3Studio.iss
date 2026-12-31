; MiniMax-H3 Studio Inno Setup installer script
; Build with: ISCC.exe MiniMaxH3Studio.iss
#define MyAppName "MiniMax-H3 Studio"
#define MyAppVersion "1.2.0"
#define MyAppPublisher "l613613l"
#define MyAppURL "https://github.com/l613613l/minimax-h3-studio"
#define MyAppExeName "MiniMax-H3 Studio.exe"
#define MyAppId "{8C3A2B7E-5F4D-4A9B-9C1E-7D2F6A4B3E10}"

[Setup]
AppId={{8C3A2B7E-5F4D-4A9B-9C1E-7D2F6A4B3E10}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
AppUpdatesURL={#MyAppURL}
VersionInfoVersion=1.2.0.0
VersionInfoDescription=MiniMax-H3 Studio Installer
VersionInfoCompany={#MyAppPublisher}
VersionInfoProductName={#MyAppName}
DefaultDirName={autopf}\MiniMax-H3 Studio
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist_installer
OutputBaseFilename=MiniMaxH3Studio-Setup-{#MyAppVersion}
SetupIconFile=..\assets\app.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName}
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
CloseApplications=yes
RestartApplications=no
DisableWelcomePage=no
InfoBeforeFile=PREREQUISITES.txt
InfoAfterFile=POSTINSTALL.txt

[Languages]
Name: "chinesesimplified"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: checkedonce

[Files]
Source: "..\MiniMax-H3 Studio.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\studio.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\requirements.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\docs\USAGE.md"; DestDir: "{app}\docs"; Flags: ignoreversion
Source: "..\assets\banner_raw.png"; DestDir: "{app}\assets"; Flags: ignoreversion
Source: "..\assets\art\art_banner.png"; DestDir: "{app}\assets\art"; Flags: ignoreversion
Source: "..\assets\art\art_garden.png"; DestDir: "{app}\assets\art"; Flags: ignoreversion
Source: "..\assets\art\art_meadow.png"; DestDir: "{app}\assets\art"; Flags: ignoreversion
Source: "..\assets\art\art_city.png"; DestDir: "{app}\assets\art"; Flags: ignoreversion
Source: "..\assets\app.ico"; DestDir: "{app}\assets"; Flags: ignoreversion
Source: "..\assets\banner_prompt.txt"; DestDir: "{app}\assets"; Flags: ignoreversion
Source: "..\assets\signing-thumbprint.txt"; DestDir: "{app}\assets"; Flags: ignoreversion
Source: "..\assets\studio-signing.cer"; DestDir: "{app}\assets"; Flags: ignoreversion
Source: "..\assets\trust-studio-cert.cmd"; DestDir: "{app}\assets"; Flags: ignoreversion
Source: "..\library\knowledge\*"; DestDir: "{app}\library\knowledge"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\samples\maple_leaf_demo.mp4"; DestDir: "{app}\samples"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; IconFilename: "{app}\assets\app.ico"
Name: "{autoprograms}\{#MyAppName} 使用说明"; Filename: "{app}\README.md"
Name: "{autoprograms}\卸载 {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; IconFilename: "{app}\assets\app.ico"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent

; 卸载时保留用户自行添加的角色包/知识库与 outputs 成片，不强制删除 library 或 outputs。

