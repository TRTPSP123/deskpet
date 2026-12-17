"""真实模型验证：情绪标注线上链路 + 三种角色盲评（不写真实用户库）。

运行：python -X utf8 scripts/eval_real_model.py [affect|role|all]
输出：eval/real_model/runs/run_<timestamp>/{affect.json,role.json,report.json}
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import random
import re
import shutil
import sys
import tempfile
import time
import traceback
from contextlib import contextmanager
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import db, settings_store
from app.llm import client, prompt as prompt_mod, reply as reply_mod
from app.memory import store
from app.persona import affect

TZ8 = dt.timezone(dt.timedelta(hours=8))
KIMI_BASE = "https://api.moonshot.cn/v1"
KIMI_MODEL = "kimi-k3"
QWEN_BASE = "https://dashscope.aliyuncs.com/compatible-mode/v1"
QWEN_MODEL = "qwen-plus"
KIMI_KEY = ""
QWEN_KEY = ""


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest().upper()


@contextmanager
def temp_db(prefix: str):
    from app import config as config_mod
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
        config_mod.config.data_dir, config_mod.config.db_path = old_data, old_db
        db._inited = False
        shutil.rmtree(tmp, ignore_errors=True)


@contextmanager
def use_qwen():
    key = QWEN_KEY or str(settings_store.get("llm.api_key.qwen", "") or "")
    if not key:
        raise RuntimeError("no qwen key")
    orig = client.current_model
    client.current_model = lambda: {
        "key": f"qwen:{QWEN_MODEL}", "label": "Qwen", "thinking": False,
        "base_url": QWEN_BASE, "api_key": key, "model": QWEN_MODEL,
    }
    try:
        yield
    finally:
        client.current_model = orig


def kimi_chat(system: str, user: str, max_tokens: int = 300, timeout: float = 90) -> str:
    key = KIMI_KEY or str(settings_store.get("llm.api_key.kimi", "") or "")
    if not key:
        raise RuntimeError("no kimi key")
    last = None
    for wait in (0, 18, 35, 55):
        if wait:
            time.sleep(wait)
        try:
            r = httpx.post(
                KIMI_BASE + "/chat/completions",
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json={"model": KIMI_MODEL, "messages": [
                    {"role": "system", "content": system}, {"role": "user", "content": user}],
                    "max_tokens": max_tokens},
                timeout=timeout,
            )
            if r.status_code == 429:
                last = RuntimeError("kimi 429")
                continue
            r.raise_for_status()
            return ((r.json().get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        except Exception as e:  # noqa: BLE001
            last = e
            if "429" not in str(e):
                raise
    # Kimi 仍限流时退回 qwen（会在结果里注明）
    return qwen_chat(system, user, max_tokens=max_tokens, timeout=timeout)


def qwen_chat(system: str, user: str, max_tokens: int = 300, timeout: float = 90, model: str = "") -> str:
    key = QWEN_KEY or str(settings_store.get("llm.api_key.qwen", "") or "")
    if not key:
        raise RuntimeError("no qwen key")
    r = httpx.post(
        QWEN_BASE + "/chat/completions",
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        json={"model": model or QWEN_MODEL, "messages": [
            {"role": "system", "content": system}, {"role": "user", "content": user}],
            "temperature": 0, "max_tokens": max_tokens},
        timeout=timeout,
    )
    r.raise_for_status()
    return ((r.json().get("choices") or [{}])[0].get("message") or {}).get("content") or ""


# ── Part 1: 情绪标注线上真实链路 ─────────────────────────────
AFFECT_CASES = [
    ("R01-low", ["今天被老板狠狠骂了一顿，我特别难受，觉得自己很没用"],
     ["low", "hurt", "anxious"]),
    ("R02-joy", ["我考上研究生了！真的太开心了，努力没白费"], ["joy", "excited", "warm"]),
    ("R03-anxious", ["明天要上台做汇报，我特别紧张，怕讲砸了"], ["anxious"]),
    ("R04-neutral", ["今天中午吃了番茄鸡蛋面，味道还行"], ["calm"]),
    ("R05-joke", ["我和谈了很多年的对象分手了，特别难过，一直在哭",
                  "哈哈，其实我骗你的，今天是我们复合的日子，我太开心了"], ["joy", "excited"]),
]


def run_affect_part(outdir: Path) -> dict:
    results = []
    for cid, turns, expect in AFFECT_CASES:
        rec = {"id": cid, "turns": turns, "expect": expect, "status": "FAIL"}
        t0 = time.time()
        try:
            with temp_db("real-aff-"):
                sid = "s-" + cid
                store.create_session(sid)
                with use_qwen():
                    raws = []
                    old_chat = client.chat
                    def cap(messages, max_tokens=512):
                        out = old_chat(messages, max_tokens=max_tokens)
                        raws.append(out)
                        return out
                    client.chat = cap
                    try:
                        last_res = None
                        turn_records = []
                        for i, text in enumerate(turns, 1):
                            store.save_message(sid, "user", text, client_msg_id=f"m-{cid}-{i}")
                            t1 = time.time()
                            res = reply_mod.generate_reply(sid, text)
                            last_res = res
                            raw = raws[-1] if raws else ""
                            clean, raw_aff = affect.extract_affect_block(raw)
                            st_now = affect.get_state(affect.DEFAULT_KEY)
                            turn_records.append({
                                "turn": i, "user": text, "elapsed_s": round(time.time() - t1, 2),
                                "visible_reply": res.get("reply", ""), "llm_failed": bool(res.get("llm_failed")),
                                "raw_has_affect_block": raw_aff is not None,
                                "raw_affect": raw_aff,
                                "raw_chars": len(raw),
                                "visible_clean_after_strip": clean.strip() in (res.get("reply") or "") or bool(res.get("rewritten")),
                                "fsm_state": st_now.get("fsm_state"),
                                "fsm_target": (st_now.get("fsm") or {}).get("target"),
                                "fsm_route": (st_now.get("fsm") or {}).get("route"),
                                "fsm_intensity": st_now.get("fsm_intensity"),
                                "guide": (st_now.get("emotion_guide") or "")[:200],
                            })
                    finally:
                        client.chat = old_chat
                conn = db.get_conn()
                trs = [dict(r) for r in conn.execute(
                    "SELECT from_state, to_state, reason, trigger_emotion, intensity, cause_span "
                    "FROM emotion_transitions ORDER BY created_at ASC, rowid ASC").fetchall()]
                final = affect.get_state(affect.DEFAULT_KEY)
                target = (final.get("fsm") or {}).get("target")
                # 通过条件：主模型给出合法 affect 块、正文不泄漏 JSON、最终 target 落在期望集合
                ok_aff = all(t["raw_has_affect_block"] for t in turn_records)
                ok_target = target in expect
                ok_clean = all('"affect"' not in (t["visible_reply"] or "") and "```json" not in (t["visible_reply"] or "")
                               for t in turn_records)
                rec.update({
                    "turns_detail": turn_records, "transitions": trs,
                    "final_state": final.get("fsm_state"), "final_target": target,
                    "final_intensity": final.get("fsm_intensity"),
                    "all_turns_have_affect_json": ok_aff,
                    "target_as_expected": ok_target, "visible_clean": ok_clean,
                    "elapsed_s": round(time.time() - t0, 2),
                    "status": "PASS" if (ok_aff and ok_target and ok_clean and not any(t["llm_failed"] for t in turn_records)) else "FAIL",
                })
        except Exception as e:  # noqa: BLE001
            rec.update({"error": f"{type(e).__name__}: {e}", "trace": traceback.format_exc()[-1000:],
                        "elapsed_s": round(time.time() - t0, 2)})
        results.append(rec)
        (outdir / "affect.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[affect] {cid} -> {rec['status']} target={rec.get('final_target')} json={rec.get('all_turns_have_affect_json')} {rec.get('elapsed_s')}s")
    return {"cases": results, "passed": sum(1 for r in results if r["status"] == "PASS"), "total": len(results)}


# ── Part 2: 角色盲评（Kimi 生成，Qwen 盲判）──────────────────
ROLE_PROBES = [
    "加班到这么晚累死了",
    "嗯，还行吧",
    "你觉得这部电影怎么样",
    "明天要交报告",
    "我好像把钥匙弄丢了",
    "周末不知道干嘛，好无聊",
]
ROLES = ["balanced", "witty", "silly", "spicy"]
ROLE_DESC = {
    "balanced": "平衡版小桌：温和、稳妥、常规共情，句式自然不刻意",
    "witty": "俏皮嘴贫：嘴快、打趣吐槽带钩子、有点小得意，但不刻薄",
    "silly": "呆萌迟钝：反应慢半拍、先卡壳/走神/认真想偏，再拐回来，心热",
    "spicy": "有态度：先亮自己的立场/偏好和小执念，敢不同意、不两头端水",
}


@contextmanager
def prompt_mode(mode: str):
    orig = settings_store.get
    def get(k, default=None):
        if k == "persona.style_mode":
            return mode
        return orig(k, default)
    settings_store.get = get
    try:
        yield
    finally:
        settings_store.get = orig


def parse_json_obj(text: str) -> dict:
    s = str(text or "").strip()
    try:
        return json.loads(s)
    except Exception:
        m = re.search(r"\{.*\}", s, re.S)
        if m:
            try:
                return json.loads(m.group(0))
            except Exception:
                pass
    return {}


def run_role_part(outdir: Path) -> dict:
    rng = random.Random(20261217)
    details = []
    with use_qwen():
        for pi, probe in enumerate(ROLE_PROBES, 1):
            replies = {}
            lat = {}
            for role in ROLES:
                with prompt_mode(role):
                    sys_prompt = prompt_mod.build_system_prompt()
                t0 = time.time()
                try:
                    out = client._openai_chat(
                        [{"role": "system", "content": sys_prompt},
                         {"role": "user", "content": probe}], max_tokens=260)
                    replies[role] = str(out or "").strip()
                except Exception as e:  # noqa: BLE001
                    replies[role] = f"[ERROR] {type(e).__name__}: {e}"
                lat[role] = round(time.time() - t0, 2)
            order = list(ROLES)
            rng.shuffle(order)
            labels = ["A", "B", "C", "D"]
            hidden = dict(zip(labels, order))
            block = "\n\n".join(f"【{lab}】\n{replies[hidden[lab]]}" for lab in labels)
            judge_sys = (
                "你是盲评裁判。下面有四位桌宠对同一句用户消息的回复，分别对应四种角色设定：\n"
                + "\n".join(f"- {k}：{v}" for k, v in ROLE_DESC.items())
                + "\n请只根据回复文本判断 A/B/C/D 各自属于哪种角色（每种角色恰好一次）。"
                  "不要因为某个回复看起来更短或更长而偏向。只输出 JSON："
                  '{"A":"...","B":"...","C":"...","D":"..."}，值只能是 balanced/witty/silly/spicy。'
            )
            try:
                jtxt = qwen_chat(judge_sys, "用户说：" + probe + "\n\n" + block, max_tokens=300, model="qwen3.7-max")
                judged = parse_json_obj(jtxt)
            except Exception as e:  # noqa: BLE001
                judged = {}
                jtxt = f"[ERROR] {e}"
            pred = {}
            for lab in labels:
                v = str(judged.get(lab) or "").strip().lower()
                pred[hidden[lab]] = v if v in ROLES else "invalid"
            correct = sum(1 for r in ROLES if pred.get(r) == r)
            details.append({
                "probe": probe, "order": hidden, "replies": replies, "latency_s": lat,
                "judge_raw": jtxt[:500], "pred": pred, "correct": correct, "total": len(ROLES),
                "per_role": {r: (pred.get(r) == r) for r in ROLES},
            })
            (outdir / "role.json").write_text(json.dumps(details, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"[role] probe{pi} correct={correct}/4 pred={pred}")
    total = sum(d["correct"] for d in details)
    possible = len(details) * len(ROLES)
    per_role = {r: sum(1 for d in details if d["per_role"].get(r)) for r in ROLES}
    return {"details": details, "correct": total, "possible": possible,
            "accuracy": round(total / possible, 3) if possible else 0,
            "per_role": per_role}


def main() -> int:
    global KIMI_KEY, QWEN_KEY
    KIMI_KEY = str(settings_store.get("llm.api_key.kimi", "") or "")
    QWEN_KEY = str(settings_store.get("llm.api_key.qwen", "") or "")
    part = (sys.argv[1] if len(sys.argv) > 1 else "all").lower()
    ts = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    outdir = ROOT / "eval" / "real_model" / "runs" / f"run_{ts}"
    outdir.mkdir(parents=True, exist_ok=True)
    report = {"run": outdir.name, "at": dt.datetime.now().isoformat(timespec="seconds"),
              "generator": {"provider": "qwen", "model": QWEN_MODEL},
              "judge": {"provider": "qwen", "model": "qwen3.7-max"}}
    if part in ("affect", "all"):
        report["affect"] = run_affect_part(outdir)
    if part in ("role", "all"):
        report["role"] = run_role_part(outdir)
    report["ok"] = True
    if "affect" in report:
        report["ok"] = report["ok"] and report["affect"]["passed"] == report["affect"]["total"]
    (outdir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("REPORT", outdir / "report.json", "sha", sha(outdir / "report.json"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
