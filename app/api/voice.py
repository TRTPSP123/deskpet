"""语音接口：ASR / TTS / 语音消息（2026-12-01）。"""
from __future__ import annotations

import asyncio

import base64
import os
import uuid

from fastapi import APIRouter, File, Form, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from ..config import config
from ..core.http_limits import read_upload_limited
from ..core.safe import log_exc as _log_exc
from ..voice import asr as asr_mod
from ..voice import tts as tts_mod

router = APIRouter()

# K631：上传音频分块限流，防止长录音一次读进内存
MAX_VOICE_UPLOAD_BYTES = 50 * 1024 * 1024
MAX_CALL_UPLOAD_BYTES = 100 * 1024 * 1024


def _clip_dir() -> str:
    """语音文件落在和数据一起的 voices/ 里，翻历史时还能放。"""
    d = os.path.join(os.path.dirname(config.db_path), "voices")
    os.makedirs(d, exist_ok=True)
    return d


def _wav_ms(data: bytes) -> int:
    """wav 按字节数估时长：16k/16bit/单声道 每秒 32000 字节。"""
    try:
        if data[:4] == b"RIFF":
            return max(0, int((len(data) - 44) / 32.0))
    except Exception:  # noqa: BLE001
        pass
    return 0


def _suffix(name: str, mime: str = "") -> str:
    n = (name or "").lower()
    if n.endswith(".mp3"):
        return ".mp3"
    if n.endswith(".ogg") or n.endswith(".opus"):
        return ".ogg"
    if n.endswith(".webm"):
        return ".webm"
    if n.endswith(".m4a"):
        return ".m4a"
    if n.endswith(".wav"):
        return ".wav"
    ct = (mime or "").lower()
    if "webm" in ct:
        return ".webm"
    if "mpeg" in ct or "mp3" in ct:
        return ".mp3"
    if "ogg" in ct or "opus" in ct:
        return ".ogg"
    if "mp4" in ct or "m4a" in ct or "aac" in ct:
        return ".m4a"
    return ".wav"


class TTSIn(BaseModel):
    text: str
    emotion: str = "calm"
    session_id: str = ""   # 给了就把这段合成存下来、挂到这条消息上（历史能回放）
    seq: int = 0


def _asr_fmt(name: str, mime: str = "") -> str:
    """按文件名/Content-Type 判 ASR 格式；K631 补齐 m4a/mp4 与 MIME 兜底。"""
    n = (name or "").lower()
    ct = (mime or "").lower()
    if n.endswith(".mp3"):
        return "mp3"
    if n.endswith(".ogg") or n.endswith(".opus"):
        return "ogg"
    if n.endswith(".webm"):
        return "webm"
    if n.endswith(".m4a") or n.endswith(".mp4") or n.endswith(".aac"):
        return "m4a"
    if n.endswith(".wav"):
        return "wav"
    if "webm" in ct:
        return "webm"
    if "mpeg" in ct or "mp3" in ct:
        return "mp3"
    if "ogg" in ct or "opus" in ct:
        return "ogg"
    if "mp4" in ct or "m4a" in ct or "aac" in ct:
        return "m4a"
    if "wav" in ct or "wave" in ct:
        return "wav"
    return "wav"


def _asr_provider_key() -> tuple[str, str]:
    """当前语音厂家 + 它在设置里存的那把 Key。

    2026-12-12 空壳验收发现：ASR 原来只读 config.voice_api_key，而首启/设置页
    填的 Key 存在 settings 的 voice.api_key.<provider> 里。空壳用户填完 Key、
    TTS 能出声，语音输入却永远“识别失败”，就是这里读错了地方。
    """
    from .. import settings_store as _st
    prov = str(_st.get("voice.provider", config.voice_provider or "doubao") or "doubao").strip()
    return prov, tts_mod.key_for(prov)


async def _transcribe_audio(data: bytes, fmt: str) -> str | None:
    prov, key = _asr_provider_key()
    if not key:
        return None
    if prov == "bailian":
        rate = 16000 if fmt == "wav" else 48000
        return await asyncio.to_thread(
            asr_mod.transcribe_bailian, data, fmt, rate, key)
    return await asr_mod.transcribe(data, fmt, api_key=key)


@router.post("/api/voice/tts")
def tts(req: TTSIn) -> dict:
    # tts 开关检查（20.9 闸门：关闭后不播报）
    from .. import db

    row = db.get_conn().execute("SELECT enabled FROM feature_toggles WHERE key='tts'").fetchone()
    if row and not row["enabled"]:
        return {"ok": False, "error": "语音播报已关闭"}
    audio = tts_mod.synthesize(req.text, req.emotion)
    if audio is None:
        from .. import settings_store as _st
        prov = str(_st.get("voice.provider", "doubao") or "doubao")
        # 没填 Key 不等于“坏掉了”：空壳用户第一次打开时还没语音 Key，
        # 此时退回浏览器自带语音，别在聊天里喷一条红色“合成失败”。
        # 填了 Key 但合成失败仍然照实报错，不能把配置错误藏起来。
        if prov != "system" and not tts_mod.key_for(prov):
            return {"ok": False, "system": True,
                    "error": "还没填语音 Key，先用系统语音"}
        if prov == "bailian":
            hint = "百炼语音合成失败：确认已开通语音合成服务、音色和模型版本匹配（v3.1 音色配 3.1 模型）；详情看 logs 里的错误"
        elif prov == "system":
            return {"ok": False, "system": True,
                    "error": "系统语音由浏览器直接朗读，不用这个接口"}
        else:
            hint = "豆包语音合成失败：确认音色 ID 对、语音服务已开通；详情看 logs 里的错误"
        return {"ok": False, "error": hint}
    # 顺手把这段合成留在 voices/ 并挂到消息上：一次合成就够，播放和历史回放共用
    if req.session_id and int(req.seq or 0) > 0:
        clip = uuid.uuid4().hex[:16] + ".mp3"
        path = os.path.join(_clip_dir(), clip)
        try:
            with open(path, "wb") as f:
                f.write(audio)
            from ..memory import store as store_mod
            attached = store_mod.attach_audio(req.session_id, int(req.seq), clip, 0)
            if not attached:
                try:
                    os.remove(path)
                except OSError:
                    pass
        except Exception as exc:  # noqa: BLE001
            # 挂接失败不能把刚写的音频留在 voices/ 里成孤儿；base64 音频仍会正常返回。
            try:
                os.remove(path)
            except OSError:
                pass
            _log_exc("voice.tts.attach", exc)
    return {"ok": True, "audio": base64.b64encode(audio).decode(), "format": "mp3"}


@router.get("/api/voice/status")
def voice_status() -> dict:
    """语音厂家状态：system 常亮；豆包/百炼有 key 且上次验证通了才亮。

    2026-12-01：key / speaker 按家分开取（之前共用一个全局 key，百炼的 sk- Key
    被豆包通道拿去用，火山一律 401 —— 用户看到的就是「切到豆包，两个音色都跑不通」）。
    """
    from .. import settings_store as _st
    out = []
    for pid, label, hint in [
        ("system", "系统语音", "不用填 Key，换机器音色会变"),
        ("doubao", "豆包语音", "火山引擎控制台 → 语音合成大模型复制 Key，音色从音色库复制 ID"),
        ("bailian", "阿里百炼", "和文字用同一个百炼 Key；音色从下拉选或填 voice 参数，如 longanhuan_v3.1"),
    ]:
        if pid == "system":
            out.append({"id": pid, "label": label, "hint": hint, "has_key": True, "ok": True,
                        "speaker": "", "voices": []})
            continue
        key = tts_mod.key_for(pid)
        speaker = tts_mod.speaker_for(pid)
        verified = str(_st.get("voice.verified." + pid, "") or "") == "1"
        probe = None
        if pid == "doubao":
            try:
                from ..voice import probe as _probe
                probe = _probe.status("doubao")
            except Exception as exc:  # noqa: BLE001
                _log_exc("voice.probe.status", exc)
        voices = []
        for v, n in tts_mod.voices_for(pid).items():
            # 豆包音色分 1.0 / 2.0 两代，串版本会合成失败；标出来免得挑错
            if pid == "doubao":
                ver = "2.0" if tts_mod.resource_for(v) == "seed-tts-2.0" else "1.0"
                if ver not in str(n):
                    n = f"{n} · {ver}"
            item = {"id": v, "label": n}
            if probe and isinstance(probe.get("results"), dict):
                st = probe["results"].get(v)
                if isinstance(st, dict):
                    item["state"] = st.get("state")
                    item["resource"] = st.get("resource")
            voices.append(item)
        out.append({"id": pid, "label": label, "hint": hint,
                    "has_key": bool(key),
                    "ok": bool(key and verified), "speaker": speaker,
                    "need_speaker": bool(key and verified and not speaker),
                    "probe": probe,
                    "voices": voices})
    return {"providers": out,
            "active": str(_st.get("voice.provider", "system") or "system")}


class VoiceCheckIn(BaseModel):
    provider: str = "doubao"
    api_key: str = ""
    speaker_id: str = ""


@router.post("/api/voice/check")
def voice_check(req: VoiceCheckIn) -> dict:
    """验证语音 key 真能合成，通了才存起来点亮圆点。

    传空 api_key 表示「用这家已经存好的 Key」——换音色时只传 speaker_id 就行，
    不用每次都重贴 Key（以前换音色走的是直接写库，压根没验证，挑到不能用的音色
    也显示「换好了」，播的时候才炸）。
    """
    from ..voice import tts as tts_mod
    from .. import settings_store as _st
    pid = (req.provider or "doubao").strip()
    speaker = (req.speaker_id or "").strip()
    if speaker and not tts_mod.speaker_matches_provider(pid, speaker):
        # 老库的跨厂家音色：不要拿它去这家试，也不要再写回这家
        speaker = tts_mod.speaker_for(pid)
    result = tts_mod.check_voice(pid, req.api_key, speaker)
    if result.get("ok") and pid != "system":
        if req.api_key.strip():
            _st.set("voice.api_key." + pid, req.api_key.strip())
        if speaker:
            _st.set("voice.speaker_id." + pid, speaker)
        _st.set("voice.provider", pid)
        _st.set("voice.verified." + pid, "1")
        # 每次填了 Key 就顺手把整个音色表探一遍：哪些能用、哪些没开通，
        # 界面直接标出来；同一个 Key 有 7 天缓存，不会反复烧字符。换音色
        # 时没填 Key 就不重探，面板上的「重新检测」按钮可手动重测。
        if pid == "doubao" and req.api_key.strip():
            try:
                from ..voice import probe as _probe
                _probe.start(pid, _st.get("voice.api_key." + pid, ""), force=False)
                result["probe"] = _probe.status(pid)
            except Exception as exc:  # noqa: BLE001
                _log_exc("voice.probe.autostart", exc)
    elif not result.get("ok"):
        # 只有"确定错了"（Key 形状不对 / 4xx / 没声）才把圆点打灰；
        # 网络超时、5xx 这类抖动不改状态，免得圆点自己乱闪（2026-12-01 用户报过一阵"跑不通"）
        if result.get("hard", False):
            _st.set("voice.verified." + pid, "0")
    return result


class VoiceProbeIn(BaseModel):
    provider: str = "doubao"
    api_key: str = ""
    force: bool = False


@router.post("/api/voice/probe")
def voice_probe(req: VoiceProbeIn) -> dict:
    """逐音色探测：哪些能合成、哪些没开通。结果进缓存，不删音色。"""
    from ..voice import probe as probe_mod
    pid = (req.provider or "doubao").strip()
    key = (req.api_key or "").strip() or tts_mod.key_for(pid)
    result = probe_mod.start(pid, key, force=bool(req.force))
    if result.get("ok"):
        result["status"] = probe_mod.status(pid)
    return result


@router.get("/api/voice/probe/status")
def voice_probe_status(provider: str = "doubao") -> dict:
    from ..voice import probe as probe_mod
    return probe_mod.status((provider or "doubao").strip())


@router.post("/api/voice/clip")
async def voice_clip(file: UploadFile = File(...), duration_ms: int = Form(0)) -> dict:
    """收一段人说出来的语音：先落盘（历史要能翻到），再转文字。"""
    try:
        data = await read_upload_limited(file, MAX_VOICE_UPLOAD_BYTES, "音频")
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    if not data:
        return {"ok": False, "error": "空音频"}
    suf = _suffix(file.filename or "", file.content_type or "")
    clip = uuid.uuid4().hex[:16] + suf
    path = os.path.join(_clip_dir(), clip)
    try:
        with open(path, "wb") as f:
            f.write(data)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": "音频保存失败：" + str(exc)[:80]}
    ms = max(0, int(duration_ms or 0)) or _wav_ms(data)
    # K630：手机浏览器录音常见 webm/m4a；原来除 wav/mp3/ogg 外一律按 wav 送 ASR，
    # 百炼还会按 16k 采样率发，导致识别失败/错字。
    fmt = {".wav": "wav", ".mp3": "mp3", ".ogg": "ogg",
           ".webm": "webm", ".m4a": "m4a"}.get(suf, "wav")
    text = await _transcribe_audio(data, fmt)
    # 顺带认一下这是不是主人的音色（2026-12-01 主人要求）：
    # 前 3 句当登记样本，之后才开始比对；只提示，不拦消息。
    vp = {"state": "unknown", "score": None, "samples": 0}
    try:
        from ..voice import voiceprint as _vp
        vp = await asyncio.to_thread(_vp.match, data)
    except Exception as _exc:  # noqa: BLE001
        _log_exc("voice.voiceprint", _exc)
    if not text:
        return {"ok": False, "clip": clip, "ms": ms,
                "error": "转文字失败——语音留着了，检查语音识别服务是否开通",
                "speaker": vp.get("state"), "speaker_score": vp.get("score"),
                "voiceprint_samples": vp.get("samples", 0)}
    return {"ok": True, "text": text.strip(), "clip": clip, "ms": ms,
            "speaker": vp.get("state"), "speaker_score": vp.get("score"),
            "voiceprint_samples": vp.get("samples", 0)}


@router.get("/api/voice/voiceprint")
def voiceprint_status() -> dict:
    from ..voice import voiceprint as _vp
    return _vp.status()


@router.post("/api/voice/voiceprint/reset")
def voiceprint_reset() -> dict:
    from ..voice import voiceprint as _vp
    _vp.reset()
    return {"ok": True}


@router.get("/api/voice/clip/{name}")
def get_clip(name: str):
    safe = os.path.basename(name or "")
    path = os.path.join(_clip_dir(), safe)
    if not safe or not os.path.exists(path):
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="clip not found")
    mime = {"mp3": "audio/mpeg", "wav": "audio/wav", "ogg": "audio/ogg",
            "webm": "audio/webm", "m4a": "audio/mp4"}.get(safe.rsplit(".", 1)[-1], "audio/mpeg")
    return FileResponse(path, media_type=mime)


class SaveIn(BaseModel):
    session_id: str = ""
    seq: int = 0
    text: str = ""
    emotion: str = "calm"


@router.post("/api/voice/save")
def voice_save(req: SaveIn) -> dict:
    """它说的一段话 → 合成语音、落盘、挂到那条消息上（历史里就能点开听）。"""
    text = (req.text or "").strip()
    if not text:
        return {"ok": False, "error": "没有可读的文字"}
    audio = tts_mod.synthesize(text, req.emotion or "calm")
    if audio is None:
        return {"ok": False, "error": "语音合成失败"}
    clip = uuid.uuid4().hex[:16] + ".mp3"
    path = os.path.join(_clip_dir(), clip)
    try:
        with open(path, "wb") as f:
            f.write(audio)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": "音频保存失败：" + str(exc)[:80]}
    if req.session_id and int(req.seq or 0) > 0:
        from ..memory import store as store_mod
        try:
            attached = store_mod.attach_audio(req.session_id, int(req.seq), clip, 0)
        except Exception as exc:  # noqa: BLE001
            _log_exc("voice.save.attach", exc)
            attached = False
        if not attached:
            # 这条消息不存在/挂不上：删掉刚落的音频，别报「成功」还留一个没人引用的孤儿文件。
            try:
                os.remove(path)
            except OSError:
                pass
            return {"ok": False, "error": "没找到要挂接的消息，语音没有保存"}
    return {"ok": True, "clip": clip}


@router.post("/api/voice/asr")
async def asr(file: UploadFile = File(...)) -> dict:
    """只转文字、不留音频（按住说话的老路径仍然走这里）。"""
    try:
        data = await read_upload_limited(file, MAX_VOICE_UPLOAD_BYTES, "音频")
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    if not data:
        return {"ok": False, "error": "空音频"}
    # K631：补齐 m4a 与 Content-Type 兜底，和 /api/voice/clip 口径一致。
    fmt = _asr_fmt(file.filename or "", file.content_type or "")
    text = await _transcribe_audio(data, fmt)
    if text is None:
        prov, key = _asr_provider_key()
        if not key:
            return {"ok": False, "error": "还没填语音 Key，去设置 → 语音里填"}
        return {"ok": False, "error": "识别失败"}
    return {"ok": True, "text": text}


@router.post("/api/call/save")
async def call_save(
    file: UploadFile = File(...),
    session_id: str = Form(""),
    duration_ms: int = Form(0),
) -> dict:
    """一通电话的录音：落盘，并作为一条语音消息放进聊天记录。

    2026-12-05 主人要求：通话录音不要单独下载到桌面，就当成聊天里的一条长语音。
    所以这里只写消息，不触发模型回复（电话里已经聊完了，不用它再补一句）。
    """
    try:
        data = await read_upload_limited(file, MAX_CALL_UPLOAD_BYTES, "录音")
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    if not data:
        return {"ok": False, "error": "空录音"}
    sid = (session_id or "").strip()
    if not sid:
        return {"ok": False, "error": "缺少会话"}
    from ..memory import store as store_mod

    try:
        if not store_mod.session_exists(sid):
            return {"ok": False, "error": "会话不存在"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": "会话检查失败：" + str(exc)[:80]}

    suf = _suffix(file.filename or "", file.content_type or "")
    if (file.content_type or "").find("webm") >= 0:
        suf = ".webm"
    clip = uuid.uuid4().hex[:16] + suf
    path = os.path.join(_clip_dir(), clip)
    try:
        with open(path, "wb") as f:
            f.write(data)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": "录音保存失败：" + str(exc)[:80]}

    ms = max(0, int(duration_ms or 0))
    # 2026-12-12：电话录音原来只落一条空 content 的语音消息，记忆管线拿不到字，
    # 等于“电话聊过但没记住”。这里先尽量转写，再带着文字一起落库；没有语音 Key
    # 时仍保留录音，只是这一通不进记忆。
    text = ""
    try:
        text = await _transcribe_audio(data, suf.lstrip(".")) or ""
    except Exception as exc:  # noqa: BLE001
        _log_exc("call.transcribe", exc)
    try:
        msg = store_mod.save_message(
            sid, "user", text,
            input_mode="call", content_type="voice",
            audio=clip, audio_ms=ms, origin="self",
        )
    except Exception as exc:  # noqa: BLE001
        try:
            os.remove(path)
        except OSError:
            pass
        return {"ok": False, "error": "写入聊天记录失败：" + str(exc)[:80]}
    if text:
        try:
            from ..memory import pipeline as _memory_pipeline
            from ..tasks import queue as _task_queue

            _task_queue.enqueue(
                _memory_pipeline.process_user_message,
                sid, msg.get("message_id", ""), text,
            )
        except Exception as exc:  # noqa: BLE001
            _log_exc("call.memory", exc)
    return {"ok": True, "clip": clip, "ms": ms, "text": text,
            "seq": msg.get("seq"), "message_id": msg.get("message_id"),
            "time": msg.get("time")}


# ===== 2026-12-25 通话专线：全程语音来回，不把每轮写成聊天记录 =====
class CallTurnIn(BaseModel):
    session_id: str
    text: str


@router.post("/api/call/session")
def call_session_create() -> dict:
    """给一通电话开一个临时会话：电话里的轮次只存在这里，挂断后整段清掉。"""
    from ..memory import store as store_mod

    sid = "call_" + uuid.uuid4().hex[:20]
    store_mod.create_session(sid, "default")
    return {"ok": True, "session_id": sid}


@router.post("/api/call/turn")
def call_turn(req: CallTurnIn) -> dict:
    """电话里的一句：语音进、语音出；只在临时会话里留上下文，不进主聊天记录。"""
    from fastapi import HTTPException

    sid = (req.session_id or "").strip()
    text = (req.text or "").strip()
    if not sid.startswith("call_"):
        raise HTTPException(status_code=400, detail="不是通话会话")
    from ..memory import store as store_mod

    if not store_mod.session_exists(sid):
        raise HTTPException(status_code=404, detail="通话会话不存在")
    if not text:
        return {"ok": False, "error": "空内容"}
    from ..llm import reply as reply_mod

    store_mod.save_message(sid, "user", text, input_mode="voice", content_type="voice")
    result = reply_mod.generate_reply(sid, text, origin="self") or {}
    reply = str(result.get("reply") or "").strip()
    if not reply:
        return {"ok": True, "reply": {
            "content": "", "audio": "", "audio_ms": 0, "content_type": "text",
            "emotion": str(result.get("emotion") or "calm"),
            "emotion_intensity": float(result.get("emotion_intensity") or 0),
            "bracket": str(result.get("bracket") or ""), "source": str(result.get("source") or ""),
        }}
    # 思考期间可能已经挂断并清理了临时会话：那就别再把回复写回去
    if not store_mod.session_exists(sid):
        return {"ok": True, "reply": {"content": "", "audio": "", "audio_ms": 0,
                                      "content_type": "text", "emotion": "calm",
                                      "emotion_intensity": 0.0, "bracket": "", "source": ""}}
    asst = store_mod.save_message(
        sid, "assistant", reply, source=str(result.get("source") or ""),
        bracket=str(result.get("bracket") or ""),
    )
    clip, ms = "", 0
    try:
        from ..voice import bubble as _vbubble

        clip, ms = _vbubble.make(sid, asst.get("seq") or 0, reply,
                                 str(result.get("emotion") or "calm"))
    except Exception as exc:  # noqa: BLE001
        _log_exc("call.turn.tts", exc)
    return {"ok": True, "reply": {
        "content": reply,
        "content_type": "voice" if clip else "text",
        "audio": clip, "audio_ms": ms,
        "emotion": str(result.get("emotion") or "calm"),
        "emotion_intensity": float(result.get("emotion_intensity") or 0),
        "bracket": str(result.get("bracket") or ""),
        "source": str(result.get("source") or ""),
    }}


@router.delete("/api/call/session/{session_id}")
def call_session_delete(session_id: str) -> dict:
    """挂断后清理临时通话轮次：聊天记录里只留 /api/call/save 的一条电话录音。"""
    from fastapi import HTTPException

    sid = (session_id or "").strip()
    if not sid.startswith("call_"):
        raise HTTPException(status_code=400, detail="不是通话会话")
    from .. import db

    conn = db.get_conn()
    clips: list[str] = []
    try:
        rows = conn.execute(
            "SELECT audio FROM messages WHERE session_id=? AND audio IS NOT NULL AND audio<>''",
            (sid,),
        ).fetchall()
        clips = [str(r["audio"]) for r in rows if r["audio"]]
        conn.execute("DELETE FROM messages WHERE session_id=?", (sid,))
        conn.execute("DELETE FROM sessions WHERE id=?", (sid,))
        conn.commit()
    except Exception as exc:  # noqa: BLE001
        _log_exc("call.session.delete", exc)
        return {"ok": False, "error": str(exc)[:80]}
    for c in clips:
        try:
            os.remove(os.path.join(_clip_dir(), c))
        except OSError:
            pass
    return {"ok": True}

