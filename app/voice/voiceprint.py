"""轻量声纹（2026-12-01 主人要求）。

只回答一件事："这段声音像不像主人"。不做身份认证，也不拿它去拦消息——
像就标一句，不像就在气泡下面提醒一声，主人自己点一下就能纠正。

做法（不引入 numpy，控制包体）：
- 读 16k 单声道 wav（前端 blobToWav 已经是这个格式）
- 25ms 帧 / 10ms 步、汉明窗、512 点 FFT、26 个梅尔滤波器、13 维 MFCC
- 再叠上基频（自相关估）、谱重心、对数能量，凑成一个 31 维"音色指纹"
- 拿余弦相似度比：前几段自动登记，之后每段比一次
"""
from __future__ import annotations

import io
import json
import math
import os
import struct
import wave

from ..config import config

_MAX_SAMPLES = 8
_ENROLL_MIN = 3          # 前 3 段当"主人音色"，之后才开始比对
_MATCH_AT = 0.86         # 余弦相似度阈值（轻量模型，宁可宽松，别乱冤枉人）

_SR = 16000
_FRAME = 400
_HOP = 160
_NFFT = 512
_NMEL = 26
_NCEPS = 13


# ---------- 存哪 ----------

def _path() -> str:
    return os.path.join(os.path.dirname(config.db_path), "voiceprint.json")


def _load() -> dict:
    try:
        with open(_path(), "r", encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get("samples"), list):
            return d
    except Exception:  # noqa: BLE001
        pass
    return {"samples": [], "updated": 0}


def _save(d: dict) -> None:
    p = _path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False)
    os.replace(tmp, p)


def status() -> dict:
    d = _load()
    return {"samples": len(d.get("samples") or []), "updated": d.get("updated") or 0,
            "enrolled": len(d.get("samples") or []) >= _ENROLL_MIN}


def reset() -> None:
    _save({"samples": [], "updated": 0})


# ---------- 读 wav ----------

def _read_wav(data: bytes):
    try:
        w = wave.open(io.BytesIO(data), "rb")
        nch = w.getnchannels()
        width = w.getsampwidth()
        sr = w.getframerate()
        n = w.getnframes()
        raw = w.readframes(n)
        w.close()
    except Exception:  # noqa: BLE001
        return None
    if width != 2 or nch < 1 or n <= 0:
        return None
    vals = struct.unpack("<" + "h" * (len(raw) // 2), raw[:len(raw) // 2 * 2])
    if nch > 1:
        vals = [sum(vals[i:i + nch]) / nch for i in range(0, len(vals) - nch + 1, nch)]
    x = [v / 32768.0 for v in vals]
    if sr != _SR and sr > 0:
        # 线性插值到 16k（前端本来就是 16k，这里只是兜底）
        ratio = sr / float(_SR)
        new_n = int(len(x) / ratio)
        out = []
        for i in range(new_n):
            pos = i * ratio
            a = int(pos)
            b = min(a + 1, len(x) - 1)
            frac = pos - a
            out.append(x[a] * (1 - frac) + x[b] * frac)
        x = out
    return x


# ---------- 纯 python FFT ----------

def _fft(re, im):
    """原地复数 FFT（基 2，512 点），实部虚部分开传，省掉复数对象。"""
    n = len(re)
    j = 0
    for i in range(1, n):
        bit = n >> 1
        while j & bit:
            j ^= bit
            bit >>= 1
        j |= bit
        if i < j:
            re[i], re[j] = re[j], re[i]
            im[i], im[j] = im[j], im[i]
    ln = 2
    while ln <= n:
        ang = -2 * math.pi / ln
        wl_r = math.cos(ang)
        wl_i = math.sin(ang)
        half = ln // 2
        for i in range(0, n, ln):
            wr, wi = 1.0, 0.0
            for k in range(half):
                ur, ui = re[i + k], im[i + k]
                vr = re[i + k + half] * wr - im[i + k + half] * wi
                vi = re[i + k + half] * wi + im[i + k + half] * wr
                re[i + k] = ur + vr
                im[i + k] = ui + vi
                re[i + k + half] = ur - vr
                im[i + k + half] = ui - vi
                tr = wr * wl_r - wi * wl_i
                wi = wr * wl_i + wi * wl_r
                wr = tr
        ln <<= 1


def _mel(f):
    return 2595.0 * math.log10(1.0 + f / 700.0)


def _mel_inv(m):
    return 700.0 * (10 ** (m / 2595.0) - 1.0)


_FB = None


def _filterbank():
    """26 个三角滤波器的权重（只算一次，之后复用）。"""
    global _FB
    if _FB is not None:
        return _FB
    lo, hi = _mel(80), _mel(7600)
    pts = [_mel_inv(lo + (hi - lo) * i / (_NMEL + 1)) for i in range(_NMEL + 2)]
    bins = [int(math.floor((_NFFT + 1) * p / _SR)) for p in pts]
    fb = []
    for m in range(1, _NMEL + 1):
        left, center, right = bins[m - 1], bins[m], bins[m + 1]
        w = [0.0] * (_NFFT // 2 + 1)
        for k in range(left, center):
            if center > left:
                w[k] = (k - left) / float(center - left)
        for k in range(center, right):
            if right > center:
                w[k] = (right - k) / float(right - center)
        fb.append(w)
    _FB = fb
    return fb


_DCT = None


def _dct_matrix():
    global _DCT
    if _DCT is not None:
        return _DCT
    m = []
    for i in range(_NCEPS):
        row = [math.cos(math.pi * i * (j + 0.5) / _NMEL) for j in range(_NMEL)]
        m.append(row)
    _DCT = m
    return m


def _features(wav: bytes):
    x = _read_wav(wav)
    if not x or len(x) < _SR * 0.35:
        return None
    # 预加重
    x = [x[0]] + [x[i] - 0.97 * x[i - 1] for i in range(1, len(x))]
    nf = 1 + max(0, (len(x) - _FRAME) // _HOP)
    if nf < 12:
        return None
    win = [0.54 - 0.46 * math.cos(2 * math.pi * i / (_FRAME - 1)) for i in range(_FRAME)]
    fb = _filterbank()
    dct = _dct_matrix()
    feats, energies, f0s, cents = [], [], [], []
    for fi in range(nf):
        st = fi * _HOP
        fr = x[st:st + _FRAME]
        rms = math.sqrt(sum(v * v for v in fr) / _FRAME + 1e-12)
        energies.append(math.log(rms + 1e-6))
        a = [fr[i] * win[i] for i in range(_FRAME)] + [0.0] * (_NFFT - _FRAME)
        im = [0.0] * _NFFT
        _fft(a, im)
        power = [a[k] * a[k] + im[k] * im[k] for k in range(_NFFT // 2 + 1)]
        mel = []
        for w in fb:
            mel.append(math.log(sum(w[k] * power[k] for k in range(len(w)) if w[k]) + 1e-10))
        ceps = [sum(dct[i][j] * mel[j] for j in range(_NMEL)) for i in range(_NCEPS)]
        feats.append(ceps)
        # 谱重心
        tot = sum(power) + 1e-12
        cents.append(sum(k * power[k] for k in range(len(power))) / tot * _SR / _NFFT)
        # 基频：自相关找 50~400Hz
        if rms > 0.004 and len(fr) > 200:
            best, bestlag = -1, 0
            mean = sum(fr) / len(fr)
            z = [v - mean for v in fr]
            for lag in range(int(_SR / 400), int(_SR / 50)):
                s = sum(z[i] * z[i + lag] for i in range(len(z) - lag))
                if s > best:
                    best, bestlag = s, lag
            if bestlag:
                f0s.append(_SR / bestlag)

    # 只取有声音的帧（能量前 60%）
    order = sorted(range(nf), key=lambda i: energies[i], reverse=True)
    keep = set(order[:max(10, int(nf * 0.6))])
    voiced = [feats[i] for i in sorted(keep)]
    if len(voiced) < 8:
        return None
    dim = [sum(v[j] for v in voiced) / len(voiced) for j in range(_NCEPS)]
    std = []
    for j in range(_NCEPS):
        mu = dim[j]
        std.append(math.sqrt(sum((v[j] - mu) ** 2 for v in voiced) / len(voiced)))
    en = sum(energies[i] for i in sorted(keep)) / len(keep)
    f0 = sorted(f0s)[len(f0s) // 2] if f0s else 0.0
    f0s_std = 0.0
    if f0s:
        mu = sum(f0s) / len(f0s)
        f0s_std = math.sqrt(sum((v - mu) ** 2 for v in f0s) / len(f0s))
    cen = sum(cents[i] for i in sorted(keep)) / len(keep)
    vec = dim + std + [en, f0 / 200.0, f0s_std / 60.0, cen / 5000.0]
    norm = math.sqrt(sum(v * v for v in vec)) + 1e-9
    return [v / norm for v in vec]


def _cos(a, b) -> float:
    return sum(x * y for x, y in zip(a, b))


def enroll_feature(feat) -> int:
    d = _load()
    samples = d.get("samples") or []
    samples.append(feat)
    samples = samples[-_MAX_SAMPLES:]
    import time
    _save({"samples": samples, "updated": int(time.time() * 1000)})
    return len(samples)


def enroll(wav: bytes) -> int:
    feat = _features(wav)
    if not feat:
        return 0
    return enroll_feature(feat)


def match(wav: bytes) -> dict:
    """返回 {state: enroll|self|other|unknown, score, samples}。"""
    st = status()
    feat = _features(wav)
    if not feat:
        return {"state": "unknown", "score": None, "samples": st["samples"]}
    samples = (_load().get("samples") or [])
    if len(samples) < _ENROLL_MIN:
        n = enroll_feature(feat)
        return {"state": "enroll", "score": None, "samples": n}
    best = max(_cos(feat, s) for s in samples)
    return {"state": "self" if best >= _MATCH_AT else "other",
            "score": round(best, 3), "samples": len(samples)}
