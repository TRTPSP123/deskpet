"""P3 豆包总管（ACP 热切换）验收：隔离单测 + 可选真实豆包 ACP 端到端。

用法：
  python scripts/test_assistant_p3.py                  # 只跑隔离单测
  python scripts/test_assistant_p3.py --real --tag 20261219   # 单测 + 真实豆包总管→Hub→Qoder
真实模式不修改 APPDATA，豆包 CLI 使用本机已登录账号；Hub 账本/工作目录/桌宠 DB 全部在临时目录。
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
TMP = Path(tempfile.mkdtemp(prefix="dp-assistant-p3-"))
HUB_DB = TMP / "hub.sqlite3"
HUB_WS = TMP / "hub-workspaces"
LEAD_WS = TMP / "lead-workspace"
MCP_CFG = TMP / "workbench-hub.mcp.json"
PY = sys.executable
DOUBAO = r"C:\Users\Zz\AppData\Local\doubao_cli\app\current\doubao.exe"
for _k, _v in {
    "WORKBENCH_HUB_DB": str(HUB_DB),
    "WORKBENCH_HUB_WORKSPACE": str(HUB_WS),
    "WORKBENCH_HUB_TASK_TIMEOUT_S": "150",
    "DESKPET_ASSISTANT_HUB_DB": str(HUB_DB),
    "DESKPET_ASSISTANT_HUB_SCRIPT": str(ROOT / "scripts" / "workbench_hub_mcp.py"),
    "DESKPET_ASSISTANT_HUB_CONFIG": str(MCP_CFG),
    "DESKPET_ASSISTANT_WORKSPACE": str(LEAD_WS),
}.items():
    os.environ[_k] = _v
sys.path.insert(0, str(ROOT))

RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail: str = "") -> None:
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(detail)[:1200]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(detail)[:400] if detail else ""), flush=True)


def _write_cfg(mode: str) -> None:
    MCP_CFG.write_text(json.dumps({
        "mcpServers": {
            "workbench_hub": {
                "command": PY,
                "args": [str(ROOT / "scripts" / "workbench_hub_mcp.py")],
                "env": {"WORKBENCH_HUB_DB": str(HUB_DB), "WORKBENCH_HUB_WORKSPACE": str(HUB_WS),
                        "WORKBENCH_HUB_MODE": mode, "PYTHONUTF8": "1"},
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
    ap.add_argument("--real", action="store_true")
    ap.add_argument("--tag", default=_dt.datetime.now().strftime("%Y%m%d_%H%M%S"))
    args = ap.parse_args()

    # 不设置 APPDATA（真实豆包 CLI 需要读当前用户登录态）；只把桌宠库改到临时目录
    from app.config import config as _cfg
    _cfg.data_dir = TMP / "deskpet-data"
    _cfg.db_path = _cfg.data_dir / "deskpet.db"
    from app import settings_store
    from app.assistant import acp_client as acp_mod
    from app.assistant import lead

    _write_cfg("real")
    settings_store.set("assistant.enabled", "1")
    settings_store.set("assistant.timeout_s", "150")

    # ---------- U1. MCP 配置转 ACP 数组 ----------
    servers, names = lead.acp_mcp_servers()
    ck("U1_mcp_servers_convert",
       len(servers) == 1 and names == ["workbench_hub"]
       and servers[0]["command"] == PY and servers[0]["args"][0].endswith("workbench_hub_mcp.py")
       and any(e["name"] == "WORKBENCH_HUB_DB" and e["value"] == str(HUB_DB) for e in servers[0]["env"]),
       servers)
    env_map = {str(e["name"]).lower(): str(e["value"]) for e in (servers[0].get("env") or [])}
    ck("U1b_acp_env_injects_windows_system_defaults",
       env_map.get("workbench_hub_db", "").lower() == str(HUB_DB).lower()
       and all(env_map.get(k.lower()) for k in ("SystemRoot", "windir", "PATH", "TEMP", "TMP",
                                                  "APPDATA", "LOCALAPPDATA", "USERPROFILE", "ComSpec"))
       and not any(k.startswith(("openai_", "anthropic_", "github_token", "gh_token")) for k in env_map),
       {"env_keys": sorted(env_map), "explicit_db_kept": env_map.get("workbench_hub_db")})

    # ---------- U2. 可用性检查（豆包 vs WorkBuddy 各自要求） ----------
    settings_store.set("assistant.lead", "doubao")
    d_new = Path(DOUBAO)
    old_exe = os.environ.get("DESKPET_ASSISTANT_DOUBAO_EXE")
    try:
        os.environ["DESKPET_ASSISTANT_DOUBAO_EXE"] = DOUBAO
        av_d = lead.check_available()
        ck("U2a_doubao_available_check_ok", av_d.get("ok") is True and av_d.get("lead") == "doubao"
           and av_d.get("doubao_exe") == DOUBAO and not av_d.get("missing"), av_d)
        os.environ["DESKPET_ASSISTANT_DOUBAO_EXE"] = str(TMP / "missing-doubao.exe")
        av_bad = lead.check_available()
        ck("U2b_doubao_missing_exe_reported", av_bad.get("ok") is False
           and any("豆包 CLI 运行时不存在" in m for m in av_bad.get("missing", [])), av_bad)
    finally:
        if old_exe is None:
            os.environ.pop("DESKPET_ASSISTANT_DOUBAO_EXE", None)
        else:
            os.environ["DESKPET_ASSISTANT_DOUBAO_EXE"] = old_exe
    settings_store.set("assistant.lead", "workbuddy")
    av_w = lead.check_available()
    ck("U2c_workbuddy_check_still_ok", av_w.get("ok") is True and "node" in av_w and "entry" in av_w, av_w)

    # ---------- U3. ACP 权限策略：只放行 workbench_hub，其它工具拒绝 ----------
    c = acp_mod.AcpClient("x", str(TMP), allowed_tool_names=("workbench_hub",))
    ok_allow, opt_allow, ev_allow = c._decide_permission({
        "toolCall": {"title": "workbench_hub / dispatch_task", "kind": "other"},
        "options": [{"optionId": "allow_once", "kind": "allow_once"}, {"optionId": "reject_once", "kind": "reject_once"}],
    })
    ck("U3a_hub_tool_auto_allowed", ok_allow and opt_allow == "allow_once" and ev_allow["allowed"], ev_allow)
    ok_deny, opt_deny, ev_deny = c._decide_permission({
        "toolCall": {"title": "Bash", "kind": "execute"},
        "options": [{"optionId": "allow_once", "kind": "allow_once"}, {"optionId": "reject_once", "kind": "reject_once"}],
    })
    ck("U3b_non_hub_tool_rejected", (not ok_deny) and opt_deny == "reject_once" and not ev_deny["allowed"], ev_deny)
    ok_deny2, opt_deny2, _ = c._decide_permission({
        "toolCall": {"title": "write_file", "kind": "edit"},
        "options": [{"optionId": "allow_always", "kind": "allow_always"}, {"optionId": "reject_always", "kind": "reject_always"}],
    })
    ck("U3c_non_hub_allow_always_not_chosen", (not ok_deny2) and opt_deny2 == "reject_always", (ok_deny2, opt_deny2))
    ok_deny3, _, _ = c._decide_permission({"toolCall": {"title": "workbench_hub_helper_fake"}, "options": []})
    ck("U3d_empty_options_treated_denied_gracefully", (not ok_deny3), ok_deny3)

    # ---------- U4. session/load 回放清理 + prompt 文本汇总 ----------
    c2 = acp_mod.AcpClient("x", str(TMP), allowed_tool_names=("workbench_hub",))

    def fake_req(method, params, timeout=None):
        if method == "session/load":
            # 模拟豆包 session/load 期间回放历史 agent_message_chunk
            c2._handle_update({"update": {"sessionUpdate": "agent_message_chunk",
                                          "content": {"type": "text", "text": "旧历史回放"}}})
            return {}
        if method == "session/prompt":
            c2._handle_update({"update": {"sessionUpdate": "tool_call", "title": "workbench_hub / list_workbenches"}})
            c2._handle_update({"update": {"sessionUpdate": "agent_message_chunk",
                                          "content": {"type": "text", "text": "本轮"}}})
            c2._handle_update({"update": {"sessionUpdate": "agent_message_chunk",
                                          "content": {"type": "text", "text": "OK"}}})
            return {"stopReason": "end_turn"}
        raise AssertionError(method)

    c2._request = fake_req
    sid_loaded = c2.load_session("sid-1", [])
    ck("U4a_load_session_clears_replayed_text", sid_loaded == "sid-1" and c2._texts == [] and c2._tools == [],
       f"texts={c2._texts} tools={c2._tools}")
    out = c2.prompt("sid-1", "hi")
    ck("U4b_prompt_collects_only_current_turn", out["reply"] == "本轮OK" and out["stop_reason"] == "end_turn"
       and out["tools"] == ["workbench_hub / list_workbenches"], out)

    # ---------- U5. _run_doubao 编排（Fake AcpClient） ----------
    class FakeAcp:
        instances: list = []
        fail_prompt: str = ""
        load_ok: bool = True

        def __init__(self, exe, cwd, timeout_s=240, allowed_tool_names=("workbench_hub",)):
            self.exe, self.cwd, self.timeout_s = exe, cwd, timeout_s
            self.allowed = tuple(allowed_tool_names)
            self.calls: list = []
            self.agent_info = {"name": "doubao", "version": "fake"}
            self.closed = False
            FakeAcp.instances.append(self)

        def start(self):
            self.calls.append(("start",))

        def initialize(self):
            self.calls.append(("initialize",))
            return {}

        def load_session(self, sid, servers):
            self.calls.append(("load_session", sid, len(servers)))
            return sid if FakeAcp.load_ok else None

        def new_session(self, servers):
            self.calls.append(("new_session", len(servers)))
            return "new-sid"

        def prompt(self, sid, text):
            self.calls.append(("prompt", sid, text[:40]))
            if FakeAcp.fail_prompt == "timeout":
                raise acp_mod.AcpTimeout("ACP session/prompt 超时（150s）")
            if FakeAcp.fail_prompt == "error":
                raise acp_mod.AcpError("boom")
            return {"reply": "豆包回复：" + text[-6:], "stop_reason": "end_turn",
                    "tools": ["workbench_hub / list_workbenches"],
                    "permission_events": [{"title": "workbench_hub / list_workbenches", "allowed": True}],
                    "stderr": ""}

        def tail_stderr(self):
            return "fake-stderr"

        def close(self):
            self.closed = True
            self.calls.append(("close",))

    orig_acp = acp_mod.AcpClient
    acp_mod.AcpClient = FakeAcp
    old_exe2 = os.environ.get("DESKPET_ASSISTANT_DOUBAO_EXE")
    os.environ["DESKPET_ASSISTANT_DOUBAO_EXE"] = DOUBAO
    try:
        # 续写：load 成功 → 不 new
        FakeAcp.instances.clear(); FakeAcp.load_ok = True; FakeAcp.fail_prompt = ""
        r = lead._run_doubao("你好世界", TMP, "old-sid")
        inst = FakeAcp.instances[-1]
        ck("U5a_resume_uses_load_no_new",
           r["session_id"] == "old-sid" and r["resumed"] is True and not r["is_error"]
           and ("load_session", "old-sid", 1) in inst.calls and not any(x[0] == "new_session" for x in inst.calls)
           and inst.closed and inst.allowed == ("workbench_hub",), inst.calls)
        # 续写：load 返回 None → 自动 new_session
        FakeAcp.instances.clear(); FakeAcp.load_ok = False
        r2 = lead._run_doubao("你好世界", TMP, "old-sid")
        inst2 = FakeAcp.instances[-1]
        ck("U5b_load_fail_falls_back_new",
           r2["session_id"] == "new-sid" and r2["resumed"] is False and ("new_session", 1) in inst2.calls and inst2.closed,
           inst2.calls)
        # 超时
        FakeAcp.instances.clear(); FakeAcp.load_ok = True; FakeAcp.fail_prompt = "timeout"
        r3 = lead._run_doubao("慢任务", TMP, "")
        ck("U5c_timeout_flagged_and_closed", r3["timed_out"] and r3["is_error"] and FakeAcp.instances[-1].closed, r3)
        # 普通异常
        FakeAcp.instances.clear(); FakeAcp.fail_prompt = "error"
        r4 = lead._run_doubao("坏任务", TMP, "")
        ck("U5d_error_reports_and_closed",
           r4["is_error"] and (not r4["timed_out"]) and "豆包 ACP 出错" in r4["reply"] and FakeAcp.instances[-1].closed, r4)
    finally:
        acp_mod.AcpClient = orig_acp
        if old_exe2 is None:
            os.environ.pop("DESKPET_ASSISTANT_DOUBAO_EXE", None)
        else:
            os.environ["DESKPET_ASSISTANT_DOUBAO_EXE"] = old_exe2

    # ---------- U6. 热切换：两总管各自远程会话 + 豆包续写失败自动重开 ----------
    settings_store.set("assistant.lead", "workbuddy")
    lead.set_remote_session("p3-sw", "workbuddy", "wb-remote-1")
    settings_store.set("assistant.lead", "doubao")
    lead.set_remote_session("p3-sw", "doubao", "db-remote-1")
    ck("U6a_remote_sessions_isolated_per_lead",
       lead.get_remote_session("p3-sw", "workbuddy") == "wb-remote-1"
       and lead.get_remote_session("p3-sw", "doubao") == "db-remote-1")

    calls_d: list[dict] = []

    def fake_doubao(prompt, ws, remote):
        calls_d.append({"prompt": prompt, "cwd": str(ws), "remote": remote})
        if len(calls_d) == 1:
            return {"reply": "", "session_id": "db-remote-1", "is_error": True, "parse_failed": False, "timed_out": False}
        return {"reply": "重开后的豆包回复", "session_id": "db-remote-2", "is_error": False, "parse_failed": False, "timed_out": False}

    orig_run_d = lead._run_doubao
    lead._run_doubao = fake_doubao
    try:
        settings_store.set("assistant.lead", "doubao")
        rr = lead.generate_reply("p3-sw", "继续")
        ck("U6b_doubao_resume_error_reopens_new_session",
           rr["reply"] == "重开后的豆包回复" and len(calls_d) == 2
           and calls_d[0]["remote"] == "db-remote-1" and calls_d[0]["prompt"].startswith(lead.HUB_REMINDER)
           and calls_d[1]["remote"] == "" and lead.ORCHESTRATOR_PROMPT[:10] in calls_d[1]["prompt"]
           and lead.get_remote_session("p3-sw", "doubao") == "db-remote-2",
           f"calls={[(x['remote'], x['prompt'][:16]) for x in calls_d]} stored={lead.get_remote_session('p3-sw', 'doubao')}")
    finally:
        lead._run_doubao = orig_run_d

    # 设置/前端接线
    legend = str(settings_store.schema_payload())
    js = (ROOT / "web" / "app.js").read_text(encoding="utf-8", errors="replace")
    ck("U7a_settings_schema_doubao_acp", "豆包（ACP）" in legend and "暂未接入" not in legend.split("豆包（ACP）")[0][-10:], "schema has 豆包（ACP）")
    ck("U7b_frontend_subtitle_supports_doubao", 'doubao: "豆包"' in js and 'WorkBuddy 总管在线，可派活给下级工作台' not in js)

    # ---------- R. 真实豆包 ACP 端到端 ----------
    real_info: dict = {}
    if args.real:
        _write_cfg("real")
        # 清一下 unit 阶段留下的豆包远程会话，保证从新会话开始
        settings_store.set("assistant.enabled", "1")
        settings_store.set("assistant.lead", "doubao")
        settings_store.set("assistant.timeout_s", "150")
        sid = "p3-real-sess"
        for _r in _rows(_cfg.db_path, "SELECT name FROM sqlite_master WHERE type='table' AND name='assistant_lead_sessions'"):
            conn = sqlite3.connect(str(_cfg.db_path), timeout=10)
            conn.execute("DELETE FROM assistant_lead_sessions WHERE deskpet_session_id=?", (sid,))
            conn.commit(); conn.close(); break
        hub_spec = importlib.util.spec_from_file_location("p3_hub_mod", str(ROOT / "scripts" / "workbench_hub_mcp.py"))
        hubm = importlib.util.module_from_spec(hub_spec)
        hub_spec.loader.exec_module(hubm)
        hub = hubm.Hub(HUB_DB)

        t0 = time.time()
        res1 = lead.generate_reply(
            sid,
            "请派一个低风险任务给 Qoder CN：让它在工作目录创建文件 p3_doubao_real.txt，"
            "内容只写 P3_DOUBAO_OK 这一行。完成后简短告诉我结果和文件路径，不要做别的事。",
        )
        dt1 = round(time.time() - t0, 1)
        reply1 = (res1 or {}).get("reply", "")
        real_info["turn1"] = {"elapsed_s": dt1, "reply": reply1[:1200]}
        ck("R1_doubao_lead_replies", bool(reply1.strip()), f"elapsed={dt1}s reply={reply1[:500]}")
        ck("R2_reply_mentions_done_or_token", ("P3_DOUBAO_OK" in reply1 or "完成" in reply1 or "done" in reply1.lower()), reply1[:400])
        remote1 = lead.get_remote_session(sid, "doubao")
        ck("R3_doubao_remote_session_saved", bool(remote1), remote1)
        q_tasks = [t for t in _rows(HUB_DB, "SELECT id,platform,status,result,error,cwd FROM tasks ORDER BY created_at") if t["platform"] == "qoder_cn"]

        def _task_result_obj(t: dict) -> dict:
            try:
                return json.loads(t.get("result") or "{}")
            except Exception:
                return {}

        # 不要求 Qoder 最终文字里复述口令（它可能只汇报“已创建文件”）；改为校验任务 done + result.ok + 产物登记，文件内容由 R5 校验
        ok_task = next((t for t in q_tasks if t["status"] == "done" and _task_result_obj(t).get("ok") is True), None)
        art_paths = []
        if ok_task:
            art_paths = [r["path"] for r in _rows(HUB_DB, "SELECT path FROM artifacts WHERE task_id=?", (ok_task["id"],))]
        ck("R4_hub_qoder_task_done_with_artifact",
           bool(ok_task and any(str(p).replace("\\", "/").endswith("p3_doubao_real.txt") for p in art_paths)),
           {"tasks": [(t["id"], t["status"], (t["error"] or "")[:100]) for t in q_tasks],
            "ok_task_reply": (_task_result_obj(ok_task).get("reply") or "")[:200] if ok_task else "",
            "artifacts": art_paths})
        target = None
        for _root in TMP.parent.glob(TMP.name + "*"):
            target = next(iter(_root.rglob("p3_doubao_real.txt")), None)
            if target:
                break
        ck("R5_file_created_with_token",
           bool(target and "P3_DOUBAO_OK" in target.read_text(encoding="utf-8", errors="replace")),
           f"path={target}")
        # 第二轮：新进程 session/load 续写；若没清掉 load 回放历史，回复会把旧内容也带回来
        t1 = time.time()
        res2 = lead.generate_reply(sid, "只回答两个字符：OK")
        dt2 = round(time.time() - t1, 1)
        reply2 = (res2 or {}).get("reply", "")
        real_info["turn2"] = {"elapsed_s": dt2, "reply": reply2[:600]}
        ck("R6_second_turn_loads_and_replies_short",
           reply2.strip().upper().startswith("OK") and len(reply2.strip()) <= 16 and "P3_DOUBAO_OK" not in reply2,
           f"elapsed={dt2}s reply={reply2!r}")
        ck("R7_remote_session_kept_same", lead.get_remote_session(sid, "doubao") == remote1 and bool(remote1),
           f"before={remote1} after={lead.get_remote_session(sid, 'doubao')}")
        real_info["tasks"] = _rows(HUB_DB, "SELECT id,platform,status,cwd,remote_session_id FROM tasks ORDER BY created_at")
        try:
            hub.conn.close()
        except Exception:
            pass

    settings_store.set("assistant.enabled", "0")
    passed = sum(1 for r in RESULTS if r["ok"])
    failed = [r for r in RESULTS if not r["ok"]]
    out_dir = ROOT / "eval" / "assistant_hub"
    out_dir.mkdir(parents=True, exist_ok=True)
    name = f"p3_verification_{args.tag}.json" if args.real else f"p3_unit_{args.tag}.json"
    out_path = out_dir / name
    payload = {
        "tag": args.tag, "at": _dt.datetime.now().isoformat(timespec="seconds"),
        "mode": "unit+real" if args.real else "unit",
        "env_note": ("real Doubao CLI login from user profile; temp DeskPet DB + temp Hub DB/workspace"
                     if args.real else "unit only; temp DeskPet DB + temp Hub config; no CLI call"),
        "total": len(RESULTS), "passed": passed, "failed": len(failed),
        "verdict": "PASS" if not failed else "FAIL",
        "results": RESULTS,
        "real": real_info,
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    sha = hashlib.sha256(out_path.read_bytes()).hexdigest().upper()
    print(f"\nSUMMARY total={len(RESULTS)} passed={passed} failed={len(failed)} verdict={'PASS' if not failed else 'FAIL'}")
    print(f"EVIDENCE {out_path} size={out_path.stat().st_size} sha256={sha}")
    if failed:
        for r in failed:
            print("FAILED:", r["name"], "|", r["detail"])
    try:
        for _root in TMP.parent.glob(TMP.name + "*"):
            shutil.rmtree(_root, ignore_errors=True)
    except Exception:
        pass
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())