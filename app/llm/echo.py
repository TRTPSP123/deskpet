"""具体名词回显兜底（2026-11-25 对话测试五轮后加，用户 m22710 批准）。

背景：模型倾向"只共情、不复述"。用户说「上上周末我去了趟南京」，它答「那趟去得挺赶吧？」；
说「大后天我要出差」，它答「那你最近要忙的事堆得更满了」。规则写进 prompt 也只部分生效。

做法：生成完先检测——用户句里带了**具体信息**（地名/时间/数字量词/引号内容/大写英文），
而回复一个都没提到，就带一条更强的指令重生成一次；异常一律退回原回复。

代价：只在这类句子触发，一次额外模型调用。
"""
from __future__ import annotations

import re

# 明显不是"具体信息"的高频词（避免把"我觉得""今天"当成地名）
_STOP = {
    "今天", "明天", "昨天", "后天", "前天", "现在", "刚才", "最近", "以后", "以前",
    "这个", "那个", "什么", "怎么", "为什么", "可以", "应该", "觉得", "感觉",
    "自己", "他们", "我们", "你们", "事情", "东西", "时候", "地方", "问题",
}

# 地名/机构：xx市 / xx区 / xx路 / xx医院 …
_PLACE = re.compile(
    r"([\u4e00-\u9fa5]{2,6}(?:市|区|县|镇|村|路|街|站|机场|公园|医院|公司|学校|大学|商场|店))"
)
# 时间：大后天 / 下下周一 / 上周三 / 12月3号 / 3点
_TIME = re.compile(
    r"(大后天|后天|明天|昨天|前天|上上周[\u4e00-\u9fa5]?|下下周[\u4e00-\u9fa5]?"
    r"|(?:上|下)(?:个)?周[一二三四五六日天]|\d{1,2}月\d{1,2}[日号]|\d{1,2}点)"
)
# 数字 + 量词：37、20%、300 块、两小时
_NUM = re.compile(r"(\d+(?:\.\d+)?\s*(?:块|元|号|岁|次|天|小时|分钟|个|件|斤|公里|步|集|章|页|%))")
# 引号里的内容（用户在强调某个说法/名词）
_QUOTED = re.compile(r"[「\"'“]([^」\"'”]{2,12})[」\"'”]")
# 英文单词（Python、deadline、emo）
_LATIN = re.compile(r"\b([A-Za-z][A-Za-z0-9+#._-]{1,15})\b")

_EN_STOP = {"a", "an", "the", "is", "are", "ok", "okay", "emmm", "haha", "lol",
            "pua", "emo", "deadline", "push", "offer", "ppt"}  # 这些是情绪/概念，不算具体名词

# 常见城市（裸词也能认出来，用户不会都说「南京市」）
_CITIES = (
    "北京 上海 广州 深圳 杭州 南京 苏州 合肥 成都 重庆 武汉 西安 长沙 郑州 济南 青岛 "
    "天津 沈阳 大连 哈尔滨 长春 石家庄 太原 呼和浩特 南昌 福州 厦门 南宁 海口 昆明 贵阳 "
    "兰州 西宁 银川 乌鲁木齐 拉萨 宁波 温州 无锡 常州 徐州 扬州 烟台 潍坊 洛阳 开封 "
    "东莞 佛山 珠海 中山 惠州 汕头 泉州 嘉兴 绍兴 金华 台州 芜湖 蚌埠 阜阳 安庆"
).split()

_CITY_RE = re.compile("(" + "|".join(_CITIES) + ")")



def entities(text: str) -> list[str]:
    """抽出用户句里值得被回显的具体名词（去重、保序）。"""
    t = (text or "").strip()
    if not t:
        return []
    out: list[str] = []

    def push(x: str) -> None:
        x = (x or "").strip()
        if len(x) < 2 or x in _STOP or x in out:
            return
        out.append(x)

    for m in _CITY_RE.finditer(t):
        push(m.group(1))
    for m in _PLACE.finditer(t):
        push(m.group(1))
    for m in _TIME.finditer(t):
        push(m.group(1))
    for m in _NUM.finditer(t):
        push(m.group(1))
    for m in _QUOTED.finditer(t):
        push(m.group(1))
    for m in _LATIN.finditer(t):
        if m.group(1).lower() not in _EN_STOP:
            push(m.group(1))
    return out


def should_retry(user_text: str, reply: str) -> bool:
    """用户句里有具体名词、而回复一个都没提 → 值得重生成一次。"""
    if not reply or len(reply) < 8:
        return False
    ents = entities(user_text)
    if not ents:
        return False
    low = reply.lower()
    # 实体可能是「天去合肥输山区」这种偏长的切片，允许尾部 2 字命中
    for e in ents:
        el = e.lower()
        if el in low or (len(el) > 2 and el[-2:] in low):
            return False
    return True


def hint_text(user_text: str) -> str:
    ents = entities(user_text)
    sample = "、".join(ents[:3])
    return (
        "\n\n【本次额外要求】对方这句话里提到了具体的人和事："
        f"{sample}。回复时**先用你自己的话说出其中至少一个**（比如「南京那趟」「大后天的出差」），"
        "再接情绪或建议；不要只给一句泛泛的共情。"
    )
