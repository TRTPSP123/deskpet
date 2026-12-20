@echo off
rem 一键构建：安装依赖 → PyInstaller 打包 → （有 Inno Setup 就）生成安装包
rem 用法：双击，或在项目根执行 packaging\build.bat
chcp 65001 >nul
setlocal
cd /d "%~dp0.."

echo [1/4] 检查 Python ...
python --version || (echo 未找到 python，请先安装 Python 3.13 && pause && exit /b 1)

echo [2/4] 安装依赖 ...
python -m pip install -q -r requirements.txt || (echo 依赖安装失败 && pause && exit /b 1)
python -m pip install -q pyinstaller || (echo PyInstaller 安装失败 && pause && exit /b 1)

echo [3/4] PyInstaller 打包（--onedir）...
if exist build rmdir /s /q build
if exist dist\DeskPet rmdir /s /q dist\DeskPet
python -m PyInstaller packaging\deskpet.spec --noconfirm --distpath dist --workpath build || (echo 打包失败 && pause && exit /b 1)
echo     产物：dist\DeskPet\DeskPet.exe
rem K319：Workbench Hub MCP 独立 console 可执行器（WorkBuddy/豆包 ACP 拉起用）
if exist build\hub rmdir /s /q build\hub
if exist dist\hub rmdir /s /q dist\hub
python -m PyInstaller packaging\hub_mcp.spec --noconfirm --distpath dist\hub --workpath build\hub || (echo Hub 可执行器打包失败 && pause && exit /b 1)
copy /y dist\hub\DeskPetHub.exe dist\DeskPet\_internal\DeskPetHub.exe >nul || (echo 复制 DeskPetHub.exe 失败 && pause && exit /b 1)
echo     产物：dist\DeskPet\_internal\DeskPetHub.exe

echo [4/5] 合并 Electron 外壳并裁语言包 ...
rem 2026-12-15：外壳以前是手工拷进 dist 的，漏一次就出残包。改成脚本内合并。
if not exist "electron\runtime\electron.exe" (echo 缺 electron\runtime，先解压 Electron 运行时 && pause && exit /b 1)
robocopy "electron\runtime" "dist\DeskPet\electron" /E /NFL /NDL /NJH /NJS /NP >nul
robocopy "electron\app"     "dist\DeskPet\electron\app" /E /NFL /NDL /NJH /NJS /NP >nul
rem 语言包只留 zh-CN / en-US：55 个 → 2 个，装完 -6.2MB
powershell -NoProfile -Command "Get-ChildItem 'dist\DeskPet\electron\locales' -Filter *.pak | Where-Object { $_.Name -notin @('zh-CN.pak','en-US.pak') } | Remove-Item -Force"
rem 2026-12-15：开发机跑过 Electron 会留 debug.log（Chromium 的 TransactNamedPipe 噪声），
rem 以前连日志一起打进安装包。出包前一律清掉。
if exist "dist\DeskPet\electron\debug.log" del /q "dist\DeskPet\electron\debug.log"
echo     外壳已合并，语言包：2 个，debug.log 已清

echo [5/5] 生成安装包 ...
set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if not exist "%ISCC%" set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if exist "%ISCC%" (
    "%ISCC%" packaging\installer.iss || (echo 安装包编译失败 && pause && exit /b 1)
    echo     产物：dist\installer\DeskPet-Setup-*.exe（版本号见 packaging\installer.iss）
) else (
    echo     未安装 Inno Setup 6，跳过安装包。装好后重跑本脚本即可：
    echo     https://jrsoftware.org/isdl.php
)

echo.
echo 完成。
pause
