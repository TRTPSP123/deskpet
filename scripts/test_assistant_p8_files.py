"""K314 自动化验证：桌宠窗口附件上传 → 总管 → Hub → CLI 任务工作区 → 产物回传卡片。

隔离环境（临时 APPDATA / DB / Hub / 上传目录，绝不碰生产库与真实工作区）。
覆盖：
A. Hub CLI 附件暂存（复制到 .hub_attachments/<task_id>、不登记为产物、重名去重、缺文件失败不入库、小浣熊保持原路径）
B. hub_bridge 只读产物查询（按任务/最近/按 id）
C. 桌宠 API：上传/空文件/超限/清污、产物列表/下载/打开位置/404
D. 消息附件：总管关闭拒绝、校验规则、落库与历史读取、纯附件消息、透传给 reply
E. 总管提示词：附件清单块、纯附件提示、list_artifacts 规则、旧关键串未破坏
F. 前端静态检查与 JS 语法检查
"""
from __future__ import annotations

import argparse
import datetime as _dt
import importlib.util
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable
TMP = Path(tempfile.mkdtemp(prefix="dp-assistant-p8-"))
os.environ["APPDATA"] = str(TMP / "appdata")
HUB_DB = TMP / "hub.sqlite3"
HUB_CFG = TMP / "hub.mcp.json"
HUB_SCRIPT = ROOT / "scripts" / "workbench_hub_mcp.py"
UPLOADS = TMP / "uploads"

for _k, _v in {
    "WORKBENCH_HUB_MODE": "mock",
    "WORKBENCH_HUB_DB": str(HUB_DB),
    "WORKBENCH_HUB_WORKSPACE": str(TMP / "hub-workspaces"),
    "WORKBENCH_HUB_TASK_TIMEOUT_S": "30",
    "DESKPET_ASSISTANT_HUB_DB": str(HUB_DB),
    "DESKPET_ASSISTANT_HUB_SCRIPT": str(HUB_SCRIPT),
    "DESKPET_ASSISTANT_HUB_CONFIG": str(HUB_CFG),
    "DESKPET_ASSISTANT_WORKSPACE": str(TMP / "lead-workspace"),
    "DESKPET_ASSISTANT_UPLOAD_DIR": str(UPLOADS),
}.items():
    os.environ[_k] = _v
HUB_CFG.write_text(json.dumps({
    "mcpServers": {
        "workbench_hub": {
            "command": sys.executable,
            "args": [str(HUB_SCRIPT)],
            "env": {"WORKBENCH_HUB_MODE": "mock"},
        }
    }
}), encoding="utf-8")
sys.path.insert(0, str(ROOT))

RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1000]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(s)[:260] if detail != "" else ""))


def _load_hub():
    spec = importlib.util.spec_from_file_location("test_p8_hub", str(HUB_SCRIPT))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _row(db_path: Path, tid: str) -> dict:
    conn = sqlite3.connect(str(db_path), timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        r = conn.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
        return dict(r) if r else {}
    finally:
        conn.close()


def _task_count(db_path: Path) -> int:
    conn = sqlite3.connect(str(db_path), timeout=15)
    try:
        return int(conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0])
    finally:
        conn.close()


def _raises(fn, needle: str = "") -> tuple[bool, str]:
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        msg = str(exc)
        return (needle in msg if needle else True), msg
    return False, ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default=_dt.datetime.now().strftime("%Y%m%d_%H%M%S"))
    args = ap.parse_args()

    from app.config import config as _cfg
    _cfg.data_dir = TMP / "appdata" / "data"
    _cfg.db_path = _cfg.data_dir / "deskpet.db"

    from app import db, settings_store
    from app.assistant import hub_bridge, lead
    from app.llm import reply as reply_mod
    from app.memory import store
    from fastapi.testclient import TestClient
    from app.main import app as fastapi_app
    from app.api import assistant as assistant_api
    from app.api import message as message_api
    from app.tasks import queue as task_queue

    hubm = _load_hub()
    hub = hubm.Hub(HUB_DB)
    src_dir = TMP / "src"
    src_dir.mkdir(parents=True, exist_ok=True)
    src1 = src_dir / "note.txt"
    src1.write_text("K314 附件正文 A\n", encoding="utf-8")

    # ---------- A. Hub CLI 附件暂存 ----------
    ws_wb = TMP / "ws-wb"
    t1 = hubm.call_tool(hub, "dispatch_task", {
        "platform": "workbuddy", "prompt": "读取附件并总结", "session": "new",
        "cwd": str(ws_wb), "files": [str(src1)]})
    row1 = _row(HUB_DB, t1["task_id"])
    staged_list = json.loads(row1.get("files_json") or "[]")
    staged_ok = (len(staged_list) == 1 and Path(staged_list[0]).is_file()
                 and Path(staged_list[0]).read_text(encoding="utf-8") == src1.read_text(encoding="utf-8")
                 and ".hub_attachments" in Path(staged_list[0]).parts
                 and Path(staged_list[0]).parent.name == t1["task_id"])
    ck("A1_cli_file_staged_and_prompt_uses_copy",
       staged_ok and t1.get("files") == 1 and row1.get("status") == "done"
       and str(src1) not in (row1.get("prompt") or "") and staged_list[0] in (row1.get("prompt") or "")
       and "Reference files:" in (row1.get("prompt") or ""),
       {"res": t1, "files": staged_list, "status": row1.get("status")})

    scan = hubm.scan_files(str(ws_wb))
    ck("A2_staged_hidden_dir_not_scanned_as_artifacts",
       ".hub_attachments" not in json.dumps(scan, ensure_ascii=False),
       scan)

    d_a = TMP / "dupA"; d_b = TMP / "dupB"
    d_a.mkdir(); d_b.mkdir()
    same_a = d_a / "same.txt"; same_a.write_text("AAAA", encoding="utf-8")
    same_b = d_b / "same.txt"; same_b.write_text("BBBB", encoding="utf-8")
    ws_dup = TMP / "ws-dup"
    t_dup = hubm.call_tool(hub, "dispatch_task", {
        "platform": "qoder_cn", "prompt": "对比两个附件", "session": "new",
        "cwd": str(ws_dup), "files": [str(same_a), str(same_b)]})
    dup_files = json.loads(_row(HUB_DB, t_dup["task_id"]).get("files_json") or "[]")
    dup_names = sorted(Path(p).name for p in dup_files)
    dup_contents = sorted(Path(p).read_text(encoding="utf-8") for p in dup_files if Path(p).is_file())
    ck("A3_duplicate_names_deduped_and_contents_kept",
       t_dup.get("files") == 2 and len(dup_files) == 2 and len(set(dup_files)) == 2
       and dup_names == ["same.txt", "same_1.txt"] and dup_contents == ["AAAA", "BBBB"],
       {"names": dup_names, "files": dup_files})

    before_n = _task_count(HUB_DB)
    ok_missing, msg_missing = _raises(lambda: hubm.call_tool(hub, "dispatch_task", {
        "platform": "workbuddy", "prompt": "缺文件", "session": "new",
        "cwd": str(TMP / "ws-missing"), "files": [str(TMP / "no_such_file.txt")]}), "FILE_NOT_FOUND")
    ck("A4_missing_file_fails_and_no_task_inserted",
       ok_missing and _task_count(HUB_DB) == before_n, {"msg": msg_missing, "count": _task_count(HUB_DB)})

    ws_xhx = TMP / "ws-xhx"
    t_xhx = hubm.call_tool(hub, "dispatch_task", {
        "platform": "xiaohuanxiong", "prompt": "上传给网页工作台", "session": "new",
        "cwd": str(ws_xhx), "files": [str(src1)]})
    xhx_files = json.loads(_row(HUB_DB, t_xhx["task_id"]).get("files_json") or "[]")
    ck("A5_xhx_keeps_original_path_no_staging",
       t_xhx.get("files") == 1 and xhx_files == [str(src1)]
       and not (ws_xhx / ".hub_attachments").exists(), {"files": xhx_files, "res": t_xhx})

    # ---------- B. hub_bridge 产物查询 ----------
    art_dir = TMP / "artifacts"; art_dir.mkdir(parents=True, exist_ok=True)
    art_file = art_dir / "report.md"; art_file.write_text("# K314 产物\n", encoding="utf-8")
    missing_art = art_dir / "gone.txt"
    conn = sqlite3.connect(str(HUB_DB), timeout=15)
    conn.execute("INSERT INTO artifacts(id, task_id, path, kind, title, created_at) VALUES(?,?,?,?,?,?)",
                 ("art_k314_1", t1["task_id"], str(art_file), "file", "report.md", 1000))
    conn.execute("INSERT INTO artifacts(id, task_id, path, kind, title, created_at) VALUES(?,?,?,?,?,?)",
                 ("art_k314_missing", t1["task_id"], str(missing_art), "file", "gone.txt", 2000))
    conn.commit()
    conn.close()

    task_arts = hub_bridge.list_task_artifacts(t1["task_id"])
    recent_arts = hub_bridge.recent_artifacts(10)
    got_art = hub_bridge.get_artifact("art_k314_1")
    ck("B1_list_task_artifacts_join_platform_status",
       [a["id"] for a in task_arts] == ["art_k314_1", "art_k314_missing"]
       and all(a["platform"] == "workbuddy" and a["task_status"] == "done" for a in task_arts),
       task_arts)
    ck("B2_recent_artifacts_desc_and_get_by_id",
       recent_arts and recent_arts[0]["id"] == "art_k314_missing"
       and got_art and got_art["path"] == str(art_file) and got_art["title"] == "report.md",
       {"recent0": recent_arts[0] if recent_arts else None, "got": got_art})
    old_db = os.environ.get("DESKPET_ASSISTANT_HUB_DB")
    os.environ["DESKPET_ASSISTANT_HUB_DB"] = str(TMP / "nope.sqlite3")
    try:
        ck("B3_missing_db_returns_empty", hub_bridge.recent_artifacts(5) == [] and hub_bridge.get_artifact("x") is None)
    finally:
        os.environ["DESKPET_ASSISTANT_HUB_DB"] = old_db or str(HUB_DB)

    # ---------- C. 桌宠 API：上传 / 产物 ----------
    client = TestClient(fastapi_app, client=("127.0.0.1", 45001))

    up = client.post("/api/assistant/upload", files={"file": ("周报 2026?.txt", b"K314 upload content", "text/plain")})
    up_body = up.json() if up.headers.get("content-type", "").startswith("application/json") else {}
    up_file = up_body.get("file") or {}
    up_path = Path(up_file.get("path") or "")
    ck("C1_upload_success_into_managed_dir_with_safe_name",
       up.status_code == 200 and up_body.get("ok") is True and up_path.is_file()
       and up_path.read_text(encoding="utf-8") == "K314 upload content"
       and up_file.get("size") == len(b"K314 upload content")
       and "?" not in up_file.get("name", "")
       and str(up_path.resolve()).startswith(str(UPLOADS.resolve())),
       {"status": up.status_code, "body": up_body})

    empty = client.post("/api/assistant/upload", files={"file": ("empty.txt", b"", "text/plain")})
    ck("C2_upload_empty_rejected_400", empty.status_code == 400 and "空文件" in empty.text, empty.text[:200])

    day_dir = UPLOADS / _dt.datetime.now().strftime("%Y%m%d")
    n_before = len(list(day_dir.glob("*"))) if day_dir.exists() else 0
    orig_max = assistant_api.UPLOAD_MAX_BYTES
    assistant_api.UPLOAD_MAX_BYTES = 5
    try:
        big = client.post("/api/assistant/upload", files={"file": ("big.bin", b"1234567890", "application/octet-stream")})
    finally:
        assistant_api.UPLOAD_MAX_BYTES = orig_max
    n_after = len(list(day_dir.glob("*"))) if day_dir.exists() else 0
    ck("C3_upload_over_limit_413_and_cleaned",
       big.status_code == 413 and "100MB" in big.text and n_after == n_before,
       {"status": big.status_code, "body": big.text[:160], "n": [n_before, n_after]})

    ck("C4_safe_upload_name_strips_traversal_and_bad_chars",
       assistant_api._safe_upload_name("../../evil?.txt") == "evil_.txt"
       and assistant_api._safe_upload_name("..\\..\\a<b>.md") == "a_b_.md"
       and assistant_api._safe_upload_name(" . ") == "file",
       [assistant_api._safe_upload_name("../../evil?.txt"), assistant_api._safe_upload_name("..\\..\\a<b>.md")])

    ra = client.get("/api/assistant/artifacts?limit=10").json().get("artifacts", [])
    by_id = {a["id"]: a for a in ra}
    ck("C5_recent_artifacts_api_payload_exists_size_url",
       by_id.get("art_k314_1", {}).get("exists") is True
       and by_id.get("art_k314_1", {}).get("size") == art_file.stat().st_size
       and by_id.get("art_k314_1", {}).get("download_url") == "/api/assistant/artifacts/art_k314_1/download"
       and by_id.get("art_k314_missing", {}).get("exists") is False
       and by_id.get("art_k314_missing", {}).get("platform") == "workbuddy",
       by_id)
    ra1 = client.get("/api/assistant/artifacts?limit=1").json().get("artifacts", [])
    ck("C6_recent_artifacts_limit_applied", len(ra1) == 1 and ra1[0]["id"] == "art_k314_missing", ra1)
    ta = client.get(f"/api/assistant/tasks/{t1['task_id']}/artifacts").json().get("artifacts", [])
    ck("C7_task_artifacts_api", [a["id"] for a in ta] == ["art_k314_1", "art_k314_missing"], ta)

    dl = client.get("/api/assistant/artifacts/art_k314_1/download")
    ck("C8_artifact_download_returns_file", dl.status_code == 200
       and dl.content == art_file.read_bytes(), f"status={dl.status_code} len={len(dl.content)}")
    dl_missing = client.get("/api/assistant/artifacts/art_k314_missing/download")
    dl_nf = client.get("/api/assistant/artifacts/art_not_exist/download")
    ck("C9_artifact_download_missing_404_and_unknown_404",
       dl_missing.status_code == 404 and "已不存在" in dl_missing.text
       and dl_nf.status_code == 404 and "产物不存在" in dl_nf.text,
       {"missing": dl_missing.text[:120], "unknown": dl_nf.text[:120]})

    revealed: list[str] = []
    orig_reveal = assistant_api._reveal_in_explorer
    assistant_api._reveal_in_explorer = lambda p: revealed.append(str(p))
    try:
        op = client.post("/api/assistant/artifacts/art_k314_1/open")
        op_missing = client.post("/api/assistant/artifacts/art_k314_missing/open")
    finally:
        assistant_api._reveal_in_explorer = orig_reveal
    ck("C10_artifact_open_calls_explorer_and_404_when_gone",
       op.status_code == 200 and op.json().get("ok") is True and revealed == [str(art_file)]
       and op_missing.status_code == 404,
       {"op": op.text[:160], "revealed": revealed, "missing": op_missing.status_code})

    # ---------- D. 消息附件：校验 / 落库 / 透传 ----------
    sid = client.post("/api/session", json={"persona_id": "default"}).json()["session_id"]

    ok_rel, msg_rel = _raises(lambda: message_api._normalize_attachments([{"name": "x", "path": "relative.txt"}]), "绝对路径")
    ok_nf, msg_nf = _raises(lambda: message_api._normalize_attachments([{"name": "x", "path": str(TMP / "nope.txt")}]), "不存在")
    ok_many, msg_many = _raises(lambda: message_api._normalize_attachments(
        [{"name": f"f{i}.txt", "path": str(src1)} for i in range(9)]), "最多带 8")
    ok_bad, msg_bad = _raises(lambda: message_api._normalize_attachments([123]), "格式不正确")
    ck("D1_attachment_normalize_validation",
       ok_rel and ok_nf and ok_many and ok_bad and not message_api._normalize_attachments([]),
       {"rel": msg_rel, "nf": msg_nf, "many": msg_many, "bad": msg_bad})

    settings_store.set("assistant.enabled", "0")
    off = client.post("/api/message", json={
        "session_id": sid, "content": "看附件", "client_msg_id": "p8-off",
        "attachments": [{"name": up_file.get("name"), "path": str(up_path)}]})
    ck("D2_attachment_rejected_when_assistant_disabled",
       off.status_code == 400 and "附件目前只支持" in off.text, off.text[:200])
    settings_store.set("assistant.enabled", "1")

    gen_calls: list[dict] = []

    def fake_gen(session_id, content, extra_hint="", origin="self", attachments=None):
        gen_calls.append({"session_id": session_id, "content": content, "origin": origin,
                          "attachments": attachments})
        return {"reply": "收到附件，已交给总管。", "crisis": None, "source": "assistant_lead",
                "emotion": "calm", "emotion_intensity": 0.0, "bracket": ""}

    orig_gen = reply_mod.generate_reply
    orig_enqueue = task_queue.enqueue
    reply_mod.generate_reply = fake_gen
    task_queue.enqueue = lambda *a, **k: None
    try:
        r1 = client.post("/api/message", json={
            "session_id": sid, "content": "帮我整理这份文档", "client_msg_id": "p8-msg-1",
            "attachments": [{"name": up_file.get("name"), "path": str(up_path)}]})
        ck("D3_message_with_attachment_passes_normalized_to_reply",
           r1.status_code == 200 and len(gen_calls) == 1
           and gen_calls[0]["attachments"] == [{
               "name": up_file.get("name"), "path": str(up_path), "size": len(b"K314 upload content")}]
           and r1.json().get("reply", {}).get("content") == "收到附件，已交给总管。",
           {"status": r1.status_code, "calls": gen_calls})

        hist = client.get(f"/api/session/{sid}/messages?recent=10").json().get("messages", [])
        user_msgs = [m for m in hist if m.get("role") == "user"]
        ck("D4_attachment_persisted_and_returned_in_history",
           len(user_msgs) == 1 and user_msgs[0].get("attachments") == [{
               "name": up_file.get("name"), "path": str(up_path), "size": len(b"K314 upload content")}],
           user_msgs)

        r2 = client.post("/api/message", json={
            "session_id": sid, "content": "", "client_msg_id": "p8-msg-2",
            "attachments": [{"name": up_file.get("name"), "path": str(up_path)}]})
        ck("D5_attachment_only_message_allowed",
           r2.status_code == 200 and len(gen_calls) == 2 and gen_calls[1]["content"] == ""
           and len(gen_calls[1]["attachments"] or []) == 1, r2.text[:200])

        store.save_message(sid, "user", "纯附件历史", client_msg_id="p8-store-1",
                           attachments=[{"name": "a.txt", "path": str(src1), "size": src1.stat().st_size}])
        rows = store.get_recent_messages(sid, 20)
        stored = [m for m in rows if m.get("content") == "纯附件历史"]
        ck("D6_store_roundtrip_attachments_list",
           stored and isinstance(stored[0].get("attachments"), list)
           and stored[0]["attachments"][0]["name"] == "a.txt",
           stored[0].get("attachments") if stored else None)
    finally:
        reply_mod.generate_reply = orig_gen
        task_queue.enqueue = orig_enqueue

    # reply.generate_reply → lead.generate_reply 透传 attachments（直接单测）
    orig_crisis = reply_mod.rules.check_crisis
    orig_lead_gen = lead.generate_reply
    hook_seen: list[dict] = []

    def fake_lead(s, c, attachments=None):
        hook_seen.append({"sid": s, "content": c, "attachments": attachments})
        return {"reply": "总管接管附件", "crisis": None, "source": "assistant_lead"}

    try:
        reply_mod.rules.check_crisis = lambda content, sid: "none"
        lead.generate_reply = fake_lead
        rr = reply_mod.generate_reply("p8-hook", "看这个文件", origin="self",
                                      attachments=[{"name": "n.txt", "path": str(src1), "size": 1}])
        ck("D7_reply_forwards_attachments_to_lead",
           rr.get("reply") == "总管接管附件" and len(hook_seen) == 1
           and hook_seen[0]["attachments"][0]["path"] == str(src1),
           hook_seen)
    finally:
        reply_mod.rules.check_crisis = orig_crisis
        lead.generate_reply = orig_lead_gen

    # ---------- E. 总管提示词 ----------
    ck("E1_orchestrator_prompt_updated_keeps_old_required_phrases",
       "files=[本地文件绝对路径]" in lead.ORCHESTRATOR_PROMPT
       and "resume_task(task_id, prompt, files=[...])" in lead.ORCHESTRATOR_PROMPT
       and "【本轮窗口附件】" in lead.ORCHESTRATOR_PROMPT
       and "list_artifacts(task_id)" in lead.ORCHESTRATOR_PROMPT
       and "最多列 6 个" in lead.ORCHESTRATOR_PROMPT,
       "prompt_len=" + str(len(lead.ORCHESTRATOR_PROMPT)))

    block = lead._attachment_block([{"name": "周报.txt", "path": str(up_path)}])
    ck("E2_attachment_block_shape",
       block.startswith("\n\n【本轮窗口附件】") and "- 周报.txt: " + str(up_path) in block
       and "dispatch_task/resume_task" in block and "files" in block
       and lead._attachment_block([]) == "" and lead._attachment_block(None) == "",
       block[:240])

    prompts: list[str] = []

    def fake_run(prompt: str, cwd: Path, remote: str):
        prompts.append(prompt)
        return {"reply": "已收到附件并派活", "session_id": "p8-remote", "is_error": False, "parse_failed": False}

    orig_wb = lead._run_workbuddy
    settings_store.set("assistant.lead", "workbuddy")
    lead._run_workbuddy = fake_run
    try:
        lr1 = lead.generate_reply("p8-lead-s1", "帮我分析这份附件",
                                  attachments=[{"name": "周报.txt", "path": str(up_path)}])
        lr2 = lead.generate_reply("p8-lead-s2", "",
                                  attachments=[{"name": "周报.txt", "path": str(up_path)}])
    finally:
        lead._run_workbuddy = orig_wb
    ck("E3_lead_prompt_contains_user_text_and_attachment_block",
       lr1 and lr1.get("reply") == "已收到附件并派活" and len(prompts) == 2
       and "帮我分析这份附件" in prompts[0] and "【本轮窗口附件】" in prompts[0]
       and str(up_path) in prompts[0] and "workbench_hub" in prompts[0],
       prompts[0][-340:] if prompts else "")
    ck("E4_lead_attachment_only_gets_fallback_sentence",
       "（用户只发了附件，没有文字说明）" in prompts[1] and str(up_path) in prompts[1]
       and "【本轮窗口附件】" in prompts[1],
       prompts[1][-280:] if len(prompts) > 1 else "")

    # ---------- F. 前端静态 / JS 语法 ----------
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8", errors="replace")
    js = (ROOT / "web" / "app.js").read_text(encoding="utf-8", errors="replace")
    css = (ROOT / "web" / "app.css").read_text(encoding="utf-8", errors="replace")
    ck("F1_html_has_attach_button_input_pending_artifacts",
       'id="asstAttachBtn"' in html and 'id="asstFileInput"' in html and 'multiple' in html
       and 'id="asstPending"' in html and 'id="asstArtifacts"' in html
       and bool(re.search(r"app\.js\?v=\d{8}[a-z]?", html))
       and bool(re.search(r"app\.css\?v=\d{8}[a-z]?", html)))
    ck("F2_js_helpers_and_api_endpoints_wired",
       all(tok in js for tok in (
           "asstUploadFiles", "asstRenderPending", "asstChatFiles", "asstRenderArtifacts",
           "asstLoadRecentArtifacts", "asstLoadTaskArtifacts", "asstOpenArtifact", "asstDownloadArtifact",
           "/api/assistant/upload", "/api/assistant/artifacts", "/open", "/download",
           "renderTemp(content, tempId, attachments)", "artifact.created", "asstLoadTaskArtifacts(tid)",
           "inputbar", "dragging")) and "/api/assistant/artifacts?limit=12" in js)
    ck("F3_css_k314_classes_present",
       all(tok in css for tok in (
           "#asstAttachBtn[hidden]", ".asst-pending", ".asst-artifacts", ".asst-art-item",
           ".msg-files", ".inputbar.dragging", ".asst-upload-err")))
    node = os.environ.get("DESKPET_NODE_EXE") or shutil.which("node") or r"C:\Users\Zz\.workbuddy\binaries\node\versions\22.23.4-6\node.exe"
    node_ok = False
    node_detail = node
    if Path(node).exists():
        pr = subprocess.run([node, "--check", str(ROOT / "web" / "app.js")],
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
        node_ok = pr.returncode == 0
        node_detail = f"rc={pr.returncode} err={pr.stderr[-200:]}"
    ck("F4_app_js_syntax_check", node_ok, node_detail)

    passed = sum(1 for r in RESULTS if r["ok"])
    failed = len(RESULTS) - passed
    out = {
        "tag": args.tag, "at": _dt.datetime.now().isoformat(timespec="seconds"),
        "total": len(RESULTS), "passed": passed, "failed": failed, "results": RESULTS,
        "env": {"tmp": str(TMP), "upload_dir": str(UPLOADS), "hub_mode": "mock"},
    }
    out_path = ROOT / "eval" / "assistant_hub" / f"p8_files_verification_{args.tag}.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n=== P8 {passed}/{len(RESULTS)} PASS, {failed} FAIL -> {out_path} ===")
    try:
        hub.conn.close()
    except Exception:
        pass
    shutil.rmtree(TMP, ignore_errors=True)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())