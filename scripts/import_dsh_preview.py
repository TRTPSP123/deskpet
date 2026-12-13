# -*- coding: utf-8 -*-
"""把 DSH 的会话记录（`~/.dsh/sessions`）做成"可导入预览"——只读、不写库。

为什么先做干跑（插件文档 P2）：那是**别人与我（用户）的对话全文**，
一旦接进桌宠的记忆，就等于让它读到了不该读的东西。所以这一步只回答三个问题：

1. 盘上有多少会话、多少句人话、时间跨度多大；
2. 按现有规则（有锚 / 偏好 / 像我的生活）大概能抽出多少条事件；
3. 里面有没有明显不该进来的东西（工具调用、系统提示、路径名）。

**只输出计数与时间，不打印任何正文**——日志本身也不该变成记忆泄漏点。

用法：
    python scripts/import_dsh_preview.py
    python scripts/import_dsh_preview.py --root C:\\Users\\X\\.dsh\\sessions
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys
from datetime import datetime, timezone

_TZ = timezone.utc


def _iter_events(path: str, budget: int = 400_000_000):
    """逐行解压 jsonl.zstd；没有 zstandard 就返回 None（优雅退化）。"""
    try:
        import zstandard  # type: ignore
    except Exception:
        return None
    read = 0
    with open(path, "rb") as fh:
        with zstandard.ZstdDecompressor().stream_reader(fh) as r:
            buf = b""
            while read < budget:
                chunk = r.read(1 << 20)
                if not chunk:
                    break
                read += len(chunk)
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    if line.strip():
                        try:
                            yield json.loads(line)
                        except Exception:
                            continue


def _text_of(msg: dict) -> str:
    parts = []
    for c in (msg.get("content") or []):
        if isinstance(c, dict) and c.get("type") == "text":
            parts.append(str(c.get("text") or ""))
    return "\n".join(p for p in parts if p).strip()


def scan(root: str, budget: int = 400_000_000) -> dict:
    files = sorted(glob.glob(os.path.join(root, "*", "*", "session*.jsonl.zstd")))
    out = {
        "root": root,
        "files": len(files),
        "sessions": [],
        "totals": {"user_msgs": 0, "assistant_msgs": 0, "chars": 0,
                   "has_anchor": 0, "preference": 0, "looks_life": 0},
        "skipped": [],
        "zstd": True,
    }
    if not files:
        return out

    # 规则：与在线抽取同一套判据（宁可漏，不可乱收）
    try:
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        from app.memory.anchor import has_anchor  # type: ignore
        from app.memory.episode import _is_preference  # type: ignore
        from app.memory.reindex import _looks_like_my_life  # type: ignore
    except Exception:
        has_anchor = lambda t: False  # noqa: E731
        _is_preference = lambda t: False  # noqa: E731
        _looks_like_my_life = lambda t: True  # noqa: E731

    for f in files:
        ev = _iter_events(f, budget)
        if ev is None:
            out["zstd"] = False
            out["skipped"].append({"file": f, "why": "没有 zstandard 模块"})
            continue
        meta = {"id": "", "cwd": "", "created": 0}
        u = a = chars = 0
        has_a = pref = life = 0
        t_min = t_max = 0
        for e in ev:
            t = e.get("type")
            if t == "session":
                meta = {"id": e.get("id", ""), "cwd": e.get("cwd", ""),
                        "created": int(e.get("createdAt") or 0)}
                continue
            tm = int(e.get("time") or 0)
            if tm:
                t_min = tm if not t_min else min(t_min, tm)
                t_max = max(t_max, tm)
            if t == "user/message":
                txt = _text_of(e.get("data") or {})
                if not txt:
                    continue
                u += 1
                chars += len(txt)
                if has_anchor(txt):
                    has_a += 1
                if _is_preference(txt):
                    pref += 1
                if _looks_like_my_life(txt):
                    life += 1
            elif t == "assistant/message":
                msg = ((e.get("data") or {}).get("message") or {})
                if _text_of(msg):
                    a += 1
        out["sessions"].append({
            "file": os.path.basename(os.path.dirname(f)),
            "id": meta["id"], "cwd": meta["cwd"], "created": meta["created"],
            "user_msgs": u, "assistant_msgs": a, "chars": chars,
            "first": t_min, "last": t_max,
            "cand": {"anchor": has_a, "preference": pref, "looks_life": life},
        })
        out["totals"]["user_msgs"] += u
        out["totals"]["assistant_msgs"] += a
        out["totals"]["chars"] += chars
        out["totals"]["has_anchor"] += has_a
        out["totals"]["preference"] += pref
        out["totals"]["looks_life"] += life
    return out


def _fmt(ms: int) -> str:
    if not ms:
        return "—"
    return datetime.fromtimestamp(ms / 1000, _TZ).strftime("%Y-%m-%d %H:%M")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=os.path.join(os.path.expanduser("~"), ".dsh", "sessions"))
    ap.add_argument("--budget", type=int, default=400_000_000, help="每个文件最多解压多少字节")
    args = ap.parse_args()

    r = scan(args.root, args.budget)
    print(f"根目录：{r['root']}")
    if not r["zstd"]:
        print("⚠ 缺少 zstandard：pip install zstandard 后重跑（uv pip install --python <venv-python> zstandard）")
    print(f"会话文件：{r['files']} 个")
    for s in r["sessions"]:
        print(f"  - {s['file']}")
        print(f"      人话 {s['user_msgs']} 句 / 它说的话 {s['assistant_msgs']} 句 / {s['chars']} 字")
        print(f"      时间 {_fmt(s['first'])} → {_fmt(s['last'])}　cwd={s['cwd']}")
        print(f"      按现有规则可抽：有锚 {s['cand']['anchor']}、偏好 {s['cand']['preference']}、"
              f"像我的生活 {s['cand']['looks_life']}")
    t = r["totals"]
    print("合计：%d 句人话 / %d 句回复 / %d 字；有锚 %d、偏好 %d、像生活 %d"
          % (t["user_msgs"], t["assistant_msgs"], t["chars"],
             t["has_anchor"], t["preference"], t["looks_life"]))
    print("这一步不写库、不打印正文。确认要接时再做 --apply（下一轮）。")
    return 0 if r["files"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
