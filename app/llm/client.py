"""LLM 客户端：OpenAI 兼容协议 + 本地 mock 兜底。

对应文档 15「成本控制」：先查缓存再调用；用户消息先落库，调用失败不丢。
第 1 周最小闭环：无 key 时走 mock，保证链路可验证。
"""
from __future__ import annotations
from ..core.safe import log_exc as _log_exc, log_info as _log_info  # 静默异常留痕

# 进程内计数：偶发空回复/失败没法复现时，至少能看出"发生过几次、最后一次是什么"
_COUNTERS = {"chat": 0, "empty": 0, "error": 0,
             "last_empty": "", "last_error": "", "last_error_at": 0}


def counters() -> dict:
    """给 /api/health 用：只读快照，不含任何请求内容。"""
    return dict(_COUNTERS)


import threading
import json
import time

import httpx

from ..config import config
from . import model_status

# 模型可用状态：给「断线挂起 / 恢复即补」和主动消息用。
# 不能靠 chat() 的异常——chat() 把异常吞成兜底文本了。
_probe_lock = threading.Lock()
_probe_state: dict = {"ok": None, "checked_at": 0.0, "reason": ""}
PROBE_TTL = 20.0          # 20 秒内的探测结果复用，别把额度烧在探活上
PROBE_TIMEOUT = 8.0


def mark_down(reason: str = "") -> None:
    """调用失败时立即标记不可用，不等下次探测。

    同时标到「服务商」粒度：设置面板的模型圆点靠它变灰
    （欠费 / key 失效 / 网络不通，用户看到灰的就知道该去填新 key）。
    """
    with _probe_lock:
        _probe_state.update({"ok": False, "checked_at": time.time(), "reason": str(reason)[:120]})
    try:
        prov = str(current_model().get("key") or "").split(":", 1)[0]
        if prov:
            model_status.mark_down(prov, reason)
    except Exception as _exc:
        _log_exc('client.py.mark_down', _exc)


def llm_status() -> dict:
    with _probe_lock:
        return dict(_probe_state)


def _kimi_fixed(model: str) -> bool:
    """Kimi K 系列把 temperature / top_p / n / 两个 penalty 锁死成固定值，
    传了就 400。官方文档：temperature 固定 1.0，建议不要显式传。"""
    m = str(model or "").lower()
    return m.startswith("kimi-k") or m.startswith("moonshot-v1")


def chat_payload(cur: dict, messages: list, max_tokens: int | None = None,
                 temperature: float | None = None, thinking: bool = False,
                 budget: int = 0) -> dict:
    """各家参数不一样，统一在这拼请求体——别在调用点各写一套。"""
    payload = {"model": cur["model"], "messages": messages}
    if not _kimi_fixed(cur.get("model")):
        if temperature is not None:
            payload["temperature"] = temperature
    # Kimi K 系列思考默认开、不收 thinking 字段；也别硬塞 max_tokens=1（思考会吃光）
    if max_tokens is not None:
        payload["max_tokens"] = 128 if _kimi_fixed(cur.get("model")) else max(1, int(max_tokens))
    if thinking and budget and budget > 0 and cur.get("thinking"):
        payload["thinking"] = {"type": "enabled", "budget_tokens": int(budget)}
    return payload


def probe(force: bool = False) -> bool:
    """真探活：发一个 1-token 的最小请求，不走 mock、不写库。

    返回 True/False。欠费、超时、key 失效都会返回 False。
    """
    now = time.time()
    with _probe_lock:
        cached = _probe_state["ok"]
        if not force and cached is not None and now - _probe_state["checked_at"] < PROBE_TTL:
            return bool(cached)

    cur = current_model()
    base = str(cur.get("base_url") or "").rstrip("/")
    key = str(cur.get("api_key") or "")
    if not base or not key:
        ok, reason = False, "没配 base_url 或 api_key"
    else:
        try:
            resp = httpx.post(
                base + "/chat/completions",
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json=chat_payload(cur, [{"role": "user", "content": "ping"}],
                                  max_tokens=1, temperature=0),
                timeout=min(float(config.llm_timeout or PROBE_TIMEOUT), PROBE_TIMEOUT),
            )
            if resp.status_code < 400:
                ok, reason = True, ""
            else:
                ok, reason = False, f"HTTP {resp.status_code}: {resp.text[:80]}"
        except Exception as e:
            ok, reason = False, f"{type(e).__name__}: {str(e)[:100]}"

    with _probe_lock:
        _probe_state.update({"ok": ok, "checked_at": time.time(), "reason": reason})
    return ok


def chat(messages: list[dict], max_tokens: int = 512) -> str:
    """根据 messages 生成回复文本。max_tokens 由调用方决定（深度模式要更长的额度）。"""
    if config.llm_provider == "mock" or not has_llm():
        return _mock_reply(messages)
    try:
        out = _openai_chat(messages, max_tokens=max_tokens)
        with _probe_lock:
            _probe_state.update({"ok": True, "checked_at": time.time(), "reason": ""})
        # 真聊通了，说明这家 key/额度都没问题，把圆点点亮回去
        try:
            prov = str(current_model().get("key") or "").split(":", 1)[0]
            if prov:
                model_status.mark_up(prov)
        except Exception as _exc:
            _log_exc('client.py.chat.mark_up', _exc)
        return out
    except Exception as e:  # 调用失败不丢消息，降级 mock 并注明
        mark_down(f"{type(e).__name__}: {str(e)[:100]}")
        try:
            from ..core.m1 import BudgetExceeded as _BE
            if isinstance(e, _BE):
                return _mock_reply(messages, note="（今天模型调用预算到上限了，先用本地兜底）")
        except Exception:
            pass
        return _mock_reply(messages, note=f"（大模型调用失败：{type(e).__name__}）")


def audit_chat(messages: list[dict], max_tokens: int = 64) -> str:
    """安全审核专用：低温、极短输出、不带思考预算。

    不能复用 chat()：chat() 是给角色对话用的（温度 0.8、max_tokens 512、可带思考），
    拿它做审核时角色模型会"出戏"——实测它直接回了一句"不用管我，我不吃饭"，
    审核解析不到 安全/危机/违法，状态灯还误报降级。审核要的是稳定、只吐一个词。
    """
    cur = current_model()
    base = str(cur.get("base_url") or "").rstrip("/")
    key = str(cur.get("api_key") or "")
    if not base or not key:
        raise RuntimeError("没配 base_url 或 api_key")
    # M1 每日预算硬上限：审核/抽取调用也计数，超限抛 BudgetExceeded 由上层降级
    from ..core.m1 import consume_llm_call as _budget_call
    _budget_call(1, 0)
    # 豆包思考模型的 reasoning 也算 completion token，max_tokens 太小时
    # 会被思考占满、正文为空——所以给足 64，支持关闭思考的就直接关。
    payload = chat_payload(cur, messages, max_tokens=max(int(max_tokens or 64), 16), temperature=0)
    if cur.get("thinking") and not _kimi_fixed(cur.get("model")):
        payload["thinking"] = {"type": "disabled"}
    resp = httpx.post(
        base + "/chat/completions",
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        json=payload,
        timeout=min(float(config.llm_timeout or 20), 20),
    )
    resp.raise_for_status()
    data = resp.json()
    try:
        from ..core import billing

        usage = data.get("usage") or {}
        billing.record(cur["model"], usage)
        _tok = int(usage.get("total_tokens") or
                   (int(usage.get("prompt_tokens") or 0) + int(usage.get("completion_tokens") or 0)))
        if _tok:
            _budget_call(0, _tok)
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('client.py.L124', _exc)
    return (data["choices"][0]["message"]["content"] or "").strip()


# 关键词抽取等"听话照做"的小任务也走低温通道（同 audit_chat 的实现），
# 别用 chat()：角色模型温度 0.8 会把抽取任务当聊天接话。
extract_chat = audit_chat


# 旧模型名 → 新模型名。用户原来选的停用名还能跑，不留死链。
RETIRED_MODELS = {
    "deepseek-chat": "deepseek-flash", "deepseek-reasoner": "deepseek-flash",
    "kimi-latest": "kimi-k3.1-pro", "moonshot-v1-8k": "kimi-k3.1-pro", "moonshot-v1-32k": "kimi-k3.1-pro",
    "glm-4-flash": "glm-4.7", "glm-4-flash-250414": "glm-4.7",
    "qwen-turbo": "qwen-flash", "qwen-plus-latest": "qwen-flash", "qwen-max-latest": "qwen-max",
    "siliconflow:deepseek-ai/DeepSeek-V3": "deepseek:deepseek-flash",
    "siliconflow:Qwen/Qwen2.5-72B-Instruct": "deepseek:deepseek-flash",
}

# 内置文字模型清单：按 2026-11-30 各家官方文档核对，只列能聊天的文字模型。
# 语音 / 图像 / 视频 / 向量模型一律不进来。加新模型同时改 onboarding.PROVIDERS。
MODELS = [
    {"key": "ark:doubao-seed-evolving", "label": "豆包（基础·快速迭代）", "thinking": True},
    {"key": "ark:doubao-seed-2-1-pro-260915", "label": "豆包（旗舰·强）", "thinking": True},
    {"key": "ark:doubao-seed-2-1-lite-260915", "label": "豆包（基础·便宜）", "thinking": True},
    {"key": "ark:doubao-seed-2-1-turbo-260628", "label": "豆包（基础·快）", "thinking": True},
    {"key": "ark:doubao-seed-2-1-pro-260628", "label": "豆包（旗舰·稳）", "thinking": True},
    {"key": "ark:doubao-seed-character-260628", "label": "豆包（基础·角色型）", "thinking": True},
    {"key": "deepseek:deepseek-flash", "label": "DeepSeek（基础·便宜 · 思考型·贵·慢·慎用）", "thinking": True},
    {"key": "deepseek:deepseek-v4-pro", "label": "DeepSeek（旗舰·强 · 思考型·贵·慢·慎用）", "thinking": True},
    {"key": "glm:glm-5.3", "label": "智谱 GLM（旗舰·强 · 思考型·贵·慢·慎用）", "thinking": False},
    {"key": "glm:glm-5.2", "label": "智谱 GLM（旗舰·强 · 思考型·贵·慢·慎用）", "thinking": False},
    {"key": "glm:glm-5.1", "label": "智谱 GLM（旗舰·强 · 思考型·贵·慢·慎用）", "thinking": False},
    {"key": "glm:glm-5-turbo", "label": "智谱 GLM（基础·快）", "thinking": False},
    {"key": "glm:glm-5", "label": "智谱 GLM（旗舰·强 · 思考型·贵·慢·慎用）", "thinking": False},
    {"key": "glm:glm-4.7", "label": "智谱 GLM（旗舰·稳）", "thinking": False},
    {"key": "glm:glm-4.6", "label": "智谱 GLM（旗舰·稳）", "thinking": False},
    {"key": "glm:glm-4.5-air", "label": "智谱 GLM（基础·便宜）", "thinking": False},
    {"key": "glm:glm-4.5", "label": "智谱 GLM（旗舰·稳）", "thinking": False},
    {"key": "kimi:kimi-k3.1-pro", "label": "Kimi（旗舰·强 · 思考型·贵·慢·慎用）", "thinking": False},
    {"key": "kimi:kimi-k3", "label": "Kimi（旗舰·强 · 思考型·贵·慢·慎用）", "thinking": False},
    {"key": "qwen:qwen4-max", "label": "通义千问（旗舰·强）", "thinking": False},
    {"key": "qwen:qwen3.8-max", "label": "通义千问（旗舰·强）", "thinking": False},
    {"key": "qwen:qwen3.8-flash", "label": "通义千问（基础·便宜）", "thinking": False},
    {"key": "qwen:qwen3.7-max", "label": "通义千问（旗舰·强）", "thinking": False},
    {"key": "qwen:qwen3.7-plus", "label": "通义千问（基础·均衡）", "thinking": False},
    {"key": "qwen:qwen3.7-flash", "label": "通义千问（基础·便宜）", "thinking": False},
    {"key": "qwen:qwen3.6-plus", "label": "通义千问（基础·便宜）", "thinking": False},
    {"key": "qwen:qwen3.6-flash", "label": "通义千问（基础·便宜）", "thinking": False},
    {"key": "qwen:qwen3.5-plus", "label": "通义千问（基础·便宜）", "thinking": False},
    {"key": "qwen:qwen-plus", "label": "通义千问（基础·稳）", "thinking": False},
    {"key": "qwen:qwen-max", "label": "通义千问（旗舰·稳）", "thinking": False},
    {"key": "qwen:qwen-flash", "label": "通义千问（基础·便宜）", "thinking": False},
    {"key": "qwen:qwen-long", "label": "通义千问（基础·超长文）", "thinking": False},
    {"key": "qwen:qwen-plus-character", "label": "通义千问（基础·角色）", "thinking": False},
]

def current_model(cid: str | None = None, override: str | None = None) -> dict:
    """当前生效的模型：{key, label, thinking, base_url, api_key, model, ready, key_source}。

    多角色（K517）：
    - 模型连接默认全软件共用一套（各提供商 Key/base_url 存根库）；
    - 每个角色可单独指定 `llm_active` 覆盖默认模型，留空跟随「主设置」；
    - K537：还支持角色级独立连接（`llm.char_api_key.<cid>` / `llm.char_base_url.<cid>`），
      优先级：角色独立 Key/base > 全局该提供商 Key/base > 旧 ark 单模型兼容字段。
    共用同一个模型不会串记忆/人格——隔离靠的是每个角色独立的数据目录与上下文。
    cid/override 显式传入时用它们解析（角色列表展示用）；否则读当前线程上下文角色。
    """
    role_cid = str(cid or "").strip()
    ctx_cid = role_cid
    try:
        from ..core import characters as _characters
        if not role_cid:
            ctx_cid = _characters.context_id()
    except Exception:
        pass
    ov_model = override
    if ov_model is None:
        try:
            if role_cid:
                raw = _characters._raw_item(role_cid) or {}
                ov_model = str(raw.get("llm_active") or "").strip()
            else:
                ov_model = str(_characters.current_llm_override() or "").strip()
        except Exception:
            ov_model = ""
    ov_model = str(ov_model or "").strip()
    act = None
    try:
        from .. import settings_store
        act = settings_store.get("llm.active", None)
    except Exception:
        act = None
    act = (ov_model or act or config.llm_active or "").strip()
    # 设置面板优先；没设或格式不对，用配置文件里的
    if ":" not in act:
        act = f"ark:{config.llm_model}" if config.llm_model else ""
    prov, _, mid = act.partition(":")
    # 用户还在用停用名（deepseek-chat / kimi-latest / glm-4-flash…）：自动换成现在能跑的
    full = act
    for old_name, new_name in RETIRED_MODELS.items():
        if full == old_name or mid == old_name:
            if ":" in new_name:
                prov, _, mid = new_name.partition(":")
            else:
                mid = new_name
            # 旧名换新名后 key 也必须同步，否则返回/显示仍是停用名；跨 provider 的旧名也已切到新家
            act = f"{prov}:{mid}" if prov and mid else act
            break
    p = (config.llm_providers or {}).get(prov) or {}
    # 首启引导填的 key 存 settings（`llm.api_key.<provider>`），不写回 config.yaml：
    # config.yaml 是模板，用户手写的注释不该被程序覆盖。优先级 settings > config。
    ov_key = ov_base = None
    role_key = role_base = ""
    try:
        from .. import settings_store as _ss

        ov_key = _ss.get(f"llm.api_key.{prov}", None)
        ov_base = _ss.get(f"llm.base_url.{prov}", None)
        if ctx_cid:
            role_key = str(_ss.get(f"llm.char_api_key.{ctx_cid}", "") or "").strip()
            role_base = str(_ss.get(f"llm.char_base_url.{ctx_cid}", "") or "").strip()
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('client.py.L176', _exc)
    known_base = ""
    try:
        from ..api.onboarding import PROVIDERS as _PROVIDERS
        known_base = next((str(x.get("base_url") or "") for x in _PROVIDERS
                           if x.get("id") == prov), "")
    except Exception:
        known_base = ""
    # 顶层 config.llm_base_url / api_key 是旧的「单模型」兼容字段，只对 ark 成立；
    # 切到别家（角色专属模型）时不能把方舟地址/Key 错配给别家模型。
    legacy_prov = prov in ("", "ark")
    base = str(role_base or ov_base or p.get("base_url") or known_base
               or (config.llm_base_url if legacy_prov else "") or "")
    # 全局 Key 最后才兜底：角色填了自己的 Key 时，不能悄悄拿全局 Key 去请求。
    key = str(role_key or ov_key or p.get("api_key")
              or (config.llm_api_key if legacy_prov else "") or "")
    meta = next((m for m in MODELS if m["key"] == act), None)
    # 只有火山方舟认 `thinking` 这个字段；其它家（DeepSeek / GLM / Kimi / 通义 / 硅基流动）
    # 收到不认识的字段会直接 400。所以这里不按模型名猜，按 provider 判。
    want_thinking = bool((meta or {}).get("thinking", "character" not in mid.lower()))
    key_source = "role" if role_key else ("global" if key else "none")
    ready = bool(base and key and str(mid or config.llm_model or "").strip())
    return {
        "key": act,
        "label": (meta or {}).get("label", mid),
        "thinking": want_thinking and prov == "ark",
        "base_url": base,
        "api_key": key,
        "model": mid or config.llm_model,
        "ready": ready,
        "key_source": key_source,
        "provider": prov,
    }


def has_llm() -> bool:
    """有没有能真跑的模型：base_url / api_key / model 三样都得有。

    config.yaml 里的兼容旧字段和首启引导存的 key 都算——统一走 current_model()，
    别在这里另写一套判断（两套判断迟早对不上）。
    """
    cur = current_model()
    return bool(cur.get("base_url")) and bool(cur.get("api_key")) and bool(str(cur.get("model") or "").strip())


def reset_probe() -> None:
    """换了 key / 换了模型：把旧的探活结论作废，下一次调用重新探。"""
    with _probe_lock:
        _probe_state.update({"ok": None, "checked_at": 0.0, "reason": ""})
    model_status.reset()


def _thinking_budget() -> int:
    """思考预算：设置面板优先（改完立刻生效），没设就用配置文件。"""
    val = None
    try:
        from .. import settings_store
        val = settings_store.get("llm.thinking_budget", None)
    except Exception:
        val = None
    if val is None:
        return int(getattr(config, "llm_thinking_budget", 0) or 0)
    try:
        return int(float(val))
    except Exception:
        return 0


def _openai_chat(messages: list[dict], max_tokens: int = 512) -> str:
    cur = current_model()
    base_url = cur["base_url"].rstrip("/")
    url = base_url + "/chat/completions"
    headers = {
        "Authorization": f"Bearer {cur['api_key']}",
        "Content-Type": "application/json",
    }

    def _send(payload: dict, timeout: float | None = None):
        """发一次请求、记一次账。失败抛异常，由调用方决定要不要兜底。"""
        _t0 = time.monotonic()
        try:
            # M1 预算预检：调用前先占 1 次额度，超限直接阻断，不发请求
            from ..core.m1 import consume_llm_call as _budget_call
            _budget_call(1, 0)
            resp = httpx.post(url, json=payload, headers=headers,
                              timeout=timeout or config.llm_timeout)
            resp.raise_for_status()
            data = resp.json()
        except Exception as _exc:
            _COUNTERS["error"] += 1
            _COUNTERS["last_error"] = f"{type(_exc).__name__}: {_exc}"[:160]
            _COUNTERS["last_error_at"] = int(__import__("time").time() * 1000)
            _log_info("llm.error", model=cur["model"],
                      ms=int((time.monotonic() - _t0) * 1000),
                      err=type(_exc).__name__, detail=str(_exc)[:160])
            raise
        # 按真实 token 计费（2026-11-19）：每一次调用都记，包括安全检测和重写
        try:
            from ..core import billing

            usage = data.get("usage") or {}
            billing.record(cur["model"], usage)
            _tok = int(usage.get("total_tokens") or
                       (int(usage.get("prompt_tokens") or 0) + int(usage.get("completion_tokens") or 0)))
            if _tok:
                _budget_call(0, _tok)
        except Exception as _exc:  # 留痕，不再静默
            _log_exc('client.py.L254', _exc)
        return data, int((time.monotonic() - _t0) * 1000), resp

    def _pick(d: dict):
        ch = (d.get("choices") or [{}])[0]
        return ch, ((ch.get("message") or {}).get("content") or "").strip()

    # 思考预算（豆包/ARK 系）：默认不传；设了就压一压，别让它自编一整套剧本
    budget = _thinking_budget()
    payload = chat_payload(cur, messages, max_tokens=max_tokens,
                           temperature=0.8, thinking=True, budget=budget)
    data, _ms, resp = _send(payload)
    _ch, _txt = _pick(data)

    # 2026-12-01 用户定的兜底：思考型模型把 max_tokens 全用在 reasoning 上，
    # 正文一个字都没有（"发了消息却没回"就是这个）。这时**去掉上限重试一次**，
    # 也不压思考预算，让它自然想完。只在上限截断这种情形重试，别的错误不重试。
    if not _txt and str(_ch.get("finish_reason") or "") in ("length", "max_tokens", ""):
        try:
            p2 = chat_payload(cur, messages, max_tokens=None, temperature=0.8, thinking=False)
            d2, _ms2, r2 = _send(p2, timeout=max(float(config.llm_timeout or 60), 90.0))
            ch2, t2 = _pick(d2)
            _COUNTERS["retry"] = _COUNTERS.get("retry", 0) + 1
            _ms += _ms2
            _log_info("llm.retry_no_cap", model=cur["model"],
                      first_finish=_ch.get("finish_reason"), ms=_ms, got=len(t2))
            _ch, _txt, data, resp = ch2, t2, d2, r2
        except Exception as _exc:
            _log_info("llm.retry_fail", model=cur["model"], err=type(_exc).__name__,
                      detail=str(_exc)[:120])

    _COUNTERS["chat"] += 1
    _log_info("llm.chat", model=cur["model"], ms=_ms, status=resp.status_code,
              chars=len(_txt), finish=_ch.get("finish_reason"))
    if not _txt:
        _COUNTERS["empty"] += 1
        _COUNTERS["last_empty"] = f"status={resp.status_code}"
        _log_info("llm.empty", model=cur["model"], ms=_ms, status=resp.status_code,
                  finish=_ch.get("finish_reason"),
                  usage=json.dumps(data.get("usage") or {}, ensure_ascii=False)[:120])
    return _txt


def _mock_reply(messages: list[dict], note: str = "") -> str:
    """本地兜底回复：回显最后一句用户输入，证明链路已通。"""
    last_user = ""
    for m in reversed(messages):
        if m.get("role") == "user":
            last_user = m.get("content", "")
            break
    preview = last_user[:24] + ("…" if len(last_user) > 24 else "")
    base = f"我在的，你刚说「{preview}」，我记下啦。"
    if note:
        return base + note + "（当前是本地兜底回复，还没接大模型。）"
    return base + "（现在还是本地兜底回复，我还没接上大脑——右上角设置里点「接上大脑」，粘一个自己的 key 就行。）"
