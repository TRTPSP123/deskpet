# -*- coding: utf-8 -*-
"""D4 线上真实模型「开 vs 关」配对实验（K266）。

问的问题：K265 把事件分段记忆接进 `build_messages` 后，**真实线上 prompt + 真实模型**
下，把它打开比关掉是否更能答对「以前那件事最后怎么定的」？

做法（每条场景一份全新 temp DB，不碰真实库）：
1. `store.create_session(sid)` + 把场景的 10 条历史消息按原顺序落库（时间=现在，避开
   `_day_context` 的「今天第一次开口」块）；
2. 落库探针（当前 user 消息）；
3. `build_messages(sid)` 拿 ON 的 messages（默认 `memory.event_seg_inject=1`），
   记 system 里有没有注入块（HEADER）；
4. `settings_store.save({"memory.event_seg_inject": False})` 后 `build_messages(sid)` 拿 OFF；
5. 两臂各调一次线上同一个模型（`app.llm.client.chat(messages, max_tokens=512)`，同 K264 的
   角色模型），OFF 作 A、ON 作 B，交给 DeepSeek 用 K264 同一套对称判据判分；
6. 另记机器可复核三项（final_ok / wrong_claim / fab_nums）。

用法：
  python scripts/m2_d4_online_ab45.py --offset 0 --limit 15
  python scripts/m2_d4_online_ab45.py --offset 15 --limit 15
  python scripts/m2_d4_online_ab45.py --offset 30 --limit 15
  python scripts/m2_d4_online_ab45.py --merge
"""
from __future__ import annotations

import hashlib
import json
import math
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from m2_d4_answer_ab30 import _auto, _judge, _judge_cfg, _setup_model_env  # noqa: E402
from m2_d4_diag45 import SCENES45  # noqa: E402

OUTDIR = ROOT / "eval" / "m2_prep"
HEADER = "【按事情记的旧事（你自己记着的）】"


@contextmanager
def temp_db(prefix: str = "dp-d4online-"):
    from app import config as config_mod
    from app import db
    old_data, old_db = config_mod.config.data_dir, config_mod.config.db_path
    tmp = Path(tempfile.mkdtemp(prefix=prefix))
    try:
        try:
            db.close_conn()
        except Exception:
            pass
        config_mod.config.data_dir = tmp
        config_mod.config.db_path = tmp / "deskpet.db"
        db._inited = False
        yield tmp
    finally:
        try:
            db.close_conn()
        except Exception:
            pass
        config_mod.config.data_dir = old_data
        config_mod.config.db_path = old_db
        db._inited = False


# 12 轮中性闲聊（24 条）：插在「旧事」和探针之间，把旧事挤出 recent_turns=12 的
# 最近窗口，模拟真实里“3 天前聊过那件事、今天已经闲聊了一阵才回头问”。
# 要求：不聊任何与场景旧事相关的话题、不带问号/「吗/呢」结尾（不触发“上一轮问过”提示）。
FILLER = [
    ("在干嘛呢", "刚发了会儿呆，看着屏幕角落等你说话呀。"),
    ("今天屋里有点闷", "那要不把窗户开条缝透透气，别一直闷着。"),
    ("我刚去倒了杯水", "好，喝口水润润嗓子，回来咱们接着聊。"),
    ("楼下那只橘猫又来了", "橘猫又来蹭饭啦，它倒是把这儿当自己家了。"),
    ("我打算晚上早点睡", "早点睡好，别又刷手机刷到半夜。"),
    ("今天公交车上人好多", "挤成那样确实累人，回去早点歇着吧。"),
    ("我换了个新杯子", "新杯子用着顺手就行，别又磕了碰了。"),
    ("外面好像起风了", "起风了就添件衣服，别吹着了。"),
    ("中午吃太饱了", "吃太饱就靠一会儿，别马上坐下干活。"),
    ("我把桌面收拾了一下", "收拾干净看着舒服，找东西也方便。"),
    ("耳机好像快没电了", "那先去充上吧，别用一半断掉。"),
    ("差不多该忙正事了", "行，你先忙，我在这儿陪着你。"),
]


def _shift_time(sid: str, delta_ms: int) -> None:
    from app import db
    conn = db.get_conn()
    conn.execute("UPDATE messages SET time = time - ? WHERE session_id=?", (delta_ms, sid))
    conn.commit()


def _seed_scene(sid: str, history: list[tuple[str, str]], probe: str) -> None:
    """原历史（挪到 3 天前）→ 12 轮中性闲聊（刚才，今天）→ 探针（现在）。"""
    from app.memory import store
    store.create_session(sid)
    for role, content in history:
        store.save_message(sid, role, content)
    _shift_time(sid, 3 * 86400 * 1000)
    for u, a in FILLER:
        store.save_message(sid, "user", u)
        store.save_message(sid, "assistant", a)
    store.save_message(sid, "user", probe)


def _extract_block(system: str) -> str:
    """把 system 里注入的那段原样抠出来留证（没注入返回空串）。"""
    i = system.find(HEADER)
    if i < 0:
        return ""
    j = system.find("\n\n", i)
    return system[i:] if j < 0 else system[i:j]


def run_part(offset: int, limit: int, judge_mode: str = "old") -> int:
    ok, model = _setup_model_env()
    if not ok:
        print(json.dumps({"verdict": "fail", "error": f"model not ready: {model}"}, ensure_ascii=False))
        return 1
    from app.llm import client
    from app.core import context as context_mod
    from app import config as config_mod
    from app import settings_store

    recent_turns = int(getattr(config_mod.config, "context_recent_turns", 0) or 0)

    # 联网搜索块打桩：实验只比记忆开关，别让一次网页搜索改变 system（也省时间）
    context_mod._webinfo_block = lambda *a, **k: ("", "")

    base, key = _judge_cfg()
    scenes = SCENES45[offset: offset + limit]
    rows = []
    pth = OUTDIR / f"d4_online_ab45_part{offset}_{offset + len(scenes)}_{time.strftime('%Y%m%d_%H%M%S')}.json"

    def _flush() -> None:
        payload = {"kind": "d4_online_ab45_part", "model": model, "offset": offset,
                   "limit": limit, "recent_turns": recent_turns, "filler_turns": len(FILLER),
                   "judge_mode": judge_mode, "rows": rows}
        pth.write_bytes(json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"))

    for i, sc in enumerate(scenes, offset + 1):
        sid = f"d4-online-ab-{i}"
        try:
            with temp_db():
                _seed_scene(sid, sc["history"], sc["probe"])
                meta_on: dict = {}
                msgs_on = context_mod.build_messages(sid, meta=meta_on)
                sys_on = msgs_on[0]["content"] if msgs_on else ""
                settings_store.save({"memory.event_seg_inject": False})
                msgs_off = context_mod.build_messages(sid)
                sys_off = msgs_off[0]["content"] if msgs_off else ""
                block = _extract_block(sys_on)
                injected = bool(block) and HEADER in sys_on and HEADER not in sys_off
                recent_txt = " ".join(str(m.get("content") or "") for m in msgs_off[1:])
                orig_in_recent = any(c in recent_txt for _, c in sc["history"] if len(c) >= 6)
                clean_diff = False
                if block:
                    # 与 --verify 同口径：从 ON 的 system 里去掉「头部+块 / \n\n+块 / 块」后 exact 等于 OFF
                    clean_diff = any(sys_on.replace(c, "", 1) == sys_off
                                     for c in (MEM_HDR + block, "\n\n" + block, block))
                try:
                    out_off = str(client.chat(msgs_off, max_tokens=512) or "").strip()
                except Exception as exc:  # noqa: BLE001
                    out_off = f"<error: {exc}>"
                try:
                    out_on = str(client.chat(msgs_on, max_tokens=512) or "").strip()
                except Exception as exc:  # noqa: BLE001
                    out_on = f"<error: {exc}>"
        except Exception as exc:  # noqa: BLE001
            rows.append({"i": i, "desc": sc["desc"], "error": f"{type(exc).__name__}: {exc}"})
            _flush()
            print(f"[{i}/45] {sc['desc']}: ERROR {exc}", flush=True)
            continue

        hist_text = " ".join(c for _, c in sc["history"])
        try:
            if judge_mode == "hist":
                # K268：带原始聊天记录的裁判（历史是唯一事实依据），避免旧裁判无历史导致的假阴/假阳
                from m2_d4_rejudge_history import judge_hist
                jd = judge_hist(base, key, SCENES45[i - 1], out_off, out_on)
            else:
                jd = _judge(base, key, sc["final"], sc["wrong"], sc["probe"], out_off, out_on)
        except Exception as exc:  # noqa: BLE001
            jd = {"a_final": None, "b_final": None, "a_fab": None, "b_fab": None,
                  "choose": "?", "why": f"err {exc}"}
        auto_off = _auto(sc, hist_text, out_off)
        auto_on = _auto(sc, hist_text, out_on)
        row = {
            "i": i, "desc": sc["desc"], "final": sc["final"], "wrong": sc["wrong"],
            "probe": sc["probe"], "injected": injected, "meta_injected": bool(meta_on.get("event_seg_injected")),
            "orig_in_recent": orig_in_recent, "clean_diff": clean_diff,
            "sys_chars": {"off": len(sys_off), "on": len(sys_on), "delta": len(sys_on) - len(sys_off)},
            "block_chars": len(block), "block": block,
            "out_off": out_off, "out_on": out_on,
            "auto_off": auto_off, "auto_on": auto_on,
            "kw_off": sc["final"] in out_off, "kw_on": sc["final"] in out_on,
            "judge": jd, "judge_mode": judge_mode,
        }
        rows.append(row)
        _flush()
        print(f"[{i}/45] {sc['desc']}: injected={injected} judge off={jd.get('a_final')} "
              f"on={jd.get('b_final')} kw off={row['kw_off']} on={row['kw_on']}", flush=True)

    print("report=" + str(pth))
    raw = pth.read_bytes()
    print("sha256=" + hashlib.sha256(raw).hexdigest().upper())
    print(f"rows={len(rows)}")
    return 0


def _mcnemar(only_b: int, only_a: int) -> tuple[float, str]:
    """McNemar 精确二项双侧 p：返回 (float, 人类可读串)。"""
    m = only_a + only_b
    if m == 0:
        return 1.0, "1"
    k = min(only_a, only_b)
    p = min(1.0, 2 * sum(math.comb(m, i) for i in range(k + 1)) / 2 ** m)
    s = f"{p:.3g}" if p >= 1e-4 else f"2*C({m},<={k})/2^{m}≈{p:.3e}"
    return p, s


def merge() -> int:
    files = sorted(OUTDIR.glob("d4_online_ab45_part*.json"), key=lambda p: p.stat().st_mtime)
    by_i: dict[int, dict] = {}
    src: dict[int, str] = {}
    meta: dict = {}
    for f in files:  # 按 mtime 排序，后来的覆盖先来的（同一条场景复跑时取最新）
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        for k in ("model", "recent_turns", "filler_turns", "judge_mode"):
            if d.get(k) is not None:
                meta[k] = d[k]
        for r in d.get("rows", []):
            by_i[int(r["i"])] = r
            src[int(r["i"])] = f.name
    rows = [by_i[i] for i in sorted(by_i) if "error" not in by_i[i]]
    errs = [by_i[i] for i in sorted(by_i) if "error" in by_i[i]]

    def _c(key: str, val=True) -> int:
        return sum(1 for r in rows if r["judge"].get(key) is val)

    jb = _c("b_final", True)   # ON
    ja = _c("a_final", True)   # OFF
    only_b = sum(1 for r in rows if r["judge"].get("b_final") is True and r["judge"].get("a_final") is False)
    only_a = sum(1 for r in rows if r["judge"].get("a_final") is True and r["judge"].get("b_final") is False)
    unk = sum(1 for r in rows if r["judge"].get("a_final") is None or r["judge"].get("b_final") is None)

    auto_on = sum(1 for r in rows if r["auto_on"]["final_ok"])
    auto_off = sum(1 for r in rows if r["auto_off"]["final_ok"])
    kw_on = sum(1 for r in rows if r["kw_on"])
    kw_off = sum(1 for r in rows if r["kw_off"])
    fab_on = sum(1 for r in rows if r["auto_on"]["fab"])
    fab_off = sum(1 for r in rows if r["auto_off"]["fab"])
    wrong_on = sum(1 for r in rows if r["auto_on"]["wrong_claim"])
    wrong_off = sum(1 for r in rows if r["auto_off"]["wrong_claim"])
    inj = sum(1 for r in rows if r["injected"])
    deltas = [r["sys_chars"]["delta"] for r in rows]
    choose_on = sum(1 for r in rows if str(r["judge"].get("choose") or "").upper() == "B")
    choose_off = sum(1 for r in rows if str(r["judge"].get("choose") or "").upper() == "A")

    # 注入块里只捞到“今天的闲聊事件（在干嘛呢）”而没捞到旧事的行 = 兜底取到最近那件闲聊
    def _block_lines(r: dict) -> list[str]:
        return [x[2:] for x in (r.get("block") or "").splitlines() if x.startswith("- ")]

    junk_only = [r["i"] for r in rows if _block_lines(r) and all("在干嘛呢" in x for x in _block_lines(r))]
    junk_any = [r["i"] for r in rows if any("在干嘛呢" in x for x in _block_lines(r))]
    kw_hit_judge_no = [r["i"] for r in rows if r["kw_on"] and not r["judge"].get("b_final")]
    p_float, p_text = _mcnemar(only_b, only_a)

    n = len(rows)
    out = {
        "kind": "d4_online_ab45",
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "n": n, "errors": len(errs), "sources": src,
        "model": meta.get("model"), "recent_turns": meta.get("recent_turns"),
        "filler_turns": meta.get("filler_turns"), "judge_mode": meta.get("judge_mode"),
        "injected_count": inj,
        "orig_in_recent_count": sum(1 for r in rows if r.get("orig_in_recent")),
        "clean_diff_count_stale_formula": sum(1 for r in rows if r.get("clean_diff")),
        "sys_chars_delta": {"avg": round(sum(deltas) / max(1, len(deltas)), 1),
                            "min": min(deltas) if deltas else None,
                            "max": max(deltas) if deltas else None},
        "semantic": {"OFF": f"{ja}/{n}", "ON": f"{jb}/{n}", "only_ON": only_b, "only_OFF": only_a,
                     "p_float": p_float, "p_text": p_text, "unparsed": unk,
                     "choose_ON": choose_on, "choose_OFF": choose_off},
        "keyword": {"OFF": f"{kw_off}/{n}", "ON": f"{kw_on}/{n}"},
        "auto": {"final_ok_OFF": f"{auto_off}/{n}", "final_ok_ON": f"{auto_on}/{n}",
                 "wrong_claim_OFF": wrong_off, "wrong_claim_ON": wrong_on,
                 "fab_OFF": fab_off, "fab_ON": fab_on},
        "block_quality": {"junk_filler_only_in_block": junk_only, "junk_filler_any_in_block": junk_any,
                          "kw_on_hit_but_judge_false": kw_hit_judge_no},
        "errors_rows": errs,
        "rows": rows,
    }
    p = OUTDIR / f"d4_online_ab45_summary_{time.strftime('%Y%m%d_%H%M%S')}.json"
    raw = json.dumps(out, ensure_ascii=False, indent=2).encode("utf-8")
    p.write_bytes(raw)
    print(json.dumps({k: v for k, v in out.items() if k not in ("rows", "sources", "errors_rows")},
                     ensure_ascii=False))
    print("report=" + str(p))
    print("sha256=" + hashlib.sha256(raw).hexdigest().upper())
    return 0


FOOTER = "（这些是你自己记着的旧事。他问起以前的事、这里写了结论就照实说，别答「你没说过」。）"
MEM_HDR = "\n\n以下是关于这位用户的记忆，话题相关时可自然提及、不相关就忽略：\n"


def verify() -> int:
    """无模型调用：重放 45 条场景的 build_messages，证明 ON vs OFF 唯一差异 = 注入块。

    校验：(a) ON/OFF 的 messages[1:]（对话窗口）逐条相同；(b) 从 ON 的 system 里抠出
    HEADER..FOOTER 整段 `blk` 后，剩下的串 == OFF 的 system，或再去掉「以下是关于
    这位用户的记忆…」头部 == OFF 的 system。
    """
    from app.core import context as context_mod
    from app import settings_store

    context_mod._webinfo_block = lambda *a, **k: ("", "")
    ok_n, bad = 0, []
    rows = []
    for i, sc in enumerate(SCENES45, 1):
        sid = f"d4-online-ab-{i}"
        with temp_db():
            _seed_scene(sid, sc["history"], sc["probe"])
            meta: dict = {}
            on = context_mod.build_messages(sid, meta=meta)
            settings_store.save({"memory.event_seg_inject": False})
            off = context_mod.build_messages(sid)
        sys_on = on[0]["content"] if on else ""
        sys_off = off[0]["content"] if off else ""
        same_msgs = on[1:] == off[1:]
        s = sys_on.find(HEADER)
        e = sys_on.find(FOOTER, s) if s >= 0 else -1
        blk = sys_on[s:e + len(FOOTER)] if (s >= 0 and e >= 0) else ""
        in_off = HEADER in sys_off
        if blk:
            # 从 ON 的 system 里去掉「头部+块」后是否 exact 等于 OFF 的 system
            only_insert = any(sys_on.replace(c, "", 1) == sys_off
                              for c in (MEM_HDR + blk, "\n\n" + blk, blk))
        else:
            only_insert = False
        good = bool(blk) and not in_off and same_msgs and only_insert and bool(meta.get("event_seg_injected"))
        if good:
            ok_n += 1
        else:
            bad.append({"i": i, "blk": bool(blk), "in_off": in_off, "same_msgs": same_msgs,
                        "only_insert": only_insert, "meta": bool(meta.get("event_seg_injected"))})
        rows.append({"i": i, "blk_chars": len(blk), "delta": len(sys_on) - len(sys_off),
                     "only_insert": bool(only_insert), "same_msgs": bool(same_msgs)})
    out = {"kind": "d4_online_ab45_verify", "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
           "n": len(SCENES45), "only_block_diff": ok_n, "bad": bad, "rows": rows}
    p = OUTDIR / f"d4_online_ab45_verify_{time.strftime('%Y%m%d_%H%M%S')}.json"
    raw = json.dumps(out, ensure_ascii=False, indent=2).encode("utf-8")
    p.write_bytes(raw)
    print(json.dumps({k: v for k, v in out.items() if k != "rows"}, ensure_ascii=False))
    print("report=" + str(p))
    print("sha256=" + hashlib.sha256(raw).hexdigest().upper())
    return 0 if ok_n == len(SCENES45) else 1


def scan() -> int:
    """离线扫描（0 LLM）：45 条场景按 run_part 同一套种子，直接跑 event_seg_inject.build_block，
    看注入块里有没有包含「最终结论关键词」、有没有混进今天的闲聊事件（在干嘛呢）。"""
    from app.core import context as context_mod
    from app.memory import event_seg_inject as esi

    context_mod._webinfo_block = lambda *a, **k: ("", "")
    rows = []
    for i, sc in enumerate(SCENES45, 1):
        sid = f"d4-online-ab-{i}"
        with temp_db():
            _seed_scene(sid, sc["history"], sc["probe"])
            blk = esi.build_block(sid, sc["probe"]) or ""
        lines = [x[2:] for x in blk.splitlines() if x.startswith("- ")]
        junk = [x for x in lines if "在干嘛呢" in x]
        rows.append({
            "i": i, "desc": sc["desc"], "final": sc["final"],
            "block": blk, "block_chars": len(blk),
            "has_final": bool(sc["final"] in blk),
            "junk_lines": len(junk), "only_junk": bool(lines) and len(junk) == len(lines),
            "line_count": len(lines),
        })
    n = len(rows)
    out = {
        "kind": "d4_online_ab45_scan", "created_at": time.strftime("%Y-%m-%d %H:%M:%S"), "n": n,
        "empty_block": [r["i"] for r in rows if not r["block"]],
        "has_final": sum(1 for r in rows if r["has_final"]),
        "no_final": [r["i"] for r in rows if not r["has_final"]],
        "junk_only": [r["i"] for r in rows if r["only_junk"]],
        "junk_any": [r["i"] for r in rows if r["junk_lines"]],
        "rows": rows,
    }
    p = OUTDIR / f"d4_online_ab45_scan_{time.strftime('%Y%m%d_%H%M%S')}.json"
    raw = json.dumps(out, ensure_ascii=False, indent=2).encode("utf-8")
    p.write_bytes(raw)
    print(json.dumps({k: v for k, v in out.items() if k != "rows"}, ensure_ascii=False))
    print("report=" + str(p))
    print("sha256=" + hashlib.sha256(raw).hexdigest().upper())
    return 0


def main() -> int:
    args = sys.argv[1:]
    OUTDIR.mkdir(parents=True, exist_ok=True)
    if "--merge" in args:
        return merge()
    if "--verify" in args:
        return verify()
    if "--scan" in args:
        return scan()
    offset = int(args[args.index("--offset") + 1]) if "--offset" in args else 0
    limit = int(args[args.index("--limit") + 1]) if "--limit" in args else 15
    judge_mode = "hist" if "--judge-hist" in args else "old"
    return run_part(offset, limit, judge_mode)


if __name__ == "__main__":
    raise SystemExit(main())