"""K319 验收：AI 工作台接入向导（独立设置面板 + 复制接入指令 + 扫码后自动启用/关闭）。

隔离环境：临时 APPDATA、临时 Hub 配置/账本/工作区、真实本地 uvicorn + Playwright(msedge headless)。
登录探测用受控替身（不消耗真实模型/不要求本机已登录），其余路径、配置生成、Hub 账本初始化、API、前端交互全部走真实实现。
覆盖：
W1 打开顶栏「AI 工作台设置」出现接入向导，只显示独立 AI 工作台面板；
W2 切到「豆包（ACP）」自动生成 Hub 配置 + 账本 + 接入指令（含扫码登录与回调命令）；
W3 点「复制接入指令」进入等待态（armed=true，提示已复制）；
W4 模拟扫码登录完成，轮询检测到登录有效后自动启用总管；
W5 点「直接关闭总管」→ 关闭后不被已登录状态反复自动启用；
W6 切回 WorkBuddy 生成对应指令（含 /login、codebuddy 入口），无 JS 报错并截图。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-setup-wizard-pw-"))
os.environ["APPDATA"] = str(TMP / "appdata")
os.environ["DESKPET_DEV"] = "1"
os.environ["DESKPET_ASSISTANT_HUB_CONFIG"] = str(TMP / "assistant" / "hub-data" / "workbench-hub.mcp.json")
os.environ["DESKPET_ASSISTANT_HUB_DB"] = str(TMP / "assistant" / "hub-data" / "hub.sqlite3")
os.environ["DESKPET_ASSISTANT_WORKSPACE"] = str(TMP / "assistant" / "hub-workspaces" / "deskpet")
os.environ["DESKPET_ASSISTANT_HUB_EXE"] = str(ROOT / "dist" / "hub" / "DeskPetHub.exe")
_WEB_LINK = TMP / "appdata" / "web"
_WEB_LINK.parent.mkdir(parents=True, exist_ok=True)
subprocess.run(["cmd", "/c", "mklink", "/J", str(_WEB_LINK), str(ROOT / "web")],
               check=True, capture_output=True, text=True)
sys.path.insert(0, str(ROOT))

RESULTS: list[dict] = []
_FAKE_LOGIN = {"ok": False, "detail": "等待扫码登录（测试替身）"}


def ck(name: str, cond: bool, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1600]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(detail)[:360] if detail != "" else ""), flush=True)


def dismiss(page) -> None:
    for _ in range(8):
        clicked = False
        for sel in ("#pickMale", "#styleSkip", "#onboardSkip", "#setupSkip", '.ob-mask [data-act="skip"]'):
            try:
                loc = page.locator(sel)
                if loc.count() and loc.first.is_visible():
                    loc.first.click(timeout=900)
                    page.wait_for_timeout(150)
                    clicked = True
            except Exception:
                pass
        if not clicked:
            page.wait_for_timeout(120)
            if page.locator(".ob-mask").count() == 0:
                break
    try:
        page.evaluate("""() => { ['genderPick','stylePick','onboard'].forEach(function(id){
            var el=document.getElementById(id); if(el) el.classList.remove('on');
            document.querySelectorAll('.ob-mask').forEach(function(el){ el.classList.add('hidden'); }); }); }""")
    except Exception:
        pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default=_dt.datetime.now().strftime("%Y%m%d_%H%M%S"))
    args = ap.parse_args()

    from app.config import config as _cfg
    _cfg.data_dir = TMP / "appdata" / "data"
    _cfg.db_path = _cfg.data_dir / "deskpet.db"
    from app import settings_store
    settings_store.set("assistant.enabled", "0")
    settings_store.set("assistant.lead", "workbuddy")
    from app.assistant import setup_wizard

    def fake_probe(which: str) -> dict:
        ok = bool(_FAKE_LOGIN["ok"])
        return {"state": "ok" if ok else "failed", "ok": ok,
                "detail": "测试替身：登录成功" if ok else _FAKE_LOGIN["detail"],
                "checked_at": time.time()}

    setup_wizard._probe_login = fake_probe  # type: ignore[assignment]
    # 测试池里不保留跨用例缓存
    setup_wizard._LOGIN_CACHE.clear()

    from app.main import app as fastapi_app
    import uvicorn
    sock = socket.socket(); sock.bind(("127.0.0.1", 0)); port = sock.getsockname()[1]; sock.close()
    cfg = uvicorn.Config(fastapi_app, host="127.0.0.1", port=port, log_level="error", access_log=False)
    srv = uvicorn.Server(cfg)
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    for _ in range(100):
        try:
            s = socket.create_connection(("127.0.0.1", port), timeout=0.2); s.close(); break
        except OSError:
            time.sleep(0.1)
    url = f"http://127.0.0.1:{port}/"
    shot_path = ROOT / "eval" / "assistant_hub" / f"k319_setup_wizard_{args.tag}.png"
    info: dict = {"url": url, "port": port, "tmp": str(TMP)}

    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="msedge", headless=True)
            ctx = browser.new_context(viewport={"width": 1280, "height": 900}, device_scale_factor=1)
            try:
                ctx.grant_permissions(["clipboard-read", "clipboard-write"])
            except Exception:
                pass
            pg = ctx.new_page()
            errs: list[str] = []
            pg.on("pageerror", lambda e: errs.append(str(e)))
            pg.goto(url, wait_until="domcontentloaded", timeout=30000)
            pg.wait_for_timeout(900)
            dismiss(pg)

            # W1：打开独立 AI 工作台设置
            pg.click("#asstCfgBtn")
            pg.wait_for_selector("#settingsPanel:not(.hidden)", timeout=5000)
            pg.wait_for_selector("#asstSetupWizard", timeout=8000)
            pg.wait_for_selector("#prefGroupAssistant", timeout=8000)
            pg.wait_for_function(
                "() => { const t=document.getElementById('asstSetupPrompt'); return t && t.value.includes('WorkBuddy 总管接入助手'); }",
                timeout=10000)
            w1 = pg.evaluate("""() => {
                const panel = document.getElementById('settingsPanel');
                const w = document.getElementById('asstSetupWizard');
                const t = document.getElementById('asstSetupPrompt');
                const chips = Array.from(document.querySelectorAll('.asst-lead-chip')).map(function(b){
                    return {lead: b.getAttribute('data-asst-lead'), on: b.classList.contains('on')};
                });
                return {assistantOnly: panel.classList.contains('assistant-only'),
                        wizardVisible: !!(w && w.offsetParent !== null),
                        groupCount: panel.querySelectorAll('#prefsRoot > .pref-group').length,
                        promptLen: t ? t.value.length : 0,
                        prompt: t ? t.value.slice(0, 420) : '',
                        chips: chips};
            }""")
            info["w1"] = w1
            ck("W1_wizard_visible_in_dedicated_settings",
               w1["assistantOnly"] and w1["wizardVisible"] and w1["groupCount"] == 1
               and w1["promptLen"] > 120 and any(c["lead"] == "workbuddy" and c["on"] for c in w1["chips"]),
               w1)

            # W2：切到豆包，自动生成 Hub 配置/账本/接入指令
            pg.click('.asst-lead-chip[data-asst-lead="doubao"]')
            pg.wait_for_function(
                "() => { const t=document.getElementById('asstSetupPrompt'); return t && t.value.includes('豆包 ACP 总管接入助手'); }",
                timeout=10000)
            cfg_path = Path(os.environ["DESKPET_ASSISTANT_HUB_CONFIG"])
            db_path = Path(os.environ["DESKPET_ASSISTANT_HUB_DB"])
            cfg_data = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.exists() else {}
            env = ((cfg_data.get("mcpServers") or {}).get("workbench_hub") or {}).get("env") or {}
            prompt_text = pg.locator("#asstSetupPrompt").input_value()
            db_info = pg.evaluate("""() => {
                const s=document.getElementById('asstSetupState');
                return {state: s ? s.textContent : '', prompt: document.getElementById('asstSetupPrompt').value};
            }""")
            info["w2"] = {"cfg": cfg_data, "state": db_info["state"],
                          "prompt_head": prompt_text[:500]}
            ck("W2_doubao_prepare_generates_config_db_prompt",
               (os.environ["DESKPET_ASSISTANT_HUB_EXE"] in str(((cfg_data.get("mcpServers") or {}).get("workbench_hub") or {}).get("command", ""))
                or Path(os.environ["DESKPET_ASSISTANT_HUB_EXE"]).name in str(((cfg_data.get("mcpServers") or {}).get("workbench_hub") or {}).get("command", "")))
               and env.get("WORKBENCH_HUB_DB") == os.environ["DESKPET_ASSISTANT_HUB_DB"]
               and env.get("WORKBENCH_HUB_MODE") == "real"
               and db_path.exists() and db_path.stat().st_size > 0
               and "豆包 ACP 总管接入助手" in prompt_text
               and "login --qr" in prompt_text and "auth status --verify" in prompt_text
               and "/api/assistant/setup/complete" in prompt_text,
               {"config_exists": cfg_path.exists(), "db_size": db_path.stat().st_size if db_path.exists() else 0,
                "env": env, "prompt": prompt_text[:260]})

            # W3：点「复制接入指令」→ armed 等待态
            pg.click("#asstSetupCopyBtn")
            pg.wait_for_function(
                "() => { const n=document.getElementById('asstSetupNotice'); return n && n.textContent.includes('已复制接入指令'); }",
                timeout=12000)
            st = pg.evaluate("""() => fetch('/api/assistant/setup?lead=doubao').then(r=>r.json())""")
            state3 = pg.evaluate("""() => ({
                notice: (document.getElementById('asstSetupNotice')||{}).textContent || '',
                state: (document.getElementById('asstSetupState')||{}).textContent || '',
                lead: document.getElementById('asstSetupPrompt').value.includes('豆包 ACP 总管接入助手')
            })""")
            info["w3"] = {"api": {k: st.get(k) for k in ("lead","armed","available","login_ok","enabled")},
                          "ui": state3}
            ck("W3_copy_arms_waiting_state",
               st.get("armed") is True and st.get("enabled") is False
               and "已复制接入指令" in state3["notice"] and state3["lead"],
               info["w3"])

            # W4：模拟扫码登录完成 → 轮询/刷新后自动启用
            _FAKE_LOGIN["ok"] = True
            pg.click("#asstSetupRefreshBtn")
            pg.wait_for_function(
                "() => { const s=document.getElementById('asstSetupState'); return s && s.textContent.indexOf('已接入') >= 0; }",
                timeout=12000)
            time.sleep(0.5)
            st4 = pg.evaluate("""() => fetch('/api/assistant/setup?lead=doubao').then(r=>r.json())""")
            settings4 = pg.evaluate("""() => fetch('/api/settings').then(r=>r.json()).then(d=>({
                enabled: d.values['assistant.enabled'], lead: d.values['assistant.lead']}))""")
            ui4 = pg.evaluate("""() => ({
                state: (document.getElementById('asstSetupState')||{}).textContent || '',
                notice: (document.getElementById('asstSetupNotice')||{}).textContent || '',
                disableBtn: !!document.getElementById('asstSetupDisableBtn'),
                switchChecked: (() => { const el = document.querySelector('#prefGroupAssistant input[type=checkbox]'); return !!(el && el.checked); })()
            })""")
            info["w4"] = {"api": {k: st4.get(k) for k in ("lead","armed","login_ok","enabled")},
                          "settings": settings4, "ui": ui4}
            ck("W4_login_detected_auto_enables_lead",
               st4.get("enabled") is True and st4.get("login_ok") is True and st4.get("armed") is False
               and settings4.get("enabled") is True and settings4.get("lead") == "doubao"
               and "已接入" in ui4["state"] and ui4["disableBtn"] and ui4["switchChecked"],
               info["w4"])

            try:
                pg.screenshot(path=str(shot_path), full_page=False)
                info["screenshot"] = str(shot_path)
            except Exception as exc:  # noqa: BLE001
                info["screenshot_error"] = f"{type(exc).__name__}: {exc}"

            # W5：直接关闭总管 → 不被已登录缓存反复自动启用
            pg.once("dialog", lambda d: d.accept())
            pg.click("#asstSetupDisableBtn")
            pg.wait_for_function(
                "() => { const n=document.getElementById('asstSetupNotice'); return n && n.textContent.includes('已关闭 AI 工作台总管'); }",
                timeout=8000)
            time.sleep(0.8)
            pg.click("#asstSetupRefreshBtn")
            time.sleep(0.8)
            st5 = pg.evaluate("""() => fetch('/api/assistant/setup?lead=doubao').then(r=>r.json())""")
            settings5 = pg.evaluate("""() => fetch('/api/settings').then(r=>r.json()).then(d=>({
                enabled: d.values['assistant.enabled'], lead: d.values['assistant.lead']}))""")
            info["w5"] = {"api": {k: st5.get(k) for k in ("armed","login_ok","enabled")}, "settings": settings5}
            ck("W5_disable_stays_off_even_after_refresh",
               st5.get("enabled") is False and st5.get("armed") is False
               and settings5.get("enabled") is False,
               info["w5"])

            # W6：切回 WorkBuddy → 对应接入指令
            pg.click('.asst-lead-chip[data-asst-lead="workbuddy"]')
            pg.wait_for_function(
                "() => { const t=document.getElementById('asstSetupPrompt'); return t && t.value.includes('WorkBuddy 总管接入助手'); }",
                timeout=10000)
            wb_prompt = pg.locator("#asstSetupPrompt").input_value()
            info["w6"] = {"prompt_head": wb_prompt[:500], "errors": errs[:5]}
            ck("W6_workbuddy_prompt_and_no_js_errors",
               "WorkBuddy 总管接入助手" in wb_prompt and "/login" in wb_prompt
               and "codebuddy" in wb_prompt and "/api/assistant/setup/complete" in wb_prompt
               and not errs,
               info["w6"])
            ctx.close()
            browser.close()
    except Exception as exc:  # noqa: BLE001
        import traceback
        ck("W0_no_unexpected_exception", False, traceback.format_exc()[-1500:])
        info["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        try:
            srv.should_exit = True
        except Exception:
            pass

    passed = sum(1 for r in RESULTS if r["ok"])
    out = {"tag": args.tag, "passed": passed, "total": len(RESULTS), "results": RESULTS, "info": info}
    out_path = ROOT / "eval" / "assistant_hub" / f"k319_setup_wizard_pw_{args.tag}.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSUMMARY {passed}/{len(RESULTS)} PASS -> {out_path}")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())