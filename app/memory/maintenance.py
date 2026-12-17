"""睡眠维护：按权重衰减 + 冷区归档 + 冻存（三档）。

对应 `整合版\17` 的遗忘线：hot → cold → frozen，**只改派生层，不动底本**。
权重 = 显著度 × 时间衰减（人生节点豁免） + 未闭合加成，见 memory/ladder.py。
"""
from __future__ import annotations
from ..core.safe import log_exc as _log_exc  # 静默异常留痕

import time
from pathlib import Path

from .. import db

DECAY_RATE = 0.95          # 每次维护衰减 5%
COLD_THRESHOLD = 0.3       # 跌破 0.3 入冷区
REACTIVATE_THRESHOLD = 0.5  # 回升到 0.5 回热区（线索召回已直接置 1.0，这里兜底）
ARCHIVE_DAYS = 90          # 90 天未访问直接归档

# #29 遗忘曲线参数化：这四个数是"它忘得多快"的四个旋钮，允许在设置里调
#   mem.decay_rate      每次维护乘多少（0.80–0.99；越小人忘得越快）
#   mem.cold_line       跌破多少入冷区（0.10–0.60）
#   mem.reactivate_line 回升到多少回热区（0.20–0.90）
#   mem.archive_days    多少天没碰就归档（30–400）
_FORGET_DEFAULTS = {
    "decay_rate": DECAY_RATE,
    "cold_line": COLD_THRESHOLD,
    "reactivate_line": REACTIVATE_THRESHOLD,
    "archive_days": ARCHIVE_DAYS,
}
_FORGET_BOUNDS = {
    "decay_rate": (0.80, 0.99),
    "cold_line": (0.10, 0.60),
    "reactivate_line": (0.20, 0.90),
    "archive_days": (30, 400),
}


def _forget_policy() -> dict:
    """读遗忘参数；脏值夹紧，读不到回默认。坏设置不该让维护跑歪。"""
    out = dict(_FORGET_DEFAULTS)
    try:
        from .. import settings_store as _st
        for k, (lo, hi) in _FORGET_BOUNDS.items():
            raw = _st.get(f"mem.{k}")
            if raw in (None, ""):
                continue
            try:
                v = float(raw)
            except (TypeError, ValueError):
                continue
            if k == "archive_days":
                out[k] = int(max(lo, min(hi, v)))
            else:
                out[k] = round(max(lo, min(hi, v)), 3)
    except Exception:  # noqa: BLE001 - 策略读不到就用默认
        pass
    # 回热线必须高于入冷线，否则一条事件会在两区之间来回跳
    if out["reactivate_line"] <= out["cold_line"]:
        out["reactivate_line"] = min(0.90, out["cold_line"] + 0.10)
    return out


def decay_and_archive(now_ts: int | None = None) -> dict:
    """按权重判档：hot → cold → frozen；回升的回 hot。"""
    conn = db.get_conn()
    now_ts = now_ts or int(time.time() * 1000)
    pol = _forget_policy()  # #29 四个旋钮
    try:
        from . import ladder
        prm = ladder.params()
    except Exception:
        ladder, prm = None, {"hot_line": pol["cold_line"], "hot_cap": 800, "cold_cap": 20000}
    with db._lock:
        # 1. 热区衰减（比例可调）
        conn.execute(
            "UPDATE episodes SET extraction_strength = extraction_strength * ? "
            "WHERE status='active' AND zone='hot'",
            (pol["decay_rate"],),
        )
        # 2. 跌破阈值 → 入冷区
        cur = conn.execute(
            "UPDATE episodes SET zone='cold' "
            "WHERE status='active' AND zone='hot' AND extraction_strength < ?",
            (pol["cold_line"],),
        )
        n_cold = cur.rowcount
        # 3. N 天未访问 → 入冷区
        cur = conn.execute(
            "UPDATE episodes SET zone='cold' "
            "WHERE status='active' AND zone='hot' AND last_accessed_at IS NOT NULL AND last_accessed_at < ?",
            (now_ts - pol["archive_days"] * 86400 * 1000,),
        )
        n_archive = cur.rowcount
        # 4. 冷区里强度回升 → 回热区
        cur = conn.execute(
            "UPDATE episodes SET zone='hot' "
            "WHERE status='active' AND zone='cold' AND extraction_strength >= ?",
            (pol["reactivate_line"],),
        )
        n_reactivate = cur.rowcount

        # 5. 权重视角：低于线且够老的，冷区 → frozen（只留索引行）
        n_frozen = 0
        if ladder is not None:
            rows = conn.execute(
                "SELECT id, who, what, tag, when_time, salience, zone, unfinished, "
                "last_accessed_at FROM episodes WHERE status='active' AND zone IN ('hot','cold')"
            ).fetchall()
            moved_hot = 0
            for row in rows:
                e = dict(row)
                w_ = ladder.weight(e, now_ts)
                if w_ < prm["hot_line"] and e["zone"] == "hot":
                    conn.execute("UPDATE episodes SET zone='cold' WHERE id=?", (e["id"],))
                    moved_hot += 1
                elif e["zone"] == "cold":
                    stale = (not e.get("last_accessed_at")) or e["last_accessed_at"] < now_ts - 365 * 86400_000
                    if stale and w_ < prm["hot_line"] * 0.5:
                        conn.execute("UPDATE episodes SET zone='frozen' WHERE id=?", (e["id"],))
                        n_frozen += 1
            n_cold += moved_hot

        # 6. 容量红线：超过就沉最冷的（hot → cold，cold → frozen）
        try:
            nh = conn.execute("SELECT COUNT(*) FROM episodes WHERE status='active' AND zone='hot'").fetchone()[0]
            if nh > prm["hot_cap"]:
                conn.execute(
                    "UPDATE episodes SET zone='cold' WHERE id IN ("
                    "  SELECT id FROM episodes WHERE status='active' AND zone='hot' "
                    "  ORDER BY salience ASC, when_time ASC LIMIT ?)",
                    (max(0, nh - prm["hot_cap"]),))
        except Exception as _exc:  # 留痕，不再静默
            _log_exc('maintenance.py.L87', _exc)

        conn.commit()

    # 6.5 合并重复 + 显著度打折（2026-11-22 接进来；每天最多一次，失败不算错）
    daily = {"merged": 0, "decayed": 0, "vacuumed": 0}
    try:
        from .. import settings_store as _st
        today = time.strftime("%Y-%m-%d")
        if _st.get("mem.maintenance_day") != today:
            daily["merged"] = merge_duplicates(now_ts).get("merged", 0)
            daily["decayed"] = decay_salience(now_ts).get("changed", 0)
            # #85 库里的空洞够多才整理；失败/不该整理都只留一句话，不拦夜间维护
            try:
                vac = vacuum_if_needed()
                daily["vacuumed"] = 1 if vac.get("vacuumed") else 0
                daily["vacuum_note"] = vac.get("reason", "")
            except Exception as _exc:
                _log_exc("maintenance.vacuum", _exc)
                daily["vacuumed"] = 0
            # 2.3.7（2026-12-07）：清掉没有任何消息引用的语音文件。
            # 删过的那条语音不该继续躺在 voices 目录里——那叫藏起来，不叫删掉。
            try:
                from . import deletion as _deletion
                sw = _deletion.sweep_orphan_voices()
                daily["voices_orphans"] = sw.get("orphans", 0)
                daily["voices_deleted"] = sw.get("deleted", 0)
                daily["voices_mb"] = sw.get("freed_mb", 0)
            except Exception as _exc:
                _log_exc("maintenance.voices", _exc)
            try:
                _st.set("mem.maintenance_day", today)
                # 让"夜里到底做了什么"能被看见：体检页/设置里读这一条就够，
                # 不用翻日志，也不用再猜"它是不是又静默什么都没干"。
                note = "%s 合并 %d 条 / 打折 %d 条" % (today, daily["merged"], daily["decayed"])
                if daily.get("vacuumed"):
                    note += " / 整理库 %s" % (daily.get("vacuum_note") or "")
                if daily.get("voices_deleted"):
                    note += " / 清语音 %d 个（%s MB）" % (daily["voices_deleted"], daily.get("voices_mb"))
                _st.set("mem.last_maintenance", note)
            except Exception:
                pass
    except Exception as _exc:
        _log_exc("maintenance.daily", _exc)

    # 6.8 旧经历留名淡忘（2026-12-04）：去过的地方/看过的剧，过窗口只留名字和根。
    # 放在每日维护里，不占聊天路径；失败只留痕，不影响别的维护。
    exp = {"compressed": 0, "activity_cleared": 0, "activity_pruned": 0}
    try:
        from . import experience as _experience
        exp = _experience.compress_old_experiences(now_ts)
    except Exception as _exc:  # 留痕，不再静默
        _log_exc("maintenance.experience", _exc)

    # 7. 夜里替它再想一想那些"还没想通"的（最多 3 条，失败不算错）
    pend = {"done": 0, "stuck": 0, "again": 0}
    try:
        from . import pending as _pending
        pend = _pending.retry(now_ts)
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('maintenance.py.L96', _exc)
    # 7.5 记忆 3.0 自维护：待确认候选超过 30 天自动过期（不删隔离区，只关等待室）
    exp_cand = {"expired": 0}
    try:
        from . import candidates as _cand_mod
        with db._lock:
            exp_cand = _cand_mod.expire_stale_candidates(conn, now_ts, days=30)
    except Exception as _exc:  # noqa: BLE001
        _log_exc("maintenance.candidates", _exc)
    return {"cold": n_cold, "pending": pend, "archive": n_archive, "reactivate": n_reactivate,
            "frozen": n_frozen, "daily": daily, "experience": exp, "expired_candidates": exp_cand.get("expired", 0)}


# ---------- 每日维护的第二段（2026-11-22 接进来的） ----------
# 这两件事以前只是 scripts/ 里的独立脚本，得人手跑；接进夜间维护后才会"自己发生"。

MERGE_WINDOW_DAYS = 30          # 只合并近 30 天内的重复
MERGE_SIM = 0.72                # 2-gram 包含度阈值（与 episode._similar 一致）
SALIENCE_FLOOR = 0.20


def vacuum_if_needed(min_mb: float = 20.0, free_ratio: float = 0.15,
                     dry_run: bool = False) -> dict:
    """库里的空洞太多就 VACUUM 一次（#85）。

    为什么不是"每天 vacuum"：VACUUM 要重写整个文件，库大时既慢又占一倍磁盘；
    大多数日子删掉的那点东西不值得。只在**页数里超过 15% 是空闲页**、且文件已经
    超过 20MB 时才动手。两个门槛都写在参数里，测试时可以调小。
    """
    import sqlite3

    from ..config import config as cfg

    out = {"vacuumed": False, "before_mb": 0.0, "after_mb": 0.0,
           "free_ratio": 0.0, "reason": ""}
    db_path = Path(cfg.db_path)
    try:
        if not db_path.exists():
            out["reason"] = "库还不存在"
            return out
        out["before_mb"] = round(db_path.stat().st_size / 1048576, 2)
        conn = sqlite3.connect(str(db_path), timeout=10)
        try:
            page_count = conn.execute("PRAGMA page_count").fetchone()[0] or 0
            freelist = conn.execute("PRAGMA freelist_count").fetchone()[0] or 0
            page_size = conn.execute("PRAGMA page_size").fetchone()[0] or 4096
            ratio = (freelist / page_count) if page_count else 0.0
            out["free_ratio"] = round(ratio, 3)
            if page_count == 0:
                out["reason"] = "空库"
                return out
            if ratio < free_ratio:
                out["reason"] = f"空洞只有 {ratio:.0%}，不值得重写"
                return out
            if out["before_mb"] < min_mb:
                out["reason"] = f"库只有 {out['before_mb']}MB，先不动"
                return out
            if dry_run:
                out["reason"] = f"该整理了（空洞 {ratio:.0%}），试跑没做"
                return out
            # VACUUM 不能在事务里：先 checkpoint 把 WAL 收进去，再整库重写
            try:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.DatabaseError:
                pass
            conn.execute("VACUUM")
            out["vacuumed"] = True
            out["pages_before"] = page_count
            out["page_size"] = page_size
            out["reason"] = f"空洞 {ratio:.0%} → 已整理"
        finally:
            conn.close()
        out["after_mb"] = round(db_path.stat().st_size / 1048576, 2)
    except Exception as exc:  # noqa: BLE001 - 整理失败不影响夜间维护
        out["reason"] = f"{type(exc).__name__}: {exc}"[:120]
    return out


def _grams(t: str) -> set:
    t = "".join(ch for ch in (t or "") if ch.isalnum())
    return {t[i:i + 2] for i in range(max(0, len(t) - 1))}


def _similar(a: str, b: str) -> float:
    ga, gb = _grams(a), _grams(b)
    if not ga or not gb:
        return 0.0
    return len(ga & gb) / min(len(ga), len(gb))


def merge_duplicates(now_ts: int | None = None, dry_run: bool = False) -> dict:
    """把近 30 天里说的是同一件事的两条事件并成一条：留证据多的，其余标 merged。"""
    conn = db.get_conn()
    now_ts = now_ts or int(time.time() * 1000)
    since = now_ts - MERGE_WINDOW_DAYS * 86400_000
    rows = conn.execute(
        "SELECT rowid AS _rid, id, what, salience, source_ids, zone, when_time FROM episodes "
        "WHERE status='active' AND when_time >= ? ORDER BY when_time ASC",
        (since,)).fetchall()
    merged, pairs = 0, []
    kept = []
    for r in rows:
        e = dict(r)
        hit = None
        for k in kept:
            if _similar(e.get("what") or "", k.get("what") or "") >= MERGE_SIM:
                hit = k
                break
        if hit is None:
            kept.append(e)
            continue
        merged += 1
        pairs.append({"drop": e["_rid"], "keep": hit["_rid"], "what": (e.get("what") or "")[:24]})
        if dry_run:
            continue
        # 证据合并到留下的那条上，再把这条标 merged（不物理删，便于回滚）
        try:
            if e.get("source_ids") and hit.get("source_ids") and e["source_ids"] not in hit["source_ids"]:
                conn.execute("UPDATE episodes SET source_ids = source_ids || ',' || ? WHERE rowid=?",
                             (e["source_ids"], hit["_rid"]))
            if (e.get("salience") or 0) > (hit.get("salience") or 0):
                conn.execute("UPDATE episodes SET salience=? WHERE rowid=?", (e["salience"], hit["_rid"]))
        except Exception as _exc:
            _log_exc("maintenance.merge_patch", _exc)
        # 2026-12-07（缺陷库 E10）：合并了必须记下"被谁并掉了"。
        # 原来只改 status='merged'，superseded_by 永远是空——事后想看这条并到哪去了，
        # 只能靠对比 what 全文猜。现在指回留下来的那条 id。
        # 注：reindex 造成的 superseded 不写这个字段是对的——那是整体重建，没有一对一替代者。
        conn.execute("UPDATE episodes SET status='merged', superseded_by=? WHERE rowid=?",
                     (hit.get("id") or "", e["_rid"]))
    if not dry_run:
        conn.commit()
    return {"merged": merged, "pairs": pairs[:8]}


def decay_salience(now_ts: int | None = None, dry_run: bool = False) -> dict:
    """按年龄给显著度打折：0–30 天不动 / 31–90 −0.02 / >90 −0.05 / 下限 0.20。

    跟 `decay_and_archive` 的 extraction_strength 衰减是两回事：那个决定"进不进冷区"，
    这个决定"它还值多少分"，两者分开调、互不牵连。
    """
    conn = db.get_conn()
    now_ts = now_ts or int(time.time() * 1000)
    rows = conn.execute(
        "SELECT rowid AS _rid, id, when_time, salience FROM episodes WHERE status='active' AND salience > ?",
        (SALIENCE_FLOOR,)).fetchall()
    changed = 0
    for r in rows:
        age_days = (now_ts - (r["when_time"] or now_ts)) / 86400_000
        step = 0.0 if age_days <= 30 else (0.02 if age_days <= 90 else 0.05)
        if step <= 0:
            continue
        new = max(SALIENCE_FLOOR, round((r["salience"] or 0) - step, 3))
        if new == r["salience"]:
            continue
        changed += 1
        if not dry_run:
            conn.execute("UPDATE episodes SET salience=? WHERE rowid=?", (new, r["_rid"]))
    if not dry_run:
        conn.commit()
    return {"changed": changed}
