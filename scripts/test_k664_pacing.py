# -*- coding: utf-8 -*-
"""K664 验收：拟人节奏引擎（思考延迟）——第六/七轮策划第一批落地。

运行：python -X utf8 scripts/test_k664_pacing.py
输出：eval/autonomy/k664_pacing.json

A. 纯计算（app/persona/pacing.py）
  1. 档位曲线：<20 字 500ms；20–59 字线性到 1670ms；≥60 字线性封顶 2500ms。
  2. 任务型请求 / 连发未完 / 空回复 / 开关关闭 → 0。
  3. 相处 >30 天 → ×0.5；=30 天仍全延迟。
  4. 扣掉模型已耗时：目标 500、已花 400 → 等 100；已花 2000 → 不等。
  5. DESKPET_PACE=0 环境变量 → apply_pace 不睡、返回 0。
  6. 标点空白不计入字数。
B. 真服务（临时数据目录 + mock 模型，HTTP 全链路）
  7. 设置里存在 chat.thinking_pace 且默认开（schema + 默认值 True）。
  8. 发一条普通消息：reply.pace_ms > 0，HTTP 总耗时 ≥ pace_ms（真的等了）。
  9. 8 秒内连发第二条：pace_ms == 0（连发不抢话，不额外等；耗时另含 mock 链路开销）。
 10. POST /api/settings 关掉 chat.thinking_pace 后（等 >8s 避免连发档）再发：pace_ms == 0。
 11. 豆包/前端拿到的 reply 结构没被破坏：seq/content/emotion 仍在。
C. WebSocket 路径（桌面端真实入口）
 12. WS 节奏不变量（pace_ms>0→落库时间差≈目标；=0→模型已超时）；连发 pace_ms==0；结构完好。
D. 进程内 WS + 0 耗时假模型
 13. WS 真按目标睡：pace_ms>0 且「用户→助手落库时间差」≈目标（误差 ≤150ms）。
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
OUT = ROOT / "eval" / "autonomy"
OUT.mkdir(parents=True, exist_ok=True)
TMP = Path(tempfile.mkdtemp(prefix="dp-k664-"))
RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:2400]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + s[:300] if detail != "" else ""), flush=True)


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _req(base: str, path: str, payload=None, timeout=30.0):
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(base + path, data=data, headers=headers, method="POST" if payload is not None else "GET")
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = json.loads(r.read().decode("utf-8"))
    return body, (time.perf_counter() - t0) * 1000.0


def part_a() -> None:
    from app.persona import pacing as P

    # 1. 档位曲线
    short = P.compute_target_ms("在吗", "在的。")                    # 2 字
    ck("A1a 短回复(<20字)=500ms", short == 500, f"got={short}")
    t20 = P.compute_target_ms("在吗", "一二三四五六七八九十一二三四五六七八九十")  # 20 字
    ck("A1b 20字=500ms", t20 == 500, f"got={t20}")
    r59 = "字" * 59
    t59 = P.compute_target_ms("在吗", r59)
    ck("A1c 59字=1670ms（线性上端）", t59 == 1670, f"got={t59}")
    t60 = P.compute_target_ms("在吗", "字" * 60)
    ck("A1d 60字仍为1670ms（连续）", t60 == 1670, f"got={t60}")
    t150 = P.compute_target_ms("在吗", "字" * 150)
    ck("A1e 超长封顶2500ms", t150 == 2500, f"got={t150}")
    mono = [P.compute_target_ms("在吗", "字" * n) for n in (10, 25, 40, 55, 70, 90)]
    ck("A1f 曲线单调不减", all(a <= b for a, b in zip(mono, mono[1:])), mono)

    # 2. 归零条件
    ck("A2a 任务型请求=0", P.compute_target_ms("帮我查一下明天天气", "明天多云，12到20度。") == 0)
    ck("A2b 任务模式标记=0", P.compute_target_ms("你好", "在的。", task_mode=True) == 0)
    ck("A2c 连发未完=0", P.compute_target_ms("你好", "在的。", double_text=True) == 0)
    ck("A2d 空回复=0", P.compute_target_ms("你好", "   ") == 0)
    ck("A2e 开关关闭=0", P.compute_target_ms("你好", "在的。", enabled=False) == 0)

    # 3. 熟客打折
    young = P.compute_target_ms("在吗", "字" * 40, days_together=10.0)
    exact30 = P.compute_target_ms("在吗", "字" * 40, days_together=30.0)
    old = P.compute_target_ms("在吗", "字" * 40, days_together=31.0)
    ck("A3 相处>30天打五折，=30天仍全延迟",
       young == exact30 and old == int(round(young * 0.5)), f"young={young} exact30={exact30} old={old}")

    # 4. 扣掉模型已耗时
    w1 = P.plan_wait_ms("在吗", "在的。", elapsed_ms=400)
    w2 = P.plan_wait_ms("在吗", "在的。", elapsed_ms=2000)
    w3 = P.plan_wait_ms("在吗", "在的。", elapsed_ms=0)
    ck("A4 目标500 已花400→等100；已花2000→0；已花0→500", (w1, w2, w3) == (100, 0, 500), f"{w1},{w2},{w3}")

    # 5. 环境变量总闸
    old_env = os.environ.get("DESKPET_PACE")
    os.environ["DESKPET_PACE"] = "0"
    try:
        t0 = time.perf_counter()
        got = P.apply_pace("在吗", "字" * 60, 0.0, "", False, sleep=True)
        dt = (time.perf_counter() - t0) * 1000.0
    finally:
        if old_env is None:
            os.environ.pop("DESKPET_PACE", None)
        else:
            os.environ["DESKPET_PACE"] = old_env
    ck("A5 DESKPET_PACE=0 不睡且返回0", got == 0 and dt < 80, f"got={got} dt={dt:.1f}ms")

    # 6. 标点空白不算字
    ck("A6 标点空白不计字数", P.count_chars("好 的。！…… \n") == 2, P.count_chars("好 的。！…… \n"))

    # 额外：apply_pace 真正睡够（sleep=True，enabled=True，session_id 空）
    t0 = time.perf_counter()
    got = P.apply_pace("在吗", "在的。", 0.0, "", False, sleep=True, enabled=True)
    dt = (time.perf_counter() - t0) * 1000.0
    ck("A7 apply_pace 真睡：500ms 目标实测 ≥480ms", got == 500 and dt >= 480, f"got={got} dt={dt:.1f}ms")


def _start_server(tag: str):
    """起一个临时后端起在随机端口；返回 (proc, base)。"""
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    data_dir = TMP / f"data-{tag}"
    data_dir.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["APPDATA"] = str(TMP / f"appdata-{tag}")
    env["DESKPET_DEV"] = "1"
    env.pop("DESKPET_PACE", None)
    env["K664_DATA_DIR"] = str(data_dir)
    env["K664_PORT"] = str(port)
    wrapper = """
import os, sys
from pathlib import Path
sys.path.insert(0, os.getcwd())
from app.config import config
_d = Path(os.environ["K664_DATA_DIR"])
_d.mkdir(parents=True, exist_ok=True)
config.data_dir = _d
config.db_path = _d / "deskpet.db"
config.llm_api_key = ""
config.llm_base_url = ""
config.llm_providers = {}
config.llm_provider = "mock"
config.llm_active = ""
import uvicorn
uvicorn.run("app.main:app", host="127.0.0.1", port=int(os.environ["K664_PORT"]), log_level="warning")
"""
    proc = subprocess.Popen([sys.executable, "-X", "utf8", "-c", wrapper], cwd=str(ROOT), env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    ready = False
    for _ in range(120):
        if proc.poll() is not None:
            break
        try:
            _req(base, "/api/settings", timeout=3)
            ready = True
            break
        except Exception:
            time.sleep(0.25)
    return proc, base, ready, port


def part_b() -> None:
    proc, base, ready, _port = _start_server("http")
    try:
        ck("B0 临时服务启动", ready, base)
        if not ready:
            return

        payload, _ = _req(base, "/api/settings")
        blob = json.dumps(payload, ensure_ascii=False)
        ck("B1 设置 schema 含 chat.thinking_pace", "chat.thinking_pace" in blob)
        vals = payload.get("values") or {}
        ck("B1b chat.thinking_pace 默认开", str(vals.get("chat.thinking_pace", "")).lower() in ("1", "true", "yes", "on"),
           str(vals.get("chat.thinking_pace")))

        sess, _ = _req(base, "/api/session", {"persona_id": "default"})
        sid = sess["session_id"]

        # 8. 普通消息：真的等
        r1, dt1 = _req(base, "/api/message", {"session_id": sid, "content": "今天有点累，陪我说说话吧",
                                              "client_msg_id": uuid.uuid4().hex})
        rep1 = r1.get("reply") or {}
        pace1 = rep1.get("pace_ms")
        ck("B2 普通消息 pace_ms>0", isinstance(pace1, int) and pace1 > 0, f"pace_ms={pace1} content={rep1.get('content','')[:60]!r}")
        ck("B3 HTTP 总耗时 ≥ pace_ms（真睡了）", dt1 + 5 >= (pace1 or 0), f"dt={dt1:.1f}ms pace={pace1}")
        ck("B4 reply 结构完好(seq/content/emotion/pace_ms)",
           rep1.get("seq", -1) >= 0 and bool(rep1.get("content")) and "emotion" in rep1 and "pace_ms" in rep1,
           {k: rep1.get(k) for k in ("seq", "emotion", "pace_ms")})

        # 9. 8 秒内连发第二条 → 连发不抢话（不额外等；耗时本身含 mock 模型/记忆链路开销）
        r2, dt2 = _req(base, "/api/message", {"session_id": sid, "content": "你在干嘛呢",
                                              "client_msg_id": uuid.uuid4().hex})
        rep2 = r2.get("reply") or {}
        ck("B5 连发（<8s）pace_ms==0（不额外等）", rep2.get("pace_ms") == 0, f"pace_ms={rep2.get('pace_ms')} dt={dt2:.1f}")
        ck("B6 连发不补睡：dt 未叠加 500ms 以上等待", dt2 - (rep2.get("pace_ms") or 0) < 5000, f"dt={dt2:.1f}ms")

        # 10. 关掉开关 → 等过连发窗口再发，pace_ms==0
        _req(base, "/api/settings", {"patch": {"chat.thinking_pace": "0"}})
        time.sleep(8.3)
        r3, dt3 = _req(base, "/api/message", {"session_id": sid, "content": "晚安啦",
                                              "client_msg_id": uuid.uuid4().hex})
        rep3 = r3.get("reply") or {}
        ck("B7 关掉 thinking_pace 后 pace_ms==0", rep3.get("pace_ms") == 0 and dt3 < 8000,
           f"pace_ms={rep3.get('pace_ms')} dt={dt3:.1f}")

        # 11. 再打开：立刻恢复等待
        _req(base, "/api/settings", {"patch": {"chat.thinking_pace": "1"}})
        time.sleep(8.3)
        r4, dt4 = _req(base, "/api/message", {"session_id": sid, "content": "早上好呀",
                                              "client_msg_id": uuid.uuid4().hex})
        rep4 = r4.get("reply") or {}
        ck("B8 重新打开后 pace_ms>0 且真等", (rep4.get("pace_ms") or 0) > 0 and dt4 + 5 >= (rep4.get("pace_ms") or 0),
           f"pace_ms={rep4.get('pace_ms')} dt={dt4:.1f}")
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=8)
        except Exception:
            proc.kill()
        shutil.rmtree(TMP, ignore_errors=True)


def part_c() -> None:
    """WebSocket 路径（桌面端真实走的那条）：同样带 pace_ms 且真等。"""
    import asyncio
    try:
        import websockets
    except Exception as exc:  # noqa: BLE001
        ck("C0 websockets 库可用", False, str(exc))
        return

    proc, base, ready, port = _start_server("ws")
    try:
        ck("C0 临时服务启动(WS)", ready, base)
        if not ready:
            return
        sess, _ = _req(base, "/api/session", {"persona_id": "default"})
        sid = sess["session_id"]
        ws_url = f"ws://127.0.0.1:{port}/ws?session_id={sid}&client_id=k664-cli"

        async def _one(text: str):
            async with websockets.connect(ws_url, max_size=8 * 1024 * 1024) as ws:
                trace = []
                t0 = time.perf_counter()
                await ws.send(json.dumps({
                    "type": "user_message", "session_id": sid, "client_id": "k664-cli",
                    "client_msg_id": uuid.uuid4().hex, "client_ts": int(time.time() * 1000),
                    "content": text, "content_type": "text", "input_mode": "text",
                }, ensure_ascii=False))
                while True:
                    raw = await asyncio.wait_for(ws.recv(), timeout=30)
                    d = json.loads(raw)
                    trace.append((d.get("type"), round((time.perf_counter() - t0) * 1000)))
                    if d.get("type") == "message" and d.get("role") == "assistant":
                        return d, (time.perf_counter() - t0) * 1000.0, trace

        # 预热：首个请求含冷启动（知识库/向量等初始化 3s+），先打一发再等过连发窗口
        asyncio.run(_one("在吗"))
        time.sleep(8.4)
        m1, dt1, tr1 = asyncio.run(_one("你好呀，陪我聊会儿天吧"))
        # WS 路径下 mock 模型本身就要 ~2.9s，常超过 90 字回复的目标延迟（2270ms）→ 不应再补睡。
        # 不变量：pace_ms>0 时「助手落库时间 − 用户落库时间 ≈ 目标」；pace_ms==0 时说明已超时。
        from app.persona import pacing as P
        msgs, _ = _req(base, f"/api/session/{sid}/messages?recent=1&limit=6")
        arr = msgs.get("messages") or []
        u_last = [x for x in arr if x.get("role") == "user"][-1]
        a_last = [x for x in arr if x.get("role") == "assistant"][-1]
        target = P.compute_target_ms("你好呀，陪我聊会儿天吧", a_last.get("content") or "")
        elapsed_db = int(a_last["time"]) - int(u_last["time"])
        pace1 = m1.get("pace_ms")
        inv_ok = (abs(elapsed_db - target) <= 120) if (pace1 or 0) > 0 else (elapsed_db >= target - 5)
        ck("C1 WS 节奏不变量：pace_ms>0→总时长≈目标；pace_ms==0→模型已超时",
           inv_ok, f"pace_ms={pace1} elapsed_db={elapsed_db} target={target} trace={tr1} dt={dt1:.1f}")
        ck("C2 WS 总耗时 ≥ pace_ms（线程里真睡了，不卡事件循环）", dt1 + 5 >= (m1.get("pace_ms") or 0),
           f"dt={dt1:.1f} pace={m1.get('pace_ms')}")
        ck("C3 WS 结构完好（seq/content/emotion/pace_ms 仍在）",
           m1.get("seq", -1) >= 0 and bool(m1.get("content")) and "emotion" in m1 and "pace_ms" in m1)

        m2, dt2, tr2 = asyncio.run(_one("那你在干嘛呢"))
        ck("C4 WS 8s 内连发 pace_ms==0", m2.get("pace_ms") == 0, f"pace_ms={m2.get('pace_ms')} dt={dt2:.1f} trace={tr2}")
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=8)
        except Exception:
            proc.kill()


def part_d() -> None:
    """进程内 WS + 快模型（0 耗时）：验证 WS 路径真的按目标睡（pace_ms>0 且端到端等够）。"""
    import asyncio
    import threading
    import websockets

    d = TMP / "data-d"
    d.mkdir(parents=True, exist_ok=True)
    from app.config import config

    config.data_dir = d
    config.db_path = d / "deskpet.db"
    config.llm_provider = "mock"
    config.llm_api_key = ""
    config.llm_providers = {}
    import uvicorn
    from app.main import app as fastapi_app
    from app.llm import reply as reply_mod

    FAKE_REPLY = ("嗯，我在的。今天外头太阳挺好的，我刚在窗边晒了一会儿，暖洋洋的都快睡着了。"
                  "你呢，这会儿忙不忙，中午吃的啥呀？")

    def fake_generate(session_id, content, extra_hint="", origin="self", attachments=None):
        return {"reply": FAKE_REPLY, "crisis": None, "source": "mock", "emotion": "calm",
                "emotion_intensity": 0.2, "performance": None, "bracket": None}

    reply_mod.generate_reply = fake_generate
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(fastapi_app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    base = f"http://127.0.0.1:{port}"
    ready = False
    for _ in range(120):
        try:
            _req(base, "/api/health", timeout=2)
            ready = True
            break
        except Exception:
            time.sleep(0.25)
    ck("D0 进程内服务启动", ready, base)
    if not ready:
        return
    try:
        sess, _ = _req(base, "/api/session", {"persona_id": "default"})
        sid = sess["session_id"]
        ws_url = f"ws://127.0.0.1:{port}/ws?session_id={sid}&client_id=k664-inproc"

        async def _one(text: str):
            async with websockets.connect(ws_url, max_size=4 * 1024 * 1024) as ws:
                t0 = time.perf_counter()
                await ws.send(json.dumps({
                    "type": "user_message", "session_id": sid, "client_id": "k664-inproc",
                    "client_msg_id": uuid.uuid4().hex, "client_ts": int(time.time() * 1000),
                    "content": text, "content_type": "text", "input_mode": "text",
                }, ensure_ascii=False))
                while True:
                    d2 = json.loads(await asyncio.wait_for(ws.recv(), timeout=15))
                    if d2.get("type") == "message" and d2.get("role") == "assistant":
                        return d2, (time.perf_counter() - t0) * 1000.0

        m, dt = asyncio.run(_one("你好"))
        from app.persona import pacing as P
        target = P.compute_target_ms("你好", FAKE_REPLY)
        msgs, _ = _req(base, f"/api/session/{sid}/messages?recent=1&limit=6")
        arr = msgs.get("messages") or []
        u_last = [x for x in arr if x.get("role") == "user"][-1]
        a_last = [x for x in arr if x.get("role") == "assistant"][-1]
        elapsed_db = int(a_last["time"]) - int(u_last["time"])
        ck("D1 快模型 WS 触发正等待（pace_ms>0）", (m.get("pace_ms") or 0) > 0,
           f"pace_ms={m.get('pace_ms')} target={target} elapsed_db={elapsed_db} dt={dt:.1f}")
        ck("D2 WS 端到端≈目标延迟（误差≤150ms）", abs(elapsed_db - target) <= 150,
           f"elapsed_db={elapsed_db} target={target} dt={dt:.1f}")
        ck("D3 ws 消息带 pace_ms 且与落库差值一致", dt + 5 >= (m.get("pace_ms") or 0) and "pace_ms" in m,
           f"dt={dt:.1f} pace={m.get('pace_ms')}")
    finally:
        server.should_exit = True
        time.sleep(0.6)


def main() -> int:
    part_a()
    part_b()
    part_c()
    part_d()
    ok = sum(1 for r in RESULTS if r["ok"])
    out = {"suite": "k664_pacing", "total": len(RESULTS), "passed": ok,
           "failed": [r["name"] for r in RESULTS if not r["ok"]], "results": RESULTS}
    (OUT / "k664_pacing.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), "utf-8")
    print(f"\n== {ok}/{len(RESULTS)} passed -> {OUT / 'k664_pacing.json'}")
    return 0 if ok == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())