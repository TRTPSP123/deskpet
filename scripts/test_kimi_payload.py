"""Kimi K 系列请求体适配单测：不能传 temperature 等被锁死的参数。

用户 2026-12-01 实测：填了月之暗面 Key 验证失败，元宝诊断是客户端默认传了
temperature=0，而 Kimi K 系列把 temperature 锁死为 1.0，传别的值直接 400。
本测试直接检查构造出来的 payload，不打真网络、不烧额度。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.llm.client import chat_payload, _kimi_fixed

ok = []


def check(name, cond, extra=""):
    ok.append(bool(cond))
    print(("PASS ✅ " if cond else "FAIL ❌ ") + name + (" | " + extra if extra else ""))


kimi = {"model": "kimi-k3.1-pro", "thinking": False}
ds = {"model": "deepseek-flash", "thinking": False}
msgs = [{"role": "user", "content": "ping"}]

p = chat_payload(kimi, msgs, max_tokens=1, temperature=0)
check("Kimi K 不传 temperature", "temperature" not in p, str(p))
check("Kimi K 不传 top_p / n / penalty", not any(k in p for k in ("top_p", "n", "presence_penalty", "frequency_penalty")))
check("Kimi K 思考额度给足（不塞 max_tokens=1）", p.get("max_tokens") == 128, str(p.get("max_tokens")))
check("识别 K 系列", _kimi_fixed("kimi-k2.6") and _kimi_fixed("kimi-k3"))

p2 = chat_payload(ds, msgs, max_tokens=1, temperature=0)
check("别家仍传 temperature", p2.get("temperature") == 0, str(p2))
check("别家 max_tokens 不受影响", p2.get("max_tokens") == 1)

p3 = chat_payload(kimi, msgs, max_tokens=64, temperature=0)
check("审核通道也不传温度", "temperature" not in p3)

p4 = chat_payload(kimi, msgs, max_tokens=512, temperature=0.8)
check("正式对话也不传温度", "temperature" not in p4)

print("\n合计: %d/%d 通过" % (sum(ok), len(ok)))
sys.exit(0 if all(ok) else 1)
