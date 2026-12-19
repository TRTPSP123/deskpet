"""K307 小浣熊 Web 桥接（P4）：Playwright 驱动专用 Edge profile 操作 xiaohuanxiong.com 工作台。

为什么走 Web：小浣熊没有公开外部任务 API；桌面安装包内置的 box-agent-acp 需独立 API Key，
且不能挪用桌面登录态。因此用 Playwright 专用持久 profile（默认 F:\\AITools\\playwright-profiles\\xiaohuanxiong）
打开网页版，访客模式即可派任务；需要同步历史时用户可在这个 profile 里手动登录。

能力边界（v1.1）：
- 文本任务：首页 ProseMirror 编辑器输入并点击发送按钮，等待会话页助手消息出现“复制回复/重新生成”动作条后取正文。
- 续写：按 remote_session_id（会话 URL 中的 UUID）打开原会话继续输入，实现 resume_task。
- 附件：通过编辑器隐藏的 input[type=file]（multiple）直接上传本地文件，等附件回显后再输入并发送；单任务最多 5 个、总大小 ≤80MB（小浣熊页面限制）。Hub 仍会把文件路径附在 prompt 文本末尾。
- 取消：Hub 传入 threading.Event，轮询循环发现取消后关闭浏览器并返回 cancelled。

环境变量：
  WORKBENCH_HUB_XHX_PROFILE      专用 profile 目录（默认 F:\\AITools\\playwright-profiles\\xiaohuanxiong）
  WORKBENCH_HUB_XHX_HEADLESS     默认 1；设 0 显示浏览器窗口（首次手动登录/排障用）
  WORKBENCH_HUB_XHX_CHANNEL      默认 msedge
  WORKBENCH_HUB_XHX_HOME         默认 https://xiaohuanxiong.com/work/home（自动化测试可指向本地桩页）
  WORKBENCH_HUB_XHX_PYTHON       外部 Python 解释器路径（带 playwright）；打包版 DeskPet 不含 playwright 时用它跑子进程桥接
  WORKBENCH_HUB_XHX_USE_SUBPROCESS 设 1 强制 Hub 用外部 Python 子进程模式（测试/排障用）
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

DEFAULT_PROFILE = Path(os.environ.get("WORKBENCH_HUB_XHX_PROFILE", r"F:\AITools\playwright-profiles\xiaohuanxiong"))
DEFAULT_HOME = "https://xiaohuanxiong.com/work/home"
DEFAULT_RUNTIME_PYTHON = r"F:\AITools\playwright-runtime\Scripts\python.exe"
MAX_FILES = 5
MAX_TOTAL_BYTES = 80 * 1024 * 1024


def chat_url_for(sid: str) -> str:
    """按当前 home 地址推导同源会话 URL（默认真实站点；测试可指向本地桩）。"""
    base = home_url()
    if base.endswith("/work/home"):
        return base[: -len("/work/home")] + f"/work/chat/{sid}"
    return base.rstrip("/") + f"/chat/{sid}"

_THREAD_LOCK = threading.Lock()
_LOCK_NAME = ".bridge.lock"


def profile_dir() -> Path:
    return Path(os.environ.get("WORKBENCH_HUB_XHX_PROFILE", str(DEFAULT_PROFILE)))


def home_url() -> str:
    return os.environ.get("WORKBENCH_HUB_XHX_HOME", DEFAULT_HOME).rstrip("/")


def headless() -> bool:
    return os.environ.get("WORKBENCH_HUB_XHX_HEADLESS", "1").strip() not in ("0", "false", "False", "no")


def channel() -> str:
    return os.environ.get("WORKBENCH_HUB_XHX_CHANNEL", "msedge")


def _edge_exists(ch: str) -> bool:
    if ch != "msedge":
        return True
    cands = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ]
    return any(Path(p).exists() for p in cands)


def bridge_python() -> str:
    """返回可用于子进程桥接的 Python 解释器（带 playwright）；没有则返回空串。"""
    env_py = os.environ.get("WORKBENCH_HUB_XHX_PYTHON", "").strip()
    cands = [env_py] if env_py else []
    cands.append(DEFAULT_RUNTIME_PYTHON)
    for c in cands:
        if c and Path(c).exists():
            return c
    return ""


def use_subprocess() -> bool:
    """Hub 是否应走外部 Python 子进程执行 Web 桥接。

    - 打包态（sys.frozen）默认走子进程，避免要求 PyInstaller 内置 playwright；
    - 开发态若本进程缺 playwright 且配置了外部解释器，也走子进程；
    - 环境变量 WORKBENCH_HUB_XHX_USE_SUBPROCESS=1 可强制走子进程（测试/排障）。
    """
    py = bridge_python()
    if not py:
        return False
    if os.environ.get("WORKBENCH_HUB_XHX_USE_SUBPROCESS", "").strip().lower() in ("1", "true", "yes", "on"):
        return True
    if getattr(sys, "frozen", False):
        return True
    try:
        return importlib.util.find_spec("playwright") is None
    except Exception:
        return True


def check_available() -> dict:
    """不启动浏览器的轻量可用性检查（给 Hub list_workbenches/dispatch 用；本进程内检查）。"""
    missing: list[str] = []
    pw = False
    try:
        pw = importlib.util.find_spec("playwright") is not None
    except Exception:
        pw = False
    if not pw:
        msg = "Python 包 playwright 未安装"
        if getattr(sys, "frozen", False) and not bridge_python():
            msg += "（打包环境请设置 WORKBENCH_HUB_XHX_PYTHON 指向带 playwright 的 Python）"
        missing.append(msg)
    ch = channel()
    if not _edge_exists(ch):
        missing.append(f"浏览器不存在: {ch}")
    prof = profile_dir()
    try:
        prof.mkdir(parents=True, exist_ok=True)
        probe = prof / ".write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except Exception as exc:  # noqa: BLE001
        missing.append(f"profile 目录不可写: {type(exc).__name__}: {exc}")
    return {"ok": not missing, "missing": missing, "profile": str(prof), "headless": headless(),
            "note": "Playwright Web 桥接（专用 Edge profile；访客模式可用；支持附件≤5个/80MB）"}


def check_external_available(py: str | None = None) -> dict:
    """用外部 Python 解释器跑 `--check` 验证它带 playwright 且能访问 profile/Edge。"""
    py = (py or bridge_python() or "").strip()
    if not py or not Path(py).exists():
        return {"ok": False, "missing": ["外部 Python 解释器不存在（WORKBENCH_HUB_XHX_PYTHON）"], "python": py}
    script = Path(__file__).resolve()
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["WORKBENCH_HUB_XHX_USE_SUBPROCESS"] = "0"
    try:
        p = subprocess.run([py, str(script), "--check"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=30, env=env)
        raw = (p.stdout or "").strip()
        data = json.loads(raw) if raw.startswith("{") else {}
        if not isinstance(data, dict) or not data:
            # 兼容前面混有日志：取最后一个 JSON 对象块
            m = re.search(r"\{[\s\S]*\}\s*$", raw)
            data = json.loads(m.group(0)) if m else {}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "missing": [f"外部 Python 检查失败: {type(exc).__name__}: {exc}"], "python": py}
    if p.returncode != 0 and not data:
        data = {"ok": False, "missing": [f"外部 Python 退出码 {p.returncode}: {(p.stderr or '')[:300]}"]}
    data["via"] = "subprocess"
    data["python"] = py
    if data.get("ok"):
        data["note"] = "Playwright Web 桥接（外部 Python 子进程；专用 Edge profile；访客模式可用；支持附件≤5个/80MB）"
    return data


class _ProfileFileLock:
    """跨进程 profile 互斥：同一个 Edge user-data-dir 不能同时被两个实例打开。"""

    def __init__(self, directory: Path, deadline: float):
        self.path = directory / _LOCK_NAME
        self.deadline = deadline
        self.fd = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        while True:
            try:
                self.fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(self.fd, f"pid={os.getpid()} at={time.time():.0f}".encode())
                return self
            except FileExistsError:
                try:
                    if time.time() - self.path.stat().st_mtime > 900:
                        self.path.unlink(missing_ok=True)
                        continue
                except OSError:
                    pass
                if time.time() > self.deadline:
                    raise TimeoutError("XHX_PROFILE_LOCK_TIMEOUT: 专用浏览器 profile 被另一个任务占用")
                time.sleep(0.4)

    def __exit__(self, *exc):
        try:
            if self.fd is not None:
                os.close(self.fd)
        except Exception:
            pass
        try:
            self.path.unlink(missing_ok=True)
        except Exception:
            pass
        return False


_READ_MSGS_JS = r"""
() => {
  const msgs = Array.from(document.querySelectorAll('.conversation-message'))
    .filter(e => String(e.className || '').includes('justify-start'));
  return msgs.map(e => {
    const md = e.querySelector('.markdown-body');
    const raw = md ? (md.innerText || '') : (e.innerText || '');
    const done = !!e.querySelector('button[aria-label="复制回复"], button[aria-label="重新生成"]');
    return { text: (raw || '').trim(), done: done };
  });
}
"""


def _chat_id_from_url(url: str) -> str:
    m = re.search(r"/work/chat/([0-9a-fA-F-]{8,})", url or "")
    return m.group(1) if m else ""


def _normalize_prompt(prompt: str) -> str:
    # 编辑器里回车会直接发送，因此把换行折叠成空格，避免半句话提前发出
    return re.sub(r"\s*\n+\s*", " ", (prompt or "").strip())


_COMPOSER_TEXT_JS = r"""
() => {
  const c = document.querySelector('[data-chat-composer="true"]');
  return c ? (c.innerText || '') : ((document.querySelector('.ProseMirror') || {}).innerText || '');
}
"""


class _TaskAbort(Exception):
    """内部提前结束（如附件上传失败）；res 已写好错误字段，外层不再覆盖。"""


def validate_files(files: list[str] | None) -> tuple[list[Path], str]:
    """校验附件列表：存在、是普通文件、≤5 个、总大小 ≤80MB（小浣熊页面限制）。"""
    raw = [str(f).strip() for f in (files or []) if str(f).strip()]
    if not raw:
        return [], ""
    if len(raw) > MAX_FILES:
        return [], f"TOO_MANY_FILES: 小浣熊单任务最多上传 {MAX_FILES} 个附件，当前 {len(raw)} 个"
    out: list[Path] = []
    total = 0
    for s in raw:
        p = Path(s).expanduser()
        if not p.is_absolute():
            p = (Path.cwd() / p)
        if not p.exists() or not p.is_file():
            return [], f"FILE_NOT_FOUND: 附件不存在或不是普通文件：{s}"
        try:
            total += p.stat().st_size
        except OSError as exc:
            return [], f"FILE_UNREADABLE: {s} ({type(exc).__name__}: {exc})"
        out.append(p.resolve())
    if total > MAX_TOTAL_BYTES:
        return [], (f"FILES_TOO_LARGE: 附件总大小 {total / 1048576:.1f}MB 超过小浣熊 80MB 限制")
    return out, ""


def _attach_files(page, file_paths: list[Path], timeout_s: float,
                  cancel_event: threading.Event | None) -> tuple[bool, str]:
    """通过编辑器隐藏的 input[type=file] 上传附件，等编辑器里出现文件名回显。"""
    try:
        inp = page.locator("input[type=file]").first
        inp.wait_for(state="attached", timeout=10000)
        inp.set_input_files([str(p) for p in file_paths])
    except Exception as exc:  # noqa: BLE001
        return False, f"UPLOAD_FAILED: {type(exc).__name__}: {exc}"[:800]
    keys = [p.name[:20] for p in file_paths]
    wait_s = min(90.0, max(20.0, float(timeout_s)))
    deadline = time.time() + wait_s
    while time.time() < deadline:
        if cancel_event is not None and cancel_event.is_set():
            return False, "CANCELLED_BY_HUB"
        try:
            txt = page.evaluate(_COMPOSER_TEXT_JS) or ""
        except Exception:
            txt = ""
        if all(k in txt for k in keys):
            return True, ""
        page.wait_for_timeout(400)
    return False, f"UPLOAD_TIMEOUT: 附件在 {int(wait_s)}s 内未完成上传（{', '.join(p.name for p in file_paths)}）"


def _goto_with_retry(page, url: str, timeout_ms: int = 30000, attempts: int = 3) -> None:
    """真实站点偶发返回 HTTP 错误页/短暂不可达时重试导航，避免单次抖动直接把任务判失败。"""
    last_exc = None
    for i in range(max(1, attempts)):
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            return
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if i + 1 < attempts:
                try:
                    page.wait_for_timeout(1500 + i * 1500)
                except Exception:
                    time.sleep(1.5 + i * 1.5)
    if last_exc is not None:
        raise last_exc


def run_task(prompt: str, timeout_s: float = 180.0, resume_session_id: str = "",
             cancel_event: threading.Event | None = None, screenshot_dir: str | None = None,
             files: list[str] | None = None) -> dict:
    """打开专用 profile 的小浣熊工作台，上传附件（可选）、输入 prompt 并等待助手回复。

    返回 dict：{ok, reply, chat_url, remote_session_id, timed_out, cancelled, error, elapsed_s
               [, screenshot][, attached_files]}
    不抛业务异常（启动失败/超时/取消/附件校验失败都折成返回字段），方便 Hub 统一回写。
    """
    t0 = time.time()
    prof = profile_dir()
    deadline = t0 + max(10.0, float(timeout_s) + 30.0)
    text = _normalize_prompt(prompt)
    res: dict = {"ok": False, "reply": "", "chat_url": "", "remote_session_id": "", "timed_out": False,
                 "cancelled": False, "login_required": False, "error": "", "elapsed_s": 0.0, "mode": "web",
                 "profile": str(prof), "attached_files": 0}
    if not text:
        res["error"] = "EMPTY_PROMPT"
        return res
    file_paths, ferr = validate_files(files)
    if ferr:
        res["error"] = ferr
        res["elapsed_s"] = round(time.time() - t0, 1)
        return res
    res["attached_files"] = len(file_paths)
    from playwright.sync_api import sync_playwright  # 延迟导入：未安装时由 check_available 报缺失

    with _THREAD_LOCK:
        try:
            with _ProfileFileLock(prof, deadline):
                with sync_playwright() as pw:
                    ctx = pw.chromium.launch_persistent_context(
                        str(prof), channel=channel(), headless=headless(),
                        viewport={"width": 1280, "height": 900}, args=["--no-first-run", "--no-default-browser-check"])
                    try:
                        page = ctx.pages[0] if ctx.pages else ctx.new_page()
                        page.set_default_timeout(20000)
                        start_url = chat_url_for(resume_session_id) if resume_session_id else home_url()
                        _goto_with_retry(page, start_url, timeout_ms=30000)
                        page.wait_for_selector(".ProseMirror", state="visible", timeout=25000)
                        page.wait_for_timeout(800 if not resume_session_id else 1500)
                        editor = page.locator(".ProseMirror").first
                        editor.click()
                        page.wait_for_timeout(200)
                        page.keyboard.press("Control+A")
                        page.keyboard.press("Backspace")
                        page.wait_for_timeout(150)
                        if file_paths:
                            up_ok, up_err = _attach_files(page, file_paths, timeout_s, cancel_event)
                            if not up_ok:
                                if up_err == "CANCELLED_BY_HUB":
                                    res["cancelled"] = True
                                    res["error"] = "CANCELLED_BY_HUB"
                                else:
                                    res["error"] = up_err
                                raise _TaskAbort()
                        page.keyboard.type(text, delay=8)
                        page.wait_for_timeout(450)
                        before = page.evaluate(_READ_MSGS_JS) or []
                        # 点发送按钮（比回车更稳：部分草稿恢复状态下回车只换行不发送）
                        send_btn = page.locator("button:has(svg.lucide-arrow-up)").first
                        sent = False
                        try:
                            send_btn.wait_for(state="visible", timeout=6000)
                            for _ in range(15):
                                if send_btn.is_enabled():
                                    break
                                page.wait_for_timeout(200)
                            if send_btn.is_enabled():
                                send_btn.click()
                                sent = True
                        except Exception:
                            sent = False
                        if not sent:
                            editor.click()
                            page.keyboard.press("Enter")
                        page.wait_for_timeout(400)
                        res["chat_url"] = page.url if "/work/chat/" in page.url else ""
                        res["remote_session_id"] = _chat_id_from_url(res["chat_url"])
                        # 等页面跳到会话页（或已在原会话里出现新助手消息）
                        poll_deadline = time.time() + float(timeout_s)
                        last = None
                        prev_text = None
                        while time.time() < poll_deadline:
                            if cancel_event is not None and cancel_event.is_set():
                                res["cancelled"] = True
                                res["error"] = "CANCELLED_BY_HUB"
                                break
                            try:
                                msgs = page.evaluate(_READ_MSGS_JS) or []
                            except Exception:
                                msgs = []
                            try:
                                body_txt = page.evaluate("() => (document.body && document.body.innerText) || ''") or ""
                            except Exception:
                                body_txt = ""
                            if "对话次数超限" in body_txt or "请登录后继续" in body_txt:
                                res["login_required"] = True
                                res["error"] = ("LOGIN_REQUIRED: 小浣熊网页提示“对话次数超限，请登录后继续使用”；"
                                                "请在专用 profile 登录：python scripts/xiaohuanxiong_web_bridge.py --login")
                                break
                            cur_url = page.url or ""
                            if "/work/chat/" in cur_url:
                                res["chat_url"] = cur_url
                                res["remote_session_id"] = _chat_id_from_url(cur_url) or res["remote_session_id"]
                            if len(msgs) > len(before):
                                last = msgs[-1]
                                if last.get("done") and last.get("text") and "正在生成" not in last.get("text", ""):
                                    # 完成动作条出现后再短暂确认一次文本稳定（防止末字还在流式补全）
                                    if last.get("text") == prev_text:
                                        break
                                    prev_text = last.get("text")
                                else:
                                    prev_text = None
                            page.wait_for_timeout(500)
                        else:
                            res["timed_out"] = True
                        if res["cancelled"]:
                            pass
                        elif res.get("login_required"):
                            pass
                        elif res["timed_out"]:
                            res["error"] = f"TIMEOUT: 小浣熊网页在 {int(timeout_s)}s 内未完成回复（chat_url={res.get('chat_url','')}）"
                        elif last and last.get("done") and last.get("text"):
                            res["ok"] = True
                            res["reply"] = last.get("text", "")[:12000]
                        else:
                            res["error"] = "NO_REPLY: 未检测到小浣熊回复消息"
                        if not res["ok"] and not res["cancelled"]:
                            try:
                                sdir = Path(screenshot_dir) if screenshot_dir else prof
                                sdir.mkdir(parents=True, exist_ok=True)
                                shot = sdir / f"xhx_web_last_error_{int(time.time())}.png"
                                page.screenshot(path=str(shot), full_page=False)
                                res["screenshot"] = str(shot)
                            except Exception:
                                pass
                    finally:
                        try:
                            ctx.close()
                        except Exception:
                            pass
        except _TaskAbort:
            pass
        except Exception as exc:  # noqa: BLE001
            res["error"] = f"{type(exc).__name__}: {exc}"[:800]
    res["elapsed_s"] = round(time.time() - t0, 1)
    return res


def main(argv=None) -> int:
    import argparse
    import json
    ap = argparse.ArgumentParser(description="小浣熊 Web 桥接（Playwright 专用 profile）")
    ap.add_argument("--check", action="store_true", help="只做轻量可用性检查（不启动浏览器）")
    ap.add_argument("--probe", action="store_true", help="启动无头浏览器打开首页，检查页面可达与登录状态")
    ap.add_argument("--login", action="store_true", help="打开有头浏览器到工作台首页，供你在窗口里手动登录；关窗口结束")
    ap.add_argument("--prompt", default="", help="直接发一条文本任务并打印 JSON 结果")
    ap.add_argument("--resume", default="", help="续写已有会话 UUID")
    ap.add_argument("--file", action="append", default=[], help="要上传的本地附件（可重复，最多 5 个、总大小 ≤80MB）")
    ap.add_argument("--timeout", type=float, default=180.0)
    args = ap.parse_args(argv)

    if args.check:
        print(json.dumps(check_available(), ensure_ascii=False, indent=2))
        return 0
    if args.login or args.probe:
        from playwright.sync_api import sync_playwright
        prof = profile_dir(); prof.mkdir(parents=True, exist_ok=True)
        with sync_playwright() as pw:
            ctx = pw.chromium.launch_persistent_context(
                str(prof), channel=channel(), headless=(False if args.login else headless()),
                viewport={"width": 1280, "height": 900}, args=["--no-first-run", "--no-default-browser-check"])
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(home_url(), wait_until="domcontentloaded", timeout=30000)
            page.wait_for_selector(".ProseMirror", state="visible", timeout=25000)
            page.wait_for_timeout(1500)
            body = page.inner_text("body")
            logged_in = "注册/登录" not in body
            print(json.dumps({"ok": True, "url": page.url, "logged_in": logged_in,
                              "guest_available": "注册/登录" in body, "profile": str(prof)}, ensure_ascii=False))
            if args.login:
                print("已打开浏览器窗口；请在该窗口里完成登录（可选），然后关闭窗口结束。", flush=True)
                try:
                    ctx.pages[0].wait_for_event("close", timeout=15 * 60 * 1000)
                except Exception:
                    pass
            ctx.close()
        return 0
    if args.prompt:
        out = run_task(args.prompt, timeout_s=args.timeout, resume_session_id=args.resume, files=args.file)
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0 if out.get("ok") else 2
    ap.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())