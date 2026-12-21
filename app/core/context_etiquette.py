"""K437–K456：场合感礼仪（小桌知道什么时候该让路）。

只做四件事：
1. 在内存里把前台窗口归成四个场合之一：meeting / fullscreen / work / free；
2. 每个场合有一档用户可改的应对：yield（让路：自动隐藏+全静）/ quiet（安静陪着：不隐藏、全静）/ free（照常）；
3. 给全产品提供统一门禁：allows(channel) / quiet_reason()；
4. 提供可读、可改、可验证的 policy 快照。

隐私边界：只读前台窗口的进程文件名/类名/是否全屏，原始值不落盘、不写日志、不出 API；
不读标题、不读内容、不存历史、0 LLM、0 联网、0 新表、0 后台线程。
"""
from __future__ import annotations

import json
import time

from .. import settings_store

SCENES = ("meeting", "fullscreen", "work", "free")
MODES = ("yield", "quiet", "free")
DEFAULT_RULES = {
    "meeting": "yield",
    "fullscreen": "yield",
    "work": "quiet",
    "free": "free",
}
SCENE_LABELS = {
    "meeting": "开会",
    "fullscreen": "全屏看东西",
    "work": "写文档 / 干活",
    "free": "日常",
}
MODE_LABELS = {
    "yield": "先让路",
    "quiet": "安静陪着",
    "free": "照常陪着",
}
MODE_HINTS = {
    "yield": "自动收起，结束后回来",
    "quiet": "不隐藏，但不主动冒出",
    "free": "像平时一样陪着",
}
PRIVACY_NOTE = "只看前台窗口的类别和是否全屏，不读标题和内容，也不上传。"
LIMITS_NOTE = "开会、全屏时它会自动让路，结束后自己回来；写东西时安静陪着。"
AUTO_CHANNELS = ("proactive", "bubble", "sound", "reminder", "ambient", "autonomy")

# 进程名白名单：只用于本地归类，不落盘、不返回。宁缺毋滥，误判一律回 free。
MEETING_EXES = frozenset({
    "zoom.exe", "wemeetapp.exe", "wemeet.exe", "txmeeting.exe", "tencentmeeting.exe",
    "voovmeetingapp.exe", "dingtalk.exe", "feishu.exe", "lark.exe", "teams.exe",
    "ms-teams.exe", "webex.exe", "webexmta.exe", "gotomeeting.exe", "qyvideoconf.exe",
})
WORK_EXES = frozenset({
    "winword.exe", "excel.exe", "powerpnt.exe", "wps.exe", "et.exe", "wpp.exe",
    "onenote.exe", "outlook.exe", "code.exe", "cursor.exe", "pycharm64.exe",
    "idea64.exe", "webstorm64.exe", "goland64.exe", "clion64.exe",
    "sublime_text.exe", "notepad++.exe", "devecostudio.exe", "hbuilderx.exe",
    "androidstudio64.exe", "acrobat.exe", "acrord32.exe", "foxitpdfreader.exe",
    "sumatrapdf.exe", "obsidian.exe", "notion.exe", "typora.exe", "zotero.exe",
    "matlab.exe",
})


def _truthy(v) -> bool:
    if isinstance(v, bool):
        return v
    return str(v if v is not None else "").strip().lower() not in ("", "0", "false", "off", "no", "none")


def enabled() -> bool:
    try:
        return _truthy(settings_store.get("etiquette.enabled", True))
    except Exception:
        return True


def _load_rules() -> dict[str, str]:
    rules = dict(DEFAULT_RULES)
    try:
        raw = settings_store.get("etiquette.rules", "")
        data = json.loads(raw) if isinstance(raw, str) and raw.strip() else (raw if isinstance(raw, dict) else {})
        if isinstance(data, dict):
            for scene in SCENES:
                mode = str(data.get(scene) or "").strip().lower()
                if mode in MODES:
                    rules[scene] = mode
    except Exception:
        pass
    return rules


def set_rule(scene: str, mode: str) -> dict:
    """保存某个场合的应对档位；非法值抛 ValueError（API 层转 400）。"""
    s = str(scene or "").strip()
    m = str(mode or "").strip()
    if s not in SCENES:
        raise ValueError("scene must be one of meeting|fullscreen|work|free")
    if m not in MODES:
        raise ValueError("mode must be one of yield|quiet|free")
    rules = _load_rules()
    rules[s] = m
    settings_store.set("etiquette.rules", json.dumps(rules, ensure_ascii=False, sort_keys=True))
    return snapshot()


def _read_probe(probe=None) -> dict:
    if isinstance(probe, dict):
        return probe
    try:
        from ..safety.foreground import context
        d = context()
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _base_exe(probe: dict) -> str:
    exe = str(probe.get("exe") or "").strip().lower().replace("/", "\\")
    return exe.split("\\")[-1] if exe else ""


def classify(probe=None) -> str:
    """把（内存态）前台探针结果归成四类之一。任何异常/未知都回 free。"""
    p = probe if isinstance(probe, dict) else {}
    try:
        if p.get("self"):
            return "free"
        exe = _base_exe(p)
        if exe in MEETING_EXES:
            return "meeting"
        if bool(p.get("fullscreen")):
            return "fullscreen"
        if exe in WORK_EXES:
            return "work"
    except Exception:
        pass
    return "free"


def _policy_for(mode: str, is_enabled: bool) -> dict:
    effective = mode if (is_enabled and mode in MODES) else "free"
    quiet = effective in ("quiet", "yield")
    hide = effective == "yield"
    return {
        "mode": effective,
        "quiet": quiet,
        "hide": hide,
        "suppress": {ch: bool(quiet) for ch in AUTO_CHANNELS},
        "allow_auto": not quiet,
        "allow_manual": True,
    }


def _reason_for(scene: str, is_enabled: bool, effective_mode: str) -> str:
    if not is_enabled:
        return "场合礼仪已关闭，按原来的方式陪着你。"
    if scene == "meeting":
        return "你正在开会，它先不打扰。" if effective_mode != "free" else "你在开会，不过你让它照常陪着。"
    if scene == "fullscreen":
        return "你在全屏看东西，它先让路。" if effective_mode != "free" else "你在全屏，不过你让它照常陪着。"
    if scene == "work":
        return "你在写东西，它安静陪着。" if effective_mode != "free" else "你在写东西，不过你让它照常陪着。"
    return "现在可以照常陪着。"


def snapshot(now_ms: int | None = None, probe=None) -> dict:
    """返回完整策略快照。只暴露场合类别与用户规则，绝不暴露原始 exe/class。"""
    rules = _load_rules()
    is_enabled = enabled()
    scene = classify(_read_probe(probe))
    configured_mode = rules.get(scene, "free")
    pol = _policy_for(configured_mode, is_enabled)
    mode = pol["mode"]
    rule_items = []
    for sc in SCENES:
        m = rules.get(sc, "free")
        rule_items.append({
            "scene": sc,
            "label": SCENE_LABELS[sc],
            "mode": m,
            "mode_label": MODE_LABELS[m],
            "mode_hint": MODE_HINTS[m],
            "hide": bool(is_enabled and m == "yield"),
            "quiet": bool(is_enabled and m in ("quiet", "yield")),
        })
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    return {
        "ok": True,
        "version": 1,
        "enabled": bool(is_enabled),
        "scene": scene,
        "scene_label": SCENE_LABELS[scene],
        "mode": mode,
        "mode_label": MODE_LABELS[mode],
        "hide": bool(pol["hide"]),
        "quiet": bool(pol["quiet"]),
        "reason": _reason_for(scene, is_enabled, mode),
        "source": "local",
        "privacy": PRIVACY_NOTE,
        "limits_note": LIMITS_NOTE,
        "suppress": pol["suppress"],
        "rules": rule_items,
        "updated_at": now,
    }


def allows(channel: str = "proactive", probe=None) -> bool:
    """统一门禁：自动通道（主动消息/气泡/声音/提醒/小动作/自主探索）在安静或让路时一律不放行。

    用户手动操作（manual/card/open）不受后端门禁限制；yield 的隐藏由 Electron 处理。
    """
    ch = str(channel or "proactive").strip().lower()
    if ch in ("manual", "card", "open"):
        return True
    try:
        snap = snapshot(probe=probe)
        if not snap.get("enabled") or snap.get("mode") == "free":
            return True
        return False
    except Exception:
        return True  # 失败安全：识别失败绝不把桌宠变哑


def quiet_reason(probe=None) -> str:
    """空串=可以主动；否则返回 etiquette_<scene>（如 etiquette_meeting）。"""
    try:
        snap = snapshot(probe=probe)
        if not snap.get("enabled") or snap.get("mode") == "free":
            return ""
        return "etiquette_" + str(snap.get("scene") or "free")
    except Exception:
        return ""