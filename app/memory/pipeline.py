"""记忆异步抽取流水线入口。

消息落库后异步调用（不阻塞 ack/回复）：
salience → 门槛 → episode → 情绪记忆 → 画像 → 外部提及 → 摘要。
"""
from __future__ import annotations

import re
from ..core.safe import log_exc as _log_exc  # 静默异常留痕

from ..persona import emotion as emotion_mod
from . import entity, episode, privacy, profile, summarize
from .anchor import has_anchor, has_strong_anchor, is_daily_event, is_life_event

# 2026-11-26 第18轮审计：个人词典/意图纠错写了函数却从没人调用——
# 检索侧 retrieve.recall_lexicon 一直在读 user_lexicon/intent_corrections，
# 但这两张表永远是空的（读空表）。这里补上唯一的写入触发：用户解释一个词。
# 只认明确的释义句式，宁可漏记也不要把正常聊天写成词条。
_LEXICON_DEFINE = re.compile(
    r"(?:把|管)\s*[『“\"]?([\u4e00-\u9fa5A-Za-z]{1,8})[』”\"]?\s*叫(?:做)?\s*[『“\"]?([\u4e00-\u9fa5A-Za-z]{1,8})[』”\"]?"
    r"|[『“\"]?([\u4e00-\u9fa5A-Za-z]{1,8})[』”\"]?\s*(?:就是|意思是|说的就是)\s*[『“\"]?([\u4e00-\u9fa5A-Za-z]{1,10})"
)


def _maybe_lexicon(content: str) -> None:
    """用户解释了一个词的含义 → 写进个人词典（读侧一直在等这条数据）。"""
    if not content or len(content) > 120:
        return
    for m in _LEXICON_DEFINE.finditer(content):
        term, meaning = (m.group(1) or m.group(3) or "").strip(), (m.group(2) or m.group(4) or "").strip()
        term = term.strip("『』“”\"' ")
        meaning = meaning.strip("『』“”\"' ")
        if not term or not meaning or term == meaning:
            continue
        if term in ("那个", "这个", "那个东西", "这个东西", "它", "这", "那"):
            continue
        if re.search(r"(什么|啥|谁|吗|呢|吧|的|了)$", term):
            continue
        try:
            from . import lexicon
            lexicon.add_lexicon_term(term, meaning)
        except Exception as _exc:  # noqa: BLE001 - 词典写失败不影响主流程
            _log_exc('pipeline.lexicon', _exc)
        return  # 一句话顶多记一个词，避免刷屏


# 意图纠错：用户明确纠正"你理解错了，我说的是X"。只认带纠正标记的句式，
# 避免把正常否定（"我不渴"）误当成纠错。
_INTENT_FIX = re.compile(
    r"(?:你(?:理解|搞|会|听)?错(?:了)?|我不是这个意思|我说的是|我的意思是|不是我说)"
    r"[,，。\s]*(?:我是说|其实是|我说的是|应该是)?\s*[『“\"]?([\u4e00-\u9fa5A-Za-z]{2,20})[』”\"]?"
)


def _maybe_intent_correction(content: str) -> None:
    """用户纠正了一次理解偏差 → 记下来，下次注入提示（检索侧在等这条）。"""
    if not content or len(content) > 120:
        return
    m = _INTENT_FIX.search(content)
    if not m:
        return
    corrected = m.group(1).strip("『』“”\"' ，。")
    if not corrected or re.search(r"(什么|啥|吗|呢|吧)$", corrected):
        return
    try:
        from . import lexicon
        lexicon.add_intent_correction(content[:40], "", corrected)
    except Exception as _exc:  # noqa: BLE001 - 纠错写失败不影响主流程
        _log_exc('pipeline.intent_fix', _exc)


# 2026-11-25 第六轮：用户「问自己过去」的句子不是事件，别落库
_MEM_QUESTION = re.compile(
    r"(你还?记得|我说过|我跟你说过|我跟你讲过|上次(说|聊|讲)|之前(说|聊|讲))"
)
_QUESTION_TAIL = re.compile(r"(吗|呢|\?|？)\s*$")

PINNED_WORDS = ["记住", "别忘了", "记下", "记牢", "一定记得", "别忘", "牢记", "记得", "帮我记"]


def is_pinned(content: str) -> bool:
    return any(w in content for w in PINNED_WORDS)


def process_user_message(session_id: str, message_id: str, content: str) -> None:
    """异步处理一条用户消息的记忆抽取（失败不影响主对话）。"""
    try:
        # 被要求"别记"的消息不进任何一张记忆表
        from .. import db
        row = db.get_conn().execute(
            "SELECT status FROM messages WHERE id=?", (message_id,)
        ).fetchone()
        if row and (row["status"] or "") == "muted":
            return
        # 长期记忆只看脱敏后的文本；聊天原文仍保留在 messages.content
        content = privacy.redact(content or "")
        pinned = is_pinned(content)
        sal = 1.0 if pinned else emotion_mod.salience(content)

        # 记忆 3.0 标注器（K228）：异步合并标注；与规则抽取并行，失败不影响规则路径。
        try:
            from . import annotator_runner
            annotator_runner.schedule(session_id, message_id, content)
        except Exception as _exc:  # noqa: BLE001
            _log_exc('pipeline.annotator_schedule', _exc)

        # source_seq 留痕用，取不到就 0（画像/调教共用一次查询）
        seq_row = db.get_conn().execute(
            "SELECT seq FROM messages WHERE id=?", (message_id,)
        ).fetchone()
        src_seq = seq_row["seq"] if seq_row else 0

        # 调教指令自动归档（2026-11-19）：一句话定下的说话规矩，自动写进
        # persona.speaking_rules，不用手动去设置里填。放在 pipeline 里，
        # HTTP 和 WebSocket 两条消息路径都会经过这里，只接一处。
        try:
            from . import teaching
            teaching.ingest(content, seq=src_seq)
        except Exception as _exc:  # 留痕，不再静默
            _log_exc('pipeline.L43', _exc)

        # 画像抽取（2026-11-19 V1）：必须在 has_anchor 之前、独立调用。
        # 「我比较闷」「我不喝咖啡」这种没锚的自我描述，正是画像金矿，
        # 不能被下面的 has_anchor 判据提前 return 掉。失败不影响主对话。
        try:
            from . import user_profile
            user_profile.extract(session_id, content, source_seq=src_seq, pinned=pinned)
        except Exception as _exc:  # 留痕，不再静默
            _log_exc('pipeline.L52', _exc)

        # 个人词典 / 意图纠错：必须放在下面 has_anchor 的 early return 之前。
        # 释义句「我们那边把洋芋叫土豆」没有具体人时地锚点，会在下面被 return 掉，
        # 放后面就永远写不进（2026-11-26 第18轮审计踩到：加了代码却一直读空表）。
        _maybe_lexicon(content)
        _maybe_intent_correction(content)
        # 慢变量变化留痕同样不能等 early return（"口味变了"没有锚会被 return 掉）
        try:
            from .profile_diff import record as _record_change_early
            _record_change_early(content)
        except Exception as _exc:  # noqa: BLE001
            _log_exc('pipeline.diff_early', _exc)

        # 「随口」不算事件（2026-11-19）：判据是**有没有锚**，不是字数、也不是情绪强度。
        # 一开始我用 salience<0.35 判，结果「我结婚了」只有 0.20 会被漏掉、
        # 而「今天好累」反而 0.40 会被立成事件——正好反了。
        # 现在：没有具体人事时地的纯情绪，只留情绪波动，不立事件。
        # 偏好陈述（"我最近喜欢看伟大的长征"）没有生活锚点，但它恰恰最常被问起，
        # 所以放它过闸；salience 的下限在 episode.extract_episode() 里兜（2026-11-22）
        try:
            from .episode import _is_preference as _is_pref
            _pref = _is_pref(content)
        except Exception:  # noqa: BLE001
            _pref = False
        try:
            _daily = is_daily_event(content)
        except Exception:  # noqa: BLE001
            _daily = False
        if not pinned and not has_anchor(content) and not _pref and not _daily:
            episode.record_emotion_memory(message_id, content)
            summarize.maybe_summarize(session_id)
            return
        # 人生节点强制留、给满权重
        if is_life_event(content):
            sal = 1.0
        elif _daily or has_strong_anchor(content):
            # 日常动作 / 强锚（具体的人、地点）给保底权重：陌生期门槛 0.60，正好够进来
            sal = max(sal, 0.60)
        else:
            # 2026-11-25：具体健康事（摔跤膝盖疼、体检指标异常）有长期价值，
            # 但既不是人生节点也没有强锚，原来 salience 不够落不进 episode。
            try:
                from .anchor import is_health_event
                if is_health_event(content):
                    sal = max(sal, 0.60)
            except Exception:  # noqa: BLE001
                pass
        # 有锚 ≠ 一定记（2026-11-21 作者拍板）：门槛按关系阶段走——陌生期 0.70 只收
        # 人生节点与情绪够重的事，熟了（0.45/0.20）自然放宽。别再给"有锚就兜底到门槛"，
        # 那会让事件树被"今天买了奶茶"填满。

        # 记忆问句（"我说过我妈身体怎么样吗"）不落事件
        if _MEM_QUESTION.search(content or "") and _QUESTION_TAIL.search((content or "").strip()):
            summarize.maybe_summarize(session_id)
            return

        episode.extract_episode(session_id, message_id, content, sal, pinned=pinned)
        episode.record_emotion_memory(message_id, content)
        profile.update_profile(session_id, content)
        # 慢变量变化留痕已移到 early return 前（口味/作息这类没锚的句子原在这里到不了）
        entity.record_mentions(session_id, message_id, content)
        summarize.maybe_summarize(session_id)
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('pipeline.L79', _exc)
