# -*- coding: utf-8 -*-
"""K690 专项验收（单元/静态部分）：
① 当前播放/观看媒体识别、资料查找、上下文注入；
② 专注入口合并后的静态约束与在场状态机；
③ 说话/随声波形灯光的源码/旧接口约束（真浏览器像素验收见 test_k690_browser.py）。

运行：python -X utf8 scripts/test_k690_media_light_focus.py
输出：eval/autonomy/k690_media_light_focus.json
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path
import unittest.mock as mock

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="dp-k690-unit-"))
os.environ["APPDATA"] = str(TMP / "appdata")
os.environ["DESKPET_DEV"] = "1"
os.environ.pop("DESKPET_LLM_API_KEY", None)
sys.path.insert(0, str(ROOT))

from app.config import config as app_cfg  # noqa: E402

app_cfg.data_dir = TMP / "appdata" / "data"
app_cfg.data_dir.mkdir(parents=True, exist_ok=True)
app_cfg.db_path = app_cfg.data_dir / "deskpet.db"
app_cfg.llm_api_key = ""
app_cfg.llm_base_url = ""
app_cfg.llm_providers = {}
app_cfg.llm_provider = "mock"
app_cfg.llm_active = ""

from app.core import media_context as mc  # noqa: E402
from app.tools import webinfo  # noqa: E402

RESULTS: list[dict] = []


def ck(name: str, cond, detail="") -> None:
    s = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False, default=str)
    RESULTS.append({"name": name, "ok": bool(cond), "detail": str(s)[:1400]})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(s)[:240] if detail != "" else ""), flush=True)


def _sm(items: list[dict]) -> dict:
    return {"available": bool(items), "primary": items[0] if items else {}, "items": items, "at": int(time.time() * 1000)}


MUSIC = {
    "kind": "music", "platform": "QQ音乐", "title": "同道", "artist": "李佳薇",
    "status": "playing", "source": "smtc", "foreground": False, "minimized": False, "app": "QQMusic.exe",
}
VIDEO = {
    "kind": "video", "platform": "爱奇艺", "title": "唐朝诡事录 · 第01集", "artist": "",
    "status": "foreground", "source": "window", "foreground": True, "minimized": False, "app": "QyClient.exe",
}


def _save_user(sid: str, text: str, mid: str) -> None:
    from app.memory import store
    if not store.session_exists(sid):
        store.create_session(sid)
    store.save_message(sid, "user", text, client_msg_id=mid)


def test_media_detect() -> None:
    ck("平台识别 QQMusic", mc._platform_for_app(r"C:\Program Files\Tencent\QQMusic\QQMusic.exe") == ("music", "QQ音乐"))
    ck("平台识别 爱奇艺 QyClient", mc._platform_for_app(r"C:\Program Files\IQIYI\QyClient.exe") == ("video", "爱奇艺"))
    ck("平台识别 腾讯视频 QQLive", mc._platform_for_app(r"D:\Tencent\QQLive\QQLive.exe") == ("video", "腾讯视频"))
    ck("平台识别 chrome 为浏览器", mc._platform_for_app(r"C:\Chrome\chrome.exe")[0] == "browser")

    r = mc.classify_window("qqmusic", "同道 - 李佳薇 - QQ音乐", foreground=True)
    ck("QQ音乐窗口解析 歌名/歌手/平台", r and r["title"] == "同道" and r["artist"] == "李佳薇" and r["platform"] == "QQ音乐" and r["status"] == "foreground", r)
    ck("QQ音乐「桌面歌词」泛化标题被过滤", mc.classify_window("qqmusic", "桌面歌词") is None)
    ck("QQ音乐只写平台名被过滤", mc.classify_window("qqmusic", "QQ音乐") is None)

    r2 = mc.classify_window("chrome", "庆余年第二季 第01集 - 腾讯视频 - Google Chrome", foreground=True)
    ck("Chrome 腾讯视频标签解析出片名/集数", r2 and r2["kind"] == "video" and r2["platform"] == "腾讯视频" and "庆余年第二季" in r2["title"] and "第01集" in r2["title"] and "腾讯视频" not in r2["title"] and "Chrome" not in r2["title"], r2)
    r3 = mc.classify_window("msedge", "庆余年 - 爱奇艺 - Microsoft Edge")
    ck("Edge 爱奇艺标签解析", r3 and r3["platform"] == "爱奇艺" and r3["title"] == "庆余年", r3)
    r4 = mc.classify_window("qyclient", "正在播放：唐朝诡事录-第01集-爱奇艺", foreground=True)
    ck("爱奇艺客户端无空格标题也解析出片名", r4 and r4["platform"] == "爱奇艺" and "唐朝诡事录" in r4["title"] and "第01集" in r4["title"] and "爱奇艺" not in r4["title"] and "正在播放" not in r4["title"], r4)
    r5 = mc.classify_window("qqlive", "《长相思》第12集 - 腾讯视频")
    ck("腾讯视频客户端解析出剧名", r5 and "长相思" in r5["title"] and "第12集" in r5["title"] and "腾讯视频" not in r5["title"], r5)

    ck("普通 Chrome 窗口不读标题", mc.classify_window("chrome", "DeepSeek - 探索未至之境 - Google Chrome") is None)
    ck("普通 Edge 新标签页不读", mc.classify_window("msedge", "新标签页 - Microsoft Edge") is None)
    ck("非媒体应用（记事本）带平台词也不读", mc.classify_window("notepad", "腾讯视频 - 某剧") is None)
    ck("普通浏览器标题里的「腾讯视频」才放行", mc.classify_window("chrome", "某剧 第01集 - 腾讯视频 - Google Chrome") is not None)

    # 同一首同时有 SMTC(playing) 和 QQ音乐前台窗口(paused/foreground)：合并保留 playing + 歌手 + 前台标记
    sm = {"has_session": True, "title": "同道", "artist": "李佳薇", "app": "QQMusic.exe", "status": "playing"}
    win = mc.classify_window("qqmusic", "同道 - 李佳薇 - QQ音乐", foreground=True)
    snap = mc.current_media(smtc=sm, windows=[win, dict(VIDEO)])
    it0 = snap["items"][0] if snap["items"] else {}
    same = [x for x in snap["items"] if x.get("title") == "同道"]
    ck("SMTC+窗口同曲去重只留 1 条", len(same) == 1 and len(snap["items"]) == 2, snap["items"])
    ck("去重后保留 playing 状态与歌手/前台", same and same[0]["status"] == "playing" and same[0]["artist"] == "李佳薇" and same[0].get("foreground") is True and same[0].get("window_seen") is True, same)
    ck("音乐 playing 排第一（音源优先）", it0.get("title") == "同道" and it0.get("kind") == "music", it0)
    ck("按问法选条目：听→音乐", mc._pick_for_query(snap["items"], "你有没有在听歌？").get("kind") == "music")
    ck("按问法选条目：看→视频", mc._pick_for_query(snap["items"], "我在看什么剧？").get("kind") == "video")

    # 暂停也仍知道在放什么
    sm_paused = dict(sm, status="paused")
    snap_p = mc.current_media(smtc=sm_paused, windows=[])
    blk = mc.snapshot_block(snap_p)
    ck("暂停态仍注入且标「已暂停」", "《同道》" in blk and "李佳薇" in blk and "已暂停" in blk, blk[:180])
    ck("提示块要求不得装不知道/不得反问", "不要说你不知道" in blk and "不要反问" in blk)
    ck("提示块说明有没有在听可如实回答但知道内容", "可以如实说没专门听" in blk and "知道" in blk)

    # 更早的 opened 状态、无标题/关闭的会话不进快照
    ck("无会话 SMTC 被忽略", mc._smtc_item({"has_session": False, "title": "x"}) is None)
    ck("关闭会话被忽略", mc._smtc_item({"has_session": True, "title": "x", "status": "closed"}) is None)
    opened = mc._smtc_item({"has_session": True, "title": "同道", "artist": "李佳薇", "app": "QQMusic.exe", "status": "opened"})
    ck("opened 会话可识别并标已打开", opened and opened["status"] == "opened" and "已打开" in mc._item_line(opened, 0), opened)

    # 没有媒体
    empty = mc.current_media(smtc={}, windows=[])
    ck("无媒体 available=False 且快照块为空", empty["available"] is False and mc.snapshot_block(empty) == "")

    # wants_lookup
    pos = ["我在听什么歌？", "你有没有在听", "一起听这首歌吧", "我在看什么剧", "这个综艺好看吗", "谁演的啊", "更新到第几集了"]
    neg = ["", "今天中午吃什么", "《同道》好听吗", "帮我写个周报", "桌宠圈最近有什么新鲜事"]
    bad_pos = [q for q in pos if not mc.wants_lookup(q)]
    bad_neg = [q for q in neg if mc.wants_lookup(q)]
    ck("wants_lookup 命中媒体问法", not bad_pos, bad_pos)
    ck("wants_lookup 不误触发/书名号让位", not bad_neg, bad_neg)


def test_lookup_and_prompt() -> None:
    mc._LOOKUP_CACHE.clear()
    # QQ 曲库解析（模拟网络）
    fake = {
        "data": {"song": {"list": [
            {"title": "同道 (15秒试听版片段)", "singer": [{"name": "别人"}], "interval": 15},
            {"title": "同道", "singer": [{"name": "李佳薇"}], "album": {"name": "兰香如故 影视剧原声带"}, "interval": 240, "subtitle": "《兰香如故》电视剧插曲"},
        ]}}
    }
    resp = mock.MagicMock()
    resp.__enter__.return_value.read.return_value = json.dumps(fake, ensure_ascii=False).encode("utf-8")
    with mock.patch("urllib.request.urlopen", return_value=resp):
        rows = mc._music_qq_meta("同道", "李佳薇")
    joined = "\n".join(rows)
    ck("QQ 曲库命中最匹配的同名同歌手曲目", "李佳薇" in joined and "兰香如故 影视剧原声带" in joined and "4:00" in joined and "电视剧插曲" in joined and "15秒" not in joined, rows)

    with mock.patch.object(mc, "_music_qq_meta", return_value=["- QQ音乐曲库：《同道》，歌手 李佳薇"]), \
         mock.patch.object(webinfo, "music_search", side_effect=AssertionError("qq ok should skip web")):
        blk, src = mc._lookup_music("同道", "李佳薇")
    ck("有 QQ 曲库结果时不走慢速全网搜", "李佳薇" in blk and src == "web:音乐", (blk, src))

    with mock.patch.object(mc, "_music_qq_meta", return_value=[]), \
         mock.patch.object(webinfo, "music_search", return_value=[{"title": "同道(李佳薇演唱的歌曲) - 百度百科", "snippet": "歌曲简介"}]):
        blk2, src2 = mc._lookup_music("冷门歌", "某人")
    ck("QQ 曲库无果时回退全网搜", "百度百科" in blk2 and "歌曲简介" in blk2 and src2 == "web:音乐", blk2)

    # 视频资料：豆瓣搜索 → 豆瓣讨论 → 网页搜索
    mc._LOOKUP_CACHE.clear()
    with mock.patch.object(webinfo, "douban_search", return_value=[{"title": "唐朝诡事录", "year": "2022", "meta": "中国大陆 / 悬疑 古装", "rating": 7.9}]):
        blk, src = mc._lookup_video("唐朝诡事录 · 第01集", "爱奇艺")
    ck("视频资料优先豆瓣条目并清洗集数", "唐朝诡事录" in blk and "7.9" in blk and "爱奇艺" in blk and "第01集" not in blk.split("《")[1].split("》")[0], blk)
    mc._LOOKUP_CACHE.clear()
    with mock.patch.object(webinfo, "douban_search", return_value=[]), \
         mock.patch.object(webinfo, "douban_talk", return_value=["这部剧到底谁是凶手"]), \
         mock.patch.object(webinfo, "search_web", side_effect=AssertionError("talk ok should skip web")):
        blk, src = mc._lookup_video("冷门短剧", "腾讯视频")
    ck("豆瓣无条目时回退豆瓣讨论", "豆瓣讨论" in blk and "谁是凶手" in blk and src == "web:豆瓣影视", blk)
    mc._LOOKUP_CACHE.clear()
    with mock.patch.object(webinfo, "douban_search", return_value=[]), \
         mock.patch.object(webinfo, "douban_talk", return_value=[]), \
         mock.patch.object(webinfo, "search_web", return_value=[{"title": "某剧 - 腾讯视频", "snippet": "主演某某，共 24 集"}]):
        blk, src = mc._lookup_video("某剧 第01集", "腾讯视频")
    ck("豆瓣都无果时回退网页搜索", "腾讯视频" in blk and "共 24 集" in blk and src == "web:豆瓣影视", blk)

    # 缓存：命中两次只查一次；过期后再查
    mc._LOOKUP_CACHE.clear()
    calls = {"n": 0}
    def _fake_lookup(it):
        calls["n"] += 1
        return ("【资料】《同道》", "web:音乐")
    with mock.patch.object(mc, "_lookup_music", side_effect=lambda t, a: (calls.__setitem__("n", calls["n"] + 1) or ("【资料】《同道》", "web:音乐"))):
        x1 = mc.lookup_media(MUSIC)
        x2 = mc.lookup_media(MUSIC)
    ck("资料查询带内存缓存（同一首只查一次）", calls["n"] == 1 and x1 == x2 and x1[1] == "web:音乐", calls)
    key = ("music", "同道", "李佳薇")
    mc._LOOKUP_CACHE[key] = (time.time() - 1, ("旧", "web:音乐"))
    with mock.patch.object(mc, "_lookup_music", side_effect=lambda t, a: (calls.__setitem__("n", calls["n"] + 1) or ("【新资料】", "web:音乐"))):
        x3 = mc.lookup_media(MUSIC)
    ck("缓存过期后重新查询", calls["n"] == 2 and x3[0] == "【新资料】", x3)
    mc._LOOKUP_CACHE.clear()

    # prompt_parts
    with mock.patch.object(mc, "current_media", return_value=_sm([])):
        ck("无媒体 prompt_parts 返回空", mc.prompt_parts("我在听什么歌") == ("", "", False))
    with mock.patch.object(mc, "current_media", return_value=_sm([MUSIC])), \
         mock.patch.object(mc, "lookup_media", side_effect=AssertionError("casual should not lookup")):
        blk, src, used = mc.prompt_parts("今天中午吃什么", allow_lookup=True)
    ck("普通聊天只注入媒体快照不查资料", "《同道》" in blk and src == "" and used is False, (src, used))
    with mock.patch.object(mc, "current_media", return_value=_sm([MUSIC])), \
         mock.patch.object(mc, "lookup_media", return_value=("【按他正在听的歌查到的公开资料】《同道》 — 李佳薇\n- QQ音乐曲库", "web:音乐")):
        blk, src, used = mc.prompt_parts("我在听什么歌？", allow_lookup=True)
    ck("问当前媒体时注入快照+资料并标记消费", "《同道》" in blk and "QQ音乐曲库" in blk and "不是你的记忆" in blk and src == "web:音乐" and used is True, (src, used))
    with mock.patch.object(mc, "current_media", return_value=_sm([MUSIC])), \
         mock.patch.object(mc, "lookup_media", side_effect=AssertionError("disabled should not lookup")):
        blk, src, used = mc.prompt_parts("我在听什么歌？", allow_lookup=False)
    ck("降级/热点轮不查资料但仍给快照", "《同道》" in blk and src == "" and used is False, (src, used))


def test_context_integration() -> None:
    from app.core import context as ctx_mod

    lookup_calls: list[str] = []
    def _fake_lookup(it):
        lookup_calls.append(it.get("title") or "")
        if it.get("kind") == "music":
            return ("【按他正在听的歌查到的公开资料】《同道》 — 李佳薇\n- QQ音乐曲库：《同道》，歌手 李佳薇", "web:音乐")
        return ("【按他正在看的剧/综艺查到的公开资料】《唐朝诡事录》\n- 《唐朝诡事录》 豆瓣评分 7.9", "web:豆瓣影视")

    # 1) 问听歌 → 注快照+资料，meta.source=web:音乐，普通联网搜索被跳过
    sid = "s-k690-ctx-music"
    _save_user(sid, "我在听什么歌？", "m-k690-1")
    meta: dict = {}
    with mock.patch.object(mc, "current_media", return_value=_sm([MUSIC, VIDEO])), \
         mock.patch.object(mc, "lookup_media", side_effect=_fake_lookup), \
         mock.patch.object(webinfo, "maybe_fetch", side_effect=AssertionError("media should skip generic webinfo")):
        msgs = ctx_mod.build_messages(sid, meta=meta)
    sys_txt = msgs[0]["content"] if msgs else ""
    ck("context 注入当前音乐快照", "[他现在电脑上正在放/看的媒体]" in sys_txt and "《同道》" in sys_txt and "QQ音乐" in sys_txt)
    ck("context 问听歌时注入歌曲资料", "按他正在听的歌查到的公开资料" in sys_txt and "兰香如故" not in sys_txt and "QQ音乐曲库" in sys_txt)
    ck("context meta.source=web:音乐 且只查一次音乐", meta.get("source") == "web:音乐" and lookup_calls == ["同道"], (meta.get("source"), lookup_calls))

    # 2) 问追剧 → 视频条目资料，meta.source=web:豆瓣影视
    sid2 = "s-k690-ctx-video"
    _save_user(sid2, "我在看什么剧？", "m-k690-2")
    meta2: dict = {}
    lookup_calls.clear()
    with mock.patch.object(mc, "current_media", return_value=_sm([MUSIC, VIDEO])), \
         mock.patch.object(mc, "lookup_media", side_effect=_fake_lookup), \
         mock.patch.object(webinfo, "maybe_fetch", side_effect=AssertionError("media should skip generic webinfo")):
        msgs2 = ctx_mod.build_messages(sid2, meta=meta2)
    sys2 = msgs2[0]["content"] if msgs2 else ""
    ck("context 问追剧时选视频条目查资料", "唐朝诡事录" in sys2 and "按他正在看的剧/综艺查到的公开资料" in sys2 and lookup_calls == ["唐朝诡事录 · 第01集"] and meta2.get("source") == "web:豆瓣影视", (lookup_calls, meta2.get("source")))

    # 3) 普通聊天：快照在、但不查资料、不标来源
    sid3 = "s-k690-ctx-casual"
    _save_user(sid3, "今天中午吃什么", "m-k690-3")
    meta3: dict = {}
    lookup_calls.clear()
    with mock.patch.object(mc, "current_media", return_value=_sm([MUSIC])), \
         mock.patch.object(mc, "lookup_media", side_effect=AssertionError("casual should not lookup")), \
         mock.patch.object(webinfo, "maybe_fetch", return_value=""):
        msgs3 = ctx_mod.build_messages(sid3, meta=meta3)
    sys3 = msgs3[0]["content"] if msgs3 else ""
    ck("context 普通聊天只带媒体快照不查资料不标来源", "《同道》" in sys3 and "公开资料" not in sys3 and not meta3.get("source"), meta3.get("source"))

    # 4) 无媒体时问听歌：不注入媒体块，回到普通联网检索路径（此处 mock 为空）
    sid4 = "s-k690-ctx-none"
    _save_user(sid4, "我在听什么歌？", "m-k690-4")
    meta4: dict = {}
    with mock.patch.object(mc, "current_media", return_value=_sm([])), \
         mock.patch.object(webinfo, "maybe_fetch", return_value="") as _wf:
        msgs4 = ctx_mod.build_messages(sid4, meta=meta4)
    sys4 = msgs4[0]["content"] if msgs4 else ""
    ck("context 无媒体时不注入媒体块", "[他现在电脑上正在放/看的媒体]" not in sys4 and not meta4.get("source") and _wf.call_count == 1, _wf.call_count)

    # 5) 降级轮：快照可带上，但不发资料查找
    sid5 = "s-k690-ctx-deg"
    _save_user(sid5, "我在听什么歌？", "m-k690-5")
    meta5: dict = {}
    with mock.patch.object(mc, "current_media", return_value=_sm([MUSIC])), \
         mock.patch.object(mc, "lookup_media", side_effect=AssertionError("degraded should not lookup")):
        msgs5 = ctx_mod.build_messages(sid5, degraded=True, meta=meta5)
    sys5 = msgs5[0]["content"] if msgs5 else ""
    ck("context 降级轮带快照但不查资料", "《同道》" in sys5 and "公开资料" not in sys5 and not meta5.get("source"), meta5.get("source"))


def test_focus_merge() -> None:
    shell = (ROOT / "web" / "shell.html").read_text(encoding="utf-8")
    focus = (ROOT / "web" / "focus.html").read_text(encoding="utf-8")
    ck("shell 删掉了独立「专注舱」按钮 navFocus", 'id="navFocus"' not in shell)
    ck("shell 删掉了旧 focusPanel 浮层", 'id="focusPanel"' not in shell and "focusPanel" not in shell)
    ck("shell 只保留一个「专注」顶栏按钮 navPomo", shell.count('id="navPomo"') == 1, shell.count('id="navPomo"'))
    ck("navPomo 标题/无障碍说明覆盖专注舱与陪你专注", "专注舱" in shell and "陪你专注" in shell and "番茄钟" in shell)
    ck("syncFocus 改读统一专注计时快照", "/api/focus/timer/snapshot" in shell and "FOCUS_ST.on" in shell)
    ck("startFocus/stopFocus 改走统一计时 API", "/api/focus/timer/start" in shell and "/api/focus/timer/end" in shell)
    ck("shell 不再直连旧 /api/focus/session", "/api/focus/session" not in shell)
    ck("focus.html 副标题含陪你专注", "陪你专注" in focus and "番茄钟循环" in focus)

    from app.tasks import presence_state as ps
    from app.api import features as feat
    from app.tasks import focus_timer as ft

    now_ms = int(time.time() * 1000)
    base_snap = {"ok": True, "status": "running", "phase": "focus", "left_sec": 1200, "planned_sec": 1500000, "server_now": now_ms}
    with mock.patch.object(feat, "focus_session_status", return_value={"on": False}), \
         mock.patch.object(ft, "timer_snapshot", return_value=base_snap), \
         mock.patch.object(feat, "manual_focus_on", return_value=True), \
         mock.patch.object(ps, "idle_seconds", return_value=1.0):
        s = ps.snapshot()
    ck("专注舱番茄钟进行中→在场 focus", s.get("state") == "focus" and "专注中" in (s.get("label") or "") and "还剩" in (s.get("label") or ""), {"state": s.get("state"), "label": s.get("label")})

    break_snap = dict(base_snap, phase="break")
    with mock.patch.object(feat, "focus_session_status", return_value={"on": False}), \
         mock.patch.object(ft, "timer_snapshot", return_value=break_snap), \
         mock.patch.object(feat, "manual_focus_on", return_value=True), \
         mock.patch.object(ps, "idle_seconds", return_value=1.0):
        s2 = ps.snapshot()
    ck("休息阶段不冒充专注", s2.get("state") != "focus", {"state": s2.get("state"), "label": s2.get("label")})

    paused_snap = dict(base_snap, status="paused")
    with mock.patch.object(feat, "focus_session_status", return_value={"on": False}), \
         mock.patch.object(ft, "timer_snapshot", return_value=paused_snap), \
         mock.patch.object(feat, "manual_focus_on", return_value=True), \
         mock.patch.object(ps, "idle_seconds", return_value=1.0):
        s3 = ps.snapshot()
    ck("计时暂停不算专注", s3.get("state") != "focus", {"state": s3.get("state")})

    # 旧的陪你专注 API 开启时仍兼容为 focus
    with mock.patch.object(feat, "focus_session_status", return_value={"on": True, "minutes": 25, "until": now_ms + 25 * 60 * 1000}), \
         mock.patch.object(ft, "timer_snapshot", return_value=dict(base_snap, status="paused")), \
         mock.patch.object(feat, "manual_focus_on", return_value=True), \
         mock.patch.object(ps, "idle_seconds", return_value=1.0):
        s4 = ps.snapshot()
    ck("旧 /api/focus/session 调用仍兼容 focus", s4.get("state") == "focus" and "专注中" in (s4.get("label") or ""), {"state": s4.get("state"), "label": s4.get("label")})


def test_light_source() -> None:
    shell = (ROOT / "web" / "shell.html").read_text(encoding="utf-8")
    need = ['id="voiceWave"', "paintVoiceWave", "_vwWobble", "#facebox.voicing #voiceWave", "drop-shadow", "waveCanvas", "litPixels"]
    miss = [x for x in need if x not in shell]
    ck("波形灯光实现齐备（canvas/绘制/光晕/调试）", not miss, miss)
    old = ['id="voiceHalo"', 'id="voiceRing"', 'id="voiceEdge"', "#facebox.voicing", "applyShellVoiceLight", "__shellVoiceLightDebug", "__shellVoiceLightSim", "__shellVoiceLightStop"]
    miss_old = [x for x in old if x not in shell]
    ck("旧灯光元素与调试接口全部保留", not miss_old, miss_old)
    ck("画布位置在 #facebox 内且不挡点击", '<canvas id="voiceWave"' in shell and "pointer-events: none" in shell)
    ck("旧灯光样式不再只有细边框（有强光晕阴影）", "calc(20px + var(--vl-b, 0) * 38px)" in shell and "calc(12px + var(--vl-b, 0) * 38px)" in shell)


def test_assistant_switch_phrases() -> None:
    """手机截图暴露的 AI 管家开关问法：能力问句不误拨开关，带任务能开并转发。"""
    from app.core import butler_commands as bc, pc_control
    orig = pc_control.assistant_enabled()
    try:
        pc_control.set_assistant_enabled(False)
        r = bc.handle("小明，你能帮我看一下，豆包在进行什么工作任务吗")
        ck("管家问句：豆包任务不再科普豆包是什么", r and "看不到" in r["reply"] and "打开 AI 管家" in r["reply"]
           and pc_control.assistant_enabled() is False, (r or {}).get("reply"))
        r = bc.handle("豆包就是 AI 大管家 你不是可以直接指挥大管家吗")
        ck("管家问句：解释 Hub 指挥与外部窗口边界", r and "Hub" in r["reply"] and "派活" in r["reply"]
           and "不同" not in r["reply"] and pc_control.assistant_enabled() is False, (r or {}).get("reply"))
        r = bc.handle("这个 AI 开关你也打不开吗")
        ck("管家问句：AI 开关打不开吗→能力+状态不拨开关", r and "关着" in r["reply"] and "打开 AI 管家" in r["reply"]
           and pc_control.assistant_enabled() is False, (r or {}).get("reply"))
        r = bc.handle("你能打开 AI 管家吗")
        ck("管家问句：你能打开吗不误开、不转发「吗」", r and r.get("action") == "assistant_status"
           and not r.get("forward_text") and pc_control.assistant_enabled() is False, r)
        r = bc.handle("你能帮我打开 AI 管家吗")
        ck("管家指令：帮我打开 AI 管家吗→代开且不转发「吗」", r and r.get("action") == "assistant_on"
           and not r.get("forward_text") and pc_control.assistant_enabled() is True, r)
        pc_control.set_assistant_enabled(False)
        r = bc.handle("打开你的 AI 管家，帮我整理周报")
        ck("管家指令：打开你的 AI 管家→剥掉「你的/帮我」", r and r.get("forward_text") == "整理周报"
           and pc_control.assistant_enabled() is True, r)
        pc_control.set_assistant_enabled(False)
        r = bc.handle("那你直接打开 AI 管家，让它开始做任务吧")
        ck("管家指令：开始做任务吧不当作具体任务转发", r and r.get("action") == "assistant_on"
           and not r.get("forward_text"), r)
        r = bc.handle("不要打开 AI 管家")
        ck("管家问句：不要打开不误开", r and pc_control.assistant_enabled() is True, r)
        pc_control.set_assistant_enabled(False)
        # 系统提示能力说明
        from app.core import context as ctx_mod
        b = ctx_mod._assistant_capability_block("豆包就是 AI 大管家 你不是可以直接指挥大管家吗")
        ck("context 注入 AI 管家能力说明", "Hub" in b and "豆包" in b and "别否认" in b and "关着" in b, b[:120])
        ck("普通聊天不注入 AI 管家说明", ctx_mod._assistant_capability_block("今天吃什么") == "")
    finally:
        pc_control.set_assistant_enabled(orig)


def main() -> None:
    test_media_detect()
    test_lookup_and_prompt()
    test_context_integration()
    test_focus_merge()
    test_light_source()
    test_assistant_switch_phrases()
    total = len(RESULTS)
    passed = sum(1 for r in RESULTS if r["ok"])
    out_path = ROOT / "eval" / "autonomy" / "k690_media_light_focus.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps({
        "feature": "K690 媒体上下文/资料注入 + 专注入口合并 + 波形灯光（单元/静态）",
        "total": total, "passed": passed, "failed": total - passed, "results": RESULTS,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nK690 unit/static: {passed}/{total} PASS", flush=True)
    if passed != total:
        sys.exit(1)


if __name__ == "__main__":
    main()