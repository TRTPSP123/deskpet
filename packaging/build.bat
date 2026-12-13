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

echo [4/4] 生成安装包 ...
set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if not exist "%ISCC%" set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if exist "%ISCC%" (
    "%ISCC%" packaging\installer.iss || (echo 安装包编译失败 && pause && exit /b 1)
    echo     产物：dist\installer\DeskPet-Setup-2.1.0.exe
) else (
    echo     未安装 Inno Setup 6，跳过安装包。装好后重跑本脚本即可：
    echo     https://jrsoftware.org/isdl.php
)

echo.
echo 完成。
pause
