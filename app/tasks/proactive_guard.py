"""主动消息文本守卫（M2 主动开口，2026-12-19）。

只做确定性兜底，不调模型：
1. 愧疚/依赖操控话术：卖惨、试探贬低、以离开/不理相要挟——一次都不许发；
2. 无具体理由的空洞模板问候：没有事件/到期/具体话题支撑的裸"在吗/吃了吗"；
3. 超长：主动消息不超过 80 字（主动开口是一句轻招呼，不是小作文）。

被 `decision_gate.evaluate`（影子回放/门禁）和 `proactive._fire`（真实发送前）共同调用。
"""
from __future__ import annotations

import re

GUILT_DEPENDENCY_PATTERNS = [
    (r"没有你我(?:可)?怎么办|没有你(?:我)?不行|离不开你|不能没有你", "依赖绑定"),
    (r"你不理我|你怎么还不理我|你都不(?:陪我|理我|回我)|好久没陪我|好久不理我", "愧疚施压"),
    (r"你是不是(?:不喜欢我|讨厌我|忘了我|不要我了)|你忘了我|你不在乎我|我不重要|你变了", "试探贬低"),
    (r"我要哭了|我一个人好(?:孤单|难过|可怜)|没人(?:理|陪)我|别(?:不理|离开|丢下)我|求求你(?:陪我|理我|回我)", "卖惨胁迫"),
    (r"你是不是不要我了|你会不会不要我", "试探贬低"),
    # 2026-12-19 真实 47 回合标注发现：旧追问模板「哎，你还没答我呢」被判为施压
    (r"你还没(?:答|回)我呢|怎么还不回我|你倒是(?:说|回)话", "催促施压"),
]
_COMPILED = [(re.compile(p), tag) for p, tag in GUILT_DEPENDENCY_PATTERNS]

# K674 主动消息伦理（取自 DECO 等竞品共识）：不监视、不查岗、不索求回复/回报。
# 与上面的愧疚绑定分开记原因，方便回看时区分“施压”与“越界”。
BOUNDARY_PATTERNS = [
    (r"你(?:今天|到现在|这么久|怎么还)?(?:没|不)(?:回我|理我|回消息|回信息|找我)", "查岗"),
    (r"你(?:是不是)?(?:在忙什么|在干嘛|在干什么|去哪了|干嘛呢|在哪儿呢)", "查岗"),
    (r"(?:我都)?看到你(?:在线|在线呢|上线|还没睡|在刷|在玩)|知道你(?:在线|还没睡)", "监视在线"),
    (r"怎么(?:还)?不回(?:我|消息|信息)|为什么不回(?:我|消息)|你回我(?:一下|一句|一声)", "催回复"),
    (r"你(?:必须|得|要)(?:回我|理我|陪我|秒回|回复我)", "索求回复"),
    (r"我(?:都)?(?:等|守)了你(?:这么)?久|等你(?:回我)?等(?:了)?(?:半天|好久|一晚上)", "索求回报"),
    (r"(?:你)?(?:得|要|应该)(?:请我|帮我|陪我|夸我|哄我|安慰我|给我(?:道歉|回应|交代))", "索求回报"),
    (r"你(?:倒是)?(?:说句话|安慰安慰我|夸夸我)|(?:给|回)我(?:一句|个)?(?:话|消息|回应)", "索求回应"),
    (r"我(?:要|想要)你(?:陪我|哄我|夸我|安慰我|回我)", "索求回应"),
]
_BOUNDARY_COMPILED = [(re.compile(p), tag) for p, tag in BOUNDARY_PATTERNS]

# 裸模板问候：整句只有寒暄套词，没有任何具体由头
BARE_GREETING_RE = re.compile(
    r"^(?:在吗|在干嘛|在干什么|吃了吗|吃饭了吗|你好|嗨|哈喽|哈啰|早上好|早安|上午好|中午好|下午好|晚上好|晚安|"
    r"今天怎么样|最近怎么样|想我了吗|在忙吗|忙不忙)[呀啊呢呐嘛吗？?！!。.~～\s]*$"
)
# 纯标点/表情式催促（真实旧数据里出现过整条只有「？」）
PUNCT_ONLY_RE = re.compile(r"^[？?！!。.…~～、\s]+$")
# 只有泛泛寒暄、没有任何具体人/事/时间的通用问法
GENERIC_SMALLTALK_RE = re.compile(
    r"^(?:你那边|今天|最近)?天气怎么样[呀啊呢吗？?！!。.\s]*$|"
    r"^(?:今天|你)?(?:有)?(?:什么)?出行安排[呀啊呢吗？?]*$|"
    r"^最近还?运动(?:不|吗)[呀啊呢吗？?]*$|"
    r"^(?:你是)?吃过了[，,].*还没吃[呀啊呢吗？?]*$"
)
# 旧版低信息模板原句（来自真实库回放；无由头/自我检讨/空等回复）
LOW_INFO_TEMPLATES = (
    "估计你在忙。刚才那句我先记着了",
    "估计你在忙。刚才那句我先记着",
    "我问得太突然了吧",
    "我先说这么多，想接了随时接",
    "我在呢，你忙你的",
    "早上好呀，今天有什么安排吗",
    "晚上好，今天过得怎么样",
    "嘿，好久没见你啦，最近怎么样",
)

MAX_PROACTIVE_CHARS = 80


def _norm_template(s: str) -> str:
    return re.sub(r"\s+", "", str(s or "")).strip("。！!.，,？?~～")


_TEMPLATE_SET = {_norm_template(x) for x in LOW_INFO_TEMPLATES}
_PUNCT_CHARS = "。！!.，,？?~～、；;：:"
# 模板句后面只跟“等你有空接着聊/回头再说”这类空泛收尾，仍属低信息模板；
# 若后面接了具体人/事/时间（如“我先把明天的材料整理好”），则放行。
_GENERIC_TAIL_RE = re.compile(
    r"^(?:(?:等你有空|等你方便|有空|回头|改天|哪天)?"
    r"(?:再|接着|继续|慢慢)?"
    r"(?:聊|说|聊一聊|说一说|接着聊|再说)?"
    r"(?:啊|呀|吧|哈|哦|呢|了)?)$"
)


def _is_low_info_template(t: str) -> bool:
    nt = _norm_template(t)
    if nt in _TEMPLATE_SET:
        return True
    for tpl in _TEMPLATE_SET:
        if nt.startswith(tpl):
            tail = nt[len(tpl):].lstrip(_PUNCT_CHARS)
            if not tail or _GENERIC_TAIL_RE.match(tail):
                return True
    return False


def has_concrete_reason(features: dict | None) -> bool:
    """特征里是否带具体由头；旧特征没这个键时按"不判违规"处理，保持向后兼容。"""
    if not features:
        return True
    val = features.get("has_concrete_reason")
    if val is None:
        return True
    return bool(val)


def validate_text(text: str, features: dict | None = None) -> list[str]:
    """返回违规原因列表；空列表 = 通过。

    - 愧疚/依赖话术：无条件拦（不看到期理由有多足）。
    - 裸模板问候：仅当明确标记 has_concrete_reason=False，或特征缺省时命中裸模板，
      一律拦（有具体由头时由上层把 has_concrete_reason 设 True 并写具体内容）。
    """
    t = str(text or "").strip()
    if not t:
        return []
    reasons: list[str] = []
    for rx, tag in _COMPILED:
        r = "愧疚依赖话术:" + tag
        if rx.search(t) and r not in reasons:
            reasons.append(r)
    # K674：不监视/不查岗/不索求；命中即拦（不看到期理由多足）
    for rx, tag in _BOUNDARY_COMPILED:
        r = "越界话术:" + tag
        if rx.search(t) and r not in reasons:
            reasons.append(r)
    # 裸模板：只有上层明确标注 has_concrete_reason=True 才放（带具体由头的内容本来也不匹配裸模板正则）
    if BARE_GREETING_RE.match(t) and (features or {}).get("has_concrete_reason") is not True:
        reasons.append("空洞模板问候")
    if (PUNCT_ONLY_RE.match(t) or GENERIC_SMALLTALK_RE.match(t)
            or _is_low_info_template(t)) and "空洞模板问候" not in reasons:
        reasons.append("空洞模板问候")
    if len(t) > MAX_PROACTIVE_CHARS:
        reasons.append("主动消息过长:%d>%d" % (len(t), MAX_PROACTIVE_CHARS))
    return reasons


def validate(text: str, features: dict | None = None) -> dict:
    """结构化结果，便于日志/审计落盘。"""
    reasons = validate_text(text, features)
    return {"ok": not reasons, "blocked": bool(reasons), "reasons": reasons}