"""K652「今日桌边新鲜事」：桌宠热点站定稿的只读本地内容包。

- 数据来自 `app/data/hot_topics.json`（由 `F:\\桌宠热点站\\app\\scripts\\publish-to-deskpet.mjs`
  从当日 `digest.json` 校验后同步），按日期归档在 `app/data/hot_topics_archive/YYYY-MM-DD.json`。
- 纯本地只读：不联网、不调模型、不写库；文件缺失/损坏/过期/链接非法都不会影响桌宠启动。
- 外部热点是「外面发生的事」，不是小桌的亲身经历；上下文只在用户问到桌宠圈/行业热点/新鲜事时注入，
  并明确要求按来源说事实、不补细节、不写进日记/朋友圈当亲历。
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

_TZ = timezone(timedelta(hours=8))
_DATA_DIR = Path(__file__).resolve().parent.parent / "data"
CURRENT_FILE = _DATA_DIR / "hot_topics.json"
ARCHIVE_DIR = _DATA_DIR / "hot_topics_archive"

MAX_AGE_DAYS = 7
MAX_ITEMS = 5
PROMPT_ITEMS = 3

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TAG_RE = re.compile(r"<[^>]{1,120}>")
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_WS_RE = re.compile(r"\s+")


def _now(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(_TZ)
    if now.tzinfo is None:
        return now.replace(tzinfo=_TZ)
    return now.astimezone(_TZ)


def _parse_date(value: object) -> date | None:
    s = str(value or "").strip()
    if len(s) < 10:
        return None
    head = s[:10]
    if not _DATE_RE.fullmatch(head):
        return None
    try:
        return date.fromisoformat(head)
    except ValueError:
        return None


def _clip(s: str, limit: int) -> str:
    if len(s) <= limit:
        return s
    if limit <= 1:
        return s[:limit]
    return s[: limit - 1].rstrip() + "…"


def _clean_text(value: object, limit: int = 260) -> str:
    s = str(value or "")
    s = _TAG_RE.sub(" ", s)
    s = _CTRL_RE.sub(" ", s)
    s = _WS_RE.sub(" ", s).strip()
    return _clip(s, limit)


def _is_http_url(value: object) -> bool:
    s = str(value or "").strip()
    if not s or len(s) > 600 or any(ch.isspace() for ch in s):
        return False
    try:
        from urllib.parse import urlsplit

        u = urlsplit(s)
        return u.scheme in ("http", "https") and bool(u.netloc)
    except Exception:  # noqa: BLE001
        return False


def _normalize_item(raw: object) -> dict | None:
    if not isinstance(raw, dict):
        return None
    rid = _clean_text(raw.get("id"), 64)
    rid = re.sub(r"[^A-Za-z0-9_-]", "", rid)
    title = _clean_text(raw.get("title"), 120)
    pet_line = _clean_text(raw.get("pet_line"), 160)
    source_name = _clean_text(raw.get("source_name"), 80)
    source_url = str(raw.get("source_url") or "").strip()
    raw_facts = raw.get("facts")
    facts: list[str] = []
    if isinstance(raw_facts, list):
        for f in raw_facts[:5]:
            c = _clean_text(f, 260)
            if c:
                facts.append(c)
    if not (rid and title and pet_line and source_name and facts and _is_http_url(source_url)):
        return None
    repo = str(raw.get("repo_url") or "").strip()
    try:
        score_avg = float(raw.get("score_avg") or 0.0)
    except (TypeError, ValueError):
        score_avg = 0.0
    if score_avg != score_avg or score_avg < 0 or score_avg > 100:  # NaN / 越界
        score_avg = 0.0
    try:
        threshold = float(raw.get("threshold") if raw.get("threshold") is not None else 76)
    except (TypeError, ValueError):
        threshold = 76.0
    if threshold != threshold or threshold < 0 or threshold > 100:
        threshold = 76.0
    return {
        "id": rid,
        "category": _clean_text(raw.get("category"), 32),
        "category_label": _clean_text(raw.get("category_label"), 32),
        "content_type": _clean_text(raw.get("content_type"), 32),
        "title": title,
        "facts": facts,
        "pet_line": pet_line,
        "why_relevant": _clean_text(raw.get("why_relevant"), 260),
        "source_name": source_name,
        "source_url": source_url,
        "repo_url": repo if _is_http_url(repo) else "",
        "published_at": _clean_text(raw.get("published_at"), 40),
        "score_avg": round(score_avg, 1),
        "threshold": round(threshold, 1),
    }


def archive_dates() -> list[str]:
    try:
        names = [p.stem for p in ARCHIVE_DIR.glob("*.json") if _DATE_RE.fullmatch(p.stem)]
    except OSError:
        return []
    return sorted(set(names), reverse=True)[:90]


def _unavailable(reason: str, requested: str = "") -> dict:
    return {
        "ok": True,
        "available": False,
        "fresh": False,
        "reason": reason,
        "requested_date": requested,
        "run_date": "",
        "pack_date": "",
        "age_days": None,
        "updated_at": "",
        "site": "桌宠热点",
        "items": [],
        "plan": {},
        "dates": archive_dates(),
        "max_age_days": MAX_AGE_DAYS,
        "source": "local_hot_topics",
    }


def _read_json(path: Path) -> object | None:
    try:
        with path.open("r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError, UnicodeDecodeError):
        return None


def load_pack(day: str = "", now: datetime | None = None) -> dict:
    """读取当前内容包或某日归档；任何异常都转成 available=False，不抛给调用方。"""
    requested = str(day or "").strip()
    if requested:
        if not _DATE_RE.fullmatch(requested):
            out = _unavailable("invalid_date", requested)
            out["ok"] = False
            out["error"] = "date 格式应为 YYYY-MM-DD"
            return out
        path = ARCHIVE_DIR / f"{requested}.json"
    else:
        path = CURRENT_FILE
    raw = _read_json(path)
    if not isinstance(raw, dict):
        return _unavailable("missing" if not path.exists() else "invalid", requested)
    if raw.get("schema_version") != 1:
        return _unavailable("invalid", requested)
    pack_date = _parse_date(raw.get("run_date")) or _parse_date(raw.get("updated_at"))
    if pack_date is None:
        return _unavailable("invalid", requested)
    raw_items = raw.get("selected")
    if not isinstance(raw_items, list):
        return _unavailable("invalid", requested)
    items = []
    for r in raw_items[:MAX_ITEMS]:
        it = _normalize_item(r)
        if it:
            items.append(it)
    if not items:
        return _unavailable("invalid", requested)
    today = _now(now).date()
    age_days = (today - pack_date).days
    fresh = 0 <= age_days <= MAX_AGE_DAYS
    plan = raw.get("plan") if isinstance(raw.get("plan"), dict) else {}
    return {
        "ok": True,
        "available": True,
        "fresh": fresh,
        "reason": "" if fresh else ("future" if age_days < 0 else "stale"),
        "requested_date": requested,
        "run_date": _parse_date(raw.get("run_date")).isoformat() if _parse_date(raw.get("run_date")) else pack_date.isoformat(),
        "pack_date": pack_date.isoformat(),
        "age_days": age_days,
        "updated_at": _clean_text(raw.get("updated_at"), 40),
        "site": _clean_text(raw.get("site"), 40) or "桌宠热点",
        "items": items,
        "plan": plan,
        "dates": archive_dates(),
        "max_age_days": MAX_AGE_DAYS,
        "source": "local_hot_topics",
    }


def wants_hot_topics(query: object) -> bool:
    """是否明确在问桌宠圈/行业热点/新鲜事；保守判断，不抢日常聊天和回忆。"""
    q = str(query or "").strip()
    if not q or len(q) > 80:
        return False
    compact = _WS_RE.sub("", q).lower()
    # 回忆「你之前说过…」不是问新闻，除非明确带了热点/新闻词
    if re.search(r"(你|咱|我们).{0,6}(之前|上次|昨天|刚才|前面|以前).{0,10}(说|提|聊|讲|发)", compact):
        if not any(k in compact for k in ("热点", "新闻", "新鲜事", "行业")):
            return False
    explicit = (
        "桌宠圈", "桌宠热点", "桌宠新闻", "桌宠行业", "桌宠动态",
        "桌面宠物圈", "桌面宠物热点", "桌面宠物新闻", "桌面宠物行业",
        "ai陪伴圈", "ai陪伴行业", "ai陪伴新闻", "ai陪伴热点",
        "陪伴机器人新闻", "陪伴机器人热点", "陪伴机器人行业",
    )
    if any(k in compact for k in explicit):
        return True
    domain = r"(桌宠|桌面宠物|ai陪伴|陪伴机器人|陪伴类|桌边|行业|圈里|圈内|ai)"
    if re.search(r"(今天|今日|最近|这几天|最近几天|这周|本周).{0,8}(热点|新鲜事|新闻|动态|大事|新东西|新玩意)", compact):
        if re.search(domain, compact):
            return True
    if re.search(r"(桌宠|桌面宠物|ai陪伴|陪伴机器人).{0,18}(热点|新闻|新鲜事|动态|大事|新东西|新玩意|发生了什么|出了什么|有什么新)", compact):
        return True
    if re.search(r"(热点|新闻|新鲜事|动态|新东西|新玩意).{0,12}(桌宠|桌面宠物|ai陪伴|陪伴机器人)", compact):
        return True
    return False


def prompt_block(query: object, now: datetime | None = None, max_items: int = PROMPT_ITEMS) -> str:
    """给主聊天上下文的外部话题卡块；不相关、无包、过期或异常时返回空串。"""
    if not wants_hot_topics(query):
        return ""
    try:
        pack = load_pack(now=now)
        if not (pack.get("ok") and pack.get("available") and pack.get("fresh")):
            return ""
        items = pack.get("items") or []
        if not isinstance(items, list) or not items:
            return ""
        try:
            n = max(1, min(int(max_items), PROMPT_ITEMS))
        except (TypeError, ValueError):
            n = PROMPT_ITEMS
        lines = [
            "\n\n【今天的桌边新鲜事（外部消息，不是你的亲身经历）】",
            f"下面是桌宠热点站 {pack.get('pack_date', '')} 整理的外部话题卡。只在用户问到桌宠圈/行业热点时用；"
            "按卡片里的事实说：名字、数字、结论照抄，不补细节，不说成自己亲眼见过、亲手试过或认识当事人。",
        ]
        for idx, it in enumerate(items[:n], 1):
            facts = "；".join(_clip(_clean_text(f, 160), 160) for f in (it.get("facts") or [])[:2])
            label = it.get("category_label") or "未分类"
            lines.append(f"{idx}. {it.get('title', '')}（{label}｜来源：{it.get('source_name', '')}）")
            if facts:
                lines.append(f"   事实：{facts}")
            lines.append(f"   你的看法：{it.get('pet_line', '')}")
            if it.get("why_relevant"):
                lines.append(f"   跟我们桌宠的关系：{_clip(str(it['why_relevant']), 120)}")
            tail = f"   原文：{it.get('source_url', '')}"
            if it.get("repo_url"):
                tail += f"（仓库：{it['repo_url']}）"
            lines.append(tail)
        lines.append(
            "用法：他问「哪来的/真的吗」就把来源名和链接说出来；他问你怎么看，可以说自己的态度，"
            "但事实和看法分开。不要把外部热点写进日记、朋友圈或记忆里当亲身经历，也别用它凑「你最近做了什么」。"
        )
        return "\n".join(lines)
    except Exception:  # noqa: BLE001
        return ""