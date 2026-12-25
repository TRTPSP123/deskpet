"""K671 台词工法：提示词注入、长度预算、对比例子与体检函数测试。"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("APPDATA", tempfile.mkdtemp(prefix="k671_test_"))
os.environ.setdefault("DESKPET_DEV", "1")

from app.llm import prompt as prompt_mod  # noqa: E402
from app.persona import dialogue_craft as dc  # noqa: E402

RESULTS = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append({"name": name, "ok": bool(ok), "detail": detail})
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))


def main() -> int:
    class Patch:
        def __init__(self, **kw):
            self.kw = kw
            self.orig = None

        def __enter__(self):
            from app import settings_store
            self.mod = settings_store
            self.orig = settings_store.get
            kw = self.kw
            def fake_get(key, default=None):
                if key == "persona.style_mode":
                    return kw.get("mode", "balanced")
                if key == "persona.speaking_rules":
                    return kw.get("speaking", "")
                if key == "bot_nickname":
                    return kw.get("pet_name", "小桌")
                return default
            settings_store.get = fake_get
            return self

        def __exit__(self, *exc):
            self.mod.get = self.orig

    blk = dc.block()
    check("台词工法块长度 800~1300 字", 800 <= len(blk) <= 1300, str(len(blk)))
    check("六条工法编号齐全", all(f"{i}. " in blk for i in range(1, 7)))
    check("关键词：具体/短句/情绪/留半句/热梗/方言", all(k in blk for k in ("说具体的东西", "短句为主", "情绪别贴标签", "留半句", "网络热梗", "方言不硬加")))
    check("至少 4 组对比例子", dc.example_count() >= 4 and blk.count("别回「") >= 4)
    check("包含边界（不编事实/不装真人/不堆梗）", "不为了像台词就编事实或装真人" in blk and "不堆砌不复读" in blk)

    prompts = {}
    for mode in ("balanced", "witty", "silly", "spicy"):
        with Patch(mode=mode):
            p = prompt_mod.build_system_prompt()
        prompts[mode] = p
        check(f"{mode}: 提示词含台词工法且只出现一次", p.count("【台词工法") == 1 and blk in p)
        check(f"{mode}: 总提示词 {len(p)} 字 ≤ 10000", len(p) <= 10000, str(len(p)))

    # 顺序：用户自定义说话规矩永远在台词工法之后（优先级最高）
    with Patch(mode="balanced", speaking="句末加个『喵』。"):
        p_custom = prompt_mod.build_system_prompt()
    check("用户自定义规矩排在台词工法之后", p_custom.index("【说话风格·用户自定义】") > p_custom.index("【台词工法"))

    # 非平衡模式：角色自检 < 台词工法 < 用户自定义
    with Patch(mode="witty", speaking="别用感叹号。"):
        p_w = prompt_mod.build_system_prompt()
    check("俏皮模式顺序：角色自检 < 台词工法 < 用户自定义",
          p_w.index("【角色自检") < p_w.index("【台词工法") < p_w.index("【说话风格·用户自定义】"))

    # 体检函数：好例子不命中客服腔；坏例子能抓到
    good = dc.audit_reply("又骂了？他今天挑的哪根刺。先别顺着他的话想自己。")
    bad = dc.audit_reply("确实挺不容易的，别太往心里去，你已经很努力了。总的来说你开心最重要。")
    check("好例子体检通过（无客服腔，3 个短句）", good["ok"] and not good["canned"] and good["sentences"] == 3, str(good))
    check("坏例子命中多个客服/作文腔", (not bad["ok"]) and len(bad["canned"]) >= 3, str(bad))
    long_r = dc.audit_reply("啊" * 200)
    check("超长回复只标记超预算，不按字数一票否决", long_r["over_chat_budget"] and long_r["ok"], str(long_r))

    # 对照：去掉工法块后字数差 = 块长 + 2 个换行
    without = prompts["balanced"].replace("\n\n" + blk, "")
    check("平衡模式新增块确实来自台词工法", len(prompts["balanced"]) - len(without) == len(blk) + 2)

    passed = sum(1 for r in RESULTS if r["ok"])
    print(f"\nK671 dialogue craft: {passed}/{len(RESULTS)} PASS")
    import json
    out = ROOT / "eval" / "autonomy" / "k671_dialogue_craft.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"passed": passed, "total": len(RESULTS), "results": RESULTS}, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())