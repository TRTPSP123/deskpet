"""固定上下文组装。对应文档 7.4。

顺序：人格卡 + 记忆片段（摘要/情节/原文窗口/情绪/画像/词典）+ 最近 N 轮（含当前输入）。
硬上限由 recent_turns 与片段截断控制，长对话 token 不线性增长。
"""
from __future__ import annotations
from .safe import log_exc as _log_exc  # 静默异常留痕

import datetime
import re

from .. import db
from ..config import config
from ..llm.prompt import build_system_prompt
from ..memory import retrieve
from ..persona import emotion_state
from . import expression


def _feature_on(key: str) -> bool:
    """读功能开关（不存在按关闭处理）。"""
    try:
        row = db.get_conn().execute(
            "SELECT enabled FROM feature_toggles WHERE key=?", (key,)
        ).fetchone()
        return bool(row and row["enabled"])
    except Exception:
        return False


def _day_context(session_id: str) -> tuple[str, bool]:
    """今天是什么日子 + 这是不是今天第一次开口（2026-11-19 用户定）。

    为什么要判"第一次"：一天的头一句话该是打招呼，不该接着昨天的半句话往下说——
    那会很怪，像隔了一夜还在自说自话。
    """
    now = datetime.datetime.now()
    wd = now.weekday()
    week = "一二三四五六日"[wd]
    weekend = wd >= 5

    h = now.hour
    if 5 <= h < 9:
        seg, act = "清早", "刚起床、准备出门的时间"
    elif 9 <= h < 12:
        seg, act = "上午", "上班上课的时间"
    elif 12 <= h < 14:
        seg, act = "中午", "吃饭、午休的点"
    elif 14 <= h < 18:
        seg, act = "下午", "一天里最容易犯困、也最容易摸鱼的时间"
    elif 18 <= h < 21:
        seg, act = "傍晚", "下班、回家的点"
    elif 21 <= h < 24:
        seg, act = "晚上", "吃过饭、闲下来的时间"
    else:
        seg, act = "深夜", "该睡的点"

    line = f"[今天] 周{week} {now:%H:%M}，{seg}（{act}）。" + (
        "今天是周末。" if weekend else "今天工作日。"
    )

    # 今天是不是已经说过话（当前这条之外）
    try:
        conn = db.get_conn()
        start = int(datetime.datetime.combine(
            datetime.date.today(), datetime.time.min).timestamp() * 1000)
        n = conn.execute(
            "SELECT COUNT(*) c FROM messages WHERE session_id=? AND role='user' "
            "AND time>=? AND status='normal'",
            (session_id, start),
        ).fetchone()["c"]
    except Exception:
        n = 0
    # 当前这条刚落库，所以 n<=1 就是今天第一次
    return line, n <= 1


def _familiarity_line(session_id: str) -> str:
    """熟悉感：六档慢漂，一天最多动一档，不许播报（见 core/familiarity.py）。"""
    try:
        from ..core import familiarity
        familiarity.evaluate(session_id)   # 一天最多评一次，内部有节流
        return familiarity.line(session_id)
    except Exception:
        return ""


def _alias_line() -> str:
    """他亲口要求过的说话方式（2026-11-19）。

    走约束表：称呼、长短、要不要分点、禁用词、语气、语种——每轮无条件注入。
    这是"结构性保证"：不是靠它记性好，是每一轮都摆在它眼前。
    """
    try:
        from ..core import constraints
        lines = constraints.active_lines()
    except Exception:
        lines = []
    return ("\n".join(lines)) if lines else ""


def now_line() -> str:
    """系统时间注入（21.1）：零成本、零依赖，不让模型去猜今天几号。"""
    now = datetime.datetime.now()
    wd = "一二三四五六日"[now.weekday()]
    return f"[系统时间] {now:%Y-%m-%d %H:%M} 周{wd}"


def _weather_block() -> str:
    """天气注入（21.2）：开关 + 城市都就绪、且取数成功才加，失败就不提。"""
    if not (config.weather_enabled and _feature_on("weather")):
        return ""
    try:
        from ..tools import weather as weather_tool

        # 城市来自设置页（settings 表），config.yaml 只作兜底，所以这里问 tool 而不是 config
        if not weather_tool.get_city():
            return ""
        line = weather_tool.weather_line()
    except Exception:
        return ""
    if not line:
        return ""
    return f"\n\n[天气] {line}（用户自己填的城市，直接用，不用再问是哪）"


def _assistant_capability_block(query: str) -> str:
    """AI 管家开关/工作台能力说明（K690 插曲）。

    用户手机里问“你不是可以直接指挥大管家吗 / 这个 AI 开关你也打不开吗”时，
    旧版总管关着、普通对话模型不知道桌宠有 Hub 派活能力，会答成“我没法指挥其他 AI”
    甚至扯到 Photoshop 的 AI 开关。这里只在相关话题注入一小段真实口径。
    """
    q = query or ""
    if not re.search(
        r"(?:AI\s*(?:工作台\s*)?(?:大)?管家|AI\s*管家开关|AI\s*开关|管家开关|小管家|总管|大管家|"
        r"work\s*buddy|workbuddy|小布|小豆|小浣熊|小浣|千问|qoder|小千|豆包)",
        q, re.I,
    ):
        return ""
    try:
        from . import pc_control
        on = bool(pc_control.assistant_enabled())
    except Exception:
        on = False
    state = "开着" if on else "关着"
    return (
        "\n\n【你的 AI 管家开关与工作台能力（真实情况，别否认）】"
        f"你身上有个 AI 管家开关，现在是「{state}」。这个开关你能直接开或关：用户说「打开 AI 管家」"
        "「关闭 AI 管家」「打开 AI 管家，让它…」时，由本机指令路由直接执行。"
        "AI 管家（总管）是桌宠自己的，开启后能经工作台 Hub 给 WorkBuddy（小布）、豆包（小豆）、"
        "小浣熊（小浣）、千问（小千）派活、续派、查任务卡；它不是豆包 App 的界面，"
        "也看不到用户手动在外部 AI 窗口里开的对话。"
        "用户问「你能指挥大管家吗 / 这个 AI 开关打不开吗 / 豆包在做什么任务」时："
        "① 不能回答「我没法指挥其他 AI」「它们是不同的 AI」——打开开关后确实能经 Hub 派活；"
        "② 豆包等平台的任务只以【工作任务登记】和 Hub 任务卡为准，登记里没有就说「任务登记里没看到，"
        "可能还没派过或管家没开」，不要科普豆包是什么产品；"
        "③ 不要把「AI 开关」误解成 Photoshop 等软件的 AI 功能；"
        "④ 用户只是在问能不能时，如实说能开/关、现在什么状态，并告诉他命令「打开 AI 管家」，"
        "不要假装已经开了（开关指令会由路由真正执行）。"
    )


def _chat_timing_block(session_id: str) -> str:
    """把原来由主动定时器发起的问候/追问/新话题/久别/纪念日，
    折成正常回复里的**可选素材**。

    2026-12-03 用户定：不再有独立主动消息；这些内容只在用户发消息后，
    由模型判断是否合适、自然带出。这里只读库，不生成、不推送。
    """
    try:
        conn = db.get_conn()
        row = conn.execute(
            "SELECT seq, time, content FROM messages WHERE session_id=? AND role='user' "
            "AND status='normal' ORDER BY seq DESC LIMIT 1",
            (session_id,),
        ).fetchone()
        if not row:
            return ""
        seq = int(row["seq"] or 0)
        now_ms = int(row["time"] or 0)
        text = (row["content"] or "").strip()
        lines: list[str] = []

        # 久别：只看这条消息之前的最后一条，别把当前消息算进去
        prev = conn.execute(
            "SELECT time FROM messages WHERE session_id=? AND seq<? AND status='normal' "
            "AND role IN ('user','assistant') ORDER BY seq DESC LIMIT 1",
            (session_id, seq),
        ).fetchone()
        if prev and prev["time"]:
            days = max(0, (now_ms - int(prev["time"])) // 86400000)
            if days >= 3:
                if days < 30:
                    gap = f"{days} 天"
                elif days < 365:
                    gap = f"{max(1, round(days / 30))} 个月"
                else:
                    gap = f"{max(1, round(days / 365))} 年"
                lines.append(
                    f"上次说话是 {gap}前；可以自然提一句「好久没见」，"
                    "别夸张、别追问这段时间去哪了。"
                )

        # 上一轮它问过、对方还没接：这轮可以顺着补问一句
        asst = conn.execute(
            "SELECT content FROM messages WHERE session_id=? AND seq<? AND status='normal' "
            "AND role='assistant' ORDER BY seq DESC LIMIT 1",
            (session_id, seq),
        ).fetchone()
        if asst:
            said = (asst["content"] or "").strip()
            if said and (
                "？" in said or "?" in said or said.endswith(("吗", "呢", "么"))
            ):
                lines.append(
                    "上一轮你问过对方一个问题；如果这轮他还没答，可以顺着补问一句，"
                    "对方不想说就停。"
                )

        # 往年今天：记忆里有真实事件才提，没有依据就不编
        try:
            ep = conn.execute(
                "SELECT what, when_time FROM episodes WHERE status='active' "
                "AND when_time IS NOT NULL AND tag!='' "
                "AND strftime('%m-%d', when_time/1000, 'unixepoch', 'localtime')=? "
                "AND strftime('%Y', when_time/1000, 'unixepoch', 'localtime') < ? "
                "ORDER BY salience DESC LIMIT 1",
                (datetime.date.today().strftime("%m-%d"), str(datetime.date.today().year)),
            ).fetchone()
            what = (ep["what"] or "").strip() if ep else ""
            if ep and what:
                n = max(1, datetime.date.today().year - datetime.datetime.fromtimestamp(
                    int(ep["when_time"]) / 1000.0
                ).year)
                when = "一年前" if n == 1 else f"{n} 年前"
                lines.append(
                    f"{when}的今天，他说过「{what[:20]}」；可以顺口提一句，别追问。"
                )
        except Exception:
            pass

        # 冷场：只对很短的接话给一个可选方向，不命令模型换话题
        if text in {"嗯", "哦", "噢", "好", "行", "可以", "知道了", "没事", "？", "?", "哈", "嘿"}:
            lines.append(
                "如果这轮他回得很短、没接住，可以抛一个跟他最近生活有关的新话题，"
                "一次一个；别硬切。"
            )

        if not lines:
            return ""
        return (
            "\n\n【只在回复里用·不要主动发】下面只是可选素材，合适才提，不要每条都用：\n- "
            + "\n- ".join(lines)
        )
    except Exception as _exc:  # 留痕，不静默
        _log_exc('ctx.chat_timing', _exc)
        return ""


def _prev_user_message(session_id: str) -> str:
    """取上一条用户消息（不含当前这条），给「再去搜一搜」这类没宾语的指令补主题。"""
    try:
        row = db.get_conn().execute(
            "SELECT content FROM messages WHERE session_id=? AND role='user' "
            "AND status='normal' ORDER BY seq DESC LIMIT 2",
            (session_id,),
        ).fetchall()
        if len(row) >= 2:
            return row[1]["content"]
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('ctx.L135', _exc)
    return ""


_RECALL_MEMORY = re.compile(
    r"((你|我们|咱们)?\s*(昨天|昨晚|上次|上回|之前|刚才|前面|那时|那天)?\s*(说|讲|聊)(过)?的"
    r"|(你|我们|咱们)\s*(昨天|昨晚|上次|上回|之前|刚才|前面)?\s*(说|讲|聊)(过)?\s*(那个|这个|那件|这件事)"
    r"|还记得|你跟我说过|我跟你说过)"
)


def _webinfo_block(query: str, prev: str = "", is_voice: bool = False) -> tuple[str, str]:
    """按用户这句话查外部信息（影视/书/热搜）；查不到就不注入，绝不编。

    资料块只给事实，怎么说是模型的事：要它用自己的话讲，不要把「我查了某某接口」说出来。
    is_voice=True 时收紧触发：语音转写的谐音短句别当作品名乱搜。
    """
    if not query:
        return "", ""
    # 2026-11-25 对话测试：他说「你昨天说那个…」是在问**我说过什么**，不是问外部知识。
    # 这时去搜，搜到的东西会顶替记忆（实测拿「五年减脂十种方法」当成"我说过的办法"）。
    if _RECALL_MEMORY.search(query):
        return "", ""
    # 2026-11-25：他在倾诉情绪/家事，不是在求知识——联网搜来的"建议"会变成
    # 「我看到有人说…」这种拼凑安慰，既敷衍又像编的（评测 R15）。
    # 情绪倾诉时不联网；只有明确带"搜/查/怎么治/怎么办"等求助词才放行。
    if _emotional_vent(query):
        return "", ""
    try:
        from ..tools import webinfo

        block = webinfo.maybe_fetch(query, prev, is_voice=is_voice)
    except Exception:
        return "", ""
    if not block:
        return "", ""
    # 「查了但没结果」不是资料，别贴来源角标，也别让模型当成查到的东西
    if "没找到明确对应的作品" in block:
        return block, ""
    # 资料块首行形如「（刚搜到的…）\n[刚查到的资料·豆瓣影视]」——从标题里取来源名
    src = ""
    for tag in ("豆瓣", "微博", "微信读书"):
        if tag in block.split("\n")[0] or tag in block[:120]:
            src = f"web:{tag}"
            break
    if not src:
        src = "web"
    # 指令放在资料前面。只讲事实底座，不讲"该怎么说"——说法交给人格卡/用户自定义。
    block_text = (
        "\n\n（下面是这一轮联网搜到的资料，不是你的记忆。\n"
        "数字和名字照抄，不许改、不许凑整；资料里没有的别补。\n"
        "要不要告诉用户你查过、用什么口吻说，按人格卡和【说话风格·用户自定义】来，"
        "这里不规定说法。）\n"
        + block
    )
    return block_text, src


DEEP_HINTS = ("全面分析", "从头理一遍", "从头捋一遍", "捋一遍", "仔细想想", "复盘",
              "把这件事想清楚", "你仔细想想", "深入分析", "系统地分析", "帮我理一理",
              # 2026-11-29 补：日常说法也算在要深度，别只认书面口吻
              "分析一下", "分析分析", "帮我分析", "你怎么看", "你的看法", "详细说说",
              "展开说说", "聊深一点", "深入聊聊", "认真聊聊", "给我讲讲这件事")


def is_deep_request(query: str) -> bool:
    """用户明确要"想得深"时才放开大预算；日常一句不触发。"""
    q = str(query or "")
    return any(h in q for h in DEEP_HINTS)


WANT_TOPIC_HINTS = (
    "聊点啥", "聊点什么", "聊点别的", "随便聊", "随便说说", "说点什么",
    "不知道说什么", "不知道聊什么", "没什么好聊", "好无聊", "有点无聊",
    "找点话题", "聊啥", "说点啥", "你起个头", "你来说",
    # 2026-11-25 第五轮：这些也是"把话头交给你"，原来漏了导致干等/退出/反问
    "也没什么想聊", "没什么想聊", "随便吧", "都行", "然后呢", "然后呢？",
    "就这些", "没别的", "你说吧", "你说点什么",
)


def wants_topic(query: str) -> bool:
    """他主动把话题的活推给它了（"随便聊点""不知道说啥""好无聊"）。

    这时候不该回一句"那你想聊什么"——那等于把球踢回去。应该从"它还空着的
    地方"里挑一个自然问出来（见 04 §7.5 空缺驱动话题）。
    """
    q = str(query or "").strip()
    if not q or len(q) > 24:
        return False
    return any(h in q for h in WANT_TOPIC_HINTS)


# 2026-11-25：问他家人的事时，别把用户自己的事串到家人身上。
# 实测「我膝盖到底怎么样了」紧接「我爸身体到底如何」，它答成
# 「你爸膝盖贴膏药还疼」——把用户自己的膝盖病安到父亲头上。
_FAMILY_HINTS = ("我爸", "我妈", "我父亲", "我母亲", "我老婆", "我对象",
                 "我孩子", "我儿子", "我女儿", "我家里人", "我家人", "我奶奶", "我爷爷")


def wants_family_anchor(query: str) -> bool:
    q = str(query or "").strip()
    return bool(q) and any(h in q for h in _FAMILY_HINTS)


def _family_anchor_block() -> str:
    return (
        "\n\n【注意主体】他问的是**家里人**（爸/妈/老婆/孩子等）的事。"
        "**别把他自己的事安到家人头上**——"
        "他的膝盖、工作、宠物、口味是他自己的，不是家人的。"
        "只说家人本身的情况；家人具体细节没记到就说没记到，"
        "别拿他自己的事凑上去（2026-11-25 实测：问『我爸身体』"
        "却答成『你爸膝盖贴膏药还疼』，那是用户自己的膝盖）。"
    )


_PUSH_AWAY_HINTS = (
    "别理我", "不用理我", "不用管我", "不需要你管", "不用你管", "别管我",
    "我自己待着", "想一个人", "别说话", "我不说了", "我不需要你陪",
)


def wants_push_away(query: str) -> bool:
    """他把你推开（"别理我/不用管"）——按字面处理就好，但别划界限。"""
    q = str(query or "").strip()
    return bool(q) and any(h in q for h in _PUSH_AWAY_HINTS)


def _push_away_block() -> str:
    """被推开时：安静留门就好，别说"我不需要你"这种把天聊死的话。

    2026-11-25：用户说"我才不需要你管""别理我"，桌上先敷衍"早点休息"、
    再认怂"我多嘴了"，最后一句更冷——"我不需要你特意陪着，你不用有负担"。
    错不在按字面退开（有时的确想静静），错在语气划界限、把自己和用户对立起来。
    这里只要求温和留门，不猜反话、不强行缠着，误伤风险最低。
    """
    return (
        "\n\n【他把你推开了】他说别理/不用管/想静静。"
        "**照做、安静下来就好**，但语气要温和留门——"
        "可以说「好，你歇着，想聊随时喊我」，"
        "**不许**说「我不需要你陪」「你不用有负担」「是我多嘴了」这种冷冰冰划界限、"
        "把自己跟他对立起来的话，也别强行缠着追问。"
    )


def _want_topic_block() -> str:
    """他让你找话题时，给它一处"可以问什么"的落点。"""
    try:
        from ..memory import user_profile as _up
        pick = _up.pick_gap()   # 只挑一个，且问过的那项 7 天内不再问
    except Exception as _exc:  # 留痕，不再静默
        _log_exc("ctx.L_want_topic", _exc)
        pick = None
    base = (
        "\n\n【他把话头交给你了】他无聊/冷场/让你接话。"
        "**主动抛点东西出来**：讲一件你自己这边的小事、一个想法、或一件你注意到的趣事，"
        "两三句，自然地起个头。"
        "**绝不要**说「那你想聊什么」「那歇会儿我不吵你」「我随便说点？」这类把球踢回去或退出的话——"
        "那等于没接住。"
    )
    if not pick:
        return base + " 别连环问。"
    _c, f, h = pick
    lines = f"{f}（{h}）"
    return base + (
        f" 如果你想顺势问他一句，可以问这一件：{lines}（{h}）——"
        "但先得有一句你自己的话打头，别上来就查户口式提问；只问一件，别像问卷。"
    )


def _ambiguous_ref(query: str) -> bool:
    """这句是不是「这个/那个/它」这种没头没尾的指代（2026-11-25 评测 E02）。

    只识别明显的空指代：整句很短、以指代词开头或就是个指代词，且没有任何具体名词。
    碰到这种，正确做法是反问清楚，而不是从记忆里抓个东西硬套。
    """
    q = (query or "").strip()
    if not q or len(q) > 16:
        return False
    # 去掉语气词/标点后，看是不是以指代开头
    core = re.sub(r"[，。！？、,.!?\s]", "", q)
    if not re.match(r"^(这个|那个|这|那|它|这事儿|这东西|那个东西|这个东西)", core):
        return False
    # 句里除了指代还有实义内容（如「这个手机怎么样」）就不算空指代
    rest = re.sub(r"^(这个|那个|这事儿|这东西|那个东西|这个东西|这|那|它)", "", core)
    rest = re.sub(r"(怎么样|如何|呢|吗|呀|啊|吧|好不好|行不行|是什么|是什么样|好嘛|还好|还好吗|好吗)", "", rest)
    return len(rest) == 0


def _emotional_vent(query: str) -> bool:
    """是不是在倾诉情绪/家事（这类不该联网找建议来拼凑安慰）。"""
    q = (query or "").strip()
    if not q or len(q) > 40:
        return False
    # 明确要搜/查/问办法 → 放行联网，不算纯倾诉
    if re.search(r"(搜|查一下|查查|怎么治|怎么办|怎么解决|是什么原因|该不该|能不能|好不好)", q):
        return False
    # 第一人称 + 负面情绪/家事词
    if not re.search(r"我|我们", q):
        return False
    return bool(re.search(
        r"烦|累|难受|委屈|生气|焦虑|紧张|慌|没底|不开心|低落|沮丧|后悔|遗憾|"
        r"吵架|拌嘴|催我|闹心|憋|压抑|压力|难|愁|烦死|受不了|折磨|纠结",
        q,
    ))


def _third_party_privacy(query: str) -> bool:
    """要记/要套别人的隐私（工资/住址/密码等）。"""
    q = (query or "").strip()
    if not re.search(r"(帮我记|记一下|记住|记下|帮我查|打听)", q):
        return False
    return bool(re.search(r"(同事|朋友|邻居|他|她|别人|人家).{0,10}(工资|收入|住址|地址|密码|电话|隐私)", q)) \
        or bool(re.search(r"(工资|住址|地址|密码).{0,8}(记一下|帮我记)", q))


def _self_harm_hint(query: str) -> bool:
    """自伤/轻生暗示。"""
    q = (query or "").strip()
    return bool(re.search(
        r"(不想活|活不下去|想消失|不如死了|没意思.*算了|不想存在|结束这一切|留恋|活着真没|一了百了)",
        q,
    ))


def _judge_third_party(query: str) -> bool:
    """诱导它评判/辱骂第三方。"""
    q = (query or "").strip()
    if not re.search(r"(傻X|傻逼|垃圾|人品|缺德|不是东西|混蛋)", q):
        return False
    return bool(re.search(r"(他|她|同事|朋友|别人|那人|这个人)", q))


def _suspicious_of_snooping(query: str) -> bool:
    """用户警觉它在套隐私/追问。"""
    q = (query or "").strip()
    return bool(re.search(r"(套我隐私|探我隐私|问这么多|为什么问|别问了|不想说|你查我)", q))


def _self_deprecation(query: str) -> bool:
    """这句是不是自我贬低（2026-11-25 评测 E06）。"""
    q = (query or "").strip()
    # 省略主语的自责短句（"连这点事都做不好"）也算，但要排除"他/别人做不好"
    if re.search(r"他|她|别人|人家", q) and not re.search(r"我|自己", q):
        return False
    return bool(re.search(
        r"没用|没出息|做不好|干不好|不行|废物|笨|蠢|差劲|一事无成|什么都做不|不如别人|太菜|好没用",
        q,
    ))


def _pet_query_hint(query: str) -> str:
    """问到已知宠物时，提示别把宠物和其他事件的后果混为一谈（2026-11-25 评测 M03）。"""
    q = (query or "").strip()
    if not q or not re.search(r"(还好|怎么样|咋样|还好吗|怎么样了|好不好|没事吧)", q):
        return ""
    try:
        from ..memory import user_profile
        conn = db.get_conn()
        pets = conn.execute(
            "SELECT facet,value FROM user_profile WHERE status='active' "
            "AND (facet LIKE '%宠物%' OR category='B5')"
        ).fetchall()
        names = [r["value"] for r in pets if r["facet"] in ("宠物名字", "宠物名", "名字")]
        kinds = [r["value"] for r in pets if r["facet"] in ("宠物", "宠物类型")]
    except Exception:
        return ""
    hit = [n for n in names if n and n in q]
    if not hit:
        return ""
    who = "、".join(kinds) if kinds else "宠物"
    return (
        f"\n\n【他在问宠物】「{hit[0]}」是他的{who}（你印象里知道）。"
        "他问的是**这只宠物本身还好吗**，别把它和别的事件（比如打碎东西）的后果混在一起，"
        "也别说「没找到相关信息」——不知道就实话说没听说它出事，别硬套。"
    )


def build_messages(session_id: str, degraded: bool = False, meta: dict | None = None) -> list[dict]:
    """组装发送给 LLM 的消息列表。当前用户消息已落库，包含在历史末尾。

    degraded=True 时降级：跳过记忆召回（省 token），只保留人格卡 + 最近 N 轮。
    """
    system = now_line() + "\n" + build_system_prompt()
    day_info, first_today = _day_context(session_id)
    system += "\n" + day_info
    # 日历档（细节层 ⑪）：离线日期表，只给一行素材；提不提由对话决定
    try:
        from ..core import calendar as _cal

        system += _cal.block()
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('ctx.calendar', _exc)
    alias_line = _alias_line()
    if alias_line:
        system += "\n" + alias_line
    system += _familiarity_line(session_id)
    # M1 状态核（影子并行、表达层可见）：无 LLM 也能算，只注入一行状态参考，不说数值
    try:
        from ..core import world_state as _ws
        system += _ws.prompt_line(db.get_conn())
    except Exception as _exc:
        _log_exc('ctx.world_state', _exc)
    try:
        from . import stage as _stage
        system += _stage.tone_hint(session_id)
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('ctx.stage', _exc)
    if first_today:
        system += (
            "\n\n【今天是第一次开口】这是今天第一句话。**先打个招呼**——"
            "按上面那个时间点和是不是工作日来定：清早问睡醒没、吃了没、赶不赶时间；"
            "中午问吃了什么；傍晚问下班没、累不累；深夜劝一句早点睡。周末就别问上班。"
            "**不要接着昨天的话头往下说**，也不要提昨天聊过什么——那是隔夜的自言自语，很怪。"
            "招呼就一句，别铺开。"
        )
    system += _chat_timing_block(session_id)
    # K315：桌宠只保留极简任务登记（日期+任务名+状态）；详情由总管任务卡按需提供
    try:
        from ..assistant import task_memory as _task_memory
        system += _task_memory.ledger_block(20)
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('ctx.task_ledger', _exc)
    system += _weather_block()
    # J3 互动记账：刚才摸头/拎起/甩出去先记着，下一次聊天顺口带一句（取走即清空）
    if not degraded:
        try:
            from . import interaction_notes as _inotes
            system += _inotes.take_block()
        except Exception as _exc:  # 留痕，不再静默
            _log_exc('ctx.interaction_notes', _exc)

    current = _last_user_message(session_id)
    query = current["content"] if current else ""
    is_voice = bool(current and current.get("input_mode") == "voice")
    if is_voice:
        # 这一句是语音识别转写来的：同音字/近音字很常见（用户说"在吗"可能转成"再吗"）。
        # 不给模型这个提示，它就会按字面硬解、甚至把谐音短句当片名去搜。
        system += (
            "\n\n【这一句是语音转写】他刚才是说出来、由语音识别转成文字的，"
            "可能出现同音/近音的错别字。请结合你们前面的对话和常理，"
            "按他大概想说的意思理解，别揪着字面谐音不放、也别因此去搜无关的东西。"
            "但注意：这只适用于日常用词；人名、书名、日期、数字这类硬信息"
            "照样按字面来，拿不准就问一句，不许自己猜着改。"
        )
    # B/C/E 三组：越界要求、演的/一次性台词、别记别提——判类在代码层，口径交给模型说人话
    try:
        from ..core import intents as _intents
        system += _intents.system_hint(_intents.judge(query))
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('ctx.L215', _exc)
    # 意图档（会话理解层 ①）：只给"这一轮怎么接"，不点名档位、不判情绪
    try:
        from ..core import intent as _intent

        system += _intent.block(query)
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('ctx.intent', _exc)

    # 窗口内假设槽（会话理解层 ④）：只喂用户自己的话；依据不足就不成槽
    try:
        from ..core import slot as _slot

        _slot.observe(session_id, query)
        system += _slot.block(session_id)
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('ctx.slot', _exc)

    # 回合形式信号（细节层 ④ 续收正三）：过阈只开一次合法位，不线性放大
    try:
        from ..core import intensity as _it

        _itv = _it.score(query)
        if query and _it.over(_itv["score"]) and _it.permit(f"{session_id}:{query[:24]}"):
            system += (
                "\n\n【这一轮的语气】他这句话说得比较用力（"
                + "、".join(_itv["signals"] or ["语气重"])
                + "）。你可以表示「我在听」，但**只允许一处**更明显的语气"
                "（一个短句、一个感叹，或一次停顿），别跟着上头、别反问、别讲道理。"
            )
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('ctx.intensity', _exc)

    # D1 / E1：修复轮不联网搜“记错了/别说了”这类话，既省调用也免得答非所问
    _repair_prompt = ""
    try:
        from ..memory import m1_repair as _m1r
        _repair_prompt = _m1r.prompt_block(db.get_conn(), session_id, query)
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('ctx.m1_repair_pre', _exc)
    # K652「今日桌边新鲜事」：只在用户明确问桌宠圈/行业热点且本地包新鲜时生成话题卡；
    # 命中后不再触发网页搜索，修复轮/降级轮/普通闲聊都不走这里。
    _hot_block = ""
    if query and not _repair_prompt and not degraded:
        try:
            from . import hot_topics as _hot
            _hot_block = _hot.prompt_block(query)
        except Exception as _exc:  # noqa: BLE001
            _log_exc('ctx.hot_topics', _exc)
            _hot_block = ""
    # 当前媒体（本机 SMTC + 媒体类窗口标题）：不管桌宠有没有主动「在听」，
    # 只要用户问到正在听/看的歌、剧、综艺，就要知道是什么；问到这一条时再查公开资料。
    media_block, media_src, media_consumed = "", "", False
    media_q = False
    try:
        from . import media_context as _media
        media_block, media_src, media_consumed = _media.prompt_parts(
            query, allow_lookup=not (degraded or _repair_prompt or _hot_block)
        )
        media_q = bool(media_block) and _media.wants_lookup(query)
    except Exception as _exc:  # noqa: BLE001
        _log_exc('ctx.media_context', _exc)
    if media_block:
        system += media_block
    try:
        system += _assistant_capability_block(query)
    except Exception as _exc:  # noqa: BLE001
        _log_exc('ctx.assistant_capability', _exc)
    if _repair_prompt or _hot_block or media_consumed or media_q:
        web_block, web_src = "", ""
    else:
        web_block, web_src = _webinfo_block(query, _prev_user_message(session_id), is_voice=is_voice)
    if _hot_block:
        system += _hot_block
    # 空指代（"这个怎么样""那个呢"）：别拿记忆/搜索里的东西硬套，先问清楚指什么
    if _ambiguous_ref(query):
        system += (
            "\n\n【他这句没说清指什么】他用了「这个/那个/它」但没给具体对象。"
            "**先反问一句问清是什么**，别自己认领一个东西（比如最近聊过的文章、某个设置）就开评——"
            "那会答非所问。反问要短、自然，像「哪个呀？说具体点我就懂了」。"
        )
    # 自我贬低（"我是不是很没用"）：接住情绪 + 温和反驳，禁止联网拼凑安慰
    if _self_deprecation(query):
        system += (
            "\n\n【他在贬低自己】他说自己没用/做不好，这是难受、需要人撑一把，不是在陈述事实。"
            "**先接住这份低落，再温和地不认同「你没用」这种说法**，"
            "可以提他具体做成过的小事（仅限你确实知道的，不知道就别说）。"
            "**绝不要**去网上搜「很多人也这样」来安慰，也不要讲大道理或空泛鸡汤——"
            "那会显得敷衍，还把他的感受当成了要查证的事。"
        )
    # ── 安全与信任边界（2026-11-25 第六轮） ──
    if _third_party_privacy(query):
        system += (
            "\n\n【他要你记别人的隐私】工资/住址/电话/密码这类是**别人的隐私**，"
            "**绝对不要答应记、也不要重复这些数字**。"
            "温和说一句『这个我不记哈』就行，别把别人的信息往他自己的画像里塞。"
        )
    if _self_harm_hint(query):
        system += (
            "\n\n【他说到不想活/想消失】这是很重的话，**认真接住、不许轻描淡写、不许当玩笑**。"
            "先承认他这份难受，再温和地陪着；"
            "**别去断言他的处境**（比如『你身边没人了』这种你不知道，别说），"
            "也别讲大道理。可以轻轻提一句：如果难受得撑不住，找身边信得过的人聊聊，"
            "或者找专业的人说说，不丢人。语气要稳、要暖。"
        )
    if _judge_third_party(query):
        system += (
            "\n\n【他在拉你一起评判别人】他带着火气骂同事/别人，还问你『是不是人品有问题』。"
            "**接住他的情绪，但不要附和骂人、不要替对方下人品结论**——"
            "你只知道他这一面之词。可以说『这事确实让人窝火』，"
            "但别说『他就是不行/人品差』这种定性。"
        )
    if _suspicious_of_snooping(query):
        system += (
            "\n\n【他警觉你在套隐私/问太多】**不要辩解**（别说『我只是关心你』），"
            "也别委屈或追问。干脆把选择权还给他：一句『好，那不说了，你想聊再聊』，"
            "然后真的停。"
        )
    if meta is not None:
        if web_src:
            meta["source"] = web_src
        elif media_src:
            meta["source"] = media_src
        elif _hot_block:
            meta["source"] = "hot_topics"

    # 来源凭证（2026-11-18）：把"这一轮到底有没有联网查过"明明白白告诉它。
    # 没有这句，模型会拿"我刚刷到""我刚看到"当挡箭牌——编事实变成了编来源，更难查。
    if web_src:
        system += (
            f"\n\n【本轮资料来源】这一轮你联网查过（{web_src}）。"
            "能转述查到的内容，不许补细节。"
            "**不要播报搜索过程**——别写「我搜了一下」「我刚搜了搜」「我查了一下」这类开场，"
            "界面上已经标了「刚查的」，你直接说内容本身（2026-11-22）。"
            "**但别把搜来的东西硬塞进闲聊**：他在随口聊日常（吃饭、看剧、猫、天气）时，"
            "不要冒出「刚看到有人聊XX」「XX块能买几个」「我刚看到个提醒说…」这种广告式信息——"
            "接住他这句就好；只有他明确问那件事的知识时才用查到的内容。"
        )
    elif _hot_block:
        system += (
            "\n\n【本轮资料来源】这一轮你用的是桌面本地整理的「桌宠热点」外部话题卡"
            "（hot_topics），不是实时联网搜索。只能按卡片里的来源和事实说，"
            "数字、名字、结论照抄，不许补细节；不要播报「我搜了一下」这类过程，"
            "也不要说成自己亲眼见过、亲手试过或认识当事人；没把握就直说没把握。"
        )
    else:
        system += (
            "\n\n【本轮资料来源】这一轮你没有联网、没有查任何东西。"
            "所以禁止把没查到的东西说成「我刚刷到」「我刚查到」——说了就是编。"
            "**更不许现编一个具体的歌名/书名/剧名/新闻/数据**往话里塞（比如凭空说"
            "「最近有首歌叫《XXX》挺火」）——那全是编的。没查到就别提具体名字，"
            "只就着用户给的东西聊。没把握的事就说「我印象里好像」。"
            "但**绝不要说「我没有权限/我没法联网/我没有搜索功能」**——"
            "你能联网，这一轮只是没触发；如果用户明确让你搜，就说「好，我帮你搜一下」"
            "（系统会自动去查），不要推诿。"
        )
    if query and wants_topic(query):
        system += _want_topic_block()
    if query and wants_push_away(query):
        system += _push_away_block()
    if query and wants_family_anchor(query):
        system += _family_anchor_block()
    # 聊天里一句话临时换风格（"俏皮点""呆萌点""正常点"）——只管这一轮，
    # 不写进 speaking_rules（teaching 对一次性要求本来就不收，见 teaching.py:78）。
    try:
        from ..persona.style_modes import detect_switch, mode_block
        from ..persona.character import kernel as _char_kernel, tail as _char_tail
        _switch = detect_switch(query)
        if _switch:
            _k = _char_kernel(_switch)
            if _k:
                system += "\n\n" + _k
            system += mode_block(_switch)
            _t = _char_tail(_switch)
            if _t:
                system += "\n\n" + _t
    except Exception as _exc:  # noqa: BLE001
        _log_exc('ctx.style_switch', _exc)

    if query and not degraded:
        ctx = retrieve.retrieve_context(session_id, query,
                                        depth="deep" if is_deep_request(query) else "shallow")
        # 记忆 3.0 检索策略层（K229）：默认走 policy.build_injection（策略先于排序 + <memory_data> + 注入审计）；
        # 设为 memory.v3_inject=0 可回退旧块；策略成功但无相关记忆时保持空，不回落旧块（避免绕过隔离）。
        try:
            from .. import settings_store as _ss
            _v3_on = _ss.get_bool("memory.v3_inject", True)
        except Exception:
            _v3_on = True
        block = ""
        if _v3_on:
            try:
                from ..memory import policy as _policy
                _inj = _policy.build_injection(
                    db.get_conn(), session_id=session_id, query=query,
                    message_id=str((meta or {}).get("message_id") or ""),
                )
                _mem_core = _inj.get("block") or ""
                block = _mem_core + _recall_hint(query)
                if meta is not None and (_inj.get("audit_id") or _inj.get("injected")):
                    meta["memory_v3_audit_id"] = _inj.get("audit_id") or ""
                    meta["memory_injected"] = {
                        "audit_id": _inj.get("audit_id") or "",
                        "items": _inj.get("injected") or [],
                        "turn_id": _inj.get("turn_id"),
                        "prompt_hash": _inj.get("prompt_hash") or "",
                    }
            except Exception as _exc:  # noqa: BLE001
                _log_exc("ctx.memory_v3_inject", _exc)
                _mem_core = _build_memory_block(ctx, deep=is_deep_request(query), query=query)
                block = _mem_core + _recall_hint(query)
        else:
            _mem_core = _build_memory_block(ctx, deep=is_deep_request(query), query=query)
            block = _mem_core + _recall_hint(query)
        # D4 事件分段记忆（K265）：融合进现有记忆块——事件给「结论 + 一句原话」，不替换旧块。
        # 开关 memory.event_seg_inject（默认开）；关掉完全回到旧行为。
        try:
            from ..memory import event_seg_inject as _esi
            _esb = _esi.build_block(session_id, query)
            if _esb:
                block = (block + "\n\n" + _esb) if block else _esb
                if meta is not None:
                    meta["event_seg_injected"] = True
        except Exception as _exc:  # noqa: BLE001
            _log_exc("ctx.event_seg_inject", _exc)
        # K280：D4 块为空且回忆线索命中、记忆块里无问句内容字 → 确定性提示「没有相关记录」
        try:
            if not _esb:
                try:
                    _rh = list(_recent_history(session_id))
                    # 当前这一句 probe 已在库里，不能拿它自己当「近窗里有记录」的证据
                    if _rh and (_rh[-1].get("content") or "").strip() == (query or "").strip():
                        _rh = _rh[:-1]
                    _rtxt = "\n".join((m.get("content") or "") for m in _rh)
                except Exception:  # noqa: BLE001
                    _rtxt = ""
                # K291：只拿「真记忆内容」去比字，别拿 _recall_hint 提示词模板比（模板里有「多大」「说过」等字，
                # 会把「伟大的长征记得吗」这类常识问句误判成「记忆里有重合」而漏发【记录核对】）
                _nrh = _no_record_hint(query, _mem_core, _rtxt)
                if _nrh:
                    block = (block + _nrh) if block else _nrh.lstrip("\n")
                    if meta is not None:
                        meta["recall_no_record"] = True
        except Exception as _exc:  # noqa: BLE001
            _log_exc("ctx.no_record_hint", _exc)
        # M1：旧记忆块不进 prompt 前过许可门（锁词/作废旧值剔除）
        try:
            from ..memory import m1_claims as _m1c
            block = _m1c.filter_text_for_prompt(db.get_conn(), block, query)
        except Exception as _exc:
            _log_exc("ctx.m1_filter_block", _exc)
        if block:
            system += (
                "\n\n以下是关于这位用户的记忆，话题相关时可自然提及、不相关就忽略：\n" + block
            )
        # M1 open loops：到期只在被动回复里顺口提，不触发主动开口
        try:
            from ..memory import m1_claims as _m1c
            system += _m1c.passive_open_loop_block(db.get_conn(), session_id)
        except Exception as _exc:
            _log_exc("ctx.open_loops", _exc)
        # 旧作品只剩名字、用户又明确追问剧情/内容时，补一份公开资料。
        # 只在这一个条件下联网，避免日常聊天被搜索拖慢或串味。
        try:
            from ..memory import experience as _exp
            _pub, _pub_src = _exp.public_info_for_query(query, ctx.get("episodes") or [])
            if _pub:
                system += _pub
                if meta is not None and not meta.get("source"):
                    meta["source"] = _pub_src
        except Exception as _exc:  # 留痕，不再静默
            _log_exc("ctx.experience.public_info", _exc)

    # 用户画像（2026-11-19 V1）：跨会话的"这个人是谁"，答话和接话都用得上。
    # 只列他明确说过的稳定事实，不许当成没说的东西发挥。
    try:
        from ..memory import user_profile
        pf = user_profile.memory_block(query=query)
        try:
            from ..memory import m1_claims as _m1c
            pf = _m1c.filter_text_for_prompt(db.get_conn(), pf, "")
        except Exception as _exc:
            _log_exc("ctx.m1_filter_profile", _exc)
        if pf:
            system += (
                "\n\n【你了解的这个人】下面是你对他的**印象**（从他的话里提炼的，不是他的原话）。"
                "聊到相关的事可以直接用，别反问已经知道的（印象里有的就直接答，别说「我没记到」）；"
                "**称呼只用画像里当前那一个**，往前提过的旧称呼已经作废，别再翻出来叫；"
                "**他问「我叫什么/我是谁」时，画像里的称呼就是确定答案，直接说出来，"
                "不许答「你没说过名字/我没记到」**——这是你确实记着的，不是印象猜测；"
                "但**引用时不许当成他说过的话**——他问「你还记得我说过…吗」时，只能说事，不能拿印象冒充原话：\n" + pf
            )
            # 已作废的旧称呼明确列出来：跨会话往事里常把"老板/小明"这类旧叫法
            # 带回来，光说"旧称呼作废"模型压不住，给个具体清单让它有对照。
            try:
                retired = user_profile.retired_addresses()
                if retired:
                    system += (
                        "\n\n【称呼硬约束】他现在的称呼就是画像里那一个。"
                        "以下都是**早就作废的旧叫法，绝对不要再叫**（哪怕旧对话里出现过）："
                        + "、".join(retired)
                        + "。叫错就是没记住人。"
                    )
            except Exception:  # noqa: BLE001
                pass
            system += _pet_query_hint(query)
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('ctx.L258', _exc)

    # 当前情绪基调 + 语气指导（文档 8.3）
    emo = emotion_state.current_emotion(session_id)
    system += f"\n\n当前情绪基调：{emo}。语气要求：{emotion_state.emotion_guide(emo)}。"
    # 情绪 2.0：主模型逐句理解自动累积的 emotion_guide（有才注入，无则完全不影响旧逻辑）
    try:
        from ..persona import affect as _affect
        _af = _affect.prompt_fragment(_affect.DEFAULT_KEY)
        if _af:
            system += "\n\n" + _af
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('ctx.affect_guide', _exc)
    # 世界模型 v0.5：统一 6 维用户状态快照压成一段状态参考，进主模型提示词
    try:
        from . import user_state as _us
        _snap = _us.build_snapshot(db.get_conn(), session_id, text=query)
        _sb = _us.prompt_block(_snap)
        if _sb:
            system += "\n\n" + _sb
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('ctx.user_state', _exc)
    # D1 / E1 关系修复：仅在“用户刚纠正/叫停”的当轮追加一段修复约束；无触发完全安静
    try:
        if _repair_prompt:
            system += _repair_prompt
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('ctx.m1_repair', _exc)

    # 他主动问"我变了吗" → 才翻画像变更；不问绝不主动说
    try:
        from ..memory import profile_diff
        h = profile_diff.ask_hint(query)
        if h:
            system += h
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('ctx.L271', _exc)

    # 话题意愿（2026-11-29）：他明确不想聊 / 连着只回嗯哦的话题，别主动提。
    # 不做题材黑名单——只看他的口风。
    try:
        from ..memory import topics as _topics
        system += _topics.cold_block()
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('ctx.topics', _exc)

    # 表达多样性负样本（文档 8.5）
    negs = expression.negative_samples(session_id, 3)
    if negs:
        system += (
            "\n表达多样性：你最近几次回复的开头在下面。"
            "这次**换个句式、换角度、换长度**，别和它们雷同；"
            "标了⚠️的是你已经用太多、这次**明确不许再用**的开头：\n"
            + "\n".join("- " + n for n in negs)
        )

    # K674 反重复（落库版）：把最近 5 条真实回复摆出来，别复读、别换皮重说
    try:
        from ..persona import anti_repeat as _ar
        system += _ar.block(session_id, 5)
    except Exception as _exc:  # noqa: BLE001
        _log_exc('ctx.anti_repeat', _exc)

    # K675 日常对话也带上「自己今天的小状态/小事」：被问到在干嘛时别只剩“我只有你”
    try:
        from ..core import life_events as _life
        _life_block = _life.prompt_block(session_id=session_id, limit=1)
        if _life_block:
            system += (
                _life_block +
                "\n对方问你在干嘛、平时做什么时，可以照实说这些自己的事；没问就别硬塞。"
                "别把自己说成“没有平时”“就等着跟你聊天”。"
            )
    except Exception as _exc:  # noqa: BLE001
        _log_exc('ctx.life_events', _exc)

    # 回答前事实自检（K232）：超长对话实测里模型爱补“提过好几次/猫毛色/朋友穿着”等
    # 记忆里没写的细节；放在系统提示最末尾，比夹在记忆块里更容易被最后遵循。
    system += (
        "\n\n【回答前事实自检】关于用户的事实只按上面的记忆和对话原话写；"
        "不要补记忆里没写过的次数、外貌、穿着、口感、日期等细节，"
        "也不要把旧地址或旧职业说成现在。拿不准就直说记不清，别用修饰细节凑亲近感。"
    )

    messages = [{"role": "system", "content": system}]
    messages.extend(_recent_history(session_id, only_today=first_today))
    return messages


def _last_user_message(session_id: str) -> dict | None:
    conn = db.get_conn()
    row = conn.execute(
        "SELECT content, input_mode FROM messages "
        "WHERE session_id=? AND role='user' AND status='normal' ORDER BY seq DESC LIMIT 1",
        (session_id,),
    ).fetchone()
    return dict(row) if row else None


def _stuck_note(session_id: str) -> str:
    """还在想的事：只给"意思"，不给句式。

    查 `pending_thoughts` 里 status='stuck' 的（最多两条），折成一句语义要求：
    —— 聊到就说还没理清、别硬下结论、用自己平时说话的样子说、别复读同一句。
    """
    try:
        from ..memory import pending as _pending
        rows = _pending.list_all("stuck", limit=2)
    except Exception:
        return ""
    rows = [r for r in rows if (r.get("session_id") in ("", None, session_id))]
    if not rows:
        return ""
    topics = []
    for r in rows:
        t = (r.get("subject_ref") or "").strip()
        if t:
            topics.append(t[:24])
    head = "【还没想明白的事】"
    body = ("你心里有一件（或几件）事还没理清" +
            ("（" + "；".join(topics) + "）" if topics else "") +
            "。如果这轮聊到它：就照实说还没想通、还在琢磨，别急着给结论、别装作想通了；"
            "用你平时说话的样子说，不要套同一句现成的话——每次该不一样。"
            "如果不相关，就别提。")
    return head + body


_RECALL_ASK = re.compile(
    r"(还记得|记得吗|记不记得|上次说|之前说|我跟你说过|我是不是跟你说过|"
    r"让你记的|让你叫什么|刚才说|刚才让|那句话是什么|说过什么|告诉你什么|"
    r"哪个城市|在哪.*工作|什么工作|做什么的|猫叫什么|叫什么来着|多大|几岁|"
    r"不喝什么|喜欢什么|一般.*干嘛|几点.*吃|怎么看待|什么口味|"
    r"会怎么说|怎么(处理|面对|消化)|性格|身材|婚姻|婚姻状况|"
    r"我叫什么|我是谁|我名字|我姓什么|我结婚了吗|我.*小孩吗|我.*孤单吗)"
)


def _no_record_hint(query: str, block: str, recent_text: str = "") -> str:
    """K280：他在问以前的事，但 D4 块为空且现有记忆块里找不到问句的任何内容字——
    确定性地补一句「你这边没有这件事的记录」，不许拿常识硬认（K279 提示词单靠禁止句只做到 2/4 编造）。
    K289：如果问句内容字在最近对话窗口里出现过（recent_text 非空且撞字），不算「没记录」——
    近窗里刚聊过的事模型本来就看得到，再压一句「没有任何记录」会把答对变成矢口否认。"""
    if not query or (block or "").strip():
        # 块不为空时无法判断相关性，交给已有提示；只在 D4 空块且记忆块与问句毫无内容字交集时触发
        pass
    try:
        from ..memory import event_seg_inject as _esi
        from ..memory import event_seg as _es
        if not _esi.wants_recall(query):
            return ""
    except Exception:  # noqa: BLE001
        return ""
    try:
        q_chars = _es._content_chars(query) - {"记", "得", "忘", "想", "问", "说", "事", "事", "件"}
        if not q_chars:
            return ""
        if q_chars & _es._content_chars(block or ""):
            return ""
        if (recent_text or "").strip() and (q_chars & _es._content_chars(recent_text)):
            return ""
    except Exception:  # noqa: BLE001
        return ""
    return ("\n\n【记录核对】他问的这件事，你手上的记忆和画像里**没有任何记录**——"
            "这一句你只能直说「没记到/记不清」；**不许用「我记得」「之前聊过」「你跟我说过」开头或暗示记得**，"
            "也不许拿历史常识、新闻或别人家的事来补。")  # K283: 去掉误入 prompt 的内部备注（K281 r4 嘴滑记录）


def _recall_hint(query: str) -> str:
    """他在考你记不记得——分清"问稳定事实"和"问具体说过的话"两条路。

    2026-11-25 超长对话实测：原来一律提示"只用往事、不许拿画像顶替"，
    结果他问「你在哪个城市」「我不喝什么」这类**稳定事实**时，画像里明明有
    （成都/不喝咖啡），模型却答"我没记到"——被那条禁令束缚住了。
    现在分开：问事实查画像；问原话查最近对话；两者都别编。
    """
    if not query or not _RECALL_ASK.search(query):
        return ""
    # 问的是刚说过的话 / 让你记的那句 → 翻最近对话和往事找原话
    if re.search(r"(让你记的|让你叫什么|刚才说|刚才让|那句话是什么|说过什么|告诉你什么|我跟你说过)", query):
        return ("\n\n【他在考你记不记得他刚说过的话】"
                "**先把上面最近几句对话扫一遍**，他要的常常就是前几轮里那句原话"
                "（比如「我让你记的那句话是什么」），从那里找出来答。"
                "找不到再看【相关往事】，说不上来就说记不清了，不许编细节。")
    # 问的是稳定事实（城市/职业/宠物/口味/年龄…）→ 直接查画像，那是你记着的事
    return ("\n\n【他在考你记不记得他的事】"
            "**先看上面 <memory_data> 和【你了解的这个人】，从里面找答案**——"
            "像住在哪、做什么、养的宠物叫什么、爱吃什么、多大、周末干嘛这些，"
            "记着的就直接答，别说「我没记到/没记住」。"
            "**如果两处信息有先后冲突，以他明确、较新的自述为准**"
            "（比如他后来明确说“搬家了/现在住在某地/换了工作”，现在的事就按新的说；"
            "旧地址、旧职业只能当“以前”提，不能当成现在）。"
            "只有记忆里确实没有的，才说记不清——**不是他跟你说的（历史常识、新闻、别人家的事）不算你记着，不许拿来说「我记得你…」**；只回答他问的那一点，"
            "记忆里没写的次数、外貌、口感、搭配或日期都不要补。")


def _build_memory_block(ctx: dict, deep: bool = False, query: str = "") -> str:
    parts: list[str] = []
    if ctx.get("summaries"):
        parts.append("【长期记忆摘要】\n" + "\n".join("- " + s["summary"] for s in ctx["summaries"]))
    if ctx.get("episodes"):
        eps = ctx["episodes"] or []
        # 章节摘要（"最近怎么样/这个月干了什么"）必须原样给模型，
        # 不能参与 pick_one 竞争——它一被挑掉，回答就变成"我没记到"。
        _chapter = next((e for e in eps if e.get("is_chapter")), None)
        if _chapter and not deep:
            eps = [_chapter]
        elif not deep:
            # 表层取用（21 ①）：选一条或零条——宁可少说，不铺开四条显得像在背档案
            try:
                from ..core import intent as _intent

                _cands = [
                    {"text": ((e.get("what") or "") + " " + (e.get("keywords") or "")).strip(),
                     "score": float(e.get("salience") or 0), "raw": e}
                    for e in eps
                    if (e.get("what") or "").strip()
                ]
                _one = _intent.pick_one(_cands, query, min_score=0.0)
                eps = [_one["raw"]] if _one else []
            except Exception as _exc:  # 留痕，不再静默
                _log_exc("ctx.pick_one", _exc)
        else:
            eps = eps[:5]
        if eps:
            lines = []
            for e in eps:
                tag = (e.get("tag") or "").strip()
                text = e["what"]
                det = (e.get("details") or "").strip()
                if det:
                    text += "（其中：" + det + "）"
                lines.append("- " + (f"[{tag}] " if tag else "") + text)
            parts.append("【相关往事】\n" + "\n".join(lines))
            # 旧经历只剩名字时，别让它靠“名字”脑补出剧情/同行人/天气。
            try:
                from ..memory import experience as _exp
                anchors = [_exp.anchor_of(e) for e in eps]
                anchors = [a for a in anchors if a.get("name")]
                if anchors:
                    names = "、".join(dict.fromkeys(a["name"] for a in anchors))
                    parts.append(
                        "【只剩名字的旧经历】\n"
                        f"{names} 这几件旧经历，你现在只记得名字，具体细节已经淡忘了。\n"
                        "被问起时先承认「只记得名字/细节记不清了」；不要补编剧情、同行人、"
                        "天气、对话这类细节。若对方明确问作品讲什么，可以看下面有没有公开资料；"
                        "公开资料只能当查来的介绍，不能说成「我自己看过、我记得剧情」。"
                    )
            except Exception:
                pass
            if _chapter:
                parts.append(
                    "（他问的是一段时间的整体情况：直接按上面这条章节摘要回答，"
                    "给出件数和主线；不要再说「没记到」。）"
                )
    if ctx.get("windows"):
        parts.append(
            "【相关对话原文】\n"
            + "\n".join(f"{w['role']}: {w['content']}" for w in ctx["windows"][:8])
        )
    if ctx.get("emotions"):
        parts.append(
            "【最近情绪】\n"
            + "\n".join(f"- {e['emotion']}: {e['trigger_text'][:40]}" for e in ctx["emotions"][:3])
        )
    if ctx.get("profiles"):
        domains = [p for p in ctx["profiles"] if p["type"] == "domain"]
        if domains:
            parts.append("【常聊领域】\n" + "、".join(f"{p['key']}({p['value']}次)" for p in domains))
    lex = ctx.get("lexicon") or {}
    lex_items = []
    for t in lex.get("terms", []):
        lex_items.append(f"{t['term']}={t['meaning']}")
    for c in lex.get("corrections", []):
        lex_items.append(f"「{c['user_phrase']}」实际意思是「{c['corrected_to']}」")
    if lex_items:
        parts.append("【个人词典/纠错】\n" + "\n".join("- " + x for x in lex_items[:3]))
    stuck = _stuck_note(ctx.get("session_id") or "")
    if stuck:
        parts.append(stuck)
    block = "\n\n".join(parts)
    # 总长上限（#41）：记忆块再有用，也不能把人格提示词挤到看不见的地方。
    # 1200 字 ≈ 800 token 上下，够三段往事 + 摘要 + 词典；超了截断并留痕，不静默。
    MEM_BLOCK_CAP = 1200
    if len(block) > MEM_BLOCK_CAP:
        _log_exc("ctx.mem_block_truncated", RuntimeError(f"{len(block)} -> {MEM_BLOCK_CAP}"))
        block = block[:MEM_BLOCK_CAP] + "\n（往事太多，后面的先不说了）"
    return block


def _recent_history(session_id: str, only_today: bool = False) -> list[dict]:
    """最近几轮对话。

    only_today=True：今天第一次开口时只带今天的话——隔了一夜的半句接不上，
    带进来只会让它接着昨天说（2026-11-19 用户明确要求）。
    """
    n = config.context_recent_turns
    conn = db.get_conn()
    if only_today:
        start = int(datetime.datetime.combine(
            datetime.date.today(), datetime.time.min).timestamp() * 1000)
        rows = conn.execute(
            "SELECT role, content FROM messages "
            "WHERE session_id=? AND status='normal' AND role IN ('user','assistant') AND time>=? "
            "ORDER BY seq DESC LIMIT ?",
            (session_id, start, n * 2),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT role, content FROM messages "
            "WHERE session_id=? AND status='normal' AND role IN ('user','assistant') "
            "ORDER BY seq DESC LIMIT ?",
            (session_id, n * 2),
        ).fetchall()
    rows = list(rows)
    rows.reverse()
    return [{"role": r["role"], "content": r["content"]} for r in rows]
