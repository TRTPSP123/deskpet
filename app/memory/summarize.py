"""摘要生成：每 N 条消息 LLM 总结，保留 source_ids 指向原文。

对应文档 7.5。高重要度记忆（pinned episode）不参与压缩。

K640 增补「记忆压缩透明可恢复」：
- 预览：列出已保留（置顶/高显著度）与将压缩的原话，不写库；
- 手动压缩：用户确认后才生成摘要；LLM 不可用/失败时用本地抽取兜底；
- 撤销：摘要状态置 reverted，不再参与召回，原始消息从未删除；
- 原话回看：按摘要 source_ids 取回完整原文；
- Markdown 导出：画像 / 情节 / 摘要 / 日记 / 纪念品一起导出。
"""
from __future__ import annotations

import json
import re
import time
import uuid
from datetime import datetime, timedelta, timezone

from .. import db
from . import privacy

SUMMARY_EVERY = 5  # 每 5 条消息触发一次摘要
MANUAL_MAX = 80    # 单次手动压缩最多处理的原话条数
_TZ = timezone(timedelta(hours=8))
STATUS_LABELS = {
    "active": "生效中",
    "reverted": "已撤销",
    "needs_rebuild": "待重建",
    "deprecated": "已失效",
}


def _clean_id(tok) -> str:
    """K642：source_ids 老数据可能带 msg: 前缀/引号/方括号，统一剥成裸 id。"""
    t = str(tok if tok is not None else "").strip()
    if t.lower().startswith("msg:"):
        t = t[4:]
    return t.strip().strip("\"'[] \t\r\n")


def _split_source_ids(raw: str) -> set[str]:
    s = (raw or "").strip()
    if not s:
        return set()
    if s.startswith("["):
        try:
            arr = json.loads(s)
            if isinstance(arr, list):
                return {_clean_id(x) for x in arr if _clean_id(x)}
        except Exception:  # noqa: BLE001
            pass
    return {_clean_id(x) for x in re.split(r"[,;\s]+", s) if _clean_id(x)}


def _ids_of(raw: str) -> list[str]:
    s = (raw or "").strip()
    if not s:
        return []
    vals: list[str] = []
    if s.startswith("["):
        try:
            arr = json.loads(s)
            if isinstance(arr, list):
                vals = [_clean_id(x) for x in arr]
        except Exception:
            vals = []
    if not vals:
        vals = [_clean_id(x) for x in re.split(r"[,;\s]+", s)]
    out: list[str] = []
    for v in vals:
        if v and v not in out:
            out.append(v)
    return out


def _now_ms() -> int:
    return int(time.time() * 1000)


_CHANNEL_SESSION_PREFIXES = ("qq-", "feishu-", "onebot-", "channel-")


def _latest_session_id(conn) -> str:
    """取最近活跃的主会话；通道（QQ/飞书/OneBot/同屏）会话不冒充记忆页默认会话。"""
    try:
        rows = conn.execute(
            "SELECT session_id, MAX(time) AS mt FROM messages WHERE status='normal' "
            "GROUP BY session_id ORDER BY mt DESC"
        ).fetchall()
        for row in rows:
            sid = str(row["session_id"] or "").strip()
            if not sid:
                continue
            low = sid.lower()
            if any(low.startswith(pref) for pref in _CHANNEL_SESSION_PREFIXES):
                continue
            return sid
    except Exception:
        pass
    return "default"


def _resolve_session(session_id: str) -> str:
    sid = str(session_id or "").strip()
    return sid or _latest_session_id(db.get_conn())


def _last_summarized_seq(conn, session_id: str) -> int:
    """按全部摘要（含已撤销）算水位：撤销的那批原话不会马上被自动再压一遍。"""
    row = conn.execute(
        "SELECT MAX(to_seq) m FROM summaries WHERE session_id=?", (session_id,)
    ).fetchone()
    return int(row["m"] or 0) if row else 0


def _pinned_ids(conn, session_id: str) -> set[str]:
    out: set[str] = set()
    try:
        for r in conn.execute(
            "SELECT source_ids FROM episodes WHERE session_id=? AND salience>=1.0 AND status='active'",
            (session_id,),
        ).fetchall():
            out |= _split_source_ids(r["source_ids"] or "")
    except Exception:
        pass
    return out


def _pending_rows(conn, session_id: str):
    last_seq = _last_summarized_seq(conn, session_id)
    rows = conn.execute(
        "SELECT id, seq, role, content, time FROM messages "
        "WHERE session_id=? AND seq>? AND status='normal' ORDER BY seq ASC",
        (session_id, last_seq),
    ).fetchall()
    # K640：手动按条勾选压缩可能跳过中间的某几条；只按 to_seq 水位会把跳过的原话永久漏掉。
    # 因此改为「没出现在任何摘要 source_ids 里、且未被水位覆盖」的并集：source_ids 精确记账，
    # 撤销摘要也不删 source_ids，所以既不会漏压也不会在撤销后自动重压。
    try:
        summarized: set[str] = set()
        empty_ranges: list[tuple[int, int]] = []
        for s in conn.execute(
            "SELECT source_ids, from_seq, to_seq FROM summaries WHERE session_id=?",
            (session_id,),
        ).fetchall():
            ids = _split_source_ids(s["source_ids"] or "")
            if ids:
                summarized |= ids
            else:
                # 旧摘要没记 source_ids：它覆盖的序号区间按已处理算，别把老记录再压一遍。
                empty_ranges.append((int(s["from_seq"] or 0), int(s["to_seq"] or 0)))
        if summarized or empty_ranges:
            extra = conn.execute(
                "SELECT id, seq, role, content, time FROM messages "
                "WHERE session_id=? AND seq<=? AND status='normal' ORDER BY seq ASC",
                (session_id, last_seq),
            ).fetchall()
            def _covered_by_old(r) -> bool:
                seq = int(r["seq"] or 0)
                return any(lo <= seq <= hi for lo, hi in empty_ranges)
            # 水位内没被任何摘要 source_ids 记账、也不在无 source_ids 旧摘要区间里的原话，
            # 都算待办；局部勾选跳过的原话不会丢，已硬删的原话查不到不会复活。
            rows = sorted([r for r in rows] + [
                r for r in extra if str(r["id"]) not in summarized and not _covered_by_old(r)
            ], key=lambda r: int(r["seq"] or 0))
    except Exception:
        pass
    pinned = _pinned_ids(conn, session_id)
    keep = [r for r in rows if r["id"] in pinned]
    todo = [r for r in rows if r["id"] not in pinned]
    return keep, todo, last_seq


def _msg_public(r, *, pinned: bool = False) -> dict:
    return {
        "id": r["id"], "seq": int(r["seq"] or 0), "role": r["role"],
        "content": privacy.redact(r["content"] or ""), "time": int(r["time"] or 0),
        "pinned": bool(pinned),
    }


def _fallback_summary(rows) -> str:
    """无模型时的本地摘要：只摘原话片段，不编造。"""
    bits: list[str] = []
    for r in rows:
        txt = privacy.redact_clip(re.sub(r"\s+", " ", r["content"] or "").strip(), 46)
        if not txt:
            continue
        if r["role"] == "user":
            bits.append(f"- 你说过：{txt}")
        else:
            bits.append(f"- 聊到：{txt}")
        if len(bits) >= 8:
            break
    if not bits:
        return "- 这一段没有可摘的正文。"
    return "\n".join(bits)


def _looks_like_chat_fallback(text: str) -> bool:
    """识别 client.chat() 的本地兜底聊天句，避免把「我在的，你刚说…」当摘要。"""
    t = str(text or "")
    marks = ("本地兜底", "还没接上大脑", "大模型调用失败", "调用预算到上限", "还没接大模型", "回显最后一句")
    return any(m in t for m in marks)


def _make_summary(rows, *, use_llm: bool = True) -> tuple[str, str]:
    """返回 (summary, generator)。generator: llm / local。"""
    transcript = "\n".join(
        f"{r['role']}: {privacy.redact(r['content'] or '')}" for r in rows
    )
    if use_llm:
        try:
            from ..llm import client
            prompt = [
                {"role": "system",
                 "content": "你是记忆摘要器。把对话浓缩成要点，只保留关键事实、明确约定、未完成事项、重要情绪。不编造、不扩写。"},
                {"role": "user", "content": transcript + "\n\n请用中文输出 3~8 条简洁要点。"},
            ]
            # K642 修复：client.chat 在没配 Key / 调用失败 / 预算超限时会返回聊天兜底句
            # （「我在的，你刚说…」），此前非空就当摘要落库。保留 chat 入口（老调用与
            # 测试桩兼容），但识别并拒绝兜底模板，交给本地摘录兜底。
            got = str(client.chat(prompt) or "").strip()
            if got and not _looks_like_chat_fallback(got):
                return privacy.redact(got), "llm"
        except Exception:
            pass
    return _fallback_summary(rows), "local"


def _insert_summary(conn, session_id: str, rows, summary: str, *, now: int | None = None) -> dict:
    from_seq = int(rows[0]["seq"] or 0)
    to_seq = int(rows[-1]["seq"] or 0)
    source_ids = [str(r["id"]) for r in rows]
    sid = uuid.uuid4().hex
    ts = int(now if now is not None else _now_ms())
    with db._lock:
        conn.execute(
            "INSERT INTO summaries(id, session_id, from_seq, to_seq, summary, source_ids, created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (sid, session_id, from_seq, to_seq, summary, ",".join(source_ids), ts),
        )
        conn.commit()
    return {"id": sid, "session_id": session_id, "from_seq": from_seq, "to_seq": to_seq,
            "summary": summary, "source_ids": source_ids, "source_count": len(source_ids),
            "status": "active", "created_at": ts}


def maybe_summarize(session_id: str) -> dict | None:
    """若上次摘要后有 >=SUMMARY_EVERY 条新消息，则生成摘要并落库；否则返回 None。"""
    conn = db.get_conn()
    _keep, rows, _last_seq = _pending_rows(conn, session_id)
    if len(rows) < SUMMARY_EVERY:
        return None
    rows = rows[:MANUAL_MAX]
    chosen_ids = [str(r["id"]) for r in rows]
    summary, _gen = _make_summary(rows, use_llm=True)
    # K645：生成摘要可能要调模型，期间别的线程/请求可能已把同一批原话压掉；
    # 落库前在同一个锁区重新核对并插入，避免重复摘要覆盖同一批 source_ids。
    with db._lock:
        _keep2, todo_now, _last2 = _pending_rows(conn, session_id)
        now_ids = {str(r["id"]) for r in todo_now}
        if any(mid not in now_ids for mid in chosen_ids):
            return None
        rec = _insert_summary(conn, session_id, rows, summary)
    return {"from_seq": rec["from_seq"], "to_seq": rec["to_seq"], "summary": summary,
            "id": rec["id"], "source_count": rec["source_count"]}


def preview(session_id: str = "") -> dict:
    """压缩前预览：保留哪些原话、将压缩哪些原话、摘要草稿长什么样。"""
    conn = db.get_conn()
    sid = _resolve_session(session_id)
    keep, todo, last_seq = _pending_rows(conn, sid)
    batch = todo[:MANUAL_MAX]
    visible = batch[:30]
    kept_visible = keep[:30]
    draft = _fallback_summary(visible) if visible else ""
    return {
        "ok": True, "session_id": sid, "last_summarized_seq": last_seq,
        "pending_count": len(todo), "batch_count": len(batch),
        "shown_count": len(visible),
        "more_count": max(0, len(todo) - len(visible)),
        "can_compress": bool(batch),
        "auto_threshold": SUMMARY_EVERY,
        "will_compress": [_msg_public(r) for r in visible],
        "kept": [_msg_public(r, pinned=True) for r in kept_visible],
        "kept_count": len(keep),
        "kept_shown_count": len(kept_visible),
        "remaining_count": max(0, len(todo) - len(batch)),
        "draft_summary": draft,
        "note": "压缩只生成摘要并保留原文，不删任何聊天记录；置顶/高显著度原话不参与压缩；界面一次最多列出前 30 条（每批最多处理 80 条），压缩后剩余原话可刷新后继续分批处理。",
    }


def compress(session_id: str = "", *, message_ids: list[str] | None = None,
             use_llm: bool = True, now: int | None = None) -> dict:
    """手动压缩指定（或当前待压缩）原话。原始消息保持不变，可随时撤销摘要。"""
    conn = db.get_conn()
    sid = _resolve_session(session_id)
    _keep, todo, _last_seq = _pending_rows(conn, sid)
    todo_ids = {str(r["id"]) for r in todo}
    if message_ids is not None:
        want = {str(x).strip() for x in message_ids if str(x).strip()}
        if not want:
            raise ValueError("没有选中要压缩的消息")
        missing = want - todo_ids
        if missing:
            # K647：只要有一个勾选项已不在待压缩范围，就整批拒绝，不能悄悄少压几条
            raise ValueError("选中的消息不在待压缩范围内，请刷新预览再试")
        rows = [r for r in todo if str(r["id"]) in want]
        if len(rows) > MANUAL_MAX:
            raise ValueError(f"一次最多压缩 {MANUAL_MAX} 条，请分批选择")
    else:
        rows = todo[:MANUAL_MAX]
    if not rows:
        raise ValueError("现在没有可压缩的新消息")
    rows = rows[:MANUAL_MAX]
    chosen_ids = [str(r["id"]) for r in rows]
    summary, gen = _make_summary(rows, use_llm=use_llm)
    # K645：模型/本地摘要生成完后，重新核对这批原话是否仍全部待压缩；校验与插摘要在同一锁区。
    with db._lock:
        _keep2, todo_now, _last2 = _pending_rows(conn, sid)
        now_ids = {str(r["id"]) for r in todo_now}
        if any(mid not in now_ids for mid in chosen_ids):
            raise ValueError("选中的消息已经被压缩过了，请刷新预览再试")
        rec = _insert_summary(conn, sid, rows, summary, now=now)
    rec["generator"] = gen
    rec["ok"] = True
    return rec


def _public_summary(conn, row) -> dict:
    ids = _ids_of(row["source_ids"] or "")
    previews = []
    if ids:
        try:
            head = ids[:3]
            q = ",".join("?" for _ in head)
            by_id = {str(r["id"]): r for r in conn.execute(
                f"SELECT id, role, content, status FROM messages WHERE id IN ({q})", head
            ).fetchall()}
            # K645：按 source_ids 顺序取预览，且只预览 status='normal' 的原话，软删/缺失的不泄露
            for mid in head:
                r = by_id.get(mid)
                if not r or (r["status"] or "normal") != "normal":
                    continue
                previews.append({"id": r["id"], "role": r["role"],
                                 "content": privacy.redact_clip(r["content"] or "", 90)})
        except Exception:
            pass
    status = row["status"] or "active"
    return {
        "id": row["id"], "session_id": row["session_id"],
        "from_seq": int(row["from_seq"] or 0), "to_seq": int(row["to_seq"] or 0),
        "summary": privacy.redact(row["summary"] or ""), "source_count": len(ids),
        "status": status, "status_label": STATUS_LABELS.get(status, status),
        "reverted": status == "reverted",
        "zone": (row["zone"] if "zone" in row.keys() else "") or "hot",
        "created_at": int(row["created_at"] or 0), "source_previews": previews,
        "source_ids": ids,
    }


def list_compressions(session_id: str = "", limit: int = 50) -> dict:
    conn = db.get_conn()
    sid = _resolve_session(session_id)
    limit = 50 if limit is None else int(limit)
    limit = max(1, min(limit, 200))
    rows = conn.execute(
        "SELECT id, session_id, from_seq, to_seq, summary, source_ids, created_at, status, zone "
        "FROM summaries WHERE session_id=? ORDER BY created_at DESC, to_seq DESC LIMIT ?",
        (sid, limit),
    ).fetchall()
    items = [_public_summary(conn, r) for r in rows]
    # K647：计数查全量，不能被当前页 limit 截短
    # K648：未知/空 status 也计入 other_count，不能再被静默漏掉导致 total_count 偏小
    counts = {"active_count": 0, "reverted_count": 0, "needs_rebuild_count": 0,
              "deprecated_count": 0, "other_count": 0}
    for cr in conn.execute(
        "SELECT COALESCE(status, 'active') AS st, COUNT(*) AS c FROM summaries "
        "WHERE session_id=? GROUP BY COALESCE(status, 'active')", (sid,)
    ).fetchall():
        key = f"{cr['st']}_count"
        if key in counts:
            counts[key] = int(cr["c"] or 0)
        else:
            counts["other_count"] += int(cr["c"] or 0)
    return {"ok": True, "session_id": sid, "items": items, "count": len(items),
            "total_count": sum(counts.values()), **counts}


def undo_summary(summary_id: str) -> dict:
    """撤销一条摘要：不再参与召回/提示词，但原文一条不删。"""
    conn = db.get_conn()
    sid_ = str(summary_id or "").strip()
    if not sid_:
        raise ValueError("missing_summary_id")
    already = False
    with db._lock:
        row = conn.execute(
            "SELECT id, session_id, from_seq, to_seq, summary, source_ids, created_at, status, zone "
            "FROM summaries WHERE id=?", (sid_,)
        ).fetchone()
        if not row:
            raise KeyError("summary_not_found")
        cur = row["status"] or "active"
        if cur == "reverted":
            already = True
        elif cur != "active":
            raise ValueError("只有生效中的摘要可以撤销")
        else:
            conn.execute("UPDATE summaries SET status='reverted' WHERE id=?", (sid_,))
            conn.commit()
    out = _public_summary(conn, conn.execute(
        "SELECT id, session_id, from_seq, to_seq, summary, source_ids, created_at, status, zone "
        "FROM summaries WHERE id=?", (sid_,)
    ).fetchone())
    out.update({"ok": True, "duplicate": already,
                "message": "这条摘要已撤销，不再参与回忆；原文还在，随时可以回看。"})
    return out


def sources(summary_id: str) -> dict:
    conn = db.get_conn()
    sid_ = str(summary_id or "").strip()
    if not sid_:
        raise KeyError("summary_not_found")
    row = conn.execute(
        "SELECT id, session_id, source_ids, status FROM summaries WHERE id=?", (sid_,)
    ).fetchone()
    if not row:
        raise KeyError("summary_not_found")
    ids = _ids_of(row["source_ids"] or "")
    # K648：原话回看最多返回前 300 条，但必须把总数与截断标记一起交给前端，
    # 不能让用户以为摘要只关联了 300 条原话。
    page_ids = ids[:300]
    out = []
    if page_ids:
        q = ",".join("?" for _ in page_ids)
        by_id = {str(r["id"]): r for r in conn.execute(
            f"SELECT id, seq, role, content, time, status FROM messages WHERE id IN ({q})", page_ids
        ).fetchall()}
        for mid in page_ids:
            r = by_id.get(mid)
            if not r:
                out.append({"id": mid, "seq": 0, "role": "",
                            "content": "（这条原话已删除，摘要里仅保留编号）", "time": 0,
                            "status": "missing"})
            elif (r["status"] or "normal") != "normal":
                # K645：软删原话仍留在库里，但回看只给占位，绝不把原文吐出来
                out.append({"id": r["id"], "seq": int(r["seq"] or 0), "role": r["role"],
                            "content": "（这条原话已删除，摘要里仅保留编号）",
                            "time": int(r["time"] or 0), "status": r["status"] or "deleted"})
            else:
                out.append({"id": r["id"], "seq": int(r["seq"] or 0), "role": r["role"],
                            "content": privacy.redact(r["content"] or ""),
                            "time": int(r["time"] or 0), "status": "normal"})
    return {"ok": True, "summary_id": sid_, "status": row["status"] or "active",
            "items": out, "count": len(out), "returned_count": len(out),
            "total_count": len(ids), "truncated": len(ids) > len(page_ids)}


def export_markdown(session_id: str = "", *, include_sources: bool = True) -> str:
    """把可带走的记忆导出成 Markdown；不删库、不改任何状态。"""
    conn = db.get_conn()
    sid = _resolve_session(session_id)
    now = datetime.now(_TZ)
    out: list[str] = []
    out.append("# 小桌记忆导出")
    out.append("")
    out.append(f"- 会话：`{sid}`")
    out.append(f"- 导出时间：{now.strftime('%Y-%m-%d %H:%M')}")
    out.append("- 说明：压缩摘要与原始消息都在本机；本文件只读导出，不会修改记忆。")
    out.append("")

    out.append("## 一、关于你（画像）")
    try:
        rows = conn.execute(
            "SELECT category, facet, value, confidence FROM user_profile "
            "WHERE status='active' ORDER BY category, confidence DESC"
        ).fetchall()
        if rows:
            for r in rows:
                val = privacy.redact(str(r["value"] or "")).strip()
                if val:
                    out.append(f"- **{r['category'] or '其他'} · {r['facet'] or '未分类'}**：{val}")
        else:
            out.append("- （还没有画像条目）")
    except Exception as exc:
        out.append(f"- （画像读取失败：{type(exc).__name__}）")
    out.append("")

    out.append("## 二、记得的事（高显著度情节）")
    try:
        rows = conn.execute(
            "SELECT what, when_time, salience, confidence, tag FROM episodes "
            "WHERE session_id=? AND status='active' ORDER BY salience DESC, when_time DESC",
            (sid,),
        ).fetchall()
        if rows:
            for r in rows:
                when = ""
                if r["when_time"]:
                    try:
                        when = datetime.fromtimestamp(int(r["when_time"]) / 1000, _TZ).strftime("%Y-%m-%d")
                    except Exception:
                        when = ""
                tag = f"「{r['tag']}」" if r["tag"] else ""
                out.append(f"- {('- ' + when + ' ') if when else ''}{tag}{privacy.redact(r['what'] or '')}"
                           f"（显著度 {float(r['salience'] or 0):.2f}）")
        else:
            out.append("- （还没有情节记忆）")
    except Exception as exc:
        out.append(f"- （情节读取失败：{type(exc).__name__}）")
    out.append("")

    out.append("## 三、压缩摘要（可回看原话）")
    summaries = []
    try:
        summaries = conn.execute(
            "SELECT id, from_seq, to_seq, summary, source_ids, created_at, status FROM summaries "
            "WHERE session_id=? ORDER BY from_seq ASC, created_at ASC", (sid,)
        ).fetchall()
    except Exception:
        summaries = []
    if not summaries:
        out.append("- （还没有压缩摘要）")
    for idx, r in enumerate(summaries, 1):
        raw_st = r["status"] or "active"
        if raw_st == "reverted":
            st = "已撤销（不参与回忆，原文仍在）"
        else:
            st = STATUS_LABELS.get(raw_st, raw_st)
        out.append(f"### {idx}. 原话 #{int(r['from_seq'] or 0)}–#{int(r['to_seq'] or 0)} · {st}")
        out.append("")
        for line in str(r["summary"] or "").strip().splitlines():
            line = privacy.redact(line).strip()
            if line:
                out.append(line if line.startswith(("-", "*", "•")) else "- " + line)
        ids = _ids_of(r["source_ids"] or "")
        out.append(f"\n原文条目：{len(ids)} 条；摘要编号：`{r['id']}`")
        if include_sources and ids and raw_st not in ("reverted", "deprecated"):
            try:
                q = ",".join("?" for _ in ids[:8])
                mrows = {str(m["id"]): m for m in conn.execute(
                    f"SELECT id, role, content, status FROM messages WHERE id IN ({q})", ids[:8]
                ).fetchall()}
                quotes = []
                for mid in ids[:8]:
                    m = mrows.get(mid)
                    if not m or (m["status"] or "normal") != "normal":
                        continue
                    who = "你" if m["role"] == "user" else "小桌"
                    text = privacy.redact_clip(re.sub(r"\s+", " ", m["content"] or "").strip(), 160)
                    quotes.append(f"  - {who}：{text}")
                if quotes:
                    out.append("  <details><summary>原话节选（前 8 条）</summary>")
                    out.extend(quotes)
                    out.append("  </details>")
            except Exception:
                pass
        out.append("")

    out.append("## 四、日记")
    try:
        drows = conn.execute(
            "SELECT day, title, text FROM diaries WHERE session_id=? ORDER BY day DESC",
            (sid,),
        ).fetchall()
        if drows:
            for r in drows:
                d_title = privacy.redact(str(r["title"] or ""))
                out.append(f"### {r['day']} {('· ' + d_title) if d_title else ''}")
                out.append("")
                out.append(privacy.redact(str(r["text"] or "")).strip())
                out.append("")
        else:
            out.append("- （还没有日记）")
    except Exception as exc:
        out.append(f"- （日记读取失败：{type(exc).__name__}）")
    out.append("")

    out.append("## 五、带回来的小纪念品")
    try:
        srows = conn.execute(
            "SELECT name, place, note, day, created_at FROM souvenirs ORDER BY created_at DESC"
        ).fetchall()
        if srows:
            for r in srows:
                day = r["day"] or ""
                sv_name = privacy.redact(str(r["name"] or ""))
                sv_place = privacy.redact(str(r["place"] or ""))
                sv_note = privacy.redact(str(r["note"] or ""))
                out.append(f"- {day + ' ' if day else ''}**{sv_name}**（{sv_place}）：{sv_note}")
        else:
            out.append("- （还没有带回过东西）")
    except Exception:
        out.append("- （还没有带回过东西）")
    out.append("")
    # K668：「小桌对你的认识」可读版（画像 / 记下来的事，条数对齐 /api/memory/data-card 的 counts）。
    try:
        from . import knowledge_view as _kv
        out.append(_kv.render_markdown(conn).rstrip())
    except Exception as exc:
        out.append("## 六、小桌对你的认识（可读版）")
        out.append("")
        out.append(f"- （这一节读取失败：{type(exc).__name__}）")
    out.append("")
    out.append("---")
    out.append("想撤销某条压缩摘要：在小桌「记忆星图 / 记忆管理 → 记忆压缩」里点「撤销这条摘要」；原文不会丢。")
    return "\n".join(out) + "\n"