"""K673 说话机制研究落地：v4 工法块（关系/场景/情绪优先、字数不作质量指标）测试。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("APPDATA", tempfile.mkdtemp(prefix="k673_test_"))
os.environ.setdefault("DESKPET_DEV", "1")

from app.llm import prompt as prompt_mod  # noqa: E402
from app.persona import dialogue_craft as dc  # noqa: E402

RESULTS = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append({"name": name, "ok": bool(ok), "detail": detail})
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))


def main() -> int:
    from app import settings_store

    blk = dc.block()
    check("v4 块长仍在 1200~1350 字（仅提示词预算）", 1200 <= len(blk) <= 1350, str(len(blk)))
    check("先看关系/场景/情绪，稳定特征只是轻底色",
          "先看关系、场景和情绪" in blk and "性别、年龄、性格只是轻底色" in blk and "别演刻板印象" in blk)
    check("明确不按字数打分（短不等于有力，长也不等于用心）",
          "不按字数打分" in blk and "短不等于有力，长也不等于用心" in blk)
    check("保留 v3 核心（动作/具体/少追问/不写影评科普/万能收尾禁用）",
          all(k in blk for k in ("每句先有动作", "话是动作不是信息", "说具体的东西",
                                 "用陈述句收尾", "别写影评、别做科普", "我陪着你", "我懂你")))

    bad = dc.audit_reply("确实挺不容易的，你已经很努力了，我懂你。")
    check("客服/作文腔仍判不通过", (not bad["ok"]) and len(bad["canned"]) >= 3, str(bad))
    long_good = dc.audit_reply(
        "你刚才说没事的时候把手机扣桌上了。行，我不追问。"
        "但你要真想骂两句就骂，我听着，不急着给你出主意。"
        "今天到底哪件事最让你窝火？是会上那句，还是后来群里那段？"
        "你要是现在不想说，就先放着，等你想说了再讲，我记着这茬。"
        "不过先说好，别自己一个人扛到半夜，饭总得吃一口。"
        "楼下那家还开着的话，我陪你去坐会儿也行。我不催你，你慢慢说，真的别硬撑。"
    )
    check("有内容的长回复不因字数被一票否决，只标记超预算",
          long_good["ok"] and not long_good["canned"] and long_good["over_chat_budget"], str(long_good))
    empty = dc.audit_reply("")
    check("空回复判不通过", not empty["ok"] and empty["chars"] == 0, str(empty))

    orig_get = settings_store.get

    def fake_get(key, default=None):
        if key == "persona.style_mode":
            return "balanced"
        if key == "persona.speaking_rules":
            return ""
        if key == "bot_nickname":
            return "小桌"
        return orig_get(key, default)

    settings_store.get = fake_get
    try:
        p = prompt_mod.build_system_prompt()
    finally:
        settings_store.get = orig_get
    check("平衡模式含 v4 块一次且总长 ≤10000", p.count("【台词工法") == 1 and len(p) <= 10000, str(len(p)))

    passed = sum(1 for r in RESULTS if r["ok"])
    out = ROOT / "eval" / "autonomy" / "k673_dialogue_craft_v4.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"passed": passed, "total": len(RESULTS), "block_len": len(blk),
                               "prompt_len_balanced": len(p), "results": RESULTS},
                              ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nK673 dialogue craft v4: {passed}/{len(RESULTS)} PASS")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())