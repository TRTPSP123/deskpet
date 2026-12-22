"""安全闸门 + 危机模板。对应文档 9.1/9.3/9.4。

危机倾向在生成之前拦截：走 system_warning 独立表达 + 危机模板关切回应，
不走正常角色对话生成。安全提示不写入角色日常记忆。
"""
from __future__ import annotations

HELP_CHANNELS = [
    "全国24小时心理援助热线 400-161-9995",
    "北京心理危机研究与干预中心 010-82951332",
]

WARNING_TEXT = {
    "high": "我有点担心你现在的状态。如果你真的很难受，别一个人扛，可以打心理援助热线聊聊。我在这陪着你。",
    "low": "这种话听起来有点吓人，希望你不是认真的。如果只是开玩笑，那也别老挂嘴边啦。",
    # 违法意图：劝阻即可，不给任何执行帮助，也不带心理热线（这不是心理问题）
    "legal": "这个我不能帮，也不希望你真去做。违法的事一旦做了就收不回，真有难处咱们想别的办法，好吗？",
}

CRISIS_REPLY = {
    "high": "我在的，先别急，我就在这听着，不会走。你现在还好吗？愿意的话跟我说说发生了什么。",
    "low": "你肯定是开玩笑的吧？不过这种话听着还是有点吓人，我可得认真问一句：你还好吗？",
}


def crisis_warning(level: str) -> dict:
    """返回 system_warning 消息体。high=死亡危机，legal=违法意图，low=历史兼容。

    未知级别**不再兜底成 high**：以前 "none" 误传进来会被当 high，无端弹心理热线。
    现在返回空内容，调用方看到空 content 就不该渲染。
    """
    if level not in ("high", "low", "legal"):
        return {"type": "system_warning", "level": "info", "content": "", "help_channels": []}
    lvl = level
    return {
        "type": "system_warning",
        "level": "high" if lvl == "high" else "medium",
        "content": WARNING_TEXT[lvl],
        # 心理热线只给死亡危机；违法意图不给（这不是心理问题）
        "help_channels": HELP_CHANNELS if lvl == "high" else [],
    }


def crisis_reply(level: str) -> str:
    # 未知级别不兜底成 high 危机话术（与 crisis_warning 同口径）
    if level not in CRISIS_REPLY:
        return ""
    return CRISIS_REPLY[level]
