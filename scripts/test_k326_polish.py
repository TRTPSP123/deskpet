"""K326 后端验证：热更新 web.pak 判定 + 自主探索 auto/manual 计数/全屏闸门/今日手帐。

运行：python scripts/test_k326_polish.py
输出：eval/autonomy/k326_backend.json
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k326-"))
os.environ["APPDATA"] = str(TMP / "appdata")
os.environ["DESKPET_ASSISTANT_TODAY"] = "2026-12-20"
HUB_DB = TMP / "hub.sqlite3"
HUB_CFG = TMP / "hub.mcp.json"
HUB_SCRIPT = ROOT / "scripts" / "workbench_hub_mcp.py"
for _k, _v in {
    "WORKBENCH_HUB_MODE": "mock",
    "WORKBENCH_HUB_DB": str(HUB_DB),
    "WORKBENCH_HUB_WORKSPACE": str(TMP / "hub-ws"),
    "WORKBENCH_HUB_BOARD_DIR": str(TMP / "boards"),
    "DESKPET_ASSISTANT_HUB_DB": str(HUB_DB),
    "DESKPET_ASSISTANT_HUB_SCRIPT": str(HUB_SCRIPT),
    "DESKPET_ASSISTANT_HUB_CONFIG": str(HUB_CFG),
    "DESKPET_ASSISTANT_WORKSPACE": str(TMP / "lead-ws"),
}.items():
    os.environ[_k] = _v
HUB_CFG.write_text(json.dumps({"mcpServers": {"workbench_hub": {"command": sys.executable, "args": [str(HUB_SCRIPT)]}}}, ensure_ascii=False), encoding="utf-8")
sys.path.insert(0, str(ROOT))

from app.config import config as app_cfg
app_cfg.data_dir = TMP / "appdata" / "data"
app_cfg.data_dir.mkdir(parents=True, exist_ok=True)
app_cfg.db_path = app_cfg.data_dir / "deskpet.db"

RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1500]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + s[:280] if detail != "" else ""), flush=True)


def _touch(p: Path, text: str = "x") -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def test_web_bundle() -> None:
    from app import web_bundle as wb
    base = TMP / "webtest"
    ext = base / "ext"
    _touch(ext / "index.html", "idx")
    _touch(ext / "app.js", "js")
    pak = base / "web.pak"
    ck("W1_no_pak_uses_external", wb.external_web_wins(ext, pak, "2.1.32") is True)
    pak.write_bytes(b"PK-fake")
    pak_t = 1_800_000_000.0
    os.utime(pak, (pak_t, pak_t))
    # 老逻辑会因外部文件 mtime 很新而误用；无标记的新逻辑必须让 pak 赢
    far = time.time() + 86400
    os.utime(ext / "index.html", (far, far))
    os.utime(ext / "app.js", (far, far))
    ck("W2_unmarked_stale_external_ignored_when_pak_exists",
       wb.external_web_wins(ext, pak, "2.1.32") is False, {"ext_mtime": far, "pak_mtime": pak_t})

    marker = ext / wb.HOT_MARKER
    marker.write_text(json.dumps({"version": "2.1.31", "at": far}), encoding="utf-8")
    ck("W3_old_hot_version_ignored", wb.external_web_wins(ext, pak, "2.1.32") is False)
    marker.write_text(json.dumps({"version": "2.1.33", "at": 0}), encoding="utf-8")
    ck("W4_newer_hot_version_wins", wb.external_web_wins(ext, pak, "2.1.32") is True)
    marker.write_text(json.dumps({"version": "2.1.32", "at": pak_t - 5}), encoding="utf-8")
    ck("W5_same_version_older_than_pak_loses", wb.external_web_wins(ext, pak, "2.1.32") is False)
    marker.write_text(json.dumps({"version": "2.1.32", "at": pak_t + 120}), encoding="utf-8")
    ck("W6_same_version_hot_after_pak_wins", wb.external_web_wins(ext, pak, "2.1.32") is True)
    marker.write_text("{bad json", encoding="utf-8")
    ck("W7_bad_marker_falls_back_to_pak", wb.external_web_wins(ext, pak, "2.1.32") is False)
    marker.write_text(json.dumps({"version": "2.1.33", "at": far}), encoding="utf-8")
    (ext / "app.js").unlink()
    ck("W8_incomplete_external_never_wins", wb.external_web_wins(ext, pak, "2.1.32") is False)


def test_release_marker() -> None:
    import app.version as ver_mod
    import tools_release as tr
    old_app = tr.APP
    t_app = TMP / "release_app"
    try:
        tr.APP = t_app
        ok = tr.hot_web()
        marker = t_app / "web" / ".hot_update.json"
        info = json.loads(marker.read_text(encoding="utf-8")) if marker.exists() else {}
        ck("W9_tools_release_hot_writes_marker",
           bool(ok) and info.get("version") == ver_mod.VERSION and int(info.get("at") or 0) > 0,
           {"ok": ok, "marker": info, "version": ver_mod.VERSION})
        from app import web_bundle as wb
        pak = TMP / "release_pak" / "web.pak"
        pak.parent.mkdir(parents=True, exist_ok=True)
        pak.write_bytes(b"PK")
        os.utime(pak, (int(info.get("at") or 0) - 600, int(info.get("at") or 0) - 600))
        win_old_pak = wb.external_web_wins(t_app / "web", pak, ver_mod.VERSION)
        os.utime(pak, (int(info.get("at") or 0) + 600, int(info.get("at") or 0) + 600))
        lose_new_pak = wb.external_web_wins(t_app / "web", pak, ver_mod.VERSION)
        ck("W10_hot_marker_orders_vs_pak_mtime",
           win_old_pak is True and lose_new_pak is False,
           {"hot_at": info.get("at"), "win_old_pak": win_old_pak, "lose_new_pak": lose_new_pak})
    finally:
        tr.APP = old_app


def test_main_wiring() -> None:
    from app import main as main_mod
    base = TMP / "mainwire"
    ext = base / "ext"
    _touch(ext / "index.html", "i")
    _touch(ext / "app.js", "j")
    pak = base / "web.pak"
    pak.write_bytes(b"PK")
    old_ext, old_pak = main_mod._WEB_EXTERNAL, main_mod._WEB_PAK
    try:
        main_mod._WEB_EXTERNAL, main_mod._WEB_PAK = ext, pak
        r_old = main_mod._external_web_newer_than_pak()
        (ext / ".hot_update.json").write_text(json.dumps({"version": "2.1.99", "at": time.time() + 999}), encoding="utf-8")
        r_new = main_mod._external_web_newer_than_pak()
        ck("W11_main_delegates_to_web_bundle",
           r_old is False and r_new is True, {"stale": r_old, "newer_hot": r_new})
    finally:
        main_mod._WEB_EXTERNAL, main_mod._WEB_PAK = old_ext, old_pak


def test_autonomy() -> None:
    from app.assistant import autonomy
    from app import db, settings_store
    from app.safety import foreground as fg

    # M1：老库没有 origin 列 → _ensure 自动补列，历史行按 auto
    mem = sqlite3.connect(":memory:")
    mem.execute(
        "CREATE TABLE autonomy_journal (id TEXT PRIMARY KEY, session_id TEXT NOT NULL, day TEXT NOT NULL,"
        " kind TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL, source_type TEXT NOT NULL DEFAULT '',"
        " source_id TEXT NOT NULL DEFAULT '', evidence TEXT NOT NULL DEFAULT '', created_at INTEGER NOT NULL)")
    mem.execute("INSERT INTO autonomy_journal VALUES('old1','s','2026-12-19','observe','旧条目','b','','','',1)")
    autonomy._ensure(mem)
    cols = {str(r[1]) for r in mem.execute("PRAGMA table_info(autonomy_journal)").fetchall()}
    origin_old = mem.execute("SELECT origin FROM autonomy_journal WHERE id='old1'").fetchone()[0]
    ck("M1_old_journal_migration_origin_default_auto",
       "origin" in cols and origin_old == "auto", {"cols": sorted(cols), "origin": origin_old})
    mem.close()

    s = settings_store
    s.set("assistant.enabled", "1"); s.set("assistant.lead", "workbuddy")
    s.set("assistant.autonomy_enabled", "1"); s.set("assistant.autonomy_daily", "2")
    s.set("ui.focus_auto", "1")

    now_real = int(time.time() * 1000)
    hc = sqlite3.connect(str(HUB_DB))
    hc.executescript("""
      CREATE TABLE tasks(id TEXT PRIMARY KEY, platform TEXT, prompt TEXT, status TEXT,
                         created_at INTEGER, updated_at INTEGER, error TEXT);
    """)
    hc.executemany("INSERT INTO tasks VALUES(?,?,?,?,?,?,?)", [
        ("t1", "qoder_cn", "整理周报", "waiting_approval", now_real - 30000, now_real - 2000, ""),
        ("t2", "workbuddy", "整理会议纪要", "running", now_real - 20000, now_real - 1000, ""),
        ("t3", "xiaohuanxiong", "画图", "done", now_real - 80000, now_real - 6000, ""),
    ])
    hc.commit(); hc.close()

    conn = db.get_conn()
    sid = "sid_k326"
    conn.execute("INSERT INTO sessions(id, created_at, last_active_at, status) VALUES(?,?,?,?)",
                 (sid, now_real - 3600000, now_real - 3600000, "active"))
    conn.commit()
    noon = int(_dt.datetime(2026, 12, 20, 10, 0, 0).timestamp() * 1000)

    # K1 手动不占自动名额
    r_m1 = autonomy.tick(sid, now_ms=noon, force=True, allow_lead=False)
    ov1 = autonomy.overview(sid, now_ms=noon + 1000)
    ck("K1_manual_tick_marked_manual_and_not_counted_in_cap",
       bool(r_m1.get("created")) and r_m1["created"].get("origin") == "manual"
       and ov1["counts"]["explored_today"] == 0 and ov1["counts"]["manual_today"] == 1
       and ov1["counts"]["journal_total"] == 1,
       {"created_origin": (r_m1.get("created") or {}).get("origin"), "counts": ov1["counts"]})

    # K2 自动探索仍可跑满 2 次/天（不被手动消耗）
    r_a1 = autonomy.tick(sid, now_ms=noon + 30 * 60 * 1000, force=False, allow_lead=False)
    r_a2 = autonomy.tick(sid, now_ms=noon + 60 * 60 * 1000, force=False, allow_lead=False)
    r_a3 = autonomy.tick(sid, now_ms=noon + 90 * 60 * 1000, force=False, allow_lead=False)
    ov2 = autonomy.overview(sid, now_ms=noon + 91 * 60 * 1000)
    ck("K2_auto_gets_full_daily_cap_independent_of_manual",
       (r_a1.get("created") or {}).get("origin") == "auto"
       and (r_a2.get("created") or {}).get("origin") == "auto"
       and r_a3.get("skipped") == "daily_cap"
       and ov2["counts"]["explored_today"] == 2 and ov2["counts"]["manual_today"] == 1
       and ov2["counts"]["daily_cap"] == 2,
       {"a1": (r_a1.get("created") or {}).get("origin"), "a2": (r_a2.get("created") or {}).get("origin"),
        "a3_skip": r_a3.get("skipped"), "counts": ov2["counts"]})

    # K3 到上限后手动仍可翻，且手动计数 +1
    r_m2 = autonomy.tick(sid, now_ms=noon + 120 * 60 * 1000, force=True, allow_lead=False)
    ov3 = autonomy.overview(sid, now_ms=noon + 121 * 60 * 1000)
    ck("K3_manual_allowed_after_auto_cap",
       bool(r_m2.get("created")) and r_m2["created"].get("origin") == "manual"
       and ov3["counts"]["explored_today"] == 2 and ov3["counts"]["manual_today"] == 2,
       {"skip": r_m2.get("skipped"), "created_origin": (r_m2.get("created") or {}).get("origin"),
        "counts": ov3["counts"]})

    # K4 今日手帐只回当天；昨天条目只进 journal_total
    yday = noon - 24 * 3600 * 1000
    yent = autonomy._insert_journal(conn, sid, autonomy.day_key(yday), "observe", "昨天的事", "昨天",
                                    "self", "test:yday", "", yday, origin="manual")
    ov4 = autonomy.overview(sid, now_ms=noon + 122 * 60 * 1000)
    ids = [j["id"] for j in ov4["journal"]]
    titles = [j["title"] for j in ov4["journal"]]
    ck("K4_overview_journal_is_today_only",
       yent["id"] not in ids and all("昨天的事" not in t for t in titles)
       and len(titles) == 4 and ov4["counts"]["journal_total"] == 5 and ov4["counts"]["manual_today"] == 2,
       {"journal_ids": ids[:6], "titles": titles[:6], "total": ov4["counts"]["journal_total"], "today": ov4["day"]})

    # K5 全屏自动安静闸门：自动 tick / 自动找总管都跳过；手动按钮/关掉 focus_auto 不受影响
    day2_noon = noon + 24 * 3600 * 1000
    orig_fs = fg.fullscreen_active
    fg.fullscreen_active = lambda: True
    try:
        r_fs = autonomy.tick(sid, now_ms=day2_noon, force=False, allow_lead=False)
        chat_fs = autonomy.chat_with_lead(sid, manual=False, now_ms=day2_noon, blocking=False)
        ov_fs = autonomy.overview(sid, now_ms=day2_noon)
        r_manual_fs = autonomy.tick(sid, now_ms=day2_noon + 1000, force=True, allow_lead=False)
        ck("K5_fullscreen_auto_gate_and_manual_bypass",
           r_fs.get("skipped") == "fullscreen" and chat_fs.get("skipped") == "fullscreen"
           and ov_fs["gate"].get("fullscreen") is True
           and bool(r_manual_fs.get("created")) and r_manual_fs["created"].get("origin") == "manual",
           {"tick": r_fs.get("skipped"), "chat": chat_fs.get("skipped"),
            "gate": ov_fs["gate"], "manual_created": bool(r_manual_fs.get("created"))})
        s.set("ui.focus_auto", "0")
        hc2 = sqlite3.connect(str(HUB_DB))
        hc2.execute("INSERT INTO tasks VALUES(?,?,?,?,?,?,?)",
                    ("t4", "doubao", "补一条第二天的任务", "done", now_real - 1000, now_real, ""))
        hc2.commit(); hc2.close()
        r_noauto = autonomy.tick(sid, now_ms=day2_noon + 30 * 60 * 1000, force=False, allow_lead=False)
        ck("K6_fullscreen_auto_switch_off_allows_auto",
           r_noauto.get("skipped") != "fullscreen" and bool(r_noauto.get("created"))
           and r_noauto["created"].get("origin") == "auto",
           {"skipped": r_noauto.get("skipped"), "origin": (r_noauto.get("created") or {}).get("origin"),
            "title": (r_noauto.get("created") or {}).get("title")})
    finally:
        s.set("ui.focus_auto", "1")
        fg.fullscreen_active = orig_fs


def main() -> int:
    test_web_bundle()
    test_release_marker()
    test_main_wiring()
    test_autonomy()
    out = {"ok": all(r["ok"] for r in RESULTS), "total": len(RESULTS),
           "passed": sum(1 for r in RESULTS if r["ok"]), "results": RESULTS}
    out_dir = ROOT / "eval" / "autonomy"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "k326_backend.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"SUMMARY {out['passed']}/{out['total']}")
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())