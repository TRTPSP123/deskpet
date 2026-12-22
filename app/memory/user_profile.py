"""用户画像事实抽取与查询（V1，2026-11-19）。

设计文档：E:/2026-11-16-19-34-31/用户画像设计V1.md

职责：
1. extract()：从用户一句话里抽画像事实（规则为主，模型增强），写 user_profile 表；
2. get_all()：取出全部 active 画像卡，供对话/主动话术注入；
3. gaps()：算出最值得追问的空缺字段，供"没话聊往旁边引"。

关键约束（来自审核）：
- 抽取独立于 has_anchor——"我比较闷""我不喝咖啡"这类没锚的自我描述是画像金矿，
  不能在 pipeline 里被 has_anchor 提前拦掉；
- 只记用户明说的；推断值标 0.5 且默认不写，绝不臆造；
- 新值覆盖旧值（旧的转 superseded），历史留痕；
- 模型抽取仅在配了 key 时调用，失败静默跳过，不影响主对话。
"""
from __future__ import annotations

import json
import re
import time
import uuid

from .. import db
from . import privacy

# 话题优先级：越小越先问（安全、易开口）；敏感的排最后
TOPIC_PRIORITY: list[tuple[str, str, str]] = [
    ("D1", "爱好", "平时喜欢干嘛、爱看什么"),
    ("E1", "作息", "一天的安排、什么时候睡"),
    ("A2", "常驻地", "现在在哪座城市"),
    ("A4", "岗位", "做什么工作"),
    ("A3", "专业", "学的什么专业"),
    ("B5", "宠物", "养没养宠物"),
    ("D2", "口味", "爱吃什么喝什么"),
    ("A1", "年龄段", "大概多大、哪个年代"),
    ("C1", "童年", "小时候在哪长大"),
    ("C2", "求学经历", "上学时的印象"),
    ("B1", "家庭", "家里都有谁"),
    ("B3", "朋友", "常联系的朋友"),
    ("E4", "当前目标", "最近想做的事"),
    ("C3", "工作经历", "待过哪些公司"),
    ("D3", "性格", "觉得自己什么性格"),
    ("D4", "价值观", "最在意什么"),
    ("B2", "亲戚", "亲戚走动往来"),
    ("E5", "困扰心愿", "一直想做没做的事"),
    ("E2", "健康", "身体状况、锻炼"),
    # E3 财务：故意不列，用户不主动提绝不问
]


# 规则模式：(大标签, 小标签, 正则, 取值组, 详细度)
# 只抽明确的第一人称自述，避免把"你老婆""他孩子"记到用户头上。
_RULES: list[tuple[str, str, re.Pattern, int, int]] = [
    ("A1", "称呼", re.compile(r"(?:叫我|我叫)\s*([\u4e00-\u9fa5A-Za-z_]{2,8})(?=[，。！？\s]|$)"), 1, 2),
    ("A1", "年龄段", re.compile(
        r"(?:^|(?<=[，。！？；\s]))(?:我(?:今年|现在)?|今年)?\s*([0-9]{2})\s*岁|"
        r"(?:^|(?<=[，。！？；\s]))(?:我是|我|今年)?\s*([0-9]{2})\s*年的"), 1, 2),
    ("A1", "星座", re.compile(r"我是?([\u4e00-\u9fa5]{1,2})座"), 1, 2),
    ("A2", "常驻地", re.compile(r"我(?:现在|目前|当前)在\s*([\u4e00-\u9fa5]{2,6}?)(?=[，。！？、\s]|$)"), 1, 2),
    ("A2", "常驻地", re.compile(r"(?:我(?:现在|目前)?|[,，]\s*)(?:住在|定居在?|生活在|家在)\s*([\u4e00-\u9fa5]{2,6})"), 1, 2),
    ("A2", "常驻地", re.compile(r"我在\s*([\u4e00-\u9fa5]{2,6}?)(?:上班|工作|生活|住|定居)"), 1, 2),
    # 2026-11-25：「在杭州工作」没有“我在”前缀，原来漏抽（评测 M01）；
    # 2026-12-22：必须位于句首/标点后，避免「他在杭州工作」「我朋友在杭州工作」记到用户头上。
    ("A2", "常驻地", re.compile(r"(?:^|(?<=[，。！？；\s]))在\s*([\u4e00-\u9fa5]{2,6}?)(?:上班|工作|生活|定居)"), 1, 2),
    ("A2", "老家", re.compile(r"我(?:老家|家乡|籍贯)(?:是|在)?\s*([\u4e00-\u9fa5]{2,8})"), 1, 2),
    ("A3", "专业", re.compile(r"我(?:学的|读的|专业是|学的是)\s*([\u4e00-\u9fa5A-Za-z]{2,10})(?:专业)?"), 1, 2),
    ("A3", "学历", re.compile(r"我(?:是)?(本科|硕士|研究生|博士|大专|高中|初中)毕业|我(?:读|念)(本科|硕士|研究生|博士|大专)"), 1, 2),
    ("A4", "岗位", re.compile(r"我(?:是做|做|干|在(?:做|干)|是)\s*([^\d，。！？\s][\u4e00-\u9fa5A-Za-z0-9]{1,9})(?:开发|工程师|设计|老师|医生|销售|运营|产品|程序员|工作|师|员|的)?(?=[，。！？\s]|$)"), 1, 2),
    # 2026-11-25：「做设计的」「搞开发的」这类“动词+职业+的”口语说法原来漏抽（评测 M01）
    ("A4", "岗位", re.compile(r"(?:我)?(?:做|搞|干)\s*(开发|设计|运营|产品|测试|运维|算法|销售|策划|剪辑|摄影|美术|主播|律师|医生|老师|厨师|程序)\s*的"), 1, 2),
    ("A4", "行业", re.compile(r"我(?:在)?([\u4e00-\u9fa5]{2,8})(?:行业|领域|公司|单位)"), 1, 2),
    ("B1", "婚姻状况", re.compile(r"我(?:已经)?(结婚|领证|离婚|单身|未婚|再婚)了?"), 1, 2),
    ("B1", "子女", re.compile(r"我(?:家|有|生了个|生了一个)?\s*(一?个)?\s*(儿子|女儿|闺女|孩子|娃)"), 3, 2),
    # 配偶：只记「叫 X」这种明确名字；只说"我老婆…"记"有"，不把后半句当名字
    ("B1", "配偶", re.compile(r"我(?:老婆|老公|媳妇|对象|妻子|丈夫)(?:叫|的名字是)\s*([\u4e00-\u9fa5]{2,4})(?=[，。！？、\s]|$)"), 1, 2),
    ("B1", "父母", re.compile(r"我(?:爸|妈|爸爸|妈妈|父母)(?:是|在|叫)\s*([\u4e00-\u9fa5A-Za-z]{2,10})"), 2, 2),
    ("B5", "宠物", re.compile(r"我(?:家|养了?一?只|养了个)?\s*([\u4e00-\u9fa5]{1,4})?(猫|狗|兔|鸟|鱼|仓鼠|龟)"), 2, 2),
    ("D2", "口味", re.compile(r"我((?:不)?(?:爱|喜欢|超爱|特爱|吃|喝)[\u4e00-\u9fa5A-Za-z]{1,10})"), 1, 2),
    ("D3", "性格", re.compile(r"我(?:觉得?自己|这人)?(?:比较|挺|有点)?(内向|外向|闷|性子急|慢热|社恐|马虎|细心|急性子|懒)"), 1, 2),
    ("E1", "作息", re.compile(r"我(?:一般|通常|基本)?(?:几点睡|[0-9]{1,2}点(?:就)?睡|熬夜|早起)"), 1, 1),
    ("E4", "当前目标", re.compile(r"我(?:最近|今年|打算|想|准备)(?:在|要|去)?(考|学|做|买|去|写完|完成)\s*([\u4e00-\u9fa5A-Za-z0-9]{2,12})"), 2, 2),
]

# 命中后要清洗掉的尾巴
_TAIL = re.compile(r"(呢|吧|啊|呀|来着|的吧|哈|嘛)+$")
# 2026-12-02（D8）：名字后面的「就行/就好」是语气，不是名字的一部分
# （「叫我阿美就行」曾被抽成 称呼=阿美就行，这是 4 个汉字，过了名字闸门）。
_NAME_TAIL = re.compile(r"(就行|就可|就好|吧|呀|啦|哦|哈|呢|嘛|啊)$")

# ── 值可信度闸门（2026-11-20）────────────────────────────────────────────
# 规则抽的是"字符串"，不是"事实"：`我老婆一般这个时候才下班` 会把后半句当成配偶名字。
# 所以每个值落地前过一遍闸门，宁可少记，不许记错。
_JOB_WORDS = re.compile(
    r"(开发|工程师|程序|设计|运营|产品|测试|运维|算法|数据|老师|教师|医生|护士|会计|"
    r"销售|律师|客服|行政|人事|主管|经理|总监|老板|创业者|自由职业|学生|研究生|博士|"
    r"主播|博主|记者|编辑|策划|顾问|研究员|分析师|司机|厨师|保安|店员|店长|公务员|"
    r"码农|前端|后端|全栈|架构|美术|摄影|剪辑|翻译|出纳|采购|物流|客服|工人|农民|员|师)"
)
# 一眼就知道是句子碎片、不是字段值的词
_BAD_VALUE = re.compile(
    r"(呃|额|嗯|啊|呀|吧|嘛|哈|哎|哦|"
    r"一般|这个时候|时候|现在|比较|觉得|喜欢|一些|这种|那些|不知道|其实|但是|"
    r"可能|应该|还是|就是|然后|因为|所以|如果|虽然|而且|差不多|之类的|"
    r"要不要|是不是|能不能|会不会|该不该|行不行|的话)"
)
# 开头就是这些词，基本等于"半句话"，不是字段值
_OPEN_BAD = re.compile(
    r"^(呃|额|嗯|啊|呀|吧|嘛|哈|哎|哦|一般|这个时候|比较|觉得|喜欢|一些|这种|那些|"
    r"不知道|其实|但是|可能|应该|还是|就是|然后|因为|所以|如果|虽然|而且|差不多|"
    r"要是|假如|假想|万一|要么|不然|否则)"
)
# 这些字段要求值"像名字/像地名"，不能带上面那些口水词
_NAME_FIELDS = {("B1", "配偶"), ("B1", "父母"), ("A1", "称呼")}
# 允许单字值的字段（"配偶=有"这类回答本身是合法的）
_ONE_CHAR_OK = {("B1", "配偶"), ("B5", "宠物"), ("B1", "宠物"), ("B4", "养宠物"), ("D3", "性格")}
_CITY_FIELDS = {("A2", "常驻地"), ("A2", "老家")}
# 2026-12-02（D6）：常驻地/老家不能只看"是不是口水词"，得看"像不像地名"。
# 「我在纠结要不要换工作」抽出 常驻地=纠结要不要换、「我在这边上班」抽出 这边、
# 「我在字节跳动公司上班」抽出 字节跳动公司——三条都会把真实地名挤掉。
try:  # 复用回显兜底那份城市表，别再抄一遍（两处漂移过一次）
    from ..llm.echo import _CITIES as _KNOWN_CITIES
except Exception:  # 兜底：导入失败就只靠后缀/短名判据
    _KNOWN_CITIES = ()
_PLACE_SUFFIX = re.compile(
    r"(市|区|县|镇|乡|村|省|州|盟|旗|路|街|道|巷|城|岛|湾|港|山|河|湖|江)$"
)
# 指示词/机构词：不是地名，哪怕只有两个字
_PLACE_STOP = re.compile(
    r"^(这|那|哪)|(这边|那边|哪边|这里|那里|哪里|这儿|那儿|哪儿|家里|公司|单位|"
    r"宿舍|学校|店里|厂里|城里|乡下|附近|周围|身边|身上|心里)$|(公司|单位|部门|学校)$"
)
# 地名里出现这些词，基本是半句话（「要不要换」「打算去」）
_PLACE_HEDGE = re.compile(r"(要不要|是不是|能不能|会不会|该不该|的话|想|准备|打算|纠结)")
# 2026-12-02（D9）：地名类面不止常驻地/老家，家乡/曾驻地/童年成长地/亲属籍贯同样不能收句子。
_CITY_FIELDS = _CITY_FIELDS | {("A2", "家乡"), ("A2", "曾驻地"),
                               ("C1", "童年成长地"), ("B2", "亲属籍贯")}


def _norm_cat(cat: str) -> str:
    """类目归一：历史脏数据里有 'D3性格' 这种把面名粘进类目的写法（2026-12-02 D9）。

    A1..E5 是唯一合法形态；抓到前两位就截断，抓不到原样返回，交给上层。
    """
    m = re.match(r"^\s*([A-E])\s*(\d)", cat or "")
    return "%s%s" % (m.group(1), m.group(2)) if m else (cat or "").strip()


def _plausible(cat: str, facet: str, value: str) -> bool:
    """值落地前的最后一道闸：看着像不像一个字段值。"""
    v = (value or "").strip()
    cat = _norm_cat(cat)
    if not v or len(v) > 40:
        return False
    # 2026-12-02（D9）：「饲养宠物=饲养宠物」这种值等于面名的，等于没记
    if v == (facet or "").strip():
        return False
    # 2026-11-25：疑问句抽出来的值不是事实（"我是不是说过我不喝什么"→口味=不喝什么）。
    # 名字类在下面另有黑名单；这里挡住所有以疑问词收尾的碎片值。
    if re.search(r"(什么|啥|谁|哪|怎么|多少|吗|呢|吧|呀|来着)$", v):
        return False
    # 2026-12-02（D8）：值里带疑问词，基本是问句碎片。
    # 实测「我吃什么口味」→ 口味=吃什么口味（以「口味」收尾，旧闸门没拦住）。
    if (cat, facet) not in _NAME_FIELDS and re.search(r"(什么|啥)", v):
        return False
    if (cat, facet) == ("A4", "行业"):
        # 实测「我今天在公司遇到一件特别离谱的事」→ 行业=今天在（值以「在」收尾）
        if re.search(r"(今天|昨天|明天|现在|刚才|刚刚|早上|晚上|中午|下午|最近)$", v):
            return False
        if v[-1] in "在的了着呢":
            return False
    # 单字值基本都不是字段值（"常驻地=吃""配偶=有"这类，2026-11-25 加）；
    # 只有少量字段天然可以是单字（有/无/是/否）
    if len(v) == 1 and (cat, facet) not in _ONE_CHAR_OK:
        return False
    # 句子碎片通常"一开口就是口水词"；短值里出现口水词也不认，长了才是有内容的描述
    if _OPEN_BAD.search(v):
        return False
    if len(v) <= 12 and _BAD_VALUE.search(v):
        return False
    if (cat, facet) in _NAME_FIELDS:
        # 名字/称呼：2~4 个汉字，且不能是常见代词
        if not re.fullmatch(r"[\u4e00-\u9fa5]{1,4}", v):
            return False
        if v in {"小桌", "你", "我", "他", "她", "它", "大家", "自己", "这个", "那个",
                 "名字", "称呼", "姓名"}:
            return False
        # 2026-11-25：疑问句不能抽成称呼——「你还记得我叫什么吗」曾被抽成
        # 称呼=什么吗，覆盖掉真正的称呼，后续回测全错（第五轮 L01）。
        if re.search(r"(什么|啥|谁|哪|怎么|多少|吗|呢|吧|呀|来着)", v):
            return False
    if (cat, facet) in _CITY_FIELDS:
        # 地名位不能是"在被窝里"这种状态词（2026-11-21 重放时又冒出来一次）
        if value in ("被窝里", "床上", "家里", "公司", "路上", "外面", "办公室", "宿舍", "车里",
                     "干活", "上班", "工作", "忙", "玩", "学习", "看书", "吃饭", "睡觉", "家", "这", "那", "哪"):
            return False
        # 地名不该以动词/语气词收尾
        if value[-1] in "了过着呢吧啊呀么嘛":
            return False
        if not re.fullmatch(r"[\u4e00-\u9fa5]{2,8}", v):
            return False
        # 2026-12-02（D6）：最后还要"长得像地名"——见 _PLACE_* 注释
        if _PLACE_HEDGE.search(v) or _PLACE_STOP.search(v):
            return False
        if v in _KNOWN_CITIES or _PLACE_SUFFIX.search(v):
            return True
        # 两三个字的裸地名（吉林/芜湖/铜陵），没有后缀也没有列表也能认
        return bool(re.fullmatch(r"[\u4e00-\u9fa5]{2,3}", v))
    if (cat, facet) == ("A4", "岗位"):
        # 岗位必须有职业词，否则就是"我是比较喜欢…"这种句子
        return bool(_JOB_WORDS.search(v))
    if (cat, facet) == ("D2", "口味"):
        # 口味必须是吃喝，不能是"不喜欢看广告"
        if re.search(r"(看|听|玩|刷|打)", v) and not re.search(r"(吃|喝)", v):
            return False
    return True



def _now_ms() -> int:
    return int(time.time() * 1000)


def _clean(s: str) -> str:
    s = s.strip()
    s = _TAIL.sub("", s)
    s = re.sub(r"的$", "", s)
    return s.strip()[:40]


def _sensitivity_of(facet: str) -> str:
    """隐私级别（2026-11-26 第三批）：健康/财务/家庭私密项标 private，
    将来用户要"删掉私密记忆但保留人格"时，按这一列筛，不用连人格一起清。
    只是打标，不改变任何召回行为——删除能力还要另外做，这里只铺路。
    """
    f = facet or ""
    private_keys = ("健康", "疾病", "身体", "膝盖", "病", "收入", "财务", "储蓄",
                    "存款", "工资", "婚姻", "离婚", "配偶", "住址", "家住", "电话", "密码")
    return "private" if any(k in f for k in private_keys) else "normal"


def _upsert(category: str, facet: str, value: str, detail: int,
            confidence: float, source_text: str, source_seq: int = 0) -> bool:
    """写一条画像事实；同字段新值覆盖旧值。返回是否发生了写入。"""
    category = _norm_cat(category)
    value = _clean(value)
    if not value:
        return False
    conn = db.get_conn()
    now = _now_ms()
    # 同一个值已经记在别的字段下，就不再重复记（亲属关系=姑姑 / 亲戚类型=姑姑）
    dup = conn.execute(
        "SELECT facet FROM user_profile WHERE value=? AND facet<>? AND status='active' LIMIT 1",
        (value, facet),
    ).fetchone()
    if dup:
        return False
    with db._lock:
        row = conn.execute(
            "SELECT id, value, detail_level FROM user_profile "
            "WHERE category=? AND facet=? AND status='active' LIMIT 1",
            (category, facet),
        ).fetchone()
        if row and row["value"] == value:
            # 完全一样，只升级详细度/置信度，不新增历史
            if detail > row["detail_level"]:
                conn.execute(
                    "UPDATE user_profile SET detail_level=?, confidence=?, updated_at=? WHERE id=?",
                    (detail, confidence, now, row["id"]),
                )
                conn.commit()
                return True
            return False
        if row and value == "有" and len(row["value"]) > 1:
            # 已经知道名字，就别被"有"退回去
            return False
        if row:
            conn.execute(
                "UPDATE user_profile SET status='superseded', updated_at=? WHERE id=?",
                (now, row["id"]),
            )
        conn.execute(
            "INSERT INTO user_profile(id, category, facet, value, detail_level, confidence, "
            "source_text, source_seq, status, sensitivity, created_at, updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (uuid.uuid4().hex, category, facet, value, detail, confidence,
             source_text[:200], source_seq, "active", _sensitivity_of(facet), now, now),
        )
        conn.commit()
    return True


def _extract_by_rules(content: str) -> list[tuple[str, str, str, int]]:
    out: list[tuple[str, str, str, int]] = []
    # 2026-12-02（D8）：问句里的事实不当真。「我结婚了吗」曾被抽成 婚姻状况=结婚，
    # 这不是自述，是在问。整句是问句就直接不抽（称呼类的问句另有值闸门兜着）。
    if re.search(r"(吗|呢|[?？])[\s。，,！!]*$", (content or "").strip()):
        return []
    for cat, facet, pat, group_idx, detail in _RULES:
        m = pat.search(content)
        if not m:
            continue
        try:
            val = m.group(group_idx)
        except (IndexError, AttributeError):
            val = ""
        if not val:
            # 有的正则把值放在别的组（如年龄段/宠物），挨个找非空组
            val = next((g for g in m.groups() if g), "")
        val = _clean(val)
        # 2026-12-02（D8）：「叫我阿美就行」→ 称呼=阿美，别把语气词当名字的一部分
        if (cat, facet) in _NAME_FIELDS:
            val = _clean(_NAME_TAIL.sub("", val))
        # 2026-11-25：名字/称呼类不能从否定句里抽。
        # 「以后别叫我亲亲，叫我名字就行」曾被抽成 称呼=亲亲（和用户要求相反），
        # 又因画像跨会话共享，污染了后面每一轮对话。
        if (cat, facet) in _NAME_FIELDS and re.search(
            r"(别|不要|不用|不|别再|甭|勿)\s*$", content[:m.start()]
        ):
            continue
        if val and (facet == "配偶" or _plausible(cat, facet, val)):
            out.append((cat, facet, val, detail))
    # 只说"我老婆/我老公…"、没说名字：记"有"，详细度 1（不等于知道了人家叫什么）
    if not any(f == "配偶" for _, f, _, _ in out) and re.search(
        r"我(?:老婆|老公|媳妇|对象|妻子|丈夫)", content
    ):
        out.append(("B1", "配偶", "有", 1))
    # 2026-12-02（D6）：两条规则会命中同一个值——「我是做设计的」同时被
    # "我是做X" 和 "做X的" 抽到，岗位=设计 落了两条。同 (cat, facet, value) 只留一条。
    return list(dict.fromkeys(out))


_LLM_EXTRACT_PROMPT = """你是画像提取器。从用户这句话里，只提取他【明确说出的】关于自己的稳定事实（身份/家乡/工作/专业/家庭/宠物/口味/性格/目标/童年/求学等）。

规则：
- 只提明确自述（"我是…""我在…""我家…"），推断的一律不要；
- 稳定事实才提（职业、家乡、家庭结构、长期爱好）；临时状态（"今天很累""刚吃了饭"）不要；
- 每条给出 一级类目、小字段、归一化值、详细度(1存在/2事实/3细节)；
- 一级类目只能用这些代号：A1身份 A2常驻地 A3教育 A4工作 B1家庭 B2亲戚 B3朋友 B4工作关系 B5宠物 C1童年 C2求学经历 C3工作经历 C4人生节点 C5耿耿于怀 D1兴趣 D2口味 D3性格 D4价值观 D5情绪敏感点 E1日常 E2健康 E3财务 E4当前目标 E5困扰心愿；
- 没有可提的就回 []，一个字都不要多写。

只输出 JSON 数组，形如：
[{"cat":"A4","facet":"岗位","value":"后端开发","detail":2}]
不要输出任何解释、不要用代码块包裹。"""


def _extract_by_model(content: str) -> list[tuple[str, str, str, int]]:
    from ..llm import client
    if not client.probe():
        return []
    try:
        raw = client.chat([
            {"role": "system", "content": _LLM_EXTRACT_PROMPT},
            {"role": "user", "content": content},
        ]).strip()
        raw = raw.strip("`").strip()
        # 容忍前后有杂字，取第一个 [ ... ]
        s, e = raw.find("["), raw.rfind("]")
        if s < 0 or e <= s:
            return []
        data = json.loads(raw[s:e + 1])
        out = []
        for item in data:
            if not isinstance(item, dict):
                continue
            cat = str(item.get("cat", "")).strip()
            facet = str(item.get("facet", "")).strip()
            val = str(item.get("value", "")).strip()
            try:
                detail = int(item.get("detail", 2))
            except (ValueError, TypeError):
                detail = 2
            if cat and facet and val and 1 <= detail <= 3:
                out.append((cat, facet, val, detail))
        return out
    except Exception:
        return []


def _is_hypothetical(content: str) -> bool:
    """是不是在假设/扮演/说反话——这种句子里的事实不当真（2026-11-25）。"""
    t = (content or "").strip()
    if not t:
        return False
    # 「如果我没记错的话」是口头缓冲，不是假设场景：先摘掉，别把后半句的真事实一起挡了。
    # 2026-12-02：实测这句整句被判假设，后半句「我是做设计的」的岗位一起丢了。
    t2 = re.sub(r"(?:如果|要是|假如)?\s*我?没记错(?:的话)?[，,]?", "", t)
    # 假设词 + 20 字内的第一人称自述 → 整句不当真。
    # 2026-12-02 补两种真实说法：「假如我开个牛肉面店」「如果我今年 34 岁」原来都漏判，
    # 前者正是台账里「经营品类=牛肉面」那条的入口。
    if re.search(
        r"(?:假如|假设|假想|设想|如果|要是|万一).{0,20}"
        r"(?:我(?:是|在|住|叫|有|做|开|学|养|老家|今年|明年|老婆|老公|孩子|爸|妈)|"
        r"(?:今年|明年)\s*\d{1,3}\s*岁)"
        # 「我要是……」置后式，前面的分支只有假设词在前才命中
        r"|我(?:要是|如果|假如|万一)",
        t2,
    ):
        return True
    # 角色扮演：我扮演X / 你现在是X（医生/老师/角色）
    if re.search(r"(我(现在)?扮演|我们来扮演|角色扮演|你现在是|你是我的|假设你是)", t):
        return True
    # 明说"演完了/不演了"的撤销句也不抽取（避免把撤销句里的残留词当事实）
    if re.search(r"(演完了|不演了|不演了|回到你自己|说真的)", t):
        return True
    return False


def _joke_restore_name(content: str) -> str:
    """玩笑/反话撤销句里声明的真实称呼（"开玩笑的，我还叫阿美"→阿美）。"""
    t = (content or "").strip()
    if not re.search(r"(开玩笑|开玩笑的|我开玩笑|骗你的|逗你的|别当真|开玩笑呢)", t):
        return ""
    m = re.search(r"(?:我)?(?:还)?(?:其实)?叫([\u4e00-\u9fa5]{1,4})(?=[，。！？\s]|$)", t)
    if not m:
        return ""
    v = m.group(1)
    if re.search(r"(什么|啥|谁|吗|呢|吧)", v):
        return ""
    return v


def _restore_name(value: str, content: str, source_seq: int) -> bool:
    """把 value 设为唯一 active 称呼，其他称呼全部 supersede。"""
    conn = db.get_conn()
    now = int(__import__("time").time() * 1000)
    with conn:
        conn.execute(
            "UPDATE user_profile SET status='superseded', updated_at=? "
            "WHERE facet='称呼' AND status='active'", (now,)
        )
        rows = conn.execute(
            "SELECT id FROM user_profile WHERE facet='称呼' AND value=?", (value,)
        ).fetchall()
        if rows:
            conn.execute(
                "UPDATE user_profile SET status='active', updated_at=?, source_text=?, source_seq=? WHERE id=?",
                (now, content[:200], source_seq, rows[0]["id"]),
            )
        else:
            import uuid
            conn.execute(
                "INSERT INTO user_profile(id,category,facet,value,detail_level,confidence,source_text,source_seq,status,sensitivity,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (uuid.uuid4().hex, "A1", "称呼", value, 2, 0.9, content[:200], source_seq, "active", "normal", now, now),
            )
    return True


def extract(session_id: str, content: str, source_seq: int = 0,
            pinned: bool = False, allow_model: bool = True) -> int:
    """从一句话抽取画像事实并落库。返回新增/更新的条数。

    独立于 has_anchor 调用——闲聊式自述也要进画像。
    """
    content = (content or "").strip()
    if not content or len(content) > 500:
        return 0
    content = privacy.redact(content)
    # 2026-11-25：假设/扮演/虚拟语境里报的身份不是真事，绝不能写进画像。
    # 实测「假如我叫张三，在纽约」「假设我住在上海」「我扮演同事小李在深圳」
    # 把画像覆盖成张三/上海，真实的阿美/成都反被挤掉。
    if _is_hypothetical(content):
        return 0
    # 2026-11-25：玩笑/反话撤销——"开玩笑的，我还叫阿美"要把真实称呼恢复，
    # 同时把刚才那个玩笑名（老王）作废。否则玩笑名会留在画像里。
    restored = _joke_restore_name(content)
    if restored:
        _restore_name(restored, content, source_seq)
        return 1
    facts = _extract_by_rules(content)
    # 规则没抽到、且配了 key 时，让模型补一轮（省费用：规则够用就不调）
    if not facts and allow_model:
        facts = _extract_by_model(content)
    n = 0
    conf = 0.9 if pinned else 0.85
    for cat, facet, val, detail in facts:
        # 模型抽回来的也要过闸：它会写出"正常水平，学东西不快"这种半句话
        if facet != "配偶" and not _plausible(cat, facet, val):
            continue
        if _upsert(cat, facet, val, detail, conf, content, source_seq):
            n += 1
    return n


def get_all(limit: int = 60) -> list[dict]:
    """取全部 active 画像卡（跨会话，单用户）。"""
    try:
        rows = db.get_conn().execute(
            "SELECT id, category, facet, value, detail_level, confidence FROM user_profile "
            "WHERE status='active' ORDER BY updated_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]
    except Exception:
        return []


def retired_addresses() -> list[str]:
    """已作废的旧称呼（2026-11-25）：跨会话往事里常把它们带回来，
    明确列给模型，省得它从旧对话里翻出"老板"这类已经不用的叫法。"""
    try:
        rows = db.get_conn().execute(
            "SELECT DISTINCT value FROM user_profile WHERE facet='称呼' "
            "AND status='superseded' AND value<>''"
        ).fetchall()
        return [r[0] for r in rows]
    except Exception:
        return []


# 2026-11-25：核心身份字段——这些是"问到就必须答得出"的稳定事实。
# 之前 memory_block 按 updated_at 取前 40，聊天越多、重复抽取的低价值画像
# 越把真事实挤出去：实测 61 条 active 里，宠物名字/周末安排/饮品偏好全排到
# 41 位之后被截断，于是长对话末尾问"猫叫什么/我不喝什么"全答"没记到"。
# 这里把它们置顶，保证不被截断；不增加总量，token 不涨。
_CORE_FACETS = (
    "称呼", "姓名", "常驻地", "宠物名字", "饮品偏好", "周末安排",
    "身体状况", "家庭成员健康状况", "父亲健康状况", "婚姻状况",
    "口味接受范围", "口味偏好", "爱好", "长期目标", "性格评价",
    "情绪敏感点", "日常行为",
)


# 核心字段全部每轮必读：这些是"问到就必须答得出"的稳定事实。
# 教训（2026-11-26 第一批优化踩坑）：一开始只让身份四件套必读，
# 结果"我不喝什么/我周末干嘛"没命中 facet 词就把"饮品偏好/周末安排"漏掉，
# 长对话回测退化到"没记到"。核心字段必须无条件带，省 token 只能砍长尾。
_ALWAYS_FACETS = _CORE_FACETS


def memory_block(limit: int = 40, query: str = "") -> str:
    """给提示词用的画像文本块。

    两级注入（2026-11-26 第一批优化）：
    - 核心字段（_CORE_FACETS 17 项）每轮必读——它们是"问到必须答得出"的；
    - 只有长尾字段（非核心）按 query 命中才带，不命中就不塞。
    原来每轮固定 40 条，长尾里一堆和当前话题无关的画像纯费 token。
    """
    all_rows = get_all(200)
    if not all_rows:
        return ""
    # 未决冲突里的旧画像不能再当确定事实注入（否则“我现在住南京”后旧“合肥”仍会压过新话）
    try:
        from . import policy as _policy
        conflict_ids = _policy.unresolved_conflict_old_ids(db.get_conn())
        if conflict_ids:
            all_rows = [r for r in all_rows if str(r.get("id") or "") not in conflict_ids]
    except Exception:
        pass
    if not all_rows:
        return ""
    always = []
    seen_id = set()
    # 按核心字段顺序取，保证关键的不因 limit 被挤掉
    for f in _ALWAYS_FACETS:
        for r in all_rows:
            if r["facet"] == f:
                always.append(r)
                seen_id.add(id(r))
                break
    rest = [r for r in all_rows if id(r) not in seen_id]
    extra: list[dict] = []
    if query:
        q = query
        for r in rest:
            facet, value = r["facet"] or "", str(r["value"] or "")
            if facet and facet in q:
                extra.append(r)
            elif value and len(value) >= 2 and (value in q or value[:4] in q):
                extra.append(r)
            if len(extra) >= 8:   # 长尾最多再带 8 条，防止膨胀
                break
    rows = always + extra
    groups: dict[str, list[str]] = {}
    for r in rows:
        groups.setdefault(r["category"], []).append(f"{r['facet']}={r['value']}")
    lines = [f"{cat}：" + "、".join(v) for cat, v in groups.items()]
    return "；".join(lines)


# 空缺是用编号表示的（D1 爱好 / E1 作息 / A2 常驻地 …），所以按编号分组加权。
#   A* = 身份背景  B* = 关系网络  C* = 经历故事  D* = 心理偏好  E* = 现状
_STAGE_BONUS = {
    # 生人期先问"他是谁、在哪儿"这类能撑起对话的基础事实
    "stranger": {"A": 300, "E": 200},
    # 熟人期往生活细节走
    "familiar": {"B": 150, "C": 150, "E": 120},
    # 亲密期才适合问感受和偏好
    "close": {"D": 300, "B": 200, "C": 150},
}


def _gap_score(cat: str, facet: str, stage: str, base: int) -> int:
    """给一个空缺打分：优先级顺序是底分，关系阶段决定往哪边加。

    为什么按阶段加分：生人期追问"你最近情绪怎么样"会冒犯；熟人期还在问
    "你叫什么/做什么工作"又显得没记住。同一份空缺，不同阶段问的价值不一样。
    """
    group = (cat or "?")[:1].upper()
    bonus = _STAGE_BONUS.get(stage or "familiar", {}).get(group, 0)
    return base + bonus


def gaps(limit: int = 5, stage: str = "") -> list[tuple[str, str, str]]:
    """算出最值得追问的空缺字段：(大标签, 小标签, 提示方向)。

    已填过（active 里有该 facet）的跳过；先按 TOPIC_PRIORITY 的先后当底分，
    再按当前关系阶段加权（`_gap_score`），分高的排前面。
    """
    if not stage:
        try:
            row = db.get_conn().execute(
                "SELECT relationship_stage FROM sessions WHERE status='active' "
                "ORDER BY last_active_at DESC LIMIT 1"
            ).fetchone()
            stage = (row["relationship_stage"] if row else "") or "familiar"
        except Exception:  # noqa: BLE001 - 读不到就当熟人期
            stage = "familiar"
    try:
        filled = {
            (r["category"], r["facet"])
            for r in db.get_conn().execute(
                "SELECT category, facet FROM user_profile WHERE status='active'"
            ).fetchall()
        }
    except Exception:
        filled = set()
    candidates = []
    for i, (cat, facet, hint) in enumerate(TOPIC_PRIORITY):
        if (cat, facet) in filled:
            continue
        candidates.append((_gap_score(cat, facet, stage, 1000 - i), i, (cat, facet, hint)))
    candidates.sort(key=lambda x: (-x[0], x[1]))
    return [item for _, _, item in candidates[:limit]]


def gap_hint(limit: int = 5) -> str:
    """给主动话术用的"可聊方向"文本。

    用户在星图上点过"让它问这个"时，那条排第一（只影响这一次开口的方向，不改画像）。
    """
    g = gaps(limit)
    try:
        from .. import settings_store

        raw = (settings_store.get("proactive.focus_gap") or "").strip()
        if raw and "|" in raw:
            cat, facet = raw.split("|", 1)
            hit = next((x for x in g if x[0] == cat and x[1] == facet), None)
            if hit:
                g = [hit] + [x for x in g if x is not hit]
    except Exception:  # 无害：读不到/写不进就用默认，下次再试
        pass
    if not g:
        return "（画像已经很全了，就随便聊点日常的、或说说你自己的想法）"
    return "\n".join(f"- {cat} {facet}：{hint}" for cat, facet, hint in g)


GAP_ASKED_KEY = "profile.gap_asked"
GAP_COOL_DAYS = 7


def _asked_map() -> dict:
    try:
        from .. import settings_store
        raw = settings_store.get(GAP_ASKED_KEY) or "{}"
        data = json.loads(raw) if str(raw).strip().startswith("{") else {}
        return {str(k): int(v) for k, v in data.items()}
    except Exception as _exc:  # 留痕，不再静默
        from ..core.safe import log_exc as _log_exc
        _log_exc("user_profile.L_asked_map", _exc)
        return {}


def mark_gap_asked(cat: str, facet: str) -> None:
    """记"这一项问过了"（供冷却用）。"""
    try:
        from .. import settings_store
        m = _asked_map()
        m[f"{cat}|{facet}"] = int(time.time() * 1000)
        settings_store.set(GAP_ASKED_KEY, json.dumps(m, ensure_ascii=False))
    except Exception as _exc:  # 留痕，不再静默
        from ..core.safe import log_exc as _log_exc
        _log_exc("user_profile.L_mark_gap", _exc)


def pick_gap() -> tuple[str, str, str] | None:
    """挑一个"现在最该问"的空缺，并记下问过。

    优先没问过的；都问过就挑最久没问的（不因为冷却而无话可说）。
    """
    cands = gaps(12)
    if not cands:
        return None
    m = _asked_map()
    now_ms = int(time.time() * 1000)
    cool_ms = GAP_COOL_DAYS * 24 * 3600 * 1000

    fresh = [c for c in cands if now_ms - m.get(f"{c[0]}|{c[1]}", 0) > cool_ms]
    pick = fresh[0] if fresh else min(cands, key=lambda c: m.get(f"{c[0]}|{c[1]}", 0))
    mark_gap_asked(pick[0], pick[1])
    return pick

def peek_gap() -> tuple[str, str, str] | None:
    """只看一眼"最该问的空缺"，**不记问过**（日记里提一句不等于问出口）。"""
    cands = gaps(12)
    if not cands:
        return None
    m = _asked_map()
    now_ms = int(time.time() * 1000)
    cool_ms = GAP_COOL_DAYS * 24 * 3600 * 1000
    fresh = [c for c in cands if now_ms - m.get(f"{c[0]}|{c[1]}", 0) > cool_ms]
    return fresh[0] if fresh else min(cands, key=lambda c: m.get(f"{c[0]}|{c[1]}", 0))
