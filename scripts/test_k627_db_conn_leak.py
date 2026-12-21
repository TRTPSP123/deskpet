# -*- coding: utf-8 -*-
"""K627 数据库连接泄漏回归测试。

背景：AnyIO 工作线程空闲 10 秒会退出，下一次请求再建新线程；旧实现把每条
SQLite 连接永久塞在 `_all_conns` / `_root_conns` 强引用列表里，线程退出后
连接也不释放，导致句柄和内存随轮询持续上涨（实测 +1 句柄/秒、+5MB/分钟）。

运行：python -X utf8 scripts/test_k627_db_conn_leak.py
输出：eval/autonomy/k627_db_conn_leak.json
"""
from __future__ import annotations

import gc
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k627-"))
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

from app import db  # noqa: E402

RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(detail)})
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail else ""))


def _usable(conn) -> bool:
    try:
        conn.execute("SELECT 1").fetchone()
        return True
    except sqlite3.ProgrammingError:
        return False
    except Exception:
        return False


def _closed(conn) -> bool:
    try:
        conn.execute("SELECT 1").fetchone()
        return False
    except sqlite3.ProgrammingError as exc:
        return "closed" in str(exc).lower()
    except Exception:
        return False


def test_thread_exit_closes_conns():
    """短命线程退出后，它开过的角色库/根库连接必须自动关掉。"""
    captured: list[tuple[sqlite3.Connection, sqlite3.Connection]] = []

    def worker():
        c = db.get_conn()
        r = db.get_root_conn()
        assert _usable(c) and _usable(r)
        captured.append((c, r))

    ths = [threading.Thread(target=worker, name=f"k627-probe-{i}") for i in range(6)]
    for t in ths:
        t.start()
    for t in ths:
        t.join(timeout=10)
    gc.collect()
    # CPython 线程退出即释放 thread-local；留一点时间给弱引用回调
    time.sleep(0.1)
    gc.collect()
    alive_role = [c for c, _ in captured if _usable(c)]
    alive_root = [r for _, r in captured if _usable(r)]
    ck(
        "A01_short_lived_threads_close_role_conns",
        len(captured) == 6 and not alive_role,
        f"captured={len(captured)} alive={len(alive_role)}",
    )
    ck(
        "A02_short_lived_threads_close_root_conns",
        len(captured) == 6 and not alive_root,
        f"captured={len(captured)} alive={len(alive_root)}",
    )
    if hasattr(db, "_live_holder_count"):
        ck("A03_no_dead_holder_left", db._live_holder_count() == 0,
           f"live={db._live_holder_count()}")


def test_close_conn_closes_other_thread_live_conn():
    """close_conn() 仍要能跨线程关掉正在用的连接，别的线程下次取到新连接。"""
    ready = threading.Event()
    stop = threading.Event()
    box: dict = {}

    def worker():
        box["role"] = db.get_conn()
        box["root"] = db.get_root_conn()
        box["role"].execute("SELECT 1").fetchone()
        box["root"].execute("SELECT 1").fetchone()
        ready.set()
        stop.wait(timeout=10)
        # 线程被通知唤醒后重新取连接（模拟 API 线程继续干活）
        box["reopened"] = db.get_conn()
        box["reopened"].execute("SELECT 1").fetchone()
        box["reopened_ok"] = True

    t = threading.Thread(target=worker, name="k627-long-live")
    t.start()
    assert ready.wait(timeout=10)
    db.close_conn()
    ck("B01_close_conn_closes_other_thread_role_conn", _closed(box["role"]))
    stop.set()
    t.join(timeout=10)
    ck("B02_other_thread_reopens_after_close_conn",
       bool(box.get("reopened_ok")) and _closed(box["reopened"]),
       "worker queried new conn, then it closed on thread exit")


def test_set_root_db_path_closes_other_thread_root_conn():
    """搬家重定根库路径时，别的线程持有的旧根库连接也要关掉并重开新路径。"""
    ready = threading.Event()
    go = threading.Event()
    box: dict = {}

    def worker():
        box["old"] = db.get_root_conn()
        box["old"].execute("SELECT 1").fetchone()
        ready.set()
        go.wait(timeout=10)
        box["new"] = db.get_root_conn()
        box["new"].execute("SELECT 1").fetchone()
        rows = box["new"].execute("PRAGMA database_list").fetchall()
        box["actual"] = str(Path(rows[0][2]).resolve()) if rows and rows[0][2] else ""

    t = threading.Thread(target=worker, name="k627-root-switch")
    t.start()
    assert ready.wait(timeout=10)
    new_path = app_cfg.data_dir / "moved" / "deskpet.db"
    new_path.parent.mkdir(parents=True, exist_ok=True)
    db.set_root_db_path(new_path)
    ck("C01_set_root_db_path_closes_other_thread_root_conn", _closed(box["old"]))
    go.set()
    t.join(timeout=10)
    actual = box.get("actual", "")
    ck("C02_other_thread_reopens_new_root_path",
       actual == str(new_path.resolve()), f"actual={actual}")


def test_repeated_worker_churn_does_not_accumulate():
    """模拟 AnyIO 线程池反复起停 40 轮：连接不允许累计。"""
    captured: list[sqlite3.Connection] = []

    def worker():
        c = db.get_conn()
        r = db.get_root_conn()
        c.execute("SELECT 1").fetchone()
        r.execute("SELECT 1").fetchone()
        captured.extend([c, r])

    for i in range(40):
        t = threading.Thread(target=worker, name=f"k627-churn-{i}")
        t.start()
        t.join(timeout=10)
    gc.collect()
    time.sleep(0.1)
    gc.collect()
    alive = sum(1 for c in captured if _usable(c))
    ck("D01_churn_40_workers_no_open_conn_leak",
       len(captured) == 80 and alive == 0,
       f"conns={len(captured)} still_open={alive}")
    if hasattr(db, "_live_holder_count"):
        ck("D02_churn_leaves_zero_live_holder", db._live_holder_count() == 0,
           f"live={db._live_holder_count()}")


def main():
    try:
        test_thread_exit_closes_conns()
        test_close_conn_closes_other_thread_live_conn()
        test_set_root_db_path_closes_other_thread_root_conn()
        test_repeated_worker_churn_does_not_accumulate()
    finally:
        try:
            db.close_conn()
        except Exception:
            pass
    passed = sum(1 for r in RESULTS if r["ok"])
    out = {
        "suite": "k627_db_conn_leak",
        "passed": passed,
        "total": len(RESULTS),
        "all_ok": passed == len(RESULTS),
        "results": RESULTS,
    }
    out_path = ROOT / "eval" / "autonomy" / "k627_db_conn_leak.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nK627 DB conn leak: {passed}/{len(RESULTS)} PASS -> {out_path}")
    sys.exit(0 if out["all_ok"] else 1)


if __name__ == "__main__":
    main()