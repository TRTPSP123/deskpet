# -*- coding: utf-8 -*-
"""D4 事件分段线上注入 自检（0 LLM / 0 网络）。

验的是「融合进 prompt、可关、不越权」：
1. 开关开 → build_messages 的 system 里出现【按事情记的旧事】且含相关事件；
2. 融合不替换 → 注入块拿掉后，剩余 system 与关掉开关时一致；
3. 开关关（settings_store.save 写 "0"）→ 不再注入；
4. degraded=True → 不注入；
5. 长度上限 → 注入块正文 ≤ 220 字；
6. 锁词许可门 → 锁住「杭州」后注入块里不再出现杭州（行级剔除）；
7. 异常安全 → build_block 抛错时 build_messages 仍正常返回、不注入；
8. 开关解析 → "0"/"False" 都算关（顺带验 event_seg_shadow.enabled 的修复）。
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


@contextmanager
def temp_db(prefix: str = "dp-d4inject-"):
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


SEED = [
    ("我想换个工作，纠结要不要去杭州", "杭州那边机会多一点，但你现在的房租便宜。"),
    ("主要是工资差挺多，能多三成", "多三成是不少，不过杭州生活成本也高一些。"),
    ("你帮我算一下，到手能剩多少", "粗略算下来，扣掉房租通勤，可能只多一成。"),
    ("那我还是先不动了，等明年再看", "先不动也行，攒点作品再跳更稳。"),
    ("对了，我妈最近身体不太好", "那确实要多留意，是哪里不舒服？"),
    ("就是老毛病，血压高", "高血压要按时吃药，别让她自己停。"),
    ("我打算下个月回去一趟", "回去一趟能盯着她检查，比电话里问有用。"),
    ("工作那边请假好请吗", "年假还有五天，请三天应该没问题。"),
]
QUERY = "之前聊到杭州工作那件事，后来是怎么定的？"


def seed(session_id: str, gap_seconds: int = 60, days_ago: int = 3) -> None:
    from app import db
    from app.memory import store
    con = db.get_conn()
    now_ms = int(time.time() * 1000)
    con.execute("INSERT OR IGNORE INTO sessions(id, created_at, last_active_at) VALUES (?,?,?)",
                (session_id, now_ms, now_ms))
    con.commit()
    # K275：默认把旧事挪到 3 天前（出了最近对话窗口），不然「近窗去重」会正确地不注入
    base = now_ms - days_ago * 86400 * 1000
    for i, (u, a) in enumerate(SEED):
        store.save_message(session_id, "user", u)
        store.save_message(session_id, "assistant", a)
        con = db.get_conn()
        # K275：原来只改了 MAX(seq) 那一条（assistant），user 行还留在“现在”；改为这一轮两条一起挪
        con.execute("UPDATE messages SET time=? WHERE seq IN ("
                    "SELECT seq FROM messages WHERE session_id=? ORDER BY seq DESC LIMIT 2)",
                    (base + i * gap_seconds * 1000, session_id))
        con.commit()
    # 当前这句：刚发出去的提问（已落库，build_messages 读最后一条 user 当 query）
    store.save_message(session_id, "user", QUERY)


def main() -> int:
    out: dict = {"checks": {}, "verdict": "fail"}
    with temp_db() as tmp:
        from app import db, settings_store
        from app.core import context as context_mod
        from app.memory import event_seg_inject as esi
        from app.settings_store import save as save_settings

        sid = "sess-d4-inject"
        seed(sid)
        con = db.get_conn()
        # 打桩联网搜索块，避免自检触发真实网络请求（只影响噪声与耗时，不影响断言）
        saved_web = getattr(context_mod, "_webinfo_block", None)
        context_mod._webinfo_block = lambda *a, **k: ("", "")
        # 预置一条旧的受控记忆，用来验“融合不替换”：旧块仍在，新块只是追加
        from app.memory import m1_claims as m1c
        m1c.add_claim(con, content="他在杭州工作，最近在考虑换工作", permission="use_implicit",
                      topic_key="work_city", source_type="user_stated")

        # 1. 开关开（默认）→ 注入
        msgs_on = context_mod.build_messages(sid)
        sys_on = msgs_on[0]["content"]
        blk = esi.build_block(sid, QUERY)
        out["checks"]["on_injected"] = {
            "ok": bool(blk) and esi.HEADER in sys_on and "杭州" in sys_on and "原话" in sys_on,
            "block_chars": len(blk), "has_header": esi.HEADER in sys_on,
            "has_hangzhou": "杭州" in sys_on,
        }
        out["checks"]["old_block_kept"] = {
            "ok": "<memory_claims_data>" in sys_on and "在考虑换工作" in sys_on,
            "has_latte": "在考虑换工作" in sys_on,
        }

        # 5. 长度上限
        body_lines = [ln[2:] for ln in blk.splitlines() if ln.startswith("- ")]
        body_chars = sum(len(x) for x in body_lines)
        out["checks"]["cap"] = {"ok": 0 < body_chars <= esi.MAX_CHARS,
                                "body_chars": body_chars, "max": esi.MAX_CHARS}

        # 线上门：日常句（不在问以前的事）不注入；45 条“问旧事”探针全部能过门
        daily = ["在吗", "今天好累啊", "晚安", "哈哈哈", "晚上吃什么", "今天天气怎么样",
                 "周末去哪玩", "推荐部电影呗", "我有点困了", "明天要开会", "午饭吃啥",
                 "你好呀", "讲个笑话", "今天加班到九点", "有点想吃火锅", "你睡了吗",
                 "刚下班", "外面下雨了", "电脑好卡", "帮我想个名字", "我是不是胖了",
                 "最近在追剧", "好无聊啊", "最后我选了牛肉面", "最后定了跑步"]
        daily_hit = [q for q in daily if esi.build_block(sid, q)]
        out["checks"]["gate_daily_absent"] = {"ok": not daily_hit, "daily_n": len(daily),
                                              "leaked": daily_hit}
        try:
            sys.path.insert(0, str(ROOT / "scripts"))
            from m2_d4_answer_ab30 import SCENES
            from m2_d4_diag45 import EXTRA
            probes = [s["probe"] for s in list(SCENES) + list(EXTRA)]
            miss = [p for p in probes if not esi.wants_recall(p)]
            out["checks"]["gate_probes_all"] = {"ok": len(probes) == 45 and not miss,
                                                 "probes": len(probes), "missed": miss}
        except Exception as exc:  # noqa: BLE001
            out["checks"]["gate_probes_all"] = {"ok": False, "error": str(exc)}

        # 3. 开关关 → 不再注入
        save_settings({"memory.event_seg_inject": False})
        msgs_off = context_mod.build_messages(sid)
        sys_off = msgs_off[0]["content"]
        out["checks"]["off_absent"] = {
            "ok": esi.HEADER not in sys_off and esi.build_block(sid, QUERY) == "",
            "still_has_header": esi.HEADER in sys_off,
        }

        # 2. 融合不替换：注入块是「\n\n + 注入块」追加在旧记忆块之后；
        #    把它拿掉后应与关掉开关时的 system 完全一致，且旧记忆（拿铁）在开/关两侧都在。
        rest = sys_on.replace("\n\n" + blk, "", 1)
        same = rest.rstrip("\n") == sys_off.rstrip("\n")
        old_in_on = ("<memory_claims_data>" in sys_on and "在考虑换工作" in sys_on)
        old_in_off = ("<memory_claims_data>" in sys_off and "在考虑换工作" in sys_off)
        out["checks"]["fusion_not_replacement"] = {
            "ok": bool(same) and old_in_on and old_in_off and (esi.HEADER not in rest),
            "rest_len": len(rest), "off_len": len(sys_off),
            "len_delta": len(sys_on) - len(sys_off),
            "old_block_in_both": (old_in_on and old_in_off),
            "removed_exactly_one_block": (blk not in rest),
        }

        # 4. degraded=True → 不注入
        msgs_deg = context_mod.build_messages(sid, degraded=True)
        sys_deg = msgs_deg[0]["content"] if msgs_deg else ""
        save_settings({"memory.event_seg_inject": True})
        out["checks"]["degraded_absent"] = {"ok": esi.HEADER not in sys_deg}

        # 6. 锁词许可门：锁住「杭州」→ 注入行被剔除（build_block 本身不过滤，过滤在 context 的 filter_text_for_prompt）
        from app.memory import m1_claims as m1c
        lid = m1c.add_lock(con, scope_type="topic", scope_key="杭州", raw_text="杭州")
        blk_locked = esi.build_block(sid, QUERY)
        sys_locked = context_mod.build_messages(sid)[0]["content"]
        out["checks"]["lock_filtered"] = {
            "ok": ("杭州" not in sys_locked) and (esi.HEADER in sys_locked)
                  and (esi.HEADER in blk_locked),
            "hangzhou_in_system": "杭州" in sys_locked,
            "header_alive": esi.HEADER in sys_locked,
            "raw_block_still_has_hangzhou": "杭州" in blk_locked,
            "block_after_lock": blk_locked[:80],
        }
        m1c.release_lock(con, lid)
        sys_released = context_mod.build_messages(sid)[0]["content"]
        out["checks"]["lock_released"] = {"ok": "杭州" in sys_released}

        # 7. 异常安全：build_block 抛错也不影响 build_messages
        orig = esi.build_block
        esi.build_block = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
        try:
            msgs_err = context_mod.build_messages(sid)
            out["checks"]["error_safe"] = {"ok": bool(msgs_err) and esi.HEADER not in msgs_err[0]["content"]}
        finally:
            esi.build_block = orig

        # 8. 开关解析：字符串 "0"/"False" 都算关
        from app.memory import event_seg_shadow as ess
        out["checks"]["truthy_parse"] = {
            "ok": (esi._truthy("0", True) is False and esi._truthy("False", True) is False
                   and esi._truthy("1", False) is True and ess._truthy("0", True) is False
                   and ess._truthy("False", True) is False),
        }
        settings_store.set("ui.event_seg_shadow", False)
        out["checks"]["shadow_switch_off"] = {"ok": ess.enabled() is False}
        settings_store.set("ui.event_seg_shadow", True)

        # K275 近窗去重（放在最后做：新种今天的消息会改变跨会话 familiarity 等全局计数）
        sid_recent = "sess-d4-recent"
        seed(sid_recent, days_ago=0)
        blk_recent = esi.build_block(sid_recent, QUERY)
        out["checks"]["recent_window_no_dup"] = {"ok": blk_recent == "", "block_chars": len(blk_recent)}

        out["system_chars"] = {"on": len(sys_on), "off": len(sys_off),
                               "injected": len(sys_on) - len(sys_off)}
        out["db"] = str(tmp)

    checks = out["checks"]
    out["verdict"] = "pass" if all(v.get("ok") for v in checks.values()) else "fail"
    outdir = ROOT / "eval" / "m2_prep"
    outdir.mkdir(parents=True, exist_ok=True)
    p = outdir / f"d4_inject_selftest_{time.strftime('%Y%m%d_%H%M%S')}.json"
    raw = json.dumps(out, ensure_ascii=False, indent=2).encode("utf-8")
    p.write_bytes(raw)
    import hashlib
    print(json.dumps({"verdict": out["verdict"], "checks": checks,
                      "system_chars": out["system_chars"], "report": str(p),
                      "sha256": hashlib.sha256(raw).hexdigest().upper()}, ensure_ascii=False))
    return 0 if out["verdict"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())