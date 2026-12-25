"""K672 台词二期：v3 工法块（动作/少解释/少追问/不写影评科普）与新增体检词测试。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("APPDATA", tempfile.mkdtemp(prefix="k672_test_"))
os.environ.setdefault("DESKPET_DEV", "1")

from app.llm import prompt as prompt_mod  # noqa: E402
from app.persona import dialogue_craft as dc  # noqa: E402

RESULTS = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append({"name": name, "ok": bool(ok), "detail": detail})
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))


def main() -> int:
    from app import settings_store

    orig_get = settings_store.get

    def fake_get(key, default=None):
        if key == "persona.style_mode":
            return "balanced"
        if key == "persona.speaking_rules":
            return ""
        if key == "bot_nickname":
            return "小桌"
        return orig_get(key, default)

    blk = dc.block()
    check("v3 块长 1200~1350 字", 1200 <= len(blk) <= 1350, str(len(blk)))
    check("新增动作观（每句先有动作 / 话是动作不是信息）",
          "每句先有动作" in blk and "话是动作不是信息" in blk)
    check("新增少解释规则（心理科普 / 万能收尾）",
          "心理科普" in blk and "我陪着你" in blk and "我懂你" in blk)
    check("新增聊电影/新闻别写影评科普", "别写影评、别做科普" in blk)
    check("新增少追问规则（陈述句收尾 / 别硬续你呢）",
          "用陈述句收尾" in blk and "别硬续「你呢？」" in blk)
    check("新增装没事示范（听出硬撑 / 不追问）",
          "听着像硬撑" in blk or "听着不像" in blk)

    bad = dc.audit_reply("我懂你，我陪着你，你已经很棒了，这其实不是一回事。")
    check("体检能抓到心理咨询腔/空泛鼓励/道理总结",
          {"心理咨询腔收尾", "空泛鼓励", "道理总结"}.issubset(set(bad["canned"])) and not bad["ok"], str(bad))
    good = dc.audit_reply("行，那就不追问。不过你这句「真的」，听着像是特意加了重音。")
    check("好回复体检通过（无客服腔）", good["ok"] and not good["canned"], str(good))

    settings_store.get = fake_get
    try:
        p = prompt_mod.build_system_prompt()
    finally:
        settings_store.get = orig_get
    check("平衡模式含 v3 块一次且总长 ≤10000", p.count("【台词工法") == 1 and len(p) <= 10000, str(len(p)))

    passed = sum(1 for r in RESULTS if r["ok"])
    out = ROOT / "eval" / "autonomy" / "k672_dialogue_craft_v3.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"passed": passed, "total": len(RESULTS), "block_len": len(blk),
                               "results": RESULTS}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nK672 dialogue craft v3: {passed}/{len(RESULTS)} PASS")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())