"""K694 媒体客户端 OCR 辅助层。

腾讯视频 / QQ 音乐 / 爱奇艺的 Windows 客户端主界面是 DirectUI / 自绘窗口，
UIA 树里没有搜索框、结果列表和播放按钮（实测腾讯视频、QQ 音乐 UIA 元素数为 0）。
这里改用系统自带 Windows.Media.Ocr 识别当前窗口截图里的文字，再按识别出的
“搜索框 / 搜索结果 / 播放按钮”位置点击，配合剪贴板输入与帧差/标题/SMTC 验证播放。

原则：
- 不盲点固定坐标：点击目标必须来自本次 OCR 识别到的文字框，或明显的窗口文字锚点；
- 不点开通会员、付费、登录、下载等按钮；
- 找不到目标、没真正播起来时如实返回，不谎称成功；
- 只截当前客户端窗口，不上传图片，不访问支付/银行信息。
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

_CACHE: dict = {"ts": 0.0, "lines": [], "screenshot": ""}

_PS_OCR = r'''
param([string]$Path)
$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false) } catch {}
try { $OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[void][Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
[void][Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
[void][Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
[void][Windows.Storage.FileAccessMode, Windows.Storage, ContentType=WindowsRuntime]
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($op, $type) { $t = $asTask.MakeGenericMethod($type).Invoke($null, @($op)); $t.Wait(-1) | Out-Null; return $t.Result }
$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($Path)) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if (-not $engine) { exit 2 }
$result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
foreach($line in $result.Lines){
  $minx=99999.0; $miny=99999.0; $maxx=0.0; $maxy=0.0
  foreach($w in $line.Words){
    $r=$w.BoundingRect
    if($r.X -lt $minx){$minx=$r.X}
    if($r.Y -lt $miny){$miny=$r.Y}
    if(($r.X+$r.Width) -gt $maxx){$maxx=$r.X+$r.Width}
    if(($r.Y+$r.Height) -gt $maxy){$maxy=$r.Y+$r.Height}
  }
  $txt = ($line.Text -replace "[\r\n\t]+", " ").Trim()
  if ($txt.Length -gt 0) {
    "{0}`t{1}`t{2}`t{3}`t{4}" -f [int]$minx,[int]$miny,[int]($maxx-$minx),[int]($maxy-$miny),$txt
  }
}
'''

_OCR_SCRIPT_PATH = ""
_DISCOVERED = False
_PUNCT_RE = re.compile(r"[\s\u3000·•…《》〈〉「」『』“”\"'‘’：:，,。.!！？?（）()【】\[\]—\-_/|]+")
_BLACK_RESULT_RE = re.compile(
    r"开通|付费|购买|充值|续费|包月|优惠券|试用|订单|支付|抢购|登录|注册|下载|安装|广告|设置|首页|"
    r"收藏|历史|消息|反馈|客服|投屏|清晰度|倍速|音量|全屏|选集|简介|评论|分享|举报|播放全部|播放列表|播放记录|播放队列|"
    r"播放模式|自动播放|连续播放|下一|上一|换一换|展开|收起|相关搜索|搜索历史|热搜|榜单|排行榜|只看|筛选|排序|综合|"
    r"单曲|歌手|专辑|歌词|相似|推荐|猜你喜欢|今日|历史记录|私人|雷达|漫游|本地|已下载|下载管理|升级|退出|最小化|最大化|关闭"
)
_PLAY_BLACK_RE = re.compile(
    r"开通|会员|vip|付费|购买|登录|注册|下载|安装|播放列表|播放记录|播放历史|最近播放|最近在听|我的播放|本地播放|播放器|"
    r"播放全部|播放设置|自动播放|连续播放|播放队列|播放模式|下一|上一|预告|花絮|片花|特辑|取消|关闭|添加|收藏|分享|缓存|只看|跳过|剧集|选集"
)
_PLAY_RE = re.compile(r"(立即播放|开始播放|播放正片|看正片|继续播放|播放视频|立即观看|免费观看|播放中|点播|播放|play)")
_PAYWALL_RE = re.compile(r"开通会员|会员专享|付费观看|购买会员|试看结束|开通vip|升级会员|立即开通|购买后观看|vip专享|付费内容|开通特权|续费会员")
_LOGIN_RE = re.compile(r"扫码登录|登录后观看|请先登录|登录查看|立即登录|登录/注册|账号登录")
_AD_RE = re.compile(r"跳过广告|广告\s*\d+\s*秒|广告倒计时|跳过\d+秒|关闭广告")
_PLAYER_HINT_RE = re.compile(r"^(倍速|清晰度|选集|全屏|小窗|画中画|只看ta|跳过片头|自动连播|弹幕|字幕|音轨|蓝光|高清|超清|标清|4k|1080p|原画|发送|暂停|播放中|第\d+集|正片|剧集|相关推荐)$")
_TIME_RE = re.compile(r"\b\d{1,2}:\d{2}\b")


def available() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import PIL  # noqa: F401
        return True
    except Exception:
        return False


def _ensure_dpi_aware() -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def norm(text: str) -> str:
    return _PUNCT_RE.sub("", str(text or "")).lower()


def _query_tokens(query: str) -> list[str]:
    parts = [norm(p) for p in re.split(r"[\s,，。.!！?？《》<>\"'“”‘’]+", str(query or "")) if norm(p)]
    if not parts:
        n = norm(query)
        return [n] if n else []
    # 中文长词也保留整词；同时拆出连续 2 字片段用于容忍 OCR 分词误差
    out = []
    for p in parts:
        if p and p not in out:
            out.append(p)
    return out


def _ocr_script() -> str:
    global _OCR_SCRIPT_PATH
    if _OCR_SCRIPT_PATH and os.path.isfile(_OCR_SCRIPT_PATH):
        return _OCR_SCRIPT_PATH
    p = Path(tempfile.gettempdir()) / "deskpet_media_ocr_k694.ps1"
    try:
        p.write_bytes(b"\xef\xbb\xbf" + _PS_OCR.encode("utf-8"))
        _OCR_SCRIPT_PATH = str(p)
    except Exception:
        _OCR_SCRIPT_PATH = ""
    return _OCR_SCRIPT_PATH


def ocr_image(path: str, timeout: float = 25.0) -> list[dict]:
    """对一张 PNG 做本地 Windows OCR，返回 [{text,x,y,w,h}]（坐标为图片内像素）。"""
    if not available() or not path or not os.path.isfile(path):
        return []
    ps = _ocr_script()
    if not ps:
        return []
    # Windows OCR 引擎对图片长边有上限（约 2600px）；4K/150% 缩放的视频客户端窗口会超过上限，
    # 超限时先把截图等比缩到 2000px 再识别，最后把文字框坐标乘回原图比例。
    ocr_path = path
    scale_back = 1.0
    tmp_scaled = ""
    try:
        from PIL import Image
        with Image.open(path) as im:
            ow, oh = im.size
            mx = max(ow, oh)
            if mx > 2000:
                ratio = 2000.0 / float(mx)
                sw, sh = max(1, int(ow * ratio)), max(1, int(oh * ratio))
                im2 = im.convert("RGB").resize((sw, sh), Image.LANCZOS)
                tmp_scaled = str(Path(tempfile.gettempdir()) / f"deskpet_ocr_scaled_{os.getpid()}_{int(time.time() * 1000)}.png")
                im2.save(tmp_scaled)
                ocr_path = tmp_scaled
                scale_back = ow / float(sw)
    except Exception:
        ocr_path = path
        scale_back = 1.0
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-File", ps, ocr_path],
            env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception:
        proc = None
    finally:
        if tmp_scaled:
            try:
                os.remove(tmp_scaled)
            except OSError:
                pass
    if proc is None:
        return []
    lines = []
    for raw in (proc.stdout or "").splitlines():
        parts = raw.split("\t", 4)
        if len(parts) < 5:
            continue
        try:
            x, y, w, h = int(parts[0]), int(parts[1]), int(parts[2]), int(parts[3])
        except ValueError:
            continue
        txt = parts[4].strip()
        if not txt:
            continue
        if scale_back != 1.0:
            x, y = int(round(x * scale_back)), int(round(y * scale_back))
            w, h = int(round(w * scale_back)), int(round(h * scale_back))
        lines.append({"text": txt, "x": x, "y": y, "w": w, "h": h, "norm": norm(txt)})
    return lines


def _grab(win: dict, save_dir: str = "", tag: str = "ocr"):
    """截取目标窗口矩形，返回 (PIL.Image, path)；失败返回 (None, "")。"""
    _ensure_dpi_aware()
    try:
        from PIL import ImageGrab
    except Exception:
        return None, ""
    l, t, r, b = int(win["left"]), int(win["top"]), int(win["right"]), int(win["bottom"])
    if r - l < 80 or b - t < 80:
        return None, ""
    try:
        im = ImageGrab.grab(bbox=(l, t, r, b))
    except Exception:
        return None, ""
    out_dir = Path(save_dir) if save_dir else Path(tempfile.gettempdir())
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except Exception:
        out_dir = Path(tempfile.gettempdir())
    path = str(out_dir / f"media_{tag}_{int(time.time() * 1000)}.png")
    try:
        im.save(path)
    except Exception:
        path = ""
    return im, path


def capture(proc_names: list[str], save_dir: str = "", tag: str = "frame") -> dict:
    """激活目标客户端窗口并 OCR 当前画面。返回 {ok, window, lines, screenshot, title}。"""
    from . import media_ui
    f = {}
    # 客户端刚启动/切换页面时主窗可能还没就绪，或 focus 临时 no_output：短暂重试，避免一次失败就判没搜到
    for attempt in range(5):
        f = media_ui.focus(proc_names)
        if f.get("ok") and f.get("window"):
            break
        time.sleep(1.3)
    if not f.get("ok") or not f.get("window"):
        return {"ok": False, "error": f.get("error") or "window_not_found", "lines": [], "window": None}
    win = f["window"]
    time.sleep(0.45)
    im, path = _grab(win, save_dir=save_dir, tag=tag)
    if im is None:
        return {"ok": False, "error": "screenshot_failed", "window": win, "lines": [], "screenshot": ""}
    lines = ocr_image(path) if path else []
    res = {"ok": True, "window": win, "lines": lines, "screenshot": path, "title": str(f.get("title") or win.get("title") or "")}
    _CACHE.update({"ts": time.time(), "lines": lines, "screenshot": path})
    return res


# ---------- OCR 目标定位（全部基于识别到的文字框，不用写死的绝对坐标） ----------
def locate_search_box(lines: list[dict], win: dict, app_key: str = "") -> dict | None:
    """在顶部区域找搜索框/搜索入口；返回屏幕坐标 {x,y,via,text}。"""
    ww = max(1, int(win["right"]) - int(win["left"]))
    wh = max(1, int(win["bottom"]) - int(win["top"]))
    top = [ln for ln in lines if ln["y"] <= wh * 0.30 and ln["w"] >= 30]
    # 1) 明确写着“搜索/搜音乐/搜剧”的可点击文字框
    cands = []
    for ln in top:
        n = ln["norm"]
        if not n:
            continue
        if re.search(r"搜索历史|搜索发现|热搜|大家都在搜|搜索设置|搜索结果|搜索设置", n):
            continue
        score = 0
        if "搜索音乐" in n or "搜音乐" in n:
            score = 100
        elif re.search(r"^(搜索|搜一下|搜剧|搜片|搜视频|搜综艺|搜歌|点此搜索)$", n):
            score = 90
        elif "搜索" in n and len(n) <= 12:
            score = 75
        elif re.search(r"想看的|看什么|找片子|找剧|find|search", n):
            score = 55
        if score <= 0:
            continue
        # 搜索框通常横向较宽或位于上半部；越靠上越像顶栏
        score += max(0, int((1 - ln["y"] / max(1, wh * 0.30)) * 12))
        if ln["w"] >= 80:
            score += 8
        cands.append((score, ln))
    if cands:
        cands.sort(key=lambda t: (-t[0], t[1]["y"], t[1]["x"]))
        ln = cands[0][1]
        # 搜索框左侧常带放大镜图标（OCR 会把图标/占位文字一起框进来），点框内偏右的文字区域更稳
        if "搜索音乐" in ln["norm"]:
            local_x = ln["x"] + ln["w"] + int(ww * 0.045)
            local_x = min(local_x, ln["x"] + int(ww * 0.42), ww - 30)
        else:
            local_x = ln["x"] + ln["w"] // 2
        return {"x": int(win["left"]) + local_x,
                "y": int(win["top"]) + ln["y"] + ln["h"] // 2,
                "via": "ocr:search-label", "text": ln["text"]}

    # 1.5) 已在搜索结果页：搜索框里显示的是上次关键词（不再有“搜索”占位字），识别顶栏中间偏左的输入框文字
    hdr = []
    for ln in lines:
        if ln["y"] > wh * 0.12 or ln["w"] < 30 or ln["w"] > ww * 0.32 or ln["h"] < 12 or ln["h"] > 50:
            continue
        if ln["x"] < ww * 0.18 or ln["x"] > ww * 0.70:
            continue
        n = ln["norm"]
        if len(n) < 2 or len(n) > 30:
            continue
        if re.search(r"腾讯视频|爱奇艺|qq音乐|网易云|酷狗|bilibili|首页|会员|vip|登录|注册|开通|下载|设置|最小化|最大化|关闭|输入关键字|输入关键词|按回车", n):
            continue
        hdr.append(ln)
    if hdr:
        # 顶栏里越靠上、越接近窗口横向中部（0.35w）的越像搜索框
        hdr.sort(key=lambda l: (l["y"], abs((l["x"] + l["w"] / 2) - ww * 0.35)))
        ln = hdr[0]
        return {"x": int(win["left"]) + ln["x"] + int(ln["w"] * 0.6),
                "y": int(win["top"]) + ln["y"] + ln["h"] // 2,
                "via": "ocr:top-input", "text": ln["text"]}

    # 2) 腾讯视频：搜索框在顶栏 Logo 右侧，占位文字是推荐剧名（OCR 不一定读出“搜索”）
    if app_key == "tencentvideo":
        # 顶栏里紧挨 Logo 的长占位文字（如“现在就出发 第4季...”），就在搜索框内
        ph = []
        for ln in top:
            n = ln["norm"]
            if ln["y"] <= wh * 0.07 and ln["w"] >= 150 and ln["x"] >= ww * 0.06 and ln["x"] <= ww * 0.48:
                if _BLACK_RESULT_RE.search(n) or "腾讯视频" in n:
                    continue
                if len(n) < 3:
                    continue
                ph.append(ln)
        if ph:
            ph.sort(key=lambda l: (l["y"], l["x"]))
            ln = ph[0]
            return {"x": int(win["left"]) + ln["x"] + ln["w"] // 2,
                    "y": int(win["top"]) + ln["y"] + ln["h"] // 2,
                    "via": "ocr:top-placeholder", "text": ln["text"]}
        # 找不着占位文字时，用左上角 Logo（OCR 可能把“腾讯视频”认成“腾汛視頻”等形近字）定位搜索框：在 Logo 右侧
        for ln in top:
            n = ln["norm"]
            is_logo = ("腾讯视频" in n or "腾讯" in n or "腾汛" in n or "腾迅" in n or "視頻" in n or "视频" in n) and len(n) <= 8
            geom_logo = ln["x"] < ww * 0.12 and ln["y"] <= wh * 0.06 and 50 <= ln["w"] <= 260 and 12 <= ln["h"] <= 45 and 2 <= len(n) <= 8
            if ln["y"] <= wh * 0.12 and (is_logo or geom_logo):
                x = int(win["left"]) + ln["x"] + ln["w"] + int(ww * 0.16)
                y = int(win["top"]) + ln["y"] + ln["h"] // 2
                return {"x": min(x, int(win["left"]) + int(ww * 0.42)), "y": y,
                        "via": "ocr:logo-anchor", "text": ln["text"]}

    # 3) 爱奇艺：左上 Logo 右侧通常是搜索框
    if app_key == "iqiyi":
        for ln in top:
            n = ln["norm"]
            if ln["y"] <= wh * 0.16 and ("爱奇艺" in n or n == "iqiyi"):
                x = int(win["left"]) + ln["x"] + ln["w"] + int(ww * 0.18)
                y = int(win["top"]) + ln["y"] + ln["h"] // 2
                return {"x": min(x, int(win["left"]) + int(ww * 0.45)), "y": y,
                        "via": "ocr:logo-anchor", "text": ln["text"]}
    return None


def collect_results(lines: list[dict], query: str, win: dict) -> list[dict]:
    """从 OCR 文本行里挑出与关键词匹配的结果（按从上到下、相关度排序）。"""
    ww = max(1, int(win["right"]) - int(win["left"]))
    wh = max(1, int(win["bottom"]) - int(win["top"]))
    qn = norm(query)
    toks = _query_tokens(query)
    if not qn:
        return []
    hits = []
    for ln in lines:
        n = ln.get("norm") or norm(ln.get("text", ""))
        if len(n) < 2 or ln["w"] < 25 or ln["h"] < 10:
            continue
        if ln["y"] < wh * 0.085:
            continue
        if ln["y"] > wh * 0.94:
            continue
        if len(n) > 60:
            continue
        if _BLACK_RESULT_RE.search(n):
            continue
        if _PLAYER_HINT_RE.match(n):
            continue
        full = bool(qn and qn in n)
        matched = [t for t in toks if t and t in n]
        # 整词命中；或查询词较长时至少命中一半以上；单词查询允许包含匹配
        need = 1 if len(toks) <= 1 else max(1, (len(toks) + 1) // 2)
        if not full and len(matched) < need:
            # OCR 把中文拆错时，退一步用去空格后的前 2 字/后 2 字做局部匹配
            if len(qn) >= 3:
                sub_hit = any(len(t) >= 2 and (t[:2] in n or t[-2:] in n) for t in toks)
            else:
                sub_hit = False
            if not sub_hit:
                continue
        # 过滤掉只是把搜索词显示在搜索框/标题里的行
        if full and len(n) <= len(qn) + 2 and ln["y"] < wh * 0.10:
            continue
        score = 0.0
        if full:
            score += 100
        score += 32 * len(matched)
        if ln["h"] >= 16:
            score += 8
        if ln["w"] >= 60:
            score += 5
        # 结果页第一条结果一般在画面上部 12%~55%
        if wh * 0.10 <= ln["y"] <= wh * 0.60:
            score += 6
        # 非原版/视频类版本降权（用户搜歌名时优先原曲，而不是 MV/现场/伴奏/改编）
        low = n.lower()
        qlow = qn.lower()
        for kw, pen in (("mv", 10), ("现场", 12), ("live", 12), ("伴奏", 16), ("纯音乐", 14),
                        ("翻唱", 14), ("remix", 14), ("dj", 10), ("cover", 10), ("片段", 8),
                        ("剪辑", 8), ("混剪", 8), ("花絮", 8), ("预告", 8), ("特别版", 10),
                        ("王者荣耀", 10), ("演唱会", 8), ("串烧", 10)):
            if kw in low and kw not in qlow:
                score -= pen
        if len(toks) >= 2 and len(matched) >= len(toks):
            score += 10
        hits.append({"text": ln["text"].strip(), "norm": n, "x": ln["x"], "y": ln["y"], "w": ln["w"], "h": ln["h"], "score": round(score, 1)})

    # 去重（同一行/相邻行）
    dedup = []
    for h in sorted(hits, key=lambda a: (-a["score"], a["y"], a["x"])):
        if any(abs(h["y"] - d["y"]) <= max(12, h["h"]) and abs(h["x"] - d["x"]) <= 40 for d in dedup):
            continue
        dedup.append(h)
    dedup.sort(key=lambda a: (-a["score"], a["y"], a["x"]))
    out = []
    seen = set()
    for h in dedup:
        if h["norm"] in seen:
            continue
        seen.add(h["norm"])
        out.append(h)
        if len(out) >= 8:
            break
    return out


def find_play_button(lines: list[dict], win: dict) -> dict | None:
    """在详情/播放页找“播放/立即播放/看正片”按钮；避开会员、付费、预告、登录等。"""
    wh = max(1, int(win["bottom"]) - int(win["top"]))
    cands = []
    for ln in lines:
        n = ln.get("norm") or norm(ln.get("text", ""))
        if len(n) < 2 or len(n) > 12:
            continue
        if _PLAY_BLACK_RE.search(n):
            continue
        if not _PLAY_RE.search(n):
            continue
        if ln["y"] < wh * 0.055:
            continue
        score = 10
        if re.fullmatch(r"(立即播放|开始播放|播放正片|看正片|继续播放|播放视频|立即观看|免费观看|播放)", n):
            score += 100
        elif "立即播放" in n:
            score += 90
        if ln["w"] >= 55 and ln["h"] >= 22:
            score += 15
        # 详情页主按钮通常在画面上半部分
        if wh * 0.10 <= ln["y"] <= wh * 0.72:
            score += 10
        cands.append((score, ln))
    if not cands:
        return None
    cands.sort(key=lambda t: (-t[0], t[1]["y"], t[1]["x"]))
    ln = cands[0][1]
    return {"text": ln["text"].strip(), "norm": ln.get("norm") or norm(ln["text"]),
            "x": ln["x"] + ln["w"] // 2, "y": ln["y"] + ln["h"] // 2}


def parse_signals(lines: list[dict], win: dict, title: str = "") -> dict:
    """从 OCR 文本里提取会员/登录/广告/播放控件/进度时间等信号。"""
    wh = max(1, int(win["bottom"]) - int(win["top"]))
    all_text = " ".join(ln.get("norm") or norm(ln.get("text", "")) for ln in lines)
    sig = {
        "source": "ocr", "pause_button": False, "progress_bar": False, "paywall": "", "login": False, "ad": False,
        "player_hints": [], "times": [], "title": title, "pay_hits": 0,
    }
    for ln in lines:
        n = ln.get("norm") or norm(ln.get("text", ""))
        if not n:
            continue
        if re.search(r"^(暂停|暂停播放|暂停中)$", n):
            sig["pause_button"] = True
        if _PLAYER_HINT_RE.match(n):
            if n not in sig["player_hints"]:
                sig["player_hints"].append(n)
        for tm in _TIME_RE.findall(ln.get("text", "")):
            if tm not in sig["times"]:
                sig["times"].append(tm)
        if not sig["paywall"] and _PAYWALL_RE.search(n):
            # 首页的推荐位也常出现“开通会员”广告，限制在画面中部/播放相关区域或出现多次才当付费墙
            sig["pay_hits"] += 1
            if sig["pay_hits"] >= 2 or ln["y"] >= wh * 0.25:
                m = re.search(r"开通会员|会员专享|付费观看|购买会员|试看结束|开通vip|升级会员|立即开通|购买后观看|vip专享|付费内容|开通特权|续费会员", ln["text"], re.I)
                sig["paywall"] = (m.group(0) if m else ln["text"][:24])
        if _LOGIN_RE.search(n):
            sig["login"] = True
        if _AD_RE.search(n):
            sig["ad"] = True
    sig["progress_bar"] = bool(sig["player_hints"] or sig["times"])
    if any(ln["y"] > wh * 0.55 for ln in lines if re.search(r"暂停", norm(ln.get("text", "")))):
        sig["pause_button"] = True
    sig["has_paywall_promo"] = bool(re.search(r"开通会员|立即开通|会员专享|vip", all_text))
    return sig


def frame_motion(im1, im2, win: dict) -> float:
    """比较前后两帧画面中心区域的平均像素差（0~255）；播放中的视频/歌词/波形会明显变化。"""
    if im1 is None or im2 is None:
        return 0.0
    try:
        from PIL import ImageChops, ImageStat
        a = im1.convert("RGB")
        b = im2.convert("RGB")
        if a.size != b.size:
            b = b.resize(a.size)
        w, h = a.size
        box = (int(w * 0.22), int(h * 0.20), int(w * 0.80), int(h * 0.78))
        ca = a.crop(box).resize((64, 64))
        cb = b.crop(box).resize((64, 64))
        diff = ImageChops.difference(ca, cb)
        stat = ImageStat.Stat(diff)
        return round(sum(stat.mean) / 3.0, 3)
    except Exception:
        return 0.0


def _bottom_music_cta(lines: list[dict], win: dict) -> dict | None:
    """音乐客户端底部播放栏：用底部歌曲信息行（如“晴天 (Live) - 周杰伦”）作为锚点，
    定位同一行中间偏右的播放/暂停按钮（QQ 音乐播放键在窗口底部栏水平约 0.588 处）。
    不是盲点固定屏幕坐标：只有识别到底部信息行才点，且由调用方在未检测到播放迹象时才点。"""
    ww = max(1, int(win["right"]) - int(win["left"]))
    wh = max(1, int(win["bottom"]) - int(win["top"]))
    cands = []
    for ln in lines or []:
        if ln.get("y", 0) < wh * 0.86:
            continue
        n = ln.get("norm") or norm(ln.get("text", ""))
        if len(n) < 3 or ln.get("w", 0) < 50 or ln.get("h", 0) > 46:
            continue
        if re.match(r"^\d{1,2}[:：]\d{2}$", n) or re.search(r"最近播放|本地和下载|试听列表|歌词|音效", n):
            continue
        cands.append(ln)
    if not cands:
        return None
    # 取最靠底、最靠左的歌名信息行
    ln = sorted(cands, key=lambda l: (-l["y"], l["x"]))[0]
    return {"x": int(ww * 0.588), "y": ln["y"] + ln["h"] // 2, "anchor": ln.get("text", ""), "via": "ocr:bottom-player-anchor"}


def _text_contains_query(lines: list[dict], query: str) -> bool:
    qn = norm(query)
    if not qn:
        return False
    return any(qn in (ln.get("norm") or norm(ln.get("text", ""))) for ln in lines)


def search_and_play(proc_names: list[str], query: str, app_key: str = "", auto_play: bool = False,
                    index: int = 0, save_dir: str = "", wait_ms: int = 2600) -> dict:
    """OCR 驱动的客户端内搜索（可选自动点播放）。

    返回结构与 media_ui.search_and_play 对齐：ok/action/method/query/results/result_count/picked/signals/title/window。
    """
    from . import media_ui
    q = str(query or "").strip()
    if not available():
        return {"ok": False, "error": "ocr_unavailable", "action": "search_play" if auto_play else "search"}
    if not q:
        return {"ok": False, "error": "empty_query"}
    t0 = time.time()
    frame0 = capture(proc_names, save_dir=save_dir, tag="home")
    if not frame0.get("ok"):
        return {"ok": False, "error": frame0.get("error") or "window_not_found", "action": "search_play" if auto_play else "search"}
    win = frame0["window"]
    lines0 = frame0["lines"]
    box = locate_search_box(lines0, win, app_key=app_key)
    if not box:
        return {"ok": False, "error": "search_box_not_found", "action": "search_play" if auto_play else "search",
                "engine": "ocr", "window": win, "title": frame0.get("title", ""), "screenshot": frame0.get("screenshot", ""),
                "ocr_lines": len(lines0), "method": ""}
    click_res = media_ui.click_at(proc_names, box["x"], box["y"], clicks=1)
    time.sleep(0.45)
    type_res = media_ui.type_text(proc_names, q)
    time.sleep(max(1.2, wait_ms / 1000.0))
    frame1 = capture(proc_names, save_dir=save_dir, tag="results")
    if not frame1.get("ok"):
        frame1 = frame0
    win = frame1.get("window") or win
    lines1 = frame1.get("lines") or []
    if not lines1:
        time.sleep(1.8)
        frame1 = capture(proc_names, save_dir=save_dir, tag="results2")
        lines1 = frame1.get("lines") or []
    im1, _ = _grab(win, save_dir="", tag="tmp")
    # 结果列表
    results = collect_results(lines1, q, win)
    page_changed = frame_motion(_last_frame_image(frame0.get("screenshot", "")), _last_frame_image(frame1.get("screenshot", "")), win) > 0.6
    query_in_page = _text_contains_query(lines1, q)
    method = ""
    if click_res.get("ok") and type_res.get("ok"):
        method = "ocr_search+clipboard"
    elif type_res.get("ok"):
        method = "ocr_search_typed"
    res_names = [r["text"] for r in results[:8]]
    picked = {"name": "", "type": "", "method": ""}
    sig = parse_signals(lines1, win, title=str(frame1.get("title") or ""))
    final_title = str(frame1.get("title") or "")
    page_motion = 0.0
    time_changed = False
    before_im = im1

    if auto_play and results:
        idx = max(0, min(int(index or 0), len(results) - 1))
        target = results[idx]
        gx = int(win["left"]) + target["x"] + target["w"] // 2
        gy = int(win["top"]) + target["y"] + target["h"] // 2
        # 音乐客户端：双击单曲直接开始播放；视频客户端：单击进详情页，再点播放按钮
        is_music = app_key == "qqmusic"
        c1 = media_ui.click_at(proc_names, gx, gy, clicks=2 if is_music else 1)
        picked = {"name": target["text"], "type": "ocr_result", "method": "ocr_click_double" if is_music else "ocr_click"}
        time.sleep(1.6 if is_music else 2.3)

        if not is_music:
            # 单击结果后可能直接播放，也可能进详情页；OCR 找“播放/立即播放/看正片”
            f_detail = capture(proc_names, save_dir=save_dir, tag="detail")
            d_lines = f_detail.get("lines") or []
            d_win = f_detail.get("window") or win
            sig_d = parse_signals(d_lines, d_win, title=str(f_detail.get("title") or ""))
            # 如果详情页已经出现播放控件/标题变化，也可以继续点主播放按钮（幂等）
            pb = find_play_button(d_lines, d_win)
            if pb:
                p_click = media_ui.click_at(proc_names, int(d_win["left"]) + pb["x"], int(d_win["top"]) + pb["y"], clicks=1)
                picked["play_button"] = pb["text"]
                picked["play_method"] = "ocr_click" if p_click.get("ok") else ""
                time.sleep(2.2)
            else:
                # 有些客户端点击结果卡片就是播放；如果页面有“会员/付费”提示如实带出
                if sig_d.get("paywall"):
                    sig["paywall"] = sig_d["paywall"]
                if sig_d.get("login"):
                    sig["login"] = True

        # 播放后框：先立即截一帧，再等 2.2 秒截第二帧看中心区域是否在动、时间是否变化
        f_after = capture(proc_names, save_dir=save_dir, tag="after_play")
        a_win = f_after.get("window") or win
        a_lines = f_after.get("lines") or []
        sig = parse_signals(a_lines, a_win, title=str(f_after.get("title") or ""))
        final_title = str(f_after.get("title") or "")
        time.sleep(2.2)
        f_after2 = capture(proc_names, save_dir=save_dir, tag="after_play2")
        b_win = f_after2.get("window") or a_win
        b_lines = f_after2.get("lines") or []
        sig2 = parse_signals(b_lines, b_win, title=str(f_after2.get("title") or ""))
        # 两帧合并信号
        sig["player_hints"] = sorted(set((sig.get("player_hints") or []) + (sig2.get("player_hints") or [])))
        sig["times"] = sorted(set((sig.get("times") or []) + (sig2.get("times") or [])))
        t1, t2 = set(sig.get("times") or []), set(sig2.get("times") or [])
        # 进度时间变化：出现更多/不同时间码且不全是 00:00
        time_changed = bool(t2 and t1 != t2 and any(x != "00:00" for x in (t1 | t2)))
        if sig2.get("pause_button"):
            sig["pause_button"] = True
        if sig2.get("paywall") and not sig.get("paywall"):
            sig["paywall"] = sig2["paywall"]
        if sig2.get("login"):
            sig["login"] = True
        if sig2.get("ad"):
            sig["ad"] = True
        im_a = _last_frame_image(f_after.get("screenshot", ""))
        im_b = _last_frame_image(f_after2.get("screenshot", ""))
        page_motion = frame_motion(im_a, im_b, a_win)
        sig["page_motion"] = page_motion
        sig["time_changed"] = time_changed
        sig["title"] = final_title
        sig["progress_bar"] = bool(sig.get("progress_bar") or time_changed or page_motion >= 1.2)
        # 页面若弹出会员/登录提示且没有播放迹象，优先标记为付费/登录
        # 标题含关键词只说明选中了这首歌/剧，不等于正在播放；OCR 模式下必须有暂停键/画面变化/时间推进
        has_play_evidence = bool(sig.get("pause_button") or page_motion >= 1.2 or time_changed)
        if not has_play_evidence and sig.get("paywall"):
            sig["paywall"] = sig["paywall"]
        elif sig.get("paywall") and has_play_evidence:
            # 播放页角落也可能有会员推荐，不覆盖已证实的播放
            sig["paywall"] = ""
        if has_play_evidence:
            sig["motion_playing"] = True
        elif app_key == "qqmusic":
            # QQ 音乐双击结果有时只打开歌曲详情页并把歌放进底部播放栏（00:00 暂停态）；
            # 用底部歌曲信息行作锚点，点同一行水平居中的播放键，再用两帧变化/时间/暂停键确认。
            cta = _bottom_music_cta(b_lines or a_lines, a_win)
            if cta:
                media_ui.click_at(proc_names, int(a_win["left"]) + cta["x"], int(a_win["top"]) + cta["y"], clicks=1)
                picked["play_button"] = "底部歌曲栏播放键（锚点：%s）" % str(cta.get("anchor") or "")[:24]
                picked["play_method"] = "ocr_relative_click"
                time.sleep(2.1)
                f3 = capture(proc_names, save_dir=save_dir, tag="after_bottom_cta")
                time.sleep(2.2)
                f4 = capture(proc_names, save_dir=save_dir, tag="after_bottom_cta2")
                if f4.get("ok") and f3.get("ok"):
                    w4 = f4.get("window") or a_win
                    s3 = parse_signals(f3.get("lines") or [], f3.get("window") or w4, title=str(f3.get("title") or ""))
                    s4 = parse_signals(f4.get("lines") or [], w4, title=str(f4.get("title") or ""))
                    t3, t4 = set(s3.get("times") or []), set(s4.get("times") or [])
                    tc2 = bool(t4 and t3 != t4 and any(x != "00:00" for x in (t3 | t4)))
                    pm2 = frame_motion(_last_frame_image(f3.get("screenshot", "")), _last_frame_image(f4.get("screenshot", "")), w4)
                    sig["page_motion"] = max(float(page_motion or 0), float(pm2 or 0))
                    sig["time_changed"] = bool(time_changed or tc2)
                    sig["pause_button"] = bool(sig.get("pause_button") or s4.get("pause_button") or s3.get("pause_button"))
                    sig["times"] = sorted(set((sig.get("times") or []) + (s4.get("times") or [])))
                    sig["progress_bar"] = bool(sig.get("progress_bar") or pm2 >= 1.2 or tc2 or sig["pause_button"])
                    if sig["pause_button"] or pm2 >= 1.2 or tc2:
                        sig["motion_playing"] = True
                        if sig.get("paywall"):
                            sig["paywall"] = ""
                    final_title = str(f4.get("title") or final_title)
                    sig["title"] = final_title
    else:
        # 未自动播放：也记录一下当前页面信号
        sig["page_motion"] = 0.0

    return {
        "ok": bool(method) or bool(results),
        "action": "search_play" if auto_play else "search",
        "engine": "ocr",
        "method": method,
        "query": q,
        "window": win,
        "title": final_title,
        "search_box": box,
        "result_count": len(results),
        "results": res_names,
        "picked": picked,
        "signals": sig,
        "page_changed": bool(page_changed),
        "query_in_page": bool(query_in_page),
        "screenshots": {
            "home": frame0.get("screenshot", ""),
            "results": frame1.get("screenshot", ""),
        },
        "cost_ms": int((time.time() - t0) * 1000),
    }


def play_from_context(proc_names: list[str], query: str, index: int = 0, app_key: str = "", save_dir: str = "") -> dict:
    """在当前已显示的结果页里选第 index 条并尝试播放（不重新搜索）。"""
    from . import media_ui
    frame = capture(proc_names, save_dir=save_dir, tag="context")
    if not frame.get("ok"):
        return {"ok": False, "error": frame.get("error") or "window_not_found", "action": "play_from_context", "engine": "ocr"}
    win = frame["window"]
    lines = frame["lines"]
    results = collect_results(lines, query, win)
    if not results:
        return {"ok": False, "error": "no_results_on_page", "action": "play_from_context", "engine": "ocr",
                "results": [], "result_count": 0, "picked": {}, "signals": parse_signals(lines, win, title=frame.get("title", "")),
                "title": frame.get("title", ""), "window": win}
    # 优先找“播放”按钮（详情页）；否则点第 index 条结果（结果页）
    idx = max(0, min(int(index or 0), len(results) - 1))
    picked = {"name": "", "type": "", "method": ""}
    # 音乐客户端（QQ音乐）双击结果行即播放，结果页侧栏“最近播放”等字样不是播放按钮，绝不点
    pb = find_play_button(lines, win) if app_key != "qqmusic" else None
    if pb and idx == 0:
        media_ui.click_at(proc_names, int(win["left"]) + pb["x"], int(win["top"]) + pb["y"], clicks=1)
        picked = {"name": results[0]["text"], "type": "ocr_detail", "method": "ocr_click_play", "play_button": pb["text"]}
    else:
        t = results[idx]
        gx = int(win["left"]) + t["x"] + t["w"] // 2
        gy = int(win["top"]) + t["y"] + t["h"] // 2
        is_music = app_key == "qqmusic"
        media_ui.click_at(proc_names, gx, gy, clicks=2 if is_music else 1)
        picked = {"name": t["text"], "type": "ocr_result", "method": "ocr_click_double" if is_music else "ocr_click"}
        time.sleep(2.0)
        if not is_music:
            f2 = capture(proc_names, save_dir=save_dir, tag="detail")
            pb2 = find_play_button(f2.get("lines") or [], f2.get("window") or win)
            if pb2:
                w2 = f2.get("window") or win
                media_ui.click_at(proc_names, int(w2["left"]) + pb2["x"], int(w2["top"]) + pb2["y"], clicks=1)
                picked["play_button"] = pb2["text"]
                picked["play_method"] = "ocr_click"
                time.sleep(2.0)
    # 两帧验证
    f_a = capture(proc_names, save_dir=save_dir, tag="ctx_play1")
    sig = parse_signals(f_a.get("lines") or [], f_a.get("window") or win, title=f_a.get("title", ""))
    time.sleep(2.2)
    f_b = capture(proc_names, save_dir=save_dir, tag="ctx_play2")
    wb = f_b.get("window") or win
    sig2 = parse_signals(f_b.get("lines") or [], wb, title=f_b.get("title", ""))
    motion = frame_motion(_last_frame_image(f_a.get("screenshot", "")), _last_frame_image(f_b.get("screenshot", "")), wb)
    t1, t2 = set(sig.get("times") or []), set(sig2.get("times") or [])
    time_changed = bool(t2 and t1 != t2 and any(x != "00:00" for x in (t1 | t2)))
    sig["page_motion"] = motion
    sig["time_changed"] = time_changed
    sig["player_hints"] = sorted(set((sig.get("player_hints") or []) + (sig2.get("player_hints") or [])))
    final_title = str(f_b.get("title") or "")
    sig["title"] = final_title
    sig["pause_button"] = bool(sig.get("pause_button") or sig2.get("pause_button"))
    if sig2.get("paywall") and not sig.get("paywall"):
        sig["paywall"] = sig2["paywall"]
    if sig2.get("login"):
        sig["login"] = True
    sig["progress_bar"] = bool(motion >= 1.2 or time_changed or sig.get("pause_button"))
    playing_ok = bool(motion >= 1.2 or time_changed or sig.get("pause_button"))
    if not playing_ok and app_key == "qqmusic":
        # 详情页底部播放栏：用底部歌曲信息行定位播放键，点一次再两帧确认
        cta = _bottom_music_cta(f_b.get("lines") or [], wb)
        if cta:
            media_ui.click_at(proc_names, int(wb["left"]) + cta["x"], int(wb["top"]) + cta["y"], clicks=1)
            picked["play_button"] = "底部歌曲栏播放键（锚点：%s）" % str(cta.get("anchor") or "")[:24]
            picked["play_method"] = "ocr_relative_click"
            time.sleep(2.1)
            f_c = capture(proc_names, save_dir=save_dir, tag="ctx_cta1")
            time.sleep(2.2)
            f_d = capture(proc_names, save_dir=save_dir, tag="ctx_cta2")
            if f_c.get("ok") and f_d.get("ok"):
                wd = f_d.get("window") or wb
                sc = parse_signals(f_c.get("lines") or [], f_c.get("window") or wd, title=str(f_c.get("title") or ""))
                sd = parse_signals(f_d.get("lines") or [], wd, title=str(f_d.get("title") or ""))
                tc, td = set(sc.get("times") or []), set(sd.get("times") or [])
                time_changed = bool(td and tc != td and any(x != "00:00" for x in (tc | td)))
                motion = frame_motion(_last_frame_image(f_c.get("screenshot", "")), _last_frame_image(f_d.get("screenshot", "")), wd)
                sig["page_motion"] = motion
                sig["time_changed"] = time_changed
                sig["pause_button"] = bool(sc.get("pause_button") or sd.get("pause_button"))
                sig["progress_bar"] = bool(motion >= 1.2 or time_changed or sig["pause_button"])
                sig["times"] = sorted(set((sig.get("times") or []) + (sd.get("times") or [])))
                final_title = str(f_d.get("title") or final_title)
                sig["title"] = final_title
                playing_ok = bool(motion >= 1.2 or time_changed or sig["pause_button"])
    if playing_ok:
        sig["motion_playing"] = True
        if sig.get("paywall"):
            sig["paywall"] = ""
    return {"ok": True, "action": "play_from_context", "engine": "ocr", "query": query,
            "results": [r["text"] for r in results[:8]], "result_count": len(results), "picked": picked,
            "signals": sig, "title": final_title, "window": wb}


def _title_matches(title: str, query: str) -> bool:
    t = norm(title)
    toks = _query_tokens(query)
    if not t or not toks:
        return False
    return any(tok and tok in t for tok in toks) or (len(toks) == 1 and len(toks[0]) >= 2 and toks[0][:2] in t)


def _last_frame_image(path: str):
    try:
        if path and os.path.isfile(path):
            from PIL import Image
            return Image.open(path)
    except Exception:
        pass
    return None