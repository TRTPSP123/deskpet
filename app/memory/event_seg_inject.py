# -*- coding: utf-8 -*-
"""D4 事件分段记忆 · 线上注入（K265，融合不替换）。

依据：45 场景语义判分 —— 逐条消息 19/45（42.2%）vs 事件分段 40/45（88.9%），
配对 B 独中 21、A 独中 0，McNemar p<0.0001（K264）。按 v0.2「胜出才进线上」口径
接进 `build_messages` 的记忆块：**不是替换现有记忆，而是在其后追加一段
“按事情记的旧事”**（事件摘要 + 命中原话，≤220 字）。

约束：
- 开关 `memory.event_seg_inject`（默认开）：关掉完全回到旧行为；
- 只读同会话最近消息，纯本地、0 LLM、不写库；
- 当前这句本身不进候选（回答的是“以前记下的”）；
- 任何异常返回 ""，绝不让聊天失败；
- 追加后与旧记忆一起过 M1 许可门（锁词/作废旧值整行剔除，见 context.build_messages）。

线上门（K265 加）：只在“用户这轮像是在问以前的事”时才检索注入。
离线 45 条探针全是「……最后/后来……？」的问法；但线上日常句（在吗/晚安/今天好累）
在 `retrieve_events` 里要么空手兜底成“最近那件”，要么靠“帮我/我想”这类通用 2-gram
蹭到 0.2~0.4 分（实测 27 句日常里 19 句会误注入），所以线上必须加“回忆线索 + 问句”
双门，不能照搬评测里的裸检索。
"""
from __future__ import annotations

import re

from ..core.safe import log_exc as _log_exc

MAX_MESSAGES = 200
TOP = 2
MAX_CHARS = 220

HEADER = "【按事情记的旧事（你自己记着的）】"
FOOTER = "（这些是你自己记着的旧事。他问起以前的事、这里写了结论就照实说，别答「你没说过」。）"

# 回忆线索：明确指向“以前聊过的某件事”
_RECALL_CUE = re.compile(
    r"(之前|以前|上次|上回|那次|那件|那事|那件事|那个事|"
    r"后来.{0,6}(怎么|怎样|咋样|如何|呢|结果|定|选|去|弄)|"
    r"最后.{0,4}(定|买|选|报|弄|办|做|租|铺|送|改|练|搬|订|处理|安排|学|去|"
    # K271：去掉裸「的」——真实库审计里「…最后到目的地的时候只有七八千人」这种叙述句靠「最后…的」
    # 蹭中门禁；「最后买的是哪个」仍能被句内的「哪」接住（.{0,4} 内），不影响回忆问句。
    r"怎么|怎样|咋样|如何|哪|什么|谁|几|了没|得|还是)|"
    r"记得|记不记得|说过|聊过|来着|定下来|说好)"
)
# 问句/追问迹象（语音转写可能没标点，所以不只看问号）
_ASK_HINT = re.compile(
    r"[？?]|吗|呢|来着|哪|怎么|怎样|咋|什么|谁|几|多少|如何|还是|有没有|是不是|"
    r"了没|多久|说说|讲讲|告诉我|再说说"
)


# K277：名字/称呼问法的词面桥——「我叫什么来着」↔「我称呼是什么 / 你让我称呼你阿美」
# （用户口语说“叫/名字”，原话里记的是“称呼/喊”，2-gram 完全对不上，只靠单字「叫/什」蹭分）。
_NAME_ASK = re.compile(
    r"(我叫什么|我叫啥|叫我什么|叫我啥|怎么称呼我|称呼我什么|我(?:的)?名字|我名(?:字)?(?:叫|是)?啥|喊我什么|他们叫我什么)"
)


def expand_query(query: str) -> str:
    """K277：把名字/称呼问法扩上“称呼 名字”两个检索词；其它问法原样返回。"""
    q = query or ""
    if _NAME_ASK.search(q):
        return q + " 称呼 名字"
    return q


def wants_recall(query: str) -> bool:
    """这轮像不像在问“以前那件事”——回忆线索 + 问句迹象，两条都中才算。"""
    q = query or ""
    return bool(_RECALL_CUE.search(q) and _ASK_HINT.search(q))


def _truthy(v, default: bool = True) -> bool:
    if v is None:
        return default
    if isinstance(v, bool):
        return v
    s = str(v).strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off", ""):
        return False
    return default


def enabled() -> bool:
    try:
        from ..settings_store import get as get_setting
        return _truthy(get_setting("memory.event_seg_inject", True), True)
    except Exception:  # noqa: BLE001
        return False


def recent_boundary_seq(past: list[dict], now_ms: int | None = None) -> int:
    """K275 近窗去重：返回「最近对话窗口里已经能看到的第一条消息 seq」，窗口为空返回 0（不过滤）。

    与 context._recent_history 对齐：最近 context_recent_turns*2 条 user/assistant 消息；
    今天第一次开口（今天之前/当前这条之前没有今天的 user 消息）时只算今天的消息。
    命中事件整条落在这个窗口内时不再注入——模型近窗已能直接读到，D4 边际≈0，多一段块反而干扰
    （K273 真实库回放实测 + K274 审计：76 个非空块里 56 个整条都在最近 24 条消息里）。
    """
    try:
        from ..config import config as _cfg
        n = int(getattr(_cfg, "context_recent_turns", 12) or 12) * 2
    except Exception:  # noqa: BLE001
        n = 24
    p = [r for r in (past or []) if (r.get("role") or "") in ("user", "assistant")]
    if not p:
        return 0
    try:
        import datetime
        # 线上不传 now_ms 用今天；离线审计历史语料时传该条消息的 time，按「当时那一天」对齐 first_today
        _day = (datetime.datetime.fromtimestamp(now_ms / 1000).date() if now_ms
                else datetime.date.today())
        start = int(datetime.datetime.combine(_day, datetime.time.min).timestamp() * 1000)
        earlier_today_user = any(
            (r.get("role") or "") == "user" and int(r.get("time") or 0) >= start for r in p)
        if not earlier_today_user:
            p = [r for r in p if int(r.get("time") or 0) >= start]
    except Exception:  # noqa: BLE001
        pass
    if not p:
        return 0
    return int(p[-n:][0].get("seq") or 0)


def build_block(session_id: str, query: str) -> str:
    """返回要追加进记忆块的文本；无相关旧事 / 关闭 / 出错时返回 ""。"""
    if not enabled():
        return ""
    q = (query or "").strip()
    if not q or not session_id:
        return ""
    if not wants_recall(q):
        return ""
    try:
        from .. import db
        from . import event_seg as es

        conn = db.get_conn()
        rows = [dict(r) for r in conn.execute(
            "SELECT seq, role, content, time FROM messages "
            "WHERE session_id=? AND status='normal' ORDER BY seq DESC LIMIT ?",
            (session_id, MAX_MESSAGES)).fetchall()]
        if len(rows) < 4:
            return ""
        rows.reverse()  # 按 seq 升序

        # 当前这句（最后一条 user 消息）不进候选：它自己不是“以前记下的”
        cut = 0
        for r in rows:
            if (r.get("role") or "") == "user":
                cut = int(r.get("seq") or 0)
        past = [r for r in rows if int(r.get("seq") or 0) < cut]
        if len(past) < 3:
            return ""

        events = es.segment_events(past, max_messages=MAX_MESSAGES, gap_minutes=30)
        # K277：名字/称呼问法扩词后再检索（#18「我叫什么来着」→ 命中「你让我称呼你阿美」）
        q_exp = expand_query(q)
        got = es.retrieve_events(events, q_exp, top=TOP, max_chars=MAX_CHARS, fallback=False)
        # K275：整条都落在最近对话窗口里的事件不再重复注入（模型近窗已经看得到）
        _b = recent_boundary_seq(past)
        if _b:
            got = [g for g in got if int(g.get("seq_start") or 0) < _b]
        # K274：第 2 条起必须与 query 有真词面重合（2-gram 交集），不能只靠单字加分挤进来。
        # 45 条探针里 #20「坐月子…怎么安排的」改掉单字停用字后，第 2 条蹭到一条寒暄事件
        # 「在干嘛呢；差不多该忙正事了」成了垃圾行；首条仍保留同义单字召回（如 #18 英语↔口语）。
        if len(got) > 1:
            qg = es._content_grams(q_exp)
            def _eg(g):
                tx = str(g.get("summary") or "") + " " + " ".join(
                    str(ln.get("text") or "") for ln in (g.get("lines") or [])) + " " + " ".join(
                    str(k) for k in (g.get("keywords") or []))
                return es._content_grams(tx)
            got = got[:1] + [g for g in got[1:] if qg & _eg(g)]
        # K278：命中句前置——命中句原来只在摘要末尾的「（原话：…）」里，大事件摘要行常与问题无关
        # （#18 块首是「成都天冷了；想完觉得风险大就算了…」，答案「你让我称呼你阿美」藏在原话里，
        # 真模型 2 次采样有 1 次直接忽略块答"没记到"）。命中句不在摘要正文里时，把它挪到行首、摘要正文放括号里。
        lines = []
        for g in got:
            sm = str(g.get("summary") or "").strip()
            hit = str(g.get("hit_line") or "").strip()
            orig = sm.split("（原话：", 1)[0].strip()
            if hit and hit not in orig and orig:
                sm = f"{hit}（{orig}）"
            if sm:
                lines.append(sm)
        if not lines:
            return ""
        body = "\n".join("- " + x for x in lines)
        return HEADER + "\n" + body + "\n" + FOOTER
    except Exception as exc:  # noqa: BLE001
        _log_exc("event_seg_inject", exc)
        return ""