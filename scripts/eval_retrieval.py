"""检索评估集（2026-11-28）：50 问，量表化"它到底记不记得"。

为什么要有：改检索（FTS 权重、门槛、线程折叠）很容易"这边好了那边坏了"，
没有固定题集就只能凭感觉。这个脚本每次都在**真库副本**上跑，
不碰线上库、不写记忆（副本来回重建）。

用法：
  python -X utf8 scripts/eval_retrieval.py            # 跑 50 问，打印命中率
  python -X utf8 scripts/eval_retrieval.py --verbose   # 额外打印每问召回内容
"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# 12 个手写问法（贴近真人说话），期望关键词是"事件里应该出现的东西"
HANDWRITTEN = [
    ("你还记得我说过想养猫吗", ["猫", "团团"]),
    ("我最近在忙什么", ["副业", "升职", "工作", "客户"]),
    ("上次聊的那本书叫什么", ["书", "小说", "文章"]),
    ("我妈身体怎么样了", ["妈", "身体", "医院"]),
    ("我升职的事你还记得吗", ["升职"]),
    ("青岛那边有什么好吃的", ["青岛", "海鲜"]),
    ("上上周末我去哪了", ["南京"]),
    ("我爸身体最近怎么样", ["我爸", "身体"]),
    ("我膝盖怎么了", ["膝盖"]),
    ("我结婚了吗", ["结婚"]),
    ("成都这边天气如何", ["成都", "降温", "天冷"]),
    ("姑姑来过吗", ["姑姑", "青岛"]),
]

# 自动出题：从真库里挑"有信息量"的事件，用它的核心词造问句
AUTO_TEMPLATES = [
    "你还记得{kw}吗",
    "{kw}那件事是怎么回事",
    "我之前说{kw}，你还记得吗",
]


def _copy_db() -> Path:
    src = Path(os.path.expandvars(r"%APPDATA%\DeskPet\data\deskpet.db"))
    tmp = Path(tempfile.gettempdir()) / "deskpet_eval.db"
    if tmp.exists():
        tmp.unlink()
    a = sqlite3.connect(str(src))
    b = sqlite3.connect(str(tmp))
    a.backup(b)
    b.close()
    a.close()
    return tmp


def _keywords(what: str, n: int = 2) -> list[str]:
    from app.memory.retrieve import STOP_WORDS
    from app.core import tokenizer

    time_noise = {"今天", "昨天", "明天", "最近", "现在", "目前", "晚上", "下午",
                 "上午", "刚才", "之前", "以前", "当时", "那天", "这会儿"}
    words = [w for w in tokenizer.tokenize(what or "").split()
             if len(w) >= 2 and w not in STOP_WORDS and w not in time_noise]
    words.sort(key=lambda w: -len(w))
    out = []
    for w in words:
        if w not in out:
            out.append(w)
    return out[:n]


def main() -> int:
    tmp = _copy_db()
    from app.config import config
    config.db_path = tmp
    from app.memory import retrieve

    conn = sqlite3.connect(str(tmp))
    sid = conn.execute(
        "SELECT session_id, COUNT(*) n FROM messages GROUP BY session_id ORDER BY n DESC LIMIT 1"
    ).fetchone()[0]

    # 自动题：优先挑"显著、句子够长"的事件，避免拿"记住这个说法"凑数
    rows = conn.execute(
        "SELECT what, salience FROM episodes WHERE status='active' AND length(what)>=8 "
        "ORDER BY salience DESC, when_time DESC LIMIT 60"
    ).fetchall()
    cases = [{"q": q, "expect": exp, "kind": "手写"} for q, exp in HANDWRITTEN]
    idx = 0
    for what, _s in rows:
        if len(cases) >= 50:
            break
        kws = _keywords(what, 2)
        if not kws:
            continue
        tmpl = AUTO_TEMPLATES[idx % len(AUTO_TEMPLATES)]
        idx += 1
        cases.append({"q": tmpl.format(kw=kws[0]), "expect": [kws[0]], "kind": "自动", "source": what[:30]})

    verbose = "--verbose" in sys.argv
    hits = {1: 0, 3: 0, 5: 0}
    fails = []
    for c in cases:
        got = retrieve.recall_episodes(sid, c["q"], top=5)
        texts = [(g.get("what") or "") for g in got[:5]]
        rank = None
        for i, t in enumerate(texts, 1):
            if any(k and k in t for k in c["expect"]):
                rank = i
                break
        if rank:
            for k in hits:
                if rank <= k:
                    hits[k] += 1
        else:
            fails.append((c["q"], c["expect"], texts[:2]))
        if verbose:
            mark = "✅" if rank else "❌"
            print(f"{mark} [{c['kind']}] {c['q']}")
            for i, t in enumerate(texts[:3], 1):
                print(f"     {i}. {t[:70]}")

    n = len(cases)
    print("=" * 40)
    print(f"题量 {n}（手写 {len(HANDWRITTEN)} + 自动 {n - len(HANDWRITTEN)}）")
    for k in (1, 3, 5):
        print(f"  hit@{k}: {hits[k]}/{n} = {hits[k] * 100 // n}%")
    if fails:
        print("\n未命中（前 8 条）：")
        for q, exp, got in fails[:8]:
            print(f"  「{q}」期望 {exp} → 实际 {got}")
    return 0 if hits[5] >= n * 0.7 else 1


if __name__ == "__main__":
    raise SystemExit(main())
