# -*- coding: utf-8 -*-
"""K665/K666 单测（不启服务）：修复阶梯纯逻辑 + 自我参照频控/去重。

运行：python -X utf8 scripts/test_k665_k666_unit.py
输出：eval/autonomy/k665_k666_unit.json
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
OUT = ROOT / "eval" / "autonomy"
OUT.mkdir(parents=True, exist_ok=True)
TMP = Path(tempfile.mkdtemp(prefix="dp-k665u-"))
RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1200]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + s[:240] if detail != "" else ""), flush=True)


def part_repair() -> None:
    from app.persona import repair as RP

    ck("A1 识别理解失败", RP.classify("你刚才不是这么说的吧") == "misunderstood", RP.classify("你刚才不是这么说的吧"))
    ck("A2 识别承诺违背", RP.classify("你答应过我要提醒我的") == "broken_promise", RP.classify("你答应过我要提醒我的"))
    ck("A3 识别执行失败", RP.classify("你根本没帮我查天气") == "failed_exec", RP.classify("你根本没帮我查天气"))
    ck("A4 普通消息不误伤", RP.classify("今天天气真不错") is None and RP.classify("你好呀") is None
       and RP.classify("我们在说电影呢") is None,
       [RP.classify("今天天气真不错"), RP.classify("你好呀"), RP.classify("我们在说电影呢")])

    now = 1_800_000_000_000
    s1 = RP.next_strikes(0, 0, now)
    s2 = RP.next_strikes(s1, now, now + 60_000)
    s3 = RP.next_strikes(s2, now, now + 120_000)
    s4 = RP.next_strikes(s3, now, now + 180_000)
    ck("A5 24h 内 1→2→3 封顶", (s1, s2, s3, s4) == (1, 2, 3, 3), (s1, s2, s3, s4))
    s_reset = RP.next_strikes(3, now, now + RP.WINDOW_MS + 1)
    ck("A6 超过 24h 重置回 1 级", s_reset == 1, s_reset)
    ck("A7 三级文案各不相同且带修复词",
       len(set(RP.LADDER["misunderstood"])) == 3 and "说岔" in RP.LADDER["misunderstood"][0]
       and "对不起" in RP.LADDER["misunderstood"][1] and "我改" in RP.LADDER["misunderstood"][2],
       RP.LADDER["misunderstood"])

    r1, i1 = RP.apply("s-unit", "你刚才不是这么说的", "原始回复", now_ms=now, persist=False)
    ck("A8 apply L1 前缀+信息", r1.endswith("原始回复") and i1 and i1["level"] == 1 and i1["kind"] == "misunderstood", (r1, i1))
    r2, i2 = RP.apply("s-unit", "今天天气不错", "原始回复", now_ms=now, persist=False)
    ck("A9 无信号原样返回", r2 == "原始回复" and i2 is None, (r2, i2))
    r3, i3 = RP.apply("s-unit", "你刚才不是这么说的", "原始回复", now_ms=now, enabled=False, persist=False)
    ck("A10 开关关闭不改", r3 == "原始回复" and i3 is None, (r3, i3))
    r4, i4 = RP.apply("s-unit", "你刚才不是这么说的", "", now_ms=now, persist=False)
    ck("A11 空回复不修", r4 == "" and i4 is None, (r4, i4))
    r5, i5 = RP.apply("s-unit", "你刚才不是这么说的", "等下，我刚才说岔了——原句", now_ms=now, persist=False)
    ck("A12 已有前缀不重复加", r5.count("说岔") == 1 and i5 and i5.get("already"), (r5, i5))


def part_self_ref() -> None:
    from app.config import config

    d = TMP / "data"
    d.mkdir(parents=True, exist_ok=True)
    config.data_dir = d
    config.db_path = d / "deskpet.db"
    from app import db
    from app.memory import store
    from app.persona import self_ref as SR

    ck("B1 配额函数：空窗允许", SR.quota_allow([]) is True)
    ck("B2 配额函数：4 轮已用 2 次→拒", SR.quota_allow([1, 1, 0, 0]) is False and SR.quota_allow([0, 1, 0, 1]) is False)
    ck("B3 配额函数：4 轮用 1 次→允许", SR.quota_allow([1, 0, 0, 0]) is True)

    sid = uuid.uuid4().hex
    store.create_session(sid, "default")
    ck("B4 新会话无旧记忆→None", SR.build_hint(sid) is None)

    conn = db.get_conn()
    now_ms = int(time.time() * 1000)
    old_ts = now_ms - 8 * 86400 * 1000

    _seq = [500]

    def _seed(content: str, ts: int) -> str:
        mid = uuid.uuid4().hex
        _seq[0] += 1
        conn.execute(
            "INSERT INTO messages(id, session_id, seq, role, content, content_type, input_mode, time) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (mid, sid, _seq[0], "user", content, "text", "text", ts),
        )
        conn.commit()
        return mid

    _seed("我下周要去合肥出差三天，帮我记着带充电器", old_ts)
    _seed("最近在学做手冲咖啡，但是水温老是掌握不好", old_ts - 86400 * 1000)
    _seed("书房那盆绿萝是去年搬家的时候朋友送的", old_ts - 2 * 86400 * 1000)
    # 近的（1 天前）不应被选中
    _seed("这条是昨天随口说的不该被想起的话", now_ms - 86400 * 1000)

    h1 = SR.build_hint(sid)
    ck("B5 首次注入：命中旧记忆且非近期", bool(h1) and "昨天" not in h1["text"] and h1["age_days"] >= 7.0, h1)
    ck("B6 hint 文本带频控提示", bool(h1) and "别硬提" in h1["hint"], h1 and h1["hint"][:80])

    h2 = SR.build_hint(sid)
    ck("B7 第二条：换一条旧记忆（不重复上一句）", bool(h2) and h2["msg_id"] != h1["msg_id"], h2)
    h3 = SR.build_hint(sid)
    ck("B8 第3轮：5 轮窗口已用满 2 次→不再注入", h3 is None, h3)
    h4 = SR.build_hint(sid)
    ck("B9 第4轮仍跳过（窗口内仍 2 次）", h4 is None, h4)
    h5 = SR.build_hint(sid)
    ck("B10 第5轮仍跳过（R1–R5 恰为 2 次）", h5 is None, h5)
    h6 = SR.build_hint(sid)
    ck("B11 第6轮：窗口滑出 R1 → 恢复注入第 3 条旧记忆",
       bool(h6) and h6["msg_id"] not in (h1["msg_id"], h2["msg_id"]), h6)

    hoff = SR.build_hint(sid, enabled=False)
    ck("B12 开关关闭→None", hoff is None)


def main() -> int:
    part_repair()
    part_self_ref()
    ok = sum(1 for r in RESULTS if r["ok"])
    out = {"suite": "k665_k666_unit", "total": len(RESULTS), "passed": ok,
           "failed": [r["name"] for r in RESULTS if not r["ok"]], "results": RESULTS}
    (OUT / "k665_k666_unit.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), "utf-8")
    print(f"\n== {ok}/{len(RESULTS)} passed -> {OUT / 'k665_k666_unit.json'}")
    shutil.rmtree(TMP, ignore_errors=True)
    return 0 if ok == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())