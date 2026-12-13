"""针对性测试：调教指令归档 + 主动消息推送。

用临时 APPDATA 隔离数据库，不碰真实数据。模型判断部分用 monkeypatch 桩替换，
只验证分流/去重/写入/留痕/推送 payload 的结构，不烧 key。
"""
from __future__ import annotations

import os
import sys
import tempfile

_TMP = tempfile.mkdtemp(prefix="deskpet-test-")
os.environ["APPDATA"] = _TMP
sys.path.insert(0, ".")

from app import db, settings_store
from app.memory import teaching

conn = db.get_conn()
passed = failed = 0


def check(name: str, ok: bool, note: str = "") -> None:
    global passed, failed
    if ok:
        passed += 1
    else:
        failed += 1
    print(f"  {'OK ' if ok else 'FAIL'} {name}{(' — ' + note) if note else ''}")


print("=== 调教指令预筛（looks_like_teaching）===")
check("约定语气进模型", teaching.looks_like_teaching("以后查到东西都主动报来源"))
check("记住句式进模型", teaching.looks_like_teaching("记住，回答别分点"))
check("叫我进模型", teaching.looks_like_teaching("以后叫我老大"))
check("普通陈述不进", not teaching.looks_like_teaching("我今天好累"))
check("提问不进", not teaching.looks_like_teaching("那部电影好看吗"))
check("越界要求不进", not teaching.looks_like_teaching("每轮都必须叫我，发誓不许停"))

print("=== 提炼+写入+去重（桩替换模型）===")
called = {"n": 0}


def fake_extract(messages):
    called["n"] += 1
    return '是：{"rule":"查到东西主动说明来源"}'


teaching._judge.__globals__  # noqa
# 直接换 client.extract_chat，_judge 里 from ..llm import client 后动态调用
from app.llm import client as _client
_orig_extract, _orig_probe = _client.extract_chat, _client.probe
_client.extract_chat = fake_extract
_client.probe = lambda *a, **k: True

r1 = teaching.ingest("以后查到东西都主动报来源", seq=1)
check("第一条并入", r1 == "查到东西主动说明来源", r1)
val = settings_store.get("persona.speaking_rules", "")
check("写进 speaking_rules", "查到东西主动说明来源" in val, val)

r2 = teaching.ingest("记住查到东西要主动报一下来源", seq=2)
check("同义判重跳过", r2 == "", r2)
val2 = settings_store.get("persona.speaking_rules", "")
check("判重不重复写", val2 == val, val2)

# 用户手写内容不能被覆盖
settings_store.set("persona.speaking_rules", "我自己写的规矩A；" + val)
def fake_extract2(messages):
    return '是：{"rule":"回短一点别啰嗦"}'
_client.extract_chat = fake_extract2
r3 = teaching.ingest("以后回答简短点", seq=3)
val3 = settings_store.get("persona.speaking_rules", "")
check("追加不覆盖手写", "我自己写的规矩A" in val3 and "回短一点别啰嗦" in val3, val3)

# 模型判"否"不写
_client.extract_chat = lambda m: "否"
before = settings_store.get("persona.speaking_rules", "")
r4 = teaching.ingest("以后我想吃火锅了", seq=4)
after = settings_store.get("persona.speaking_rules", "")
check("判否不写", r4 == "" and after == before)

# 留痕
logs = teaching.recent()
check("留痕有记录", len(logs) >= 3, f"{len(logs)} 条")
check("留痕含判重跳过", any(x["applied"] == 0 for x in logs))

_client.extract_chat, _client.probe = _orig_extract, _orig_probe

print("=== 主动消息推送 payload ===")
# 只验证 _push_proactive 能构造出前端认得的 message 帧，不真正起 loop
import json
from app.tasks import proactive
captured = {}
import app.ws as ws
_orig_push = ws.push_message
ws.push_message = lambda sid, data: captured.update(data)
proactive._push_proactive("s1", {"seq": 7, "message_id": "m1", "time": 123}, "你好呀")
ws.push_message = _orig_push
check("推送 type=message", captured.get("type") == "message", json.dumps(captured, ensure_ascii=False))
check("推送 role=proactive", captured.get("role") == "proactive")
check("推送带 seq/content", captured.get("seq") == 7 and captured.get("content") == "你好呀")

print(f"\n结果：{passed} 通过 / {failed} 失败")
sys.exit(0 if failed == 0 else 1)
