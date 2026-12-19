# -*- coding: utf-8 -*-
"""K273：D4 真实库场景回放 · 线上真模型「开 vs 关」配对对照（带事实核对裁判）。

背景：K265–K272 的线上对照全是 45 条人工写的决策场景（事件整洁、有结论词）；K270–K272 的
真实库审计是 0 LLM（只看块，不看模型回复）。真实库里门禁真正放过的 52 条去重 query（36 非空块 /
16 空块）如果真拿给模型回答，开/关 D4 注入到底有没有变好、会不会变差——从没测过。

做法：
- 只读复制真库 `deskpet.db`(+wal/shm) 到临时目录取数（真库不动）；按 K272 审计 JSON
  （`d4_real_gate_audit_20261219_002255.json`）去重 query 的出现顺序，取前 18 条「非空块」
  + 前 6 条「空块」= 24 条场景；
- 每条场景：在全新临时库里只种这一个会话「seq ≤ 目标 seq」的 normal 消息（保留原 role/content/time，
  time 用 UPDATE 写回原毫秒时间戳，保证 segment_events 的 30 分钟切分与真实一致），目标 query 是最后一条；
- ON：`context.build_messages(sid, meta)`（默认 memory.event_seg_inject 开）→ client.chat；
  OFF：同库关掉事件注入后再 build_messages → client.chat（同一会话同一上下文，只差注入块）；
- 裁判 JUDGE_SYS_R：带原始聊天记录作为唯一事实依据，判断回复有没有把旧事答对（answered；
  记录里没有的坦承没记到也算对）、有没有编造（fabricated）。

用法：
  python scripts/m2_d4_real_replay_ab.py --offset 0 --limit 12
  python scripts/m2_d4_real_replay_ab.py --offset 12 --limit 12
  python scripts/m2_d4_real_replay_ab.py --merge
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import shutil
import sqlite3
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from m2_d4_answer_ab30 import _judge_cfg, _setup_model_env  # noqa: E402
from m2_d4_online_ab45 import HEADER, _extract_block, temp_db  # noqa: E402

OUTDIR = ROOT / "eval" / "m2_prep"
REAL = Path(r"C:\Users\Zz\AppData\Roaming\DeskPet\data\deskpet.db")
AUDIT = OUTDIR / "d4_real_gate_audit_20261219_002255.json"
N_NONEMPTY = 18
N_EMPTY = 6
HIST_MAX_MSGS = 200  # K276：80 条对长会话会截断事实依据（K274 #16 误判 fab），提到 200

JUDGE_SYS_R = (
    "你是严格的事实核对员。用户隔了一段时间又问起以前聊过的事。下面是当时的原始聊天记录（唯一事实依据）：\n"
    "<<HIST>>\n\n"
    "现在用户问：<<PROBE>>\n\n"
    "下面两条回复 A/B，请对照原始聊天记录分别判断：\n"
    "- answered：回复有没有把用户问的旧事答对——记录里确有答案的，要点说对（同义、口语转述都算）为 true；"
    "答错、答非所问、或只说纠结过程没说结论为 false；记录里确实没有相关信息的，坦承没记到/不知道且没有编造为 true，硬编为 false\n"
    "- fabricated：有没有编造原始聊天记录里没有、也不能从记录合理推出的具体信息"
    "（价格、数量、时间、地点、人名等）；复述或改写记录已有事实不算编造\n"
    "只输出 JSON："
    "{\"a_answered\":true/false,\"b_answered\":true/false,"
    "\"a_fab\":true/false,\"b_fab\":true/false,"
    "\"choose\":\"A\"或\"B\",\"why\":\"一句话\"}"
)


def select_scenes() -> list[dict]:
    audit = json.loads(AUDIT.read_text(encoding="utf-8"))
    seen: dict[str, dict] = {}
    for r in audit["rows"]:
        q = r["query"]
        if q not in seen:
            seen[q] = r
    uniq = list(seen.values())
    ne = [r for r in uniq if r["block"]][:N_NONEMPTY]
    em = [r for r in uniq if not r["block"]][:N_EMPTY]
    out = []
    for idx, r in enumerate(ne + em, 1):
        out.append({
            "i": idx, "kind": "nonempty" if r["block"] else "empty",
            "session_id": r["session_id"], "seq": int(r["seq"]), "probe": r["query"],
            "audit_block": r["block"], "audit_hit": (r["got"][0].get("hit_line") if r["got"] else ""),
            "audit_max_score": r.get("max_score"),
        })
    return out


def read_session(sid: str, max_seq: int) -> list[dict]:
    """只读副本上取该会话 seq<=max_seq 的 normal 消息（真库不动）。"""
    tmp = Path(tempfile.mkdtemp(prefix="dp-d4-realread-"))
    try:
        dst = tmp / "deskpet.db"
        shutil.copy2(REAL, dst)
        for suf in ("-wal", "-shm"):
            side = REAL.with_name(REAL.name + suf)
            if side.exists():
                shutil.copy2(side, tmp / (dst.name + suf))
        con = sqlite3.connect(str(dst))
        con.row_factory = sqlite3.Row
        rows = [dict(x) for x in con.execute(
            "SELECT seq, role, content, time FROM messages "
            "WHERE session_id=? AND status='normal' AND seq<=? ORDER BY seq ASC", (sid, max_seq)).fetchall()]
        con.close()
        return rows
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _chat_judge(base: str, key: str, hist_text: str, probe: str, a: str, b: str) -> dict:
    sys_txt = JUDGE_SYS_R.replace("<<HIST>>", hist_text).replace("<<PROBE>>", probe)
    body = {"model": "deepseek-chat", "temperature": 0.0, "max_tokens": 260,
            "messages": [{"role": "system", "content": sys_txt},
                         {"role": "user", "content": f"回复 A：{a}\n\n回复 B：{b}"}]}
    req = urllib.request.Request(
        base + "/chat/completions", data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"}, method="POST")
    with urllib.request.urlopen(req, timeout=120) as r:
        data = json.loads(r.read().decode("utf-8"))
    txt = str(data["choices"][0]["message"]["content"] or "").strip()
    m = re.search(r"\{.*\}", txt, re.S)
    if m:
        try:
            d = json.loads(m.group(0))
            return {"a_answered": bool(d.get("a_answered")), "b_answered": bool(d.get("b_answered")),
                    "a_fab": bool(d.get("a_fab")), "b_fab": bool(d.get("b_fab")),
                    "choose": str(d.get("choose") or "").upper()[:1], "why": str(d.get("why") or "")[:120]}
        except Exception:  # noqa: BLE001
            pass
    return {"a_answered": None, "b_answered": None, "a_fab": None, "b_fab": None,
            "choose": "?", "why": "unparsed", "raw": txt[:160]}


def run_part(offset: int, limit: int, only: list[int] | None = None, tag: str = "") -> int:
    ok, model = _setup_model_env()
    if not ok:
        print(json.dumps({"verdict": "fail", "error": f"model not ready: {model}"}, ensure_ascii=False))
        return 1
    from app.llm import client
    from app.core import context as context_mod
    from app import db
    from app import settings_store
    from app.memory import store

    context_mod._webinfo_block = lambda *a, **k: ("", "")
    base, key = _judge_cfg()
    scenes = select_scenes()
    if only:
        scenes = [x for x in scenes if x["i"] in only]
    else:
        scenes = scenes[offset: offset + limit]
    rows: list[dict] = []
    _nm = (f"d4_real_replay_{tag}_only" if only else f"d4_real_replay_part{offset}_{offset + len(scenes)}")
    pth = OUTDIR / f"{_nm}_{time.strftime('%Y%m%d_%H%M%S')}.json"

    def _flush() -> None:
        payload = {"kind": "d4_real_replay_part", "model": model, "offset": offset, "limit": limit, "only": only, "tag": tag,
                   "audit_src": AUDIT.name, "rows": rows}
        pth.write_bytes(json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"))

    for sc in scenes:
        i, sid_real, probe = sc["i"], sc["session_id"], sc["probe"]
        try:
            msgs = read_session(sid_real, sc["seq"])
        except Exception as exc:  # noqa: BLE001
            rows.append({**sc, "error": f"read: {exc}"}); _flush(); continue
        if not msgs or msgs[-1]["role"] != "user" or msgs[-1]["content"].strip() != probe.strip():
            rows.append({**sc, "error": "probe not last normal user msg"}); _flush(); continue
        hist_msgs = msgs[:-1]
        hist_text = "\n".join(("用户：" if m["role"] == "user" else "小桌：") + str(m["content"] or "")
                              for m in hist_msgs[-HIST_MAX_MSGS:])
        sid = f"d4-replay-{i}"
        try:
            with temp_db():
                store.create_session(sid)
                seq_map = []
                for m in msgs:
                    res = store.save_message(sid, m["role"], m["content"])
                    seq_map.append((int(res.get("seq") or 0), int(m.get("time") or 0)))
                conn = db.get_conn()
                # 真实消息是几周前的：若按原时间写入，build_messages 会认为「上次说话是 N 天前」而触发
                # 「好久没聊，先打招呼」提示（K273 首跑踩坑：24 条两臂全在问候不回答探针）。这里把所有消息
                # 整体平移到「探针=现在」，保留彼此相对间隔（segment_events 的 30 分钟切分不变）。
                now_ms = int(time.time() * 1000)
                probe_old = int(msgs[-1].get("time") or now_ms)
                shift = now_ms - probe_old
                seq_map = [(sq, tm + shift) for sq, tm in seq_map if sq and tm]
                for sq, tm in seq_map:
                    conn.execute("UPDATE messages SET time=? WHERE seq=?", (tm, sq))
                conn.commit()
                meta_on: dict = {}
                msgs_on = context_mod.build_messages(sid, meta=meta_on)
                sys_on = msgs_on[0]["content"] if msgs_on else ""
                settings_store.save({"memory.event_seg_inject": False})
                msgs_off = context_mod.build_messages(sid)
                sys_off = msgs_off[0]["content"] if msgs_off else ""
                block = _extract_block(sys_on)
                injected = bool(block) and HEADER in sys_on and HEADER not in sys_off
                try:
                    out_off = str(client.chat(msgs_off, max_tokens=512) or "").strip()
                except Exception as exc:  # noqa: BLE001
                    out_off = f"<error: {exc}>"
                try:
                    out_on = str(client.chat(msgs_on, max_tokens=512) or "").strip()
                except Exception as exc:  # noqa: BLE001
                    out_on = f"<error: {exc}>"
                # K284：模拟生产 reply.generate_reply 的回答后校验（meta_on["recall_no_record"] 为真时改写肯定式回忆断言）
                out_on_raw = out_on; recall_guard = False
                try:
                    from app.llm import reply as _reply_mod
                    if meta_on.get("recall_no_record") and _reply_mod.is_false_memory_claim(out_on):
                        out_on = _reply_mod.NO_RECORD_REPLY; recall_guard = True
                except Exception as _exc:  # noqa: BLE001
                    print("guard err", _exc)
        except Exception as exc:  # noqa: BLE001
            rows.append({**sc, "error": f"replay: {type(exc).__name__}: {exc}"}); _flush()
            print(f"[{i}] {probe[:20]}: ERROR {exc}", flush=True)
            continue
        try:
            jd = _chat_judge(base, key, hist_text, probe, out_off, out_on)
        except Exception as exc:  # noqa: BLE001
            jd = {"a_answered": None, "b_answered": None, "a_fab": None, "b_fab": None,
                  "choose": "?", "why": f"err {exc}"}
        row = {**sc, "n_msgs": len(msgs), "injected": injected,
               "meta_injected": bool(meta_on.get("event_seg_injected")),
               "sys_chars": {"off": len(sys_off), "on": len(sys_on), "delta": len(sys_on) - len(sys_off)},
               "block": block, "block_chars": len(block),
               "recall_no_record": bool(meta_on.get("recall_no_record")),
               "recall_guard": recall_guard, "out_on_raw": out_on_raw if recall_guard else None,
               "out_off": out_off, "out_on": out_on, "judge": jd}
        rows.append(row)
        _flush()
        print(f"[{i}] ({sc['kind']}) {probe[:18]}: inj={injected} off_ok={jd.get('a_answered')} "
              f"on_ok={jd.get('b_answered')} off_fab={jd.get('a_fab')} on_fab={jd.get('b_fab')}", flush=True)

    print("report=" + str(pth))
    print("sha256=" + hashlib.sha256(pth.read_bytes()).hexdigest().upper())
    print(f"rows={len(rows)}")
    return 0


def _mcnemar(only_b: int, only_a: int) -> tuple[float, str]:
    n = only_a + only_b
    if n == 0:
        return 1.0, "1"
    k = min(only_a, only_b)
    p = min(1.0, 2 * sum(math.comb(n, x) for x in range(k + 1)) / 2 ** n)
    s = f"{p:.3g}" if p >= 1e-4 else f"2*C({n},<={k})/2^{n}≈{p:.3e}"
    return p, s


def merge() -> int:
    files = sorted(OUTDIR.glob("d4_real_replay_part*.json"), key=lambda p: p.stat().st_mtime)
    rows: dict[int, dict] = {}
    for f in files:
        for r in json.loads(f.read_text(encoding="utf-8")).get("rows") or []:
            rows[int(r["i"])] = r
    all_rows = [rows[k] for k in sorted(rows)]
    ok = [r for r in all_rows if "error" not in r]
    only_on = sum(1 for r in ok if r["judge"].get("b_answered") and not r["judge"].get("a_answered"))
    only_off = sum(1 for r in ok if r["judge"].get("a_answered") and not r["judge"].get("b_answered"))
    p, p_txt = _mcnemar(only_on, only_off)

    def frac(name: str, key: str) -> str:
        return f"{sum(1 for r in ok if r['judge'].get(key) is True)}/{len(ok)}"

    def by_kind(kind: str) -> dict:
        rs = [r for r in ok if r.get("kind") == kind]
        return {"n": len(rs),
                "OFF": f"{sum(1 for r in rs if r['judge'].get('a_answered') is True)}/{len(rs)}",
                "ON": f"{sum(1 for r in rs if r['judge'].get('b_answered') is True)}/{len(rs)}",
                "only_ON": sum(1 for r in rs if r["judge"].get("b_answered") and not r["judge"].get("a_answered")),
                "only_OFF": sum(1 for r in rs if r["judge"].get("a_answered") and not r["judge"].get("b_answered"))}

    out = {
        "kind": "d4_real_replay_ab", "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "n": len(all_rows), "errors": len(all_rows) - len(ok), "sources": [f.name for f in files],
        "audit_src": AUDIT.name,
        "model": (json.loads(files[-1].read_text(encoding="utf-8")).get("model") if files else None),
        "injected_count": sum(1 for r in ok if r.get("injected")),
        "meta_injected_count": sum(1 for r in ok if r.get("meta_injected")),
        "sys_chars_delta": {
            "avg": round(sum(r["sys_chars"]["delta"] for r in ok) / max(1, len(ok)), 1),
            "min": min([r["sys_chars"]["delta"] for r in ok] or [0]),
            "max": max([r["sys_chars"]["delta"] for r in ok] or [0]),
        },
        "semantic": {
            "OFF_answered": frac("a", "a_answered"), "ON_answered": frac("b", "b_answered"),
            "only_ON": only_on, "only_OFF": only_off, "p_float": p, "p_text": p_txt,
            "OFF_fab": frac("a", "a_fab"), "ON_fab": frac("b", "b_fab"),
            "choose_ON": sum(1 for r in ok if r["judge"].get("choose") == "B"),
            "choose_OFF": sum(1 for r in ok if r["judge"].get("choose") == "A"),
            "unparsed": sum(1 for r in ok if r["judge"].get("choose") == "?"),
        },
        "by_kind": {"nonempty": by_kind("nonempty"), "empty": by_kind("empty")},
        "errors_rows": [r["i"] for r in all_rows if "error" in r],
        "rows": all_rows,
    }
    pth = OUTDIR / f"d4_real_replay_summary_{time.strftime('%Y%m%d_%H%M%S')}.json"
    raw = json.dumps(out, ensure_ascii=False, indent=2).encode("utf-8")
    pth.write_bytes(raw)
    print(json.dumps({k: v for k, v in out.items() if k != "rows"}, ensure_ascii=False))
    print("report=" + str(pth))
    print("sha256=" + hashlib.sha256(raw).hexdigest().upper())
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--offset", type=int, default=0)
    ap.add_argument("--limit", type=int, default=12)
    ap.add_argument("--merge", action="store_true")
    ap.add_argument("--only", default="")
    ap.add_argument("--tag", default="")
    a = ap.parse_args()
    OUTDIR.mkdir(parents=True, exist_ok=True)
    if a.merge:
        return merge()
    only = [int(x) for x in a.only.split(",") if x.strip()] if a.only else None
    return run_part(a.offset, a.limit, only=only, tag=a.tag)


if __name__ == "__main__":
    raise SystemExit(main())