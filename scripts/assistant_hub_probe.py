"""K301 桌宠助理·工作台接入能力探测（只读，不启动/不操控任何应用）。

用法：python scripts/assistant_hub_probe.py [--out eval/assistant_hub/workbench_probe_20261219.json]
只读检查：安装目录/可执行文件、当前运行进程、PATH 上的官方 CLI、本机监听端口可达性。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

WORKBENCHES = [
    {
        "id": "workbuddy",
        "display_name": "WorkBuddy",
        "install_path": r"D:\新建文件夹\360Safe\WorkBuddy\versions\5.13.2\WorkBuddy-app.exe",
        "process_match": "WorkBuddy-app",
        "cli_names": ["codebuddy", "cbc"],
        "official_doc": "https://www.workbuddy.ai/docs/cli/http-api",
        "official_entry": "codebuddy --serve --port 8080 --session-id <id>（HTTP: /api/v1/health, /api/v1/runs, /api/v1/jobs, /api/v1/runs/:id/cancel）；或 codebuddy -p --output-format json",
        "ingress": "official_cli_or_http_after_cli_install",
        "notes": "桌面端已安装运行；当前 PATH 未发现 codebuddy/cbc。CLI 安装、登录与本地 HTTP 密码认证待做。",
    },
    {
        "id": "doubao",
        "display_name": "豆包",
        "install_path": r"C:\Users\Zz\AppData\Local\Doubao\Application\app\Doubao.exe",
        "process_match": "Doubao",
        "cli_names": ["doubao"],
        "official_doc": "",
        "official_entry": "未找到面向外部任务派发的官方 CLI/HTTP 任务接口；本地端口仅返回 404",
        "ingress": "gui_or_browser_automation_planned",
        "notes": "桌面端已安装运行；本地 49853/53313 端口不代表任务 API。需 GUI/浏览器自动化或官方后续开放接口。",
    },
    {
        "id": "qoder_cn",
        "display_name": "Qoder CN",
        "install_path": r"F:\Qoder CN\.qoder-versions\0.6.9\Qoder CN.exe",
        "process_match": "Qoder CN",
        "cli_names": ["qodercn", "qoder"],
        "official_doc": "https://docs.qoder.cn/cli/cli-reference",
        "official_entry": "qodercn -p -o json \"<任务>\"（非交互，--permission-mode/--max-turns/--cwd 可约束；另有 --acp）",
        "ingress": "official_cli_after_install",
        "notes": "桌面端已安装运行；当前 PATH 未发现 qodercn/qoder。官方 CLI 安装（安装脚本或 npm @qodercn-ai/qoderclicn）与登录待做。",
    },
    {
        "id": "xiaohuanxiong",
        "display_name": "商汤小浣熊",
        "install_path": r"F:\商汤小浣熊\商汤小浣熊.exe",
        "process_match": "商汤小浣熊",
        "cli_names": ["xiaohuanxiong", "raccoon"],
        "official_doc": "https://www.sensetime.com/cn/products/raccoon",
        "official_entry": "未找到面向外部任务派发的官方 CLI/HTTP 任务接口；本地端口返回 404/400；内置 browser-tools MCP(57449) 属自身工具链",
        "ingress": "gui_or_browser_automation_planned",
        "notes": "桌面端已安装运行；其连接器/MCP 面向小浣熊调用外部工具，不等于可从外部给它创建任务。",
    },
]

PORTS = {
    "workbuddy": [18488, 64408, 64427, 64502, 64506],
    "doubao": [49853, 53313],
    "qoder_cn": [],
    "xiaohuanxiong": [47615, 57382, 57411, 57449],
}


def _ps_json(ps: str):
    try:
        p = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; " + ps + " | ConvertTo-Json -Compress"],
            capture_output=True, timeout=15,
        )
        out = p.stdout.decode("utf-8", "ignore").strip().lstrip("\ufeff")
        return json.loads(out) if out else []
    except Exception:
        return []


def _listening_ports():
    rows = _ps_json("Get-NetTCPConnection -State Listen | Select-Object LocalAddress,LocalPort,OwningProcess")
    if isinstance(rows, dict):
        rows = [rows]
    out = {}
    for r in rows or []:
        if r.get("LocalAddress") in ("127.0.0.1", "0.0.0.0", "::1"):
            out.setdefault(int(r.get("LocalPort", 0)), int(r.get("OwningProcess", 0)))
    return out


def _port_open(port: int) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(1.0)
    try:
        return s.connect_ex(("127.0.0.1", int(port))) == 0
    finally:
        s.close()


def probe():
    procs = _ps_json("Get-CimInstance Win32_Process | Select-Object ProcessId,Name,ExecutablePath")
    if isinstance(procs, dict):
        procs = [procs]
    ports_map = _listening_ports()
    result = {
        "kind": "WORKBENCH_CAPABILITY_PROBE",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "host": os.environ.get("COMPUTERNAME", ""),
        "read_only": True,
        "workbenches": [],
        "summary": {},
    }
    for wb in WORKBENCHES:
        exe = Path(wb["install_path"])
        matched = []
        for p in procs or []:
            nm = str(p.get("Name") or "")
            path = str(p.get("ExecutablePath") or "")
            if wb["process_match"].lower() in nm.lower() or wb["install_path"].lower() in path.lower():
                matched.append({"pid": p.get("ProcessId"), "name": nm, "path": path})
        cli = {}
        for c in wb["cli_names"]:
            cli[c] = shutil.which(c) or ""
        port_info = []
        for pt in PORTS.get(wb["id"], []):
            port_info.append({
                "port": pt, "listening": pt in ports_map,
                "owner_pid": ports_map.get(pt), "tcp_reachable": _port_open(pt),
            })
        installed = exe.exists()
        running = bool(matched)
        cli_found = any(cli.values())
        status = ("running_cli_ready" if installed and running and cli_found else
                  "installed_running_cli_not_installed" if installed and running else
                  "installed_not_running" if installed else "not_detected")
        item = {
            **{k: v for k, v in wb.items() if k not in ("install_path", "process_match")},
            "install_path": wb["install_path"], "installed": installed, "running": running,
            "matched_processes": matched, "cli_on_path": cli, "cli_found": cli_found,
            "local_ports": port_info, "status": status,
        }
        result["workbenches"].append(item)
    result["summary"] = {
        "installed": sum(1 for w in result["workbenches"] if w["installed"]),
        "running": sum(1 for w in result["workbenches"] if w["running"]),
        "cli_ready": sum(1 for w in result["workbenches"] if w["cli_found"]),
        "probe_only": True,
        "real_task_dispatch_verified": False,
        "next_step": "安装并登录 WorkBuddy CLI / Qoder CN CLI，各做一次无害 -p 任务；豆包与小浣熊走 GUI/浏览器适配器验证。",
    }
    return result


def main(argv=None):
    ap = argparse.ArgumentParser(description="探测四个 AI 工作台的本地接入能力（只读）")
    ap.add_argument("--out", default=str(ROOT / "eval" / "assistant_hub" / "workbench_probe_20261219.json"))
    a = ap.parse_args(argv)
    data = probe()
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"out": str(out), "summary": data["summary"],
                      "workbenches": [(w["id"], w["status"]) for w in data["workbenches"]]},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())