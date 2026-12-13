# -*- coding: utf-8 -*-
"""把 web 目录封装成加密包 web.pak（XOR + ZIP）。

用法：python packaging/pack_web.py
输出：deskpet-server/web.pak
"""
import hashlib
import io
import os
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
OUT = ROOT / "web.pak"
KEY = b"DeskPet-2.1.0-2026-12-release"

SKIP_DIRS = {".git", "node_modules", "__pycache__"}
SKIP_PREFIX = ("backup-", "bak-")
SKIP_SUFFIX = (".bak", ".bak-v2-136")


def keep(p: Path) -> bool:
    name = p.name
    if any(name.endswith(s) for s in SKIP_SUFFIX):
        return False
    if ".bak" in name or ".old" in name:
        return False
    if any(name.startswith(s) for s in SKIP_PREFIX):
        return False
    return True


def main() -> int:
    files = []
    for dirpath, dirnames, filenames in os.walk(WEB):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for fn in filenames:
            p = Path(dirpath) / fn
            if keep(p):
                files.append(p)
    files.sort()

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for p in files:
            z.write(p, p.relative_to(WEB).as_posix())
    raw = buf.getvalue()

    enc = bytearray(len(raw))
    for i, b in enumerate(raw):
        enc[i] = b ^ KEY[i % len(KEY)]
    OUT.write_bytes(bytes(enc))

    print("打包文件数:", len(files))
    print("压缩后大小: %.2f MB" % (len(raw) / 1048576))
    print("加密包大小: %.2f MB" % (len(enc) / 1048576))
    print("SHA256:", hashlib.sha256(bytes(enc)).hexdigest())
    print("输出:", OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
