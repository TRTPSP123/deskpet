"""百炼语音合成回归测试（2026-12-01）：
确保返回的 http:// 音频 URL 被强制改写成 https://（否则 80 端口被拦、静默不播放）。
"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx
from app.voice import tts

results = []
def check(name, cond, detail=""):
    results.append((name, bool(cond)))
    print(("  PASS " if cond else "  FAIL ") + name + (" | " + str(detail) if detail else ""))


def main():
    src = Path("app/voice/tts.py").read_text(encoding="utf-8")
    check("有 http→https 改写", 'url.startswith("http://")' in src and '"https://" + url[len("http://"):]' in src)
    check("下载音频带鉴权头", 'httpx.get(url, headers={"Authorization":' in src)
    check("错误信息不再只说豆包", "百炼语音合成失败" in Path("app/api/voice.py").read_text(encoding="utf-8"))

    # 用 mock 模拟百炼返回 http:// URL，确认最终走 https
    seen = {}
    def fake_post(url, **kw):
        class R:
            status_code = 200
            def raise_for_status(self): pass
            def json(self): return {"output": {"audio": {"url": "http://dashscope-result-bj.oss-cn-beijing.aliyuncs.com/x.mp3"}}}
        return R()
    def fake_get(url, **kw):
        seen["url"] = url
        seen["headers"] = kw.get("headers", {})
        class R:
            content = b"x" * 500
            def raise_for_status(self): pass
        return R()
    orig_post, orig_get = httpx.post, httpx.get
    httpx.post, httpx.get = fake_post, fake_get
    try:
        audio = tts._synthesize_bailian("你好", "sk-test", "longanhuan_v3.1")
    finally:
        httpx.post, httpx.get = orig_post, orig_get
    check("mock 合成返回音频", audio == b"x" * 500)
    check("实际请求用 https", seen.get("url", "").startswith("https://"), seen.get("url", ""))
    check("下载带 Authorization", "Authorization" in seen.get("headers", {}))

    passed = sum(1 for _, ok in results if ok)
    print("\n合计: %d/%d" % (passed, len(results)))
    return 0 if passed == len(results) else 1

if __name__ == "__main__":
    sys.exit(main())
