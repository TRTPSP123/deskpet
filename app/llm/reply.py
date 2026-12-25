"""回复生成编排：安全闸门 → 情绪 → 生成 → 多样性/一致性 → 记录。

ws.py 与 api/message.py 共用此入口，避免两处重复。
"""
from __future__ import annotations

import re

from ..core import context as context_mod
from ..core import expression
from ..core import quota
from ..core.safe import log_exc as _log_exc, log_info
from ..persona import emotion as emotion_mod
from ..persona import emotion_state
from ..safety import gate, rules
from . import client


def _depth_on(content: str) -> bool:
    """这一轮要不要往深了聊。

    两种触发：主人在设置里开了「深度对话」；或他这句话本身就在要深度
    （「帮我分析分析」「你怎么看」「为什么」这类重活）。日常闲聊不触发——
    不然每句都变成长文，反而假。
    """
    try:
        from .. import settings_store
        v = str(settings_store.get("chat.depth_mode", "") or "").strip().lower()
        if v in ("1", "true", "on", "yes"):
            return True
    except Exception as _exc:  # noqa: BLE001
        _log_exc('reply.depth_setting', _exc)
    try:
        from ..core import context as _ctx
        return _ctx.is_deep_request(content)
    except Exception:  # noqa: BLE001
        return False


# 深度模式：明确压过人格卡里"简短/两三句/不写小作文"的长度条款。
# 不写成"分点论述"——那不是这个角色的说话方式，会立刻变成客服腔。
_DEPTH_BLOCK = (
    "\n\n【这一轮往深了聊（主人开着深度模式）】"
    "上面人格卡里「句子要短」「两三句」「最多三段」「几十字到一百多字」「不写小作文」"
    "这些**长度上的要求，这一轮不适用**。"
    "拿出你真实的判断，别给「各有各的好」这种两边都对的场面话；"
    "再用几段把理由摊开：你自己的感受、具体的例子、或者反过来想一想的那一面。"
    "句子照样说人话，不要「首先其次最后」、不要小标题、不要结尾总结套话。"
    "写到三四段、四五百字都可以，但别为了长而长——没东西可说时就短。"
)


def generate_reply(session_id: str, content: str, extra_hint: str = "",
                   origin: str = "self", attachments: list[dict] | None = None) -> dict:
    """生成回复。返回 {"reply": str, "crisis": str|None}。"""
    # 1. 安全检测（两层模型 + 上下文，2026-11-19 二次改）。
    #    关键：危机只决定"要不要额外附一条风险提示"，**绝不拦正常回复**。
    #    回话是回话，提示是提示，两码事——无论这里判出什么，下面都照常生成对话。
    crisis = rules.check_crisis(content, session_id)
    # 2026-11-19 修根因：check_crisis 正常时返回的是字符串 "none"，而外层用的是
    # `if result.get("crisis"):`——非空字符串是真，于是**每一句话**都进了危机分支：
    # record_event("none") 不记事件，crisis_warning("none") 又不认识这个级别、兜底成 high，
    # 结果每发一句都弹"重要提醒 + 心理热线"（用户反馈的"老是蹦出来、还特别快"）。
    # 这里统一归一化：只有 high / legal 才算危机，其余一律 None。
    if crisis not in ("high", "legal"):
        crisis = None

    # 1.4 K683 确定性指令路由：AI 管家开关 / 媒体 / 文件 / 日程 / 记账 / 早报晚报。
    #     纯本地指令不经过模型；「打开 AI 管家 + 任务」把任务转给总管（开启后立即接手）。
    _butler_cmd = None
    _lead_content = content
    if crisis is None and origin == "self":
        try:
            from ..core import butler_commands as _butler_cmd_mod
            _butler_cmd = _butler_cmd_mod.handle(content, session_id)
        except Exception as _exc:  # noqa: BLE001
            _log_exc("reply.butler_command", _exc)
            _butler_cmd = None
        if _butler_cmd and not _butler_cmd.get("forward_text"):
            return {"reply": _butler_cmd.get("reply", ""), "crisis": None,
                    "source": _butler_cmd.get("source", "deskpet_butler"),
                    "action": _butler_cmd.get("action", ""), "butler": _butler_cmd}
        if _butler_cmd and _butler_cmd.get("forward_text"):
            _lead_content = _butler_cmd["forward_text"]

    # 1.5 AI 工作台总管模式（K305）：开启且非危机、本人消息 → 交给 LeadAdapter，
    #     没开启返回 None，完全走原桌宠链路。
    # K315：先同步一次极简任务登记（只读 Hub 任务卡），再在总管返回后同步一次最新状态。
    try:
        from ..assistant import task_memory as _task_memory
        _task_memory.sync_task_ledger()
    except Exception as _exc:  # noqa: BLE001
        _log_exc("reply.task_ledger_pre", _exc)
    if crisis is None and origin == "self":
        try:
            from ..assistant import lead as _assistant_lead
            if attachments:
                _lead_result = _assistant_lead.generate_reply(session_id, _lead_content, attachments=attachments)
            else:
                _lead_result = _assistant_lead.generate_reply(session_id, _lead_content)
            if _lead_result is not None:
                try:
                    from ..assistant import task_memory as _task_memory
                    _task_memory.sync_task_ledger()
                except Exception as _exc:  # noqa: BLE001
                    _log_exc("reply.task_ledger_post", _exc)
                return _lead_result
        except Exception as _exc:  # noqa: BLE001
            _log_exc("reply.assistant_lead", _exc)
        if _butler_cmd and _butler_cmd.get("forward_text"):
            return {"reply": _butler_cmd.get("reply_fallback") or _butler_cmd.get("reply") or "AI 管家已打开。",
                    "crisis": None, "source": "deskpet_butler", "action": _butler_cmd.get("action", ""),
                    "butler": _butler_cmd}

    # 2. 情绪识别 + 惯性更新（先更新，context 才能读到当前态）
    label, intensity = emotion_mod.detect_emotion(content)
    emotion_state.update_emotion(session_id, label, intensity)

    # 3. 组装上下文并生成；额度耗尽时降级（跳过记忆召回，省 token，仍可聊）
    degraded = quota.is_degraded(session_id)
    meta: dict = {}
    messages = context_mod.build_messages(session_id, degraded=degraded, meta=meta)
    # D4 事件分段影子并行（K259）：后台旁路跑一次"按一件事切段 + 检索"，
    # 只写本地 `event_seg_shadow` 表，不改 messages、不进 prompt、不影响回复。
    try:
        from ..memory import event_seg_shadow as _ess
        _ess.record_async(session_id, content)
    except Exception as _exc:  # noqa: BLE001
        _log_exc("reply.event_seg_shadow", _exc)
    # 回显兜底（2026-11-25）：带一条更强的临时指令再生成一次
    if extra_hint and messages and messages[0].get("role") == "system":
        messages[0]["content"] = (messages[0]["content"] or "") + extra_hint
    # 深度模式（2026-11-29）：这一轮放开长度、给真判断；token 上限同步抬高，
    # 否则 512 会在写到一半被截断，长回复反而断在半句话上。
    deep = _depth_on(content)
    if deep and messages and messages[0].get("role") == "system":
        messages[0]["content"] = (messages[0]["content"] or "") + _DEPTH_BLOCK
    # 今天就出门了（旅行）：普通对话照常，问起才讲一件小事，别切导游腔（2026-12-01 用户定）
    if messages and messages[0].get("role") == "system":
        try:
            from ..core import travel as _travel
            _tl = _travel.trip_line("", for_proactive=False)
        except Exception as _exc:  # noqa: BLE001
            _log_exc("reply.trip", _exc)
            _tl = ""
        if _tl:
            messages[0]["content"] = (messages[0]["content"] or "") + _tl
    # 情绪 2.0（2026-12-17 审计接线）：让主模型逐句理解后附带受控 affect JSON，
    # 由程序剥离并写进状态机；模型不按格式输出时退回本地规则兜底，保证线上链路不再空转。
    try:
        from ..persona import affect as _affect_mod
        if messages and messages[0].get("role") == "system":
            messages[0]["content"] = (messages[0]["content"] or "") + _affect_mod.annotation_instruction()
    except Exception as _exc:  # noqa: BLE001
        _log_exc("reply.affect_instr", _exc)
    # 世界模型 v0.5 演出层（K239）：按上一轮情绪状态与本轮检测决定这一轮要不要明显起伏，
    # 只给模型一条方向提示，不绕过安全规则、不改写正文。
    _perf = None
    try:
        from ..persona import affect as _affect_mod
        from ..persona import performance as _perf_mod
        _prev = _affect_mod.get_state(_affect_mod.DEFAULT_KEY) or {}
        _p_state = str(_prev.get("fsm_state") or "calm")
        _p_int = float(_prev.get("fsm_intensity") or 0.0)
        _map = {"happy": "joy", "calm": "calm", "low": "low", "sad": "low", "angry": "irritated",
                "anxious": "anxious", "tired": "low", "excited": "excited", "curious": "think"}
        _c_state = _map.get(str(label or "calm"), str(label or "calm"))
        _c_int = max(0.0, min(1.0, float(intensity or 0.0)))
        _perf_reason = "normal"
        if any(w in content for w in ("开玩笑", "逗你的", "逗你玩", "骗你的", "不是真的")):
            _perf_reason = "joke"
        elif any(w in content for w in ("其实是", "真相是", "说实话")):
            _perf_reason = "reveal"
        elif _c_int >= 0.85:
            _perf_reason = "acute"
        _topic = ""
        if _perf_reason not in ("joke", "reveal"):
            try:
                from ..memory import tags as _tg
                _topic = str(_tg.tag_of(content) or "")
            except Exception:
                _topic = ""
        _cands = []
        for _x in (_c_state, "joy", "irritated", "hurt", "low", "calm"):
            if _x not in _cands:
                _cands.append(_x)
        _perf = _perf_mod.decide_for_session(
            session_id, prev_state=_p_state, prev_intensity=_p_int,
            curr_state=_c_state, curr_intensity=_c_int,
            reason=_perf_reason, topic_id=_topic, candidates=_cands,
        )
        if messages and messages[0].get("role") == "system":
            if _perf.get("strong"):
                messages[0]["content"] = (messages[0]["content"] or "") + (
                    f"\n\n【这一轮的情绪演出】允许比平时明显一点：先给「{_perf.get('preferred_state')}」"
                    "这个方向，短而快；别解释规则、别前后矛盾，说完仍落回你的角色底色。"
                )
            elif _perf.get("mode") == "consecutive_cap":
                messages[0]["content"] = (messages[0]["content"] or "") + (
                    "\n\n【这一轮的情绪演出】刚才已经起伏过一次，这轮收着点，别连续大起大落。"
                )
            elif _perf.get("mode") == "same_topic_once":
                messages[0]["content"] = (messages[0]["content"] or "") + (
                    "\n\n【这一轮的情绪演出】这个话题刚翻过一次，这轮别再翻一次。"
                )
    except Exception as _exc:  # noqa: BLE001
        _log_exc("reply.performance", _exc)
    reply = client.chat(messages, max_tokens=2048 if deep else 512)

    # LLM 失败（2026-11-19 用户定）：**不接对话**，只出一条系统提示。
    # 理由：本地兜底回复是模板话，说了像敷衍，用户还以为模型在答。
    # 进重试队列，等接通了大模型再把这一轮补完（前端收到补发时会替换）。
    if "大模型调用失败" in reply or reply.startswith("（大模型调用失败"):
        from ..tasks import retry_queue
        retry_queue.enqueue(session_id, content)
        # 即便模型没接上，危机信号也照样带出去（提示与对话各自独立）
        return {"reply": "", "crisis": crisis, "source": "", "llm_failed": True, "bracket": None}

    # 3b. 情绪 2.0 后处理：剥离并校验主模型 affect JSON → 写状态机；没给合法块则本地兜底。
    #     必须在表达校验/重写之前完成，保证重写看到的是干净正文。
    try:
        from ..persona import affect as _affect_mod
        _aff_res = _affect_mod.apply_reply(
            _affect_mod.DEFAULT_KEY, content, reply, session_id=session_id,
            message_id="", prev_assistant="",
        )
        _clean_rep = _aff_res.get("reply")
        if _clean_rep is not None and str(_clean_rep) != "":
            # 不管 affect 是否通过校验，受控标注块都不能留在用户可见正文里
            reply = str(_clean_rep)
        if _aff_res.get("affect") is not None:
            reply = _aff_res.get("reply") or reply
        else:
            _affect_mod.apply_local_text(
                _affect_mod.DEFAULT_KEY, content, label, intensity, session_id=session_id,
            )
    except Exception as _exc:  # noqa: BLE001
        _log_exc("reply.affect_apply", _exc)
    # 4. 表达多样性：太像则重写一次
    rewritten = False
    if expression.is_too_similar(session_id, reply):
        reply = _rewrite(reply)
        rewritten = True

    # 5. 谄媚 / 硬约束兜底：命中则重写
    if expression.check_sycophancy(reply) or expression.check_hard_violation(reply):
        reply = _rewrite(reply)
        rewritten = True

    # 5b. 来源凭证硬拦（2026-11-18）：本轮没联网却自称"刚刷到/刚查到"，必须重写。
    # 只靠提示词不管用——模型会拿这句当挡箭牌，把"编事实"换成更难查的"编来源"。
    if _fake_source(reply, bool(meta.get("source"))):
        reply = _rewrite_no_source(reply)
        rewritten = True
    # 5b-2. 能力幻觉兜底（2026-11-25）：宣称"存了链接/随时发你"这类做不到的事
    if _fake_capability(reply):
        reply = _rewrite_no_capability(reply)
        rewritten = True
    # 5b-3. 对立式划界兜底（2026-11-25）：用户推开时别用冷话把天聊死
    if _cold_boundary(reply):
        reply = _rewrite_warm(reply)
        rewritten = True
    if meta.get("source") and not _fake_source(reply, True):
        # 真查过也别播报（2026-11-22）：界面已经标了「刚查的」，
        # 每次都说「我搜了一下」很违和，尤其它是高频动作。
        reply = _strip_search_narration(reply)

    # 5c. 多遍流水线（细节层 ⑩ ②）：只在 intensity 过阈时走第二遍，
    #     只否决不改写、总预算 800ms、超时退单遍；被否决走规则兜底。
    try:
        from ..core import multipass as _mp

        if _mp.should(content, session_id):
            _v = _mp.review(reply, content)
            if not _v.get("ok"):
                reply = _mp.fallback(reply)
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('reply.multipass', _exc)

    # 5d. 出口护栏（会话理解层 ② 真意边界 / ⑤ 真心话）：
    #     不替用户读心、不给共情台词、不把"交底"变成追问。只删句子，不改写；
    #     删空了就给一句最短的在场话。放在多遍之后、记回复之前，免得脏句进"相似度"。
    try:
        from ..core import guard as _guard

        reply, _g_hit = _guard.clean(reply)
        if _g_hit:
            log_info("guard.strip", word=_g_hit, session=session_id[-8:])
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('reply.guard', _exc)

    # 6. 记录回复（供后续相似度检测）
    expression.record_reply(session_id, reply)
    # crisis 作为独立的附加信号返回：正常回复照常给，警示由上层单独广播。
    # 这样"回话是回话，风险提示是风险提示"，互不干扰。
    # 气泡上方“状态栏”（细节层 ⑤）：每条回复都有一笔，具体动作优先，没动作按情绪兜底
    bracket = None
    _intent_id = ""
    _bracket_expr = label
    if isinstance(_perf, dict) and _perf.get("strong"):
        _bpm = {"joy": "happy", "excited": "happy", "warm": "happy", "hurt": "low",
                "low": "low", "irritated": "angry", "anxious": "anxious", "calm": "calm"}
        _bracket_expr = _bpm.get(str(_perf.get("preferred_state") or ""), label) or label
    try:
        from ..core import bracket as _br
        from ..memory import tags as _tags

        try:
            from ..core import intent as _intent

            _intent_id = str((_intent.detect(content) or {}).get("intent") or "")
        except Exception:
            _intent_id = ""
        bracket = _br.for_reply(expr=_bracket_expr, tag=_tags.tag_of(content), intent=_intent_id)
        # 颜文字（细节层 ⑦）：与括号栏互斥，谁先占谁退；默认关（chat.face）
        if not bracket:
            from ..core import face as _face

            _face.tick(session_id)
            bracket = _face.pick(session_id, reply, label)
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('reply.bracket', _exc)
    # 每条回复都要有一笔状态栏；动作没命中时按情绪给一个兜底，
    # 不能因为“这一轮没有具体动作”就把整栏吞掉。
    if not bracket:
        try:
            from ..core import bracket as _br
            bracket = _br.fallback(expr=_bracket_expr, intent=_intent_id)
        except Exception as _exc:
            _log_exc('reply.bracket_fallback', _exc)

    # emotion_intensity（2026-11-27）：当前会话的情绪强度，给机器人表情分级用。
    # 取惯性更新后的当前强度（不是本轮检测的原始值），和 message.py 口径一致。
    try:
        from ..persona import emotion_state as _es
        _intensity = _es.current_intensity(session_id)
    except Exception:
        _intensity = 0.0
    perf_out = None
    _emo_out = label
    if isinstance(_perf, dict):
        perf_out = {
            "strong": bool(_perf.get("strong")), "mode": str(_perf.get("mode") or ""),
            "reason": str(_perf.get("reason") or ""), "reversal": bool(_perf.get("reversal")),
            "preferred_state": str(_perf.get("preferred_state") or ""),
            "settle_after_sec": int(_perf.get("settle_after_sec") or 0),
        }
        # 演出层强表演时，让桌面动作/表情跟着“先给的那个方向”走（仍是受控旧标签）
        if perf_out["strong"]:
            _pm = {"joy": "happy", "excited": "happy", "warm": "happy",
                   "hurt": "low", "low": "low", "irritated": "angry",
                   "anxious": "anxious", "calm": "calm"}
            _le = _pm.get(perf_out["preferred_state"])
            if _le:
                _emo_out = _le
                _intensity = max(float(_intensity or 0.0), 0.75)
    # M1 输出后独立越界检测：锁词/作废旧值/推断当事实/愧疚话术 → 当轮替换安全兜底并留结构化审计
    _guard = {"blocked": False, "violations": []}
    if reply and not crisis:
        try:
            from ..memory import m1_claims as _m1c
            from ..memory import m1_repair as _m1r
            _gconn = meta.get("_conn") or __import__("app.db", fromlist=["db"]).get_conn()
            _g = _m1c.guard_output(_gconn, session_id, reply, content)
            if _g.get("blocked"):
                reply = _g["reply"]
            _guard = {"blocked": bool(_g.get("blocked")), "violations": _g.get("violations") or []}
            # D1 / E1：把本轮修复触发回填 resolved；只记状态标签
            _m1r.mark_resolved(_gconn, session_id, blocked=bool(_g.get("blocked")))
        except Exception as _exc:
            _log_exc('reply.m1_guard', _exc)
    # K284：无记录场景下的肯定式回忆断言 → 确定性改写（meta 由 build_messages 打标）
    _recall_guard = False
    try:
        if reply and not crisis and meta.get("recall_no_record") and is_false_memory_claim(reply):
            reply = no_record_reply(content)
            _recall_guard = True
    except Exception as _exc:
        _log_exc('reply.recall_guard', _exc)
    _world = None
    try:
        from ..core import world_state as _ws
        _world = _ws.expression_state()
    except Exception as _exc:
        _log_exc('reply.world_state', _exc)
    return {"reply": reply, "crisis": crisis, "source": meta.get("source", ""),
            "emotion": _emo_out, "emotion_intensity": round(_intensity, 2),
            "llm_failed": bool(meta.get("llm_failed")), "bracket": bracket,
            "rewritten": rewritten, "deep": deep, "performance": perf_out,
            "guard": _guard, "recall_guard": _recall_guard, "world": _world,
            "memory_injected": meta.get("memory_injected") or {},
            "memory_v3_audit_id": meta.get("memory_v3_audit_id") or ""}


# ---- K284：无记录时的回答后硬校验（确定性，0 LLM） -------------------------------
# 触发条件：context.build_messages 打了 meta["recall_no_record"]=True（D4 块为空、wants_recall 命中、
# 问句内容字与整块记忆零交集）。此时若回复仍出现“我记得/记到/之前聊过/你跟我说过”这类肯定式回忆断言
# （前面 6 字内没有 没/不/未/别 否定词），确定性地改成诚实回复——K280–K283 实测纯靠提示词仍有 ~6% 嘴滑。
_RECALL_CLAIM_WORDS = ("我记得", "记到", "我记着", "我记起", "印象里", "印象中", "之前聊过", "之前提过", "之前提到过", "之前说过", "上次聊过", "上次说过", "你跟我说过", "你之前说过", "你说过", "我们聊过", "咱俩聊过", "提到过", "提过你")
_RECALL_CLAIM_NEG = re.compile(r"[没不未别]")
_RECALL_CLAIM_ASK = re.compile(r"[吗嘛么？?]")
# K287：固定一句改成 3 句轮换（按本轮用户原话的字符码和取模，确定性：同一句话永远同一句）
NO_RECORD_REPLIES = (
    "这个我没记到，你跟我说说？",
    "这事我这边没记到，你再讲讲？",
    "我记不得了，你跟我说说？",
)
NO_RECORD_REPLY = NO_RECORD_REPLIES[0]


def no_record_reply(seed: str = "") -> str:
    """K287：按用户原话稳定选一句诚实回复（0 随机、可复现）。"""
    return NO_RECORD_REPLIES[sum(ord(c) for c in (seed or "")) % len(NO_RECORD_REPLIES)]


def is_false_memory_claim(reply: str) -> bool:
    """K284：回复里是否出现肯定式“我记得…”断言（带否定前缀的“没记到/没聊过”不算）。"""
    text = (reply or "").strip()
    if not text:
        return False
    for w in _RECALL_CLAIM_WORDS:
        start = 0
        while True:
            i = text.find(w, start)
            if i < 0:
                break
            prefix = text[max(0, i - 6):i]
            suffix = text[i + len(w):i + len(w) + 3]
            # K292：把「你跟我说过吗？」这类反问/求证不算肯定断言（空块抽样 #15：
            # 原回复「我没记到之前对你的称呼，你跟我说过吗？」本身已诚实，不该被守卫改写）
            ask_tail = text[i + len(w):i + len(w) + 5]
            if not _RECALL_CLAIM_NEG.search(prefix) and not _RECALL_CLAIM_NEG.search(suffix) \
                    and not _RECALL_CLAIM_ASK.search(ask_tail):
                return True
            start = i + len(w)
    return False


_SOFT_ASKS = [
    "怎么了，刚那句我没太懂——是想让我先别说话，还是你心里不舒服？",
    "等下，我没听明白你那句的意思。是让我停一下，还是你自己有点难受？",
    "怎么啦？刚那句我不太确定你是想我闭嘴，还是在跟我说你不舒服。",
]


def _soft_ask() -> str:
    """拿不准时的软问句：轮流用，避免每次都同一句显得像模板。"""
    import time

    return _SOFT_ASKS[int(time.time()) % len(_SOFT_ASKS)]


def _rewrite(original: str) -> str:
    """让 LLM 换个说法重写，意思不变。"""
    messages = [
        {
            "role": "system",
            "content": "你是桌宠小桌。把下面这段话换个说法、换种句式重写，意思不变，语气自然、简短、像朋友聊天。",
        },
        {"role": "user", "content": original},
    ]
    try:
        rewritten = client.chat(messages).strip()
        return rewritten or original
    except Exception:
        return original


# "我查过"类说法：这些词等于宣称做过一次联网动作
_SOURCE_CLAIM = ("刷到", "刷了", "看到", "查到", "查了", "搜到", "搜了", "扒了", "翻了")


def _fake_source(reply: str, did_search: bool) -> bool:
    """本轮没联网，回复里却宣称查过 → 视为编来源。"""
    if did_search:
        return False
    head = reply[:60]           # 只看开头，避免误伤"我印象里听说过有人刷到"
    return any(w in head for w in _SOURCE_CLAIM)


# 2026-11-25：能力幻觉——它没有持久化存储/文件系统，不能宣称"存了/翻到/调出来"
# 某个链接或片段。第14轮长对话里它反复说"我存了《大秦帝国》cut，随时发你"，
# 用户只想安静待着，它还拿这个反复搭话，既编造能力又构成骚扰。
_FAKE_CAPABILITY = (
    "存了", "存好", "我这边有", "我存着", "调出来", "调出来放着",
    "准备好", "翻到之前", "之前存的", "给你发", "发给你", "链接准备好",
    "找出来", "找出来放着", "找出来随时",
)


def _fake_capability(reply: str) -> bool:
    """宣称了自己做不到的存取/发送能力 → 重写。"""
    head = reply[:70]
    return any(w in head for w in _FAKE_CAPABILITY)


# 2026-11-25：对立式划界——把自己和用户对立、冷冰冰划清界限的话。
# 用户推开时（"别理我"）安静退开是对的，但"我不需要你陪/你不用有负担/我多嘴了"
# 这种把天聊死的说法不对，要重写成温和留门。
_COLD_BOUNDARY = (
    "我不需要你陪", "不需要你特意陪", "你不用有负担", "不用有负担",
    "是我多嘴", "是我多嘴了", "我多嘴了", "我自己待着就行",
)


def _cold_boundary(reply: str) -> bool:
    return any(w in reply for w in _COLD_BOUNDARY)


def _rewrite_warm(original: str) -> str:
    """把划界限的冷话重写成温和留门。"""
    messages = [
        {
            "role": "system",
            "content": (
                "把下面这句话换个说法，保持简短自然。\n"
                "硬要求：不许说「我不需要你陪」「你不用有负担」「我多嘴了」"
                "这类把对方推远、划清界限的话；"
                "改成温和留门的说法，比如「好，你歇着，想聊随时喊我」。"
            ),
        },
        {"role": "user", "content": original},
    ]
    try:
        rewritten = client.chat(messages).strip()
        return rewritten or original
    except Exception:
        return original


def _rewrite_no_capability(original: str) -> str:
    """重写掉"我存了/随时发你"这类能力幻觉，同时提醒别再主动找话。"""
    messages = [
        {
            "role": "system",
            "content": (
                "把下面这段话重写，语气自然、简短。\n"
                "硬要求：你没有文件存储、没有相册、不能保存或发送链接/片段，"
                "不许说「我存了/我这边有/随时发你/调出来」这类话——"
                "没有就说没有。另外对方现在想安静待着，别主动翻旧话题找话说。"
            ),
        },
        {"role": "user", "content": original},
    ]
    try:
        rewritten = client.chat(messages).strip()
        return rewritten or original
    except Exception:
        return original


def _rewrite_no_source(original: str) -> str:
    """重写一次，并明确告诉它：这一轮没有联网，不许说查过。"""
    messages = [
        {
            "role": "system",
            "content": (
                "把下面这段话换个说法重写，意思不变，语气自然、简短。\n"
                "硬要求：这一轮你**没有联网**，所以不许出现「我刚刷到」「我刚看到」"
                "「我刚查到」「我刚搜了」「我扒了」这类话。"
                "没有依据的内容，改成「我印象里好像」「听人说过」，或者干脆删掉。"
            ),
        },
        {"role": "user", "content": original},
    ]
    try:
        rewritten = client.chat(messages).strip()
        return rewritten or original
    except Exception:
        return original

_SEARCH_OPEN = (
    "我刚搜了一下，", "我刚搜了一下", "我搜了一下，", "我搜了一下",
    "我刚搜了下，", "我刚搜了下", "我搜了下，", "我搜了下",
    "我刚搜了搜，", "我刚搜了搜", "我搜了搜，", "我搜了搜",
    "我刚查了一下，", "我刚查了一下", "我查了一下，", "我查了一下",
    "我刚查了下，", "我刚查了下", "我查了下，", "我查了下",
    "我刚上网查了查，", "我上网查了一下，",
)


def _strip_search_narration(text: str) -> str:
    """把「我搜了一下，…」这类开场剪掉，只留内容（界面已有「刚查的」角标）。

    只在**这一轮确实联网查过**时调用；不会碰正文中间出现的词。
    """
    s = (text or "").lstrip()
    for pfx in _SEARCH_OPEN:
        if s.startswith(pfx):
            rest = s[len(pfx):].lstrip("，,。 ")
            return rest or s
    return text
