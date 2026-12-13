"""生成 PWA 图标（192/512 PNG）：紫色渐变圆 + 「桌」字。

仅开发期使用，运行时不需要 Pillow。
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).resolve().parent.parent / "web" / "icons"


def make(size: int, path: Path) -> None:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    # 对角渐变 #7c3aed -> #ec4899
    for y in range(size):
        t = y / max(size - 1, 1)
        r = int(0x7C + (0xEC - 0x7C) * t)
        g = int(0x3A + (0x48 - 0x3A) * t)
        b = int(0xED + (0x99 - 0xED) * t)
        draw.line([(0, y), (size, y)], fill=(r, g, b, 255))
    # 圆形裁剪
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse([0, 0, size, size], fill=255)
    img.putalpha(mask)
    # 居中「桌」字
    try:
        font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", int(size * 0.52))
    except Exception:
        font = ImageFont.load_default()
    d = ImageDraw.Draw(img)
    d.text((size / 2, size / 2), "桌", font=font, fill=(255, 255, 255, 255), anchor="mm")
    img.save(path, "PNG")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    make(192, OUT / "icon-192.png")
    make(512, OUT / "icon-512.png")
    print("icons generated:", OUT)
