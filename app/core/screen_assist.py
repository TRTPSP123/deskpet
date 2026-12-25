"""K684 屏幕 / 截图 / 剪贴板助手。

口径：
- 只在用户明确说「截屏 / 识屏 / 看看屏幕 / 剪贴板...」时才读屏幕或剪贴板；不后台偷看、不轮询。
- 截图存在本机数据目录 butler/screenshots/ 下，不上传。
- 文字识别优先用 Windows 自带 OCR（WinRT，本机离线）；取不到就明确报错并保留截图路径。
- 总结/解释/翻译剪贴板或屏幕文字走现有大模型；没接模型就如实回退为原文摘录，不假装总结过。
"""
from __future__ import annotations

import ctypes
import datetime
import os
import subprocess
import tempfile
import time
from pathlib import Path

from .. import config

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

_OCR_PS1 = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$null = [Windows.Storage.Streams.IRandomAccessStream, Windows.Storage.Streams, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrResult, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Foundation, ContentType=WindowsRuntime]
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
  $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function Await($WinRtTask, $ResultType) {
  $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
  $netTask = $asTask.Invoke($null, @($WinRtTask))
  $netTask.Wait(-1) | Out-Null
  $netTask.Result
}
$path = $env:DESKPET_OCR_PATH
try {
  $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($path)) ([Windows.Storage.StorageFile])
  $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
  $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
  $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
  $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
  if ($null -eq $engine) { Write-Output "__DESKPET_OCR_ERR__:no_engine"; exit 2 }
  $result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
  foreach ($line in $result.Lines) { Write-Output $line.Text }
} catch {
  Write-Output ("__DESKPET_OCR_ERR__:" + $_.Exception.Message)
  exit 3
}
"""


# ---------- 剪贴板（ctypes，只在明确指令时调用） ----------
def _read_clipboard_raw() -> str:
    if os.name != "nt":
        raise RuntimeError("剪贴板读取只支持 Windows")
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.restype = ctypes.c_bool
    user32.GetClipboardData.argtypes = [ctypes.c_uint]
    user32.GetClipboardData.restype = ctypes.c_void_p
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = ctypes.c_bool
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.restype = ctypes.c_bool
    opened = False
    for _ in range(6):
        if user32.OpenClipboard(None):
            opened = True
            break
        time.sleep(0.05)
    if not opened:
        raise RuntimeError("剪贴板正被别的程序占用")
    try:
        h = user32.GetClipboardData(CF_UNICODETEXT)
        if not h:
            return ""
        ptr = kernel32.GlobalLock(h)
        if not ptr:
            return ""
        try:
            return ctypes.wstring_at(ptr)
        finally:
            kernel32.GlobalUnlock(h)
    finally:
        user32.CloseClipboard()


def _write_clipboard_raw(text: str) -> bool:
    if os.name != "nt":
        raise RuntimeError("剪贴板写入只支持 Windows")
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.restype = ctypes.c_bool
    kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
    kernel32.GlobalFree.restype = ctypes.c_void_p
    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.restype = ctypes.c_bool
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = ctypes.c_bool
    user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    user32.SetClipboardData.restype = ctypes.c_void_p
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = ctypes.c_bool
    data = (text + "\0").encode("utf-16-le")
    h = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
    if not h:
        raise RuntimeError("分配剪贴板内存失败")
    ptr = kernel32.GlobalLock(h)
    if not ptr:
        kernel32.GlobalFree(h)
        raise RuntimeError("锁定剪贴板内存失败")
    try:
        ctypes.memmove(ptr, data, len(data))
    finally:
        kernel32.GlobalUnlock(h)
    opened = False
    for _ in range(6):
        if user32.OpenClipboard(None):
            opened = True
            break
        time.sleep(0.05)
    if not opened:
        kernel32.GlobalFree(h)
        raise RuntimeError("剪贴板正被别的程序占用")
    try:
        user32.EmptyClipboard()
        ok = bool(user32.SetClipboardData(CF_UNICODETEXT, h))
        if not ok:
            kernel32.GlobalFree(h)
        return ok
    finally:
        user32.CloseClipboard()


def read_clipboard(raw_fn=None) -> dict:
    try:
        text = (raw_fn or _read_clipboard_raw)() or ""
        return {"ok": True, "text": text, "length": len(text), "empty": not bool(text.strip())}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "text": "", "length": 0, "empty": True}


def write_clipboard(text: str, raw_fn=None) -> dict:
    try:
        t = "" if text is None else str(text)
        ok = (raw_fn or _write_clipboard_raw)(t)
        if ok is False:
            return {"ok": False, "error": "系统没接受剪贴板写入", "length": len(t)}
        return {"ok": True, "length": len(t), "text": t}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "length": 0}


# ---------- 截图 ----------
def screenshot(save_dir=None, grab_fn=None, now: datetime.datetime | None = None) -> dict:
    now = now or datetime.datetime.now()
    try:
        if grab_fn is not None:
            img = grab_fn()
        else:
            if os.name != "nt":
                return {"ok": False, "error": "截屏目前只支持 Windows"}
            from PIL import ImageGrab
            img = ImageGrab.grab()
        if img is None:
            return {"ok": False, "error": "没拿到屏幕画面"}
        base = Path(save_dir) if save_dir else (Path(config.DATA_HOME) / "butler" / "screenshots")
        base.mkdir(parents=True, exist_ok=True)
        stem = "screenshot_%s" % now.strftime("%Y%m%d_%H%M%S")
        path = base / (stem + ".png")
        n = 1
        while path.exists():
            path = base / ("%s_%d.png" % (stem, n))
            n += 1
        img.save(str(path), "PNG")
        w, h = img.size
        return {"ok": True, "path": str(path), "width": int(w), "height": int(h),
                "size": int(path.stat().st_size)}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


# ---------- 本机 OCR ----------
def _run_ocr_powershell(image_path: Path, timeout: int = 25):
    fd, ps_path = tempfile.mkstemp(prefix="deskpet_ocr_", suffix=".ps1")
    os.close(fd)
    try:
        Path(ps_path).write_text(_OCR_PS1, encoding="utf-8-sig")
        env = os.environ.copy()
        env["DESKPET_OCR_PATH"] = str(image_path)
        r = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ps_path],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        out = (r.stdout or "").strip()
        if r.returncode != 0 or "__DESKPET_OCR_ERR__" in out:
            err = out or (r.stderr or "").strip() or ("exit %d" % r.returncode)
            raise RuntimeError(err.replace("__DESKPET_OCR_ERR__:", "").strip()[:200])
        return out
    finally:
        try:
            os.remove(ps_path)
        except OSError:
            pass


def ocr_image(image_path: str, runner=None, timeout: int = 25) -> dict:
    p = Path(str(image_path or "").strip().strip('"'))
    try:
        if not p.exists():
            return {"ok": False, "error": "图片不存在：%s" % p, "text": ""}
        if runner is not None:
            out = runner(str(p))
            if isinstance(out, tuple):
                code, stdout = out[0], out[1]
                if code != 0:
                    raise RuntimeError(str(stdout or "OCR 失败")[:200])
                out = stdout
            text = str(out or "").strip()
            return {"ok": True, "text": text, "path": str(p), "engine": "injected"}
        if os.name != "nt":
            return {"ok": False, "error": "本机 OCR 目前只支持 Windows", "text": "", "path": str(p)}
        text = _run_ocr_powershell(p, timeout=timeout)
        return {"ok": True, "text": text, "path": str(p), "engine": "windows_ocr"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:200], "text": "", "path": str(p)}


# ---------- 文字解读（总结/解释/翻译） ----------
_MODE_LABEL = {"summary": "总结", "explain": "解释", "translate": "翻译"}


def _excerpt(text: str, n: int = 300) -> str:
    t = " ".join((text or "").split())
    return t if len(t) <= n else t[:n - 1] + "…"


def interpret_text(text: str, mode: str = "summary", question: str = "", llm_writer=None) -> dict:
    raw = (text or "").strip()
    mode = mode if mode in _MODE_LABEL else "summary"
    if not raw:
        return {"ok": False, "error": "没有可处理的文字。", "text": "", "llm": False}
    if len(raw) > 12000:
        raw = raw[:12000]
    if llm_writer is not None:
        try:
            out = llm_writer(mode, question, raw)
            if out and len(str(out).strip()) >= 2:
                return {"ok": True, "text": str(out).strip(), "llm": True, "mode": mode}
        except Exception as exc:
            return {"ok": True, "text": _excerpt(raw), "llm": False, "mode": mode,
                    "note": "模型调用失败（%s），先回退原文摘录。" % str(exc)[:60]}
        return {"ok": True, "text": _excerpt(raw), "llm": False, "mode": mode,
                "note": "模型没返回内容，先回退原文摘录。"}
    try:
        from ..llm import client
        if not client.has_llm():
            return {"ok": True, "text": _excerpt(raw), "llm": False, "mode": mode,
                    "note": "现在没接大模型，先把原文摘录给你（没有假装总结过）。"}
        task = {"summary": "用 3–6 条短句总结要点，别漏关键数字和待办",
                "explain": "用大白话解释清楚这段内容在说什么、有没有要注意的地方",
                "translate": "翻译成自然中文（如果原文已是中文就翻成自然英文）"}[mode]
        user = "请%s下面这段文字。%s。只基于原文，不要编造；如果原文太短就直说。\n\n【原文】\n%s" % (
            _MODE_LABEL[mode], task, raw)
        if question:
            user += "\n\n【额外要求】%s" % question
        out = client.chat([
            {"role": "system", "content": "你是桌面宠物小桌，回答务实、简洁、不编造。"},
            {"role": "user", "content": user},
        ], max_tokens=600)
        out = (out or "").strip()
        if len(out) >= 5:
            return {"ok": True, "text": out, "llm": True, "mode": mode}
        return {"ok": True, "text": _excerpt(raw), "llm": False, "mode": mode,
                "note": "模型返回为空，先回退原文摘录。"}
    except Exception as exc:
        return {"ok": True, "text": _excerpt(raw), "llm": False, "mode": mode,
                "note": "模型调用失败（%s），先回退原文摘录。" % str(exc)[:60]}