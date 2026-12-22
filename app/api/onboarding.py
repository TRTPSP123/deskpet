"""首启引导：让"刚装上、还没接上大脑"的人自己把模型接上。

对应整合版 `12-首启引导与服务商接入方案.md` 与 `10-附录` G-09。

四条硬规矩（原文口径，别放宽）：
- key 只存本机：落 settings 表（`llm.api_key.<provider>`），不写回 config.yaml ——
  config.yaml 是模板，用户手写的注释不该被程序覆盖；
- 不弹权限、不铺风险清单、不在对话里念叨；
- 能跳过：跳过就跳过，别再每轮问一次；
- 没 key 也能启动，只是会说"我还没接上大脑"。
"""
from __future__ import annotations
from ..core.safe import log_exc as _log_exc  # 静默异常留痕

import httpx
from fastapi import APIRouter
from pydantic import BaseModel

from .. import settings_store
from ..config import config
from ..llm import client, fitness, model_status

router = APIRouter(prefix="/api/onboarding", tags=["onboarding"])

# 预置卡。ready=False 的照样列出来但灰着——"即将支持"比"点了没反应"诚实。
PROVIDERS = [
    {
        "id": "ark", "label": "豆包（火山方舟）",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "ready": True,
        "hint": "方舟控制台 → API Key 管理 → 新建。只列能聊天的文字模型。",
        "default_model": "doubao-seed-character-260628",
        "models": ["doubao-seed-evolving", "doubao-seed-2-1-pro-260915", "doubao-seed-2-1-lite-260915",
                   "doubao-seed-2-1-turbo-260628", "doubao-seed-2-1-pro-260628", "doubao-seed-character-260628"],
        "tiers": {"doubao-seed-evolving": "基础·快速迭代", "doubao-seed-2-1-pro-260915": "旗舰·强",
                  "doubao-seed-2-1-lite-260915": "基础·便宜", "doubao-seed-2-1-turbo-260628": "基础·快",
                  "doubao-seed-2-1-pro-260628": "旗舰·稳", "doubao-seed-character-260628": "基础·角色型"},
    },
    {
        "id": "deepseek", "label": "DeepSeek",
        "base_url": "https://api.deepseek.com/v1",
        "ready": True,
        "hint": "platform.deepseek.com → API keys。旧名 deepseek-chat / deepseek-reasoner 已停用。",
        "default_model": "deepseek-flash",
        "models": ["deepseek-flash", "deepseek-v4-pro"],
        "tiers": {"deepseek-flash": "基础·便宜（V4.1 Flash）", "deepseek-v4-pro": "旗舰·强"},
    },
    {
        "id": "glm", "label": "智谱 GLM",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "ready": True,
        "hint": "open.bigmodel.cn → API Keys。这里只列语言/文字模型，图像语音视频都不混进来。",
        "default_model": "glm-4.5-air",
        "models": ["glm-5.3", "glm-5.2", "glm-5.1", "glm-5-turbo", "glm-5", "glm-4.7", "glm-4.6",
                   "glm-4.5-air", "glm-4.5"],
        "tiers": {"glm-5.3": "旗舰·强（思考型·贵·慢·慎用）", "glm-5.2": "旗舰·强（思考型·贵·慢·慎用）",
                  "glm-5.1": "旗舰·强（思考型·贵·慢·慎用）", "glm-5-turbo": "基础·快",
                  "glm-5": "旗舰·强（思考型·贵·慢·慎用）", "glm-4.7": "旗舰·稳", "glm-4.6": "旗舰·稳",
                  "glm-4.5-air": "基础·便宜", "glm-4.5": "旗舰·稳"},
    },
    {
        "id": "kimi", "label": "Kimi（月之暗面）",
        "base_url": "https://api.moonshot.cn/v1",
        "ready": True,
        "hint": "platform.kimi.com → API Keys。旧名 kimi-latest 已退役。",
        "default_model": "kimi-k3.1-pro",
        "models": ["kimi-k3.1-pro", "kimi-k3"],
        "tiers": {"kimi-k3.1-pro": "旗舰·强（思考型·贵·慢·慎用）", "kimi-k3": "旗舰·强（思考型·贵·慢·慎用）"},
    },
    {
        "id": "qwen", "label": "通义千问（百炼）",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "ready": True,
        "hint": "阿里云百炼控制台 → API-KEY。只列文字生成模型，omni/语音/vl/向量都不列。",
        "default_model": "qwen-flash",
        "models": ["qwen4-max", "qwen3.8-max", "qwen3.8-flash", "qwen3.7-max", "qwen3.7-plus", "qwen3.7-flash",
                   "qwen3.6-plus", "qwen3.6-flash", "qwen3.5-plus", "qwen-plus", "qwen-max",
                   "qwen-flash", "qwen-long", "qwen-plus-character"],
        "tiers": {"qwen4-max": "旗舰·强", "qwen3.8-max": "旗舰·强", "qwen3.8-flash": "基础·便宜", "qwen3.7-max": "旗舰·强",
                  "qwen3.7-plus": "基础·均衡", "qwen3.7-flash": "基础·便宜", "qwen3.6-plus": "基础·便宜",
                  "qwen3.6-flash": "基础·便宜", "qwen3.5-plus": "基础·便宜", "qwen3.5-flash": "基础·便宜",
                  "qwen-plus": "基础·稳", "qwen-max": "旗舰·稳", "qwen-flash": "基础·便宜",
                  "qwen-long": "基础·超长文", "qwen-plus-character": "基础·角色"},
    },
]

SKILLS = {
    "doubao-seed-evolving": "跟进最快的新模型，尝鲜用",
    "doubao-seed-2-1-pro-260915": "旗舰，复杂推理和长文档最稳",
    "doubao-seed-2-1-lite-260915": "轻量，日常聊天省钱",
    "doubao-seed-2-1-turbo-260628": "均衡偏快，响应及时",
    "doubao-seed-2-1-pro-260628": "上代旗舰，稳定够用",
    "doubao-seed-2-0-lite-260428LTS": "老款轻量，长期稳定版",
    "doubao-seed-2-0-mini-260428LTS": "最小最快，最省钱",
    "doubao-seed-character-260628": "角色对话，说话干净",
    "deepseek-flash": "V4.1 Flash，快又便宜，日常首选",
    "deepseek-v4-pro": "V4 Pro 旗舰，复杂分析和长文",
    "glm-5.3": "旗舰，编程和智能体最强",
    "glm-5.2": "旗舰，长程任务稳定",
    "glm-5.1": "旗舰，长程任务",
    "glm-5-turbo": "专项优化，连续性好",
    "glm-5": "旗舰，长程规划和执行",
    "glm-4.7": "通用对话、推理升级",
    "glm-4.7-flashx": "轻量高速，省钱",
    "glm-4.7-flash": "免费，先试试智谱",
    "glm-4.5-air": "轻量，推理编码稳",
    "glm-4.5-airx": "极速版，低延迟",
    "glm-4.5": "智能体，编码不错",
    "glm-4-long": "超长文本和记忆",
    "glm-4-flashx-250414": "Flash 增强，高并发",
    "glm-4-flash-250414": "免费文本模型",
    "glm-4-plus": "上代主力，稳",
    "glm-4-air-250414": "便宜通用",
    "glm-z1-air": "推理专用",
    "glm-z1-airx": "推理专用极速",
    "glm-z1-flashx": "推理专用，免费高速",
    "glm-z1-flash": "推理专用，免费",
    "kimi-k3.1-pro": "旗舰，复杂任务、长文、代码",
    "kimi-k3.1-pro-highspeed": "旗舰同款，快 2–3 倍，更贵",
    "kimi-k3": "旗舰，长上下文",
    "kimi-k2.8-preview": "预览版，编码和 Agent",
    "kimi-k2.7-code": "写代码专用",
    "kimi-k2.7-code-highspeed": "写代码专用快速版",
    "kimi-k2.6": "便宜，日常聊天够用",
    "qwen4-max": "效果优先，推理理解最强",
    "qwen3.8-max": "上代旗舰",
    "qwen3.8-flash": "成本优先，快",
    "qwen3.7-max": "上代旗舰，强",
    "qwen3.7-plus": "均衡之选，能力和成本兼顾",
    "qwen3.7-flash": "便宜，快",
    "qwen3.6-plus": "便宜，均衡",
    "qwen3.6-flash": "便宜，快",
    "qwen3.5-plus": "便宜，文本生成",
    "qwen3.5-flash": "便宜，快",
    "qwen-plus": "稳定通用",
    "qwen-max": "老旗舰",
    "qwen-flash": "便宜，快",
    "qwen-long": "超长文档，10M 上下文",
    "qwen-plus-character": "角色扮演，保持人设",
}

# 旧模型名 → 新模型名。用户装了新版后，原来选的旧名还能跑，不留死链。
RETIRED_MODELS = {
    "deepseek-chat": "deepseek-flash", "deepseek-reasoner": "deepseek-flash",
    "kimi-latest": "kimi-k3.1-pro", "moonshot-v1-8k": "kimi-k3.1-pro", "moonshot-v1-32k": "kimi-k3.1-pro",
    "glm-4-flash": "glm-4.7", "glm-4-flash-250414": "glm-4.7", "glm-4.7-flash": "glm-4.7", "glm-4.7-flashx": "glm-4.7",
    "qwen-turbo": "qwen-flash", "qwen-plus-latest": "qwen-flash", "qwen-max-latest": "qwen-max",
    "siliconflow:deepseek-ai/DeepSeek-V3": "deepseek:deepseek-flash",
    "siliconflow:Qwen/Qwen2.5-72B-Instruct": "deepseek:deepseek-flash",
}

_BY_ID = {p["id"]: p for p in PROVIDERS}


def _has_key(provider: str) -> bool:
    """这个服务商现在有没有可用的 key。

    三条来源按真正调用时的顺序查：settings（首启引导存的）→ `config.llm.providers[p].api_key`
    → 旧版顶层 `llm.api_key` / `DESKPET_LLM_API_KEY`（**只对当前生效的那家成立**，因为顶层
    key 不带 provider 信息，只能跟着 active 走）。

    为什么要跟 `client.current_model()` 对齐：以前这里只查前两条，老用户的 key 写在顶层，
    结果界面说"还没接大脑"、聊天却通得了——同一件事两套判断，迟早对不上（`12` §10.5 第 5 条）。
    """
    if str(settings_store.get(f"llm.api_key.{provider}", "") or "").strip():
        return True
    p = (config.llm_providers or {}).get(provider) or {}
    if str(p.get("api_key") or "").strip():
        return True
    try:
        cur = client.current_model()
        same_provider = str(cur.get("key") or "").split(":", 1)[0] == provider
        if same_provider and str(cur.get("api_key") or "").strip():
            return True
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('onboarding.py.L109', _exc)
    return False


def state_payload() -> dict:
    cur = client.current_model()
    active = str(cur.get("key") or "")
    prov = active.split(":", 1)[0] if ":" in active else ""
    return {
        "needs_key": not client.has_llm(),
        "skipped": str(settings_store.get("onboarding.skipped", "0") or "0") == "1",
        "active": active,
        "provider": prov,
        "model": cur.get("model"),
        "providers": [
            {
                "id": p["id"],
                "label": p["label"],
                "base_url": p["base_url"],
                "ready": p["ready"],
                "hint": p["hint"],
                "default_model": p["default_model"],
                "models": p["models"],
                "has_key": _has_key(p["id"]),
            }
            for p in PROVIDERS
        ],
    }


@router.get("/state")
def get_state() -> dict:
    return state_payload()


class SaveIn(BaseModel):
    provider: str
    api_key: str = ""
    model: str = ""


@router.post("/llm")
def save_llm(inp: SaveIn) -> dict:
    p = _BY_ID.get((inp.provider or "").strip())
    if p is None:
        return {"ok": False, "error": "不认识这个服务商"}
    if not p["ready"]:
        return {"ok": False, "error": f"{p['label']} 还没接上，先选上面那两个能用的"}
    key = (inp.api_key or "").strip()
    if not key:
        return {"ok": False, "error": "key 是空的"}
    model = (inp.model or "").strip() or p["default_model"]
    if model not in p["models"] and model not in _get_discovered(p["id"]):
        model = p["default_model"]

    settings_store.set(f"llm.api_key.{p['id']}", key)
    settings_store.set(f"llm.base_url.{p['id']}", p["base_url"])
    settings_store.set("llm.active", f"{p['id']}:{model}")
    settings_store.set("onboarding.skipped", "0")
    client.reset_probe()  # 换 key 了，旧的探活结论作废
    return {"ok": True, "state": state_payload()}


class TestIn(BaseModel):
    provider: str
    api_key: str = ""
    model: str = ""


@router.post("/test")
def test_llm(inp: TestIn) -> dict:
    """拿 key 真发一个 1-token 请求。不写库、不记账，失败说人话。"""
    p = _BY_ID.get((inp.provider or "").strip())
    if p is None or not p["ready"]:
        return {"ok": False, "kind": "provider", "message": "这个服务商还不能用"}
    key = (inp.api_key or "").strip() or str(settings_store.get(f"llm.api_key.{p['id']}", "") or "").strip()
    if not key:
        return {"ok": False, "kind": "empty", "message": "先把 key 粘进来"}
    model = (inp.model or "").strip() or p["default_model"]
    try:
        resp = httpx.post(
            p["base_url"].rstrip("/") + "/chat/completions",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            # 与 /models/check 同一套请求体口径：Kimi K 系列不传 temperature、max_tokens 给足
            json=client.chat_payload({"model": model, "thinking": False},
                                     [{"role": "user", "content": "ping"}],
                                     max_tokens=1, temperature=0),
            timeout=15.0,
        )
    except httpx.TimeoutException:
        return {"ok": False, "kind": "network", "message": "等太久没回，网络或代理有问题"}
    except Exception as e:
        return {"ok": False, "kind": "network", "message": f"连不上（{type(e).__name__}）"}

    if resp.status_code < 400:
        return {"ok": True, "kind": "ok", "message": "通了"}
    body = (resp.text or "")[:120]
    if resp.status_code in (401, 403):
        return {"ok": False, "kind": "auth", "message": "key 不对或没权限，回控制台重新复制一次"}
    if resp.status_code == 404:
        return {"ok": False, "kind": "model", "message": f"模型名不认识：{model}"}
    if resp.status_code == 429:
        return {"ok": False, "kind": "quota", "message": "额度用完或被限流了"}
    return {"ok": False, "kind": "http", "message": f"服务端回了 {resp.status_code}：{body}"}


@router.post("/skip")
def skip() -> dict:
    """以后再说：记下来，别再自动弹。设置里还能再打开。"""
    settings_store.set("onboarding.skipped", "1")
    return {"ok": True}


# ===== 设置面板：模型列表后面的状态点 + 就地填 key（2026-11-30）=====
# 用户原话：灰的（没填/失效/欠费）就自动冒出填 API 的框，填了验证通了就点亮、
# 把入口藏起来。亮的时候不让填——没必要的设置不要摆出来。
# ===== 动态模型发现（2026-12-01）=====
# 用户原话：先让 API 接通，再搜它里面有什么可用的模型，用它生成选择。
# 硬编码的模型名会随各家上新/下线失效——所以接通后拉 GET /models，
# 按账号实际能用的生成列表。内置 MODELS 只在没拉到（老后端/网络问题）时兜底。
def _discovered_key(provider: str) -> str:
    return "llm.models_discovered." + provider


def _get_discovered(provider: str) -> list:
    """读已缓存的动态模型列表（存 settings，重启还在）。"""
    try:
        import json
        raw = settings_store.get(_discovered_key(provider), "") or ""
        v = json.loads(raw) if isinstance(raw, str) else raw
        return [str(x) for x in v] if isinstance(v, list) else []
    except Exception:
        return []


def _filter_chat_models(ids: list) -> list:
    """只留能聊天的文字模型，排除语音/图像/视频/向量/realtime。"""
    bad = ("tts", "asr", "audio", "speech", "voice", "image", "video", "embedding",
           "vl", "vision", "realtime", "omni", "ocr", "rerank")
    out = []
    for x in ids:
        m = str(x or "").strip()
        if not m:
            continue
        low = m.lower()
        if any(b in low for b in bad):
            continue
        if m not in out:
            out.append(m)
    return out


class DiscoverIn(BaseModel):
    provider: str
    api_key: str = ""
    base_url: str = ""


@router.post("/models/discover")
def discover_models(inp: DiscoverIn) -> dict:
    """验证 key 的同时拉这个账号实际可用的文字模型列表，存本地并点亮圆点。"""
    p = _BY_ID.get((inp.provider or "").strip())
    if p is None or not p["ready"]:
        return {"ok": False, "message": "这个服务商还不能用"}
    key = (inp.api_key or "").strip()
    if not key:
        return {"ok": False, "message": "先把 API Key 粘进来"}
    base = (inp.base_url or "").strip().rstrip("/") or p["base_url"]
    # 方舟的 /models 路径和 base_url 已带 /api/v3，其余都是 base + /models
    url = base + "/models"
    try:
        resp = httpx.get(url, headers={"Authorization": f"Bearer {key}"}, timeout=15.0)
    except httpx.TimeoutException:
        return {"ok": False, "message": "等太久没回，网络或代理有问题"}
    except Exception as e:
        return {"ok": False, "message": f"连不上（{type(e).__name__}）"}
    if resp.status_code in (401, 403):
        return {"ok": False, "message": "key 不对或没权限，回控制台重新复制一次"}
    if resp.status_code == 429:
        return {"ok": False, "message": "被限流了，稍等再试"}
    if resp.status_code >= 400:
        return {"ok": False, "message": f"服务端回了 {resp.status_code}：{(resp.text or '')[:100]}"}
    try:
        data = resp.json()
        ids = _filter_chat_models([x.get("id", "") for x in data.get("data", []) if isinstance(x, dict)])
    except Exception:
        ids = []
    # 拉空也按连通处理：key 对了但没列模型，退回内置列表让用户至少能用默认的
    if not ids:
        ids = list(p["models"])
    import json
    settings_store.set(_discovered_key(p["id"]), json.dumps(ids, ensure_ascii=False))
    settings_store.set(f"llm.api_key.{p['id']}", key)
    # 探测用的地址就是以后真正调用的地址：空 base_url 也必须写回默认地址，不能留下旧覆盖地址
    settings_store.set(f"llm.base_url.{p['id']}", base)
    model_status.mark_up(p["id"])
    # 接通即体检：软件自己筛掉用不了的、测延迟与花费，用户不用逐个试
    try:
        fitness.run_async(p["id"], key, base, list(ids))
    except Exception as _exc:
        _log_exc("onboarding.discover.fitness", _exc)
    return {"ok": True, "message": f"通了，找到 {len(ids)} 个可用模型", "models": ids}


def _prov_ctx(p: dict):
    """key / base_url：settings 优先，其次 config.llm.providers，最后服务商默认地址。"""
    prov = p["id"]
    key = str(settings_store.get(f"llm.api_key.{prov}", "") or "").strip()
    if not key:
        key = str(((getattr(config, "llm_providers", {}) or {}).get(prov) or {}).get("api_key") or "").strip()
    if not key and prov == "ark":
        key = str(getattr(config, "llm_api_key", "") or "").strip()
    base = str(settings_store.get(f"llm.base_url.{prov}", "") or "").strip()
    if not base:
        base = str(((getattr(config, "llm_providers", {}) or {}).get(prov) or {}).get("base_url") or "").strip()
    # 与 _has_key / 真正调用对齐：顶层 env key 或角色级独立连接只在属于当前 provider 时兜底
    if not key or not base:
        try:
            cur = client.current_model() or {}
            if str(cur.get("key") or "").split(":", 1)[0] == prov:
                if not key:
                    key = str(cur.get("api_key") or "").strip()
                if not base:
                    base = str(cur.get("base_url") or "").strip()
        except Exception as _exc:
            _log_exc("onboarding._prov_ctx", _exc)
    return key, (base or p["base_url"]).rstrip("/")


@router.get("/models")
def models_status() -> dict:
    """模型列表。有体检结果就按体检结果给：不可用的已剔除，按"快+便宜"排前面；
    没有体检过才退回动态发现/内置清单（老数据、刚装上还没体检）。"""
    active = str(settings_store.get("llm.active", "") or "")
    # 单句对话大概吃多少输入 token：按今天的真实账单均值算（系统提示+记忆+最近几轮）
    try:
        from ..core import billing
        _b = billing.today()
        _in_avg = int((int(_b.get("in") or 0) + int(_b.get("cache") or 0)) / max(1, int(_b.get("calls") or 0)))
    except Exception:
        _in_avg = 0
    if _in_avg <= 0:
        _in_avg = 1400           # 没账单时按经验值兜底
    out, provs, excl = [], [], []
    for prov, p in _BY_ID.items():
        has_key = _has_key(prov)
        st = model_status.state(prov)
        ok = bool(has_key and st.get("ok") is not False)
        fit = fitness.get(prov) if ok else None
        found = _get_discovered(prov) if ok else []
        if fit and fit.get("models"):
            mids = [r["model"] for r in fit["models"]]
        else:
            mids = found or list(p["models"])
        for mid in mids:
            tier = p.get("tiers", {}).get(mid, "")
            skill = SKILLS.get(mid, "")
            if mid not in SKILLS:
                skill = "这个账号可用（动态发现）"
                tier = tier or "可用"
            f = next((r for r in (fit or {}).get("models", []) if r["model"] == mid), None) or {}
            out.append({
                "key": prov + ":" + mid, "label": p["label"].split("（")[0] + "（" + (tier or "可用") + "）",
                "provider": prov, "ok": ok, "has_key": has_key,
                "reason": "" if ok else (st.get("reason") or ("没填 API Key" if not has_key else "连不上")),
                "tier": tier, "skill": skill, "provider_label": p["label"],
                "discovered": bool(found),
                # 体检结果（没体检过就是空，前端不显示徽标）
                "badge": f.get("badge", ""), "verdict": f.get("verdict", ""),
                "price": f.get("price", ""), "thinking": bool(f.get("thinking")),
                "lat": int(f.get("ms") or 0), "sample": f.get("sample", ""),
                # 一次对话大概吃多少 token（前端显示成"≈1.4k 入 + 0.1k 出"）
                "tok_in": _in_avg,
                "tok_out": int(((f.get("usage") or {}).get("completion_tokens")) or 0),
                "tok_reas": int((((f.get("usage") or {}).get("completion_tokens_details") or {})
                                 .get("reasoning_tokens")) or 0),
            })
        if fit and fit.get("excluded"):
            excl.append({"provider": prov, "label": p["label"],
                         "count": len(fit["excluded"]),
                         "items": [{"model": x.get("model"), "status": str(x.get("status")),
                                    "reason": (x.get("err") or "")[:80]} for x in fit["excluded"][:8]]})
        provs.append({
            "id": p["id"], "label": p["label"], "base_url": p["base_url"], "hint": p["hint"],
            "has_key": has_key, "ok": bool(ok),
            "default_model": p["default_model"],
            "count": len(mids),
            "fitness": {"ts": (fit or {}).get("ts", 0), "checked": len((fit or {}).get("models", [])),
                        "excluded": len((fit or {}).get("excluded", [])), "busy": fitness.busy(p["id"]),
                        "stale": fitness.stale(p["id"]) if ok else True},
        })
    return {"models": out, "active": active, "providers": provs, "exclusions": excl}


class FitnessIn(BaseModel):
    provider: str = "all"


@router.post("/models/fitness")
def start_fitness(inp: FitnessIn) -> dict:
    """让软件自己体检：先 ping 筛掉不能用的，再测延迟和花费，结果缓存 7 天。
    provider=all 时把所有已填 key 的家都过一遍。"""
    if inp.provider in ("", "all"):
        targets = [p for p in PROVIDERS if p["ready"] and _has_key(p["id"])]
    else:
        one = _BY_ID.get(inp.provider)
        targets = [one] if one else []
    if not targets:
        return {"ok": False, "message": "还没有填过 key 的服务商"}
    for p in targets:
        k, b = _prov_ctx(p)
        fitness.run_async(p["id"], k, b, list(p["models"]))
    return {"ok": True, "message": f"开始体检 {len(targets)} 家", "providers": [p["id"] for p in targets]}


@router.get("/models/fitness")
def fitness_state() -> dict:
    """体检查询（前端轮询用）：每家最近一次结果 + 是否正在跑。"""
    out = {}
    for p in PROVIDERS:
        fit = fitness.get(p["id"])
        out[p["id"]] = {"ts": (fit or {}).get("ts", 0), "busy": fitness.busy(p["id"]),
                        "models": (fit or {}).get("models", []),
                        "excluded": (fit or {}).get("excluded", [])}
    return {"providers": out}


class ModelKeyIn(BaseModel):
    provider: str
    api_key: str = ""
    base_url: str = ""
    model: str = ""


@router.post("/models/check")
def check_model_key(inp: ModelKeyIn) -> dict:
    """验证新 key 真能通；通了就存起来、点亮圆点。没通就不存（免得把坏 key 写成好的）。"""
    p = _BY_ID.get((inp.provider or "").strip())
    if p is None or not p["ready"]:
        return {"ok": False, "kind": "provider", "message": "这个服务商还不能用"}
    key = (inp.api_key or "").strip()
    if not key:
        return {"ok": False, "kind": "empty", "message": "先把 API Key 粘进来"}
    base = (inp.base_url or "").strip().rstrip("/") or p["base_url"]
    model = (inp.model or "").strip() or p["default_model"]
    try:
        resp = httpx.post(
            base + "/chat/completions",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            # Kimi K 系列锁死 temperature=1.0，显式传 0 会 400（2026-12-01 实测）。
            # 统一走 client 的请求体构造：K 系列不传温度，max_tokens 给足思考额度。
            json=client.chat_payload({"model": model, "thinking": False},
                                     [{"role": "user", "content": "ping"}],
                                     max_tokens=1, temperature=0),
            timeout=15.0,
        )
    except httpx.TimeoutException:
        return {"ok": False, "kind": "network", "message": "等太久没回，网络或代理有问题"}
    except Exception as e:
        return {"ok": False, "kind": "network", "message": f"连不上（{type(e).__name__}）"}

    if resp.status_code >= 400:
        body = (resp.text or "")[:120]
        if resp.status_code in (401, 403):
            msg = "key 不对或没权限，回控制台重新复制一次"
        elif resp.status_code == 404:
            msg = f"模型名不认识：{model}"
        elif resp.status_code in (402, 429):
            msg = "额度用完 / 欠费 / 被限流了，换个 key 或充一下"
        else:
            msg = f"服务端回了 {resp.status_code}：{body}"
        model_status.mark_down(p["id"], msg)
        return {"ok": False, "kind": "http", "message": msg}

    # 通了：存 key 和地址，设为当前模型，点亮圆点
    settings_store.set(f"llm.api_key.{p['id']}", key)
    settings_store.set(f"llm.base_url.{p['id']}", base)
    settings_store.set("llm.active", f"{p['id']}:{model}")
    settings_store.set("onboarding.skipped", "0")
    client.reset_probe()             # 先清旧结论（它会清掉所有 provider 状态）
    model_status.mark_up(p["id"])    # 再把这家点亮，顺序不能反
    return {"ok": True, "kind": "ok", "message": "通了", "key": f"{p['id']}:{model}"}

