"""程序版本号（单一真相源）。

- `VERSION` 与 `packaging/installer.iss` 的 `#define MyAppVersion` 保持一致，
  改版本号时两处一起改（出包脚本不会替你改文本，但会在日志里打出来）。
- `BUILD` **不手写**：取可执行文件的修改时间（打包时刻）。这样"同一个版本号打了
  很多次包"也能分清——用户报障时先看 `GET /api/health` 的 `build`，就知道他跑的是
  哪一次；开发态下取本文件的 mtime，同样有意义。
"""
from __future__ import annotations

import datetime
import os
import sys

VERSION = "2.1.33"

# 上次跑的是哪个版本（启动时由 main.py 填；首次安装或同版本重启时是空串）。
# 只用来"升级后说一句"，不参与任何逻辑判断。
UPGRADED_FROM = ""


def _build_stamp() -> str:
    try:
        target = sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__)
        ts = os.path.getmtime(target)
        return datetime.datetime.fromtimestamp(ts).strftime("%Y%m%d-%H%M")
    except Exception:
        return ""


BUILD = _build_stamp()


