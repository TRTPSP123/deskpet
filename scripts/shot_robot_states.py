"""把机器人形态的表情 / 活动状态逐个截图，拼成一张对照图。输出 tests_dialogue/robot_states_all.png。
每个状态：调接口 → 等弹簧和眨眼都稳下来（约 1 秒）→ 截图 → 标注名字。
"""
import io
import sys
from PIL import Image, ImageDraw, ImageFont
from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8600"
# (类型, 值, 中文名)：mood=情绪脸  act=在干嘛（情绪脸保留）  clip=待机小动作
STATES = [
    ("mood", "calm", "平静"), ("mood", "happy", "开心"), ("mood", "laugh", "大笑"),
    ("mood", "surprised", "惊讶"), ("mood", "wink", "眨眼"), ("mood", "low", "低落"),
    ("mood", "sleepy", "困"), ("mood", "daze", "呆"), ("mood", "anxious", "焦虑"),
    ("mood", "angry", "生气"), ("mood", "smirk", "坏笑"), ("mood", "sly", "狡黠"),
    ("mood", "think", "思考"), ("mood", "sleep", "睡着"),
    ("act", "listening", "在听"), ("act", "thinking", "等识别"), ("act", "talking", "说话中"),
    ("clip", "wide", "睁大"), ("clip", "brow", "挑眉"), ("clip", "lookup", "往上看"),
]
COLS, CELL_W, CELL_H, LABEL_H = 5, 240, 240, 30
JS_SET = """([kind, val]) => {
  if (kind === 'mood') { window.robotSetActivity('idle'); window.robotMood(val, true, 0.8); }
  else if (kind === 'act') { window.robotMood('calm', true, 0.8); window.robotSetActivity(val); }
  else { window.robotMood('calm', true, 0.8); window.robotSetActivity('idle'); window.robotPlayClip(val); }
}"""


def main():
    shots = []
    with sync_playwright() as p:
        b = p.chromium.launch(channel="msedge", headless=True)
        pg = b.new_page(viewport={"width": 420, "height": 560}, device_scale_factor=1)
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto(BASE, wait_until="domcontentloaded", timeout=20000)
        pg.wait_for_timeout(1500)
        pg.evaluate("""() => {
          var btn=document.getElementById('robotBtn'); if(btn) btn.hidden=false;
          var rm=document.getElementById('robotMode'); if(rm){rm.hidden=false;}
          if (window.robotStartEyes) window.robotStartEyes();
        }""")
        pg.wait_for_timeout(800)
        for kind, key, label in STATES:
            pg.evaluate(JS_SET, [kind, key])
            # 等「闭眼换脸」走完、弹簧稳住；中途在眨眼就多等
            pg.wait_for_timeout(650)
            # 等到「闭眼换脸」走完、弹簧稳住，并且离下一次眨眼还有富余（否则会拍到闭眼）
            for _ in range(40):
                d = pg.evaluate("window.robotDebug ? window.robotDebug() : null")
                if d and d["phase"] == "wait" and d["blink"] == 0 and d["next"] > 0.9:
                    break
                pg.wait_for_timeout(80)
            pg.wait_for_timeout(420)
            png = pg.screenshot()
            img = Image.open(io.BytesIO(png)).convert("RGB")
            w, h = img.size
            crop = img.crop((int(w * 0.18), int(h * 0.18), int(w * 0.82), int(h * 0.66)))
            shots.append((key, label, crop.resize((CELL_W, CELL_H))))
        b.close()

    rows = (len(shots) + COLS - 1) // COLS
    board = Image.new("RGB", (COLS * CELL_W, rows * (CELL_H + LABEL_H)), (12, 12, 18))
    draw = ImageDraw.Draw(board)
    try:
        font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 16)
    except Exception:
        font = ImageFont.load_default()
    for i, (key, label, crop) in enumerate(shots):
        x = (i % COLS) * CELL_W
        y = (i // COLS) * (CELL_H + LABEL_H)
        board.paste(crop, (x, y))
        draw.text((x + 6, y + CELL_H + 4), f"{key} · {label}", fill=(235, 235, 245), font=font)
    out = "tests_dialogue/robot_states_all.png"
    board.save(out)
    print("已生成:", out, "| 状态数:", len(shots), "| 尺寸:", board.size, "| JS错误:", errs[:3] if errs else "无")
    sys.exit(1 if errs else 0)


if __name__ == "__main__":
    main()
