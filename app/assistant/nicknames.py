"""K321 桌宠与 AI 工作台昵称体系（2026-12-20）。

口径：
- 桌宠自己叫「小桌」；
- WorkBuddy 叫「小布」；
- 豆包叫「小豆」；
- 千问叫「小千」（内部平台主键仍是 qoder_cn，同时接受用户口中的 qwen_cn / qwen / 千问 作为别名，不迁移历史 Hub 数据）；
- 商汤小浣熊叫「小浣」。

这里只做纯函数映射，不依赖数据库/配置，方便提示词、向导、Hub 桥接和测试共用。
`scripts/workbench_hub_mcp.py` 是独立 MCP 进程，保留同一份常量（改这里要同步那边）。
"""
from __future__ import annotations

NICKNAMES: dict[str, str] = {
    "self": "小桌",
    "workbuddy": "小布",
    "qoder_cn": "小千",
    "doubao": "小豆",
    "xiaohuanxiong": "小浣",
}

# 平台展示名：昵称 + 原始产品名，避免用户忘了谁是谁。
LABELS: dict[str, str] = {
    "workbuddy": "小布 · WorkBuddy",
    "qoder_cn": "小千 · 千问（Qoder CN）",
    "doubao": "小豆 · 豆包",
    "xiaohuanxiong": "小浣 · 小浣熊",
}

# 用户可能说的别名 -> 内部平台主键。
PLATFORM_ALIASES: dict[str, str] = {
    "qwen_cn": "qoder_cn",
    "qwen": "qoder_cn",
    "qianwen": "qoder_cn",
    "千问": "qoder_cn",
    "qoder": "qoder_cn",
    "qodercn": "qoder_cn",
    "xiaoqian": "qoder_cn",
    "小千": "qoder_cn",
    "work_buddy": "workbuddy",
    "xiaobu": "workbuddy",
    "小布": "workbuddy",
    "doubao_acp": "doubao",
    "xiaodou": "doubao",
    "小豆": "doubao",
    "xhx": "xiaohuanxiong",
    "xiaohuan": "xiaohuanxiong",
    "小浣": "xiaohuanxiong",
    "小浣熊": "xiaohuanxiong",
}

LEAD_NICKNAMES: dict[str, str] = {
    "workbuddy": "小布",
    "doubao": "小豆",
}


def normalize_platform(value: str) -> str:
    """把用户/外部输入的平台名归一成内部主键；未知值原样小写返回。"""
    raw = str(value or "").strip()
    low = raw.lower()
    if low in PLATFORM_ALIASES:
        return PLATFORM_ALIASES[low]
    if raw in PLATFORM_ALIASES:
        return PLATFORM_ALIASES[raw]
    return low


def nickname(platform: str) -> str:
    """平台/角色的昵称；自己传 self。未知平台原样返回。"""
    raw = str(platform or "").strip()
    if raw.lower() == "self" or raw == "小桌":
        return NICKNAMES["self"]
    key = normalize_platform(raw)
    return NICKNAMES.get(key, raw)


def label(platform: str) -> str:
    """带产品名的展示名，如「小千 · 千问（Qoder CN）」。"""
    key = normalize_platform(platform)
    return LABELS.get(key, str(platform or ""))


def lead_nickname(lead_name: str) -> str:
    key = str(lead_name or "").strip().lower()
    return LEAD_NICKNAMES.get(key, NICKNAMES.get(key, key))


def lead_label(lead_name: str) -> str:
    key = str(lead_name or "").strip().lower()
    return label(key) if key in LABELS else lead_nickname(key)


def public_map() -> dict:
    """给前端/接口的昵称表。"""
    return {
        "self": {"nickname": NICKNAMES["self"], "label": NICKNAMES["self"]},
        "leads": {
            k: {"nickname": v, "label": label(k)} for k, v in LEAD_NICKNAMES.items()
        },
        "platforms": {
            k: {"nickname": NICKNAMES[k], "label": LABELS[k]}
            for k in ("workbuddy", "qoder_cn", "doubao", "xiaohuanxiong")
        },
        "aliases": {"qwen_cn": "qoder_cn"},
    }