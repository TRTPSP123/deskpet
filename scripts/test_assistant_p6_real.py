"""P6 真实端到端：真实豆包 ACP 总管 → Hub MCP（临时库/临时工作区）→ 小浣熊 Web 桥接附件上传。

验证用户真实链路：对桌宠说一句话 + 一个附件路径，总管按提示词把路径放进 dispatch_task(files=[...])，
小浣熊真实网页收到附件并回复文件内口令。
真实测试只用临时 Hub DB/工作区与桌宠临时 DB；不覆盖 APPDATA（豆包 CLI 读取当前用户登录态）；
小浣熊使用专用 profile（F:\\AITools\\playwright-profiles\\xiaohuanxiong），不触碰生产 hub.sqlite3。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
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
TMP = Path(tempfile.mkdtemp(prefix="dp-assistant-p6-real-"))
HUB_DB = TMP / "hub.sqlite3"
HUB_WS = TMP / "hub-workspaces"
LEAD_WS = TMP / "lead-workspace"
MCP_CFG = TMP / "workbench-hub.mcp.json"
PY = sys.executable
DOUBAO = r"C:\Users\Zz\AppData\Local\doubao_cli\app\current\doubao.exe"
PROD_HUB_DB = Path(r"F:\AITools\hub-data\hub.sqlite3")
TOKEN = "P6_DOUBAO_UPLOAD_OK_20261219"

for _k, _v in {
    "WORKBENCH_HUB_DB": str(HUB_DB),
    "WORKBENCH_HUB_WORKSPACE": str(HUB_WS),
    "WORKBENCH_HUB_TASK_TIMEOUT_S": "150",
    "WORKBENCH_HUB_MODE": "real",
    "DESKPET_ASSISTANT_HUB_DB": str(HUB_DB),
    "DESKPET_ASSISTANT_HUB_SCRIPT": str(ROOT / "scripts" / "workbench_hub_mcp.py"),
    "DESKPET_ASSISTANT_HUB_CONFIG": str(MCP_CFG),
    "DESKPET_ASSISTANT_WORKSPACE": str(LEAD_WS),
    "DESKPET_ASSISTANT_DOUBAO_EXE": DOUBAO,
    "PYTHONUTF8": "1",
}.items():
    os.environ[_k] = _v
sys.path.insert(0, str(ROOT))

RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    RESULTS.append({"name": name, "ok": bool(cond), "detail": detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)[:1500]})
    print(("PASS " if cond else "FAIL ") + name + " | " + (detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str))[:500], flush=True)


def _write_cfg() -> None:
    MCP_CFG.write_text(json.dumps({
        "mcpServers": {
            "workbench_hub": {
                "command": PY,
                "args": [str(ROOT / "scripts" / "workbench_hub_mcp.py")],
                "env": {"WORKBENCH_HUB_DB": str(HUB_DB), "WORKBENCH_HUB_WORKSPACE": str(HUB_WS),
                        "WORKBENCH_HUB_TASK_TIMEOUT_S": "150",
                        "WORKBENCH_HUB_MODE": "real", "PYTHONUTF8": "1"},
            }
        }
    }, ensure_ascii=False, indent=2), encoding="utf-8")


def _rows(db_path: Path, sql: str, params=()) -> list[dict]:
    conn = sqlite3.connect(str(db_path), timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default="20261219")
    args = ap.parse_args()
    prod_stat_before = None
    try:
        if PROD_HUB_DB.exists():
            st = PROD_HUB_DB.stat()
            prod_stat_before = {"size": st.st_size, "mtime_ns": st.st_mtime_ns}
    except Exception:
        pass
    real_info: dict = {}
    try:
        from app.config import config as _cfg
        _cfg.data_dir = TMP / "deskpet-data"
        _cfg.db_path = _cfg.data_dir / "deskpet.db"
        from app import settings_store, db as _db
        from app.assistant import lead

        _write_cfg()
        settings_store.set("assistant.enabled", "1")
        settings_store.set("assistant.lead", "doubao")
        settings_store.set("assistant.timeout_s", "150")

        att = TMP / "p6_attachment.txt"
        att.write_text(TOKEN + "\n", encoding="utf-8")
        prompt = (
            f"请调用 workbench_hub 派一个低风险任务给小浣熊（platform=xiaohuanxiong）："
            f"让它读取附件文件 {att} 里的内容，并只回复文件里的那一行口令，不要解释。"
            f"附件路径要按规则放进 dispatch_task 的 files 参数（不要只写在 prompt 里）。"
            f"完成后把任务状态和小浣熊的回复告诉我。"
        )
        t0 = time.time()
        res = lead.generate_reply("p6-real-xhx-upload", prompt)
        elapsed = round(time.time() - t0, 1)
        reply = (res or {}).get("reply", "")
        real_info["elapsed_s"] = elapsed
        real_info["lead_reply"] = reply[:1500]
        ck("P6R1_doubao_lead_reply_nonempty", bool(reply.strip()), f"elapsed={elapsed}s reply={reply[:300]}")

        tasks = []
        try:
            if HUB_DB.exists():
                tasks = _rows(HUB_DB, "SELECT id,platform,status,prompt,cwd,result,error,exit_code,remote_session_id FROM tasks ORDER BY created_at")
        except Exception:
            tasks = []
        x_tasks = [t for t in tasks if t["platform"] == "xiaohuanxiong"]
        real_info["tasks"] = [{k: t[k] for k in ("id", "platform", "status", "cwd", "exit_code", "remote_session_id", "error")} for t in tasks]
        real_info["x_tasks_count"] = len(x_tasks)
        ok_task = None
        res_obj = {}
        for t in x_tasks:
            try:
                ro = json.loads(t.get("result") or "{}")
            except Exception:
                ro = {}
            if t["status"] == "done" and ro.get("ok") is True:
                ok_task, res_obj = t, ro
                break
        ck("P6R2_hub_xhx_task_done", ok_task is not None,
           {"x_tasks": [(t["id"], t["status"], (t["error"] or "")[:120]) for t in x_tasks]})
        if ok_task:
            real_info["result"] = {k: res_obj.get(k) for k in ("ok", "bridge", "reply", "attached_files", "remote_session_id", "chat_url", "login_required", "resumed_remote_session")}
            real_info["task_cwd"] = ok_task.get("cwd", "")
            real_info["task_prompt"] = (ok_task.get("prompt") or "")[:800]
            real_info["full_result"] = res_obj
        elif x_tasks:
            real_info["failed_tasks"] = [{"id": t.get("id"), "status": t.get("status"), "error": t.get("error"),
                                          "result": (t.get("result") or "")[:2000], "prompt": (t.get("prompt") or "")[:800]} for t in x_tasks]
        if ok_task:
            ck("P6R3_real_file_uploaded_and_reply_token",
               res_obj.get("bridge") == "web" and int(res_obj.get("attached_files") or 0) == 1
               and TOKEN in (res_obj.get("reply") or "") and res_obj.get("login_required") is False,
               {k: res_obj.get(k) for k in ("ok", "bridge", "attached_files", "reply", "login_required", "remote_session_id")})
            cwd_norm = str(ok_task.get("cwd") or "").replace("\\", "/").lower()
            tmp_norm = str(HUB_WS).replace("\\", "/").lower()
            ck("P6R4_task_workspace_isolated_in_temp", cwd_norm.startswith(tmp_norm), {"cwd": ok_task.get("cwd"), "expected_prefix": str(HUB_WS)})
            ck("P6R5_lead_reply_mentions_result", (TOKEN in reply) or ("完成" in reply) or ("done" in reply.lower()), reply[:300])
        # 生产 Hub 库未被本测试写入
        prod_stat_after = None
        try:
            if PROD_HUB_DB.exists():
                st = PROD_HUB_DB.stat()
                prod_stat_after = {"size": st.st_size, "mtime_ns": st.st_mtime_ns}
        except Exception:
            pass
        ck("P6R6_prod_hub_db_untouched", prod_stat_before == prod_stat_after,
           {"before": prod_stat_before, "after": prod_stat_after})
        try:
            _db.close_conn()
        except Exception:
            pass
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        ck("P6R_RUN", False, f"{type(exc).__name__}: {exc}")

    passed = sum(1 for r in RESULTS if r["ok"])
    failed = [r for r in RESULTS if not r["ok"]]
    out_path = ROOT / "eval" / "assistant_hub" / f"p6_real_doubao_e2e_{args.tag}.json"
    payload = {
        "tag": args.tag, "at": _dt.datetime.now().isoformat(timespec="seconds"),
        "mode": "real Doubao ACP lead + temp Hub DB/workspace + real xhx web bridge with file upload",
        "token": TOKEN, "total": len(RESULTS), "passed": passed, "failed": len(failed),
        "verdict": "PASS" if not failed and RESULTS else "FAIL",
        "results": RESULTS, "real": real_info,
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    sha = hashlib.sha256(out_path.read_bytes()).hexdigest().upper()
    print(f"\nSUMMARY total={len(RESULTS)} passed={passed} failed={len(failed)} verdict={'PASS' if not failed and RESULTS else 'FAIL'}")
    print(f"EVIDENCE {out_path} size={out_path.stat().st_size} sha256={sha}")
    for r in failed:
        print("FAILED:", r["name"], "|", r["detail"][:500])
    if not failed and RESULTS:
        shutil.rmtree(TMP, ignore_errors=True)
    else:
        print(f"TMP_PRESERVED {TMP}")
    return 0 if (not failed and RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())