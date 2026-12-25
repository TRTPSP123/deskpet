"""K683 桌宠对话确定性指令路由：开/关 AI 管家、媒体、文件、日程、记账、早报晚报。

设计原则：
- 只在句子明确是这些指令时才接管；其余照常走原对话/总管链路。
- 返回 {"reply": ..., "action": ..., "source": "deskpet_butler"}；不经过 LLM，零延迟、行为可测。
- 「打开 AI 管家 + 任务」时置 assistant.enabled=True 并把任务作为 forward_text 交回 reply.py 走总管。
"""
from __future__ import annotations

import datetime
import os
import re
from pathlib import Path

from .. import settings_store
from . import (butler_files, butler_system, daily_paper, daily_planner, money_book,
               pc_control, reminders, screen_assist)

SRC = "deskpet_butler"


def _res(reply: str, action: str, **extra) -> dict:
    return {"reply": reply.strip(), "action": action, "source": SRC, **extra}


def _strip_wake(t: str) -> str:
    s = (t or "").strip()
    s = re.sub(r"^(?:小桌|桌宠|桌宝|宝贝|管家|小明)[，,：:\s]+", "", s)
    return s.strip()


def _day_with_offset(text: str, now: datetime.datetime | None = None) -> str:
    now = now or datetime.datetime.now()
    base = now.date()
    if "前天" in text:
        base -= datetime.timedelta(days=2)
    elif "昨天" in text:
        base -= datetime.timedelta(days=1)
    elif "明天" in text:
        base += datetime.timedelta(days=1)
    return base.isoformat()


def _extract_path(s: str) -> str:
    s = (s or "").strip()
    m = re.search(r"[“\"']([^”\"']+[\\/][^”\"']*)[”\"']", s)
    if m:
        return m.group(1).strip()
    m = re.search(r"([A-Za-z]:[\\/][^，,；;\n]+)", s)
    if m:
        return m.group(1).strip().rstrip("。.!！ ")
    m = re.search(r"((?:~|\.{1,2})?[\\/][^，,；;\n]+)", s)
    if m:
        return m.group(1).strip().rstrip("。.!！ ")
    return ""


# ---------- AI 管家开关 ----------
# 用户实际会叫「AI 管家 / AI 大管家 / 小管家 / 总管 / AI 开关 / 管家开关」，也会带
# 「你的」「这个」「把…打开」等口语壳。这里统一成两类目标，避免“打开你的 AI 管家”
# 这种自然说法漏掉；同时把“能不能打开”这类能力问句和真正的开关指令分开。
_ASST_TARGET = (
    r"(?:(?:你的|你那个|你的那个|这个|那个|自己的|桌宠的|桌宠自己的)\s*)?"
    r"(?:AI\s*管家开关|AI\s*开关|管家开关|AI\s*(?:工作台\s*)?(?:大)?管家|小管家|总管|大管家)"
)
_ASST_NAME_RE = re.compile(
    _ASST_TARGET, re.I
)
_ASST_STATUS_RE = re.compile(
    r"(?:AI\s*管家开关|AI\s*开关|管家开关|AI\s*(?:工作台\s*)?(?:大)?管家|小管家|总管|大管家)"
    r"(?:\s|现在|目前|还|到底|是|呢|了)*"
    r"(?:开着|关着|状态|开了没|开没开|开没|关了没|关没关|打开了没|打开了没有|打开了吗|是开是关|开着还是关着|开着吗|关着吗)"
    r"|^(?:AI\s*管家开关|AI\s*开关|管家开关|AI\s*(?:工作台\s*)?(?:大)?管家|小管家|总管|大管家)(?:状态|开关)?[?？]?$",
    re.I,
)
_ASST_OPEN_VERB = r"(?:打开|开启|启动|开一下|叫醒|开)"
_ASST_CLOSE_VERB = r"(?:关闭|关掉|关一下|关了|停用|退出)"
_ASST_OPEN_RE1 = re.compile(
    r"(?:帮我|请你|麻烦你|麻烦|给我)?\s*(?:把|将)?\s*" + _ASST_OPEN_VERB + r"\s*" + _ASST_TARGET + r"(.*)$",
    re.I,
)
_ASST_OPEN_RE2 = re.compile(
    r"(?:把|将)?\s*" + _ASST_TARGET + r"\s*(?:给我|帮我|给)?\s*(?:打开|开启|启动|开一下)(.*)$",
    re.I,
)
_ASST_CLOSE_RE1 = re.compile(
    r"(?:帮我|请你|麻烦你|麻烦|给我)?\s*(?:把|将)?\s*" + _ASST_CLOSE_VERB + r"\s*" + _ASST_TARGET + r"(.*)$",
    re.I,
)
_ASST_CLOSE_RE2 = re.compile(
    r"(?:把|将)?\s*" + _ASST_TARGET + r"\s*(?:给我|帮我|给)?\s*(?:关掉|关闭|关了|关一下|停用|退出)(.*)$",
    re.I,
)
_ASST_EXT_AI_RE = re.compile(
    r"(?:豆包|work\s*buddy|workbuddy|小布|小豆|小浣熊|小浣|千问|qoder|小千|即梦|deepseek|chatgpt|claude)",
    re.I,
)
_ASST_VAGUE_TASK = {
    "", "一下", "任务", "工作", "活", "开始", "开始做", "开始做任务", "开始任务",
    "开始干活", "做任务", "干活", "处理", "执行",
}


def _assistant_capability_res() -> dict:
    """能力/状态问句：不擅自拨动开关，只把真实能力和当前状态说清。"""
    on = pc_control.assistant_enabled()
    if on:
        msg = ("能，这个 AI 开关就在我这儿，现在「开着」。要派活直接说任务；想关就说「关闭 AI 管家」，"
               "或者「把 AI 管家关掉」。")
    else:
        msg = ("能，这个 AI 开关就在我这儿，现在「关着」。要开就说「打开 AI 管家」，"
               "也可以直接带上任务说「打开 AI 管家，让它帮我…」。")
    return _res(msg, "assistant_status")


def _assistant_external_res() -> dict:
    """解释「AI 管家」和豆包等外部 AI 窗口的关系，别把两者混成一句'我不是那个AI'。"""
    on = pc_control.assistant_enabled()
    state = "开着" if on else "关着"
    return _res(
        "能，但得说清楚：我说的「AI 管家」是我自己的总管开关，不是豆包 App 的界面。"
        "现在开关「%s」；打开后总管能经工作台 Hub 给豆包、WorkBuddy、小浣熊、千问派活、查任务卡，"
        "但你手动在豆包窗口里开的对话我看不到。要派活就说「打开 AI 管家，让它用豆包…」。" % state,
        "assistant_status",
    )


def _assistant_tail_task(raw: str) -> str:
    """把「打开 AI 管家，让它开始做任务吧」里跟在后头的口语尾巴清成真正的任务。"""
    rest = (raw or "").strip(" ，,：:。.!！?？")
    rest = re.sub(r"^(?:然后|去|来|帮我|帮忙|给我|让它|让他|让她|一下|直接|那个|这个)\s*", "", rest)
    rest = re.sub(r"(?:好不好|好吗|行吗|可以吗|吗)\s*$", "", rest).strip(" ，,：:。.!！?？")
    rest = re.sub(r"[吧呀啊哦嘛呗呢]+$", "", rest).strip(" ，,：:。.!！?？")
    return "" if rest in _ASST_VAGUE_TASK else rest


def _assistant_looks_like_question(t: str) -> bool:
    return bool(re.search(
        r"[吗嘛？?]|能不能|可不可以|会不会|打不开|开不了|关不了|怎么|如何|咋|是不是|有没有",
        t, re.I,
    ))


def _assistant_handle(t: str) -> dict | None:
    # 1) 明确问当前状态（开着吗 / 状态 / 开了没）：先答状态，别被“打开了吗”里的“打开”带动去重复开。
    if _ASST_STATUS_RE.search(t):
        on = pc_control.assistant_enabled()
        return _res("AI 管家现在是「%s」。" % ("开着" if on else "关着"), "assistant_status")

    # 2) “不要打开/别关”这类否定先留住状态，不要反过来触发开关。
    if _ASST_NAME_RE.search(t):
        if re.search(r"(?:不要|别|不用|先别|暂时别)\s*(?:打开|开启|启动|打开|开一下|开)\s*" + _ASST_TARGET, t, re.I):
            on = pc_control.assistant_enabled()
            return _res("好，不打开。AI 管家现在还是「%s」。" % ("开着" if on else "关着"), "assistant_status")
        if re.search(r"(?:不要|别|不用|先别|暂时别)\s*(?:关闭|关掉|关一下)\s*" + _ASST_TARGET, t, re.I):
            on = pc_control.assistant_enabled()
            return _res("好，不关。AI 管家现在还是「%s」。" % ("开着" if on else "关着"), "assistant_status")

    m_close = _ASST_CLOSE_RE1.search(t) or _ASST_CLOSE_RE2.search(t)
    m_open = _ASST_OPEN_RE1.search(t) or _ASST_OPEN_RE2.search(t)
    q_like = _assistant_looks_like_question(t)
    polite_request = bool(re.search(r"(?:帮我|帮忙|给我|请你|麻烦你|麻烦)", t))

    # “你能打开 AI 管家吗 / 这个 AI 开关你也打不开吗 / 能不能关 AI 管家”是能力问句，
    # 没带“帮我/给我”等请求标记时不擅自拨开关（旧版会把“吗”当任务转给总管）。
    blocked_as_question = q_like and not polite_request
    if blocked_as_question:
        m_close = m_open = None

    # 3) 关
    if m_close:
        pc_control.set_assistant_enabled(False)
        return _res("AI 管家已关闭。需要的时候说「打开 AI 管家」就行。", "assistant_off")

    # 4) 开
    if m_open:
        rest = _assistant_tail_task(m_open.group(1) or "")
        pc_control.set_assistant_enabled(True)
        if rest:
            return _res("AI 管家已打开，这就接手：%s" % rest, "assistant_on", forward_text=rest,
                        reply_fallback="AI 管家已打开。")
        return _res("AI 管家已打开。要做点什么，直接说就行。", "assistant_on")

    # 5) 解释外部 AI（豆包/WorkBuddy/小浣熊/千问）和本机 AI 管家的关系。
    if _ASST_EXT_AI_RE.search(t) and re.search(r"(?:指挥|控制|调用|使唤|派活|派任务|管理|驱动)", t):
        return _assistant_external_res()

    # 6) 还没开管家时被问“豆包在做什么任务”：别科普豆包是什么产品，直接说看不到 + 怎么开。
    if (_ASST_EXT_AI_RE.search(t) and not pc_control.assistant_enabled()
            and re.search(r"(?:在|正在).{0,12}(?:干|做|进行|跑).{0,8}(?:什么|啥)|(?:什么|啥)(?:工作)?任务", t)):
        return _res(
            "豆包 App 里你手动开的任务我看不到；要是我们工作台派给豆包的，得先把 AI 管家打开才能查任务卡。"
            "现在开关是「关着」，说「打开 AI 管家」我就开。",
            "assistant_status",
        )

    # 7) 剩下的能力/怎么开类问句（含被拦下的 m_open/m_close），给状态 + 说法，不拨开关。
    if blocked_as_question or (m_open or m_close):
        if _ASST_NAME_RE.search(t) or re.search(r"AI\s*开关|管家开关", t, re.I):
            return _assistant_capability_res()
    return None


def _handle_assistant(t: str) -> dict | None:
    return _assistant_handle(t)


# ---------- 屏幕 / 截图 / 剪贴板 ----------
def _try_ocr_screen() -> tuple[dict, dict]:
    shot = screen_assist.screenshot()
    if not shot.get("ok"):
        return shot, {"ok": False, "error": shot.get("error", "截屏失败"), "text": ""}
    ocr = screen_assist.ocr_image(shot["path"])
    return shot, ocr


def _reply_interpret(prefix: str, interp: dict, data: dict) -> dict:
    out = interp.get("text") or ""
    note = interp.get("note")
    body = prefix + "\n" + out
    if note:
        body += "\n（%s）" % note
    return _res(body, "screen_interpret", data=data)


def _handle_screen(t: str) -> dict | None:
    # 截屏
    if re.fullmatch(r"(?:帮我|给我|请)?\s*(?:截屏|截图|截个图|截一张图|屏幕截图|截个屏)(?:一下|吧|呢)?[。.!！]?", t):
        r = screen_assist.screenshot()
        if not r.get("ok"):
            return _res("截屏没成：%s" % r.get("error", "没拿到屏幕画面"), "screen_screenshot", data=r)
        return _res("截好了，存在 %s（%d×%d）。截图只存在本机，没上传。" % (
            r["path"], r.get("width", 0), r.get("height", 0)), "screen_screenshot", data=r)

    # 总结/解释/翻译屏幕或当前窗口
    m = re.search(r"(总结|概括|解释|翻译)(?:一下)?\s*(?:屏幕|当前窗口|整个屏幕)(?:上|里)?(?:的内容|写了什么|文字)?", t)
    if not m:
        m = re.search(r"(?:屏幕|当前窗口)(?:上|里)?(?:写了什么|内容)?[，,]?\s*(?:帮我|请)?\s*(总结|概括|解释|翻译)(?:一下)?", t)
    if m:
        mode = {"总结": "summary", "概括": "summary", "解释": "explain", "翻译": "translate"}[m.group(1)]
        shot, ocr = _try_ocr_screen()
        data = {"screenshot": shot, "ocr": ocr}
        if not shot.get("ok"):
            return _res("截屏没成，没法%s屏幕：%s" % (m.group(1), shot.get("error", "没拿到画面")),
                        "screen_interpret", data=data)
        if not ocr.get("ok"):
            return _res("截屏存到了 %s，但认字没成：%s" % (shot["path"], ocr.get("error", "未知原因")),
                        "screen_interpret", data=data)
        if not (ocr.get("text") or "").strip():
            return _res("截屏存到了 %s，不过屏幕上没认出文字。" % shot["path"], "screen_interpret", data=data)
        interp = screen_assist.interpret_text(ocr["text"], mode=mode)
        data["interpret"] = interp
        return _reply_interpret("已截屏（%s）并认出屏幕文字，%s结果：" % (shot["path"], m.group(1)), interp, data)

    # 识屏 / 读屏幕上的字
    if re.search(r"(?:识屏|识别屏幕|认一下屏幕|读一下屏幕|屏幕上的?(?:文字|字)|屏幕上?(?:写了|写着|显示)(?:什么|啥|了啥)?|看看屏幕上|看一下屏幕上|屏幕写了啥)", t):
        shot, ocr = _try_ocr_screen()
        data = {"screenshot": shot, "ocr": ocr}
        if not shot.get("ok"):
            return _res("截屏没成：%s" % shot.get("error", "没拿到画面"), "screen_ocr", data=data)
        if not ocr.get("ok"):
            return _res("截屏存到了 %s，但认字没成：%s" % (shot["path"], ocr.get("error", "未知原因")),
                        "screen_ocr", data=data)
        text = (ocr.get("text") or "").strip()
        if not text:
            return _res("截屏存到了 %s，不过屏幕上没认出文字。" % shot["path"], "screen_ocr", data=data)
        return _res("屏幕上认出来的文字（截图 %s）：\n%s" % (shot["path"], text), "screen_ocr", data=data)

    # 剪贴板整理成待办
    if "剪贴板" in t and re.search(r"整理成待办|变成待办|转成待办|加到待办|加入待办|当成待办|列成待办|整理成今天的?待办|变成今天的?待办", t):
        clip = screen_assist.read_clipboard()
        if not clip.get("ok"):
            return _res("剪贴板没读成：%s" % clip.get("error", ""), "screen_clipboard_todo", data=clip)
        if not (clip.get("text") or "").strip():
            return _res("剪贴板现在是空的，没有可整理的内容。", "screen_clipboard_todo", data=clip)
        r = daily_planner.add_plans_from_text(clip["text"])
        data = {"clipboard": clip, "plans": r}
        if not r.get("ok"):
            return _res("没整理成待办：%s" % r.get("error", "内容为空"), "screen_clipboard_todo", data=data)
        if not r.get("added"):
            return _res("剪贴板里的内容和今天的计划重复了，没有新增待办。", "screen_clipboard_todo", data=data)
        names = "、".join(x["title"] for x in r["added"])
        return _res("把剪贴板内容整理成 %s 的待办，新增 %d 项：%s。" % (r.get("day", "今天"), r["count"], names),
                    "screen_clipboard_todo", data=data)

    # 总结/解释/翻译剪贴板
    m = re.search(r"(总结|概括|解释|翻译)(?:一下)?\s*(?:我的|当前|现在)?的?剪贴板(?:里|中)?(?:的)?(?:内容|文字)?", t)
    if not m:
        m = re.search(r"剪贴板(?:里|中)?(?:的)?(?:内容|文字)?\s*(?:帮我|请)?\s*(总结|概括|解释|翻译)(?:一下)?", t)
    if m:
        mode = {"总结": "summary", "概括": "summary", "解释": "explain", "翻译": "translate"}[m.group(1)]
        clip = screen_assist.read_clipboard()
        if not clip.get("ok"):
            return _res("剪贴板没读成：%s" % clip.get("error", ""), "screen_interpret", data=clip)
        if not (clip.get("text") or "").strip():
            return _res("剪贴板现在是空的，没东西可以%s。" % m.group(1), "screen_interpret", data=clip)
        interp = screen_assist.interpret_text(clip["text"], mode=mode)
        data = {"clipboard": clip, "interpret": interp}
        return _reply_interpret("把剪贴板内容%s了一下：" % m.group(1), interp, data)

    # 把 X 复制到剪贴板
    m = re.fullmatch(r"(?:帮我|请)?\s*(?:把|将)\s*(.+?)\s*(?:复制|拷贝|放|写入|存)\s*(?:到|至|进)\s*剪贴板(?:里|中)?[。.!！]?", t)
    if not m:
        m = re.fullmatch(r"(?:帮我|请)?\s*(?:复制|拷贝|写入|写进|放到|放进)\s*(?:到|至|进)?\s*剪贴板(?:里|中)?\s*[：:，,]?\s*(.*)", t)
    if m:
        txt = m.group(1).strip().strip('"“”\'‘’「」『』').strip()
        if not txt:
            return _res("要往剪贴板里放什么？说「把 XXX 复制到剪贴板」。", "screen_clipboard_write")
        r = screen_assist.write_clipboard(txt)
        data = {"text_length": len(txt), "write": r}
        if not r.get("ok"):
            return _res("写剪贴板没成：%s" % r.get("error", ""), "screen_clipboard_write", data=data)
        preview = txt if len(txt) <= 40 else txt[:39] + "…"
        return _res("好，已经复制到剪贴板：%s（%d 字）。" % (preview, len(txt)), "screen_clipboard_write", data=data)

    # 清空剪贴板
    if re.fullmatch(r"(?:帮我|请)?\s*(?:清空|清掉|清除|删掉|删除)\s*剪贴板(?:内容)?[。.!！]?", t):
        r = screen_assist.write_clipboard("")
        if not r.get("ok"):
            return _res("清空剪贴板没成：%s" % r.get("error", ""), "screen_clipboard_clear", data=r)
        return _res("剪贴板已经清空了。", "screen_clipboard_clear", data=r)

    # 读剪贴板
    if "剪贴板" in t and re.search(r"是什么|什么内容|有什么|有啥|里有什么|内容|看看|看一下|读一下|读读|里面", t) and \
            not re.search(r"复制|拷贝|写入|写进|放到|放进|清空|清掉|清除|整理|待办|总结|概括|解释|翻译", t):
        r = screen_assist.read_clipboard()
        if not r.get("ok"):
            return _res("剪贴板没读成：%s" % r.get("error", ""), "screen_clipboard_read", data=r)
        text = r.get("text") or ""
        if not text.strip():
            return _res("剪贴板现在是空的。", "screen_clipboard_read", data=r)
        shown = text if len(text) <= 1500 else text[:1499] + "…"
        return _res("剪贴板里有 %d 个字：\n%s" % (len(text), shown), "screen_clipboard_read", data=r)
    return None


# ---------- 电脑体检与系统管家（只读） ----------
def _handle_system(t: str) -> dict | None:
    if re.search(r"(?:电脑|系统)(?:体检|状态|健康)|检查(?:一下)?(?:电脑|系统)|给电脑体检|电脑怎么样|看看电脑", t):
        r = butler_system.health_report()
        return _res(r.get("text") or "没读到电脑状态。", "system_health", data=r)
    if re.search(r"哪个盘(?:快)?满|盘满|磁盘空间|硬盘空间|各盘|盘符|还有多少空间|剩余空间|可用空间|(?:^|[\s，,。])(?:[A-Za-z][:：])盘", t):
        text = butler_system.disks_text()
        return _res(text, "system_disks", data={"text": text})
    if re.search(r"电池|电量", t) and not re.search(r"电池健康|电池报告", t):
        text = butler_system.battery_text()
        return _res(text, "system_battery", data={"text": text})
    if re.search(r"电池健康|电池报告", t):
        text = butler_system.battery_text() + "\n（笔记本可以看上面这个电量；更细的电池损耗曲线系统没直接给，不瞎编。）"
        return _res(text, "system_battery", data={"text": text})
    if re.search(r"启动项|开机启动|自启动|开机自启", t):
        text = butler_system.startup_text()
        return _res(text, "system_startup", data={"text": text})
    if re.search(r"重复文件|重复的(?:文件|东西)|查重|有哪些重复|文件去重", t):
        root = _extract_path(t)
        mm = re.search(r"(\d+(?:\.\d+)?)\s*(GB|G|MB|M|KB|K|兆|M字节)", t, re.I)
        min_mb = 1.0
        if mm:
            num = float(mm.group(1))
            unit = mm.group(2).upper()
            min_mb = num * 1024 if unit in ("GB", "G") else (num / 1024.0 if unit in ("KB", "K") else num)
        text = butler_system.duplicates_text(root=root, min_size_mb=min_mb)
        return _res(text, "system_duplicates", data={"text": text, "root": root, "min_size_mb": min_mb})
    if re.search(r"大文件|最大的文件|占空间(?:大|最多)?的?文件|清理空间|空间不够", t):
        root = _extract_path(t)
        mm = re.search(r"(\d+(?:\.\d+)?)\s*(GB|G|MB|M|KB|K|兆)", t, re.I)
        min_mb = 100.0
        if mm:
            num = float(mm.group(1))
            unit = mm.group(2).upper()
            min_mb = num * 1024 if unit in ("GB", "G") else (num / 1024.0 if unit in ("KB", "K") else num)
        text = butler_system.large_files_text(root=root, min_size_mb=min_mb)
        return _res(text, "system_large_files", data={"text": text, "root": root, "min_size_mb": min_mb})
    if re.search(r"最占内存|占内存|吃内存|内存占用|内存被谁占|哪个程序.*内存|哪些程序.*内存|进程列表|看看进程|进程", t):
        items = butler_system.top_processes(limit=8)
        if not items:
            return _res("没读到进程占用信息（系统没返回，或者当前不是 Windows）。", "system_processes", data={"items": []})
        lines = ["占内存最多的程序（只读）："]
        for i, p in enumerate(items, 1):
            lines.append("%d. %s · %.0f MB（PID %d）" % (i, p["name"], p["mem_mb"], p["pid"]))
        return _res("\n".join(lines), "system_processes", data={"items": items})
    return None


# ---------- 通用提醒 / 日历 ----------
def _day_token_iso(tok: str, now: datetime.datetime | None = None) -> str:
    now = now or datetime.datetime.now()
    off = {"今天": 0, "今日": 0, "明天": 1, "明日": 1, "后天": 2, "大后天": 3}.get(tok, 0)
    return (now.date() + datetime.timedelta(days=off)).isoformat()


def _handle_reminders(t: str, now: datetime.datetime | None = None, session_id: str = "") -> dict | None:
    now = now or datetime.datetime.now()
    # 导入 / 导出日历
    m = re.match(r"^(?:帮我|请)?\s*(导入|导出)\s*(?:一下)?\s*(?:日历|日程表?|ics)\s*(?:文件)?\s*(?:[：:]\s*)?(.*)$",
                 t, re.I)
    if m:
        verb, tail = m.group(1), m.group(2).strip()
        path = _extract_path(tail)
        if not path:
            path = re.sub(r"^(?:到|至|去|从)\s*", "", tail).strip().strip('"“”\'')
            path = re.sub(r"\s*(?:文件|吧|一下)[。.!！]?$", "", path).strip()
            if path in ("文件", "吧", "一下"):
                path = ""
        if verb == "导入":
            r = reminders.import_ics(path)
            if not r.get("ok"):
                return _res("导入日历没成：%s" % r.get("error", "路径不对"), "calendar_import", data=r)
            extra = ""
            if r.get("errors"):
                extra = "；有 %d 条格式不对跳过了" % r.get("error_count", 0)
            return _res("已导入日历：认出 %d 条日程，新增 %d 条，跳过已存在 %d 条%s。" % (
                r["parsed"], r["imported"], r["skipped"], extra), "calendar_import", data=r)
        r = reminders.export_ics(path)
        if not r.get("ok"):
            return _res("导出日历没成：%s" % r.get("error", "路径不对"), "calendar_export", data=r)
        return _res("已导出日历：%d 条日程写到 %s。" % (r["count"], r["path"]), "calendar_export", data=r)

    # 取消提醒
    m = re.fullmatch(r"(?:帮我|请)?\s*(?:取消|删掉|删除|去掉|撤销)\s*(?:提醒|闹钟|提醒事项)\s*(?:#|编号|第)?\s*(.*?)[。.!！]?", t)
    if m:
        arg = (m.group(1) or "").strip().lstrip("#").strip()
        if not arg:
            items = reminders.list_reminders()
            return _res("要撤哪一条？现在手头记着这些：\n" + reminders.format_reminder_list(items),
                        "reminder_cancel_prompt", data={"reminders": items})
        if arg.isdigit():
            r = reminders.cancel_reminder(reminder_id=int(arg))
        else:
            r = reminders.cancel_reminder(keyword=arg)
        if not r.get("ok"):
            return _res(r.get("error", "没找着要取消的那条。"), "reminder_cancel", data=r)
        d = r["deleted"]
        return _res(reminders.format_cancel_reply(d), "reminder_cancel", data=r)

    # 某天的提醒
    m = re.fullmatch(r"(?:看看|看|查|查一下|说说)?\s*(今天|今日|明天|明日|后天|大后天)\s*(?:有(?:什么|哪些)|的)?\s*(?:提醒|闹钟)(?:事项|列表)?(?:吗)?[?？]?", t)
    if m:
        day = _day_token_iso(m.group(1), now)
        items = reminders.list_reminders(day=day)
        if not items:
            return _res("%s 这天没有要提醒你的事，安心过。" % day, "reminder_list", data={"day": day, "reminders": items})
        return _res("%s 这天我记着这些：\n%s" % (day, reminders.format_reminder_list(items)), "reminder_list",
                    data={"day": day, "reminders": items})

    # 全部提醒
    if re.fullmatch(r"(?:看看|看|查|查一下|我的|我有哪些|有哪些|还有哪些|列一下)?\s*(?:我的)?\s*(?:提醒事项|提醒列表|闹钟列表|闹钟|提醒)(?:有哪些|有什么)?[?？]?", t):
        items = reminders.list_reminders()
        return _res(reminders.format_reminder_list(items), "reminder_list", data={"reminders": items})

    # 日历 / 行程查询
    m = re.fullmatch(r"(?:看看|看|查|查一下|说说)?\s*(今天|今日|明天|明日|后天|大后天)\s*(?:的)?\s*(日历|行程|日程表|日历表|日历安排|行程安排)(?:有(?:什么|哪些))?[?？]?", t)
    if not m:
        m = re.fullmatch(r"(?:看看|看|查|查一下|说说)?\s*(明天|明日|后天|大后天)\s*(?:有(?:什么|哪些))?\s*(日程|安排|行程)(?:吗)?[?？]?", t)
    if m:
        day = _day_token_iso(m.group(1), now)
        info = reminders.agenda_for_day(day, now)
        if not info["events"] and not info["reminders"]:
            return _res("%s 没有安排，也没有什么要提醒你的，安心过。" % day, "calendar_agenda", data=info)
        return _res(reminders.agenda_text(day, now), "calendar_agenda", data=info)

    # 创建提醒
    is_trigger = bool(re.search(r"(?:提醒我|提醒一下|叫我|闹钟|记得提醒|别忘了提醒|提醒$)", t)) or \
        bool(re.match(r"^(?:请|麻烦|帮我)?\s*(?:设(?:置)?|定(?:个|一个)?)\s*(?:提醒|闹钟)", t))
    if is_trigger:
        r = reminders.add_reminder(t, now=now, session_id=session_id)
        if r.get("ok"):
            return _res(r["reply"], "reminder_add", data=r)
        return _res(r.get("error", "没听懂提醒时间。"), "reminder_add_failed", data=r)
    return None


# ---------- 媒体 ----------
def _media_home(kind: str) -> dict:
    url = "https://y.qq.com/" if kind == "music" else "https://www.bilibili.com/"
    r = pc_control.open_target(url)
    label = "音乐" if kind == "music" else "视频"
    if r.get("ok"):
        return _res("%s软件已打开（默认网页版入口）。想听/看什么，把名字告诉我，我直接搜。" % label, "media_open")
    return _res("没打开成功%s软件：%s" % (label, r.get("error", "系统没响应")), "media_open")


def _handle_media(t: str) -> dict | None:
    # 纯播放控制
    m = re.fullmatch(r"(?:帮我|给我|请)?\s*(暂停|继续播放|继续|播放|下一首|下一曲|上一首|上一曲)\s*(?:音乐|歌曲|视频)?\s*(?:一下|吧)?[。.!！]?", t)
    if m:
        act = m.group(1)
        r = pc_control.playback_control(act)
        name = {"暂停": "暂停", "继续播放": "继续播放", "继续": "继续播放", "播放": "播放",
                "下一首": "下一首", "下一曲": "下一首", "上一首": "上一首", "上一曲": "上一首"}[act]
        if r.get("ok"):
            return _res("好，%s。" % name, "media_control", data=r)
        return _res("没控制成功：%s" % r.get("error", "系统没响应"), "media_control", data=r)
    if re.fullmatch(r"(?:帮我|给我|请)?\s*(?:打开|开启|启动)\s*(?:音乐软件|视频软件|音乐播放器|视频播放器)[。.!！]?", t):
        return _media_home("music" if ("音乐" in t or "播放器" in t and "视频" not in t) else "video")
    # 指定平台 + 搜索/播放
    svc_aliases = "|".join(sorted((re.escape(k) for k in pc_control.SERVICE_ALIASES), key=len, reverse=True))
    m = re.search(
        r"(?:(?P<open>打开|启动|用|在)\s*)?(?P<svc>%s)\s*(?:软件|客户端|里|上)?\s*[，,]?\s*"
        r"(?:帮我|给我)?\s*(?P<verb>搜索|搜一下|搜|查找|找|播放|放)\s*(?P<q>.+)$" % svc_aliases, t, re.I)
    if m:
        svc = pc_control.SERVICE_ALIASES.get(m.group("svc").lower(), m.group("svc").lower())
        q = m.group("q").strip().strip("《》\"“”'")
        q = re.sub(r"^(?:一下|播放|放|搜索|搜|歌曲|音乐|视频|电影|电视剧)+", "", q).strip()
        q = re.sub(r"(?:这首歌|这首|歌曲|音乐|视频|电影)$", "", q).strip()
        if not q:
            kind = "video" if svc in ("bilibili", "youtube", "tencentvideo", "youku", "iqiyi") else "music"
            return _media_home(kind)
        kind = "video" if svc in ("bilibili", "youtube", "tencentvideo", "youku", "iqiyi") else "music"
        if "视频" in m.group("verb") or "视频" in t[:m.start("q")]:
            kind = "video"
        r = pc_control.search_media(kind, q, svc, prefer_app=True)
        return _reply_media(r, kind)
    # 指定平台打开主页 / 客户端
    m = re.fullmatch(r"(?:帮我|给我)?\s*(?:打开|启动|用)\s*(?P<svc>%s)(?:软件|客户端)?[。.!！]?" % svc_aliases, t, re.I)
    if m:
        svc = pc_control.SERVICE_ALIASES.get(m.group("svc").lower(), m.group("svc").lower())
        kind = "video" if svc in ("bilibili", "youtube", "tencentvideo", "youku", "iqiyi") else "music"
        svc_info = pc_control.MEDIA_SERVICES[kind].get(svc, {})
        homepage = {"qqmusic": "https://y.qq.com/", "netease": "https://music.163.com/",
                    "kugou": "https://www.kugou.com/", "bilibili": "https://www.bilibili.com/",
                    "tencentvideo": "https://v.qq.com/", "youku": "https://www.youku.com/",
                    "iqiyi": "https://www.iqiyi.com/", "youtube": "https://www.youtube.com/"}.get(svc)
        if homepage:
            r = pc_control.open_target(homepage)
            return _res("已打开%s。想搜什么直接说「在%s搜…」。" % (svc_info.get("name", svc), svc_info.get("name", svc)),
                        "media_open", data=r)
    # 打开音乐/视频软件 + 搜索/播放 + 关键词
    m = re.search(r"(?:打开|用|在)\s*(?:音乐软件|音乐播放器|视频软件|视频播放器|音乐|视频)\s*(?:里|上)?\s*[，,]?\s*(?:帮我|给我)?\s*(搜索|搜一下|搜|查找|找|播放|放)\s*(.+)$", t)
    if m:
        kind = "video" if re.search(r"视频", t[:m.start(1)]) else "music"
        q = m.group(2).strip(" 《》\"“”'")
        q = re.sub(r"^(?:一下|播放|放|歌曲|音乐|视频|电影|电视剧)+", "", q).strip()
        q = re.sub(r"(?:这首歌|这首|歌曲|音乐|视频|电影)$", "", q).strip()
        if not q:
            return _media_home(kind)
        r = pc_control.search_media(kind, q, "", prefer_app=True)
        return _reply_media(r, kind)
    # 泛搜：搜索音乐/视频 XXX、播放某首歌
    m = re.search(r"(?:帮我|给我)?\s*(搜索|搜一下|搜|查找|找|播放|放)\s*(音乐|歌曲|视频|电影|电视剧|番剧)\s*[：:]?\s*(.+)$", t)
    if m:
        kind = "video" if m.group(2) in ("视频", "电影", "电视剧", "番剧") else "music"
        q = m.group(3).strip().strip("《》\"“”'")
        q = re.sub(r"(?:这首歌|这首|歌曲|音乐|视频|电影|电视剧)$", "", q).strip()
        if not q:
            return _media_home(kind)
        r = pc_control.search_media(kind, q, "", prefer_app=True)
        return _reply_media(r, kind)
    # 「在电脑上播放/打开音乐软件播放音乐」无关键词
    if re.search(r"打开.*(?:音乐|视频).*(?:播放|搜索)(?:音乐|视频)?$", t):
        return _media_home("video" if "视频" in t else "music")
    # 播放《歌名》/播放某首歌（不是控制词）
    m = re.fullmatch(r"(?:帮我|给我)?\s*(?:播放|放)\s*[《“\"']?(.+?)[》”\"']?(?:这首歌|这首)?[。.!！]?", t)
    if m and len(m.group(1)) >= 2 and not re.search(r"(?:音乐|视频|歌曲|电影)$", m.group(1)):
        q = m.group(1).strip()
        r = pc_control.search_media("music", q, "", prefer_app=True)
        return _reply_media(r, "music")
    return None


def _reply_media(r: dict, kind: str) -> dict:
    if not r.get("ok"):
        return _res("没搜成：%s" % r.get("error", "打开浏览器失败"), "media_search", data=r)
    return _res("已打开%s搜索「%s」%s。结果页里点一下就能播；要暂停/下一首直接跟我说。" % (
        r.get("service_name", "网页"), r.get("query", ""),
        ("，另外拉起了%s客户端" % r["launched_app"]) if r.get("launched_app") else ""),
        "media_search", data=r)


# ---------- 文件 ----------
def _handle_files(t: str) -> dict | None:
    # 撤销
    m = re.fullmatch(r"(?:撤销|撤回|还原)\s*(?:上一次|刚才|刚才的)?\s*(?:文件)?(?:操作|整理|清理|移动)?\s*([0-9A-Za-z_]+)?[。.!！]?", t)
    if m:
        op_id = (m.group(1) or "").strip() or str(settings_store.get("butler.last_file_op_id", "") or "")
        if not op_id:
            return _res("没有可撤销的文件操作记录。", "files_undo")
        r = butler_files.undo_operation(op_id)
        if not r.get("ok"):
            why = r.get("error") or "；".join(x.get("why", "") for x in r.get("failed", [])[:3]) or "部分没还原成功"
            return _res("撤销没完全成功：%s" % why, "files_undo", data=r)
        return _res("已撤销 %s，还原了 %d 项。" % (op_id, len(r.get("restored", []))), "files_undo", data=r)

    # 整理
    m = re.search(r"(预览)?\s*(整理|分类|归纳)\s*(?:一下)?\s*(?:文件夹|目录)?\s*(.+)$", t)
    if m and ("整理" in t or "分类" in t) and not t.startswith(("整理一下思路", "整理思路")):
        dry = bool(m.group(1))
        tail = m.group(3)
        path = _extract_path(tail)
        if path:
            path = re.sub(r"\s*(?:按类型|按扩展名|按后缀|按日期|按月份|按时间|类型|后缀|日期|时间|吧|一下)+[。.!！]?$", "", path).strip()
            mode = "type"
            if re.search(r"按?日期|按月|时间", t):
                mode = "date"
            elif re.search(r"按?(?:扩展名|后缀)|按ext", t, re.I):
                mode = "ext"
            r = butler_files.organize(path, mode=mode, dry_run=dry)
            if not r.get("ok"):
                return _res("整理没成：%s" % r.get("error"), "files_organize", data=r)
            if dry:
                if not r["ops"]:
                    return _res("这个文件夹里没有可整理的散文件。", "files_organize", data=r)
                names = "、".join("%s→%s" % (x["name"], x["to"]) for x in r["preview"][:8])
                return _res("预览：要移动 %d 个文件（%s%s）。确认要动就说「整理文件夹 %s」。" % (
                    r["count"], names, "…" if r["count"] > 8 else "", path), "files_organize", data=r)
            if r.get("moved_count"):
                settings_store.set("butler.last_file_op_id", r.get("op_id", ""))
            cats = "、".join("%s %d 个" % (k, v) for k, v in r["by_category"].items()) or "无"
            return _res("整理完成：移动 %d 个文件（%s）。操作号 %s，说「撤销」可还原。" % (
                r.get("moved_count", 0), cats, r.get("op_id") or "-"), "files_organize", data=r)
    # 清理
    m = re.search(r"(预览)?\s*(清理|清扫|打扫)\s*(?:一下)?\s*(?:文件夹|目录)?\s*(.+)$", t)
    if m:
        dry = bool(m.group(1))
        path = _extract_path(m.group(3))
        if path:
            path = re.sub(r"\s*(?:吧|一下)+[。.!！]?$", "", path).strip()
            r = butler_files.cleanup(path, dry_run=dry)
            if not r.get("ok"):
                return _res("清理没成：%s" % r.get("error"), "files_cleanup", data=r)
            if dry:
                return _res("预览：发现垃圾文件 %d 个、空目录 %d 个（都会移到 .deskpet_trash，不永久删）。确认清理就说「清理文件夹 %s」。" % (
                    r.get("junk_count", 0), r.get("empty_dir_count", 0), path), "files_cleanup", data=r)
            if r.get("moved_count"):
                settings_store.set("butler.last_file_op_id", r.get("op_id", ""))
            return _res("清理完成：移走垃圾文件 %d 个、空目录 %d 个，都在回收站目录 %s，说「撤销」可还原。" % (
                r.get("junk_count", 0), r.get("empty_dir_count", 0), r.get("trash_dir", "")),
                "files_cleanup", data=r)
    # 复制/移动：把 A 复制到 B
    m1 = re.search(r"(?:帮我|请)?\s*把\s*(.+?)\s*(复制|拷贝|移动)\s*(?:到|至|去)\s*(.+)$", t)
    m2 = None if m1 else re.fullmatch(r"(复制|拷贝|移动)\s+(.+?)\s*(?:到|至|去)\s*(.+)[。.!！]?", t)
    if m1:
        src_raw, act_raw, dst_raw = m1.group(1), m1.group(2), m1.group(3)
    elif m2:
        act_raw, src_raw, dst_raw = m2.group(1), m2.group(2), m2.group(3)
    else:
        act_raw = src_raw = dst_raw = ""
    if act_raw:
        act = "move" if act_raw == "移动" else "copy"
        dest = _extract_path(dst_raw) or dst_raw.strip().strip('"')
        srcs = [s.strip().strip('"') for s in re.split(r"[、|；;]|和", src_raw) if s.strip()]
        r = butler_files.transfer(act, srcs, dest)
        if r.get("done_count"):
            if act == "move" and r.get("op_id"):
                settings_store.set("butler.last_file_op_id", r.get("op_id", ""))
            return _res("%s完成 %d 项，放到 %s。%s" % (
                "移动" if act == "move" else "复制", r["done_count"], r["dest"],
                ("说「撤销」可还原。" if act == "move" else "")), "files_transfer", data=r)
        why = "；".join(x.get("why", "") for x in r.get("errors", [])[:3]) or r.get("error") or "源或目标路径不对"
        return _res("没%s成：%s" % ("移动" if act == "move" else "复制", why), "files_transfer", data=r)
    # 粘贴（按复制到目标处理）
    m = re.fullmatch(r"粘贴\s+(.+?)\s*(?:到|至|去)\s*(.+)[。.!！]?", t)
    if m:
        r = butler_files.transfer("copy", [m.group(1).strip().strip('"')], _extract_path(m.group(2)) or m.group(2).strip())
        if r.get("ok"):
            return _res("粘贴完成 %d 项，放到 %s。" % (r["done_count"], r["dest"]), "files_transfer", data=r)
        why = "；".join(x.get("why", "") for x in r.get("errors", [])[:2]) or r.get("error") or "路径不对"
        return _res("没粘贴成：%s" % why, "files_transfer", data=r)

    # 打开指定路径
    m = re.match(r"^(?:打开|开一下|开)\s*(?:文件夹|目录|文件)?\s*(.+)$", t)
    if m:
        path = _extract_path(m.group(1))
        if path:
            r = pc_control.open_target(path)
            if r.get("ok"):
                return _res("已打开：%s" % path, "files_open", data=r)
            return _res("没打开：%s" % r.get("error", "路径不存在"), "files_open", data=r)

    # 搜索文件
    m = re.search(r"(?:搜索|搜一下|搜|查找|找一下|找|打开)\s*(?:电脑|本机|本地)?(?:上|里)?(?:的)?\s*(文件|文件夹)\s*[：:]?\s*(.+)$", t)
    if not m:
        m = re.search(r"(?:搜索|搜一下|搜|查找|找)\s*(?:电脑|本机|本地)?(?:上|里)?\s*(.+?)\s*(文件|文件夹)[。.!！]?$", t)
        if m:
            query, kindword = m.group(1), m.group(2)
            root = _extract_path(t)
            tail = m.group(0)
        else:
            query = ""
    else:
        kindword = m.group(1)
        tail = m.group(2).strip()
        root = _extract_path(t)
        if root:
            tail = tail.replace(root, "").strip(" ，,。在到里上")
        query = tail.strip()
    if query:
        query = re.sub(r"^(?:叫|名为|名字是)?\s*", "", query)
        query = re.sub(r"(?:的)?\s*(?:文件|文件夹)?[。.!！]?$", "", query).strip().strip("《》\"“”'")
        if root and root in query:
            query = query.replace(root, "")
        query = re.sub(r"^(?:在|到|从|把|找|搜)\s*|\s*(?:在|到|里|上|的|电脑|本机)+$", "", query).strip(" ，,。")
        exts = re.findall(r"\.(pdf|docx?|xlsx?|pptx?|txt|md|jpg|jpeg|png|mp4|mp3|zip|py|js)", t, re.I)
        r = butler_files.search_files(query, root=root or "", exts=exts or None, limit=20)
        if not r.get("ok"):
            return _res("搜索没成：%s" % r.get("error"), "files_search", data=r)
        if not r["items"]:
            return _res("没找到叫「%s」的文件（搜了 %d 个条目）。" % (query, r.get("scanned", 0)), "files_search", data=r)
        best = r["items"][0]
        opened = pc_control.open_target(best["path"])
        others = "\n".join("- %s" % x["path"] for x in r["items"][:5])
        head = "找到 %d 个，已打开最匹配的：%s" % (r["total"], best["path"]) if opened.get("ok") else \
               "找到 %d 个，最匹配的是：%s（没打开成功：%s）" % (r["total"], best["path"], opened.get("error", ""))
        return _res(head + ("\n其他结果：\n" + others if r["total"] > 1 else ""), "files_search", data=r)
    return None


# ---------- 早报 / 晚报 ----------
def _handle_paper(t: str) -> dict | None:
    if not re.search(r"早报|晨报|新闻简报|晚报|大事件|今天的大事|今日大事|今日大事件", t):
        return None
    if t.endswith(("?", "？")) and not re.search(r"^(?:看|来|给我|生成|出|写|今天的?)", t):
        return None
    kind = "evening" if re.search(r"晚报|大事件|今天的大事|今日大事|今日大事件", t) else "morning"
    force = bool(re.search(r"生成|写|出|重做|重新", t))
    day = _day_with_offset(t)
    existing = daily_paper.get_paper(kind, day)
    if existing and not force:
        return _res(existing["text"], "paper_%s" % kind, data={"paper": existing})
    p = daily_paper.generate_paper(kind, day, force=force, use_llm=True)
    if not p.get("ok"):
        return _res("没生成成：%s" % p.get("error"), "paper_%s" % kind)
    return _res(p["text"], "paper_%s" % kind, data={"paper": p})


# ---------- 记账 ----------
def _handle_money(t: str) -> dict | None:
    if re.fullmatch(r"(?:撤销|删掉|删除|撤回)\s*(?:最后|上一|刚才的?)?\s*(?:一|1)?笔?\s*账[。.!！]?", t):
        r = money_book.delete_last()
        if not r.get("ok"):
            return _res(r.get("error", "没有可删的账目"), "money_delete", data=r)
        d = r["deleted"]
        return _res("已删掉上一笔：%s %.2f 元 · %s。" % ("收入" if d["kind"] == "income" else "支出",
                                                    d["amount"], d["note"] or d["raw_text"]), "money_delete", data=r)
    _money_q = re.search(
        r"账本|账目|账单|记账记录|花销|花了多少|用了多少|支出多少|收入多少|本月|这个月|当月|"
        r"^(?:今天|今日|昨天)?\s*(?:一共)?\s*(?:花了|支出|收入|花销)(?:多少|多少钱)?[?？]?$", t)
    if _money_q:
        if re.search(r"怎么记|如何记|记什么|能记什么|怎么用", t):
            return _res("记账这样用：直接说「记一笔 午饭 25元」「今天打车花了32.5」「收到工资8000」。只记你主动报的，不接支付软件。", "money_help")
        if re.search(r"本月|这个月|当月", t):
            today = datetime.date.today()
            s = money_book.summary(start=today.replace(day=1).isoformat(), end=today.isoformat())
            return _res(money_book.format_summary(start=today.replace(day=1).isoformat(), end=today.isoformat()),
                        "money_summary", data=s)
        day = _day_with_offset(t)
        s = money_book.summary(day=day)
        return _res(money_book.format_summary(day=day), "money_summary", data=s)
    if money_book.looks_like_money_report(t) and not re.search(r"多少|账本|账目|账单|记录|汇总|明细", t):
        r = money_book.report_from_text(t)
        if r.get("ok"):
            e = r["entry"]
            reply = money_book.format_entry_reply(e, r.get("day_summary"))
            return _res(reply, "money_add", data=r)
        return None
    return None


# ---------- 日程 ----------
_REPORT_HINT = re.compile(
    r"(?:完成|做完|搞定|写完|提交|交了|解决|正在|还在|在写|在做|在弄|在改|在开|在整理|在测|没做|没完成|未完成|"
    r"还没|没来得及|临时|突发|突然|去了|写了|做了|看了|见了|开了|买了|跑了|聊了|处理了|整理了|修了|学了|"
    r"读了|弄了|改了|打了|试了|测了|进行了|搞了|开了个会)"
)


def _handle_schedule(t: str, now: datetime.datetime | None = None) -> dict | None:
    # 加计划
    m = re.match(r"^(?:帮我|给我|请)?\s*(?:记计划|加待办|加个待办|添加待办)\s*[：:]?\s*(.+)$", t, re.S)
    if not m:
        m = re.match(r"^(?:帮我|给我|请)?\s*(?:今天|今日|明天|昨天)?\s*(?:的)?\s*(计划|待办|安排|任务)\s*(?:是|为|有)?\s*[：:，,]\s*(.+)$", t, re.S)
    if m:
        body = m.group(2) if m.lastindex and m.lastindex >= 2 else m.group(1)
        day = _day_with_offset(t, now)
        r = daily_planner.add_plans_from_text(body, day=day)
        if r.get("ok"):
            names = "、".join(x["title"] for x in r["added"]) or "（都已存在）"
            return _res("记到 %s 的计划里了（新增 %d 项）：%s。完成后告诉我「完成了…」或「把…标记完成」。" % (
                day, r["count"], names), "schedule_plan_add", data=r)
        return _res("没记上计划：%s" % r.get("error", "内容为空"), "schedule_plan_add", data=r)

    # 日程查询
    if re.fullmatch(r"(?:看看|看|查|查一下|说说|总结一下)?\s*(今天|今日|昨天)?\s*(?:的)?\s*(日程|安排|计划|复盘|总结|干了什么|做了什么|做了什么事|进度)(?:呢|怎么样|如何)?[?？]?", t) or \
       re.search(r"(?:今天|今日|昨天)(?:的)?(?:日程|复盘|总结|干了什么|做了什么事)[?？]?$", t):
        day = _day_with_offset(t, now)
        if re.fullmatch(r"(?:今天|今日)?\s*(?:计划|安排)[?？]?", t):
            # 只说「今天计划？」是在问，不是加计划
            pass
        s = daily_planner.summarize(day)
        return _res(daily_planner.format_summary(day), "schedule_summary", data=s)

    # 把 X 标记完成
    m = re.fullmatch(r"(?:把|将)?\s*(.+?)\s*(?:标记为?|标为|设为)?\s*(?:已完成|完成了|做完了|搞定了|完成)[。.!！]?", t)
    if m and not re.match(r"^(?:我)?(?:今天|今日|上午|下午|晚上)", t) and not t.startswith("完成"):
        title = m.group(1).strip(" 「」《》")
        r = daily_planner.complete_plan_by_title(title, day=_day_with_offset(t, now))
        if r.get("ok"):
            return _res("已把「%s」标记为完成。" % r["title"], "schedule_plan_done", data=r)
        return None  # 没匹配到计划就别抢话

    # 报实际进展
    starts_report = bool(re.match(r"^(?:汇报一下|报备一下|记录一下|记一下|跟你说一下|跟你说)[，,：:\s]*(?:我)?(?:今天|今日)?", t)) or \
                   bool(re.match(r"^(?:我)?(?:今天|今日)(?:早上|上午|中午|下午|晚上)?\s*(?:[，,：:\s]+)?.+", t)) or \
                   bool(re.match(r"^(?:我)?(?:早上|上午|中午|下午|晚上)\s*(?:完成|做|写|开|去|正在|还在|临时|突发|突然)", t))
    if starts_report and _REPORT_HINT.search(t) and not re.match(r"^(?:今天|今日)?\s*(?:计划|待办|安排|任务)", t):
        day = _day_with_offset(t, now)
        r = daily_planner.report_actual(t, day=day)
        if r.get("ok"):
            groups = {}
            for a in r["added"]:
                groups.setdefault(a["label"], []).append(a["title"])
            lines = ["%s 的实际进展记好了：" % day]
            for label, titles in groups.items():
                lines.append("- %s：%s" % (label, "、".join(titles)))
            s = daily_planner.summarize(day)
            lines.append("现在：完成 %d，进行中 %d，未完成 %d，突发 %d。" % (
                s["counts"]["actual_done"], s["counts"]["actual_ongoing"],
                s["counts"]["actual_pending"], s["counts"]["actual_unexpected"]))
            return _res("\n".join(lines), "schedule_actual", data=r)
    return None


def handle(text: str, session_id: str = "", now: datetime.datetime | None = None) -> dict | None:
    t = _strip_wake(text)
    if not t or len(t) > 500:
        return None
    # 提醒指令优先于屏幕/体检等泛关键词：避免「提醒我…清理空间/复制到剪贴板」被当成立即执行
    for fn in (_handle_assistant, _handle_reminders, _handle_screen, _handle_system):
        if fn is _handle_reminders:
            try:
                r = fn(t, now=now, session_id=session_id)
            except Exception:
                r = None
        else:
            try:
                r = fn(t)
            except Exception:
                r = None
        if r:
            return r
    for fn in (_handle_files, _handle_media, _handle_paper, _handle_money):
        try:
            r = fn(t)
        except Exception:
            r = None
        if r:
            return r
    try:
        r = _handle_schedule(t, now)
    except Exception:
        r = None
    return r