"""豆包 ASR 语音识别（一句话识别 bigmodel_nostream）。对应文档 12。

火山引擎 openspeech 私有二进制帧协议（WebSocket）：
帧 = 4 字节 header + 4 字节 payload size(大端) + payload。
header: Byte0=ver(4)|hdrSize(4)=0x11; Byte1=msgType(4)|flags(4); Byte2=ser(4)|comp(4)=0x10(JSON); Byte3=0x00。
msgType: 0x01=full client request, 0x02=audio only, 0x09=full server response, 0x0F=error。
flags: 0x00 普通, 0x02 最后一包。
流程：握手 → full client request(JSON参数) → audio only(最后一包) → 收 full server response。
"""
from __future__ import annotations

import asyncio
import json
import uuid

import websockets

from ..config import config

# 单次识别总收包超时（秒）：服务端连上后不回包时不能无限挂住请求线程。
RECV_TIMEOUT_S = 15.0


def _build_frame(msg_type: int, flags: int, payload: bytes) -> bytes:
    header = bytes([0x11, (msg_type << 4) | flags, 0x10, 0x00])
    size = len(payload).to_bytes(4, "big")
    return header + size + payload


def _parse_response(frame: bytes) -> str | None:
    """解析 full server response，提取识别文本。

    服务端帧 = header(4) + [sequence number(4, flags含序号时)] + payload size(4) + payload(JSON)。
    结果结构：{"audio_info":..., "result": {"text": "..."}}。
    """
    if len(frame) < 12:
        return None
    msg_type = (frame[1] >> 4) & 0x0F
    if msg_type != 0x09:  # 非 full server response
        return None
    flags = frame[1] & 0x0F
    offset = 4  # header
    if flags in (0x01, 0x03):  # 有 sequence number
        offset += 4
    offset += 4  # payload size
    if len(frame) < offset:
        return None
    try:
        obj = json.loads(frame[offset:].decode("utf-8"))
    except Exception:
        return None
    result = obj.get("result") or {}
    return result.get("text")


def _wav16k_passthrough(audio_bytes: bytes) -> bytes | None:
    """已经是 16k/单声道/16bit 的 WAV 就直接原样交给火山。

    2026-12-12 空壳验收发现：打包环境里没有 soundfile（安装包 _internal 下
    也没有），于是 to_wav16k() 对任何音频都返回 None，语音输入永远“识别失败”。
    但浏览器录音在 blobToWav() 里已经转成 16k 单声道 WAV，后端根本不需要
    再解码；先做这层直通，缺 soundfile 也能正常识别。
    """
    import io
    import wave

    if len(audio_bytes) < 44 or audio_bytes[:4] != b"RIFF" or audio_bytes[8:12] != b"WAVE":
        return None
    try:
        with wave.open(io.BytesIO(audio_bytes), "rb") as w:
            if (w.getnchannels() == 1 and w.getsampwidth() == 2
                    and w.getframerate() == 16000):
                return audio_bytes
    except Exception:
        return None
    return None


def _wav_resample16k(audio_bytes: bytes) -> bytes | None:
    """纯标准库/numpy 的 WAV 降采样兜底（不依赖 soundfile）。

    只处理 PCM WAV；24/32bit 先降到 16bit，立体声混单声道。
    """
    import io
    import wave

    try:
        import numpy as np
    except Exception:
        return None
    if len(audio_bytes) < 44 or audio_bytes[:4] != b"RIFF" or audio_bytes[8:12] != b"WAVE":
        return None
    try:
        with wave.open(io.BytesIO(audio_bytes), "rb") as w:
            ch, width, sr, n = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
            raw = w.readframes(n)
        if width == 2:
            arr = np.frombuffer(raw, dtype="<i2").astype(np.float32)
        elif width == 1:
            arr = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) * 256.0
        elif width == 3:
            b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3).astype(np.int32)
            v = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
            v = np.where(v & 0x800000, v | ~0xFFFFFF, v)
            arr = (v >> 8).astype(np.float32)
        elif width == 4:
            arr = (np.frombuffer(raw, dtype="<i4").astype(np.float32) / 65536.0)
        else:
            return None
        if ch > 1:
            arr = arr.reshape(-1, ch).mean(axis=1)
        if int(sr) != 16000 and len(arr):
            n2 = max(1, int(round(len(arr) * 16000.0 / float(sr))))
            idx = np.linspace(0.0, float(len(arr) - 1), n2)
            arr = np.interp(idx, np.arange(len(arr), dtype=np.float32), arr)
        pcm = np.clip(arr, -32768, 32767).astype("<i2").tobytes()
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(pcm)
        return buf.getvalue()
    except Exception:
        return None


def to_wav16k(audio_bytes: bytes) -> bytes | None:
    """任意常见音频 → 16kHz 单声道 16bit WAV。

    火山一句话识别 rate 只认 16000，而飞书语音、百炼 TTS 出的都是 24k~48k，
    所以走火山这条路必须先自己降采样。解码用 soundfile（libsndfile 自带 opus
    解码器，装包约 +18MB 含 numpy），重采样用标准库 audioop
    （Python 3.10 还在；3.13 起被移除，那时走下面的抽取兜底）。

    失败返回 None，调用方自己决定要不要兜底提示。
    """
    passthrough = _wav16k_passthrough(audio_bytes)
    if passthrough is not None:
        return passthrough
    resampled = _wav_resample16k(audio_bytes)
    if resampled is not None:
        return resampled

    import io
    import wave

    try:
        import numpy as np
        import soundfile as sf
    except Exception:
        return None
    try:
        data, sr = sf.read(io.BytesIO(audio_bytes), dtype="float32", always_2d=True)
        if data.size == 0 or not sr:
            return None
        mono = data.mean(axis=1) if data.shape[1] > 1 else data[:, 0]
        pcm = (np.clip(mono, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
        if int(sr) != 16000:
            try:
                import audioop
                pcm, _ = audioop.ratecv(pcm, 2, 1, int(sr), 16000, None)
            except Exception:
                # 没有 audioop 就整数抽取。语音识别够用，只是高频会有轻微混叠
                step = max(1, round(int(sr) / 16000))
                arr = np.frombuffer(pcm, dtype="<i2")
                pcm = arr[::step].tobytes()
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(pcm)
        return buf.getvalue()
    except Exception:
        return None


async def transcribe(audio_bytes: bytes, fmt: str = "wav", api_key: str = "") -> str | None:
    """识别音频，返回文本；未配置或失败返回 None。

    火山只认 16000Hz，所以进来先统一转成 16k 单声道 WAV，不指望它自己适配。
    api_key 留空就用 config 里的；设置页填的那把由调用方传进来，优先。
    """
    key = (api_key or config.voice_api_key or "").strip()
    if not key or not audio_bytes:
        return None
    wav = to_wav16k(audio_bytes)
    if not wav:
        return None
    ws = None
    try:
        headers = {
            "X-Api-Key": key,
            "X-Api-Resource-Id": config.voice_asr_resource_id,
            "X-Api-Request-Id": uuid.uuid4().hex,
        }
        # websockets 11.x 认 extra_headers，12+ 才叫 additional_headers。
        # 打包环境是 11.0.3，写死 additional_headers 会直接 TypeError，
        # 再被下面的 except 吞成"识别失败"，表现就是"语音没听清"。
        # 2026-12-06 实测踩过，这里两种都试。
        for _kw in ({"additional_headers": headers, "proxy": None},
                    {"additional_headers": headers},
                    {"extra_headers": headers}):
            try:
                ws = await websockets.connect(config.voice_asr_url, **_kw)
                break
            except TypeError:
                continue
        if ws is None:
            return None
        reqid = uuid.uuid4().hex
        params = {
            "user": {"uid": "deskpet-user"},
            "audio": {"format": "wav", "rate": 16000, "bits": 16, "channel": 1, "language": "zh-CN"},
            "request": {"reqid": reqid, "sequence": 1, "nbest": 1},
        }
        # 1. full client request（JSON 参数）
        await ws.send(_build_frame(0x01, 0x00, json.dumps(params).encode("utf-8")))
        # 2. audio only（最后一包标记）
        await ws.send(_build_frame(0x02, 0x02, wav))
        # 3. 收 full server response（带总超时，服务端不回包就按识别失败返回）
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.001, float(RECV_TIMEOUT_S))
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                return None
            try:
                data = await asyncio.wait_for(ws.recv(), timeout=remaining)
            except asyncio.TimeoutError:
                return None
            if isinstance(data, bytes):
                text = _parse_response(data)
                if text:
                    return text
    except Exception:
        return None
    finally:
        if ws is not None:
            try:
                await ws.close()
            except Exception:
                pass
    return None


def transcribe_bailian(audio_bytes: bytes, fmt: str = "ogg", rate: int = 48000,
                       api_key: str = "", model: str = "qwen-audio-3.0-asr-flash",
                       timeout: int = 60) -> str | None:
    """百炼 Qwen-Audio-ASR 转写（同步）。

    为什么用这条而不是上面那条火山：火山一句话识别 rate 只支持 16000，
    而飞书语音、百炼 TTS 出的 Ogg Opus 都是 48000。硬走火山就得先解码再重采样，
    而 Python 3.13 已经删了 audioop，等于要往安装包里塞 ffmpeg（+100MB）。
    百炼这条采样率不限、ogg/opus/mp3/wav/amr 都直接吃。2026-12-06 实测：
    48kHz 单声道 Ogg Opus 原样丢进去，识别一字不差。所以飞书语音不用转码。

    成功返回文本，失败返回 None（调用方自己决定要不要兜底提示）。
    """
    if not audio_bytes or not api_key:
        return None
    import base64
    import urllib.request

    mime = {"ogg": "audio/ogg", "opus": "audio/opus", "mp3": "audio/mpeg",
            "wav": "audio/wav", "amr": "audio/amr", "m4a": "audio/mp4",
            "aac": "audio/aac", "silk": "audio/silk", "webm": "audio/webm"}.get(fmt, "audio/ogg")
    params: dict = {"format": fmt or "ogg", "language_hints": ["zh"]}
    if rate:
        params["sample_rate"] = str(rate)
    payload = {
        "model": model,
        "input": {"messages": [{"role": "user", "content": [{
            "type": "input_audio",
            "input_audio": {
                "data": f"data:{mime};base64," + base64.b64encode(audio_bytes).decode("ascii"),
            },
        }]}]},
        "parameters": params,
    }
    req = urllib.request.Request(
        "https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": "Bearer " + api_key, "Content-Type": "application/json"},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            obj = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None
    # 返回结构是双层：{"output": {"output": {"text": ...}, "text": ...}}，两处都取一次
    out = obj.get("output") or {}
    text = out.get("text") or (out.get("output") or {}).get("text") or ""
    return str(text).strip() or None
