# -*- coding: utf-8 -*-
"""手机配对与访问控制。

设计目标（对应 2026-11-20 用户需求）：
- 在家：局域网直连，地址自动算出来，不用配隧道；
- 出门：隧道/组网，地址会变，所以只给"入口"不给承诺；
- 安全：手机第一次要输入电脑上显示的 6 位配对码，换一个长期令牌，
  之后所有请求带令牌；电脑本机（loopback）免令牌，因为那就是桌面端自己。

令牌两种携带方式，优先 cookie（前端不用改任何一行代码）：
- Cookie: deskpet_token=<token>  (SameSite=Lax, 一年)
- Header: Authorization: Bearer <token>
"""
from __future__ import annotations

import hashlib
import ipaddress
import secrets
import threading
import time
import uuid

from .. import db, settings_store

CODE_KEY = "pair.pending"            # "code|expires_ms|tries"
REQUIRE_KEY = "security.require_token"
TOKEN_COOKIE = "deskpet_token"
CODE_TTL_MS = 120_000                # 配对码 2 分钟
MAX_TRIES = 5
_CLAIM_LOCK = threading.Lock()       # K630：配对码读取/计次/兑换必须串行，防并发绕过 5 次上限


def _sha(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def is_local(host: str | None) -> bool:
    """loopback 视为"桌面端自己"，免配对。"""
    if not host:
        return False
    if host in ("localhost", "127.0.0.1", "::1", "testclient"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


_LOCAL_HOSTNAMES = {"localhost", "127.0.0.1", "::1", "[::1]", "testclient", "testserver"}


def _hostname_of(value: str | None) -> str:
    """把 "127.0.0.1:8600" / "[::1]:8600" 拆成主机名。"""
    v = (value or "").strip().lower()
    if v.startswith("["):
        return v[: v.find("]") + 1] if "]" in v else v
    if v.count(":") == 1:
        return v.split(":")[0]
    return v


def is_local_request(host: str | None, headers) -> bool:
    """比 is_local 更严的"本机判断"，用于鉴权。

    为什么需要：cpolar / ngrok / cloudflare 这类隧道是从 127.0.0.1 反向代理到本服务的，
    服务端看到的 client.host 就是 loopback。只看 IP 会把"公网来的请求"当成本机，
    配对闸门等于形同虚设（拿到隧道地址的人可以直接读记忆、发消息）。
    这里再加两条：Host 头必须是本机名；X-Forwarded-For 链里不能出现非本机地址。
    """
    if not is_local(host):
        return False
    try:
        fwd = str(headers.get("x-forwarded-for") or "").strip()
    except Exception:
        fwd = ""
    if fwd:
        for part in fwd.split(","):
            if part.strip() and not is_local(part.strip()):
                return False
    try:
        hostname = _hostname_of(headers.get("host"))
    except Exception:
        hostname = ""
    return hostname in _LOCAL_HOSTNAMES


def require_token() -> bool:
    """注意：settings_store 里存的是字符串（"True"/"False"/"1"），
    bool("False") 会是 True，所以必须显式解析。

    2026-12-03 公众版安全默认：没设置过时按"必须配对"处理。
    旧版本默认 False，隧道/局域网来源可无令牌读设置与消息；公众版不能这样。
    用户仍可在配对页手动关闭（关闭后需自己承担暴露风险）。
    """
    raw = settings_store.get(REQUIRE_KEY)
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return True
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        return raw.strip().lower() in ("1", "true", "yes", "on")
    return bool(raw)


def set_require_token(on: bool) -> None:
    settings_store.set(REQUIRE_KEY, "1" if on else "0")


def new_code() -> dict:
    """生成一次性配对码（只在电脑本机上调用）。"""
    code = f"{secrets.randbelow(1_000_000):06d}"
    exp = int(time.time() * 1000) + CODE_TTL_MS
    with _CLAIM_LOCK:
        settings_store.set(CODE_KEY, f"{code}|{exp}|0")
    return {"code": code, "expires_in": CODE_TTL_MS // 1000}


def _pending() -> tuple[str, int, int] | None:
    raw = str(settings_store.get(CODE_KEY) or "")
    parts = raw.split("|")
    if len(parts) != 3:
        return None
    try:
        return parts[0], int(parts[1]), int(parts[2])
    except ValueError:
        return None


def claim(code: str, name: str, ip: str = "") -> dict | None:
    """手机端拿配对码换令牌。成功返回 dict，失败返回 None（兼容旧调用）。"""
    got = claim_ex(code, name, ip)
    return got if got.get("ok") else None


def claim_ex(code: str, name: str, ip: str = "") -> dict:
    """带原因版的 claim（2026-11-21）。

    为什么拆：原来四种失败共用一句"配对码不对、过期了，或者试太多次了"，
    手机上的人不知道该重新要码、还是等两分钟、还是号码打错了。
    现在每一种都给一句话 + 还能试几次。
    K630：加锁串行并容忍 code=None，避免并发猜码绕过 MAX_TRIES 或重复兑换。
    """
    normalized = str(code or "").strip()
    with _CLAIM_LOCK:
        return _claim_ex_locked(normalized, name, ip)


def _claim_ex_locked(code: str, name: str, ip: str) -> dict:
    p = _pending()
    if not p:
        return {"ok": False, "reason": "no_code", "message": "电脑上没有待用的配对码，先去电脑上点「生成配对码」。"}
    want, exp, tries = p
    now = int(time.time() * 1000)
    if now > exp:
        settings_store.set(CODE_KEY, "")
        return {"ok": False, "reason": "expired", "message": "配对码过期了（两分钟有效），回电脑上重新点一次「生成配对码」。"}
    if tries >= MAX_TRIES:
        settings_store.set(CODE_KEY, "")
        return {"ok": False, "reason": "too_many", "message": f"这个码已经错过 {MAX_TRIES} 次、作废了，回电脑上重新生成一个。"}
    if code != want:
        left = MAX_TRIES - tries - 1
        settings_store.set(CODE_KEY, f"{want}|{exp}|{tries + 1}")
        msg = f"配对码不对，还能试 {left} 次。" if left > 0 else "配对码不对，这次作废了，回电脑上重新生成一个。"
        return {"ok": False, "reason": "mismatch", "left": left, "message": msg}

    token = secrets.token_urlsafe(32)
    did = uuid.uuid4().hex
    conn = db.get_conn()
    conn.execute(
        "INSERT INTO devices(id, name, token_hash, created_at, last_seen_at, last_ip) "
        "VALUES(?,?,?,?,?,?)",
        (did, (name or "手机")[:40], _sha(token), now, now, ip or ""),
    )
    conn.commit()
    settings_store.set(CODE_KEY, "")
    return {"ok": True, "token": token, "device_id": did, "name": (name or "手机")[:40]}


def check_token(token: str | None) -> dict | None:
    if not token:
        return None
    conn = db.get_conn()
    row = conn.execute(
        "SELECT id, name, revoked_at FROM devices WHERE token_hash=?", (_sha(token),)
    ).fetchone()
    if not row or row["revoked_at"]:
        return None
    conn.execute(
        "UPDATE devices SET last_seen_at=? WHERE id=?",
        (int(time.time() * 1000), row["id"]),
    )
    conn.commit()
    return {"id": row["id"], "name": row["name"]}


def token_from(headers) -> str | None:
    """从 header 或 cookie 里取令牌。"""
    auth = headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    cookie = headers.get("cookie") or ""
    for part in cookie.split(";"):
        k, _, v = part.strip().partition("=")
        if k == TOKEN_COOKIE and v:
            return v
    return None


def list_devices() -> list[dict]:
    conn = db.get_conn()
    rows = conn.execute(
        "SELECT id, name, created_at, last_seen_at, last_ip, revoked_at FROM devices "
        "ORDER BY created_at DESC"
    ).fetchall()
    return [
        {
            "id": r["id"],
            "name": r["name"],
            "created_at": r["created_at"],
            "last_seen_at": r["last_seen_at"],
            "last_ip": r["last_ip"],
            "revoked": bool(r["revoked_at"]),
        }
        for r in rows
    ]


def revoke(device_id: str) -> bool:
    conn = db.get_conn()
    cur = conn.execute(
        "UPDATE devices SET revoked_at=? WHERE id=? AND revoked_at IS NULL",
        (int(time.time() * 1000), device_id),
    )
    conn.commit()
    return cur.rowcount > 0


def authorized(host: str | None, headers) -> bool:
    """统一的放行判断：本机免验；开了开关则必须带有效令牌。

    注意用 is_local_request 而不是 is_local：隧道是从 loopback 反代进来的，
    只认 IP 会把公网请求当本机（2026-11-28 修复）。
    """
    if is_local_request(host, headers):
        return True
    if not require_token():
        return True
    return check_token(token_from(headers)) is not None
