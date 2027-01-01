; The Windows installer, made with Inno Setup 6. OpenNesting.spec runs it after building dist/OpenNesting:
;   ISCC /DVersion=1.0.0 installer\OpenNesting.iss   ->   dist\OpenNesting-1.0.0-setup.exe
; For the current user only, so no administrator is needed. The user's groups and settings are in
; %LOCALAPPDATA%\OpenNesting, not in the program's folder: neither an update nor an uninstall touches them.

[Setup]
AppId={{4AB3EF28-4E1F-4B3F-9918-ADDC8F43F023}
AppName=OpenNesting
AppVersion={#Version}
AppPublisher=zhichen-v
AppPublisherURL=https://github.com/zhichen-v/OpenNesting
; desktop.py holds it while it runs: files in use can be neither replaced nor removed
AppMutex=OpenNesting
SourceDir=..
OutputDir=dist
OutputBaseFilename=OpenNesting-{#Version}-setup
SetupIconFile=static\icon.ico
UninstallDisplayIcon={app}\OpenNesting.exe
DefaultDirName={autopf}\OpenNesting
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=modern
ShowLanguageDialog=yes
DisableWelcomePage=no
DisableProgramGroupPage=yes
Compression=lzma2/max
SolidCompression=yes

[Languages]
; the one Windows itself is in is chosen beforehand, and the first when it is in none of these
Name: "en"; MessagesFile: "compiler:Default.isl"
Name: "zh"; MessagesFile: "installer\ChineseTraditional.isl"
Name: "cn"; MessagesFile: "installer\ChineseSimplified.isl"
Name: "ja"; MessagesFile: "compiler:Languages\Japanese.isl"

[Messages]
; in place of what reads badly in the community translation
zh.WelcomeLabel2=這個安裝程式將會安裝 [name/ver] 到您的電腦。%n%n建議先關閉其他應用程式，再繼續安裝。
zh.StatusCreateIcons=正在建立捷徑...
zh.FinishedLabel=[name] 已經安裝在您的電腦中。

[CustomMessages]
zh.CreateDesktopIcon=建立桌面捷徑(&D)
cn.CreateDesktopIcon=创建桌面快捷方式(&D)

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"

[InstallDelete]
; what an older version had and this one does not must not stay to be loaded
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "dist\OpenNesting\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Registry]
; desktop.py opens the page in it the first time
Root: HKCU; Subkey: "Software\OpenNesting"; ValueType: string; ValueName: "Language"; ValueData: "{language}"; Flags: uninsdeletekey

[Icons]
Name: "{autoprograms}\OpenNesting"; Filename: "{app}\OpenNesting.exe"
Name: "{autodesktop}\OpenNesting"; Filename: "{app}\OpenNesting.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\OpenNesting.exe"; Description: "{cm:LaunchProgram,OpenNesting}"; Flags: nowait postinstall skipifsilent
