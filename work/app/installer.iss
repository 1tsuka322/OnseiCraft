; OnseiCraft 安装包（Inno Setup 6）
;
; 从仓库根执行 .\work\app\build.ps1，构建便携版和安装包。
;
; 为什么默认装到 {autopf}（lowest 权限下 = %LOCALAPPDATA%\Programs）而不是 Program Files：
; 程序要在自己目录下写 work\runs、work\data（每次生成字幕都写），
; Program Files 不可写，装进去就得靠管理员权限运行，反而更差。
; 用户仍可在安装向导里改成任意目录（D:\OnseiCraft 之类）。

#define MyAppName "OnseiCraft"
#define MyAppVersion "0.1.4"
#define MyAppExeName "OnseiCraft.exe"
#define MyAppUserModelID "OnseiCraft.Studio"
#define MyAppIcon "onseicraft-wave.ico"
#ifndef BuildDir
  #define BuildDir "..\tmp\pydist\OnseiCraft"
#endif

[Setup]
AppId={{9E4C1A62-3F7B-4C8E-9D21-6A5B8E0F31C7}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher=OnseiCraft
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
OutputDir=..\tmp\installer
OutputBaseFilename=OnseiCraft-{#MyAppVersion}-Setup
SetupIconFile=studio\assets\{#MyAppIcon}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayIcon={app}\_internal\studio\assets\{#MyAppIcon}
ShowLanguageDialog=no
DisableDirPage=no

[Languages]
Name: "zh"; MessagesFile: "ChineseSimplified.isl"

[Tasks]
; 默认勾选：用户要的就是「装完桌面上有个图标，双击就能开」
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加任务"

[Files]
; PyInstaller 的输出同时包含程序本体和铺好的运行文件。
Source: "{#BuildDir}\*"; DestDir: "{app}"; Excludes: "work"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#BuildDir}\work\scripts\*"; DestDir: "{app}\work\scripts"; Excludes: "__pycache__,*.pyc,*.log,.bak*"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#BuildDir}\work\pipeline\*"; DestDir: "{app}\work\pipeline"; Excludes: "pipeline.local.json,__pycache__,*.pyc,*.log,.bak*"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#BuildDir}\work\presets\*"; DestDir: "{app}\work\presets"; Excludes: "__pycache__,*.pyc,*.log,.bak*"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\_internal\studio\assets\{#MyAppIcon}"; AppUserModelID: "{#MyAppUserModelID}"
Name: "{group}\卸载 {#MyAppName}"; Filename: "{uninstallexe}"; IconFilename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\_internal\studio\assets\{#MyAppIcon}"; AppUserModelID: "{#MyAppUserModelID}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "立即启动 {#MyAppName}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; 只清运行时缓存；work\data（ASR 暂存、锁、反馈）、work\runs 与 models\（约 7.5GB 模型）
; **故意不删** —— 卸载重装不该让用户重下 7.5GB，也不该丢他的人工修正。
Type: filesandordirs; Name: "{app}\work\tmp"
Type: filesandordirs; Name: "{app}\work\data\tmp"
