"""出包前检查（#83）：一条命令回答"现在能不能出包"。"""
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
fails, warns = [], []

# 1. 源码 config.yaml 不能带真 key
cfg = ROOT / "config.yaml"
if cfg.exists():
    txt = cfg.read_text(encoding="utf-8")
    for m in re.finditer(r"^\s*api_key:\s*(.*)$", txt, re.M):
        raw = m.group(1).strip()
        # 去掉行内注释（引号里的 # 不算）
        if raw[:1] in ("'", '"'):
            q = raw[0]
            end = raw.find(q, 1)
            val = raw[1:end] if end > 0 else raw[1:]
        else:
            val = raw.split("#")[0].strip()
        if val:
            fails.append(f"config.yaml 里 api_key 非空：{val[:6]}…")
else:
    fails.append("找不到 config.yaml")

# 2. 图标三件套在
for f in ("packaging/deskpet.ico", "web/icons/icon-192.png", "web/icons/avatar-bot.png"):
    if not (ROOT / f).exists():
        fails.append(f"缺 {f}")

# 3. 热更新目录里前端文件与源目录一致
hot = Path.home() / "AppData" / "Roaming" / "DeskPet" / "web"
if hot.exists():
    for name in ("app.js", "app.css", "index.html"):
        a, b = ROOT / "web" / name, hot / name
        if a.exists() and b.exists() and a.read_bytes() != b.read_bytes():
            warns.append(f"hot_web 与源目录不一致：{name}（装包时会覆盖）")

# 4. 版本号一致
ver_file = ROOT / "app" / "version.py"
iss = ROOT / "packaging" / "installer.iss"
if ver_file.exists() and iss.exists():
    v1 = re.search(r'VERSION\s*=\s*"([^"]+)"', ver_file.read_text(encoding="utf-8"))
    v2 = re.search(r'#define\s+MyAppVersion\s+"([^"]+)"', iss.read_text(encoding="utf-8"))
    if v1 and v2 and v1.group(1) != v2.group(1):
        fails.append(f"版本号不一致：version.py={v1.group(1)} installer.iss={v2.group(1)}")

print("出包前检查")
for f in fails:
    print("  ✗", f)
for w in warns:
    print("  ! ", w)
print("结论:", "可以出包" if not fails else f"{len(fails)} 项必须先修")
sys.exit(1 if fails else 0)
