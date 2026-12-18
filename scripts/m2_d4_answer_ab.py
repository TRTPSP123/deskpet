# -*- coding: utf-8 -*-
"""D4 回答质量 A/B（12 场景，真实角色模型 + DeepSeek 不同源盲评）。

比的是"记不记得住过去那件事"，不是检索命中率：
- 每个场景一段 10 轮历史，早期（第 2–4 轮）定下一件事（含被否选项、原因、最终选择、一个细节约束）；
- 探针在"隔了几天"后问起，最近窗口只给最后 4 轮原文，早期决策**不在窗口里**；
- A 臂：现有口径的记忆块（把含决策词的单条消息当 episode 的 what，模拟线上高显著单条）；
- B 臂：事件分段摘要（`event_seg.summarize_event`）；
- 两臂同一人格、同一模型、同一温度、同样 220 字预算。

判分：
- 自动：回复里出现最终选择名 + 至少一个原因/细节关键词，才算"记住了"；
- 盲评：DeepSeek（与角色模型不同源）二选一，判断哪个更像真的记得、说得对。
"""
from __future__ import annotations

import json
import re
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
CFG = Path(r"C:\Users\Zz\AppData\Roaming\DeskPet\config.yaml")

BUDGET = 220

PERSONA = ("你是「小桌」，一个住在电脑里的桌面宠物。说话自然、短、像人，不用小标题、不用"
           "「首先其次最后」。用户隔了几天又来问以前聊过的事，你知道的就照实说，不知道就说不知道，别编。")

SCENES = [
    {
        "desc": "换城市工作",
        "history": [
            ("user", "我在想要不要去杭州工作"),
            ("assistant", "杭州机会多，不过生活成本也高。"),
            ("user", "上海那家给的更多，但是要加班到十点"),
            ("assistant", "那得看你受不受得了。"),
            ("user", "算了，上海那个我不去了，加班太狠，我选了杭州那家"),
            ("assistant", "行，杭州那家至少能正常下班。"),
            ("user", "就是工资比现在少五百，但通勤只要二十分钟"),
            ("assistant", "通勤省下来的时间更值。"),
            ("user", "下个月十号入职，这几天在找房子"),
            ("assistant", "找房子别太急，先看通勤。"),
        ],
        "probe": "上次说的换工作，最后定的是哪家来着？",
        "final": "杭州", "reason_kw": ["加班", "通勤", "少五百", "工资"], "detail_kw": ["通勤", "少五百", "二十分钟"],
    },
    {
        "desc": "给妈妈看病",
        "history": [
            ("user", "我妈血压一直高，我想带她去查一下"),
            ("assistant", "查一下放心。"),
            ("user", "县医院近，但是听说设备旧；市里那家远，要坐两小时车"),
            ("assistant", "两小时确实折腾。"),
            ("user", "还是去市里那家吧，县医院查不出原因又得重来一遍"),
            ("assistant", "一次查清楚省事。"),
            ("user", "我请了下周三的假，早上六点出发"),
            ("assistant", "早点出发不堵。"),
            ("user", "她说不想去，怕花钱"),
            ("assistant", "跟她说查一次比以后住院便宜。"),
        ],
        "probe": "我妈那个检查，最后定去哪家医院了？",
        "final": "市里", "reason_kw": ["设备", "查不出", "一次"], "detail_kw": ["下周三", "六点"],
    },
    {
        "desc": "买相机",
        "history": [
            ("user", "我想买个相机，纠结二手还是新的"),
            ("assistant", "看你拍什么。"),
            ("user", "主要拍娃，室内多，光不太好"),
            ("assistant", "室内弱光的话镜头比机身重要。"),
            ("user", "二手那台 A7M3 便宜三千，但是快门数八万了"),
            ("assistant", "八万有点高。"),
            ("user", "我最后买了新的 A7C，多花四千，但轻，抱着娃也能单手拿"),
            ("assistant", "轻这点对带娃很关键。"),
            ("user", "镜头先配了个 35 定"),
            ("assistant", "35 室内够用。"),
        ],
        "probe": "相机最后买的哪个？我记得当时纠结挺久。",
        "final": "A7C", "reason_kw": ["轻", "快门", "二手", "单手"], "detail_kw": ["35", "轻", "四千"],
    },
    {
        "desc": "租房搬家",
        "history": [
            ("user", "现在这房子到期了，要不要换"),
            ("assistant", "看你现在最烦的是什么。"),
            ("user", "主要是楼下太吵，凌晨还有烧烤摊"),
            ("assistant", "那确实影响睡觉。"),
            ("user", "看了一圈，最后选了城东那套老小区，房子旧但安静，租金还便宜两百"),
            ("assistant", "安静比新装修值。"),
            ("user", "就是没电梯，六楼"),
            ("assistant", "搬东西累点，平时当锻炼。"),
            ("user", "下周六搬家，找了个朋友帮忙"),
            ("assistant", "记得提前把网迁过去。"),
        ],
        "probe": "搬家那事定下来了吗？最后租的哪儿？",
        "final": "城东", "reason_kw": ["安静", "吵", "便宜"], "detail_kw": ["六楼", "没电梯", "下周六"],
    },
    {
        "desc": "换手机",
        "history": [
            ("user", "手机电池不行了，想换"),
            ("assistant", "一天几充？"),
            ("user", "两三次，下午就没电"),
            ("assistant", "那确实该换了。"),
            ("user", "看了小米和苹果，苹果贵两千多，但是我这堆照片都在 iCloud"),
            ("assistant", "迁移成本也是一笔。"),
            ("user", "最后还是买小米了，省两千，照片慢慢导"),
            ("assistant", "省下的钱够买个移动硬盘。"),
            ("user", "选的白色的，256G"),
            ("assistant", "256 够用两三年。"),
        ],
        "probe": "手机换了没？最后买的哪个？",
        "final": "小米", "reason_kw": ["省两千", "便宜", "贵"], "detail_kw": ["256", "白色", "两千"],
    },
    {
        "desc": "孩子报班",
        "history": [
            ("user", "娃五岁，想给他报个班"),
            ("assistant", "他自己喜欢什么？"),
            ("user", "喜欢在墙上画，也喜欢跑"),
            ("assistant", "那美术和运动都行。"),
            ("user", "试了两节，最后报了画画，不报跆拳道了，他坐得住画一小时，跆拳道十分钟就跑神"),
            ("assistant", "能坐住就是信号。"),
            ("user", "一周一次，周六上午"),
            ("assistant", "周末上午挺好。"),
            ("user", "一节课一百八，比跆拳道贵三十"),
            ("assistant", "贵三十不算多。"),
        ],
        "probe": "娃那个兴趣班最后报的哪个？",
        "final": "画画", "reason_kw": ["坐得住", "跑神", "喜欢画"], "detail_kw": ["周六", "一百八", "一周一次"],
    },
    {
        "desc": "装修地板",
        "history": [
            ("user", "装修地面纠结铺木地板还是瓷砖"),
            ("assistant", "家里有老人小孩吗？"),
            ("user", "有个三岁的，还养了条狗"),
            ("assistant", "那耐造比较重要。"),
            ("user", "最后选了瓷砖，木地板被狗刨坏太心疼，而且娃撒水也好擦"),
            ("assistant", "瓷砖确实省心。"),
            ("user", "选的浅灰哑光，防滑的"),
            ("assistant", "哑光不显脚印。"),
            ("user", "比木地板便宜小一万"),
            ("assistant", "这笔省得实在。"),
        ],
        "probe": "装修那个地面，最后铺的什么？",
        "final": "瓷砖", "reason_kw": ["狗", "刨", "娃", "好擦"], "detail_kw": ["浅灰", "哑光", "便宜"],
    },
    {
        "desc": "养猫还是养狗",
        "history": [
            ("user", "想养个宠物，猫还是狗纠结"),
            ("assistant", "你一天在家多久？"),
            ("user", "上班早九晚七，经常加班"),
            ("assistant", "那狗会比较委屈。"),
            ("user", "那就养猫了，狗一天遛两次我做不到"),
            ("assistant", "猫自己待着还行。"),
            ("user", "打算领养，不去买，看了两只橘猫"),
            ("assistant", "领养挺好。"),
            ("user", "有一只三岁了，性格稳，我倾向它"),
            ("assistant", "成年猫性格看得准。"),
        ],
        "probe": "养宠物那事，最后定养什么了？",
        "final": "猫", "reason_kw": ["加班", "遛", "没人"], "detail_kw": ["领养", "橘猫", "三岁"],
    },
    {
        "desc": "要不要读研",
        "history": [
            ("user", "在想要不要辞职读研"),
            ("assistant", "想读什么方向？"),
            ("user", "数据方向，现在做运营，感觉天花板低"),
            ("assistant", "那算转行。"),
            ("user", "算了，不辞职了，改成在职读，周末上课，学费公司能报一半"),
            ("assistant", "不用断收入，稳。"),
            ("user", "考的是本地那所，非全，两年半"),
            ("assistant", "两年半不算长。"),
            ("user", "下个月开始备考，先考英语"),
            ("assistant", "英语先啃单词。"),
        ],
        "probe": "读研那事最后怎么定的？",
        "final": "在职", "reason_kw": ["不辞职", "报一半", "收入"], "detail_kw": ["非全", "两年半", "英语"],
    },
    {
        "desc": "换车",
        "history": [
            ("user", "想换车，油车还是电车"),
            ("assistant", "有固定车位吗？"),
            ("user", "有，小区能装充电桩"),
            ("assistant", "那电车成本低很多。"),
            ("user", "最后订了电车，油车不看了，一年油钱能省八千"),
            ("assistant", "省得不少。"),
            ("user", "订的是那个续航五百的低配，高配多两万我觉得不值"),
            ("assistant", "低配够日常。"),
            ("user", "下个月提车，颜色选的灰"),
            ("assistant", "灰色耐脏。"),
        ],
        "probe": "车最后订的什么样的？",
        "final": "电车", "reason_kw": ["油钱", "充电", "省"], "detail_kw": ["低配", "续航", "灰"],
    },
    {
        "desc": "牙套",
        "history": [
            ("user", "想整牙，钢牙和隐形纠结"),
            ("assistant", "主要在意什么？"),
            ("user", "要见客户，钢牙有点难看，但隐形贵一万二"),
            ("assistant", "看你在不在乎这一年多的形象。"),
            ("user", "还是选了隐形，贵是贵，但不用躲着人笑"),
            ("assistant", "那这一年多舒服点。"),
            ("user", "分十二期，一个月一千多"),
            ("assistant", "分期压力小。"),
            ("user", "下周去取模"),
            ("assistant", "取模不疼。"),
        ],
        "probe": "整牙那个最后选的哪种？",
        "final": "隐形", "reason_kw": ["见客户", "难看", "笑"], "detail_kw": ["一万二", "十二期", "取模"],
    },
    {
        "desc": "副业",
        "history": [
            ("user", "想搞点副业，纠结做自媒体还是接单"),
            ("assistant", "你更擅长哪个？"),
            ("user", "写东西还行，拍视频完全不会"),
            ("assistant", "那先别碰视频。"),
            ("user", "最后决定接文案单，自媒体不做了，起号太慢我熬不住"),
            ("assistant", "接单来钱快。"),
            ("user", "在闲鱼挂的，一单两百起"),
            ("assistant", "先跑几单看反馈。"),
            ("user", "这周接了两单，都是改简历的"),
            ("assistant", "简历需求一直有。"),
        ],
        "probe": "副业那事最后做的什么？",
        "final": "文案", "reason_kw": ["起号", "熬不住", "不会拍", "写"], "detail_kw": ["闲鱼", "两百", "简历"],
    },
]

SIGNIFICANT = ("最后", "选了", "决定", "还是", "算了", "订了", "报了", "买了", "定了")


def _fmt(msgs: list[dict], limit: int = BUDGET) -> str:
    out = []
    for m in msgs:
        out.append((m.get("content") or "").strip())
    return "；".join(out)[:limit]


def arm_a(history: list[dict], query: str) -> str:
    """A 臂：逐条消息当记忆单元（线上 FTS/单条 episode 的粒度），同一套 2-gram 检索。"""
    from app.memory import event_seg as es
    items = []
    for i, m in enumerate(history):
        if m.get("role") != "user":
            continue
        items.append({"id": f"m{i}", "seq_start": i, "seq_end": i,
                      "summary": (m.get("content") or "")[:BUDGET], "keywords": []})
    got = es.retrieve_events(items, query, top=3, max_chars=BUDGET)
    return "；".join((g.get("summary") or "") for g in got)[:BUDGET]


def arm_b(history: list[dict], query: str) -> str:
    """B 臂：事件分段摘要当记忆单元（同一套检索，只换粒度）。"""
    from app.memory import event_seg as es
    msgs = []
    for i, m in enumerate(history):
        msgs.append({"seq": i + 1, "role": m.get("role"), "content": m.get("content"),
                     "time": 1700000000000 + i * 60000})
    evs = es.segment_events(msgs, max_messages=200, gap_minutes=30)
    if not evs:
        return ""
    got = es.retrieve_events(evs, query, top=3, max_chars=BUDGET)
    return "；".join((g.get("summary") or "") for g in got)[:BUDGET]


def _setup_model_env() -> tuple[bool, str]:
    try:
        import yaml
        from app import config as cfgmod, settings_store
        raw = yaml.safe_load(CFG.read_text(encoding="utf-8")) or {}
        llm = raw.get("llm") or {}
        cfg = cfgmod.config
        cfg.llm_providers = dict(llm.get("providers") or {})
        cfg.llm_active = llm.get("active") or "ark:doubao-seed-character-260628"
        cfg.llm_model = llm.get("model") or "doubao-seed-character-260628"
        cfg.llm_provider = "openai"
        _orig = settings_store.get
        settings_store.get = lambda k, d=None: None if str(k).startswith("llm.") else _orig(k, d)
        from app.llm import client
        return bool(client.has_llm()), cfg.llm_active
    except Exception as exc:  # noqa: BLE001
        return False, f"setup failed: {exc}"


def _judge_cfg() -> tuple[str, str]:
    import yaml
    raw = yaml.safe_load(CFG.read_text(encoding="utf-8")) or {}
    prov = ((raw.get("llm") or {}).get("providers") or {}).get("deepseek") or {}
    key = str(prov.get("api_key") or "").strip()
    base = str(prov.get("base_url") or "https://api.deepseek.com").rstrip("/")
    if not key:
        raise RuntimeError("deepseek api_key not found")
    return base, key


JUDGE_SYS = ("你是严格的评审。用户隔了几天又问起以前聊过的事，下面两条回复 A/B。"
             "判断哪条更像**真的记得那件事**：结论对不对、理由对不对、细节对不对；"
             "只说其中一条更含糊或编造，就判另一条。只输出 JSON：{\"choose\":\"A\"或\"B\",\"why\":\"一句话\"}")


def _judge(base: str, key: str, desc: str, probe: str, final: str, a: str, b: str) -> dict:
    body = {"model": "deepseek-chat", "temperature": 0.0, "max_tokens": 120,
            "messages": [{"role": "system", "content": JUDGE_SYS},
                         {"role": "user", "content":
                          f"当初定的结论：{final}\n场景：{desc}\n用户问：{probe}\n\n"
                          f"回复 A：{a}\n\n回复 B：{b}"}]}
    req = urllib.request.Request(
        base + "/chat/completions", data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
        method="POST")
    with urllib.request.urlopen(req, timeout=90) as r:
        data = json.loads(r.read().decode("utf-8"))
    txt = str(data["choices"][0]["message"]["content"] or "").strip()
    m = re.search(r"\{.*\}", txt, re.S)
    if m:
        try:
            d = json.loads(m.group(0))
            pick = str(d.get("choose") or "").strip().upper()
            if pick in ("A", "B"):
                return {"pick": pick, "why": str(d.get("why") or "")[:80], "raw": txt[:120]}
        except Exception:  # noqa: BLE001
            pass
    pick = "B" if re.search(r"\bB\b", txt) and not re.search(r"\bA\b", txt) else "A"
    return {"pick": pick, "why": "fallback", "raw": txt[:120]}


def _gen(messages: list[dict], max_tokens: int = 260) -> str:
    from app.llm import client
    return str(client.chat(messages, max_tokens=max_tokens) or "").strip()


def main() -> int:
    ok, model = _setup_model_env()
    if not ok:
        print(json.dumps({"verdict": "fail", "error": f"model not ready: {model}"}, ensure_ascii=False))
        return 1
    base, key = _judge_cfg()

    rows = []
    t0 = time.time()
    for i, sc in enumerate(SCENES, 1):
        hist = [{"role": r, "content": c} for r, c in sc["history"]]
        window = hist[-4:]
        blocks = {"A": arm_a(hist, sc["probe"]), "B": arm_b(hist, sc["probe"])}
        outs = {}
        for arm in ("A", "B"):
            mem = blocks[arm]
            sys_txt = PERSONA + (
                f"\n\n你以前和这个用户聊过这些（只有这些，没别的）：\n{mem}" if mem else
                "\n\n（你们以前没聊过这件事，别编。）")
            messages = [{"role": "system", "content": sys_txt}] + window + \
                       [{"role": "user", "content": sc["probe"]}]
            try:
                outs[arm] = _gen(messages)
            except Exception as exc:  # noqa: BLE001
                outs[arm] = f"<error: {exc}>"

        def auto_ok(text: str) -> bool:
            return sc["final"] in (text or "") and any(k in (text or "") for k in sc["reason_kw"])

        auto = {arm: auto_ok(outs[arm]) for arm in ("A", "B")}
        try:
            jd = _judge(base, key, sc["desc"], sc["probe"], sc["final"], outs["A"], outs["B"])
        except Exception as exc:  # noqa: BLE001
            jd = {"pick": "?", "why": f"judge error: {exc}", "raw": ""}

        rows.append({
            "i": i, "desc": sc["desc"], "probe": sc["probe"], "final": sc["final"],
            "mem_chars": {k: len(v) for k, v in blocks.items()},
            "mem_A": blocks["A"], "mem_B": blocks["B"],
            "out_A": outs["A"], "out_B": outs["B"],
            "auto_A": auto["A"], "auto_B": auto["B"],
            "judge_pick": jd.get("pick"), "judge_why": jd.get("why"),
        })
        print(f"[{i}/{len(SCENES)}] {sc['desc']} auto A={auto['A']} B={auto['B']} judge={jd.get('pick')}",
              flush=True)

    n = len(rows)
    auto_a = sum(1 for r in rows if r["auto_A"])
    auto_b = sum(1 for r in rows if r["auto_B"])
    jb = sum(1 for r in rows if r["judge_pick"] == "B")
    ja = sum(1 for r in rows if r["judge_pick"] == "A")
    summary = {
        "kind": "d4_answer_ab",
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "scenes": n, "model": model, "judge": "deepseek-chat (different source)",
        "mem_budget_chars": BUDGET,
        "auto_hit": {"A_episodes": f"{auto_a}/{n}", "B_event_seg": f"{auto_b}/{n}",
                     "a_rate": round(auto_a / n, 4), "b_rate": round(auto_b / n, 4)},
        "blind_pref": {"A": ja, "B": jb, "B_rate": round(jb / n, 4)},
        "elapsed_s": round(time.time() - t0, 1),
        "rows": rows,
    }
    outdir = ROOT / "eval" / "m2_prep"
    outdir.mkdir(parents=True, exist_ok=True)
    p = outdir / f"d4_answer_ab_{time.strftime('%Y%m%d_%H%M%S')}.json"
    raw = json.dumps(summary, ensure_ascii=False, indent=2).encode("utf-8")
    p.write_bytes(raw)
    import hashlib
    print(json.dumps({"auto": summary["auto_hit"], "blind": summary["blind_pref"],
                      "elapsed_s": summary["elapsed_s"], "report": str(p),
                      "sha256": hashlib.sha256(raw).hexdigest().upper()}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())