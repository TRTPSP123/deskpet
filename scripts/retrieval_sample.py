"""#70 检索命中率抽样：随机取用户说过的话，看检索能不能捞出东西。

不做"标准答案"打分（那需要人工标注），只量两件客观的事：
  1. 命中率：这些话里有多少能捞出至少一条事件；
  2. 空手率：捞不出来的都是什么样子（打印前几条，方便看是不是"本来就没记过"）。

用法：
    python scripts/retrieval_sample.py            # 抽 60 条
    python scripts/retrieval_sample.py --n 200
"""
from __future__ import annotations

import argparse
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import db  # noqa: E402
from app.memory import ladder  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=60, help="抽多少条用户消息")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--live", action="store_true",
                    help="读装机库（%APPDATA%%\\DeskPet\\data），会先连 -wal 一起拷到临时目录")
    args = ap.parse_args()

    if args.live:
        import os
        import shutil
        import tempfile

        from app.config import config as cfg

        src = Path(os.environ.get("APPDATA", "")) / "DeskPet" / "data"
        if not (src / "deskpet.db").exists():
            print("没找到装机库：", src)
            return 2
        tmp = Path(tempfile.mkdtemp(prefix="dp-sample-"))
        for name in ("deskpet.db", "deskpet.db-wal", "deskpet.db-shm"):
            if (src / name).exists():
                shutil.copy2(src / name, tmp / name)
        cfg.data_dir = tmp
        cfg.db_path = tmp / "deskpet.db"
        print("用装机库副本：", tmp)

    conn = db.get_conn()
    rows = conn.execute(
        "SELECT content FROM messages WHERE role='user' AND status='normal' "
        "AND length(content) BETWEEN 6 AND 120 ORDER BY time DESC LIMIT 4000"
    ).fetchall()
    texts = [r["content"] for r in rows if r["content"]]
    if not texts:
        print("库里没有可抽的用户消息")
        return 0

    sid_row = conn.execute("SELECT id FROM sessions ORDER BY last_active_at DESC LIMIT 1").fetchone()
    session_id = sid_row["id"] if sid_row else ""
    print("抽样会话:", session_id or "(无)")

    random.seed(args.seed)
    sample = random.sample(texts, min(args.n, len(texts)))

    def _related(query: str, what: str) -> bool:
        """粗相关性：查询里的 2-gram 有没有落在记下来的那句话里。

        不算分、不做语义——只要共享一个双字片段就算"沾边"。
        这样能区分"捞回来的是同一件事"和"随便兜底给了一条"。
        """
        text = (what or "").strip()
        if not text:
            return False
        grams = {query[i:i + 2] for i in range(len(query) - 1)}
        grams = {g for g in grams if g.strip()}
        return any(g in text for g in grams)

    got_any = 0
    related = 0
    misses = []
    for text in sample:
        out = ladder.search(session_id, text, depth="shallow")
        items = [e for e in out.get("items", []) if (e.get("what") or "").strip()]
        if items:
            got_any += 1
            if _related(text, items[0].get("what", "")):
                related += 1
                continue
        misses.append(text)

    n = len(sample)
    print(f"抽样 {n} 条 · 有返回 {got_any}（{got_any / n * 100:.1f}%）"
          f" · 首条相关 {related}（{related / n * 100:.1f}%）")
    print("（「有返回」高不代表准：兜底策略几乎总会给一条；看「首条相关」才有意义）")
    if misses:
        print(f"\n没捞到东西的 {len(misses)} 条（前 8 条）：")
        for text in misses[:8]:
            print("  -", text[:60])
    # 已知样例：这几句在库里有对应的事，捞不回来才是 bug
    probes = ["你还记得晚饭那事吗", "我昨天买了个新手机", "我妈住院那事儿"]
    print("\n已知样例（库里有对应事件，捞不回来才算 bug）：")
    for probe in probes:
        got = ladder.search(session_id, probe, depth="shallow")
        items = [e for e in got.get("items", []) if (e.get("what") or "").strip()]
        mark = "✅" if items else "❌"
        first = items[0].get("what", "")[:24] if items else ""
        print(f"  {mark} {probe} → {len(items)} 条 {first}")

    print("\n说明：命中率低不一定是 bug——很多话本来就没有对应的事（闲聊、感慨）。")
    print("     要看的是「明确提过的事」能不能捞回来，那种样例建议手工造在测试里。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
