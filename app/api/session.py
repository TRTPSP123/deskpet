"""会话接口：创建会话。"""
from __future__ import annotations
from ..core.safe import log_exc as _log_exc  # 静默异常留痕

import uuid

from fastapi import APIRouter

from .. import db
from pydantic import BaseModel

from ..core import main_session
from ..memory import store

router = APIRouter()


class SessionIn(BaseModel):
    persona_id: str = "default"


class BindIn(BaseModel):
    session_id: str


@router.post("/api/session")
def create_session(req: SessionIn) -> dict:
    session_id = uuid.uuid4().hex
    store.create_session(session_id, req.persona_id)
    # 不在这里绑定主对话：浏览器/自动化测试新建的会话不能改主对话。
    # 真正的 Electron 桌面端会在 app.js 里显式 POST /api/session/bind。
    return {"session_id": session_id, "persona_id": req.persona_id}


@router.post("/api/session/bind")
def bind_session(req: BindIn) -> dict:
    """桌面接回旧会话时显式绑定主对话（不传 session 时前端可跳过）。"""
    sid = main_session.bind(req.session_id)
    return {"ok": bool(sid), "session_id": sid or req.session_id}


@router.get("/api/session/current")
def current_session() -> dict:
    """当前主对话（桌面端刚点“开始新会话”时，这里就是那个新会话）。

    2026-12-12 空壳验收发现：迷你窗原来调 /api/session/latest，而该接口只认
    “有消息的最近会话”。主窗刚新建的会话还是空的，迷你窗就会接回上一个旧会话，
    两边的消息从此分叉。迷你窗要的是“当前”，不是“最近有消息”。
    """
    conn = db.get_conn()
    sid = main_session.current()
    row = conn.execute(
        "SELECT MAX(time) AS last_at FROM messages WHERE session_id=? AND status='normal'", (sid,)
    ).fetchone()
    return {"session_id": sid, "last_at": int(row["last_at"] or 0) if row else 0}


@router.get("/api/session/latest")
def latest_session() -> dict:
    """最近一个"有消息"的主会话。用于本地存储丢失时接上上次聊天。

    2026-12-02：不再把飞书/QQ 的通道会话当成主对话，否则桌面端一开
    会接到通道会话里，聊天记录又对不上。
    """
    conn = db.get_conn()
    sid = main_session.latest_owner_session()
    if not sid:
        return {"session_id": ""}
    row = conn.execute(
        "SELECT MAX(time) AS last_at FROM messages WHERE session_id=? AND status='normal'", (sid,)
    ).fetchone()
    return {"session_id": sid, "last_at": int(row["last_at"] or 0) if row else 0}


@router.get("/api/session/{session_id}/brief")
def session_brief(session_id: str) -> dict:
    """这个会话还在不在、有几条、最后一条是什么时候（毫秒）。

    前端开机时先问一句：上次那个会话是不是"今天"的？
    是 → 接着聊；不是 → 开新会话，别一点开就是上周的对话。
    只读不写，失败也不影响对话。
    """
    conn = db.get_conn()
    srow = conn.execute(
        "SELECT id, created_at, status FROM sessions WHERE id=?", (session_id,)
    ).fetchone()
    mrow = conn.execute(
        "SELECT COUNT(*) AS n, MAX(time) AS last_at FROM messages "
        "WHERE session_id=? AND status='normal'", (session_id,)
    ).fetchone()
    return {
        "session_id": session_id,
        "exists": bool(srow),
        "status": (srow["status"] if srow else ""),
        "created_at": int(srow["created_at"] or 0) if srow else 0,
        "messages": int(mrow["n"] or 0) if mrow else 0,
        "last_at": int(mrow["last_at"] or 0) if mrow else 0,
    }


# 页面是否开着（内存态，不落库）：他切到别的 App 时，不该在这儿自说自话。
# 2026-11-19 按设备分开记：手机和电脑是两回事——人可能在手机前，电脑页面还挂着。
_PRESENCE: dict[str, dict[str, dict]] = {}
_PRESENCE_MAX = 256
_PRESENCE_TTL_SEC = 24 * 3600


def _prune_presence(now_ts: float) -> None:
    """清理过期/过多的页面在线记录，避免任意 session_id 把内存撑大。"""
    stale = [
        sid for sid, per in _PRESENCE.items()
        if not per or all((now_ts - float(st.get("ts") or 0)) > _PRESENCE_TTL_SEC
                          for st in per.values())
    ]
    for sid in stale:
        _PRESENCE.pop(sid, None)
    if len(_PRESENCE) > _PRESENCE_MAX:
        # 最久没上报的会话先淘汰
        ordered = sorted(
            _PRESENCE.items(),
            key=lambda kv: max((float(st.get("ts") or 0) for st in kv[1].values()), default=0.0),
        )
        for sid, _per in ordered[:len(_PRESENCE) - _PRESENCE_MAX]:
            _PRESENCE.pop(sid, None)


class PresenceIn(BaseModel):
    session_id: str
    visible: bool = True
    device: str = "desktop"          # desktop / mobile；老客户端不传，按 desktop 处理


@router.post("/api/presence")
def set_presence(req: PresenceIn) -> dict:
    import time as _t
    dev = (req.device or "desktop").strip().lower()
    if dev not in ("desktop", "mobile"):
        dev = "desktop"
    sid = (req.session_id or "")[:128]
    now_ts = _t.time()
    _prune_presence(now_ts)
    _PRESENCE.setdefault(sid, {})[dev] = {
        "visible": bool(req.visible), "ts": now_ts,
    }
    _prune_presence(now_ts)
    return {"ok": True}


def _device_active(session_id: str, device: str, within_sec: float) -> bool:
    """某个设备最近是否真的在页面上（报过 visible=true 且没过期）。"""
    import time as _t
    st = (_PRESENCE.get(session_id) or {}).get(device)
    if not st:
        return False
    return bool(st["visible"]) and (_t.time() - st["ts"]) <= within_sec


def is_user_present(session_id: str, within_sec: float = 30.0) -> bool:
    """任一端是不是真的在看这个页面（最近 within_sec 内报过 visible=true）。

    没报过的情况按"在"处理——老客户端还没上报过，不能一上来就判定人不在。
    """
    import time as _t
    per = _PRESENCE.get(session_id)
    if not per:
        return True
    return any(
        bool(st["visible"]) and (_t.time() - st["ts"]) <= within_sec
        for st in per.values()
    )


def mobile_active(session_id: str, within_sec: float = 45.0) -> bool:
    """手机端是不是正开着会话界面。开着就说明人在看手机，电脑端别再主动说了。

    手机没有"后台挂机"这回事：要么关着、要么切走了，所以这里不搞老客户端兼容，
    没报过就是不在线。
    """
    return _device_active(session_id, "mobile", within_sec)


def desktop_active(session_id: str, within_sec: float = 45.0) -> bool:
    """电脑端页面是否开着（用户要求：电脑端是主动对话的主场）。"""
    return _device_active(session_id, "desktop", within_sec)


def desktop_enabled() -> bool:
    """电脑端主动发言的手动总闸（手机端/电脑端都能关）。

    存在设置里而不是内存——手机端关掉后，电脑端刷新页面也还是关的。
    """
    try:
        from .. import settings_store
        return settings_store.get_bool("presence.desktop_enabled", True)
    except Exception:
        return True


class DesktopSwitchIn(BaseModel):
    enabled: bool = True


@router.get("/api/presence/desktop")
def get_desktop_switch() -> dict:
    return {"enabled": desktop_enabled()}


@router.post("/api/presence/desktop")
def set_desktop_switch(req: DesktopSwitchIn) -> dict:
    try:
        from .. import settings_store
        settings_store.set("presence.desktop_enabled", "1" if req.enabled else "0")
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('session.py.L133', _exc)
        return {"ok": False, "enabled": desktop_enabled(),
                "error": "保存电脑端主动发言开关失败"}
    return {"ok": True, "enabled": desktop_enabled()}


@router.get("/api/net/addresses")
def net_addresses(fresh: bool = False) -> dict:
    """手机能用的入口清单（局域网 / 虚拟内网 / 隧道）。

    局域网地址最稳：同一个 WiFi 下手机直接开 `http://<内网IP>:<port>`，
    不经过第三方隧道，也不会因为免费隧道换域名而失效。
    """
    import re
    import subprocess

    from ..config import config as cfg

    port = int(getattr(cfg, "server_port", 8600) or 8600)
    # 虚拟网卡上也有 172.x/10.x 地址，手机连不上，必须排掉
    SKIP = ("vethernet", "wsl", "virtualbox", "vmware", "loopback", "teredo",
            "bluetooth", "蓝牙", "isatap", "tap-", "tailscale", "zerotier", "easytier")
    lan: list[str] = []
    virtual: list[str] = []
    mesh: list[str] = []          # EasyTier / Tailscale 这类"地址固定"的虚拟内网
    try:
        out = subprocess.run(["ipconfig"], capture_output=True).stdout
        text = out.decode("mbcs", "ignore")
        if "IPv4" not in text and "IP Address" not in text:      # 非中文系统
            text = out.decode("utf-8", "ignore")
        name = ""
        for raw in text.splitlines():
            line = raw.rstrip()
            if not line.strip():
                continue
            head = line.rstrip()
            # 网卡名那一行形如「以太网适配器 vEthernet (WSL):」——以冒号结尾且只有一个冒号
            low_head = head.lower()
            if ("adapter" in low_head or "适配器" in head) and head.endswith(":"):
                name = head[:-1].strip()
                continue
            m = re.search(r"(?:IPv4|IP Address)[^:]*:\s*([0-9]+\.[0-9]+\.[0-9]+\.[0-9]+)", line, re.I)
            if not m:
                continue
            ip = m.group(1)
            if ip.startswith("127."):
                continue
            low = name.lower()
            is_virtual = any(k in low for k in SKIP)
            parts = ip.split(".")
            private = (parts[0] == "192" and parts[1] == "168") or parts[0] == "10" \
                or (parts[0] == "172" and 16 <= int(parts[1]) <= 31)
            if is_virtual:
                virtual.append(f"http://{ip}:{port}")
                # 组网工具给的地址是固定的，最适合当"永久地址"
                if any(k in low for k in ("easytier", "tailscale", "zerotier")):
                    mesh.append(f"http://{ip}:{port}")
            elif private:
                lan.append(f"http://{ip}:{port}")
            else:
                virtual.append(f"http://{ip}:{port}")
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('session.py.L194', _exc)

    tunnel = ""
    try:
        from ..tools import tunnel as tunnel_mod

        tunnel = str(tunnel_mod.current_url(fresh=fresh) or "")
    except Exception:
        tunnel = ""

    # 永久地址：组网 > 局域网 > 隧道
    if mesh:
        permanent, kind = mesh[0], "mesh"
    elif lan:
        permanent, kind = lan[0], "lan"
    elif tunnel:
        permanent, kind = tunnel, "tunnel"
    else:
        permanent, kind = "", ""

    return {
        "port": port,
        "lan": lan,
        "virtual": virtual,
        "mesh": mesh,
        "tunnel": tunnel,
        "permanent": permanent,
        "permanent_kind": kind,
        "bind": str(getattr(cfg, "server_host", "") or ""),
        "hint": "同一个 WiFi 下用局域网地址最稳；出门再用隧道或组网工具。",
    }


@router.get("/api/presence/action")
def presence_action(expr: str = "", tag: str = "", speaking: bool = False):
    """它现在该摆哪个动作（受控动作表，纯查表、零模型）。

    前端没素材时只会画 idle；有素材就能按 id 找帧。
    """
    from ..tasks import action as _action
    try:
        last = None
        conn = db.get_conn()
        row = conn.execute(
            "SELECT MAX(time) FROM messages WHERE status='normal'"
        ).fetchone()
        if row and row[0]:
            last = float(row[0]) / 1000.0
        # K645：与 /api/pet/action 对齐——出行期间按 travel 状态走状态→动作映射
        try:
            from ..memory import activity as _act
            _c = _act.current("")
            if _c.get("kind") == "travel" and not speaking:
                info = {"id": "travel",
                        "name": _c.get("label") or _action.ACTIONS.get("travel", "出门半天"),
                        "why": "出门在外，还没回来"}
            else:
                info = _action.decide(expr=expr, tag=tag, speaking=speaking, last_chat_ts=last)
        except Exception:  # noqa: BLE001 - 行为日志读不到就退回纯函数
            info = _action.decide(expr=expr, tag=tag, speaking=speaking, last_chat_ts=last)
        try:
            from ..core import reaction_map as _rm
            info = _rm.apply_to_decision(info)
            _rm.record_trigger(str(info.get("state") or ""), str(info.get("id") or ""))
        except Exception:
            pass
        return info
    except Exception as e:  # noqa: BLE001
        _log_exc("api/session.py.presence_action", e)
        return {"id": "idle", "name": "待机", "why": "查表失败，退回待机"}
