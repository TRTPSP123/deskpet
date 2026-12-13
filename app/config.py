"""配置加载：config.yaml + 环境变量覆盖。

路径规则（打包后与开发态行为可预期）：
- 资源目录 RES_DIR：只读，代码/前端/人格卡用。
  打包后 = PyInstaller 解压目录（sys._MEIPASS）；开发态 = 项目根目录。
- 数据目录 DATA_HOME：可写，数据库/记忆/配置用。
  打包后 = %APPDATA%\\DeskPet；开发态 = 项目根目录（保持原行为）。

「数据与程序分离」（底层原则 1）：安装目录只读、可整体覆盖升级，
用户数据永远在 DATA_HOME，卸载/重装/换版本都不动它。
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import yaml


def _is_frozen() -> bool:
    """是否运行在 PyInstaller 打包产物里。"""
    return bool(getattr(sys, "frozen", False))


if _is_frozen():
    RES_DIR = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    _base = os.environ.get("APPDATA") or str(Path.home() / ".config")
    DATA_HOME = Path(_base) / "DeskPet"
else:
    RES_DIR = Path(__file__).resolve().parent.parent
    DATA_HOME = RES_DIR

# 兼容旧代码引用
BASE_DIR = RES_DIR

DATA_HOME.mkdir(parents=True, exist_ok=True)


def _config_file() -> Path:
    """打包态用用户目录里的 config.yaml（用户可改），没有就从包内复制一份。"""
    if not _is_frozen():
        return RES_DIR / "config.yaml"
    user_cfg = DATA_HOME / "config.yaml"
    if not user_cfg.exists():
        bundled = RES_DIR / "config.yaml"
        if bundled.exists():
            shutil.copy2(bundled, user_cfg)
    return user_cfg


def _load() -> dict:
    path = _config_file()
    if path.exists():
        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    else:
        data = {}
    return data


_RAW = _load()


def _resolve_asset(p: str) -> Path:
    """只读资源：人格卡、提示词、前端静态文件。"""
    path = Path(p)
    return path if path.is_absolute() else RES_DIR / path


def _resolve_data(p: str) -> Path:
    """可写数据：数据库、导出包、日志。

    支持在 config.yaml 里用 `data.home` 换位置（2026-11-19 加，配合设置里的"搬过去"）。
    只影响数据，不影响配置本身——配置文件永远留在 APPDATA/DeskPet 下。
    """
    path = Path(p)
    if path.is_absolute():
        return path
    base = DATA_HOME
    try:
        override = ((_RAW.get("data") or {}).get("home") or "").strip()
        if override:
            base = Path(override)
    except Exception:  # 无害：读不到/写不进就用默认，下次再试
        pass
    return base / path


# 旧名保留，等同 asset
_resolve_path = _resolve_asset


class Config:
    """全局配置对象。"""

    def __init__(self) -> None:
        # 默认只听本机回环：手机/局域网要连，必须在 config.yaml 里显式写 0.0.0.0（09 §F21）
        self.server_host = str(_RAW.get("server", {}).get("host", "127.0.0.1"))
        self.server_port = int(_RAW.get("server", {}).get("port", 8600))

        data = _RAW.get("data", {})
        self.data_dir: Path = _resolve_data(data.get("dir", "data"))
        self.db_path: Path = _resolve_data(data.get("db", "data/deskpet.db"))

        llm = _RAW.get("llm", {})
        self.llm_provider = str(llm.get("provider", "mock"))
        self.llm_base_url = str(llm.get("base_url", "") or "")
        # API key 优先取环境变量，其次 config.yaml
        self.llm_api_key = os.environ.get("DESKPET_LLM_API_KEY") or str(llm.get("api_key", "") or "")
        self.llm_model = str(llm.get("model", "") or "")
        self.llm_timeout = int(llm.get("timeout", 60))

        ctx = _RAW.get("context", {})
        self.context_budget_tokens = int(ctx.get("budget_tokens", 2000))
        self.context_recent_turns = int(ctx.get("recent_turns", 12))

        persona = _RAW.get("persona", {})
        self.persona_default = _resolve_asset(persona.get("default", "app/persona/default.md"))

        # 天气（21.2）：用户手动设城市，不定位
        wx = _RAW.get("weather", {})
        self.weather_city = str(wx.get("city", "") or "")
        self.weather_cache_minutes = int(wx.get("cache_minutes", 30))
        self.weather_enabled = bool(wx.get("enabled", True))  # 紧急总闸，默认开；真正的开关是 feature_toggles

        # 长稳监测（CMP-08）：每小时记一行内存/库大小到 CSV
        watch = _RAW.get("watch", {})
        self.watch_enabled = bool(watch.get("enabled", True))
        self.watch_interval_min = int(watch.get("interval_minutes", 60))
        self.watch_csv = _resolve_data(watch.get("csv", "data/memwatch.csv"))

        voice = _RAW.get("voice", {})
        self.llm_thinking_budget = int(llm.get("thinking_budget", 0) or 0)  # 0=不传（模型默认）
        # 多模型：providers 是各家端点与 key，active 是当前选中的 "provider:model"
        self.llm_providers = dict(llm.get("providers", {}) or {})
        self.llm_active = str(llm.get("active", "") or "")
        self.voice_provider = str(voice.get("provider", "doubao"))
        self.voice_api_key = str(voice.get("api_key", "") or "")
        self.voice_tts_url = str(voice.get("tts_url", "") or "")
        self.voice_tts_resource_id = str(voice.get("tts_resource_id", "seed-tts-2.0"))
        self.voice_type = str(voice.get("voice_type", "") or "")
        self.voice_asr_url = str(voice.get("asr_url", "") or "")
        self.voice_asr_resource_id = str(voice.get("asr_resource_id", "volc.seedasr.sauc.duration"))


config = Config()
