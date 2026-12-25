"""K694：AI 工作台存储位置可编辑、校验、迁移与 MCP 配置重建。

用户可以在 AI 工作台设置里把这几项改成任意可写目录（D/F 盘都行）：
- Hub MCP 配置（JSON 文件）
- Hub 账本数据库（SQLite 文件）
- 总管工作目录（目录，Hub 会以它的上一级作为各平台任务工作区根）
- Hub 脚本路径（可留空 = 自动找随包脚本）

保存时会：校验 → 必要时迁移/提示 → 写设置 → 清掉旧的 Hub 模块/环境变量缓存 → 重建 MCP 配置里的
WORKBENCH_HUB_DB / WORKBENCH_HUB_WORKSPACE → 清空总管远程会话绑定（下次对话立即开新会话用新路径）。
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from .. import settings_store
from ..config import DATA_HOME
from . import hub_bridge, lead

KEYS = {
    "hub_config": "assistant.hub_config",
    "hub_db": "assistant.hub_db",
    "workspace": "assistant.workspace",
    "hub_script": "assistant.hub_script",
}


def portable_defaults() -> dict[str, str]:
    root = DATA_HOME / "assistant"
    return {
        "hub_config": str(root / "hub-data" / "workbench-hub.mcp.json"),
        "hub_db": str(root / "hub-data" / "hub.sqlite3"),
        "workspace": str(root / "hub-workspaces" / "deskpet"),
        "hub_script": "",
    }


def _raw_current() -> dict[str, str]:
    out = {}
    for k, sk in KEYS.items():
        try:
            out[k] = str(settings_store.get(sk, "") or "").strip()
        except Exception:
            out[k] = ""
    return out


def effective() -> dict:
    return {
        "hub_config": str(lead.hub_config_path()),
        "hub_db": str(lead.hub_db_path()),
        "workspace": str(lead.workspace_path()),
        "hub_script": str(lead.hub_script_path()),
        "workspace_root": str(lead.hub_workspace_root()),
    }


def _expand(raw: str) -> str:
    s = str(raw or "").strip().strip('"').strip("'")
    if not s:
        return ""
    s = os.path.expanduser(os.path.expandvars(s))
    return s


def _is_abs_path(s: str) -> bool:
    if not s:
        return False
    if os.name == "nt":
        p = Path(s)
        return bool(p.drive) or s.startswith("\\\\")
    return s.startswith("/")


def _writable_dir(path: Path) -> tuple[bool, str]:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / f".deskpet_write_test_{os.getpid()}_{int(time.time() * 1000)}"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True, ""
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc}"


def _dir_has_content(path: Path) -> bool:
    try:
        if not path.exists() or not path.is_dir():
            return False
        for _ in path.iterdir():
            return True
    except OSError:
        pass
    return False


def validate(values: dict) -> tuple[bool, list[str], dict]:
    """校验四类路径；返回 (ok, errors, normalized)。不写设置、不改现有文件。"""
    errors: list[str] = []
    norm: dict[str, str] = {}
    for k in ("hub_config", "hub_db", "workspace", "hub_script"):
        raw = _expand(values.get(k, ""))
        if k == "hub_script" and not raw:
            norm[k] = ""
            continue
        if not raw:
            errors.append(f"{k} 不能为空")
            continue
        if not _is_abs_path(raw):
            errors.append(f"{k} 必须是完整绝对路径（例如 D:\\DeskPetData\\... 或 F:\\...）：{raw}")
            continue
        norm[k] = str(Path(raw))
    if errors:
        return False, errors, norm
    cfg = Path(norm["hub_config"])
    dbp = Path(norm["hub_db"])
    ws = Path(norm["workspace"])
    if cfg.exists() and cfg.is_dir():
        errors.append("Hub MCP 配置必须是文件路径，不能是文件夹")
    if dbp.exists() and dbp.is_dir():
        errors.append("Hub 账本数据库必须是文件路径，不能是文件夹")
    if ws.exists() and ws.is_file():
        errors.append("总管工作目录必须是文件夹，不能是文件")
    if os.path.normcase(str(cfg)) == os.path.normcase(str(dbp)):
        errors.append("Hub MCP 配置和 Hub 账本数据库不能是同一个文件")
    ok, why = _writable_dir(cfg.parent)
    if not ok:
        errors.append(f"Hub MCP 配置所在目录不可写：{why}")
    ok, why = _writable_dir(dbp.parent)
    if not ok:
        errors.append(f"Hub 账本数据库所在目录不可写：{why}")
    ok, why = _writable_dir(ws)
    if not ok:
        errors.append(f"总管工作目录不可写：{why}")
    script_raw = norm.get("hub_script", "")
    if script_raw:
        sp = Path(script_raw)
        if not sp.is_file():
            errors.append(f"Hub 脚本不存在：{sp}（可留空使用随包脚本）")
    return (len(errors) == 0), errors, norm


def migration_preview(values: dict) -> dict:
    """检查目标为空而旧目录有数据的情况，返回需要迁移/复制的清单（不执行）。"""
    cur = effective()
    norm = {k: _expand(values.get(k, "")) for k in ("hub_config", "hub_db", "workspace")}
    items = []
    try:
        old_db = Path(cur["hub_db"])
        new_db = Path(norm["hub_db"]) if norm.get("hub_db") else old_db
        if os.path.normcase(str(old_db)) != os.path.normcase(str(new_db)):
            new_empty = (not new_db.exists()) or (new_db.stat().st_size == 0)
            if old_db.exists() and old_db.stat().st_size > 0 and new_empty:
                items.append({
                    "kind": "hub_db", "from": str(old_db), "to": str(new_db),
                    "size": old_db.stat().st_size,
                    "label": "Hub 账本数据库（任务/审批/工作区记忆）",
                })
    except OSError:
        pass
    try:
        old_ws = Path(cur["workspace"])
        new_ws = Path(norm["workspace"]) if norm.get("workspace") else old_ws
        if os.path.normcase(str(old_ws)) != os.path.normcase(str(new_ws)):
            old_root = old_ws.parent
            new_root = new_ws.parent
            if _dir_has_content(old_ws) and not _dir_has_content(new_ws):
                items.append({"kind": "workspace", "from": str(old_ws), "to": str(new_ws),
                              "label": "总管工作目录"})
            for plat in ("workbuddy", "qoder_cn", "doubao", "xiaohuanxiong"):
                a = old_root / plat
                b = new_root / plat
                if _dir_has_content(a) and not _dir_has_content(b):
                    items.append({"kind": "platform_workspace", "from": str(a), "to": str(b),
                                  "label": f"{plat} 任务工作区"})
            old_boards = Path(cur["hub_db"]).parent / "boards"
            new_boards = Path(norm["hub_db"]).parent / "boards" if norm.get("hub_db") else old_boards
            if _dir_has_content(old_boards) and not _dir_has_content(new_boards):
                items.append({"kind": "boards", "from": str(old_boards), "to": str(new_boards),
                              "label": "任务总板文件"})
    except OSError:
        pass
    return {"needed": bool(items), "items": items}


def _copy_sqlite(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + f".migrate_{os.getpid()}.tmp")
    try:
        if tmp.exists():
            tmp.unlink()
        sconn = sqlite3.connect(str(src), timeout=30)
        dconn = sqlite3.connect(str(tmp), timeout=30)
        try:
            sconn.backup(dconn)
        finally:
            dconn.close()
            sconn.close()
        os.replace(tmp, dst)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def _migrate(preview: dict) -> tuple[bool, str]:
    for it in preview.get("items") or []:
        src = Path(it["from"])
        dst = Path(it["to"])
        try:
            if it["kind"] == "hub_db":
                _copy_sqlite(src, dst)
            else:
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copytree(src, dst, dirs_exist_ok=True)
        except Exception as exc:  # noqa: BLE001
            return False, f"迁移 {it.get('label', it['kind'])} 失败：{type(exc).__name__}: {exc}"
    return True, ""


def _clear_lead_sessions() -> None:
    """存储位置变了，总管远程会话里可能还挂着旧 MCP 环境；清掉绑定让下次对话开新会话。"""
    try:
        from .. import db
        conn = db.get_conn()
        conn.execute("DELETE FROM assistant_lead_sessions")
        conn.commit()
    except Exception:
        pass


def _rebuild() -> tuple[bool, dict]:
    """重建 MCP 配置（WORKBENCH_HUB_DB / WORKBENCH_HUB_WORKSPACE 写入新值）并确保新账本可打开。"""
    hub_bridge.reset_hub_module()
    hub_bridge.sync_hub_env()
    details: dict = {}
    try:
        from . import setup_wizard
        ok_cfg, cfg_detail = setup_wizard._ensure_hub_config()
        ok_db, db_detail = setup_wizard._ensure_hub_db()
        details = {"config_ok": ok_cfg, "config_detail": cfg_detail, "db_ok": ok_db, "db_detail": db_detail}
        if not (ok_cfg and ok_db):
            return False, details
    except Exception as exc:  # noqa: BLE001
        return False, {"error": f"{type(exc).__name__}: {exc}"}
    # 验证写入的 MCP 配置里 env 确实指向新路径
    try:
        cfg_path = lead.hub_config_path()
        data = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
        servers = data.get("mcpServers") or {}
        found = {}
        for name, spec in servers.items():
            if isinstance(spec, dict) and lead._is_hub_server(str(name), spec):
                env = spec.get("env") or {}
                if isinstance(env, dict):
                    found = {"db": env.get("WORKBENCH_HUB_DB", ""), "workspace": env.get("WORKBENCH_HUB_WORKSPACE", "")}
                    break
        details["mcp_env"] = found
        if found:
            if os.path.normcase(str(Path(found["db"]))) != os.path.normcase(str(lead.hub_db_path())):
                return False, {**details, "error": "MCP 配置里的 WORKBENCH_HUB_DB 与生效路径不一致"}
            if os.path.normcase(str(Path(found["workspace"]))) != os.path.normcase(str(lead.hub_workspace_root())):
                return False, {**details, "error": "MCP 配置里的 WORKBENCH_HUB_WORKSPACE 与生效路径不一致"}
    except Exception as exc:  # noqa: BLE001
        return False, {**details, "error": f"校验 MCP 配置失败：{type(exc).__name__}: {exc}"}
    return True, details


def get_state() -> dict:
    cur_raw = _raw_current()
    eff = effective()
    defaults = portable_defaults()
    out = {"ok": True, "raw": cur_raw, "effective": eff, "defaults": defaults, "keys": KEYS}
    try:
        from ..config import config as _cfg
        out["data_home"] = str(DATA_HOME)
        out["portable_dir"] = str(DATA_HOME / "assistant")
    except Exception:
        pass
    return out


def apply(payload: dict, migrate: bool = False, keep_old: bool = False) -> dict:
    """保存并让新路径真实生效。payload 可只带要改的键。
    migrate=True 先复制旧账本/工作区；keep_old=True 明确不迁移，旧数据留在原处。"""
    old_raw = _raw_current()
    raw = dict(old_raw)
    for k in ("hub_config", "hub_db", "workspace", "hub_script"):
        if k in payload and payload[k] is not None:
            raw[k] = str(payload[k]).strip()
    ok, errors, norm = validate(raw)
    if not ok:
        return {"ok": False, "error": "；".join(errors), "errors": errors, "effective": effective()}
    preview = migration_preview(norm)
    if preview.get("needed") and not migrate and not keep_old:
        return {"ok": False, "need_migration": True, "migration": preview,
                "error": "新的目标位置里还没有旧数据，而旧账本/工作区里有内容。请选择“迁移/复制旧数据”或确认不迁移。",
                "effective": effective()}
    old_eff = effective()
    migrated = None
    if preview.get("needed") and migrate:
        okm, why = _migrate(preview)
        if not okm:
            return {"ok": False, "error": why, "effective": old_eff}
        migrated = preview
    # 写入设置
    try:
        patch = {KEYS[k]: norm.get(k, "") for k in ("hub_config", "hub_db", "workspace", "hub_script")}
        settings_store.save(patch)
        # 若当前进程带着 DESKPET_ASSISTANT_* 环境变量（安装器/外壳/测试会注入），
        # 它们优先级高于设置项；保存后必须同步更新，否则界面显示新路径、实际仍读旧路径。
        for k, envk in (("hub_config", "DESKPET_ASSISTANT_HUB_CONFIG"),
                        ("hub_db", "DESKPET_ASSISTANT_HUB_DB"),
                        ("workspace", "DESKPET_ASSISTANT_WORKSPACE"),
                        ("hub_script", "DESKPET_ASSISTANT_HUB_SCRIPT")):
            if envk in os.environ:
                v = norm.get(k, "")
                if v:
                    os.environ[envk] = v
                else:
                    os.environ.pop(envk, None)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"保存设置失败：{type(exc).__name__}: {exc}", "effective": old_eff}
    okb, details = _rebuild()
    if not okb:
        # 回滚设置，保证“要么生效要么保持旧路径”（用保存前原始值，而不是解析后的默认值）
        try:
            settings_store.save({KEYS[k]: old_raw.get(k, "") for k in ("hub_config", "hub_db", "workspace", "hub_script")})
            _rebuild()
        except Exception:
            pass
        return {"ok": False, "error": "保存后重建 Hub 配置失败，已回退旧路径：" + str(details.get("error") or details),
                "details": details, "effective": effective()}
    changed = any(os.path.normcase(str(old_eff.get(k))) != os.path.normcase(str(effective().get(k)))
                  for k in ("hub_config", "hub_db", "workspace"))
    if changed:
        _clear_lead_sessions()
    note = "已保存并重建 Hub MCP 配置；新路径立即生效，总管下次对话会开新会话使用新路径。旧位置文件未删除，确认无误后可自行清理。"
    if migrate and migrated:
        note = "已把旧数据迁移到新位置并重建 Hub MCP 配置；新路径立即生效，旧位置原文件仍保留。"
    elif keep_old and preview.get("needed"):
        note = "已切换到新目录并重建 Hub MCP 配置；旧数据没有迁移，仍留在原位置。"
    return {"ok": True, "changed": changed, "migrated": migrated, "kept_old": bool(keep_old and preview.get("needed") and not migrate),
            "details": details, "effective": effective(), "raw": _raw_current(), "note": note}


def restore_defaults() -> dict:
    defaults = portable_defaults()
    return apply(defaults)


def pick_folder(initial: str = "") -> dict:
    """弹出系统文件夹选择框（仅本机桌面用）；返回所选路径。"""
    init = _expand(initial)
    if os.name == "nt":
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms;"
            "$d = New-Object System.Windows.Forms.FolderBrowserDialog;"
            "$d.Description = '选择 AI 工作台存储位置';"
            + (f"if (Test-Path -LiteralPath '{init.replace(chr(39), chr(39)*2)}') {{ $d.SelectedPath = '{init.replace(chr(39), chr(39)*2)}' }};" if init else "")
            + "$r = $d.ShowDialog(); if ($r -eq [System.Windows.Forms.DialogResult]::OK) { [Console]::OutputEncoding=[Text.Encoding]::UTF8; Write-Output $d.SelectedPath }"
        )
        try:
            proc = subprocess.run(["powershell", "-NoProfile", "-STA", "-Command", ps],
                                  capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
            path = (proc.stdout or "").strip().splitlines()[-1].strip() if (proc.stdout or "").strip() else ""
            return {"ok": True, "path": path, "cancelled": not bool(path)}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "path": "", "error": f"{type(exc).__name__}: {exc}"}
    return {"ok": False, "path": "", "error": "当前系统不支持弹出文件夹选择框，请手动填写路径"}


def open_folder(which: str = "workspace", path: str = "") -> dict:
    target = path or effective().get(which, "")
    if not target:
        return {"ok": False, "error": "没有可打开的路径"}
    p = Path(target)
    try:
        if p.suffix and p.suffix.lower() in (".json", ".sqlite3", ".db", ".sqlite"):
            p = p.parent
        p.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            os.startfile(str(p))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(p)])
        else:
            subprocess.Popen(["xdg-open", str(p)])
        return {"ok": True, "path": str(p)}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}