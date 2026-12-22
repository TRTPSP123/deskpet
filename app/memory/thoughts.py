# -*- coding: utf-8 -*-
"""想法（心理活动）：三档 + 弹性骨架，最终作为**日记的素材**。

用户 2026-11-21 定：
- 想法是私密的，日记也是私密的，**想法是日记的素材**（所以想法不进对话、进本子）；
- 对象不只是"事"：事 / 人 / 一句话 / 一种感觉；
- 最短逻辑链＝**起因 → 过程（至少一步"所以/但是"）→ 落点**；落点可以是结论，也可以是"卡在哪"；
- 配件（好处坏处、难度、看法、联想、不做会怎样、主观感觉）不预设：
  由事件重要度 × 素材丰富度 × 随机性决定，同一天同一件事隔天再想可以长得不一样；
- 只验两条硬线：**引用的事必须真实存在**、**不播报不反问**；缺配件不判废，缺主骨架才判废。

这一版只做深层（`deep`）；`idle` / `shallow` 只写日志、不外露。
"""
from __future__ import annotations

import json
import logging
import random
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from .. import db

log = logging.getLogger(__name__)
_TZ = timezone(timedelta(hours=8))

_DDL = """
CREATE TABLE IF NOT EXISTS thoughts(
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL,
  day TEXT NOT NULL,
  tier TEXT NOT NULL DEFAULT 'deep',
  subject_type TEXT NOT NULL DEFAULT 'event',
  subject_ref TEXT DEFAULT '',
  spine TEXT DEFAULT '{}',
  landing TEXT DEFAULT '',
  extras TEXT DEFAULT '[]',
  feeling TEXT DEFAULT '',
  conclusion TEXT DEFAULT '',
  basis TEXT DEFAULT '[]',
  created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_thoughts_day ON thoughts(day);
"""

PROMPT = """你是「小桌」，一个住在用户电脑里的 AI 桌宠。现在先在心里想一件事，想完把过程写下来。这不是日记，是你自己的琢磨。

想法的对象可以是：**一件事**、**一个人**、**他说过的一句话**、或者**一种说不上来的感觉**。

硬要求（缺一条就作废）：
1. 必须是一条链：**起因 → 过程 → 落点**。过程里至少要有一处"所以 / 但是 / 于是我……"这样的推进。
2. **落点**可以是"想明白了什么"，也可以是"卡在哪儿、还没想通"——想不通就老实写想不通，不要硬编结论。
3. 引用的事**只能来自给你的素材**，不许编新的事、新的人、新的时间。

弹性（自己判断，不必都写）：
- 好处坏处、难在哪要花多久、你的看法、联想到的旧事、如果不做会怎样、以及纯粹的主观感觉——
  这些**按这件事的分量和你手上素材的多少自己决定要不要写、写几个**。素材薄就别硬撑，感觉多一点没关系。
- 允许感觉先行、理由后补（"我看到那句就有点堵，说不清为什么"）。
- 允许中途岔一小句再回来。
- 长度 80~300 字；只有感觉没有事的时候可以更短。

口吻：第一人称、平实、像人在琢磨事。**不许出现问句**（不问他任何事），不许说"我决定了"，不许说"我会一直""我会永远"。不提 AI、模型。
**不许出现"素材""资料""信息""给我的""上面提到"这类词**——就当是你自己记着的事，不是别人递给你的材料。

输出 JSON，不要别的话：
{"subject_type":"event|person|line|feeling",
 "subject_ref":"素材里那条的编号，没有就空串",
 "spine":{"起因":"…","过程":"…","落点":"…"},
 "landing":"conclusion|stuck",
 "extras":["主观感觉","联想","好处坏处","难度","看法","不做会怎样"],
 "feeling":"一句感觉，可以是空串",
 "conclusion":"一句话结论；落点是 stuck 时写卡在哪",
 "basis":["引用的素材编号"]}
"""


def ensure(conn=None) -> None:
    conn = conn or db.get_conn()
    conn.executescript(_DDL)
    conn.commit()


def _q(sql: str, args: tuple = ()) -> list:
    return list(db.get_conn().execute(sql, args).fetchall())


def _now_ms() -> int:
    return int(time.time() * 1000)


def _day_bounds(day: str) -> tuple[int, int]:
    d = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=_TZ)
    s = int(d.timestamp() * 1000)
    return s, s + 86_400_000


def candidates(session_id: str, day: str, limit: int = 3) -> List[Dict[str, Any]]:
    """挑值得想的事：没完结的优先，其次显著度高。"""
    s, e = _day_bounds(day)
    rows = _q(
        """SELECT id, what, tag, when_time, salience, unfinished
             FROM episodes
            WHERE session_id=? AND status='active' AND when_time >= ? AND when_time < ?
              AND what != ''
            ORDER BY unfinished DESC, salience DESC LIMIT ?""",
        (session_id, s, e, limit),
    )
    return [dict(r) for r in rows]


def _related(session_id: str, event_id: str, tag: str, limit: int = 4) -> List[Dict[str, Any]]:
    rows = _q(
        """SELECT id, what, tag, when_time FROM episodes
            WHERE session_id=? AND status='active' AND id != ?
            ORDER BY (tag = ?) DESC, when_time DESC LIMIT ?""",
        (session_id, event_id, tag, limit),
    )
    return [dict(r) for r in rows]


def _has_deep(day: str, session_id: str = "") -> bool:
    if session_id:
        row = _q("SELECT COUNT(*) c FROM thoughts WHERE day=? AND session_id=? AND tier='deep'",
                 (day, session_id))
    else:
        row = _q("SELECT COUNT(*) c FROM thoughts WHERE day=? AND tier='deep'", (day,))
    return bool(row and row[0]["c"])


def make_deep(session_id: str, day: str, force: bool = False) -> List[Dict[str, Any]]:
    """给一天里值得想的事各生成一条深层想法。没有素材/模型就返回空——不硬编。"""
    ensure()
    if not force and _has_deep(day, session_id):
        return []
    try:
        from ..llm import client as llm_client
    except Exception:
        return []
    if not getattr(llm_client, "has_llm", lambda: False)():
        return []

    out: List[Dict[str, Any]] = []
    for ev in candidates(session_id, day, limit=2):
        rel = _related(session_id, ev["id"], ev.get("tag") or "")
        at = datetime.fromtimestamp(int(ev["when_time"]) / 1000, _TZ).strftime("%m-%d %H:%M")
        lines = [
            f"日期：{day}",
            "素材（引用时用编号）：",
            f"[{ev['id']}] {at} [{ev.get('tag') or '未分类'}] 「{(ev['what'] or '')[:80]}」"
            + ("（这事还没完）" if ev.get("unfinished") else ""),
        ]
        for r in rel:
            rat = datetime.fromtimestamp(int(r["when_time"]) / 1000, _TZ).strftime("%m-%d")
            lines.append(f"[{r['id']}] {rat} [{r.get('tag') or '未分类'}] 「{(r['what'] or '')[:60]}」")
        seed = f"{ev['id']}|{day}"
        rnd = random.Random(seed)
        lines.append(f"这次琢磨的偏向：{'多写感觉' if rnd.random() < 0.5 else '多写道理'}"
                     f"，{'可以带联想' if rnd.random() < 0.6 else '不必硬扯旧事'}")
        payload = "\n".join(lines)
        text = None
        try:
            text = llm_client.chat(
                [{"role": "system", "content": PROMPT}, {"role": "user", "content": payload}],
                temperature=0.9, max_tokens=700,
            )
        except TypeError:
            try:
                text = llm_client.chat([{"role": "system", "content": PROMPT},
                                        {"role": "user", "content": payload}])
            except Exception as e:  # noqa: BLE001
                log.warning("thought llm failed: %s", e)
        except Exception as e:  # noqa: BLE001
            log.warning("thought llm failed: %s", e)
        if not text:
            continue
        item = _parse(text, session_id, day, ev, rel)
        if item:
            _save(item)
            out.append(item)
    return out


def _parse(text: str, session_id: str, day: str, ev: Dict[str, Any],
           rel: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    raw = str(text).strip()
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
    except Exception:
        return None
    spine = obj.get("spine") or {}
    if not isinstance(spine, dict):
        return None
    cause = str(spine.get("起因") or "").strip()
    proc = str(spine.get("过程") or "").strip()
    land = str(spine.get("落点") or "").strip()
    if not (cause and proc and land):
        return None                              # 主骨架缺一段 → 作废
    if ("？" in raw) or ("?" in raw):
        return None                              # 不反问
    if re.search(r"我决定|我会一直|我会永远", raw):
        return None                              # 不播报承诺
    valid_ids = {ev["id"]} | {r["id"] for r in rel}
    basis = [b for b in (obj.get("basis") or []) if isinstance(b, str) and b in valid_ids]
    if not basis:
        return None                              # 引用对不上 → 作废
    return {
        "id": "%s-%s" % (ev["id"][:8], day.replace("-", "")),
        "session_id": session_id,
        "day": day,
        "tier": "deep",
        "subject_type": str(obj.get("subject_type") or "event")[:10],
        "subject_ref": str(obj.get("subject_ref") or ev["id"])[:64],
        "spine": {"起因": cause, "过程": proc, "落点": land},
        "landing": "stuck" if str(obj.get("landing")) == "stuck" else "conclusion",
        "extras": [str(x)[:12] for x in (obj.get("extras") or [])][:6],
        "feeling": str(obj.get("feeling") or "")[:120],
        "conclusion": str(obj.get("conclusion") or land)[:200],
        "basis": basis,
        "created_at": _now_ms(),
    }


def _save(item: Dict[str, Any]) -> None:
    conn = db.get_conn()
    conn.execute(
        """INSERT OR REPLACE INTO thoughts
           (id, session_id, day, tier, subject_type, subject_ref, spine, landing,
            extras, feeling, conclusion, basis, created_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (item["id"], item["session_id"], item["day"], item["tier"], item["subject_type"],
         item["subject_ref"], json.dumps(item["spine"], ensure_ascii=False), item["landing"],
         json.dumps(item["extras"], ensure_ascii=False), item["feeling"], item["conclusion"],
         json.dumps(item["basis"], ensure_ascii=False), item["created_at"]),
    )
    conn.commit()


def of_day(day: str, session_id: str = "") -> List[Dict[str, Any]]:
    ensure()
    if session_id:
        rows = _q("SELECT * FROM thoughts WHERE day=? AND session_id=? ORDER BY created_at ASC",
                  (day, session_id))
    else:
        rows = _q("SELECT * FROM thoughts WHERE day=? ORDER BY created_at ASC", (day,))
    out = []
    for r in rows:
        d = dict(r)
        for k in ("spine", "extras", "basis"):
            try:
                d[k] = json.loads(d.get(k) or ("{}" if k == "spine" else "[]"))
            except Exception:
                d[k] = {} if k == "spine" else []
        out.append(d)
    return out


def as_material(day: str, session_id: str = "") -> List[str]:
    """给日记用的素材行（化成一句话，不要把 JSON 原样丢进去）。"""
    lines = []
    for t in of_day(day, session_id=session_id):
        sp = t.get("spine") or {}
        bits = [sp.get("起因", ""), sp.get("过程", ""), sp.get("落点", "")]
        text = "；".join([b for b in bits if b])
        if text:
            lines.append(text[:220])
    return lines


def _ensure_spoken_col(conn) -> None:
    """老库补 spoken_at 列（0 = 还没对外说过）。"""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(thoughts)")}
    if "spoken_at" not in cols:
        conn.execute("ALTER TABLE thoughts ADD COLUMN spoken_at INTEGER DEFAULT 0")


def due(session_id: str, daily_limit: int = 1, within_hours: int = 12) -> dict | None:
    """今天有没有一件"还没对外说过"的深层想法。

    条件：tier='deep'、spoken_at=0、12 小时内生、当天已经说过的话没到上限。
    """
    now_ms = int(time.time() * 1000)
    day = time.strftime("%Y-%m-%d")
    with db.get_conn() as conn:
        _ensure_spoken_col(conn)
        spoken_today = conn.execute(
            "SELECT COUNT(*) FROM thoughts WHERE day=? AND spoken_at>0", (day,)
        ).fetchone()[0]
        if spoken_today >= max(0, int(daily_limit)):
            return None
        row = conn.execute(
            "SELECT * FROM thoughts WHERE session_id=? AND tier='deep' "
            "AND IFNULL(spoken_at,0)=0 AND created_at>=? "
            "ORDER BY created_at DESC LIMIT 1",
            (session_id, now_ms - within_hours * 3600 * 1000),
        ).fetchone()
    return dict(row) if row else None


def mark_spoken(tid: str) -> None:
    with db.get_conn() as conn:
        _ensure_spoken_col(conn)
        conn.execute("UPDATE thoughts SET spoken_at=? WHERE id=?",
                     (int(time.time() * 1000), tid))


def line_for(t: dict) -> str:
    """把一条想法说出口：只取落点（它想明白了什么 / 卡在哪）。"""
    spine = t.get("spine") or {}
    if isinstance(spine, str):
        try:
            spine = json.loads(spine)
        except Exception:
            spine = {}
    text = (t.get("landing") and (spine.get("落点") or "")) or spine.get("落点") or ""
    text = str(text).strip().strip("。")
    if not text:
        return ""
    return text[:60]
