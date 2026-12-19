# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置（--onedir）。

产物：dist/DeskPet/DeskPet.exe + 同目录依赖文件。
数据不写进程序目录，运行后落到 %APPDATA%\\DeskPet（见 app/config.py）。

用法：
    pyinstaller packaging/deskpet.spec --noconfirm
或直接用 packaging/build.bat
"""
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).resolve().parent          # deskpet-server/
ICON = ROOT / "packaging" / "deskpet.ico"

_WEB_PAK = ROOT / "web.pak"
datas = [
    # 前端：优先打加密封装 web.pak（安装目录不落明文页面）；
    # 没有 pak 时回落明文 web 目录，保证开发期照常打包。
    ((str(_WEB_PAK), ".") if _WEB_PAK.exists() else (str(ROOT / "web"), "web")),
    (str(ROOT / "app" / "persona"), "app/persona"),  # 人格卡
    (str(ROOT / "app" / "data"), "app/data"),        # 全国出行目的地等数据
    (str(ROOT / "config.yaml"), "."),           # 默认配置（首启复制到用户目录）
    # AI 工作台助理（K309）：打包后 lead.hub_script_path() 从 RES_DIR/scripts 读取；
    # Hub 与 Web 桥接脚本必须以明文数据带进包内。小浣熊桥接需要的 playwright 不打进 exe，
    # 打包运行态通过 WORKBENCH_HUB_XHX_PYTHON（或默认 F:\AITools\playwright-runtime）外置解释器跑子进程。
    (str(ROOT / "scripts" / "workbench_hub_mcp.py"), "scripts"),
    (str(ROOT / "scripts" / "xiaohuanxiong_web_bridge.py"), "scripts"),
    (str(ROOT / "scripts" / "setup_xhx_runtime.py"), "scripts"),
]
datas += collect_data_files("jieba")            # 中文分词词典，漏了会退化成分字
datas += collect_data_files("certifi")          # CA 证书，打包环境不带上会 HTTPS 握手失败
# soundfile：opus 解码（libsndfile）。火山 ASR 只认 16000Hz，而飞书发的语音是
# 24k~48k Ogg Opus，必须先在本地解码 + 降采样才能喂进去（2026-12-06）。
# dll 在 _soundfile_data 包里，必须显式收，漏了线上会报 "cannot load libsndfile"。
datas += collect_data_files("soundfile")
try:
    datas += collect_data_files("_soundfile_data")
except Exception:
    pass

hiddenimports = collect_submodules("uvicorn") + [
    "anyio",
    "yaml",
    "websockets",
    "httptools",
    "aiofiles",
    "multipart",
    "certifi",
    "segno",
    "soundfile",
]
# Pillow：明信片要裁成 148:100、去掉智谱右下角水印、量图片尺寸，全是它。
# 它是函数里 import 的，之前 build 漏了，线上一直报 ModuleNotFoundError（静默吞掉，
# 结果图没裁、尺寸记成 0×0，前端只能硬套横版框露出黑边）。2026-12-01 补上。
hiddenimports += collect_submodules("PIL")
# 2.1.23 J4 听歌陪伴：music_listen 在函数里才 import winrt（SMTC），必须显式列出来。
# winrt 自带 PyInstaller hook，会顺带收集已安装命名空间的 _table.pywinrt 数据文件和组件 dll。
hiddenimports += [
    "winrt",
    "winrt.runtime._internals",
    "winrt.system",
    "winrt.windows.media.control",
    "winrt.windows.foundation",
    "winrt.windows.foundation.collections",
    "winrt.windows.storage.streams",
]

a = Analysis(
    [str(ROOT / "run.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # 明确排除用不到的重型库，控制包体（原则 14 硬约束 3）
    # 注意：PIL 不能排——明信片裁比例/去水印/量尺寸都要它（2026-12-01 漏了它，
    # 线上一直 "No module named 'PIL'"，图没裁、尺寸记 0×0，前端露出黑边）
    # numpy 原来为了压包体排除了。2026-12-06 起不能排：火山 ASR 只认 16k，
    # 飞书/百炼给的 24k~48k 必须先解码再降采样，而 opus 解码器 soundfile 依赖 numpy。
    # 代价约 +27MB，换来"只配火山的人也能用语音"。
    excludes=["tkinter", "matplotlib", "pandas", "scipy", "test"],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="DeskPet",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,          # 不弹黑窗
    disable_windowed_traceback=False,
    icon=str(ICON) if ICON.exists() else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="DeskPet",
)
