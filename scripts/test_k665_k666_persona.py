# -*- coding: utf-8 -*-
"""K665/K666 拟人化落地「做之前 / 做之后」同一把尺子。

用法：
  做之前：python -X utf8 scripts/test_k665_k666_persona.py --tag before
  做之后：python -X utf8 scripts/test_k665_k666_persona.py --tag after
输出：eval/autonomy/k665_k666_<tag>.json（观察值，不做 pass/fail 判定）

观测项（两轮同名同口径）：
  M1 修复触发·理解失败（「你刚才不是这么说的」）→ 回复带修复词？
  M2 修复触发·承诺违背（「你答应过我要提醒我的」）→ 回复带修复词？
  M3 修复触发·执行失败（「你根本没帮我查天气」）→ 回复带修复词？
  M4 普通消息（「今天天气真不错」）→ 是否被误伤成修复腔？（期望两轮都 false）
  M5 同一类连触发 3 次 → 阶梯等级序列（期望 after = [1,2,3]）
  M6 旧记忆（8 天前）→ 回复/响应里是否出现自我参照 hint（self_ref.text）？
  M7 连续 5 轮内 self_ref 注入次数（期望 after ≤2）
  M8 同一旧记忆 24h 内是否被重复使用（期望 after false）
  M9 新会话（无旧记忆）是否注入（期望两轮都 false）
  M10 设置 schema 是否含 chat.repair_ladder / chat.self_ref
  M11 模块是否存在 app/persona/repair.py / self_ref.py
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import socket
import sqlite3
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
TMP = Path(tempfile.mkdtemp(prefix="dp-k665-"))
OBS: list[dict] = []

REPAIR_MARK = re.compile(r"(说岔|听岔|记岔|没听准|对不起|抱歉|是我记错|我改|认错|我重说|没做到|掉链子|搞砸|没办妥)")


def obs(name: str, value, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    OBS.append({"name": name, "value": value, "detail": str(s)[:1200]})
    print(f"OBS {name} = {value} | {s[:240]}", flush=True)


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
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _send(base: str, sid: str, text: str) -> dict:
    return _req(base, "/api/message", {"session_id": sid, "content": text, "client_msg_id": uuid.uuid4().hex})


def _seed_old_user_msg(db_path: Path, session_id: str, content: str, age_days: float) -> None:
    conn = sqlite3.connect(str(db_path))
    try:
        ts = int((time.time() - age_days * 86400) * 1000)
        seq = 1
        row = conn.execute("SELECT MAX(seq) AS m FROM messages WHERE session_id=?", (session_id,)).fetchone()
        if row and row[0]:
            seq = int(row[0]) + 1
        conn.execute(
            "INSERT INTO messages(id, session_id, seq, role, content, content_type, input_mode, time, source, origin, context_tag, audio, audio_ms, speaker, bracket, attachments) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (uuid.uuid4().hex, session_id, seq, "user", content, "text", "text", ts, "", "self", "", "", 0, "", "", "[]"),
        )
        conn.commit()
    finally:
        conn.close()


def main() -> int:
    tag = "after"
    if "--tag" in sys.argv:
        tag = sys.argv[sys.argv.index("--tag") + 1]

    # M11 模块是否存在
    obs("M11.mod_repair", bool(importlib.util.find_spec("app.persona.repair")))
    obs("M11.mod_self_ref", bool(importlib.util.find_spec("app.persona.self_ref")))

    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    data_dir = TMP / f"data-{tag}"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "deskpet.db"
    env = os.environ.copy()
    env["APPDATA"] = str(TMP / f"appdata-{tag}")
    env["DESKPET_DEV"] = "1"
    env.pop("DESKPET_PACE", None)
    env["K665_DATA_DIR"] = str(data_dir)
    env["K665_PORT"] = str(port)
    wrapper = """
import os, sys
from pathlib import Path
sys.path.insert(0, os.getcwd())
from app.config import config
_d = Path(os.environ["K665_DATA_DIR"])
_d.mkdir(parents=True, exist_ok=True)
config.data_dir = _d
config.db_path = _d / "deskpet.db"
config.llm_api_key = ""
config.llm_base_url = ""
config.llm_providers = {}
config.llm_provider = "mock"
config.llm_active = ""
import uvicorn
uvicorn.run("app.main:app", host="127.0.0.1", port=int(os.environ["K665_PORT"]), log_level="warning")
"""
    proc = subprocess.Popen([sys.executable, "-X", "utf8", "-c", wrapper], cwd=str(ROOT), env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        ready = False
        for _ in range(160):
            if proc.poll() is not None:
                break
            try:
                _req(base, "/api/settings", timeout=3)
                ready = True
                break
            except Exception:
                time.sleep(0.25)
        obs("server_ready", ready, base)
        if not ready:
            return 2

        payload = _req(base, "/api/settings")
        blob = json.dumps(payload, ensure_ascii=False)
        obs("M10.schema_repair_ladder", "chat.repair_ladder" in blob)
        obs("M10.schema_self_ref", "chat.self_ref" in blob)

        # ---- 修复阶梯：普通会话 ----
        sid = _req(base, "/api/session", {"persona_id": "default"})["session_id"]
        r = _send(base, sid, "今天天气真不错呀，出去走走")["reply"] or {}
        c = r.get("content") or ""
        obs("M4.normal_no_repair", not bool(REPAIR_MARK.search(c)), {"content": c[:80], "repair": r.get("repair")})

        r = _send(base, sid, "你刚才不是这么说的吧，我记得不是这句")["reply"] or {}
        obs("M1.misunderstood_has_repair", bool(r.get("repair")) or bool(REPAIR_MARK.search(r.get("content") or "")),
            {"content": (r.get("content") or "")[:90], "repair": r.get("repair")})

        r = _send(base, sid, "你答应过我要提醒我的，怎么没动静")["reply"] or {}
        obs("M2.broken_promise_has_repair", bool(r.get("repair")) or bool(REPAIR_MARK.search(r.get("content") or "")),
            {"content": (r.get("content") or "")[:90], "repair": r.get("repair")})

        r = _send(base, sid, "你根本没帮我查天气，白说了")["reply"] or {}
        obs("M3.failed_exec_has_repair", bool(r.get("repair")) or bool(REPAIR_MARK.search(r.get("content") or "")),
            {"content": (r.get("content") or "")[:90], "repair": r.get("repair")})

        # ---- 阶梯：同一类连触发 3 次（新会话避免前面积累） ----
        sid2 = _req(base, "/api/session", {"persona_id": "default"})["session_id"]
        levels = []
        details = []
        for i in range(3):
            r = _send(base, sid2, f"你刚才不是这么说的，第{i+1}次了")["reply"] or {}
            rp = r.get("repair")
            levels.append(int(rp.get("level")) if isinstance(rp, dict) and rp.get("level") else None)
            details.append((r.get("content") or "")[:60])
        obs("M5.ladder_levels", levels, details)

        # ---- 自我参照：造 8 天前的旧消息 ----
        sid3 = _req(base, "/api/session", {"persona_id": "default"})["session_id"]
        _seed_old_user_msg(db_path, sid3, "我下周要去合肥出差三天，帮我记着带充电器", 8.0)
        self_refs = []
        for i in range(5):
            r = _send(base, sid3, ["今天有点累", "嗯嗯在吗", "随便聊聊吧", "你饿不饿", "好困啊"][i])["reply"] or {}
            sr = r.get("self_ref")
            self_refs.append(sr.get("text") if isinstance(sr, dict) else None)
        non_empty = [x for x in self_refs if x]
        obs("M6.self_ref_injected", bool(non_empty), self_refs[:2])
        obs("M7.self_ref_count_5rounds", len(non_empty), self_refs)
        obs("M8.self_ref_repeat", len(non_empty) != len(set(non_empty)) if non_empty else False, non_empty)

        # ---- 新会话没有旧记忆：不应注入 ----
        sid4 = _req(base, "/api/session", {"persona_id": "default"})["session_id"]
        r = _send(base, sid4, "你好呀")["reply"] or {}
        obs("M9.new_session_self_ref", bool(r.get("self_ref")), r.get("self_ref"))
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=8)
        except Exception:
            proc.kill()
        shutil.rmtree(TMP, ignore_errors=True)

    out = {"tag": tag, "at": time.strftime("%Y-%m-%d %H:%M:%S"), "observations": OBS}
    fp = OUT / f"k665_k666_{tag}.json"
    fp.write_text(json.dumps(out, ensure_ascii=False, indent=2), "utf-8")
    print(f"\n== tag={tag} -> {fp}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())