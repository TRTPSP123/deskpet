"""K315 P9 真实链路验证（可选）：真实 Qoder CN CLI + 任务卡 + 跨天归档 + 新会话续写。

隔离环境：临时 Hub DB、临时工作区、临时 boards；不碰生产库/开发库。
若 CLI 不可用/限流则如实 FAIL 并记录错误。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import importlib.util
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-assistant-p9real-"))
HUB_SCRIPT = ROOT / "scripts" / "workbench_hub_mcp.py"
DAY1 = _dt.date.today().isoformat()
DAY2 = (_dt.date.today() + _dt.timedelta(days=1)).isoformat()
os.environ["WORKBENCH_HUB_MODE"] = "real"
os.environ["WORKBENCH_HUB_DB"] = str(TMP / "hub-real.sqlite3")
os.environ["WORKBENCH_HUB_WORKSPACE"] = str(TMP / "hub-workspaces")
os.environ["WORKBENCH_HUB_BOARD_DIR"] = str(TMP / "boards")
os.environ["WORKBENCH_HUB_TASK_TIMEOUT_S"] = "180"
os.environ["WORKBENCH_HUB_TODAY"] = DAY1
sys.path.insert(0, str(ROOT))

RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1500]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(s)[:400] if detail != "" else ""))


def _row(db: Path, sql: str, args=()):
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(sql, args).fetchall()]
    finally:
        conn.close()


def _load_hub_module(name: str):
    spec = importlib.util.spec_from_file_location(name, str(HUB_SCRIPT))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default=_dt.datetime.now().strftime("%Y%m%d_%H%M%S"))
    args = ap.parse_args()

    hubm = _load_hub_module("p9_real_hub_day1")
    dbp = Path(os.environ["WORKBENCH_HUB_DB"])
    cwd = TMP / "qoder-ws"
    cwd.mkdir(parents=True, exist_ok=True)
    info: dict = {"tmp": str(TMP), "cwd": str(cwd), "day1": DAY1, "day2": DAY2}
    hub1 = hubm.Hub(dbp)
    try:
        t0 = time.time()
        res1 = hub1.dispatch_task(
            "qoder_cn",
            "请在当前工作目录新建 k315_real_day1.txt，内容只写 DAY1_OK，完成后只回复 DAY1_DONE。",
            session="new", cwd=str(cwd), model="DeepSeek-V4-Pro", reasoning_effort="low")
        tid1 = res1["task_id"]
        info["dispatch1"] = res1
        waited1 = hub1.wait_task(tid1, 180).get("task") or {}
        info["elapsed_day1_s"] = round(time.time() - t0, 1)
        reply1 = str(waited1.get("result") or "")
        info["reply1"] = reply1[:400]
        info["status1"] = waited1.get("status")
        ck("R1_real_qoder_day1_done", waited1.get("status") == "done" and "DAY1_DONE" in reply1,
           {k: info.get(k) for k in ("elapsed_day1_s", "status1", "reply1")})

        card1 = hub1.get_task_card(task_id=tid1)
        card1_obj = card1.get("card") or {}
        turns1 = _row(dbp, "SELECT role,content,day_key FROM task_turns WHERE thread_id=? ORDER BY id", (tid1,))
        info["thread_id"] = card1_obj.get("thread_id")
        info["card1_keys"] = sorted(card1.keys())
        info["turns1"] = turns1
        ck("R2_day1_card_and_turns",
           card1_obj.get("thread_id") == tid1 and len(turns1) >= 2
           and any(t["role"] == "instruction" for t in turns1)
           and any(t["role"] == "reply" and "DAY1_DONE" in (t["content"] or "") for t in turns1),
           {"thread_id": card1_obj.get("thread_id"), "turns": turns1})

        arts1 = hub1.list_artifacts(tid1).get("artifacts") or []
        info["artifacts1"] = arts1
        day1_file = cwd / "k315_real_day1.txt"
        art1 = next((a for a in arts1 if str(a.get("title") or "").lower() == "k315_real_day1.txt"), None)
        txt1 = day1_file.read_text(encoding="utf-8", errors="replace").strip() if day1_file.is_file() else ""
        ck("R3_day1_artifact_registered",
           bool(art1) and day1_file.is_file() and "DAY1_OK" in txt1,
           {"artifact": art1, "file": str(day1_file), "text": txt1[:120]})

        bdir = Path(os.environ["WORKBENCH_HUB_BOARD_DIR"])
        board_files_ok = all((bdir / p).is_file() for p in ("index.md", "qoder_cn.md", f"tasks/{tid1}.md"))
        doc1 = (bdir / "tasks" / f"{tid1}.md").read_text(encoding="utf-8") if (bdir / "tasks" / f"{tid1}.md").is_file() else ""
        ck("R4_board_files_rendered_day1", board_files_ok and "DAY1_DONE" in doc1,
           {"files": [p for p in ("index.md", "qoder_cn.md", f"tasks/{tid1}.md") if (bdir / p).is_file()]})
    finally:
        try:
            hub1.conn.close()
        except Exception:
            pass

    # 切到第二天：新 Hub 实例启动触发跨天归档；resume_task 应开新 session 并带任务卡摘要/产物路径
    os.environ["WORKBENCH_HUB_TODAY"] = DAY2
    hubm2 = _load_hub_module("p9_real_hub_day2")
    hub2 = hubm2.Hub(dbp)
    try:
        t1 = time.time()
        res2 = hub2.resume_task(tid1, "请接着上一天的任务，在当前工作目录新建 k315_real_day2.txt，内容只写 DAY2_OK，完成后只回复 DAY2_DONE。")
        tid2 = res2["task_id"]
        info["resume"] = res2
        waited2 = hub2.wait_task(tid2, 180).get("task") or {}
        info["elapsed_day2_s"] = round(time.time() - t1, 1)
        reply2 = str(waited2.get("result") or "")
        info["reply2"] = reply2[:400]
        info["status2"] = waited2.get("status")
        rotated = bool(res2.get("session_rotated"))
        new_session = waited2.get("session_id") or res2.get("session_id")
        old_session = waited1.get("session_id") or res1.get("session_id")
        info["session_old"] = old_session
        info["session_new"] = new_session
        ck("R5_cross_day_resume_rotates_session",
           rotated and res2.get("handoff_from_day") == DAY1 and tid2 != tid1
           and res2.get("thread_id") == tid1 and new_session and new_session != old_session
           and waited2.get("status") == "done" and "DAY2_DONE" in reply2,
           {k: info.get(k) for k in ("elapsed_day2_s", "status2", "reply2", "session_old", "session_new")})

        sums = _row(dbp, "SELECT day_key,summary,status FROM task_day_summaries WHERE thread_id=? ORDER BY day_key", (tid1,))
        old_turns = _row(dbp, "SELECT COUNT(*) n FROM task_turns WHERE thread_id=? AND day_key=?", (tid1, DAY1))
        info["summaries"] = sums
        info["old_turns_count"] = old_turns[0]["n"] if old_turns else -1
        s1 = next((s for s in sums if s["day_key"] == DAY1), None)
        ck("R6_compaction_summary_and_raw_pruned",
           old_turns[0]["n"] == 0 and bool(s1)
           and "工作台反馈" in (s1.get("summary") or "")
           and "DAY1_DONE" in (s1.get("summary") or "")
           and "k315_real_day1.txt" in (s1.get("summary") or "")
           and s1.get("status") == "done",
           {"summary": s1, "old_turns_count": info["old_turns_count"]})

        task2_rows = _row(dbp, "SELECT id,thread_id,session_id,parent_task_id,prompt FROM tasks WHERE id=?", (tid2,))
        prompt2 = task2_rows[0]["prompt"] if task2_rows else ""
        info["handoff_prompt_head"] = prompt2[:500]
        tail2 = prompt2.split("【本轮用户新指令】", 1)[1] if "【本轮用户新指令】" in prompt2 else ""
        ck("R7_handoff_prompt_contains_summary_and_artifact_path",
           "【跨天任务卡接续】" in prompt2 and "k315_real_day1.txt" in prompt2
           and "【本轮用户新指令】" in prompt2 and "k315_real_day2.txt" in tail2,
           {"prompt_head": prompt2[:400], "new_instruction_tail": tail2[:200]})

        arts2 = hub2.list_artifacts(tid2).get("artifacts") or []
        info["artifacts2"] = arts2
        day2_file = cwd / "k315_real_day2.txt"
        art2 = next((a for a in arts2 if str(a.get("title") or "").lower() == "k315_real_day2.txt"), None)
        txt2 = day2_file.read_text(encoding="utf-8", errors="replace").strip() if day2_file.is_file() else ""
        doc_path = bdir / "tasks" / f"{tid1}.md"
        doc_after = doc_path.read_text(encoding="utf-8") if doc_path.is_file() else ""
        ck("R8_day2_artifact_and_board_archive",
           bool(art2) and day2_file.is_file() and "DAY2_OK" in txt2
           and "日终总结归档" in doc_after and "DAY1_DONE" in doc_after and "DAY2_DONE" in doc_after,
           {"artifact": art2, "file": str(day2_file), "text": txt2[:120]})
    finally:
        try:
            hub2.conn.close()
        except Exception:
            pass

    passed = sum(1 for r in RESULTS if r["ok"])
    failed = len(RESULTS) - passed
    out = {
        "tag": args.tag, "at": _dt.datetime.now().isoformat(timespec="seconds"),
        "mode": "real Qoder CN CLI + temp Hub DB/workspace/boards + frozen day rollover",
        "total": len(RESULTS), "passed": passed, "failed": failed,
        "verdict": "PASS" if failed == 0 and RESULTS else "FAIL",
        "results": RESULTS, "info": info,
    }
    out_path = ROOT / "eval" / "assistant_hub" / f"p9_tasks_real_{args.tag}.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"\n=== P9-REAL {passed}/{len(RESULTS)} PASS, {failed} FAIL -> {out_path} ===")
    shutil.rmtree(TMP, ignore_errors=True)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())