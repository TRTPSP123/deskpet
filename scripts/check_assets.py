"""素材自检（2026-11-22）

三种用法，互相独立：

  python scripts/check_assets.py --dir web/icons
      按 `设计/外部素材清单.json` 逐项查：文件在不在、尺寸、有没有 alpha、体积超没超。

  python scripts/check_assets.py --alpha web/icons/avatar-bot.png
      查四角与四边中点 alpha 是不是 0（真抠图 vs 白底假透明）。

  python scripts/check_assets.py --edge web/icons/avatar-bot.png
      打印底边若干行的 alpha 曲线——有没有"渐隐"一眼看出来（硬边是一条直线）。
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

try:
    from PIL import Image
except Exception:  # pragma: no cover
    print("需要 Pillow：uv pip install --python <venv> pillow")
    raise SystemExit(2)

ROOT = Path(__file__).resolve().parents[1]
MANIFEST_CANDIDATES = [
    ROOT / "设计" / "外部素材清单.json",
    Path(r"F:\deepseek哈尼斯  桌宠开发\设计\外部素材清单.json"),
]


def _find_manifest() -> Path | None:
    for p in MANIFEST_CANDIDATES:
        if p.exists():
            return p
    return None


def _expand(name: str) -> list[str]:
    """`avatar-bot-{calm,happy}.png` → 真实文件名列表。"""
    m = re.search(r"\{([^{}]+)\}", name)
    if not m:
        return [name]
    out: list[str] = []
    for part in m.group(1).split(","):
        out.extend(_expand(name[: m.start()] + part.strip() + name[m.end():]))
    return out


def _locate(base: Path, name: str, target: str) -> Path | None:
    """target 是相对 deskpet-server 的路径；把 base 当成它的一层来找。"""
    t = Path(target)
    cands = [
        base / name,                     # --dir 直接给了物所在目录
        base / t.name,                   # 给了 web/icons 这种相对路径
        ROOT / t,                        # 仓库里原地
    ]
    if t.parts and t.parts[0] == "web":
        cands.append(base / Path(*t.parts[1:]))
    for c in cands:
        if c.is_file():
            return c
    return None


def _check_one(a: dict, name: str, base: Path, count: dict) -> None:
    hit = _locate(base, name, a["target"])
    if hit is None:
        print(f"MISS {a['id']:<4} {name:<30} 文件不存在")
        count["bad"] += 1
        return
    try:
        im = Image.open(hit)
        size = im.size
        mode = im.mode
        info = im.info
    except Exception as exc:
        print(f"BAD  {a['id']:<4} {name:<30} 打不开：{exc}")
        count["bad"] += 1
        return

    is_ico = name.lower().endswith(".ico")
    has_alpha = mode in ("RGBA", "LA") or "transparency" in info
    kb = hit.stat().st_size / 1024
    problems = []
    if not is_ico and size != (a.get("w"), a.get("h")):
        problems.append(f"尺寸 {size[0]}x{size[1]}≠{a.get('w')}x{a.get('h')}")
    if a.get("alpha") and not has_alpha:
        problems.append("没有 alpha")
    if a.get("max_kb") and kb > a["max_kb"]:
        problems.append(f"{kb:.0f}KB>{a['max_kb']}KB")
    if problems:
        print(f"BAD  {a['id']:<4} {name:<30} " + "；".join(problems))
        count["bad"] += 1
    else:
        print(f"OK   {a['id']:<4} {name:<30} {size[0]}x{size[1]} {kb:.0f}KB")


def check_dir(base: Path) -> int:
    man = _find_manifest()
    if not man:
        print("找不到 外部素材清单.json")
        return 2
    assets = json.loads(man.read_text(encoding="utf-8")).get("assets", [])
    count = {"bad": 0}
    total = 0
    for a in assets:
        for name in _expand(a["name"]):
            total += 1
            _check_one(a, name, base, count)
    print(f"\n共 {total} 个文件，问题 {count['bad']} 条")
    return 0 if count["bad"] == 0 else 1


def check_alpha(path: Path) -> int:
    im = Image.open(path).convert("RGBA")
    w, h = im.size
    pts = {
        "左上": (0, 0), "右上": (w - 1, 0), "左下": (0, h - 1), "右下": (w - 1, h - 1),
        "上中": (w // 2, 0), "下中": (w // 2, h - 1), "左中": (0, h // 2), "右中": (w - 1, h // 2),
    }
    bad = 0
    for name, (x, y) in pts.items():
        a = im.getpixel((x, y))[3]
        if a != 0:
            bad += 1
        print(f"{'OK ' if a == 0 else 'BAD'} {name}: alpha={a}")
    print("\n✅ 四角与四边中点全透明" if bad == 0 else f"\n❌ 有 {bad} 个边缘点不透明（像带了底）")
    return 0 if bad == 0 else 1


def check_edge(path: Path, rows: int = 40) -> int:
    im = Image.open(path).convert("RGBA")
    w, h = im.size
    vals = [im.getpixel((w // 2, y))[3] for y in range(h - rows, h)]
    print(f"{path.name}  {w}x{h}  底边 {rows} 行中央列的 alpha：")
    print(" ".join(f"{v:3d}" for v in vals))
    faded = sum(1 for v in vals if 0 < v < 255)
    print(f"\n半透明行数：{faded} / {rows}")
    if faded == 0:
        print("⚠️ 底边没有渐隐（全不透明=硬边，全透明=被切掉了）")
        return 1
    print("✅ 底边有渐隐")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", help="按清单逐项检查某个目录下的交付物")
    ap.add_argument("--alpha", help="查单张图的四角/四边中点 alpha")
    ap.add_argument("--edge", help="打印单张图底边的 alpha 曲线")
    ap.add_argument("--rows", type=int, default=40, help="--edge 看多少行，默认 40")
    args = ap.parse_args()
    if args.dir:
        return check_dir(Path(args.dir))
    if args.alpha:
        return check_alpha(Path(args.alpha))
    if args.edge:
        return check_edge(Path(args.edge), args.rows)
    ap.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
