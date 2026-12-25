# -*- coding: utf-8 -*-
"""把"别处导出的对话"筛成事件（2026-11-22）。

这段逻辑原来只在 `scripts/import_history.py` 里，打包后 `scripts/` 不进安装包，
导致界面上的「从别处搬记忆」在装好的版本里必然 404 式失败（FileNotFoundError）。
所以把可复用的部分搬进 `app/`，脚本改成一个薄壳。

判据与在线抽取完全同一套：
- `reindex._looks_like_my_life`（像不像"我自己的生活"）
- `anchor.has_anchor`（有没有具体的人/事/时间/地点可回指）
- `episode._is_preference`（是不是在看什么/追什么）
再叠一条"施工指令句不要"（`looks_like_instruction`）——搬家时混进来的开发对话不该变成记忆。
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import time
from pathlib import Path

_DEV_HINTS = ("deskpet", "桌宠", "deepseek哈尼斯", "asar", "source-code")
_MAX_TS_MS = 253402300799999


def _norm_time(value) -> int:
    """把秒/毫秒/数字字符串统一成合法毫秒整数；负值/坏值/非有限值归 0。"""
    if value is None or isinstance(value, bool):
        return 0
    try:
        s = str(value).strip()
        if not s:
            return 0
        f = float(s)
    except (TypeError, ValueError, OverflowError):
        return 0
    if not math.isfinite(f) or f <= 0:
        return 0
    t = int(f)
    if t < 10_000_000_000:
        t *= 1000
    return t if t <= _MAX_TS_MS else 0


def decode_ws(name: str) -> str:
    """DSH 把非 ASCII 写成 `~XXXX`（UTF-16 码元），还原成人能读的名字。"""
    name = "" if name is None else str(name)
    out, i = [], 0
    while i < len(name):
        if name[i] == "~" and i + 5 <= len(name):
            hexpart = name[i + 1:i + 5]
            if len(hexpart) == 4 and all(c in "0123456789abcdefABCDEF" for c in hexpart):
                try:
                    code = int(hexpart, 16)
                    i += 5
                    # UTF-16 代理对（emoji/生僻字）：把连续两个 ~XXXX 合成一个码点
                    if 0xD800 <= code <= 0xDBFF and name[i:i + 1] == "~":
                        hexlow = name[i + 1:i + 5]
                        if len(hexlow) == 4 and all(c in "0123456789abcdefABCDEF" for c in hexlow):
                            low = int(hexlow, 16)
                            if 0xDC00 <= low <= 0xDFFF:
                                out.append(chr(0x10000 + ((code - 0xD800) << 10) + (low - 0xDC00)))
                                i += 5
                                continue
                    if 0xD800 <= code <= 0xDFFF:
                        out.append("\ufffd")
                    else:
                        out.append(chr(code))
                    continue
                except Exception:  # noqa: BLE001
                    pass
        out.append(name[i])
        i += 1
    return "".join(out)


def is_dev_workspace(path: str) -> bool:
    if not path:
        return False
    ws = decode_ws(os.path.basename(os.path.dirname(os.path.dirname(str(path)))))
    low = ws.lower()
    return any(h in low for h in _DEV_HINTS)


def looks_like_instruction(t: str) -> bool:
    s = str(t if t is not None else "").strip()
    if not s:
        return False
    if s.startswith("@") or s.startswith("/") or s.startswith("```"):
        return True
    for w in ("帮我改", "帮我写", "把这段", "改一下", "跑一下", ".md", ".py", "http://", "https://",
              "接口", "函数", "报错", "日志", "打包", "构建"):
        if w in s:
            return True
    return False


def _text_parts(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for part in content:
            if isinstance(part, dict):
                out.append(str(part.get("text") or part.get("content") or ""))
            elif isinstance(part, str):
                out.append(part)
        return " ".join(out)
    return ""


def _from_jsonl(path: str):
    out = []
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                o = json.loads(line)
            except Exception:  # noqa: BLE001
                continue
            out.extend(_from_obj(o))
    return out


def _from_obj(o: dict):
    out = []
    if not isinstance(o, dict):
        return out
    if isinstance(o.get("messages"), list):
        for m in o["messages"]:
            out.extend(_from_obj(m))
        return out
    role = str(o.get("role") or o.get("author") or "").lower()
    if role in ("user", "human", "我"):
        role = "user"
    elif role in ("assistant", "ai", "bot", "gpt"):
        role = "assistant"
    else:
        return out
    text = _text_parts(o.get("content") or o.get("text") or "")
    if not text:
        return out
    t = _norm_time(o.get("time") or o.get("timestamp") or 0)
    out.append({"role": role, "text": text.strip(), "time": t})
    return out


def _from_dsh(path: str, budget: int = 800_000_000):
    import zstandard  # 只有读 DSH 会话时才需要

    out = []
    with open(path, "rb") as fh:
        dctx = zstandard.ZstdDecompressor()
        with dctx.stream_reader(fh) as rd:
            buf = b""
            read = 0
            while read < budget:
                chunk = rd.read(65536)
                if not chunk:
                    break
                read += len(chunk)
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        o = json.loads(line.decode("utf-8", "replace"))
                    except Exception:  # noqa: BLE001
                        continue
                    if not isinstance(o, dict):
                        continue
                    typ = o.get("type") or ""
                    if typ not in ("user/message", "assistant/message"):
                        continue
                    data = o.get("data") or {}
                    if not isinstance(data, dict):
                        continue
                    role = "user" if typ.startswith("user") else "assistant"
                    content = data.get("content")
                    text = _text_parts(content) or str(data.get("text") or "")
                    if not text:
                        continue
                    t = _norm_time(o.get("time") or 0)
                    out.append({"role": role, "content": text.strip(), "text": text.strip(), "time": t})
    return out


def load_any(path: str):
    low = path.lower()
    if low.endswith(".zstd"):
        return _from_dsh(path)
    if low.endswith(".jsonl"):
        return _from_jsonl(path)
    if low.endswith(".json"):
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            o = json.load(fh)
        if isinstance(o, list):
            return [x for m in o for x in _from_obj({"messages": [m]})]
        return _from_obj(o)
    out = []
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            s = line.strip()
            for pre in ("我：", "我:", "用户：", "用户:", "User:", "user:"):
                if s.startswith(pre):
                    txt = s[len(pre):].strip()
                    if txt:
                        out.append({"role": "user", "text": txt, "time": 0})
                    break
    return out


def plan(items, since_ms: int = 0, limit: int = 500):
    from .anchor import has_anchor
    from .episode import _is_preference
    from .reindex import _looks_like_my_life
    from .tags import tag_of

    try:
        since = max(0, int(since_ms or 0))
    except (TypeError, ValueError, OverflowError):
        since = 0
    if isinstance(limit, bool):
        limit_i = 500
    else:
        try:
            limit_i = int(limit)
        except (TypeError, ValueError, OverflowError):
            limit_i = 500
    if limit_i <= 0:
        return []
    if items is None:
        return []
    try:
        source_items = list(items)
    except TypeError:
        return []

    cands, seen = [], set()
    for it in source_items:
        if not isinstance(it, dict) or it.get("role") != "user":
            continue
        raw_text = it.get("text")
        if not isinstance(raw_text, str):
            continue
        t = raw_text.strip()
        if len(t) < 4:
            continue
        tm = _norm_time(it.get("time"))
        if since and tm and tm < since:
            continue
        if looks_like_instruction(t):
            continue
        if not _looks_like_my_life(t):
            continue
        pref = _is_preference(t)
        anchor = has_anchor(t)
        if not (pref or anchor):
            continue
        key = t.replace(" ", "")[:14]
        if key in seen:
            continue
        seen.add(key)
        cands.append({
            "text": t[:60], "when": tm or int(time.time() * 1000),
            "tag": tag_of(t) or "", "kind": "preference" if pref else "anchor",
            "salience": 0.72 if pref else 0.8,
        })
        if len(cands) >= limit_i:
            break
    return cands


def snapshot() -> str:
    try:
        from ..core import backup

        p = backup.snapshot_data("import")
        return str(p or "")
    except Exception:  # noqa: BLE001
        return ""


def apply(cands, source: str = "import"):
    from .. import db

    conn = db.get_conn()
    now = int(time.time() * 1000)
    created = skipped = 0
    src = str(source or "import").strip() or "import"
    try:
        seq = list(cands or [])
    except TypeError:
        seq = []
    with db._lock:
        for c in seq:
            if not isinstance(c, dict):
                continue
            raw_text = c.get("text")
            if not isinstance(raw_text, str):
                continue
            text = raw_text.strip()
            if not text:
                continue
            when = _norm_time(c.get("when")) or now
            try:
                sal = float(c.get("salience", 0.8))
            except (TypeError, ValueError, OverflowError):
                sal = 0.8
            if not math.isfinite(sal):
                sal = 0.8
            sal = max(0.0, min(1.0, sal))
            tag = str(c.get("tag") or "").strip()
            dup = conn.execute(
                "SELECT 1 FROM episodes WHERE status='active' AND what=?", (text,)
            ).fetchone()
            if dup:
                skipped += 1
                continue
            ep_id = "im" + hashlib.sha1(
                f"{text}\x00{when}".encode("utf-8")
            ).hexdigest()[:13]
            conn.execute(
                "INSERT INTO episodes(id, session_id, who, when_time, what, source_ids, salience,"
                " tag, created_at, facets) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (ep_id, "", "user", when, text, src, sal,
                 tag, now, ""),
            )
            created += 1
        conn.commit()
    return created, skipped
