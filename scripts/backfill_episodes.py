"""把历史对话回填成事件（episodes）——一次性的、可撤销的（2026-11-20）。

为什么要有这个脚本：
  星图上线时读的是"你说过的话"（`source=messages`），因为 `episodes` 里
  110 条 active 中只有 3 条有标签、10 条有时间——事件层一直是空的。
  "话"和"事"的区别是：话有千句，事只有几十件；没有事，就没有故事线。

怎么判一件"事"（复用既有规则，不另外发明判据）：
  1. `tags.tag_of()` 能挂上 12 个受控标签之一（说明属于某类生活内容）；
  2. `anchor.has_anchor()` 为真（有具体的人 / 时间 / 地点 / 人生节点可回指）——
     这正是记忆层那条后门规则：**短 ≠ 不重要**；
  3. 同一条消息不重复入（`source_ids` 记为 `msg:<id>`，可据此精确回滚）。

写进去的字段：
  what  = 原话前 60 字；tag；when_time = 消息时间；
  salience = 0.60（普通）/ 1.00（人生节点，强制留满）；
  zone = 30 天内 hot，其余 cold；unfinished = 话里有"还没/打算/等我"这类未完成线索；
  source_ids = "msg:<id>"；version = 1。

用法：
    python scripts/backfill_episodes.py --db <库路径>                 # 只出报告（默认）
    python scripts/backfill_episodes.py --db <库路径> --apply         # 真写
    python scripts/backfill_episodes.py --db <库路径> --apply --limit 200
    python scripts/backfill_episodes.py --db <库路径> --rollback      # 删掉这批回填的
"""
from __future__ import annotations

import argparse
import re
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import db  # noqa: E402
from app.memory.anchor import has_anchor, is_life_event  # noqa: E402
from app.memory.tags import tag_of  # noqa: E402
from app.memory.anchor import LIFE_EVENTS  # noqa: E402
from app.tasks.proactive_reason import is_event_statement  # noqa: E402

# 话没说完、事还没落地 → 留着当"未闭合"，星图上会标出来
_PENDING = ("还没", "打算", "准备", "等我", "以后再", "回头", "下周", "明天", "过几天", "要约",
            "要不要", "想不想要", "在想要不要", "纠结")

# 明显不该成事的：测试残留、纯功能指令、空话、教它怎么说话的规矩
_SKIP_PREFIX = ("记忆", "测试", "/", "帮我", "打开", "关掉", "以后", "记住", "别再", "嗯，以后")
_SKIP_ANY = ("叫我", "别记", "说句", "语气", "短点", "别分点")

# 问别人/问新闻的话不是"我经历的事"——星图上是别人家的星，不能写进自己的故事线
_THIRD_PARTY = ("你知道吗", "你知道么", "你知道那", "你怎么看", "你说说", "搜一搜", "搜一下",
                "热点", "新闻", "百科", "是谁", "咋回事", "怎么回事", "真的假的")


def _about_me(text: str) -> bool:
    """这句话是不是在说"我"，而不是在问别人/别人的新闻。"""
    t = text or ""
    if not re.search(r"(我|俺|咱)", t):
        return False
    return not any(q in t for q in _THIRD_PARTY)


def _my_life_event(text: str) -> bool:
    """人生节点词必须贴着"我"：『我辞职了』算，『黄仁勋离职』不算。"""
    t = text or ""
    for w in LIFE_EVENTS:
        for m in re.finditer(re.escape(w), t):
            i = m.start()
            if "我" in t[max(0, i - 8):i]:
                return True
    return False


def _dedup_key(text: str) -> str:
    """同一句话反复问很多遍（『黄仁勋离职你知道吗』×7）只算一件。"""
    return re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]", "", text or "")[:14]



# K299：请求指令 / 角色扮演 / 无问号疑问句也不是"我经历的事"
_REQUEST = ("你能帮我", "能不能帮我", "可以帮我", "帮我", "麻烦你", "请帮我", "给我讲", "扮演我", "假设你", "假装你")
_UNCERTAIN_Q = ("到底如何", "到底怎么样", "到底怎么回事", "到底是不是", "到底在哪", "到底多少", "怎么样啊", "怎么回事啊")


def _not_event(text: str) -> bool:
    """回填侧守卫：在 is_event_statement 之上再挡请求/扮演/无问号疑问。"""
    t = re.sub(r"\s+", "", str(text or ""))
    if not is_event_statement(t):
        return True
    if t.startswith("但") or any(q in t for q in _REQUEST) or any(q in t for q in _UNCERTAIN_Q):
        return True
    return t.endswith(("吗", "么", "吧", "呢"))


def _now_ms() -> int:
    return int(time.time() * 1000)


def _clean(text: str) -> str:
    t = " ".join((text or "").split())
    return t[:60]


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="把历史对话回填成事件")
    ap.add_argument("--db", required=True, help="deskpet.db 的完整路径")
    ap.add_argument("--apply", action="store_true", help="真写（默认只出报告）")
    ap.add_argument("--rollback", action="store_true", help="删掉 source_ids 以 msg: 开头的事件")
    ap.add_argument("--limit", type=int, default=300, help="最多写多少条事件（默认 300）")
    ap.add_argument("--days", type=int, default=180, help="只看最近多少天的消息（默认 180）")
    a = ap.parse_args(argv)

    from app.config import config as cfg
    p = Path(a.db).expanduser().resolve()
    if not p.exists():
        print(f"库不存在：{p}")
        return 2
    cfg.data_dir = p.parent
    cfg.db_path = p
    conn = db.get_conn()

    if a.rollback:
        n = conn.execute("SELECT COUNT(*) FROM episodes WHERE source_ids LIKE 'msg:%'").fetchone()[0]
        print(f"将删除 {n} 条回填事件（source_ids LIKE 'msg:%'）")
        if a.apply:
            with db._lock:
                conn.execute("DELETE FROM episodes WHERE source_ids LIKE 'msg:%'")
                conn.commit()
            print("已删除。")
        else:
            print("（只是预演，加 --apply 才真删）")
        return 0

    since = _now_ms() - a.days * 86400_000
    rows = conn.execute(
        "SELECT id, content, time, session_id, emotion FROM messages "
        "WHERE role='user' AND status='normal' AND content!='' AND time>=? "
        "ORDER BY time ASC",
        (since,),
    ).fetchall()
    print(f"候选消息 {len(rows)} 条（最近 {a.days} 天）")

    # 旧回填里同一消息可能存成裸 message_id，也可能带 "msg:" 前缀：归一化后去重
    exist: set[str] = set()
    for _r in conn.execute("SELECT source_ids FROM episodes WHERE source_ids != ''").fetchall():
        _s = str(_r["source_ids"] or "").strip()
        if _s:
            exist.add(_s[4:] if _s.startswith("msg:") else _s)

    now = _now_ms()
    picked: list[dict] = []
    # 既有事件文本也参与去重：真实库里同一段对话可能有多份副本（不同 session/message id）
    seen: set[str] = {
        _dedup_key(_r["what"] or "")
        for _r in conn.execute("SELECT what FROM episodes WHERE what IS NOT NULL AND what != ''").fetchall()
    }
    for r in rows:
        text = (r["content"] or "").strip()
        if len(text) < 6 or text.startswith(_SKIP_PREFIX):
            continue
        if any(w in text for w in _SKIP_ANY):
            continue
        # K299 下沉：疑问句 / 回忆反问 / 半截因果从句 / 请求指令 / 角色扮演不是"我经历的事"
        if _not_event(text):
            continue
        if not _about_me(text):
            continue
        tag = tag_of(text)
        if not tag:
            continue
        if not has_anchor(text):
            continue
        raw_id = str(r["id"])
        key = f"msg:{raw_id}"
        if raw_id in exist or key in exist or raw_id in seen or key in seen:
            continue
        dk = _dedup_key(text)
        if dk in seen:
            continue
        seen.add(raw_id)
        seen.add(key)
        seen.add(dk)
        life = _my_life_event(text)
        sal = 1.0 if life else 0.60
        pending = any(w in text for w in _PENDING)
        picked.append({
            "id": uuid.uuid4().hex,
            "session_id": r["session_id"] or "",
            "what": _clean(text),
            "when_time": r["time"],
            "tag": tag,
            "salience": sal,
            "confidence": 0.9 if life else 0.7,
            "unfinished": 1 if pending else 0,
            "zone": "hot" if (now - (r["time"] or 0)) < 30 * 86400_000 else "cold",
            "source_ids": key,
            "life": life,
        })

    # 人生节点优先，其次按时间
    picked.sort(key=lambda e: (not e["life"], e["when_time"]))
    picked = picked[: max(1, a.limit)]

    from collections import Counter
    dist = Counter(e["tag"] for e in picked)
    print(f"够格成事的 {len(picked)} 条；标签分布：" +
          "、".join(f"{k}{v}" for k, v in dist.most_common()))
    print(f"其中人生节点 {sum(1 for e in picked if e['life'])} 条、未闭合 {sum(1 for e in picked if e['unfinished'])} 条")
    print("\n前 12 条预览：")
    for e in picked[:12]:
        mark = "★" if e["life"] else " "
        pend = "…" if e["unfinished"] else " "
        day = time.strftime("%m-%d", time.localtime(e["when_time"] / 1000))
        print(f" {mark}{pend} {day} [{e['tag']}] {e['what']}")

    if not a.apply:
        print("\n（这是报告。要真写加 --apply；写前先 tools_backup.py backup \"回填事件前\"）")
        return 0

    with db._lock:
        for e in picked:
            conn.execute(
                "INSERT INTO episodes(id, session_id, who, when_time, what, result, unfinished, "
                "source_ids, salience, confidence, version, zone, tag, last_accessed_at, "
                "created_at, status) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (e["id"], e["session_id"], "user", e["when_time"], e["what"], "", e["unfinished"],
                 e["source_ids"], e["salience"], e["confidence"], 1, e["zone"], e["tag"], now,
                 now, "active"),
            )
        conn.commit()
    print(f"\n已写入 {len(picked)} 条事件。回滚：--rollback --apply")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
