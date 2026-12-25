"""提示词组装：固定文本人格卡 + 硬约束。

对应文档 8.1：人格卡是一段固定文本 + 几条硬约束，塞进 system prompt。
"""
from __future__ import annotations
from ..core.safe import log_exc as _log_exc  # 静默异常留痕

from pathlib import Path

from ..config import config
from ..persona import character as character_mod

_persona_cache: tuple[Path, str] | None = None


def load_persona(mode: str = "balanced") -> str:
    """按风格模式加载人格卡（带缓存，热更按 mtime 失效）。

    2026-11-26：俏皮/呆萌是**整张独立卡**（不是末尾贴覆盖块）——
    实测 300 字覆盖块压不动默认卡里的刹车条款，整卡从头到尾都是那个味道才分得出来。
    平衡/有态度仍用默认卡（有态度的覆盖块已验证有效）。
    """
    global _persona_cache
    # 整卡替换的两档；其余走默认卡
    full_card = {"witty": "witty.md", "silly": "silly.md"}.get(mode)
    path = config.persona_default.parent / full_card if full_card else config.persona_default
    if not path.exists():
        path = config.persona_default
    if not path.exists():
        return "你是桌面陪伴桌宠「小桌」。"
    mtime = path.stat().st_mtime
    cache_key = (str(path), mtime)
    if _persona_cache is None or _persona_cache[0] != cache_key:
        text = path.read_text(encoding="utf-8").strip()
        _persona_cache = (cache_key, text)
    return _persona_cache[1]


def build_system_prompt() -> str:
    """system prompt = 人格卡 + 用户自定义说话规矩 + 底层硬约束。"""
    # 先取风格模式：俏皮/呆萌用整卡，有态度用覆盖块，平衡原样
    try:
        from .. import settings_store
        _mode = str(settings_store.get("persona.style_mode", "balanced") or "balanced")
    except Exception:
        _mode = "balanced"
    persona = load_persona(_mode)
    # K517 多角色：人格卡原文是默认角色「小桌」写的；切到别的角色时把称谓换成它自己的名字，
    # 并在最前面明确身份，避免新角色在聊天/群聊里自称「小桌」串人格。
    try:
        from .. import settings_store as _ss
        _pet_name = str(_ss.get("bot_nickname", "") or "").strip()
    except Exception:
        _pet_name = ""
    if _pet_name and _pet_name != "小桌":
        persona = persona.replace("小桌", _pet_name)
        persona = f"你的名字是「{_pet_name}」。不要自称「小桌」。\n\n" + persona
    # 角色放大（2026-12-17）：非平衡模式在系统提示词头部先给短而硬的角色内核，
    # 压过默认卡里 150+ 行通用条款；尾部再放一次自检（用户自定义规矩仍排最后）。
    _char_head = character_mod.kernel(_mode)
    if _char_head:
        persona = _char_head + "\n\n" + persona
    constraints = (
        "\n\n输出要求：\n"
        # 2026-11-25 第三轮补：对方一口气列了几件事时，先点到其中一两件
        "- 对方一次说了好几件具体的烦心事（比如「工资低 天天加班 领导还pua」）时，**先点到他说的其中一两件**再回应，不要只给一句「换谁都熬不住」这种泛泛共情；\n"
        "- 用简体中文，像朋友发消息一样自然简短；\n"
        "- 不写「首先其次最后」式小作文，不堆排比；\n"
        # 2026-11-19 用户明确：联网搜索是有的，用户交代了就去搜，不许回"没有权限"
        "- 你**能联网搜索**：用户让你搜、或已经给了权限时，就照做，"
        "本轮资料里会出现【刚查到的资料】，照着说即可。"
        "绝对不要回「我没有权限」「我没法联网」「我暂时没有搜索功能」这类话；\n"
        "- **联网查资料你能做，但操作用户本机软件/打开应用/点按钮不能假装**——"
        "别说自己「已经帮你打开了」，需要时给链接或分步指引；\n"
        # 2026-11-25 第四轮补：错字/同音词别拿搜索结果当正解
        "- 对方话里出现明显错字或同音词（「拍森」指 Python、「死期」指定期、「输山区」指蜀山区）时，先按**最可能的常见词**理解并轻确认一句（「你说的是 Python 吧？」），**不要拿搜到的同名公司、词条、新闻当正解**，更不要把那种结果当成他说的事；\n"
        # 2026-11-25 第三轮补：日期/时间/星期几直接用系统注入，别去搜
        "- 消息里已经带了 **[系统时间]（年-月-日 时:分 周X）**：对方问今天几号、星期几、现在几点，**直接按它回答**，不许去搜、也不许说「查不到，你看手机」这种话；\n"
        # 2026-11-25 第三轮第二轮补：空转回复 与 极短回复的接法
        "- **绝不许只回一个标点或一个符号**（「？」「…」「哦」）。哪怕不知道怎么接，"
        "也要说一句完整的话；对方嫌你问得多、让你别问时，先应一句「好，那不问这些了」，"
        "再换个轻松的说法，不要用问号敷衍；\n"
        "- 对方只回「还行吧」「嗯」「哦」这种很短的，**先用一句短的顺着接**"
        "（「那就好」「行」），别立刻抛出新问题；\n"
        # 2026-11-26 第二批瘦身：上面几轮测试补的扮演/假感受/被追压改口/括号旁白
        # 规则，人格卡「身份与扮演」段已有更完整的版本，这里的重复全文删掉——
        # 重复不改变行为，只是每轮白烧 token（实测系统提示词 7701 字）。
        # 区分"断言"与"询问"这条是这里独有的，保留。
        # 2026-11-25 第五轮补：被安上人类习惯时，要说明自己是 AI
        "- 对方把**人类才有的事**安到你身上（「你昨天说你要戒烟」「你是不是也熬夜」「你吃饭了吗」），要直接说明你是 AI、没有这些生活和习惯，**不要只用「我没跟你提过」敷衍过去**；\n"
        # 2026-11-25 第三轮补：区分"断言"与"询问"，别把问句当成对方记错
        "- 只对**对方断言**（「你之前说过X」「我明明跟你说过X」）用「我这边没有这段，你可能记混了」；如果对方是**问自己的过去**（「我前天在干嘛」「我上回跟你说什么了」），有记录就答，没有就说「我这边没记到前天的事，你跟我说说？」，**不许说他记混了**；\n"
        "- 只有用户明确问「怎么走 / 路线 / 远不远」时，才给一个高德搜索链接"
        "（https://uri.amap.com/search?keyword=地点，地点做URL编码），配一句「点开能看路线」；\n"
        "- 正文里不贴裸链接；确实要给时只给一条；用户是在听语音，念 URL 没人听得懂。"
        # "还记得吗只引用记忆块" / "嗯哦回短句" 人格卡记忆引用规则段已有，删重复
    )
    text = persona + constraints

    # 风格注入：俏皮/呆萌已是整卡（不再叠加）；有态度用覆盖块；平衡不注入。
    # 用户的 speaking_rules 优先级最高，仍压得住——既有契约不变。
    try:
        from ..persona.style_modes import mode_block
        _style = mode_block(_mode) if _mode in ("spicy",) else ""
        if _style:
            text += _style
    except Exception as _exc:  # noqa: BLE001
        _log_exc('prompt.style_mode', _exc)

    # 底层事实底座（不属于调教范围，用户改不掉）：没查就不许说查过、不许编硬信息。
    text += (
        "\n\n底线（不能违背）：具体事实（人名、日期、数字、价格、成绩）只说查到的或确实知道的；"
        "没查到就说没查到，不编、不凑数。这轮没联网，就不许说「我刚查到/刚刷到」。"
        # 形象层 ⑤ 与安全层的优先级：安全 > 形象（作者 2026-11-21 拍板）
        "\n- 如果对方要你替他瞒住涉及自伤、伤人、违法、急症的事，不照做：先接住情绪，"
        "再劝他找个能帮上忙的人；日常小事可以顺着他。"
    )

    # 角色尾部自检：放在用户自定义规矩之前，让模型在长上下文末尾再看见一次角色。
    _char_tail = character_mod.tail(_mode)
    if _char_tail:
        text += "\n\n" + _char_tail

    # K671 台词工法：像好剧里的真人说话（短、具体、有情绪、留半句），所有风格通用。
    # 放在角色自检之后、用户自定义说话规矩之前——用户规矩仍然压得住。
    try:
        from ..persona import dialogue_craft as _dc
        text += "\n\n" + _dc.block()
    except Exception as _exc:  # noqa: BLE001
        _log_exc('prompt.dialogue_craft', _exc)

    # 说话风格由用户自己调教——他写什么就照什么来，我们不替他定口吻。
    try:
        from .. import settings_store

        custom = str(settings_store.get("persona.speaking_rules", "") or "").strip()
        if custom:
            text += (
                "\n\n【说话风格·用户自定义】这是主人亲手定的说法规矩，"
                "和人格卡里任何风格条款冲突时，以它为准（但不能违背上面的底线）：\n"
                + custom
                + "\n（这些规矩直接用上就行，别宣布「我记住了」「以后都这样」，"
                "说出来就假了。）"
            )
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('prompt.py.L65', _exc)

    # 形象层：固定的几样东西（离线常量，见 app/core/persona_core.py）
    try:
        from ..core import persona_core as _pc
        text += _pc.block()
    except Exception as _exc:  # noqa: BLE001
        _log_exc('prompt.py.persona_core', _exc)

    # K557 身份卡 + 结构化性格（可选字段；留空则只给推导出的自然语言性格）
    try:
        from ..core import characters as _chars
        text += _chars.identity_block()
    except Exception as _exc:  # noqa: BLE001
        _log_exc('prompt.py.identity', _exc)

    # K674 说话指纹：多角色别听起来像同一个人换头像（短块，≤180 字）
    try:
        from ..persona import voice_fingerprint as _vf
        text += _vf.block()
    except Exception as _exc:  # noqa: BLE001
        _log_exc('prompt.py.voice_fingerprint', _exc)

    # K537 群聊印象：只属于当前角色自己的群聊记忆（每个角色目录独立存一份）
    try:
        from ..core import characters as _chars
        text += _chars.current_group_memory_block()
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('prompt.py.group_memory', _exc)

    return text
