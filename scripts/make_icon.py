"""生成桌宠应用图标：机器人眼睛（calm 造型）+ 圆形深色底。
用 PIL 直接画，输出 512 母版 + 各尺寸 PNG + Windows ICO。
SHAPE="circle" 为圆形底；改成 "squircle" 可回到圆角方形。
"""
from pathlib import Path
from PIL import Image, ImageDraw

OUT = Path("web/icons")
PKG = Path("packaging")

# 品牌色：深紫近黑底（跟机器人模式一致），眼睛白，瞳孔深紫
BG_TOP = (26, 21, 46)       # 顶部
BG_BOT = (14, 11, 28)       # 底部
EYE_WHITE = (247, 245, 255)
PUPIL = (39, 26, 71)
GLINT = (255, 255, 255)
BROW = (232, 228, 248)

S = 1024                     # 母版尺寸，缩小抗锯齿
SHAPE = "squircle"           # "circle" 圆形 / "squircle" 圆角方形（用户 2026-12-01 觉得圆的怪，改回方形）
CIRCLE_ZOOM = 1.08           # 圆形底色下，图案放大一点，避免四周留白过多
SQUIRCLE_ZOOM = 1.04         # 方形底少一点留白，又不能贴到圆角上


def lerp(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def base_plate(size, shape=SHAPE):
    """底色板：圆形 or 圆角方形，上下渐变"""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    # 渐变背景（先画满方形，再用形状蒙版裁）
    grad = Image.new("RGBA", (size, size))
    d = ImageDraw.Draw(grad)
    for y in range(size):
        t = y / (size - 1)
        d.line([(0, y), (size, y)], fill=lerp(BG_TOP, BG_BOT, t) + (255,))
    mask = Image.new("L", (size, size), 0)
    md = ImageDraw.Draw(mask)
    if shape == "circle":
        md.ellipse([0, 0, size - 1, size - 1], fill=255)
    else:
        md.rounded_rectangle([0, 0, size - 1, size - 1], radius=int(size * 0.22), fill=255)
    img.paste(grad, (0, 0), mask)
    return img


def draw_eye(d, cx, cy, rx, ry, pupil_off_x=0.0, pupil_off_y=0.0, pupil_scale=1.0):
    """画一只眼：白色椭圆 + 深紫瞳孔 + 高光"""
    d.ellipse([cx - rx, cy - ry, cx + rx, cy + ry], fill=EYE_WHITE)
    pr = rx * 0.44 * pupil_scale
    px = cx + pupil_off_x * rx
    py = cy + pupil_off_y * ry
    d.ellipse([px - pr, py - pr, px + pr, py + pr], fill=PUPIL)
    # 高光：瞳孔左上，小圆点
    gr = pr * 0.26
    d.ellipse([px - pr * 0.42 - gr, py - pr * 0.42 - gr,
               px - pr * 0.42 + gr, py - pr * 0.42 + gr], fill=GLINT)


def make_small(size, shape=SHAPE, zoom=None):
    """16/20/24 这类小尺寸专用：去高光、瞳孔加大，保证缩小后还看得出是眼睛。"""
    if zoom is None:
        zoom = CIRCLE_ZOOM if shape == "circle" else SQUIRCLE_ZOOM
    img = base_plate(size, shape)
    d = ImageDraw.Draw(img)
    u = size / 1024.0 * zoom
    c = size / 2
    eye_cy = c + 6 * u                       # 没有眉毛压着，眼睛回正，略低于中线才不显飘
    # 小尺寸要"退一步"：眼睛缩小、眼距拉开，否则 16px 两颗眼糊成一个 8 字（实测对比过）
    rx, ry = 150 * u, 178 * u
    gap = 212 * u
    for sign in (-1, 1):
        cx = c + sign * gap
        d.ellipse([cx - rx, eye_cy - ry, cx + rx, eye_cy + ry], fill=EYE_WHITE)
        pr = rx * 0.50                       # 瞳孔加大（无高光）
        d.ellipse([cx - pr, eye_cy - pr, cx + pr, eye_cy + pr], fill=PUPIL)
    return img


def make(size=S, shape=SHAPE, zoom=None):
    if zoom is None:
        zoom = CIRCLE_ZOOM if shape == "circle" else SQUIRCLE_ZOOM
    img = base_plate(size, shape)
    d = ImageDraw.Draw(img)
    u = size / 1024.0 * zoom
    c = size / 2

    # 两只眼：位置/大小按 robot calm 造型等比缩放
    # 2026-12-01：去掉眉毛。原来眼上一道弧压着，眼位被迫下移；去掉后眼睛回正居中，
    # 光秃秃的上半圈靠把眼睛放大一点点（150→160）× 略微下移补回来。
    eye_cy = c + 8 * u
    rx, ry = 176 * u, 208 * u
    gap = 198 * u                    # 两眼中心到中线的距离（拉开，避免挤在一起）
    draw_eye(d, c - gap, eye_cy, rx, ry, pupil_off_x=0.04, pupil_off_y=0.02)
    draw_eye(d, c + gap, eye_cy, rx, ry, pupil_off_x=-0.04, pupil_off_y=0.02)
    return img


def save_ico(path, frames):
    """手写 ICO 容器：每个尺寸塞各自的图（16/24 用简化版，不靠大图硬缩）。
    ICO 里宽高字段 0 表示 256。图标主体用 PNG 压缩，Vista 以上原生支持。"""
    import struct
    import io

    blobs = []
    for f in frames:
        buf = io.BytesIO()
        f.save(buf, format="PNG")
        blobs.append(buf.getvalue())

    header = struct.pack("<HHH", 0, 1, len(frames))
    offset = 6 + 16 * len(frames)
    entries, payload = b"", b""
    for f, blob in zip(frames, blobs):
        n = f.width
        entries += struct.pack("<BBBBHHII", 0 if n >= 256 else n, 0 if n >= 256 else n,
                               0, 0, 1, 32, len(blob), offset)
        payload += blob
        offset += len(blob)
    Path(path).write_bytes(header + entries + payload)


def main():
    master = make(S)
    OUT.mkdir(parents=True, exist_ok=True)
    master.resize((512, 512), Image.LANCZOS).save(OUT / "icon-512.png")
    master.resize((192, 192), Image.LANCZOS).save(OUT / "icon-192.png")
    for n in (16, 20, 24, 32, 64, 128):
        src = make_small(n) if n <= 24 else master
        src.resize((n, n), Image.LANCZOS).save(OUT / f"deskpet-{n}.png")
    # favicon 系列（网页引用 deskpet-16/32/64 + icon-192）
    master.resize((180, 180), Image.LANCZOS).save(OUT / "apple-touch-icon.png")
    # maskable 版：PWA 会再裁一次圆形/方形，图案要落在中间安全区。
    # 圆形底只需把整体图案缩到 0.82，底板的圆仍铺满画布。
    make(S, zoom=CIRCLE_ZOOM * 0.82).save(OUT / "icon-512-maskable.png")

    # Windows ICO：多帧合一，小尺寸用简化版单独画
    ico_frames = []
    for n in (16, 20, 24, 32, 48, 64, 128, 256):
        src = make_small(n) if n <= 24 else master
        ico_frames.append(src.resize((n, n), Image.LANCZOS))
    save_ico(PKG / "deskpet.ico", ico_frames)
    save_ico(Path("web") / "favicon.ico", ico_frames)
    # 预览大图
    master.resize((768, 768), Image.LANCZOS).save(Path("tests_dialogue") / "icon_preview.png")
    print("icon generated")


if __name__ == "__main__":
    main()
