"""把机器人模式的眼睛动画导出成 GIF。

20 种表情 + 6 个过渡动作，逐帧从运行中的桌宠页面截取（不是照着参数重画），
所以导出来的动效跟真机一致。

用法：
    NO_BROWSER=1 DeskPet.exe            # 先起后端（8600）
    python scripts/make_eye_gifs.py     # 输出到 tests_dialogue/eye_gifs/
"""
from __future__ import annotations

import io
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8600"
OUT = Path("tests_dialogue/eye_gifs")

# (类型, 值, 文件名, 中文标签)
STATES = [
    ("mood", "calm",      "01-calm-平静", "平静 calm"),
    ("mood", "happy",     "02-happy-开心", "开心 happy"),
    ("mood", "laugh",     "03-laugh-大笑", "大笑 laugh"),
    ("mood", "surprised", "04-surprised-惊讶", "惊讶 surprised"),
    ("mood", "wink",      "05-wink-眨眼", "眨眼 wink"),
    ("mood", "low",       "06-low-低落", "低落 low"),
    ("mood", "sleepy",    "07-sleepy-困", "困 sleepy"),
    ("mood", "daze",      "08-daze-呆", "呆 daze"),
    ("mood", "anxious",   "09-anxious-焦虑", "焦虑 anxious"),
    ("mood", "angry",     "10-angry-生气", "生气 angry"),
    ("mood", "smirk",     "11-smirk-坏笑", "坏笑 smirk"),
    ("mood", "sly",       "12-sly-狡黠", "狡黠 sly"),
    ("mood", "think",     "13-think-思考", "思考 think"),
    ("mood", "sleep",     "14-sleep-睡着", "睡着 sleep"),
    ("act",  "listening", "15-listening-在听", "在听 listening"),
    ("act",  "thinking",  "16-thinking-等识别", "等识别 thinking"),
    ("act",  "talking",   "17-talking-说话中", "说话中 talking"),
    ("clip", "wide",      "18-wide-睁大", "睁大 wide"),
    ("clip", "brow",      "19-brow-挑眉", "挑眉 brow"),
    ("clip", "lookup",    "20-lookup-往上看", "往上看 lookup"),
]

# (文件名, 中文标签, 准备动作, 触发动作)
TRANSITIONS = [
    ("21-闭眼换脸-生气", "闭眼换脸 calm→angry",
     "() => { window.robotSetActivity('idle'); window.robotMood('calm', true, 0); }",
     "() => { window.robotMood('angry', true, 0.9); }"),
    ("22-闭眼换脸-开心", "闭眼换脸 calm→happy",
     "() => { window.robotSetActivity('idle'); window.robotMood('calm', true, 0); }",
     "() => { window.robotMood('happy', true, 0.9); }"),
    ("23-戳一下-挤压回弹", "戳一下 · 挤压回弹",
     "() => { window.robotSetActivity('idle'); window.robotMood('calm', true, 0); }",
     """() => { var f=document.getElementById('robotFace');
              if(!f) return;
              f.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true,clientX:160,clientY:180}));
              f.dispatchEvent(new PointerEvent('pointerup',{bubbles:true,clientX:160,clientY:180})); }"""),
    ("24-说话-点头眉毛", "说话 · 点头 + 眉毛",
     "() => { window.robotMood('calm', true, 0.6); window.robotSetActivity('talking'); }", None),
    ("25-待机-跳视", "待机 · 跳视",
     "() => { window.robotMood('calm', true, 0.5); window.robotSetActivity('idle'); }", None),
    ("26-睡着-叫醒", "睡着 → 叫醒",
     "() => { window.robotMood('calm', true, 0); window.robotDebugIdle(200); }",
     "() => { window.robotSetActivity('listening'); }"),
]

SET_STATE = """([kind, val]) => {
  if (kind === 'mood') { window.robotSetActivity('idle'); window.robotMood(val, true, 0.8); }
  else if (kind === 'act') { window.robotMood('calm', true, 0.8); window.robotSetActivity(val); }
  else { window.robotMood('calm', true, 0.8); window.robotSetActivity('idle'); window.robotPlayClip(val); }
}"""

# 画布与截图裁切
FRAME_W, FRAME_H = 320, 220
# 生气/大笑这类表情眼睛更大，下沿能到 y≈270；裁切必须放到 305 才不切平
CLIP = {"x": 60, "y": 135, "width": 300, "height": 170}
PASTE_X, PASTE_Y = 10, 10
FRAME_MS = 55
N_STATIC = 40          # 静态表情 ~2.2 秒，够走一轮跳视，大概率含一次眨眼
N_MOTION = 32          # 过渡动作 ~1.8 秒


def font(size: int):
    try:
        return ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", size)
    except Exception:
        return ImageFont.load_default()


def grab(pg) -> Image.Image:
    img = Image.open(io.BytesIO(pg.screenshot(clip=CLIP))).convert("RGB")
    canvas = Image.new("RGB", (FRAME_W, FRAME_H), (12, 12, 18))
    canvas.paste(img, (PASTE_X, PASTE_Y))
    return canvas


def wait_blink_window(pg, limit_ms: int = 7000) -> None:
    """等到离下次眨眼 0.3~1.5 秒再开录，保证动图里能看到一次眨眼。"""
    waited = 0
    while waited < limit_ms:
        d = pg.evaluate("window.robotDebug ? window.robotDebug() : null")
        if d and d.get("phase") == "wait" and 0.3 <= d.get("next", 9) <= 1.5:
            return
        pg.wait_for_timeout(100)
        waited += 100


def save_gif(frames: list[Image.Image], label: str, path: Path) -> None:
    fnt = font(15)
    quant = []
    for im in frames:
        d = ImageDraw.Draw(im)
        d.text((10, 192), label, fill=(228, 228, 240), font=fnt)
        quant.append(im.convert("P", palette=Image.ADAPTIVE, colors=128))
    quant[0].save(
        path, format="GIF", save_all=True, append_images=quant[1:],
        duration=FRAME_MS, loop=0, optimize=True, disposal=2,
    )


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    errs: list[str] = []
    made: list[Path] = []
    with sync_playwright() as p:
        b = p.chromium.launch(channel="msedge", headless=True)
        pg = b.new_page(viewport={"width": 420, "height": 560}, device_scale_factor=1)
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto(BASE + "/index.html", wait_until="domcontentloaded", timeout=25000)
        pg.wait_for_timeout(1200)
        pg.evaluate("""() => {
          var btn=document.getElementById('robotBtn'); if(btn) btn.hidden=false;
          var rm=document.getElementById('robotMode'); if(rm) rm.hidden=false;
          if (window.robotStartEyes) window.robotStartEyes();
        }""")
        pg.wait_for_timeout(700)

        for kind, key, name, label in STATES:
            pg.evaluate(SET_STATE, [kind, key])
            pg.wait_for_timeout(500)
            wait_blink_window(pg)
            frames = []
            for _ in range(N_STATIC):
                frames.append(grab(pg))
                pg.wait_for_timeout(FRAME_MS)
            out = OUT / f"{name}.gif"
            save_gif(frames, label, out)
            made.append(out)
            print("ok", out.name, out.stat().st_size // 1024, "KB", flush=True)

        for name, label, setup, fire in TRANSITIONS:
            pg.evaluate("window.robotSetActivity('idle'); window.robotMood('calm', true, 0)")
            pg.wait_for_timeout(400)
            pg.evaluate(setup)
            pg.wait_for_timeout(1300)
            if fire:
                pg.evaluate(fire)
            frames = []
            for _ in range(N_MOTION):
                frames.append(grab(pg))
                pg.wait_for_timeout(FRAME_MS)
            out = OUT / f"{name}.gif"
            save_gif(frames, label, out)
            made.append(out)
            print("ok", out.name, out.stat().st_size // 1024, "KB", flush=True)

        b.close()

    print(f"\n共 {len(made)} 个 GIF → {OUT.resolve()}")
    print("JS 错误:", errs[:3] if errs else "无")
    sys.exit(1 if errs else 0)


if __name__ == "__main__":
    main()
