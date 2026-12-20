# -*- mode: python ; coding: utf-8 -*-
"""K319 独立 Workbench Hub MCP 可执行器（onefile，console）。

为什么单独打包：
- 桌宠主程序 DeskPet.exe 是 windowed(GUI) 子系统，不能可靠地占用 stdin/stdout 跑 MCP stdio；
- WorkBuddy/豆包 ACP 拉起的 MCP Server 需要一条干净的 console 进程 stdio；
- 这样其他用户机器上不需要装 Python，Hub 配置可直接 command = "_internal\\DeskPetHub.exe"。

产物：dist/hub/DeskPetHub.exe（由 packaging/build.bat 复制到 dist/DeskPet/_internal/DeskPetHub.exe）
"""
from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent
SCRIPT = ROOT / "scripts" / "workbench_hub_mcp.py"
BRIDGE = ROOT / "scripts" / "xiaohuanxiong_web_bridge.py"

a = Analysis(
    [str(SCRIPT)],
    pathex=[str(ROOT)],
    binaries=[],
    # Hub 脚本会按 __file__ 同目录动态加载小浣熊 Web 桥接脚本；onefile 解包后两者都要在 _MEIPASS 根目录。
    datas=[(str(BRIDGE), ".")],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "pandas", "scipy", "test"],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="DeskPetHub",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
)