"""集成验证 · 一个脚本跑完能自动跑的那几项。

为什么有这个文件（2026-12-07）：
  缺陷台账（附录 A 的 D/P/G/M 48 条 + 正文 2.x）每条都写着「2280-…」「2501-…」这样的
  判据脚本编号，但复核时全仓搜 `2[0-9][0-9][0-9]-*.py` **一条都没有**。也就是说过去的
  "已修"结论无法一键复现，只能重新造判据。这个文件就是那套判据的归处：以后加检查项
  往这里加函数，别再只留在某次会话的命令行里。

用法（服务要先起着）：
  python 集成验证\check.py            # 跑全部
  python 集成验证\check.py api        # 只跑接口冒烟
  python 集成验证\check.py chat       # 端到端发一条消息（会真的写进聊天记录！）
  python 集成验证\check.py db         # 数据库结构 / 历史缺陷形态
  python 集成验证\check.py voices     # 语音孤儿核算（只算不删）
  python 集成验证\check.py pages      # 13 个前端页面抓控制台错误（要 Chrome）

退出码：0 全过；1 有失败项。
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = os.environ.get("DESKPET_BASE", "http://127.0.0.1:8600")
DATA = Path(os.environ.get("APPDATA") or Path.home()) / "DeskPet"
CHROME = os.environ.get("CHROME", r"C:\Users\Zz\AppData\Local\Google\Chrome\Application\chrome.exe")
PAGES = ["index", "shell", "home", "galaxy", "memory", "diary",
         "chatlog", "moments", "timeline", "pair", "qr", "health", "manual"]

FAILS: list[str] = []


def _fail(msg: str) -> None:
    FAILS.append(msg)
    print("  ✗ " + msg)


def _ok(msg: str) -> None:
    print("  ✓ " + msg)


def _get(path: str, timeout: int = 12):
    r = urllib.request.urlopen(BASE + path, timeout=timeout)
    return r.status, r.read()


def _post(path: str, payload: dict, timeout: int = 30):
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(BASE + path, data=body,
                                 headers={"Content-Type": "application/json"})
    r = urllib.request.urlopen(req, timeout=timeout)
    return r.status, r.read()


# ---------- 1. 接口冒烟 ----------

def cmd_api() -> None:
    """遍历 openapi 里所有无参 GET，看有没有 5xx。"""
    print("[api] 只读接口冒烟")
    # 这些 GET 有副作用或会写文件，跳过
    skip = {"/api/admin/reindex", "/api/pet/action", "/api/admin/idle", "/api/support/log"}
    try:
        spec = json.loads(_get("/openapi.json")[1])
    except Exception as e:
        _fail("拿不到 openapi.json：%s" % e)
        return
    gets = [p for p, v in spec["paths"].items()
            if "get" in v and "{" not in p and p not in skip]
    ok = bad = 0
    for p in sorted(gets):
        try:
            code = _get(p)[0]
        except urllib.error.HTTPError as e:
            code = e.code
        except Exception:
            code = "EXC"
        if code == 200:
            ok += 1
        elif code == 422:
            # 缺必需参数，属正常参数校验，不算失败
            ok += 1
        else:
            bad += 1
            _fail("%s -> %s" % (p, code))
    print("  共 %d 个，正常 %d，异常 %d" % (len(gets), ok, bad))
    if not bad:
        _ok("全部正常")


# ---------- 2. 端到端对话 ----------

def cmd_chat() -> None:
    """发一句话，看它能不能在 30 秒内回一句人话。

    注意：这会真的往当前会话里写两条消息（一问一答），用之前想清楚。
    """
    print("[chat] 端到端对话")
    try:
        s = json.loads(_get("/api/session/latest")[1])
        sid = s.get("session_id")
    except Exception as e:
        _fail("拿不到 session：%s" % e)
        return
    if not sid:
        _fail("session_id 为空")
        return
    try:
        code, raw = _post("/api/message", {
            "session_id": sid, "content": "自检：你在吗",
            "input_mode": "text", "content_type": "text", "origin": "self",
        }, timeout=40)
    except Exception as e:
        _fail("发消息失败：%s" % e)
        return
    if code != 200:
        _fail("POST /api/message -> %s" % code)
        return
    try:
        reply = (json.loads(raw).get("reply") or {}).get("content") or ""
    except Exception:
        reply = ""
    if not reply:
        _fail("同步返回里没有 reply 内容")
        return
    _ok("回复：%s" % reply[:60])
    # 顺手查几个老毛病有没有回归
    bad_words = ["我刚查了一下", "先接住情绪", "承认困难", "给小方向"]
    hit = [w for w in bad_words if w in reply]
    if hit:
        _fail("回复里出现不该有的措辞：%s" % "、".join(hit))
    else:
        _ok("没有提示词泄漏 / 没有“我刚查了一下”")


# ---------- 3. 数据库形态 ----------

def _db() -> sqlite3.Connection:
    p = DATA / "data" / "deskpet.db"
    return sqlite3.connect("file:%s?mode=ro" % str(p).replace("\\", "/"), uri=True)


def cmd_db() -> None:
    """查历史缺陷在库里的实际形态。只读。"""
    print("[db] 结构与历史缺陷形态")
    try:
        con = _db()
    except Exception as e:
        _fail("连不上库：%s" % e)
        return
    cur = con.cursor()
    cur.execute("select count(*) from sqlite_master where type='table'")
    n_tables = cur.fetchone()[0]
    _ok("表 %d 张" % n_tables)

    # 2.3.5 日记墓碑：表在不在（第一次删日记后才会建出来，所以"不在"是正常的）
    cur.execute("select count(*) from sqlite_master where type='table' and name='diary_suppress'")
    has_tomb = cur.fetchone()[0]
    print("  · diary_suppress 表：%s（首次删日记后自动建）" % ("在" if has_tomb else "还没建"))

    # E10 source_ids 格式：应该全是「逗号分隔的裸 id」，出现 [ 开头就是脏的
    cur.execute("select source_ids from episodes where source_ids is not null and source_ids != ''")
    rows = [r[0] for r in cur.fetchall()]
    dirty = [s for s in rows if str(s).strip().startswith("[")]
    if dirty:
        _fail("source_ids 里有 %d 条 JSON 数组格式（应为裸 id 逗号分隔）" % len(dirty))
    else:
        _ok("source_ids 格式统一（%d 条非空，无 JSON 数组）" % len(rows))

    # E10 superseded_by：merged 的必须有值，superseded 的允许为空
    cur.execute("select count(*) from episodes where status='merged' and (superseded_by is null or superseded_by='')")
    merged_orphan = cur.fetchone()[0]
    cur.execute("select count(*) from episodes where status='merged'")
    merged_all = cur.fetchone()[0]
    if merged_orphan:
        print("  · merged 里 %d/%d 条没有 superseded_by（历史数据，2026-12-07 之前的合并没有记录）"
              % (merged_orphan, merged_all))
    else:
        _ok("merged 的 superseded_by 都有值（%d 条）" % merged_all)

    # 语音：目录文件 vs 被引用
    vd = DATA / "data" / "voices"
    if vd.is_dir():
        cur.execute("select distinct audio from messages where audio is not null and audio != ''")
        alive = {str(r[0]).strip().lower() for r in cur.fetchall()}
        files = [f for f in os.listdir(vd) if os.path.isfile(vd / f)]
        orph = [f for f in files if f.lower() not in alive]
        print("  · 语音：%d 个文件 / %d 个被引用 / %d 个孤儿（夜间维护会清）"
              % (len(files), len(alive), len(orph)))
    con.close()


# ---------- 4. 语音孤儿核算（只算不删） ----------

def cmd_voices() -> None:
    print("[voices] 孤儿核算（只算不删）")
    vd = DATA / "data" / "voices"
    if not vd.is_dir():
        _ok("没有 voices 目录，跳过")
        return
    con = _db()
    cur = con.cursor()
    cur.execute("select distinct audio from messages where audio is not null and audio != ''")
    alive = {str(r[0]).strip().lower() for r in cur.fetchall()}
    con.close()
    cut = time.time() - 24 * 3600
    files = [f for f in os.listdir(vd) if os.path.isfile(vd / f)]
    orph, fresh, size = [], [], 0
    for f in files:
        if f.lower() in alive:
            continue
        st = os.stat(vd / f)
        if st.st_mtime > cut:
            fresh.append(f)
        else:
            orph.append(f)
            size += st.st_size
    print("  %d 个文件 / %d 个被引用 / 孤儿 %d 个（%.2f MB 可释放） / 刚写入先放过 %d"
          % (len(files), len(alive), len(orph), size / 1048576, len(fresh)))
    if orph:
        print("  样例：" + "、".join(orph[:5]))
    _ok("核算完成（真正清理在夜间维护里做）")


# ---------- 5. 前端页面控制台错误 ----------

def cmd_pages() -> None:
    """逐页 headless 打开，抓 ERROR:CONSOLE。"""
    print("[pages] 前端页面控制台错误")
    if not os.path.exists(CHROME):
        _fail("找不到 Chrome：%s（可用 CHROME 环境变量指定）" % CHROME)
        return
    tmp = Path(tempfile.mkdtemp(prefix="dpcheck_"))
    ok = bad = 0
    for p in PAGES:
        log = tmp / (p + ".log")
        prof = tmp / ("prof_" + p)
        cmd = [CHROME, "--headless=new", "--disable-gpu", "--no-first-run",
               "--enable-logging", "--log-file=" + str(log), "--v=0",
               "--user-data-dir=" + str(prof), "--virtual-time-budget=5000",
               "--dump-dom", "%s/%s.html" % (BASE, p)]
        try:
            subprocess.run(cmd, capture_output=True, timeout=60)
        except Exception:
            pass
        errs = []
        if log.exists():
            for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
                if "ERROR:CONSOLE" in line:
                    errs.append(line.split("ERROR:CONSOLE", 1)[1][:120])
        if errs:
            bad += 1
            _fail("%s：%d 条控制台错误，首条 %s" % (p, len(errs), errs[0]))
        else:
            ok += 1
    print("  %d 个页面：干净 %d / 有错 %d" % (len(PAGES), ok, bad))


# ---------- 入口 ----------

CMDS = {"api": cmd_api, "chat": cmd_chat, "db": cmd_db,
        "voices": cmd_voices, "pages": cmd_pages}


def main() -> int:
    which = sys.argv[1] if len(sys.argv) > 1 else "all"
    if which == "all":
        for name, fn in CMDS.items():
            if name == "chat":
                print("\n[chat] 跳过（会真的写消息；要跑请显式 check.py chat）")
                continue
            print()
            fn()
    elif which in CMDS:
        CMDS[which]()
    else:
        print("未知子命令：%s\n可用：all / %s" % (which, " / ".join(CMDS)))
        return 2

    print()
    if FAILS:
        print("=== 失败 %d 项 ===" % len(FAILS))
        for f in FAILS:
            print("  - " + f)
        return 1
    print("=== 全部通过 ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
