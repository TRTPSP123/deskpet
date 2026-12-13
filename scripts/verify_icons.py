"""核对 web/icons 四档 favicon 与 packaging/deskpet.ico 的同档是否逐像素一致（#80）。

用途：favicon 小尺寸是手绘简化版（三色块），ico 里存的是细节版——两边容易走散。
退出码：0 一致；1 有不一致。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PIL import Image  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
ICONS = ROOT / "web" / "icons"
ICO = ROOT / "packaging" / "deskpet.ico"
SIZES = (16, 20, 24, 32)


def main() -> int:
    ico = Image.open(ICO)
    print("ico 档位:", ", ".join(f"{w}x{h}" for w, h in sorted(ico.info.get("sizes", []))))

    problems: list[str] = []
    for size in SIZES:
        png = ICONS / f"icon-{size}.png"
        if not png.exists():
            problems.append(f"缺 {png.name}")
            print(f"  {size}px: 缺文件")
            continue
        im = Image.open(png).convert("RGBA")
        if im.size != (size, size):
            problems.append(f"{png.name} 尺寸 {im.size}")
            print(f"  {size}px ({png.name}): 尺寸不对 {im.size}")
            continue
        ico.size = (size, size)
        ref = ico.convert("RGBA")
        # 用原始字节比，绕开 Pillow 14 会移除的 getdata（也不再发 DeprecationWarning）
        same_bytes = im.tobytes() == ref.tobytes()
        diff = 0 if same_bytes else sum(1 for a, b in zip(im.getdata(), ref.getdata()) if a != b)
        print(f"  {size}px ({png.name}): 与 ico 该档不同像素 {diff}/{size * size}")
        if diff:
            problems.append(f"{size}px 不一致（{diff}）")

    print("结论:", "一致" if not problems else "；".join(problems))
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
