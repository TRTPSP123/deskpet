"""它自己发语音（2026-12-01 主人要求）。

规则：你发语音，它就回语音——跟微信一样，语音对语音；文字回复仍照常是文字。
不做"每条都语音"：日常聊天里读字比听快，它只在被语音招呼时才开口说话。

实现：把已经生成好的那条回复合成一段 mp3，落到 voices/，再把这条消息标成
content_type='voice'（内容还是那段文字，前端按语音气泡画，转文字后才露出来）。
"""
from __future__ import annotations

import os
import uuid

from ..config import config
from ..memory import store
from . import tts as tts_mod


def clip_dir() -> str:
    d = os.path.join(os.path.dirname(config.db_path), "voices")
    os.makedirs(d, exist_ok=True)
    return d


# MPEG Layer III 码率表（kbps）：用来从 mp3 长度估时长，语音气泡上的秒数才不是空的
_BR_MPEG1 = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)
_BR_MPEG2 = (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)


def _mp3_ms(data: bytes) -> int:
    try:
        n = len(data)
        i = 0
        if data[:3] == b"ID3":
            i = 10 + ((data[6] & 0x7F) << 21 | (data[7] & 0x7F) << 14 |
                     (data[8] & 0x7F) << 7 | (data[9] & 0x7F))
        while i < n - 4:
            if data[i] == 0xFF and (data[i + 1] & 0xE0) == 0xE0:
                ver = (data[i + 1] >> 3) & 0x3
                layer = (data[i + 1] >> 1) & 0x3
                idx = (data[i + 2] >> 4) & 0xF
                if layer == 0x1 and 0 < idx < 15:      # layer III
                    br = (_BR_MPEG1 if ver == 3 else _BR_MPEG2)[idx]
                    if br:
                        return int((n - i) * 8 / (br * 1000) * 1000)
                    break
            i += 1
    except Exception:  # noqa: BLE001
        pass
    return 0


def make(session_id: str, seq: int, text: str, emotion: str = "calm") -> tuple[str, int]:
    """合成并挂到这条消息上；成功返回 (文件名, 毫秒)，失败返回 ("", 0)（退回文字气泡）。"""
    text = (text or "").strip()
    if not text or int(seq or 0) <= 0:
        return "", 0
    path = ""
    try:
        audio = tts_mod.synthesize(text, emotion or "calm")
        if not audio:
            return "", 0
        name = uuid.uuid4().hex[:16] + ".mp3"
        path = os.path.join(clip_dir(), name)
        with open(path, "wb") as f:
            f.write(audio)
        ms = _mp3_ms(audio)
        if not store.mark_voice(session_id, int(seq), name, ms):
            raise RuntimeError("mark_voice no matching message")
        return name, ms
    except Exception:  # noqa: BLE001 - 合成/挂载失败不能影响这条回复本身
        # K635：写盘后挂载失败（抛错或 0 行命中）必须清掉刚写的 mp3，否则成为孤儿文件。
        if path:
            try:
                os.remove(path)
            except OSError:
                pass
        return "", 0
