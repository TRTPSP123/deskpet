"""跨会话召回评测：当前会话空着，看能不能从别的会话捞回旧事。

这是“评测工具”，不是用户功能。它只跑临时库，不碰装机库。
用例分两组：
- 词面组：问法和事实至少共享 2 个实义字，当前跨会话 FTS 应该能捞回；
- 改写组：只换说法、几乎不共享实词，用来暴露“没有语义召回”的真实上限。

跑法：
  python -X utf8 scripts/eval_cross_session.py
  python -X utf8 scripts/eval_cross_session.py --verbose
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

LEXICAL = [
    ("我养了一只叫团团的橘猫。", "团团是什么猫", "团团"),
    ("我下周三要去上海出差。", "上海出差是哪天", "上海"),
    ("我妈住在合肥，最近膝盖疼。", "合肥我妈膝盖怎么样", "膝盖"),
    ("我最近在学做面包，老是发不起来。", "面包发不起来怎么办", "面包"),
    ("我买了一本《百年孤独》，还没看完。", "百年孤独看完了吗", "百年"),
    ("我上周去黄山看云海，住山脚下。", "黄山云海那趟住哪", "黄山"),
    ("我每天早上喝桂花乌龙。", "桂花乌龙是早上喝吗", "桂花"),
    ("我女儿今年上小学一年级。", "女儿一年级适应吗", "一年级"),
    ("我下个月要搬去南京。", "搬去南京是哪个月", "南京"),
    ("我最近失眠，两点才睡。", "失眠两点睡怎么办", "失眠"),
    ("我养的多肉被晒死了。", "多肉被晒死怎么办", "多肉"),
    ("我周末去看了《好东西》这部电影。", "好东西这部电影好看吗", "好东西"),
    ("我在学 Python，想转行做开发。", "Python 转行开发难吗", "Python"),
    ("我爸刚做完手术，在住院。", "我爸手术住院情况", "住院"),
    ("我最近开始晨跑，膝盖有点酸。", "晨跑膝盖酸正常吗", "晨跑"),
]

PARAPHRASE = [
    ("我养了一只叫团团的橘猫。", "你家那只小动物叫什么名字", "团团"),
    ("我下周三要去上海出差。", "我那趟差事什么时候走", "上海"),
    ("我妈住在合肥，最近膝盖疼。", "老人家关节不舒服怎么办", "膝盖"),
    ("我最近在学做面包，老是发不起来。", "我烤的点心为什么不蓬松", "面包"),
    ("我买了一本《百年孤独》，还没看完。", "那本名著我读到哪了", "百年"),
    ("我上周去黄山看云海，住山脚下。", "上次爬山住哪儿", "黄山"),
    ("我每天早上喝桂花乌龙。", "我早餐习惯喝什么", "桂花"),
    ("我女儿今年上小学一年级。", "孩子刚入学适应吗", "一年级"),
    ("我下个月要搬去南京。", "我什么时候换城市", "南京"),
    ("我最近失眠，两点才睡。", "我最近睡不好怎么办", "失眠"),
    ("我养的多肉被晒死了。", "我窗台那盆植物怎么枯了", "多肉"),
    ("我周末去看了《好东西》这部电影。", "我周末看的那个片子怎么样", "好东西"),
    ("我在学 Python，想转行做开发。", "我学编程是为了换工作吗", "Python"),
    ("我爸刚做完手术，在住院。", "家里老人身体恢复得怎样", "住院"),
    ("我最近开始晨跑，膝盖有点酸。", "我锻炼后腿不舒服", "晨跑"),
]


def _prepare() -> tuple[str, list[dict]]:
    from app import config as config_mod
    from app import db
    from app.memory import store

    tmp = Path(tempfile.mkdtemp(prefix="dp-cross-eval-"))
    config_mod.config.data_dir = tmp
    config_mod.config.db_path = tmp / "deskpet.db"
    db._inited = False

    current = "s-current-empty"
    store.create_session(current)
    store.save_message(current, "user", "今天有点累，随便聊聊。", client_msg_id="m-current")

    cases: list[dict] = []
    for idx, (fact, query, expect) in enumerate(LEXICAL + PARAPHRASE):
        sid = f"s-fact-{idx:02d}"
        store.create_session(sid)
        saved = store.save_message(sid, "user", fact, client_msg_id=f"m-fact-{idx:02d}")
        conn = db.get_conn()
        conn.execute(
            "INSERT INTO episodes(id, session_id, who, when_time, what, source_ids, salience, tag, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (uuid.uuid4().hex, sid, "user", 1, fact, saved["message_id"], 0.8, "测试", 1),
        )
        conn.commit()
        cases.append({"kind": "词面" if idx < len(LEXICAL) else "改写",
                      "query": query, "expect": expect, "fact": fact, "session": sid})
    return current, cases


def _hit(texts: list[str], expect: str) -> int | None:
    for i, t in enumerate(texts, 1):
        if expect and expect in (t or ""):
            return i
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    current, cases = _prepare()
    from app.memory import retrieve

    stats = {"词面": {1: 0, 3: 0, 5: 0}, "改写": {1: 0, 3: 0, 5: 0}}
    fails: list[dict] = []
    for c in cases:
        ctx = retrieve.retrieve_context(current, c["query"], explain=False)
        got = []
        for w in ctx.get("windows") or []:
            got.append(w.get("content", ""))
        for e in ctx.get("episodes") or []:
            got.append(e.get("what", ""))
        rank = _hit(got, c["expect"])
        if rank:
            for k in stats[c["kind"]]:
                if rank <= k:
                    stats[c["kind"]][k] += 1
        else:
            fails.append({"kind": c["kind"], "query": c["query"], "expect": c["expect"],
                          "got": [x[:40] for x in got[:3]]})
        if args.verbose:
            mark = "✅" if rank else "❌"
            print(f"{mark} [{c['kind']}] {c['query']} → {rank or '-'}")
            for x in got[:3]:
                print("     ", x[:60])

    n_lex = len(LEXICAL)
    n_para = len(PARAPHRASE)
    print("=" * 48)
    print(f"词面组 {n_lex} 问：hit@1 {stats['词面'][1]}  hit@3 {stats['词面'][3]}  hit@5 {stats['词面'][5]}")
    print(f"改写组 {n_para} 问：hit@1 {stats['改写'][1]}  hit@3 {stats['改写'][3]}  hit@5 {stats['改写'][5]}")
    print(f"词面 hit@5 = {stats['词面'][5] / n_lex * 100:.0f}%；改写 hit@5 = {stats['改写'][5] / n_para * 100:.0f}%")
    if fails:
        print("\n未命中示例（前 8）：")
        for f in fails[:8]:
            print(f"  [{f['kind']}] {f['query']} 期望 {f['expect']} → {f['got']}")
    print("\n说明：词面组衡量现有跨会话 FTS；改写组衡量语义上限，当前本地没有向量召回，低是预期，不是崩溃。")
    return 0 if stats["词面"][5] >= n_lex * 0.8 else 1


if __name__ == "__main__":
    raise SystemExit(main())
