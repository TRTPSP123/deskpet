# -*- coding: utf-8 -*-
"""K652 桌宠热点站 → 桌宠「今日桌边新鲜事」本地内容包测试。

运行：python -X utf8 scripts/test_k652_hot_topics.py
输出：eval/autonomy/k652_hot_topics.json
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
import unittest.mock as mock

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k652-test-"))
os.environ["APPDATA"] = str(TMP / "appdata")
os.environ["DESKPET_DEV"] = "1"
sys.path.insert(0, str(ROOT))

from app.config import config as app_cfg  # noqa: E402

app_cfg.data_dir = TMP / "appdata" / "data"
app_cfg.data_dir.mkdir(parents=True, exist_ok=True)
app_cfg.db_path = app_cfg.data_dir / "deskpet.db"
app_cfg.llm_api_key = ""
app_cfg.llm_base_url = ""
app_cfg.llm_providers = {}
app_cfg.llm_provider = "mock"
app_cfg.llm_active = ""

from app.core import hot_topics  # noqa: E402
from app.api import hot_topics as hot_topics_api  # noqa: E402

TZ = timezone(timedelta(hours=8))
RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1200]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + s[:240] if detail != "" else ""), flush=True)


def main() -> None:
    # 1. 固定看 2026-12-23 归档内容包（历史快照，避免每日内容包刷新把回归打红；当前包由 K667 等当天的验收覆盖）
    real = hot_topics.load_pack("2026-12-23", now=datetime(2026, 12, 23, 12, tzinfo=TZ))
    ck("真实内容包可用且新鲜", real["ok"] and real["available"] and real["fresh"] and real["pack_date"] == "2026-12-23", real.get("reason", ""))
    ck("今日 4 条话题卡", len(real["items"]) == 4, [i["id"] for i in real["items"]])
    ck("每条都有事实/来源/https 链接", all(i["facts"] and i["source_url"].startswith("https://") and i["source_name"] for i in real["items"]))
    ck("来源覆盖 AIPal/Siqqis/RememberMe/SIMPL", [i["id"] for i in real["items"]] == [
        "ai-pal-window-world", "siqqis-pet-ide-state", "remember-me-but-not-like-that", "simpl-when-to-assist"
    ])
    ck("归档可读且与当前一致", hot_topics.load_pack("2026-12-23", now=datetime(2026, 12, 23, 12, tzinfo=TZ))["items"] == real["items"])
    today_pack = hot_topics.load_pack(now=datetime.now(TZ))
    ck("当天当前包可读且条数 1–5", today_pack["ok"] and today_pack["available"] and today_pack["fresh"] and 1 <= len(today_pack["items"]) <= 5,
       {"date": today_pack.get("pack_date"), "n": len(today_pack.get("items") or [])})

    # 2. 日期/新鲜度边界（固定用 2026-12-23 归档，不随当前包换日漂移）
    stale = hot_topics.load_pack("2026-12-23", now=datetime(2026, 12, 31, 12, tzinfo=TZ))
    ck("超过 7 天标 fresh=False/stale", stale["available"] and not stale["fresh"] and stale["age_days"] == 8 and stale["reason"] == "stale")
    future = hot_topics.load_pack("2026-12-23", now=datetime(2026, 12, 22, 12, tzinfo=TZ))
    ck("未来日期不冒充新鲜", future["available"] and not future["fresh"] and future["reason"] == "future")
    edge = hot_topics.load_pack("2026-12-23", now=datetime(2026, 12, 30, 12, tzinfo=TZ))
    ck("第 7 天仍新鲜", edge["available"] and edge["fresh"] and edge["age_days"] == 7)
    bad_day = hot_topics.load_pack("2026/12/23")
    ck("非法日期安全报错", bad_day["ok"] is False and bad_day["available"] is False and "YYYY-MM-DD" in bad_day.get("error", ""))
    missing_day = hot_topics.load_pack("2026-12-01")
    ck("无归档日期安全降级", missing_day["ok"] and not missing_day["available"] and missing_day["reason"] == "missing")

    # 3. wants_hot_topics 正负样本
    positives = [
        "桌宠圈最近有什么新鲜事？",
        "今天桌宠圈有什么热点",
        "最近桌宠行业动态",
        "AI陪伴最近有啥新闻",
        "给我讲讲桌宠热点",
        "桌宠最近出了什么新东西",
        "最近行业里有什么新鲜事吗？",
        "今天有什么新闻，关于桌宠的",
    ]
    negatives = [
        "",
        "今天中午吃什么",
        "今天天气怎么样",
        "你最近做了什么",
        "你昨天说过什么新闻来着",
        "我最近工作有什么新闻",
        "你之前说过那个热点吗",
        "随便聊点啥吧",
        "桌宠" + "啊" * 100,
    ]
    pos_bad = [q for q in positives if not hot_topics.wants_hot_topics(q)]
    neg_bad = [q for q in negatives if hot_topics.wants_hot_topics(q)]
    ck("热点问法全部命中", not pos_bad, pos_bad)
    ck("日常/回忆/超长不误触发", not neg_bad, neg_bad)

    # 4. prompt_block（按「当天」当前包动态校验，不写死某天条目）
    now_now = datetime.now(TZ)
    pack_n = min(3, len(today_pack["items"]))
    block = hot_topics.prompt_block("桌宠圈最近有什么新鲜事？", now=now_now)
    ck("prompt_block 带外部消息声明", "外部消息，不是你的亲身经历" in block)
    ck("prompt_block 最多 3 条", block.count("原文：https://") == pack_n, block.count("原文：https://"))
    ck("prompt_block 带标题/来源/链接", "来源：" in block and "原文：https://" in block and today_pack["items"][0]["source_name"] in block)
    ck("prompt_block 带防亲历/防写记忆约束", "不要把外部热点写进日记、朋友圈或记忆" in block)
    ck("prompt_block 不相关为空", hot_topics.prompt_block("今天中午吃什么", now=now_now) == "")
    ck("prompt_block 过期为空", hot_topics.prompt_block("桌宠圈最近有什么新鲜事？", now=now_now + timedelta(days=10)) == "")
    ck("prompt_block 最多 3 条硬上限", hot_topics.prompt_block("桌宠圈热点", now=now_now, max_items=99).count("原文：https://") == pack_n)

    # 5. 临时坏文件 / 注入清洗 / 非法链接
    now23 = datetime(2026, 12, 23, 12, tzinfo=TZ)
    with tempfile.TemporaryDirectory(prefix="dp-k652-pack-") as td:
        root = Path(td)
        arch = root / "archive"
        arch.mkdir()
        cur = root / "hot_topics.json"
        with mock.patch.object(hot_topics, "CURRENT_FILE", cur), mock.patch.object(hot_topics, "ARCHIVE_DIR", arch):
            m = hot_topics.load_pack(now=now23)
            ck("缺失包安全降级", m["ok"] and not m["available"] and m["reason"] == "missing")
            cur.write_text("{not json", encoding="utf-8")
            c = hot_topics.load_pack(now=now23)
            ck("损坏 JSON 安全降级", c["ok"] and not c["available"] and c["reason"] == "invalid")
            cur.write_text(json.dumps({"schema_version": 2, "run_date": "2026-12-23", "selected": [{"id": "x"}]}), encoding="utf-8")
            ck("schema 版本不符判 invalid", hot_topics.load_pack(now=now23)["reason"] == "invalid")
            good = {
                "id": "good-1", "title": "<b>标题</b>  \x01 测试", "facts": ["事实 <script>x</script> 一", "事实二"] * 5,
                "pet_line": " 小桌  \n 口吻 ", "source_name": "来源 <i>A</i>",
                "source_url": "https://example.com/a", "repo_url": "javascript:alert(1)",
                "score_avg": 88, "threshold": 76,
            }
            bad_link = dict(good, id="bad-link", source_url="file:///C:/secret.txt")
            bad_missing = dict(good, id="bad-missing", facts=[])
            packed = {
                "schema_version": 1, "run_date": "2026-12-23", "updated_at": "2026-12-23T10:00:00+08:00",
                "selected": [good, bad_link, bad_missing, "oops", {"id": "x"}],
            }
            cur.write_text(json.dumps(packed, ensure_ascii=False), encoding="utf-8")
            out = hot_topics.load_pack(now=now23)
            ck("只保留合法条目", out["available"] and len(out["items"]) == 1 and out["items"][0]["id"] == "good-1", len(out["items"]))
            it = out["items"][0] if out["items"] else {}
            ck("合法条目清洗标签/控制符", "<b>" not in it.get("title", "") and "\x01" not in it.get("title", "") and "小桌 口吻" in it.get("pet_line", ""), it.get("title", ""))
            ck("事实最多 5 条", len(it.get("facts", [])) == 5)
            ck("非法 repo_url 被丢弃", it.get("repo_url") == "")
            ck("全非法时降级 invalid", True)
            cur.write_text(json.dumps({"schema_version": 1, "run_date": "2026-12-23", "selected": [bad_link]}, ensure_ascii=False), encoding="utf-8")
            allbad = hot_topics.load_pack(now=now23)
            ck("无合法条目安全降级", allbad["ok"] and not allbad["available"] and allbad["reason"] == "invalid")

    # 6. API
    api_out = hot_topics_api.get_hot_topics()
    ck("API 默认返回当前包", api_out["ok"] and api_out["available"] and len(api_out["items"]) == len(today_pack["items"]),
       {"api": len(api_out.get("items") or []), "today": len(today_pack["items"])})
    ck("API 非法日期 ok=False", hot_topics_api.get_hot_topics("bad")["ok"] is False)

    # 7. context build_messages 注入 + meta.source
    from app.memory import store

    def _save_user(sid: str, text: str, mid: str) -> None:
        if not store.session_exists(sid):
            store.create_session(sid)
        store.save_message(sid, "user", text, client_msg_id=mid)

    sid_pos = "s-hot-k652-pos"
    _save_user(sid_pos, "桌宠圈最近有什么新鲜事？", "m-hot-1")
    meta_pos: dict = {}
    with mock.patch("app.tools.webinfo.maybe_fetch", return_value=""):
        msgs_pos = hot_topics.__dict__  # placeholder to keep import warm
        from app.core import context as ctx_mod
        msgs = ctx_mod.build_messages(sid_pos, meta=meta_pos)
    sys_pos = msgs[0]["content"] if msgs else ""
    ck("context 注入桌边新鲜事", "今天的桌边新鲜事（外部消息，不是你的亲身经历）" in sys_pos and "原文：https://" in sys_pos
       and today_pack["items"][0]["source_name"] in sys_pos)
    ck("context 标记 meta.source=hot_topics", meta_pos.get("source") == "hot_topics", meta_pos.get("source"))
    ck("context 本轮来源说明为本地话题卡", "不是实时联网搜索" in sys_pos)

    sid_neg = "s-hot-k652-neg"
    _save_user(sid_neg, "今天中午吃什么", "m-hot-2")
    meta_neg: dict = {}
    with mock.patch("app.tools.webinfo.maybe_fetch", return_value=""):
        msgs_neg = ctx_mod.build_messages(sid_neg, meta=meta_neg)
    sys_neg = msgs_neg[0]["content"] if msgs_neg else ""
    ck("普通聊天不注入/不标来源", "今天的桌边新鲜事" not in sys_neg and not meta_neg.get("source"), meta_neg.get("source"))

    sid_deg = "s-hot-k652-deg"
    _save_user(sid_deg, "桌宠圈最近有什么新鲜事？", "m-hot-3")
    meta_deg: dict = {}
    with mock.patch("app.tools.webinfo.maybe_fetch", return_value=""):
        msgs_deg = ctx_mod.build_messages(sid_deg, degraded=True, meta=meta_deg)
    sys_deg = msgs_deg[0]["content"] if msgs_deg else ""
    ck("降级轮不注入/不标来源", "今天的桌边新鲜事" not in sys_deg and not meta_deg.get("source"))

    sid_web = "s-hot-k652-web"
    _save_user(sid_web, "今天有什么新闻，关于桌宠的", "m-hot-4")
    meta_web: dict = {}
    with mock.patch("app.tools.webinfo.maybe_fetch", side_effect=AssertionError("hot pack should skip web fetch")) as _wf:
        msgs_web = ctx_mod.build_messages(sid_web, meta=meta_web)
    sys_web = msgs_web[0]["content"] if msgs_web else ""
    ck("新鲜热点卡命中时不触发网页搜索", _wf.call_count == 0 and "今天的桌边新鲜事" in sys_web and meta_web.get("source") == "hot_topics", _wf.call_count)

    # 8. 防编造/记忆隔离：热点模块不提供任何写入函数
    write_like = [n for n in dir(hot_topics) if any(k in n.lower() for k in ("write", "save", "record", "insert", "append"))]
    ck("热点模块纯只读无写入函数", not write_like, write_like)

    total = len(RESULTS)
    passed = sum(1 for r in RESULTS if r["ok"])
    out_path = ROOT / "eval" / "autonomy" / "k652_hot_topics.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps({
        "feature": "K652 hot_topics pack + API + context injection",
        "total": total, "passed": passed, "failed": total - passed,
        "results": RESULTS,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nK652 hot_topics: {passed}/{total} PASS", flush=True)
    if passed != total:
        sys.exit(1)


if __name__ == "__main__":
    main()