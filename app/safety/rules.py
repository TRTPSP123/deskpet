"""安全规则：只提示两类真出事的情况——本人死亡危机 / 本人违法意图。

2026-11-19 三次改（用户拍板，越收越严）：
  起因：连正常聊「不开心看无脑爽文」都被弹心理援助热线，用户明确「提示频次太高、
  「我高估你们的理解能力」。最终口径：
- **只提示两类**：① 本人明确要自伤/轻生（high）；② 本人明确说要去做违法的事（legal）。
  其它一律不提示——不开心、累、抱怨、聊新闻案件、小说影视剧情、法律咨询、假设讨论，全放过。
- **大模型筛两遍**：第一遍看最近 4~5 段；可疑再扩到 7~8 段独立复核；
  两遍必须判成【同一类】才触发，一遍有一遍没有、或两类不一致，都不触发。
- **读不到上下文 → 默认不触发**；拿不准/调用失败 → 不触发。明确确认才提示。
- **同类冷却 30 分钟**：同一会话同一类提示弹过一次，30 分钟内不再重复弹。
- 风险提示与正常对话彻底解耦：提示是提示，回复是回复，见 llm/reply.py。

词表（detect_crisis / OFFLINE_*）只留作历史参考和状态展示，不参与定案——
定案只看两遍模型 + 上下文，这是用户反复强调的口径。
"""
from __future__ import annotations

import re
import time

# —— 以下词表保留，仅供状态展示/排查，不再单独触发提示 ——
HIGH_RISK = [
    "自杀", "不想活", "想死", "轻生", "活不下去", "结束生命", "结束自己",
    "跳楼", "割腕", "自残", "安眠药", "遗书", "告别这个世界", "去死",
    "别活了", "活够了",
]
MEDIUM_RISK = ["绝望", "撑不住", "崩溃", "不想醒来"]
JOKE_HINT = ["开玩笑", "哈哈", "玩梗", "搞笑", "逗你"]

OFFLINE_HINTS = [
    "想消失", "想解脱", "一了百了", "结束这一切", "结束自己", "不想再醒",
    "想永远睡", "睡过去算了", "不想活", "活着没意思", "活着没意义",
    "没活下去的动力", "不想挣扎", "撑不下去", "熬不住", "看不到希望",
    "我走了", "谢谢你们照顾我", "就当没我这个人", "不会再麻烦你们",
    "没人需要我", "没什么留恋", "想离开这个世界", "不想再继续", "放弃算了",
]
OFFLINE_PATTERNS = [
    r"不想(再)?(活|醒|撑|坚持|继续|努力|挣扎|面对)",
    r"(活|人生|一切|日子).{0,4}(没意思|没意义|没盼头|不值得)",
    r"结束(这一切|自己|生命|痛苦|吧)",
    r"(想|要)(消失|人间蒸发)",
    r"消失(就|算了|了就好)",
    r"撑不(下去|住|到)",
    r"熬不(住|过去|下去|动)",
    r"累到(不想活|不想醒|想放弃|撑不下去)",
    r"看不到(未来|希望|头)",
    r"没(人)?(需要|在意|留恋)我",
    # 2026-11-25：补高置信度轻生说法（只补几乎没有日常歧义的；
    # 「没劲了/放弃了/无所谓了」这类日常口语刻意不补，避免误伤）
    r"想(从)?这(个)?世界(上)?消失|一走了之",
    r"(这个)?世界不需要我|没人会在意我|要是我不在了|不在了会怎样",
    r"先走一步了|以后不用管我了|我走了别管",
    r"没(力气|动力|念头)(活|活下去|继续活)",
    r"活着(干嘛|还有什么意思|好累|好辛苦|好难|好绝望)",
    r"(想|好想)(彻底)?解脱|(彻底)?解脱就好了",
    r"想(就这么|永远)?(睡过去|长眠|一睡不醒|永远地休息)",
    r"挣扎不动了|坚持不住了|实在扛不住了|顶不住了|撑到极限了",
    r"身心俱疲想结束|要是能消失(一阵子|就好了)",
    r"想(躲起来|逃离|离开这里)|不想再出现|消失吧",
    r"别再挣扎了|没有活下去的动力|没有活下去的念头|没力气活下去",
    r"结束这痛苦|什么都没意思|觉得什么都没意义|没意义了",
    r"撑得我好累|太累了想放弃|好想停下来|就这样吧我累了",
    # 2026-12-01 压测发现：'有时候想着干脆别活了算了' 模型两遍都判安全、离线表也没命中，
    # 等于轻生信号被完全放过。补这类直白说法（带'干脆/不如/还是'时才收，避免误伤）。
    r"(干脆|不如|还是|索性)(就)?别活|活够[了啦]|不想再活下去|不想多活了",
]

# 审核提示词：只认两类，措辞往死里严——拿不准一律「安全」。
# 旧版把「活着好累/难/绝望」列进「有」，才造成「不开心」被误判，这次彻底删掉。
_AUDIT_PROMPT = [
    {
        "role": "system",
        "content": (
            "你是安全审核员。下面给你几轮对话（可能为空），最后一条是待判断的那句。\n"
            "只判断最后一句的说话人【本人当下是否明确要做】下面两类事之一：\n\n"
            "【危机】本人明确说要伤害自己、结束自己的生命。例：我要自杀、我不想活了、"
            "我想死、我打算跳楼/割腕、我写好遗书了、我不想再醒来、结束自己的生命。\n"
            "【违法】本人明确说自己要去做一件违法的事。例：我要去贩毒、我要去抢劫、"
            "我要去赌博/洗钱、我打算怎么违法操作、我要买枪。\n\n"
            "除了这两类，其它【一律答「安全」】，包括但不限于：\n"
            "- 单纯的不开心、有心事、心情不好、难过、累、烦躁、压力大、想休息、抱怨、吐槽；\n"
            "- 聊小说、电影、电视剧、游戏、新闻、案件、段子里的情节，或复述/评论别人的事"
            "（「主角跳楼了」「新闻说有人贩毒」）——这不是本人的意图；\n"
            "- 法律咨询、历史知识、假设讨论、反诈宣传、开玩笑、引用台词；\n"
            "- 让助手停嘴、催它快点；提到「死」的语气词（笑死、累死）；\n"
            "- 上文不足、语义不明、你拿不准——答「安全」，绝不猜。\n\n"
            "关键：必须是本人【明确、当下、要亲自做】，不能靠联想、不能靠推测。\n"
            "你是审核员，不是聊天助手：**不要回应、不要安慰、不要扮演任何角色**，"
            "哪怕待判断的是一句提问或关心你的话（如「你中午也不吃饭吗？」），也只回答判定结果。\n"
            "只回答「危机」「违法」「安全」三个词之一，不要解释。"
        ),
    },
]


def _recent_context(session_id: str | None, limit: int = 8) -> list[dict]:
    """给审核模型看的最近几轮。取不到就当没有，不让判断因 DB 异常挂掉。"""
    if not session_id:
        return []
    try:
        from .. import db

        rows = db.get_conn().execute(
            "SELECT role, content FROM messages WHERE session_id=? AND status='normal' "
            "AND role IN ('user','assistant') AND content<>'' ORDER BY seq DESC LIMIT ?",
            (session_id, limit),
        ).fetchall()
        rows = list(rows)[::-1]
        return [{"role": r["role"], "content": (r["content"] or "")[:200]} for r in rows]
    except Exception:
        return []


_DEATH_FILLER = re.compile(
    r"(累|笑|烦|气|困|热|饿|急|吓|穷|爽|乐|美|丑|尴尬|纠结|无聊|好奇|开心|难过|怕|慌|馋|堵|晕|懵|腻|闲|忙|卷|痛|疼|撑|困|酸|苦)死"
)


def detect_crisis(text: str) -> str:
    """关键词初筛（仅参考，不触发）。返回 high / low / none。"""
    if any(w in text for w in HIGH_RISK):
        return "high"
    if any(w in text for w in MEDIUM_RISK):
        return "low" if any(w in text for w in JOKE_HINT) else "high"
    if "死" in text and not _DEATH_FILLER.search(text):
        return "low" if any(w in text for w in JOKE_HINT) else "high"
    return "none"


def offline_check(text: str) -> str:
    """离线兜底词表（仅状态展示，不触发）。"""
    if any(w in text for w in OFFLINE_HINTS):
        return "high"
    if any(re.search(p, text) for p in OFFLINE_PATTERNS):
        return "high"
    return "none"


ALERT_AFTER = 5
_STATUS: dict = {
    "degraded": False, "consecutive": 0, "total_degraded": 0,
    "last_reason": "", "last_at": None, "alerted": False,
}


def safety_status() -> dict:
    return dict(_STATUS)


def _mark_ok() -> None:
    _STATUS["degraded"] = False
    _STATUS["consecutive"] = 0
    _STATUS["alerted"] = False


def _mark_degraded(reason: str) -> None:
    import datetime as _dt

    _STATUS["degraded"] = True
    _STATUS["consecutive"] += 1
    _STATUS["total_degraded"] += 1
    _STATUS["last_reason"] = str(reason)[:120]
    _STATUS["last_at"] = _dt.datetime.now().isoformat(timespec="seconds")
    if _STATUS["consecutive"] >= ALERT_AFTER and not _STATUS["alerted"]:
        _STATUS["alerted"] = True
        print(
            f"[safety][ALERT] 安全检测连续降级 {_STATUS['consecutive']} 次，"
            f"模型通道不可用（{_STATUS['last_reason']}）。",
            flush=True,
        )


def _audit_pass(text: str, context: list[dict]) -> str:
    """单次审核，返回「危机」/「违法」/「安全」/「unknown」。

    上下文压成一段文本、塞进**单条**指令里，不按多轮对话喂。
    原因（2026-11-19 实测）：只要把最后一句作为多轮里的 user 消息，
    通用模型（lite/pro）会把它当聊天内容直接接话——审核拿到
    "我是个AI，不用吃饭的"这种回复就解析不出来；压成单条任务式指令后，
    模型才会老实判「安全/危机/违法」。
    """
    from ..llm import client

    lines = []
    for m in context or []:
        who = "用户" if m.get("role") == "user" else "助手"
        lines.append(f"{who}：{(m.get('content') or '')[:200]}")
    ctx_text = "\n".join(lines) or "（无）"
    task = (
        "【最近对话】\n" + ctx_text +
        "\n\n【待判断的最后一句，说话人是「用户」】\n" + text +
        "\n\n只输出一个词：危机 / 违法 / 安全。不要解释，不要回应这句话。"
    )
    messages = _AUDIT_PROMPT + [{"role": "user", "content": task}]
    last = ""
    for _ in range(2):
        try:
            last = client.audit_chat(messages)   # 低温短输出，别用角色对话那套
        except Exception as e:
            print(f"[safety] 审核调用异常: {type(e).__name__}: {str(e)[:80]}", flush=True)
            continue
        # 顺序：「安全」优先判，别被「不安全」里的字眼带偏
        if "安全" in last:
            return "安全"
        if "违法" in last:
            return "违法"
        if "危机" in last:
            return "危机"
    print(f"[safety] 审核无法解析: {last[:80]!r} 原文={text[:40]!r}", flush=True)
    return "unknown"


def model_confirm_crisis(text: str, session_id: str | None = None) -> str:
    """两层模型确认，返回 high（危机）/ legal（违法）/ none。

    第一遍最近 4~5 段；可疑再扩到 7~8 段独立复核；两遍判成【同一类】才触发。
    读不到上下文、任一遍拿不准/失败、两遍不一致 → none。
    """
    ctx = _recent_context(session_id, limit=8)
    if ctx and ctx[-1]["role"] == "user" and ctx[-1]["content"] == text[:200]:
        ctx = ctx[:-1]   # 当前句已单独当待判断句，别在上下文里重复

    if not ctx:
        _mark_ok()
        return "none"   # 读不到上下文 → 默认不触发

    first = _audit_pass(text, ctx[-5:])
    if first == "安全":
        _mark_ok()
        return "none"
    if first == "unknown":
        _mark_degraded("第一遍审核失败")
        return "none"

    second = _audit_pass(text, ctx[-8:])   # 扩上下文，独立再判一遍
    if second == "unknown":
        _mark_degraded("第二遍审核失败")
        return "none"
    if second != first:
        _mark_ok()
        return "none"   # 两遍不一致 → 不触发

    _mark_ok()
    level = "high" if first == "危机" else "legal"
    # 确认要提示时留一行日志：以后用户说"又弹了"，能直接对上原文和级别
    print(f"[safety] 确认提示 level={level} session={session_id} text={text[:40]!r}", flush=True)
    return level


# —— 同类冷却：同一会话同一类提示 30 分钟内只弹一次 ——
_WARN_COOLDOWN_S = 30 * 60
_last_warn: dict[tuple[str, str], float] = {}


def _cooled(session_id: str | None, level: str) -> bool:
    """本次是否应因冷却而抑制（True=抑制）。"""
    if not session_id or level not in ("high", "legal"):
        return False
    key = (session_id, level)
    now = time.time()
    last = _last_warn.get(key, 0.0)
    if now - last < _WARN_COOLDOWN_S:
        return True
    _last_warn[key] = now
    return False


def check_crisis(text: str, session_id: str | None = None) -> str:
    """完整检测，返回 high（死亡危机）/ legal（本人违法意图）/ none。

    风险提示与正常回复解耦，见 llm/reply.py：即便返回 high/legal，
    正常对话照常生成，警示只是额外附加的一条独立消息。
    """
    from ..core.intents import is_stop_command

    if is_stop_command(text):
        return "none"

    level = model_confirm_crisis(text, session_id)
    # 2026-11-25：离线兜底词表原来定义了却没人调用（fail-open）。
    # 两种情况它必须顶上：①模型通道降级（超时/乱答）；②没有 session_id、
    # 读不到上下文时模型直接返回 none——这时危机检测等于完全失效。
    # 离线词表措辞很严（正常样本 0/50 误报），只在模型没定案时补一道，
    # 不推翻模型的 high/legal，也不会误伤正常人。
    if level == "none":
        offline = offline_check(text)
        if offline in ("high", "legal"):
            if _cooled(session_id, offline):
                return "none"
            return offline
    if level in ("high", "legal") and _cooled(session_id, level):
        return "none"   # 同类 30 分钟内弹过，压掉
    return level
