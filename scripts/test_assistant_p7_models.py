"""K313 自动化验证：模型/推理强度从桌宠设置 → 总管 → Hub → 下级 CLI 的全链路透传。

默认跑确定性单测/桩测试（mock 模式，不碰生产库）；加 --real 额外跑真实 Qoder CN/豆包 CLI 任务，
验证 CLI 真正接受 --model / --reasoning-effort / --effort 并完成。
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
PY = sys.executable
TMP = Path(tempfile.mkdtemp(prefix="dp-assistant-p7-"))
HUB_DB = TMP / "hub.sqlite3"
HUB_CFG = TMP / "hub.mcp.json"
HUB_SCRIPT = ROOT / "scripts" / "workbench_hub_mcp.py"
WORKSPACES = TMP / "hub-workspaces"
LEAD_WS = TMP / "lead-workspace"

for _k, _v in {
    "WORKBENCH_HUB_MODE": "mock",
    "WORKBENCH_HUB_DB": str(HUB_DB),
    "WORKBENCH_HUB_WORKSPACE": str(WORKSPACES),
    "WORKBENCH_HUB_TASK_TIMEOUT_S": "120",
    "DESKPET_ASSISTANT_HUB_DB": str(HUB_DB),
    "DESKPET_ASSISTANT_HUB_SCRIPT": str(HUB_SCRIPT),
    "DESKPET_ASSISTANT_HUB_CONFIG": str(HUB_CFG),
    "DESKPET_ASSISTANT_WORKSPACE": str(LEAD_WS),
}.items():
    os.environ[_k] = _v
for _p in ("WORKBUDDY", "QODER_CN", "DOUBAO"):
    for _prefix in ("WORKBENCH_HUB_DEFAULT_MODEL_", "WORKBENCH_HUB_DEFAULT_EFFORT_"):
        os.environ.pop(_prefix + _p, None)

HUB_CFG.write_text(json.dumps({
    "mcpServers": {
        "workbench_hub": {
            "command": PY,
            "args": [str(HUB_SCRIPT)],
            "env": {
                "WORKBENCH_HUB_DB": str(HUB_DB),
                "WORKBENCH_HUB_MODE": "mock",
                "WORKBENCH_HUB_WORKSPACE": str(WORKSPACES),
                "WORKBENCH_HUB_DEFAULT_MODEL_WORKBUDDY": "stale-old-model",
            },
        }
    }
}, ensure_ascii=False, indent=2), encoding="utf-8")

sys.path.insert(0, str(ROOT))
RESULTS: list[dict] = []


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1000]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(s)[:260] if detail != "" else ""))


def _load_hub():
    spec = importlib.util.spec_from_file_location("test_p7_hub", str(HUB_SCRIPT))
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


def _pair(cmd: list[str], flag: str, val: str) -> bool:
    try:
        i = cmd.index(flag)
    except ValueError:
        return False
    return i + 1 < len(cmd) and cmd[i + 1] == val


def _result_obj(task: dict) -> dict:
    res = (task or {}).get("result")
    if isinstance(res, str):
        try:
            res = json.loads(res)
        except Exception:
            res = {}
    return res if isinstance(res, dict) else {}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--real", action="store_true")
    ap.add_argument("--tag", default=_dt.datetime.now().strftime("%Y%m%d_%H%M%S"))
    args = ap.parse_args()
    extra: dict = {}

    # ---------- A. Hub 工具 schema / 解析 / 目录 ----------
    hubm = _load_hub()
    tools = {t["name"]: t for t in hubm.TOOL_DEFS}
    dp_props = tools["dispatch_task"]["inputSchema"]["properties"]
    rs_props = tools["resume_task"]["inputSchema"]["properties"]
    ck("A1_tool_schema_has_model_effort",
       all(k in dp_props for k in ("model", "reasoning_effort"))
       and all(k in rs_props for k in ("model", "reasoning_effort"))
       and "list_models" in tools
       and "model" in tools["list_workbenches"]["description"],
       {"dispatch": sorted(dp_props), "resume": sorted(rs_props), "tools": sorted(tools)})

    wb_models = hubm._parse_workbuddy_models("  --model <id>  Model\n  Currently supported: (hy4std,\n deepseek-v4-pro, kimi-k3.1-pro)")
    qd_models = hubm._parse_qoder_models("\x1b[1mMODEL\x1b[0m\nAuto\nDeepSeek-V4-Pro\n  log line\nKimi-K3.1-Pro\n")
    db_sample = json.dumps({"type": "result", "result": {"models": [
        {"id": "seed-2-2-preview", "name": "豆包 2.2 Turbo", "efforts": ["low", "medium", "high"],
         "default_effort": "medium", "is_default": False},
        {"id": "9", "name": "Auto", "efforts": ["low", "medium", "high"], "default_effort": "medium", "is_default": True},
    ]}}, ensure_ascii=False)
    db_models = hubm._parse_doubao_models("log line\n" + db_sample + "\n")
    ck("A2_model_list_parsers",
       [m["id"] for m in wb_models] == ["hy4std", "deepseek-v4-pro", "kimi-k3.1-pro"]
       and [m["id"] for m in qd_models] == ["Auto", "DeepSeek-V4-Pro", "Kimi-K3.1-Pro"]
       and [m["id"] for m in db_models] == ["seed-2-2-preview", "9"]
       and db_models[0]["efforts"] == ["low", "medium", "high"],
       {"wb": len(wb_models), "qoder": len(qd_models), "doubao": len(db_models)})

    orig_query = hubm._query_cli_models
    try:
        hubm._query_cli_models = lambda p: {
            "workbuddy": wb_models, "qoder_cn": qd_models, "doubao": db_models,
        }.get(p, [])
        cat = hubm.get_model_catalog(refresh=True)
        ck("A3_catalog_shape_and_xhx_unsupported",
           cat.get("ok") is True
           and cat["platforms"]["workbuddy"]["source"] == "cli"
           and cat["platforms"]["doubao"]["models"][0]["id"] == "seed-2-2-preview"
           and cat["platforms"]["xiaohuanxiong"]["supports_model"] is False
           and "不支持" in cat["platforms"]["xiaohuanxiong"]["note"],
           {k: {"models": len(v["models"]), "source": v["source"], "supports": v["supports_model"]}
            for k, v in cat["platforms"].items()})
    finally:
        hubm._query_cli_models = orig_query

    # ---------- B. CLI 命令拼装 ----------
    wb_cmd = hubm.build_cli_command("workbuddy", "写报告", "C:/w", "sess-wb", "deepseek-v4-pro", "high")
    wb_cmd0 = hubm.build_cli_command("workbuddy", "写报告", "C:/w")
    qd_cmd = hubm.build_cli_command("qoder_cn", "改代码", "C:/q", "sess-qd", "DeepSeek-V4-Pro", "xhigh")
    qd_cmd0 = hubm.build_cli_command("qoder_cn", "改代码", "C:/q")
    db_cmd = hubm.build_cli_command("doubao", "做表", "C:/d", "sess-db", "seed-2-2-preview", "low")
    db_cmd0 = hubm.build_cli_command("doubao", "做表", "C:/d")
    ck("B1_workbuddy_cmd_passthrough",
       _pair(wb_cmd, "--model", "deepseek-v4-pro") and _pair(wb_cmd, "--effort", "high")
       and _pair(wb_cmd, "--resume", "sess-wb")
       and "--model" not in wb_cmd0 and "--effort" not in wb_cmd0,
       wb_cmd[-10:])
    ck("B2_qoder_cmd_passthrough",
       _pair(qd_cmd, "--model", "DeepSeek-V4-Pro") and _pair(qd_cmd, "--reasoning-effort", "xhigh")
       and _pair(qd_cmd, "-r", "sess-qd") and qd_cmd[-4:] == ["-p", "改代码", "-o", "json"]
       and "--model" not in qd_cmd0 and "--reasoning-effort" not in qd_cmd0,
       qd_cmd[-12:])
    ck("B3_doubao_cmd_passthrough",
       _pair(db_cmd, "--model", "seed-2-2-preview") and _pair(db_cmd, "--effort", "low")
       and _pair(db_cmd, "--resume", "sess-db") and _pair(db_cmd, "-C", "C:/d")
       and "--model" not in db_cmd0 and "--effort" not in db_cmd0,
       db_cmd[-12:])

    # ---------- C. 参数校验 ----------
    def _raises(fn, needle: str) -> bool:
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            return needle in str(exc)
        return False

    ck("C1_effort_validation",
       hubm._normalize_model_effort("workbuddy", "hy4std", "minimal") == ("hy4std", "minimal")
       and _raises(lambda: hubm._normalize_model_effort("qoder_cn", "Auto", "ultra"), "BAD_REASONING_EFFORT")
       and _raises(lambda: hubm._normalize_model_effort("qoder_cn", "Auto", "minimal"), "BAD_REASONING_EFFORT")
       and _raises(lambda: hubm._normalize_model_effort("doubao", "9", "none"), "BAD_REASONING_EFFORT"))
    ck("C2_model_validation_and_xhx_reject",
       _raises(lambda: hubm._normalize_model_effort("workbuddy", "bad\nmodel", "low"), "BAD_MODEL")
       and _raises(lambda: hubm._normalize_model_effort("qoder_cn", "x" * 121, ""), "BAD_MODEL")
       and _raises(lambda: hubm._normalize_model_effort("xiaohuanxiong", "m", ""), "MODEL_NOT_SUPPORTED")
       and _raises(lambda: hubm._normalize_model_effort("xiaohuanxiong", "", "high"), "MODEL_NOT_SUPPORTED")
       and hubm._normalize_model_effort("xiaohuanxiong", "", "") == ("", ""))

    # ---------- D. 默认值注入 / 任务级覆盖 / 续写继承 ----------
    hub = hubm.Hub(HUB_DB)
    os.environ.update({
        "WORKBENCH_HUB_DEFAULT_MODEL_WORKBUDDY": "deepseek-v4-pro",
        "WORKBENCH_HUB_DEFAULT_EFFORT_WORKBUDDY": "high",
        "WORKBENCH_HUB_DEFAULT_MODEL_QODER_CN": "GLM-5.4",
        "WORKBENCH_HUB_DEFAULT_EFFORT_QODER_CN": "medium",
        "WORKBENCH_HUB_DEFAULT_MODEL_DOUBAO": "seed-2-2-preview",
        "WORKBENCH_HUB_DEFAULT_EFFORT_DOUBAO": "low",
    })
    t_def = hubm.call_tool(hub, "dispatch_task", {"platform": "workbuddy", "prompt": "默认模型任务", "session": "new"})
    r_def = _row(HUB_DB, t_def["task_id"])
    ck("D1_env_default_applied_when_omitted",
       t_def.get("model") == "deepseek-v4-pro" and t_def.get("reasoning_effort") == "high"
       and r_def.get("model") == "deepseek-v4-pro" and r_def.get("reasoning_effort") == "high"
       and json.loads(r_def.get("result") or "{}").get("model") == "deepseek-v4-pro",
       {"res": t_def, "row": {k: r_def.get(k) for k in ("model", "reasoning_effort", "result")}})

    t_ovr = hubm.call_tool(hub, "dispatch_task", {
        "platform": "qoder_cn", "prompt": "指定模型任务", "session": "new",
        "model": "DeepSeek-V4-Pro", "reasoning_effort": "xhigh"})
    ck("D2_task_override_beats_default",
       t_ovr.get("model") == "DeepSeek-V4-Pro" and t_ovr.get("reasoning_effort") == "xhigh"
       and _row(HUB_DB, t_ovr["task_id"]).get("model") == "DeepSeek-V4-Pro",
       t_ovr)

    t_clr = hubm.call_tool(hub, "dispatch_task", {
        "platform": "qoder_cn", "prompt": "清空走CLI默认", "session": "new", "model": "", "reasoning_effort": ""})
    ck("D3_explicit_empty_clears_default",
       t_clr.get("model") == "" and t_clr.get("reasoning_effort") == ""
       and _row(HUB_DB, t_clr["task_id"]).get("model") == "",
       t_clr)

    t_res = hubm.call_tool(hub, "resume_task", {"task_id": t_ovr["task_id"], "prompt": "继续"})
    t_res2 = hubm.call_tool(hub, "resume_task", {
        "task_id": t_ovr["task_id"], "prompt": "换模型继续", "model": "Kimi-K3.1-Pro", "reasoning_effort": "low"})
    t_res3 = hubm.call_tool(hub, "resume_task", {
        "task_id": t_ovr["task_id"], "prompt": "回默认继续", "model": "", "reasoning_effort": ""})
    ck("D4_resume_inherit_override_clear",
       t_res.get("model") == "DeepSeek-V4-Pro" and t_res.get("reasoning_effort") == "xhigh"
       and t_res.get("resumed_from") == t_ovr["task_id"]
       and t_res2.get("model") == "Kimi-K3.1-Pro" and t_res2.get("reasoning_effort") == "low"
       and t_res3.get("model") == "" and t_res3.get("reasoning_effort") == "",
       {"inherit": [t_res.get("model"), t_res.get("reasoning_effort")],
        "override": [t_res2.get("model"), t_res2.get("reasoning_effort")],
        "clear": [t_res3.get("model"), t_res3.get("reasoning_effort")]})

    t_hi = hubm.call_tool(hub, "dispatch_task", {
        "platform": "qoder_cn", "prompt": "发送邮件并删除旧数据", "session": "new",
        "risk": "high", "model": "GLM-5.4", "reasoning_effort": "max"})
    r_hi = _row(HUB_DB, t_hi["task_id"])
    recent = hub.get_recent_tasks(30).get("tasks") or []
    recent_ok = any(x["id"] == t_hi["task_id"] and x.get("model") == "GLM-5.4"
                    and x.get("reasoning_effort") == "max" for x in recent)
    ck("D5_approval_task_keeps_model_and_recent_tasks_show_it",
       t_hi.get("status") == "waiting_approval" and r_hi.get("model") == "GLM-5.4"
       and r_hi.get("reasoning_effort") == "max" and recent_ok,
       {"res": t_hi, "recent_ok": recent_ok})

    t_bad = None
    try:
        hubm.call_tool(hub, "dispatch_task", {"platform": "workbuddy", "prompt": "x", "reasoning_effort": "ludicrous"})
        bad_ok = False
    except Exception as exc:  # noqa: BLE001
        bad_ok = "BAD_REASONING_EFFORT" in str(exc)
    ck("D6_dispatch_rejects_bad_effort", bad_ok)

    # ---------- E. 旧库迁移 & hub_bridge 兼容缺列 ----------
    old_db = TMP / "old-hub.sqlite3"
    conn = sqlite3.connect(str(old_db))
    conn.executescript("""
      CREATE TABLE tasks(
        id TEXT PRIMARY KEY, platform TEXT NOT NULL, session_id TEXT NOT NULL, parent_task_id TEXT DEFAULT '',
        prompt TEXT NOT NULL, cwd TEXT DEFAULT '', files_json TEXT DEFAULT '[]', status TEXT NOT NULL,
        requires_approval INTEGER DEFAULT 0, executor TEXT DEFAULT 'real', result TEXT DEFAULT '',
        error TEXT DEFAULT '', exit_code INTEGER DEFAULT 0, remote_session_id TEXT DEFAULT '',
        created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
      );
      INSERT INTO tasks(id,platform,session_id,prompt,status,created_at,updated_at)
      VALUES('old_task','qoder_cn','s1','old prompt','waiting_approval',1,1);
    """)
    conn.commit()
    conn.close()
    os.environ["DESKPET_ASSISTANT_HUB_DB"] = str(old_db)
    from app.config import config as _cfg
    _cfg.data_dir = TMP / "appdata" / "data"
    _cfg.db_path = _cfg.data_dir / "deskpet.db"
    from app import settings_store
    from app.assistant import acp_client as acp_mod
    from app.assistant import hub_bridge, lead

    old_pending = hub_bridge.list_pending_approvals()
    old_events = hub_bridge.fetch_events_after(0, 50)
    ck("E1_hub_bridge_old_schema_without_new_columns",
       len(old_pending) == 1 and old_pending[0].get("task_id") == "old_task"
       and old_pending[0].get("model") == "" and old_pending[0].get("reasoning_effort") == ""
       and old_events == [],
       old_pending)
    old_hub = hubm.Hub(old_db)
    old_task = old_hub.get_task("old_task").get("task") or {}
    old_conn = sqlite3.connect(str(old_db))
    old_cols = {r[1] for r in old_conn.execute("PRAGMA table_info(tasks)").fetchall()}
    old_conn.close()
    ck("E2_hub_init_migrates_old_tasks_table",
       {"model", "reasoning_effort"}.issubset(old_cols)
       and old_task.get("model") == "" and old_task.get("reasoning_effort") == "",
       {"cols": sorted(old_cols & {"model", "reasoning_effort"}), "task": old_task.get("model")})
    os.environ["DESKPET_ASSISTANT_HUB_DB"] = str(HUB_DB)

    # ---------- F. 桌宠设置 / lead / ACP / runtime MCP 配置 ----------
    for k, v in {
        "assistant.lead": "workbuddy",
        "assistant.lead_workbuddy_model": "deepseek-v4-pro", "assistant.lead_workbuddy_effort": "high",
        "assistant.lead_doubao_model": "seed-2-2-preview", "assistant.lead_doubao_effort": "low",
        "assistant.workbuddy_model": "glm-5.4", "assistant.workbuddy_effort": "medium",
        "assistant.qoder_cn_model": "DeepSeek-V4-Pro", "assistant.qoder_cn_effort": "xhigh",
        "assistant.doubao_model": "9", "assistant.doubao_effort": "low",
    }.items():
        settings_store.set(k, v)
    ck("F1_lead_model_effort_reads_per_lead_settings",
       lead.lead_model() == "deepseek-v4-pro" and lead.lead_effort() == "high"
       and lead.lead_model("doubao") == "seed-2-2-preview" and lead.lead_effort("doubao") == "low",
       {"wb": [lead.lead_model("workbuddy"), lead.lead_effort("workbuddy")],
        "db": [lead.lead_model("doubao"), lead.lead_effort("doubao")]})
    pdef = lead.platform_model_defaults()
    ck("F2_platform_defaults_read",
       pdef["workbuddy"] == {"model": "glm-5.4", "effort": "medium"}
       and pdef["qoder_cn"] == {"model": "DeepSeek-V4-Pro", "effort": "xhigh"}
       and pdef["doubao"] == {"model": "9", "effort": "low"}
       and pdef["xiaohuanxiong"] == {"model": "", "effort": ""},
       pdef)

    servers, names = lead.acp_mcp_servers()
    env_map = {e["name"]: e["value"] for e in servers[0]["env"]}
    ck("F3_acp_mcp_servers_inject_sub_defaults_override_stale",
       env_map.get("WORKBENCH_HUB_DEFAULT_MODEL_WORKBUDDY") == "glm-5.4"
       and env_map.get("WORKBENCH_HUB_DEFAULT_EFFORT_WORKBUDDY") == "medium"
       and env_map.get("WORKBENCH_HUB_DEFAULT_MODEL_QODER_CN") == "DeepSeek-V4-Pro"
       and env_map.get("WORKBENCH_HUB_DEFAULT_MODEL_DOUBAO") == "9"
       and env_map.get("WORKBENCH_HUB_DB") == str(HUB_DB),
       {k: v for k, v in env_map.items() if k.startswith("WORKBENCH_HUB_DEFAULT")})

    rt = lead.runtime_mcp_config_path()
    rt_data = json.loads(rt.read_text(encoding="utf-8"))
    rt_env = rt_data["mcpServers"]["workbench_hub"]["env"]
    ck("F4_workbuddy_runtime_mcp_config_has_defaults",
       rt != HUB_CFG and rt.exists()
       and rt_env.get("WORKBENCH_HUB_DEFAULT_MODEL_WORKBUDDY") == "glm-5.4"
       and rt_env.get("WORKBENCH_HUB_DEFAULT_MODEL_QODER_CN") == "DeepSeek-V4-Pro"
       and rt_env.get("WORKBENCH_HUB_DB") == str(HUB_DB),
       {"path": str(rt), "defaults": {k: v for k, v in rt_env.items() if k.startswith("WORKBENCH_HUB_DEFAULT")}})

    wb_lead_cmd = lead.workbuddy_lead_command("你好", "sess-wb-1")
    ck("F5_workbuddy_lead_command_has_model_effort_and_runtime_cfg",
       _pair(wb_lead_cmd, "--model", "deepseek-v4-pro") and _pair(wb_lead_cmd, "--effort", "high")
       and _pair(wb_lead_cmd, "--resume", "sess-wb-1") and _pair(wb_lead_cmd, "--mcp-config", str(rt)),
       wb_lead_cmd[:18])

    c1 = acp_mod.AcpClient("doubao.exe", str(TMP), model="seed-2-2-preview", effort="low")
    c0 = acp_mod.AcpClient("doubao.exe", str(TMP))
    ck("F6_acp_serve_command_has_model_effort",
       c1.serve_command() == ["doubao.exe", "acp", "serve", "--model", "seed-2-2-preview", "--effort", "low"]
       and c0.serve_command() == ["doubao.exe", "acp", "serve"],
       {"with": c1.serve_command(), "without": c0.serve_command()})

    captured: dict = {}

    class FakeAcp:
        def __init__(self, exe, cwd, timeout_s=240, allowed_tool_names=("workbench_hub",), **kw):
            captured.update({"exe": exe, "model": kw.get("model", ""), "effort": kw.get("effort", "")})
            self.agent_info = {"name": "fake"}
            self.kw = kw

        def start(self): pass
        def initialize(self): return {}
        def load_session(self, sid, servers): return sid
        def new_session(self, servers): return "sid-p7"
        def prompt(self, sid, text):
            return {"reply": "fake ok", "stop_reason": "end_turn", "tools": [], "permission_events": []}
        def tail_stderr(self): return ""
        def close(self): pass

    orig_acp = acp_mod.AcpClient
    try:
        acp_mod.AcpClient = FakeAcp
        r_db_lead = lead._run_doubao("你好", LEAD_WS, "")
        ck("F7_doubao_lead_passes_model_effort_to_acp_client",
           captured.get("model") == "seed-2-2-preview" and captured.get("effort") == "low"
           and r_db_lead.get("lead_model") == "seed-2-2-preview" and r_db_lead.get("lead_effort") == "low",
           {"captured": captured, "res": {k: r_db_lead.get(k) for k in ("lead_model", "lead_effort", "reply")}})
    finally:
        acp_mod.AcpClient = orig_acp
        acp_mod = acp_mod

    # ---------- G. API / 设置 schema / 前端静态检查 ----------
    from fastapi.testclient import TestClient
    from app.main import app as fastapi_app
    client = TestClient(fastapi_app, client=("127.0.0.1", 45001))
    schema_resp = client.get("/api/settings")
    schema = schema_resp.json()
    items = {}
    for g in schema.get("groups") or []:
        for it in g.get("items") or []:
            items[it["key"]] = it
    want_keys = ["assistant.lead_workbuddy_model", "assistant.lead_workbuddy_effort",
                 "assistant.lead_doubao_model", "assistant.lead_doubao_effort",
                 "assistant.workbuddy_model", "assistant.workbuddy_effort",
                 "assistant.qoder_cn_model", "assistant.qoder_cn_effort",
                 "assistant.doubao_model", "assistant.doubao_effort"]
    vals = (schema.get("values") or {})
    model_opts = [o[0] for o in (items.get("assistant.qoder_cn_model", {}).get("options") or [])]
    ck("G1_settings_schema_has_new_items_and_custom_option",
       schema_resp.status_code == 200 and all(k in items for k in want_keys)
       and "__custom__" in model_opts
       and items["assistant.qoder_cn_model"].get("allow_custom") is True
       and vals.get("assistant.lead_workbuddy_model") == "deepseek-v4-pro"
       and vals.get("assistant.qoder_cn_effort") == "xhigh",
       {"missing": [k for k in want_keys if k not in items],
        "qoder_model_opts": model_opts[:5] + model_opts[-3:],
        "values": {k: vals.get(k) for k in want_keys[:5]}})

    models_resp = client.get("/api/assistant/models?platform=doubao")
    mj = models_resp.json()
    ck("G2_api_assistant_models",
       models_resp.status_code == 200 and mj.get("ok") is True
       and "doubao" in (mj.get("platforms") or {})
       and len(mj["platforms"]["doubao"].get("models") or []) > 0
       and (mj.get("configured") or {}).get("qoder_cn", {}).get("model") == "DeepSeek-V4-Pro",
       {"status": models_resp.status_code, "n": len((mj.get("platforms") or {}).get("doubao", {}).get("models") or []),
        "source": (mj.get("platforms") or {}).get("doubao", {}).get("source")})

    js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
    ck("G3_frontend_has_model_tag_custom_and_lead_fields",
       "asstModelTag" in js and "allow_custom" in js and "自定义模型 ID" in js
       and "lead_model" in js and "reasoning_effort" in js
       and 'doubao: "豆包"' in js and "总管在线" in js,
       {"len": len(js)})

    status_resp = client.get("/api/assistant/status?session_id=p7-sess")
    st = status_resp.json()
    pend_ids = {a["task_id"]: a for a in st.get("pending_approvals") or []}
    ck("G4_status_exposes_models_and_pending_model_fields",
       st.get("lead_model") == "deepseek-v4-pro" and st.get("lead_effort") == "high"
       and (st.get("platform_models") or {}).get("qoder_cn", {}).get("model") == "DeepSeek-V4-Pro"
       and pend_ids.get(t_hi["task_id"], {}).get("model") == "GLM-5.4"
       and pend_ids.get(t_hi["task_id"], {}).get("reasoning_effort") == "max",
       {"lead": [st.get("lead_model"), st.get("lead_effort")],
        "pending": pend_ids.get(t_hi["task_id"])})

    # ---------- H. 实时 CLI 模型目录（可用则 cli，不可用应回退内置候选） ----------
    hubm._MODEL_CATALOG_CACHE.clear()
    live = hubm.get_model_catalog(refresh=True)
    live_ok = True
    for p in ("workbuddy", "qoder_cn", "doubao"):
        item = live["platforms"].get(p) or {}
        if not item.get("models") or item.get("source") not in ("cli", "fallback"):
            live_ok = False
    ck("H1_live_model_catalog_all_platforms_nonempty",
       live.get("ok") is True and live_ok and live["platforms"]["xiaohuanxiong"]["supports_model"] is False,
       {p: {"n": len(v.get("models") or []), "source": v.get("source"), "efforts": v.get("efforts")}
        for p, v in live["platforms"].items()})

    # ---------- I. 可选真实 CLI 透传（--real） ----------
    if args.real:
        real_info: dict = {}
        os.environ["WORKBENCH_HUB_MODE"] = "real"
        os.environ["WORKBENCH_HUB_TASK_TIMEOUT_S"] = "120"
        for k in ("WORKBENCH_HUB_DEFAULT_MODEL_WORKBUDDY", "WORKBENCH_HUB_DEFAULT_EFFORT_WORKBUDDY",
                  "WORKBENCH_HUB_DEFAULT_MODEL_QODER_CN", "WORKBENCH_HUB_DEFAULT_EFFORT_QODER_CN",
                  "WORKBENCH_HUB_DEFAULT_MODEL_DOUBAO", "WORKBENCH_HUB_DEFAULT_EFFORT_DOUBAO"):
            os.environ.pop(k, None)
        try:
            real_db = TMP / "hub-real.sqlite3"
            rhub = hubm.Hub(real_db)
            t0 = time.time()
            rq = rhub.dispatch_task("qoder_cn", "只回复这四个字：K313_OK", session="new",
                                    model="DeepSeek-V4-Pro", reasoning_effort="low")
            tq = (rhub.wait_task(rq["task_id"], 120).get("task") or {})
            qres = _result_obj(tq)
            qok = tq.get("status") == "done"
            real_info["qoder"] = {
                "task_id": rq["task_id"], "status": tq.get("status"),
                "model": tq.get("model"), "effort": tq.get("reasoning_effort"),
                "reply": str(qres.get("reply") or "")[:160], "error": str(tq.get("error") or "")[:200],
                "elapsed_s": round(time.time() - t0, 1),
            }
            ck("I1_real_qoder_model_effort_done",
               qok and tq.get("model") == "DeepSeek-V4-Pro" and tq.get("reasoning_effort") == "low"
               and qres.get("model") == "DeepSeek-V4-Pro",
               real_info["qoder"])

            t0 = time.time()
            rd = rhub.dispatch_task("doubao", "只回复这四个字：K313_OK", session="new",
                                    model="seed-2-2-preview", reasoning_effort="low")
            td = (rhub.wait_task(rd["task_id"], 120).get("task") or {})
            dres = _result_obj(td)
            dok = td.get("status") == "done"
            real_info["doubao"] = {
                "task_id": rd["task_id"], "status": td.get("status"),
                "model": td.get("model"), "effort": td.get("reasoning_effort"),
                "reply": str(dres.get("reply") or "")[:160], "error": str(td.get("error") or "")[:200],
                "elapsed_s": round(time.time() - t0, 1),
            }
            ck("I2_real_doubao_model_effort_done",
               dok and td.get("model") == "seed-2-2-preview" and td.get("reasoning_effort") == "low"
               and dres.get("model") == "seed-2-2-preview",
               real_info["doubao"])

            # I3：真实豆包 ACP 总管带 --model/--effort 启动（验证 acp serve 接受参数并回复）
            settings_store.set("assistant.enabled", "1")
            settings_store.set("assistant.lead", "doubao")
            settings_store.set("assistant.lead_doubao_model", "seed-2-2-preview")
            settings_store.set("assistant.lead_doubao_effort", "low")
            settings_store.set("assistant.timeout_s", "90")
            t0 = time.time()
            lead_res = lead.generate_reply("p7-real-lead", "只回复这四个字：K313_OK。不要调用任何工具。") or {}
            lead_reply = str(lead_res.get("reply") or "")
            real_info["lead_doubao_acp"] = {
                "reply": lead_reply[:200], "elapsed_s": round(time.time() - t0, 1),
                "configured_model": "seed-2-2-preview", "configured_effort": "low",
                "source": lead_res.get("source", ""),
            }
            ck("I3_real_doubao_acp_lead_model_effort",
               "K313_OK" in lead_reply and lead_res.get("source") == "assistant_lead",
               real_info["lead_doubao_acp"])
        finally:
            os.environ["WORKBENCH_HUB_MODE"] = "mock"
        extra["real"] = real_info

    passed = sum(1 for r in RESULTS if r["ok"])
    failed = len(RESULTS) - passed
    out = {
        "tag": args.tag, "at": _dt.datetime.now().isoformat(timespec="seconds"),
        "real": bool(args.real), "total": len(RESULTS), "passed": passed, "failed": failed,
        "results": RESULTS, **extra,
    }
    suffix = "_real" if args.real and not args.tag.endswith("_real") else ""
    out_path = ROOT / "eval" / "assistant_hub" / f"p7_models_verification_{args.tag}{suffix}.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n=== P7 {passed}/{len(RESULTS)} PASS, {failed} FAIL -> {out_path} ===")
    for _h in (hub, old_hub, locals().get("rhub")):
        if _h is None:
            continue
        try:
            _h.conn.close()
        except Exception:
            pass
    try:
        rt.unlink(missing_ok=True)
    except Exception:
        pass
    shutil.rmtree(TMP, ignore_errors=True)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())