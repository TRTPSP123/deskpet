; Inno Setup 安装脚本 —— 小桌 DeskPet V2
; 用法：装好 Inno Setup 6 后，右键本文件 → Compile，或 build.bat 自动调用 ISCC
;
; 设计要点（对应工程实施 3.5）：
; - 装到 Program Files，程序目录只读，用户数据在 %APPDATA%\DeskPet，卸载不动数据
; - 低于 Win10 1903 直接拒绝安装并说明原因（不静默崩溃）
; - 装完可选立即启动，无命令行、无额外依赖
; - 官方未内置简体中文语言文件，这里用 [Messages] 覆盖向导关键文案，避免中英混排

#define MyAppName "小桌"
#define MyAppNameEn "DeskPet"
#define MyAppVersion "2.1.34"
#define MyAppExeName "DeskPet.exe"
#define MyAppPublisher "DeskPet"

[Setup]
AppId={{7C1E5B42-9A3D-4F86-8E2B-1D4A6C0F9B31}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\{#MyAppNameEn}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
OutputDir=..\dist\installer
OutputBaseFilename={#MyAppNameEn}-Setup-{#MyAppVersion}
SetupIconFile=deskpet.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; Win10 1903 = 10.0.18362
MinVersion=10.0.18362
PrivilegesRequired=admin
; 装的时候如果小桌/外壳还开着，安静地请它们退出（否则文件占用装不上）
CloseApplications=yes
RestartApplications=no

[Messages]
SetupAppTitle=安装程序
SetupWindowTitle=安装 %1
ButtonNext=下一步(&N)
ButtonInstall=安装(&I)
ButtonCancel=取消
ButtonFinish=完成(&F)
ButtonBrowse=浏览(&B)...
WelcomeLabel1=欢迎使用 [name] 安装向导
WelcomeLabel2=接下来会把 [name/ver] 安装到你的电脑上。%n%n建议先关闭其他正在运行的程序，再继续。
SelectDirDesc=[name] 装在哪里？
SelectDirLabel3=安装程序会把 [name] 装到下面这个文件夹。
SelectDirBrowseLabel=点「下一步」继续；想换位置就点「浏览」。
DiskSpaceMBLabel=至少需要 [mb] MB 可用空间。
SelectTasksDesc=还要做哪些附加操作？
ReadyLabel1=准备好了，马上开始安装 [name]。
ReadyLabel2a=点「安装」开始；想改设置就点「上一步」。
ReadyLabel2b=点「安装」开始。
ReadyMemoDir=安装位置：
ReadyMemoGroup=开始菜单文件夹：
ReadyMemoTasks=附加任务：
InstallingLabel=正在安装 [name]，请稍等…
FinishedHeadingLabel=[name] 安装完成
FinishedLabel=[name] 已经装好了。可以点桌面或开始菜单里的图标启动。
ClickFinish=点「完成」退出安装程序。

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加任务:"; Flags: checkedonce

[InstallDelete]
; 2026-12-05：升级前清掉旧的 _internal。
; 踩过的坑：老版本留在安装目录里的 _internal\jieba 是个残缺目录，会盖住新打进
; PYZ 的模块，服务一启动就 `module 'jieba' has no attribute 'setLogLevel'`，
; 而界面上只表现为「双击没反应」。装新版就整段换掉，别留旧账。
Type: filesandordirs; Name: "{app}\_internal"
; 2026-12-18（2.1.23 升级验证发现）：旧版 Electron 的 55 个语言包和 debug.log 会留在安装目录，
; 新包只带 2 个语言包，不先清就会把旧版本遗留文件继续带下去。外壳 app 也整目录重装，避免旧脚本残留。
Type: filesandordirs; Name: "{app}\electron\locales"
Type: filesandordirs; Name: "{app}\electron\app"
Type: files; Name: "{app}\electron\debug.log"

[Files]
; 注：PyInstaller 输出到 dist\DeskPet；Electron 外壳已合并进同一目录。
; 2026-12-06 主人要求：出包只用这一个干净目录（dist\DeskPet），不再引用带时间戳的旧目录，
; 免得把上一版的遗留文件裹进新包。
; 2026-12-15：2.1.22 起只裁语言包（55→2），其余包体优化挂账待完善，见 F 盘清单。
; 同时把 Source 收回到 dist\DeskPet——build.bat 现在会在这一步合并外壳并裁语言包，
; 不再依赖带版本号的快照目录（快照一忘就打到旧载荷上）。
Source: "..\dist\DeskPet\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
; 配套说明书（离线可看，可打印）
Source: "..\docs\小桌使用说明书.html"; DestDir: "{app}\docs"; Flags: ignoreversion
Source: "..\docs\AI工作台接入指南.html"; DestDir: "{app}\docs"; Flags: ignoreversion
Source: "..\docs\AI工作台接入指南.md"; DestDir: "{app}\docs"; Flags: ignoreversion

[Icons]
; 2026-11-22 P0：快捷方式起 Electron 外壳（自绘窗口），不再直接起 DeskPet.exe。
; 外壳会自己拉起同目录的 DeskPet.exe（设 DESKPET_NO_BROWSER=1），× 时把后端一起收掉。
#define ShellExe "{app}\electron\electron.exe"
#define ShellArgs """{app}\electron\app"""
Name: "{group}\{#MyAppName}"; Filename: {#ShellExe}; Parameters: {#ShellArgs}; IconFilename: "{app}\DeskPet.exe"
Name: "{group}\使用说明书"; Filename: "{app}\docs\小桌使用说明书.html"; IconFilename: "{app}\DeskPet.exe"
Name: "{group}\AI 工作台接入指南"; Filename: "{app}\docs\AI工作台接入指南.html"; IconFilename: "{app}\DeskPet.exe"
Name: "{group}\卸载{#MyAppName}"; Filename: "{uninstallexe}"
Name: "{userdesktop}\{#MyAppName}"; Filename: {#ShellExe}; Parameters: {#ShellArgs}; IconFilename: "{app}\DeskPet.exe"
; 2026-12-03：管理安装时 {autodesktop} 解析成「公共桌面」(C:\Users\Public\Desktop)，
; 单用户根本看不到桌面图标。改成 {userdesktop}，装完就在当前用户桌面上。

[Run]
Filename: {#ShellExe}; Parameters: {#ShellArgs}; Description: "立即启动{#MyAppName}"; Flags: nowait postinstall skipifsilent

[UninstallRun]
; 2026-12-20（K317）：不能用 taskkill /IM electron.exe /F —— 会把其他目录（包括 D:\DeskPet）正在跑的桌宠一起杀掉，
; 隔离安装测试卸载时曾导致桌面上的小桌进程退出、共享快捷方式被清掉。
; 改为只结束本安装目录 {app} 下的进程，其他目录的实例不动。
Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -Command ""Get-CimInstance Win32_Process | Where-Object -Property ExecutablePath -Like '{app}\*' | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }}"""; Flags: runhidden; RunOnceId: "killOwned"

[UninstallDelete]
; 只清安装目录里的缓存，用户数据（%APPDATA%\DeskPet）一律不碰——原则 1
Type: filesandordirs; Name: "{app}\_internal\__pycache__"

[Code]
function InitializeSetup(): Boolean;
var
  Version: TWindowsVersion;
begin
  GetWindowsVersionEx(Version);
  if (Version.Major = 10) and (Version.Minor = 0) and (Version.Build < 18362) then
  begin
    MsgBox('你的系统是 Windows 10 Build ' + IntToStr(Version.Build) + '，' + #13#10 +
           '小桌最低需要 Windows 10 1903（Build 18362）。' + #13#10#13#10 +
           '请先运行 Windows 更新把系统升上去，再回来安装。', mbError, MB_OK);
    Result := False;
    Exit;
  end;
  Result := True;
end;


