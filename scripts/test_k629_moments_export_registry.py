# -*- coding: utf-8 -*-
"""K629 朋友圈素材去重 / 点赞切换污染与孤儿行 / 导出记忆库漏 WAL / 角色注册表自愈不落盘 回归。

运行：python -X utf8 scripts/test_k629_moments_export_registry.py
输出：eval/autonomy/k629_moments_export_registry.json
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest.mock as mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k629-test-"))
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

_EXT_WEB = TMP / "appdata" / "web"
_EXT_WEB.mkdir(parents=True, exist_ok=True)
for _f in ("index.html", "app.js"):
    (_EXT_WEB / _f).write_text(
        "<!doctype html><title>test</title>" if _f.endswith(".html") else "", encoding="utf-8"
    )
for _f in ("moments.html", "shell.html", "social.html", "mini.html", "overlay.html", "group.html"):
    if (ROOT / "web" / _f).exists():
        shutil.copy2(ROOT / "web" / _f, _EXT_WEB / _f)

RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1600]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(s)[:300] if detail != "" else ""), flush=True)


def main() -> int:
    from app import db
    from app.core import characters as ch
    from app.core import moment_gen as mg
    from fastapi.testclient import TestClient
    from app.main import app as fastapi_app

    conn = db.get_root_conn()
    ch.ensure()
    # 朋友圈功能开关注入：部分默认值可能关闭，测试直接打开
    conn.execute("INSERT OR IGNORE INTO feature_toggles(key, enabled) VALUES('moments', 1)")
    conn.execute("UPDATE feature_toggles SET enabled=1 WHERE key='moments'")
    conn.execute("DELETE FROM moments")
    conn.execute("DELETE FROM moment_comments")
    conn.execute("DELETE FROM moment_likes")
    conn.commit()
    client = TestClient(fastapi_app, raise_server_exceptions=False, base_url="http://127.0.0.1:8600")

    # ============================================================
    # A. 朋友圈素材去重：source_ref 存 {type, ref}，挑选时也必须同构比较
    # ============================================================
    used_mat = {"type": "chat", "text": "用过的那条聊天素材", "ref": {"msg_id": 101, "role": "user"}}
    used_ref = json.dumps({"type": used_mat["type"], "ref": used_mat["ref"]},
                          ensure_ascii=False, sort_keys=True)
    cur = conn.execute(
        "INSERT INTO moments(content, sticker, mood, source_type, source_ref, time_slot, created_at) "
        "VALUES(?,?,?,?,?,?,?)",
        ("之前发过的动态", None, "happy", "chat", used_ref, "morning", int(time.time() * 1000)),
    )
    old_mid = int(cur.lastrowid)
    conn.commit()

    fresh_mat = {"type": "memory", "text": "今天新发生的一件小事", "ref": {"episode_id": 202, "tag": "日常"}}
    with mock.patch.object(mg.random, "choice", side_effect=lambda seq: seq[0]):
        picked1 = mg.pick_material([used_mat, fresh_mat])
    ck(
        "A01_pick_material_skips_used_source_ref",
        isinstance(picked1, dict) and picked1.get("type") == "memory"
        and picked1.get("ref") == fresh_mat["ref"] and picked1.get("text") == fresh_mat["text"],
        {"picked": picked1, "used_ref": used_ref},
    )

    # A02：全部素材都用过时放开，不能返回 None 导致永远不发
    with mock.patch.object(mg.random, "choice", side_effect=lambda seq: seq[0]):
        picked2 = mg.pick_material([used_mat])
    ck(
        "A02_pick_material_all_used_falls_back",
        isinstance(picked2, dict) and picked2.get("ref") == used_mat["ref"],
        {"picked": picked2},
    )

    # A03：generate_moment 写库的 source_ref 与挑选去重键同构（写→读闭环）
    with mock.patch.object(mg, "gather_materials", return_value=[used_mat, fresh_mat]), \
            mock.patch.object(mg, "_compose", return_value="今天新发生的一件小事，心里挺舒坦"), \
            mock.patch.object(mg.random, "choice", side_effect=lambda seq: seq[0]):
        made = mg.generate_moment(slot="noon")
    row_new = conn.execute("SELECT source_type, source_ref FROM moments WHERE id=?",
                           (int((made or {}).get("id") or 0),)).fetchone()
    ck(
        "A03_generate_moment_source_ref_matches_key",
        isinstance(made, dict) and made.get("source_type") == "memory"
        and row_new is not None and row_new["source_ref"] == mg._mat_ref_key(fresh_mat)
        and row_new["source_ref"] == json.dumps({"type": "memory", "ref": fresh_mat["ref"]},
                                                ensure_ascii=False, sort_keys=True),
        {"made": made, "stored": dict(row_new) if row_new else None},
    )
    # A04：刚写进库的素材下一次立刻被去重，不会连着两条都用同一素材
    with mock.patch.object(mg.random, "choice", side_effect=lambda seq: seq[0]):
        picked3 = mg.pick_material([fresh_mat])
    # 只剩一条已用素材：应走兜底返回它自身（证明它确实被识别为已用，而不是 fresh 为空才碰巧）
    fresh_only = [m for m in [fresh_mat] if mg._mat_ref_key(m) not in mg._recent_refs()]
    ck(
        "A04_newly_generated_source_ref_is_seen_by_recent",
        isinstance(picked3, dict) and picked3.get("ref") == fresh_mat["ref"] and fresh_only == [],
        {"picked": picked3, "fresh_only": fresh_only},
    )

    # ============================================================
    # B. 朋友圈点赞：不堆「点了个赞」评论、取消赞清理痕迹、不存在动态不写孤儿行
    # ============================================================
    seq_counts = []
    seq_liked = []
    for _ in range(4):
        r = client.post(f"/api/moments/like/{old_mid}")
        body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        seq_liked.append(body.get("liked"))
        n_like = conn.execute("SELECT COUNT(*) AS n FROM moment_likes WHERE moment_id=?", (old_mid,)).fetchone()["n"]
        n_mark = conn.execute(
            "SELECT COUNT(*) AS n FROM moment_comments WHERE moment_id=? AND role='user' AND content='（点了个赞）'",
            (old_mid,)).fetchone()["n"]
        seq_counts.append((int(r.status_code), n_like, n_mark))
    ck(
        "B01_like_toggle_four_times_no_duplicate_markers",
        seq_liked == [True, False, True, False]
        and seq_counts == [(200, 1, 1), (200, 0, 0), (200, 1, 1), (200, 0, 0)],
        {"liked": seq_liked, "counts(status,likes,markers)": seq_counts},
    )

    # B02：旧版堆出来的多条「点了个赞」在下次取消赞时清干净，再赞只留一条
    conn.execute("INSERT INTO moment_likes(moment_id, created_at) VALUES(?,?)", (old_mid, int(time.time() * 1000)))
    now_ms = int(time.time() * 1000)
    for _i in range(3):
        conn.execute("INSERT INTO moment_comments(moment_id, role, content, created_at) VALUES(?,?,?,?)",
                     (old_mid, "user", "（点了个赞）", now_ms))
    conn.commit()
    r_un = client.post(f"/api/moments/like/{old_mid}").json()
    after_un = (
        conn.execute("SELECT COUNT(*) AS n FROM moment_likes WHERE moment_id=?", (old_mid,)).fetchone()["n"],
        conn.execute("SELECT COUNT(*) AS n FROM moment_comments WHERE moment_id=? AND content='（点了个赞）'",
                     (old_mid,)).fetchone()["n"],
    )
    r_re = client.post(f"/api/moments/like/{old_mid}").json()
    after_re = (
        conn.execute("SELECT COUNT(*) AS n FROM moment_likes WHERE moment_id=?", (old_mid,)).fetchone()["n"],
        conn.execute("SELECT COUNT(*) AS n FROM moment_comments WHERE moment_id=? AND content='（点了个赞）'",
                     (old_mid,)).fetchone()["n"],
    )
    ck(
        "B02_like_cleans_legacy_duplicate_markers",
        r_un.get("liked") is False and after_un == (0, 0)
        and r_re.get("liked") is True and after_re == (1, 1),
        {"unlike": r_un, "after_un": after_un, "relike": r_re, "after_re": after_re},
    )

    # B03：给不存在的动态点赞：200+ok:false，不产生孤儿点赞/评论
    likes_before = conn.execute("SELECT COUNT(*) AS n FROM moment_likes").fetchone()["n"]
    comments_before = conn.execute("SELECT COUNT(*) AS n FROM moment_comments").fetchone()["n"]
    rm = client.post("/api/moments/like/999999")
    body_m = rm.json() if rm.headers.get("content-type", "").startswith("application/json") else {}
    likes_after = conn.execute("SELECT COUNT(*) AS n FROM moment_likes").fetchone()["n"]
    comments_after = conn.execute("SELECT COUNT(*) AS n FROM moment_comments").fetchone()["n"]
    ck(
        "B03_like_missing_moment_no_orphan_rows",
        rm.status_code == 200 and body_m.get("ok") is False
        and "不存在" in str(body_m.get("error") or "")
        and (likes_after, comments_after) == (likes_before, comments_before),
        {"status": rm.status_code, "body": body_m,
         "before": [likes_before, comments_before], "after": [likes_after, comments_after]},
    )

    # ============================================================
    # C. 导出记忆库：WAL 未 checkpoint 时也必须导出完整可打开的库
    # ============================================================
    conn.execute("PRAGMA wal_autocheckpoint=0")
    marker = f"k629-wal-only-{int(time.time() * 1000)}"
    conn.execute("INSERT OR REPLACE INTO settings(key, value) VALUES(?, ?)", ("k629_export_marker", marker))
    conn.commit()
    exported_path = ""
    r_exp = client.post("/api/settings/export-memory")
    body_exp = r_exp.json() if r_exp.headers.get("content-type", "").startswith("application/json") else {}
    exported_path = str(body_exp.get("path") or "")
    exp_detail = {"status": r_exp.status_code, "body": body_exp}
    exp_ok = False
    exp_marker = None
    exp_integrity = ""
    if r_exp.status_code == 200 and body_exp.get("ok") and exported_path and Path(exported_path).exists():
        exp_size = Path(exported_path).stat().st_size
        try:
            ec = sqlite3.connect(f"file:{exported_path}?mode=ro", uri=True)
            try:
                exp_integrity = ec.execute("PRAGMA integrity_check").fetchone()[0]
                erow = ec.execute("SELECT value FROM settings WHERE key='k629_export_marker'").fetchone()
                exp_marker = erow[0] if erow else None
                has_tables = all(
                    ec.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone()
                    for t in ("settings", "moments", "moment_likes", "moment_comments")
                )
                exp_ok = exp_integrity == "ok" and exp_marker == marker and bool(has_tables)
            finally:
                ec.close()
        except Exception as e:  # noqa: BLE001
            exp_detail["open_error"] = f"{type(e).__name__}: {e}"
        exp_detail.update({"size": exp_size, "integrity": exp_integrity, "marker_found": exp_marker})
    exp_detail["expect_marker"] = marker
    ck("C01_export_memory_includes_wal_commits", exp_ok, exp_detail)

    # C02：导出的库不含临时文件残留
    leftovers = [p.name for p in app_cfg.data_dir.glob(".*.db.tmp")] if app_cfg.data_dir.exists() else []
    ck(
        "C02_export_memory_no_tmp_leftover",
        bool(exported_path) and Path(exported_path).exists() and leftovers == [],
        {"exported_path": exported_path, "tmp_leftovers": leftovers},
    )
    conn.execute("PRAGMA wal_autocheckpoint=1000")

    # ============================================================
    # D. 角色注册表 ensure() 自愈：剔除脏条目/补默认字段/重置失效 active 都要落盘
    # ============================================================
    reg_path = ch._registry_path()
    default_name = ch._default_name_from_db()
    dirty = {
        "version": 1,
        "active": "ghost-not-exist",
        "items": [
            {"id": ch.DEFAULT_ID, "name": default_name},   # 名字与根库一致，避免改名同步掩盖 bug
            "garbage-entry",
            {"name": "缺 id 的脏条目"},
            {"id": "c-lazy", "name": "懒角色"},             # 缺 aliases/personality 等默认字段
        ],
    }
    reg_path.write_text(json.dumps(dirty, ensure_ascii=False, indent=2), encoding="utf-8")
    reg_mem = ch.ensure()
    disk = json.loads(reg_path.read_text(encoding="utf-8"))
    disk_items = disk.get("items") or []
    disk_by_id = {it.get("id"): it for it in disk_items if isinstance(it, dict)}
    lazy = disk_by_id.get("c-lazy") or {}
    ck(
        "D01_ensure_persists_cleanup_defaults_and_active",
        disk.get("active") == ch.DEFAULT_ID
        and [it.get("id") for it in disk_items] == [ch.DEFAULT_ID, "c-lazy"]
        and lazy.get("aliases") == [] and lazy.get("personality") == {}
        and lazy.get("dir") == "characters/c-lazy" and lazy.get("gender") == ""
        and "llm_active" in lazy and "petpack_id" in lazy
        and [it.get("id") for it in (reg_mem.get("items") or [])] == [ch.DEFAULT_ID, "c-lazy"],
        {"disk_active": disk.get("active"), "disk_ids": [it.get("id") for it in disk_items],
         "lazy": lazy},
    )
    # D02：落盘后再次 ensure 幂等，不会反复改坏文件
    before_text = reg_path.read_text(encoding="utf-8")
    reg_again = ch.ensure()
    after_text = reg_path.read_text(encoding="utf-8")
    ck(
        "D02_ensure_idempotent_after_self_heal",
        before_text == after_text and len(reg_again.get("items") or []) == 2
        and reg_again.get("active") == ch.DEFAULT_ID,
        {"same_text": before_text == after_text, "active": reg_again.get("active")},
    )

    out_path = ROOT / "eval" / "autonomy" / "k629_moments_export_registry.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    passed = sum(1 for r in RESULTS if r["ok"])
    payload = {
        "suite": "K629 朋友圈去重/点赞/导出记忆库/角色注册表自愈",
        "passed": passed,
        "total": len(RESULTS),
        "all_pass": passed == len(RESULTS),
        "results": RESULTS,
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nRESULT {passed}/{len(RESULTS)} PASS -> {out_path}", flush=True)
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())