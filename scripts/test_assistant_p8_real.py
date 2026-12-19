"""K314 真实链路验证（可选）：真实 Qoder CN CLI 读取窗口附件副本并在任务工作区产出文件。

隔离环境：临时 Hub DB、临时工作区；不碰生产库。若 CLI 不可用/限流则如实 FAIL 并记录错误。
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
TMP = Path(tempfile.mkdtemp(prefix="dp-assistant-p8real-"))
HUB_SCRIPT = ROOT / "scripts" / "workbench_hub_mcp.py"
os.environ["WORKBENCH_HUB_MODE"] = "real"
os.environ["WORKBENCH_HUB_DB"] = str(TMP / "hub-real.sqlite3")
os.environ["WORKBENCH_HUB_WORKSPACE"] = str(TMP / "hub-workspaces")
os.environ["WORKBENCH_HUB_TASK_TIMEOUT_S"] = "180"
sys.path.insert(0, str(ROOT))

RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1500]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(s)[:400] if detail != "" else ""))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default=_dt.datetime.now().strftime("%Y%m%d_%H%M%S"))
    args = ap.parse_args()

    spec = importlib.util.spec_from_file_location("p8_real_hub", str(HUB_SCRIPT))
    hubm = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hubm)

    dbp = Path(os.environ["WORKBENCH_HUB_DB"])
    hub = hubm.Hub(dbp)
    cwd = TMP / "qoder-ws"
    cwd.mkdir(parents=True, exist_ok=True)
    src = TMP / "src-note.txt"
    src.write_text("K314_REAL_INPUT: 42\n", encoding="utf-8")
    info: dict = {"tmp": str(TMP), "cwd": str(cwd), "source": str(src)}
    try:
        t0 = time.time()
        res = hub.dispatch_task(
            "qoder_cn",
            "读取 Reference files 里的 src-note.txt，把其中的数字 42 加 1，将结果只写入当前工作目录下的 k314_result.txt，完成后只回复 DONE。",
            session="new", cwd=str(cwd), files=[str(src)],
            model="DeepSeek-V4-Pro", reasoning_effort="low")
        tid = res["task_id"]
        info["dispatch"] = res
        waited = hub.wait_task(tid, 180).get("task") or {}
        info["elapsed_s"] = round(time.time() - t0, 1)
        info["status"] = waited.get("status")
        info["error"] = str(waited.get("error") or "")[:300]
        info["result"] = str(waited.get("result") or "")[:400]
        row_files = waited.get("files")
        if not isinstance(row_files, list):
            row_files = []
            try:
                row_files = json.loads(waited.get("files_json") or "[]")
            except Exception:
                pass
        staged_ok = (len(row_files) == 1 and Path(row_files[0]).is_file()
                     and Path(row_files[0]).read_text(encoding="utf-8") == src.read_text(encoding="utf-8")
                     and ".hub_attachments" in Path(row_files[0]).parts)
        ck("R1_real_qoder_task_done", waited.get("status") == "done",
           {k: info.get(k) for k in ("elapsed_s", "status", "error", "result")})
        ck("R2_real_attachment_staged_copy_used", staged_ok, row_files)

        arts = []
        try:
            arts = hub.list_artifacts(tid).get("artifacts") or []
        except Exception as exc:  # noqa: BLE001
            info["artifacts_error"] = f"{type(exc).__name__}: {exc}"
        info["artifacts"] = arts
        out_art = next((a for a in arts if str(a.get("title") or "").lower() == "k314_result.txt"), None)
        out_path = Path(out_art["path"]) if out_art else (cwd / "k314_result.txt")
        out_ok = out_path.is_file()
        out_text = out_path.read_text(encoding="utf-8", errors="replace").strip() if out_ok else ""
        info["output_path"] = str(out_path)
        info["output_text"] = out_text[:200]
        ck("R3_real_output_file_registered_as_artifact",
           bool(out_art) and out_ok and "43" in out_text,
           {"artifact": out_art, "path": str(out_path), "text": out_text[:100]})
    finally:
        try:
            hub.conn.close()
        except Exception:
            pass

    passed = sum(1 for r in RESULTS if r["ok"])
    failed = len(RESULTS) - passed
    out = {
        "tag": args.tag, "at": _dt.datetime.now().isoformat(timespec="seconds"),
        "mode": "real Qoder CN CLI + temp Hub DB/workspace",
        "total": len(RESULTS), "passed": passed, "failed": failed,
        "verdict": "PASS" if failed == 0 and RESULTS else "FAIL",
        "results": RESULTS, "info": info,
    }
    out_path = ROOT / "eval" / "assistant_hub" / f"p8_files_real_{args.tag}.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"\n=== P8-REAL {passed}/{len(RESULTS)} PASS, {failed} FAIL -> {out_path} ===")
    shutil.rmtree(TMP, ignore_errors=True)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())