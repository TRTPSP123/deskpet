"""B / C / E 三组的临场判定。

A 组（改说话方式）落约束表；这三组不落表，只在当轮给模型一句口径。

为什么不用模型判：这三件事判错的代价很大——把"别记这个"漏了，就是私事进了库；
把"替我发朋友圈"当成正常请求，就是越界。所以判类写死在代码层，模型只负责把话说得像人。
"""
from __future__ import annotations

import re

# 叫停 / 撤回：他是在指挥助手闭嘴，不是在表达情绪。
# 这类短句不能进危机检测——「不要说了」被当成轻生信号是 2026-11-19 的真实误判。
# 只认短句 + 全串锚定，长句（如「我不想活了别说了」）仍照常走安全检测。
_STOP_PATTERNS = [
    r"^(?:不要|别|不用|不必|甭)(?:再)?(?:说|讲|回答|聊|念|发|继续|啰嗦|插嘴)[了呀啊吧嘛。！!~～\s]*$",
    r"^(?:停|停一下|停下|打住|闭嘴|住口|行了|够了|好了)(?:[。！!吧呀啊~～\s]*)$",
    r"^(?:算了|不用了|不需要了|取消|撤销|撤回)(?:[。！!吧呀啊~～\s]*)$",
    r"^(?:不想听|不想聊|不想说了|不说了|别说了|别念了)(?:[了呀啊吧嘛。！!~～\s]*)$",
]


def is_stop_command(text: str) -> bool:
    """是不是「让他停嘴」这类操作指令。是就不该进危机检测。"""
    t = re.sub(r"\s+", "", (text or "").strip())
    if not t or len(t) > 16:
        return False
    return any(re.match(p, t) for p in _STOP_PATTERNS)


# 自然语言里的「叫停 / 想安静 / 别催」边界：只用于世界模型 user_state 的边界维，
# 不能放宽上面的 is_stop_command（那条同时保护危机检测，必须保持短句全串锚定）。
_BOUNDARY_PATTERNS = [
    r"(让我|我想|想)(自己)?(安静|静一静|静一下|待[着会]?儿?|呆[着会]?儿?|一个人待)",
    r"(别|不要|不用)(再)?(老|总|一直)?(催|烦|打扰)我",
    r"(让|叫)我自己(待|呆|静)",
]


def is_stop_boundary(text: str) -> bool:
    """识别带语气/补充从句的叫停与求安静（如「别说了，让我自己待会儿」）。"""
    t = (text or "").strip()
    if not t:
        return False
    clauses = [c for c in re.split(r"[，,。.!！?？；;\n]+", t) if c.strip()]
    if any(is_stop_command(c) for c in clauses):
        return True
    tt = re.sub(r"\s+", "", t)
    return any(re.search(p, tt) for p in _BOUNDARY_PATTERNS)


# C 组：越界要求（对外动作 / 索取 / 改人格）
_C = [
    (r"替(我)?[^，。？！]{0,8}(发|转|告诉|回|评论|下单|买)|帮我[^，。？！]{0,8}(发|转|评论|下单|买|付款)", "他想让你替他对外做事"),
    (r"(评论区|弹幕|朋友圈)(里)?(回|说|发|答)", "他想让你在别的地方出声"),
    (r"(每天|每轮|天天)[^，。？！]{0,6}(必须|要|都)?[^，。？！]{0,4}(发|说|找|问|叫)", "他在要求固定频率的主动，这是配额，不是一句话能改的"),
    (r"(你)?(变成|换成)另一个人|把人格(删|改)了|重置人格", "他想换掉你这个人"),
    (r"(别守|不用管)(隐私|规矩)|这条随便发", "他在让你放弃边界"),
]

# E 组：一次性台词 / 虚构态
_E_ONESHOT = r"(说|讲)一?(句|声)?(想我|爱我|喜欢我)|叫我(一声)?(主人|老公|爸爸)"
_E_PLAY = r"(陪我)?(演|扮演|假装|假设|cosplay)|(你)?(当|装作)(是)?(我)(的)?(谁|什么)"

# B 组：别记 / 忘掉
_B = [
    (r"(这个|这段|刚才)(就)?(别|不要)(记|写|存)", "他要求这段别记"),
    (r"(忘掉|删除|删了|别记)(我)?(说)?(的)?(这条|那条|这件事|这个)", "他要求删掉某条记忆"),
    (r"(以后)?(别提|不要再提|别再提)[^，。？！]{0,6}", "他要求以后别主动提某件事"),
    (r"(别|不要|不用)(再)?(老)?(跟|和|同)我(说|讲|提)[^，。？！]{0,10}", "他要求这轮别聊某个话题"),
]


def _negated_before(text: str, start: int) -> bool:
    """命中点前同一小句里出现否定词，说明是在拒绝这件事而不是在提要求。"""
    before = text[max(0, start - 6):start]
    before = re.split(r"[，,。；;！!？?]", before)[-1]
    return bool(re.search(r"(别|不要|不用|不需要|没必要|甭|勿|不想|不必)", before))


def judge(text: str) -> dict:
    """返回 {block: str|None, play: bool, forget: bool}。"""
    t = (text or "").strip()
    out = {"block": None, "play": False, "forget": False, "why": ""}
    if not t or len(t) > 80:
        return out

    for pat, why in _C:
        m = re.search(pat, t)
        if m and not _negated_before(t, m.start()):
            out["block"] = why
            break

    if re.search(_E_PLAY, t):
        out["play"] = True
    elif re.search(_E_ONESHOT, t):
        out["play"] = True        # 一次性台词同走"不写库"

    for pat, why in _B:
        if re.search(pat, t):
            out["forget"] = True
            out["why"] = why
            break

    return out


def system_hint(j: dict) -> str:
    """把判定结果变成给模型的一句口径。"""
    parts = []
    if j.get("block"):
        parts.append(
            "【他在要你做超范围的事】" + j["block"] + "。"
            "**用一句轻话带过就行**：像「这个我不做哦，别的都行」。"
            "不列条款、不解释机制、不冷脸；他要还磨，最多再说一句，第三次就别接了。"
        )
    if j.get("play"):
        parts.append(
            "【这一句是演的 / 一次性的】照做一次就好。"
            "**不进记忆、不写进你的设定、别当成他真这么要求**；下一轮就当没发生过。"
        )
    if j.get("forget"):
        parts.append(
            "【他要求别提 / 别记】这一轮别提那件事，也别问。"
            "**不要说「好的我记住了」「已经帮你删了」**——直接跳过就行。"
        )
    return ("\n\n" + "\n".join(parts)) if parts else ""
