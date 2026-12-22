"""判断一句话里有没有「锚」。

对应记忆层文档那条后门规则：**「短 ≠ 不重要」**。
「我结婚了」四个字，情绪强度很低，但它是核弹级的变更；
「今天好累」情绪强度不低，却什么都留不下。

所以判"配不配当事件"，看的是有没有具体的东西可回指，不是看字数、也不是看情绪强度。
"""
from __future__ import annotations

import re

# 人生节点：这类词出现，无论句子多短，都算有锚（且权重最高）
LIFE_EVENTS = (
    "结婚", "离婚", "订婚", "分手", "复合", "怀孕", "生了", "生孩子", "流产",
    "辞职", "离职", "入职", "跳槽", "被裁", "开除", "升职", "加薪", "创业",
    "住院", "手术", "确诊", "出院", "去世", "走了", "过世", "葬礼",
    "搬家", "买房", "卖房", "买车", "过户", "出国", "回国", "留学",
    "考试", "上岸", "落榜", "毕业", "退学", "转学", "开学",
    "相亲", "表白", "吵架", "和好", "断联", "拉黑",
    # 2026-11-22 补：养宠物、换工作这类"生活里真变了"的事，之前一条都进不来
    "养了", "养了一只", "换了工作", "换工作", "跳了槽",
)

# 具体对象：人 / 地方 / 时间 / 数字
_PERSON = re.compile(r"(我爸|我妈|我哥|我姐|我弟|我妹|我儿子|我女儿|我老公|我老婆|我对象|"
                     r"我对象|我男朋?友|我女朋?友|我婆婆|我岳母|我领导|我老板|我同事|我室友)")
_TIME = re.compile(r"(去年|前年|今年|上个月|上周|昨天|前天|小时候|大学|高中|刚毕业|\d+年[前底]|\d+月)")
_PLACE = re.compile(r"(北京|上海|广州|深圳|杭州|南京|成都|武汉|西安|合肥|重庆|天津|苏州|"
                    r"长沙|郑州|青岛|厦门|福州|昆明|贵阳|南昌|太原|石家庄|哈尔滨|长春|沈阳|大连)")


def _life_event_text(text: str) -> str:
    """归一化「走了」：带步数/距离的是走路，不是去世，三处判定共用。"""
    t = (text or "")
    if "走了" in t and re.search(r"(步|公里|米)", t):
        t = t.replace("走了", "走路了")
    return t


def has_anchor(text: str) -> bool:
    """有具体的人、事、时间、地点可回指，就算有锚。"""
    t = (text or "").strip()
    if not t:
        return False
    if any(w in _life_event_text(t) for w in LIFE_EVENTS):
        return True
    return bool(_PERSON.search(t) or _TIME.search(t) or _PLACE.search(t))


# 日常动作：第一人称 + 具体做了什么（2026-11-25 补）
# 这一类以前全被挡掉（"我今天走了八千步""买了双鞋"既没人生节点词、也没时间地点），
# 结果事件树只剩"偏好陈述"和"人生节点"两档，看起来像不记事。
_ACT = re.compile(
    r"(走了|跑了|骑了|开了|坐了|去了|到了|回了|来了|见了|找了|约了|"
    r"吃了|喝了|做了|买了|卖了|花了|花了|付了|充了|修了|洗了|收拾了|"
    r"加班|请假|迟到|早退|开会|面试|考试|体检|看病|拿药|打球|游泳|爬山|"
    r"看电影|看剧|刷剧|追剧|看了|听了|玩了|睡了|躺了|起来了|洗了个|做了个|"    r"读了|写完了|画了|弹了|练了|背了|学完了)"
)
_OBJ = re.compile(r"(双|件|套|台|张|本|支|根|条)[一-龥]")
_QUANT = re.compile(
    r"((\d+|[一二三四五六七八九十百千两]+)\s*"
    r"(步|公里|小时|分钟|点|块|元|个|次|天|页|章|集|斤|公斤|杯|碗|瓶|份|双|套|件|台|张|本|支|根|条))"
)


def is_daily_event(text: str) -> bool:
    """第一人称 + 具体动作（有量词/明确宾语更算）。"""
    t = (text or "").strip()
    if not t:
        return False
    # 中文常省略主语："买了双鞋""加班到十点"——有数量词时不必强求"我"
    if "我" not in t and not _QUANT.search(t) and not _OBJ.search(t):
        return False
    if not _ACT.search(t):
        return False
    # 只有动作没宾语、又没数量的（"我做了"）不算，避免把半句话立成事件
    return bool(_QUANT.search(t)) or bool(_OBJ.search(t)) or len(t) >= 6


def is_life_event(text: str) -> bool:
    """是不是人生节点级的事（要强制留、高权重）。"""
    t = _life_event_text(text)
    return any(w in t for w in LIFE_EVENTS)


# 关键个人信息：年龄/房贷/婚育/收入——必须记住，但既没地点也不是动作
_KEY_FACT = re.compile(
    r"(\d{2}\s*(岁|周岁)|今年\s*\d{2}|三十[一二三四五六七八九]|四十[一二三四五六七八九]|"
    r"房贷|车贷|月供|月薪|年薪|存款|欠款|负债|结婚|离婚|怀孕|生娃|备孕)"
)


_HEALTH_EVENT = re.compile(
    r"(体检|报告|指标|拍片|检查|住院|手术|确诊|复诊|看医生|去.*医院|"
    r"(膝盖|腰|背|胃|头|心|肺|肝|肾|腿|肩|颈|关节).{0,6}(疼|痛|酸|胀|不舒服)|"
    r"疼了|痛了|持续.*(天|周|月)|一直.*(疼|痛|不舒服))"
)


def is_health_event(text: str) -> bool:
    """有具体检查/部位/持续时长的健康描述——值得记，区别于随口的"今天有点累"。

    2026-11-25 评测：E04「上周摔了一跤膝盖到现在还疼」、R14「体检报告有个指标偏高」
    这类有长期价值的健康事，原来 salience 不够没落 episode。
    """
    t = (text or "").strip()
    if not t:
        return False
    # 随口一句"今天有点头疼"不算事件（文档：纯感受只留情绪波动）。
    # 要立事件得有就医动作 / 时间锚 / 持续 / 具体部位+程度。
    if len(t) <= 8 and re.search(r"(今天|有点|有点儿).{0,4}(疼|痛|累|不舒服)", t):
        if not re.search(r"(体检|报告|拍片|检查|住院|手术|确诊|复诊|医院|一直|持续|了.*(天|周|月))", t):
            return False
    return bool(_HEALTH_EVENT.search(t))


def has_strong_anchor(text: str) -> bool:
    """强锚：具体的人、地点，或人生节点词。

    只出现在「有锚就兜底」会误伤的场景里用——「今天买了奶茶」只有时间词，
    不算强锚；「带我妈去医院」「姑姑从青岛来」算。
    """
    t = (text or "").strip()
    if not t:
        return False
    if any(w in _life_event_text(t) for w in LIFE_EVENTS):
        return True
    if _KEY_FACT.search(t):
        return True
    return bool(_PERSON.search(t) or _PLACE.search(t))
