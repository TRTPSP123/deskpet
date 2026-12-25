# -*- coding: utf-8 -*-
"""K674 角色声音指纹：让多角色听起来不是同一个人换头像。

只从角色已有的结构化字段推导（性格表达式、称呼、喜欢/不喜欢），不按性别/年龄写话术，
不新增必填字段；给 prompt 一段很短的语气底色（目标 ≤ 180 字），不报数值、不报规则。
"""
from __future__ import annotations

import math


def _clip(s, n: int) -> str:
    t = str(s or "").strip()
    return t[:n] if len(t) > n else t


def _default_profile() -> dict:
    return {
        "dims": {}, "expression": {"verbosity": 0.5, "directness": 0.5, "humor": 0.5},
        "social": {"slow_warm": 0.5}, "likes": [], "dislikes": [],
    }


def _taste_list(v) -> list[str]:
    if isinstance(v, str):
        v = [v] if v.strip() else []
    if not isinstance(v, (list, tuple)):
        return []
    return [str(x).strip() for x in v if str(x or "").strip()]


def _clean_profile_item(item: dict) -> dict:
    """K677：personality_profile 会把 bool 经 float(True) 当成 1.0；传参前把布尔维度剔回默认。"""
    try:
        out = dict(item)
        raw = out.get("personality")
        if not isinstance(raw, dict):
            return out
        p = dict(raw)
        for grp in ("expression", "social"):
            sub = p.get(grp)
            if isinstance(sub, dict):
                s2 = dict(sub)
                for k, v in list(s2.items()):
                    if isinstance(v, bool):
                        s2[k] = None
                p[grp] = s2
        for k, v in list(p.items()):
            if isinstance(v, bool):
                p[k] = None
        out["personality"] = p
        return out
    except Exception:
        return item


def fingerprint(item: dict | None = None) -> dict:
    """返回结构化指纹；取不到角色或入参非法时给中性默认值。"""
    bad_input = item is not None and not isinstance(item, dict)
    if bad_input:
        item = {}
        p = _default_profile()
    else:
        try:
            from ..core import characters as _chars
            if item is None:
                cid = _chars.context_id()
                item = _chars._raw_item(cid) or {}
            if not isinstance(item, dict):
                item = {}
                p = _default_profile()
            else:
                p = _chars.personality_profile(_clean_profile_item(item))
        except Exception:
            item = item if isinstance(item, dict) else {}
            p = _default_profile()
    if not isinstance(p, dict):
        p = _default_profile()
    e = p.get("expression")
    e = e if isinstance(e, dict) else {}
    s = p.get("social")
    s = s if isinstance(s, dict) else {}

    def _level(v, high: str, mid: str, low: str) -> str:
        # K677：布尔（True/False）与非有限数（nan/inf）不是有效维度分，回退中档
        if v is None or isinstance(v, bool):
            x = 0.5
        else:
            try:
                x = float(v)
            except (TypeError, ValueError, OverflowError):
                x = 0.5
            if not math.isfinite(x):
                x = 0.5
        if x >= 0.65:
            return high
        if x <= 0.35:
            return low
        return mid

    name = _clip(item.get("name") or "小桌", 24) or "小桌"
    return {
        "name": name,
        "self_call": _clip(item.get("self_call"), 12),
        "call_user": _clip(item.get("call_user"), 12),
        "length": _level(e.get("verbosity"), "话可以多一点，但别铺开", "话量适中", "话少，能一句别三句"),
        "directness": _level(e.get("directness"), "说话直", "说话不绕弯也不扎人", "说话留点面子，别太冲"),
        "humor": _level(e.get("humor"), "爱接梗、会损两句但不刻薄", "偶尔能开句玩笑", "不太开玩笑，认真听"),
        "pace": _level(s.get("slow_warm"), "慢热，别一上来就套近乎", "熟起来不算慢", "自来熟，但也别黏"),
        "likes": [_clip(x, 12) for x in _taste_list(p.get("likes"))[:2]],
        "dislikes": [_clip(x, 12) for x in _taste_list(p.get("dislikes"))[:2]],
    }


def block(cid: str | None = None) -> str:
    """给提示词的一句话；任何异常都回空串，不影响回复主链。"""
    try:
        item = None
        if cid:
            from ..core import characters as _chars
            item = _chars._raw_item(str(cid)) or None
            if not isinstance(item, dict) or not item:
                # 指定角色不存在时不要冒充默认角色“小桌”
                return ""
        f = fingerprint(item)
        bits = [f"你是「{f['name']}」"]
        if f["self_call"]:
            bits.append(f"自称「{f['self_call']}」")
        if f["call_user"]:
            bits.append(f"叫对方「{f['call_user']}」")
        bits.extend([f["length"], f["directness"], f["humor"], f["pace"]])
        if f["likes"]:
            bits.append("愿意聊：" + "、".join(f["likes"]))
        if f["dislikes"]:
            bits.append("不爱听：" + "、".join(f["dislikes"]))
        text = "；".join(bits) + "。别演客服，句尾别老带同一个语气词。"
        if len(text) > 180:
            text = text[:178].rstrip("；，、") + "…"
        return "【说话指纹·只作语气底色，别报出来】" + text
    except Exception:
        return ""