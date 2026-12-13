# -*- coding: utf-8 -*-
"""画像体检：把每条 active 画像和它的原话放在一起，判断"这句话能不能推出这个字段"。

两层：
  1) 规则层——专抓已知的错法（把"在被窝里"当成常驻地、把"吃饭很晚"当成作息……）
  2) 模型层——逐条问：这句话能推出「facet = value」吗？答 ok / suspect / wrong + 一句理由

默认只读，不写库；--apply 只把 wrong 的标成 needs_review（不删）。
用法：
  python scripts/audit_profile.py                # 体检（默认库）
  python scripts/audit_profile.py --db <path>    # 指定库
  python scripts/audit_profile.py --apply        # 把 wrong 标 needs_review
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# ── 规则层：已知错法 ─────────────────────────────────────────────
_NOT_PLACE = ("被窝", "沙发", "床上", "家里", "公司", "学校", "路上", "网吧", "车里", "床上")
_TIMEISH = re.compile(r"(点|晚|早|半夜|凌晨|中午|晚饭|午饭|早饭|作息|睡)")
_FOOD = ("吃", "喝", "辣", "甜", "咸", "酸", "苦", "菜", "饭", "面", "肉", "水果", "饮料", "咖啡", "茶")


def rule_check(cat: str, facet: str, value: str) -> tuple[str, str]:
    v = (value or "").strip()
    if not v:
        return "wrong", "空值"
    if facet in ("常驻地", "老家"):
        if any(k in v for k in _NOT_PLACE):
            return "wrong", f"「{v}」不是地名"
        if re.search(r"[，。！？、]", v):
            return "wrong", "地名里带标点/整句"
    if facet in ("作息", "吃饭时间"):
        if not (_TIMEISH.search(v) or re.search(r"\d", v)):
            return "suspect", f"「{v}」不像作息"
    if facet in ("口味", "饮食偏好", "口味偏好"):
        if not any(k in v for k in _FOOD):
            return "suspect", f"「{v}」不像吃喝"
    if facet in ("配偶", "称呼", "父母"):
        if len(v) > 1 and not re.fullmatch(r"[\u4e00-\u9fa5]{1,6}", v):
            return "wrong", "名字类不该是整句"
    if len(v) > 40:
        return "suspect", "值超过 40 字，像是整句抄进来"
    return "ok", ""


# ── 模型层 ───────────────────────────────────────────────────────
PROMPT = """你是画像质检员，不是聊天助手。

给你一条"字段 = 值"，和它被抽出来的那句原话。你要判断：**光凭这句原话，能不能推出这个字段等于这个值？**

判定三档：
- ok      原话直接支持（换个人读也会得出这个结论）
- suspect 原话只沾边、需要额外脑补（例如把"在被窝里"当成"常驻地"）
- wrong   原话根本不支持，或明显抽错了对象

**这几类字段允许"说得含糊"**（写的是目标/偏好/感受，本来就不会精确）：
`当前目标`、`困扰`、`心愿`、`兴趣`、`喜欢什么`、`性格`、`行为模式`、`学习能力`。
对它们，只要原话方向一致就算 ok——比如原话说"最近想动一动"，记成「当前目标=运动」是 ok；
原话说"想写点什么"，记成「当前目标=写点什么」也是 ok。**不要把"不够具体"判成 suspect。**
反过来，这几类只判 wrong 的情形：原话明确否定（"我不想运动"却记成"运动"）。

只输出 JSON：{"verdict":"ok|suspect|wrong","reason":"一句中文，不超过 30 字"}"""


def model_check(cat: str, facet: str, value: str, src: str) -> dict[str, str]:
    from app.llm import client as llm_client

    if not getattr(llm_client, "has_llm", lambda: False)():
        return {"verdict": "unknown", "reason": "无可用模型"}
    payload = f"字段：{cat}/{facet}\n值：{value}\n原话：「{(src or '')[:120]}」"
    try:
        raw = llm_client.chat(
            [{"role": "system", "content": PROMPT}, {"role": "user", "content": payload}],
            temperature=0.0, max_tokens=120,
        )
    except TypeError:
        raw = llm_client.chat(
            [{"role": "system", "content": PROMPT}, {"role": "user", "content": payload}]
        )
    except Exception as e:  # noqa: BLE001
        return {"verdict": "unknown", "reason": f"调用失败：{e.__class__.__name__}"}
    m = re.search(r"\{.*\}", raw or "", re.S)
    if not m:
        return {"verdict": "unknown", "reason": "模型没给 JSON"}
    try:
        obj = json.loads(m.group(0))
    except Exception:  # noqa: BLE001
        return {"verdict": "unknown", "reason": "JSON 解析失败"}
    v = str(obj.get("verdict", "")).lower().strip()
    if v not in ("ok", "suspect", "wrong"):
        v = "unknown"
    return {"verdict": v, "reason": str(obj.get("reason", ""))[:40]}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="", help="数据库路径（默认 app.config.db_path）")
    ap.add_argument("--apply", action="store_true", help="把 wrong 标成 needs_review")
    ap.add_argument("--limit", type=int, default=200)
    ap.add_argument("--no-model", action="store_true", help="只跑规则层")
    args = ap.parse_args()

    if args.db:
        from app.config import config

        config.db_path = Path(args.db)
        config.data_dir = Path(args.db).parent

    conn = sqlite3.connect(str(args.db or __import__("app.config", fromlist=["config"]).config.db_path))
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT id, category, facet, value, detail_level, confidence, source_text, source_seq, status "
        "FROM user_profile WHERE status='active' ORDER BY category, facet LIMIT ?",
        (args.limit,),
    ).fetchall()

    out: list[dict[str, Any]] = []
    bad = 0
    for r in rows:
        rv, rr = rule_check(r["category"], r["facet"], r["value"])
        mv = {"verdict": "skip", "reason": ""}
        if not args.no_model and rv != "wrong":
            mv = model_check(r["category"], r["facet"], r["value"], r["source_text"])
            time.sleep(0.2)
        verdict = rv if rv in ("wrong", "suspect") else mv["verdict"]
        reason = rr or mv["reason"]
        out.append({
            "id": r["id"], "cat": r["category"], "facet": r["facet"], "value": r["value"],
            "lv": r["detail_level"], "cf": r["confidence"],
            "src": (r["source_text"] or "")[:60], "verdict": verdict, "reason": reason,
        })
        mark = {"ok": "  ", "suspect": "??", "wrong": "!!", "unknown": "??", "skip": "  "}.get(verdict, "  ")
        print(f'{mark} {r["category"]}/{r["facet"]}: {r["value"][:26]:<26} ← {reason}')
        if verdict == "wrong":
            bad += 1

    print(f"\n共 {len(out)} 条：wrong {sum(1 for x in out if x['verdict']=='wrong')} / "
          f"suspect {sum(1 for x in out if x['verdict']=='suspect')} / "
          f"ok {sum(1 for x in out if x['verdict']=='ok')} / "
          f"unknown {sum(1 for x in out if x['verdict']=='unknown')}")

    rep = Path(__file__).resolve().parents[1] / "data" / f"profile-audit-{int(time.time())}.json"
    rep.parent.mkdir(parents=True, exist_ok=True)
    rep.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("报告:", rep)

    if args.apply and bad:
        ids = [x["id"] for x in out if x["verdict"] == "wrong"]
        conn.executemany("UPDATE user_profile SET status='needs_review' WHERE id=?", [(i,) for i in ids])
        conn.commit()
        print(f"已把 {len(ids)} 条标成 needs_review（没删）")


if __name__ == "__main__":
    main()
