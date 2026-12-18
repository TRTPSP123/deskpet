# -*- coding: utf-8 -*-
"""D4 诊断扩到 45 场景（K264）：把 K263 的 30 场景配对结论做实到 p<0.05。

口径完全沿用 K263：
- A 臂（v4）= 逐条用户消息当记忆单元（线上 FTS 粒度）
- B 臂（v3）= 事件分段摘要 + 命中句（K263 三处修复后的检索）
两臂同一人格、同一窗口（最近 4 轮）、同一 220 字预算、同一模型同一温度。

本轮只新增 31-45 这 15 个场景（场景自然撰写，不为偏向任何一臂调参），
跑完与 K263 已落盘的 30 条按 i 合并成 45 条配对，重算 McNemar。

用法：
  python scripts/m2_d4_diag45.py --variant v4 --offset 30 --limit 15
  python scripts/m2_d4_diag45.py --variant v3 --offset 30 --limit 15
  python scripts/m2_d4_diag45.py --merge <v3 三个 part> <v4 三个 part> <本轮 v3> <本轮 v4>
"""
from __future__ import annotations

import hashlib
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from m2_d4_answer_ab30 import SCENES, _auto, _setup_model_env  # noqa: E402
from m2_d4_diag import build_messages  # noqa: E402

OUTDIR = ROOT / "eval" / "m2_prep"

# 31-45：15 个新场景。领域尽量分散（婚礼/家电/健康/育儿/乐器/减重/出行/长辈/发型/健身/搬家/宠物/清洁/影音）
EXTRA = [
    {"desc": "婚礼形式",
     "history": [("user", "在纠结婚礼是酒店办还是旅行结婚"), ("assistant", "两边家里什么意见？"),
                 ("user", "我妈想办，说亲戚都等着喝喜酒；他爸妈无所谓"), ("assistant", "那压力主要在你妈这边。"),
                 ("user", "算了不办酒店了，一桌三千八，二十桌就是七万多，我们改成旅行结婚，省下的钱付首付"),
                 ("assistant", "这个算法实在。"),
                 ("user", "就去日本，十天，预算两万"), ("assistant", "两万够了。"),
                 ("user", "回来再请至亲吃个饭，五桌"), ("assistant", "这样两头都能交代。")],
     "probe": "婚礼最后怎么办的？", "final": "旅行结婚", "wrong": "酒店",
     "reason_kw": ["七万多", "首付", "三千八"], "detail_kw": ["日本", "十天", "两万", "五桌"]},
    {"desc": "洗烘套装",
     "history": [("user", "想买烘干机，纠结洗烘一体还是分开买"), ("assistant", "家里放得下两台吗？"),
                 ("user", "阳台能叠着放"), ("assistant", "那分开更耐用。"),
                 ("user", "最后买了分开的，一体机烘干容量小，洗一次要分两批"), ("assistant", "分开确实省事。"),
                 ("user", "洗衣机四千，烘干机三千五，比一体贵一千五"), ("assistant", "贵得值。"),
                 ("user", "热泵的，烘完衣服不皱"), ("assistant", "热泵不伤衣服。")],
     "probe": "洗烘那套最后怎么买的？", "final": "分开", "wrong": "一体",
     "reason_kw": ["容量", "两批", "叠"], "detail_kw": ["四千", "三千五", "一千五", "热泵"]},
    {"desc": "近视手术",
     "history": [("user", "想做近视手术，纠结全飞秒和半飞秒"), ("assistant", "度数多少？"),
                 ("user", "五百多，散光一百"), ("assistant", "都够条件。"),
                 ("user", "最后选了全飞秒，切口小，恢复快，贵四千"), ("assistant", "贵在恢复期短。"),
                 ("user", "半飞秒便宜但要休一周"), ("assistant", "你请不了那么久。"),
                 ("user", "约了下月初检查，术前要停戴隐形两周"), ("assistant", "别忘了停戴。")],
     "probe": "眼睛那个手术最后选的哪种？", "final": "全飞秒", "wrong": "半飞秒",
     "reason_kw": ["切口", "恢复", "一周"], "detail_kw": ["四千", "两周", "五百"]},
    {"desc": "幼儿园",
     "history": [("user", "娃明年上幼儿园，纠结公立还是私立"), ("assistant", "户口在这边吗？"),
                 ("user", "在，公立能报上，就是班大，一个班三十五个"), ("assistant", "那老师顾不过来。"),
                 ("user", "私立一个班二十个，一个月三千八，但离家远，要开车二十分钟"), ("assistant", "接送是大问题。"),
                 ("user", "最后还是报公立了，私立三年下来多十万，而且接送我真扛不住"), ("assistant", "那就公立加外面报班补。"),
                 ("user", "公立一个月八百，伙食另算"), ("assistant", "省下的钱够报好几个班。")],
     "probe": "娃的幼儿园最后定的哪家？", "final": "公立", "wrong": "私立",
     "reason_kw": ["十万", "接送", "三十五"], "detail_kw": ["八百", "三千八", "二十"]},
    {"desc": "学吉他",
     "history": [("user", "想学吉他，纠结自学还是报班"), ("assistant", "之前碰过吗？"),
                 ("user", "大学摸过，和弦按不响"), ("assistant", "那手型得有人纠。"),
                 ("user", "最后报班了，一对一，一节课两百，先上十节"), ("assistant", "十节能把基础打住。"),
                 ("user", "自学那套视频我看了三集就放下了"), ("assistant", "有人盯就不一样。"),
                 ("user", "琴买的是二手的雅马哈，一千二"), ("assistant", "二手入门够用。")],
     "probe": "吉他那个最后怎么学的？", "final": "报班", "wrong": "自学",
     "reason_kw": ["手型", "放下", "一对一"], "detail_kw": ["两百", "十节", "一千二"]},
    {"desc": "减重方式",
     "history": [("user", "想减十斤，纠结只节食还是加上运动"), ("assistant", "现在运动量多少？"),
                 ("user", "基本没有，坐一天"), ("assistant", "那光节食容易掉肌肉。"),
                 ("user", "最后定了跑步，每周三次，晚上也不吃主食了"), ("assistant", "这个能长期。"),
                 ("user", "只节食那版试过一周，饿得晚上睡不着"), ("assistant", "饿着睡确实难受。"),
                 ("user", "目标三个月，先减五斤"), ("assistant", "三个月五斤很稳。")],
     "probe": "减肥那个最后怎么定的？", "final": "跑步", "wrong": "节食",
     "reason_kw": ["掉肌肉", "睡不着", "饿"], "detail_kw": ["五斤", "三次", "三个月"]},
    {"desc": "换冰箱",
     "history": [("user", "换冰箱，纠结十字对开还是法式多门"), ("assistant", "厨房留的宽度多少？"),
                 ("user", "九十公分，刚好卡"), ("assistant", "那得量准。"),
                 ("user", "最后买了法式多门，十字那款宽九十五塞不进去"), ("assistant", "尺寸先卡死了选择。"),
                 ("user", "法式下面两个抽屉，冻饺子好拿"), ("assistant", "抽屉比隔板实用。"),
                 ("user", "五千二，比十字贵六百"), ("assistant", "六百买个放得下。")],
     "probe": "冰箱最后买的哪种？", "final": "法式", "wrong": "十字",
     "reason_kw": ["九十五", "塞不进", "抽屉"], "detail_kw": ["九十", "五千二", "六百"]},
    {"desc": "十一带娃出行",
     "history": [("user", "十一想带娃出去玩，纠结海边还是山里"), ("assistant", "娃多大？"),
                 ("user", "四岁，怕晒"), ("assistant", "那海边中午出不去。"),
                 ("user", "最后定了山里，找个民宿，有溪水能玩"), ("assistant", "山里凉快。"),
                 ("user", "海边那趟机票贵一倍，酒店也涨"), ("assistant", "十一海边确实贵。"),
                 ("user", "民宿一晚六百，订了三晚"), ("assistant", "三晚够放松。")],
     "probe": "十一那趟最后定的去哪？", "final": "山里", "wrong": "海边",
     "reason_kw": ["晒", "凉快", "贵一倍"], "detail_kw": ["六百", "三晚", "四岁"]},
    {"desc": "给爸换手机",
     "history": [("user", "我爸手机卡得不行，纠结买新的还是把我旧的给他"), ("assistant", "你旧的什么情况？"),
                 ("user", "电池七十八，也快不行了"), ("assistant", "那给了他也用不久。"),
                 ("user", "最后还是买新的了，一千六的红米，屏幕大，字能调大"), ("assistant", "老人用大屏合适。"),
                 ("user", "我旧的准备以旧换新，抵三百"), ("assistant", "抵三百也比闲着强。"),
                 ("user", "教了他一下午怎么视频通话"), ("assistant", "多教两遍就会。")],
     "probe": "你爸那个手机最后怎么弄的？", "final": "新的", "wrong": "旧的",
     "reason_kw": ["电池", "七十八", "字能调大", "卡"], "detail_kw": ["一千六", "三百", "红米"]},
    {"desc": "烫发",
     "history": [("user", "想弄头发，纠结烫大卷还是拉直"), ("assistant", "现在什么状态？"),
                 ("user", "自然卷，毛躁，一梳就炸"), ("assistant", "那拉直容易贴头皮。"),
                 ("user", "最后烫了大卷，发型师说能压住毛躁，看着还蓬"), ("assistant", "蓬一点显脸小。"),
                 ("user", "六百八，含护理"), ("assistant", "含护理不算贵。"),
                 ("user", "说三个月补一次卷"), ("assistant", "那还好。")],
     "probe": "头发最后弄的哪种？", "final": "烫", "wrong": "拉直",
     "reason_kw": ["毛躁", "贴头皮", "炸"], "detail_kw": ["六百八", "三个月", "护理"]},
    {"desc": "练瑜伽",
     "history": [("user", "想练瑜伽，纠结报班还是跟视频"), ("assistant", "你跟视频之前坚持了多久？"),
                 ("user", "两周，后来就躺床上刷手机了"), ("assistant", "那还是得去场地。"),
                 ("user", "最后报了班，一周三次，一个月四百八"), ("assistant", "有人带着不容易偷懒。"),
                 ("user", "视频那套其实动作也不对，腰疼了两天"), ("assistant", "动作错了容易伤。"),
                 ("user", "馆在小区门口，走路五分钟"), ("assistant", "近就能坚持。")],
     "probe": "瑜伽最后怎么练的？", "final": "报班", "wrong": "视频",
     "reason_kw": ["偷懒", "腰疼", "两周"], "detail_kw": ["四百八", "三次", "五分钟"]},
    {"desc": "搬家方式",
     "history": [("user", "下个月搬家，纠结找搬家公司还是叫朋友帮忙"), ("assistant", "东西多吗？"),
                 ("user", "一室一厅，但有个钢琴"), ("assistant", "钢琴朋友搬不了。"),
                 ("user", "最后找了搬家公司，八百，含钢琴"), ("assistant", "八百含钢琴挺值。"),
                 ("user", "本来想叫朋友，管顿饭也得五百，还欠人情"), ("assistant", "人情比钱贵。"),
                 ("user", "约的周六上午九点"), ("assistant", "早点搬凉快。")],
     "probe": "搬家最后怎么搬的？", "final": "搬家公司", "wrong": "朋友",
     "reason_kw": ["钢琴", "人情", "八百"], "detail_kw": ["八百", "九点", "周六"]},
    {"desc": "养狗品种",
     "history": [("user", "想养狗，纠结金毛还是柯基"), ("assistant", "住几楼？有电梯吗？"),
                 ("user", "六楼有电梯，但房子七十平"), ("assistant", "金毛在屋里转不开。"),
                 ("user", "最后定了柯基，金毛掉毛太狠，七十平一天扫三遍"), ("assistant", "掉毛这点很现实。"),
                 ("user", "柯基运动量大，每天得遛一小时"), ("assistant", "一小时当锻炼。"),
                 ("user", "打算下个月去犬舍看"), ("assistant", "别急着付定金。")],
     "probe": "狗最后定的哪个品种？", "final": "柯基", "wrong": "金毛",
     "reason_kw": ["掉毛", "七十平", "转不开"], "detail_kw": ["一小时", "六楼", "下个月"]},
    {"desc": "清洁电器",
     "history": [("user", "想买清洁电器，纠结扫地机器人还是洗地机"), ("assistant", "家里地面什么材质？"),
                 ("user", "客厅瓷砖，卧室木地板，有娃爱撒东西"), ("assistant", "撒汤撒饭机器人处理不了。"),
                 ("user", "最后买了洗地机，两千三，机器人那款退了，边角扫不到"), ("assistant", "湿垃圾还是得手推。"),
                 ("user", "洗地机重，但一遍就干净"), ("assistant", "重一点换来省事。"),
                 ("user", "每周充一次电就够"), ("assistant", "那挺省心。")],
     "probe": "清洁那个最后买的哪个？", "final": "洗地机", "wrong": "扫地机器人",
     "reason_kw": ["撒", "边角", "湿"], "detail_kw": ["两千三", "每周"]},
    {"desc": "客厅大屏",
     "history": [("user", "客厅想搞个大屏，纠结投影还是电视"), ("assistant", "白天看的多吗？"),
                 ("user", "白天基本不看，晚上关灯看剧"), ("assistant", "那投影够用。"),
                 ("user", "最后买了投影，七十五寸电视同价位只能买到六十寸"), ("assistant", "尺寸差得明显。"),
                 ("user", "三千二，配了个幕布四百"), ("assistant", "幕布别省。"),
                 ("user", "白天拉窗帘也能看，就是暗点"), ("assistant", "晚上才是主场。")],
     "probe": "客厅那个大屏最后买的什么？", "final": "投影", "wrong": "电视",
     "reason_kw": ["关灯", "尺寸", "六十"], "detail_kw": ["三千二", "四百", "七十五"]},
]

SCENES45 = SCENES + EXTRA


def main() -> int:
    args = sys.argv[1:]
    OUTDIR.mkdir(parents=True, exist_ok=True)

    if "--merge" in args:
        files = [p for p in args[args.index("--merge") + 1:] if p != "--merge"]
        A, B, src = {}, {}, {}
        for f in files:
            d = json.loads(Path(f).read_text(encoding="utf-8"))
            var = d.get("variant")
            key = "A" if var == "v4" else "B"
            for r in d.get("rows", []):
                (A if key == "A" else B)[r["i"]] = r["auto"]["final_ok"]
                src.setdefault(r["i"], {})[key] = Path(f).name
        idx = sorted(set(A) & set(B))
        only_b = [i for i in idx if B[i] and not A[i]]
        only_a = [i for i in idx if A[i] and not B[i]]
        m = len(only_a) + len(only_b)
        import math
        if m:
            k = min(len(only_a), len(only_b))
            p = min(1.0, 2 * sum(math.comb(m, i) for i in range(k + 1)) / 2 ** m)
        else:
            p = 1.0
        detail = [{"i": i, "desc": SCENES45[i - 1]["desc"] if i <= len(SCENES45) else "?",
                   "A": A[i], "B": B[i]} for i in idx]
        out = {
            "kind": "d4_diag45_v3_vs_v4",
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "scenes": len(idx),
            "coverage": {"A": f"{len(A)}", "B": f"{len(B)}", "paired": f"{len(idx)}"},
            "B_event_seg_fixed": {"final_ok": f"{sum(B.values())}/{len(idx)}",
                                  "rate": round(sum(B.values()) / len(idx), 4)},
            "A_per_message_samebatch": {"final_ok": f"{sum(A.values())}/{len(idx)}",
                                        "rate": round(sum(A.values()) / len(idx), 4)},
            "mcnemar": {"only_B": len(only_b), "only_A": len(only_a), "p": round(p, 4)},
            "new_15_only": {
                "A": f"{sum(1 for i in idx if i > 30 and A[i])}/{sum(1 for i in idx if i > 30)}",
                "B": f"{sum(1 for i in idx if i > 30 and B[i])}/{sum(1 for i in idx if i > 30)}",
            },
            "old_30_only": {
                "A": f"{sum(1 for i in idx if i <= 30 and A[i])}/{sum(1 for i in idx if i <= 30)}",
                "B": f"{sum(1 for i in idx if i <= 30 and B[i])}/{sum(1 for i in idx if i <= 30)}",
            },
            "detail": detail,
        }
        pth = OUTDIR / f"d4_diag45_v3_vs_v4_{time.strftime('%Y%m%d_%H%M%S')}.json"
        raw = json.dumps(out, ensure_ascii=False, indent=2).encode("utf-8")
        pth.write_bytes(raw)
        print(json.dumps({k: v for k, v in out.items() if k != "detail"}, ensure_ascii=False))
        print("report=" + str(pth))
        print("sha256=" + hashlib.sha256(raw).hexdigest().upper())
        return 0

    variant = args[args.index("--variant") + 1] if "--variant" in args else "v3"
    offset = int(args[args.index("--offset") + 1]) if "--offset" in args else 30
    limit = int(args[args.index("--limit") + 1]) if "--limit" in args else 15
    ok, model = _setup_model_env()
    if not ok:
        print(json.dumps({"verdict": "fail", "error": model}, ensure_ascii=False))
        return 1
    from app.llm import client

    scenes = SCENES45[offset: offset + limit]
    rows = []
    pth = OUTDIR / f"d4_diag45_{variant}_off{offset}_{time.strftime('%Y%m%d_%H%M%S')}.json"
    for i, sc in enumerate(scenes, offset + 1):
        hist_text = " ".join(c for _, c in sc["history"])
        messages = build_messages(variant, sc)
        try:
            out = str(client.chat(messages, max_tokens=260) or "").strip()
        except Exception as exc:  # noqa: BLE001
            out = f"<error: {exc}>"
        a = _auto(sc, hist_text, out)
        rows.append({"i": i, "desc": sc["desc"], "final": sc["final"],
                     "mem_chars": len(messages[0]["content"]), "out": out, "auto": a})
        fin = sum(1 for r in rows if r["auto"]["final_ok"])
        print(f"[{i}/45] {sc['desc']} final={a['final_ok']} wrong={a['wrong_claim']} "
              f"fab={a['fab']} | {fin}/{len(rows)}", flush=True)
        # 每轮落盘，避免中途断掉丢数据
        part = {"kind": f"d4_diag45_{variant}", "variant": variant, "model": model,
                "offset": offset, "limit": limit, "rows": rows}
        pth.write_bytes(json.dumps(part, ensure_ascii=False, indent=2).encode("utf-8"))

    n = len(rows)
    fin = sum(1 for r in rows if r["auto"]["final_ok"])
    print(json.dumps({"variant": variant, "final_ok": f"{fin}/{n}", "report": str(pth),
                      "sha256": hashlib.sha256(pth.read_bytes()).hexdigest().upper()},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())