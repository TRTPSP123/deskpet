"""主动话题的十类库 + 轮换（2026-11-22，含 2026-11-22 #26 话题块）。

为什么要写死这十类：模型自己"换维度"经常还是换皮——同一部剧换个说法而已。
给一个固定清单并按窗口轮换，才是真的散开。
"""

# (键, 给它的一句话提示)
TOPIC_KINDS = [
    ("兴趣", "他真正爱看爱玩的那点东西，别问剧情，问感受"),
    ("家人朋友", "他身边的人：谁最近怎么样、他们怎么看事"),
    ("工作学习", "他最近在忙什么、顺不顺、有没有烦的"),
    ("身体作息", "睡得怎么样、累不累、有没有哪不舒服"),
    ("钱与花销", "买什么、值不值、舍不得花的地方"),
    ("季节天气", "外面什么样、换季了、这种天适合干什么"),
    ("吃喝", "今天吃什么、哪家好吃、口味上的偏好"),
    ("出行", "去哪儿、路上、想不想出去走走"),
    ("旧事", "以前聊过的某件事、当时没说完的话"),
    ("你自己", "你自己的想法、一个小念头、对某件事的看法"),
]

import json

HIST_KEY = "proactive.topic_hist"
WINDOW = 9          # 最近 9 条里没出现过的优先（10 类 → 每 10 次正好轮完一圈）


def pick(hist):
    """给最近用过的话题键列表，挑下一个。十条一轮，窗口 6 内不重复。"""
    hist = list(hist or [])
    for k, _hint in TOPIC_KINDS:
        if k not in hist[-WINDOW:]:
            return k
    return TOPIC_KINDS[len(hist) % len(TOPIC_KINDS)][0]


def hint_of(kind):
    for k, h in TOPIC_KINDS:
        if k == kind:
            return h
    return ""


def push(hist, kind, cap=12):
    out = list(hist or [])
    out.append(kind)
    return out[-cap:]


def load_hist():
    from .. import settings_store as st
    try:
        raw = st.get(HIST_KEY) or "[]"
        got = json.loads(raw) if isinstance(raw, str) else raw
        return [str(x) for x in got][-WINDOW * 2:]
    except Exception:
        return []


def save_hist(hist):
    from .. import settings_store as st
    try:
        st.set(HIST_KEY, json.dumps(list(hist)[-WINDOW * 2:], ensure_ascii=False))
    except Exception:
        pass


def next_kind():
    """读历史 → 挑一个 → 立刻记账（记账与用不用这条话头无关，宁可多轮一次）。"""
    hist = load_hist()
    kind = pick(hist)
    save_hist(push(hist, kind))
    return kind


def st_get(key):
    from .. import settings_store as st
    return st.get(key)


def st_set(key, value):
    from .. import settings_store as st
    st.set(key, value)


# #26 话题块：每一类给几个"具体能说什么"，避免只说方向不说内容。
ANGLES = {
    "兴趣": ["最近在追的那部/那本，最上头的是哪一段", "有没有哪次看得停不下来", "这爱好最花钱的地方在哪"],
    "家人朋友": ["家里人最近的身体或心情", "朋友里谁最近有变化", "家里人怎么看你现在的忙"],
    "工作学习": ["手上最烦的那件事", "最近学到了什么新东西", "跟人配合顺不顺"],
    "身体作息": ["最近几点睡、睡得踏实吗", "有没有哪块一直不舒服", "一天里最累的是哪个点"],
    "钱与花销": ["最近一笔觉得值的花销", "有什么舍不得买的", "这个月哪项开销超了预期"],
    "季节天气": ["换季了衣服被褥的折腾", "这种天最适合干什么", "天气对身体或心情的影响"],
    "吃喝": ["最近吃到的好吃的一口", "有没有想复刻的菜", "口味上最近的变化"],
    "出行": ["最近一次出门去了哪", "路上遇到的小事", "有没有想去但一直没去的地方"],
    "旧事": ["之前提过但没说完的那件事", "某件当时没在意、后来想起的事", "上次聊到一半的话题"],
    "你自己": ["对某件事的真实看法", "一个没说出口的小念头", "最近自己身上的一点变化"],
}

ANGLE_KEY = "proactive.angle_hist"
ANGLE_WINDOW = 12   # 最近 12 个落点内不重复


def _load_angles():
    try:
        raw = st_get(ANGLE_KEY) or "[]"
        got = json.loads(raw) if isinstance(raw, str) else raw
        return [str(x) for x in got]
    except Exception:
        return []


def _save_angles(items):
    try:
        st_set(ANGLE_KEY, json.dumps(list(items)[-ANGLE_WINDOW * 3:], ensure_ascii=False))
    except Exception:
        pass


def angle_of(kind):
    """挑这一类里最近没用过的一个具体落点；挑不到就按顺序轮。"""
    pool = ANGLES.get(kind) or []
    if not pool:
        return ""
    hist = _load_angles()
    used = {h.split("|", 1)[1] for h in hist if "|" in h and h.split("|", 1)[0] == kind}
    for a in pool:
        if a not in used:
            _save_angles(hist + ["%s|%s" % (kind, a)])
            return a
    a = pool[len([h for h in hist if h.startswith(kind + "|")]) % len(pool)]
    _save_angles(hist + ["%s|%s" % (kind, a)])
    return a

