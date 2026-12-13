"""过渡帧条：把几个动态过程逐帧截下来拼成一条，检查运动中途有没有难看的中间态。
输出 tests_dialogue/robot_motion_strip.png。每行一个过程，约 45ms 一帧。"""
import io
import sys
from PIL import Image, ImageDraw, ImageFont
from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8600"
N, CW, CH, LH = 9, 150, 150, 24
ROWS = [
    ("calm→angry 闭眼换脸", """() => { window.robotMood('calm', true, 0); }""", "window.robotMood('angry', true, 0.9)"),
    ("calm→happy", """() => { window.robotMood('calm', true, 0); }""", "window.robotMood('happy', true, 0.9)"),
    ("戳一下（挤压回弹）", """() => { window.robotMood('calm', true, 0); }""",
     """() => { var f=document.getElementById('robotFace');
              f.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true,clientX:100,clientY:100}));
              f.dispatchEvent(new PointerEvent('pointerup',{bubbles:true,clientX:100,clientY:100})); }"""),
    ("说话（点头+眉毛）", """() => { window.robotMood('calm', true, 0.6); window.robotSetActivity('talking'); }""", None),
    ("待机：跳视", """() => { window.robotMood('calm', true, 0.5); window.robotSetActivity('idle'); }""", None),
    ("睡着→叫醒", """() => { window.robotMood('calm', true, 0); window.robotDebugIdle(200); }""", "window.robotSetActivity('listening')"),
]


def crop(png):
    img = Image.open(io.BytesIO(png)).convert("RGB")
    w, h = img.size
    return img.crop((int(w * 0.18), int(h * 0.18), int(w * 0.82), int(h * 0.66))).resize((CW, CH))


def main():
    board = Image.new("RGB", (N * CW, len(ROWS) * (CH + LH)), (12, 12, 18))
    draw = ImageDraw.Draw(board)
    try:
        font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 13)
    except Exception:
        font = ImageFont.load_default()
    with sync_playwright() as p:
        b = p.chromium.launch(channel="msedge", headless=True)
        pg = b.new_page(viewport={"width": 420, "height": 560}, device_scale_factor=1)
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto(BASE, wait_until="domcontentloaded", timeout=20000)
        pg.wait_for_timeout(1200)
        pg.evaluate("""() => {
          var btn=document.getElementById('robotBtn'); if(btn) btn.hidden=false;
          var rm=document.getElementById('robotMode'); if(rm) rm.hidden=false;
          if (window.robotStartEyes) window.robotStartEyes();
        }""")
        for r, (title, setup, fire) in enumerate(ROWS):
            pg.evaluate(setup)
            pg.wait_for_timeout(1400)
            if fire:
                pg.evaluate(fire)
            for i in range(N):
                board.paste(crop(pg.screenshot()), (i * CW, r * (CH + LH)))
                pg.wait_for_timeout(20)
            pg.evaluate("window.robotSetActivity('idle'); window.robotMood('calm', true, 0)")
        b.close()
    for r, (title, _, _) in enumerate(ROWS):
        draw.text((6, r * (CH + LH) + CH + 3), title, fill=(235, 235, 245), font=font)
    out = "tests_dialogue/robot_motion_strip.png"
    board.save(out)
    print("已生成:", out, "| 尺寸:", board.size, "| JS错误:", errs[:3] if errs else "无")
    sys.exit(1 if errs else 0)


if __name__ == "__main__":
    main()
