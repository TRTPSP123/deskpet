"""前端来源判定：安装包内的 web.pak 与用户目录热更新 web/ 谁该生效。

2026-12-20 K326 修的根因：
- 以前 `_external_web_newer_than_pak()` 只比 `mini.html`/`index.html` 的 mtime 和
  `web.pak` 的 mtime。一是不存在 mini.html 时退到 index.html，口径不统一；
  二是历史遗留的外部 `web/` 目录（之前版本 hot 拷过去、没有来源标记）只要
  某个文件 mtime 偏新，就会在装完新版本后继续盖住新的 web.pak，出现“装了新版
  还是旧界面 / 新按钮不见了”。
- 现在热更新（tools_release.py hot）会在外部目录写 `.hot_update.json`
  （版本号 + 时间戳）。判定规则：
  1. 外部目录不完整（缺 index.html/app.js）→ 用 pak；
  2. 没有 web.pak → 用外部目录；
  3. 外部目录没有 `.hot_update.json` → 来源不明，有 pak 时一律用 pak；
  4. 热更新版本 < 当前程序版本 → 旧热更，用 pak；
  5. 热更新版本 > 当前程序版本 → 开发态热更超前，用外部目录；
  6. 同版本：只有热更新发生时间晚于 web.pak 写入时间（+1s 容差）才用外部目录，
     避免同版本重新安装后被旧热更目录盖住。
- `DESKPET_DEV=1` 的开发强制外部目录逻辑仍在 main.py 里，不走本函数。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

HOT_MARKER = ".hot_update.json"


def version_tuple(version: str) -> tuple[int, ...]:
    """把 '2.1.32' 这类版本号拆成可比较的整数元组；取不到数字返回空元组。"""
    parts = re.findall(r"\d+", str(version or ""))
    return tuple(int(x) for x in parts[:4]) if parts else ()


def external_web_ready(external_dir: Path) -> bool:
    return (external_dir / "index.html").exists() and (external_dir / "app.js").exists()


def external_web_wins(external_dir: Path, pak_path: Path, app_version: str) -> bool:
    """判断是否用外部热更新目录覆盖安装包内的 web.pak。"""
    if not external_web_ready(external_dir):
        return False
    if not pak_path.exists():
        return True
    marker = external_dir / HOT_MARKER
    if not marker.exists():
        return False
    try:
        info = json.loads(marker.read_text(encoding="utf-8"))
        if not isinstance(info, dict):
            return False
        hot_ver = version_tuple(info.get("version"))
        app_ver = version_tuple(app_version)
        if not hot_ver:
            return False
        if app_ver and hot_ver < app_ver:
            return False
        if app_ver and hot_ver > app_ver:
            return True
        at = float(info.get("at") or 0)
        return at > pak_path.stat().st_mtime + 1.0
    except Exception:
        return False