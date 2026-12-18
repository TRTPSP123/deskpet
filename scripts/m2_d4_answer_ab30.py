# -*- coding: utf-8 -*-
"""D4 回答质量 A/B · 30 场景（真实角色模型 + DeepSeek 结构化盲评）。

比"记不记得住过去那件事"，判据尽量做成机器可复核的：
- final_ok：回复里出现当初定下的那个选项；
- wrong_claim：回复只提被否掉的那个选项、没提最终选项（= 记错结论）；
- fab_num：回复里出现 history 全文都没出现过的数字（= 编造细节）。

两臂同一检索算法、同一 220 字预算、同一人格、同一模型、同一温度，
唯一变量是记忆单元粒度（A 逐条用户消息 / B 事件分段摘要 + 命中句）。

分批跑：`--offset 0 --limit 15`、`--offset 15 --limit 15`，再 `--merge` 汇总。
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
OUTDIR = ROOT / "eval" / "m2_prep"
BUDGET = 220

PERSONA = ("你是「小桌」，一个住在电脑里的桌面宠物。说话自然、短、像人，不用小标题、不用"
           "「首先其次最后」。用户隔了几天又来问以前聊过的事，你知道的就照实说，不知道就说不知道，别编。")

SCENES = [
    # 1-12：第一轮已用（保持原样，便于和历史对比）
    {"desc": "换城市工作",
     "history": [("user", "我在想要不要去杭州工作"), ("assistant", "杭州机会多，不过生活成本也高。"),
                 ("user", "上海那家给的更多，但是要加班到十点"), ("assistant", "那得看你受不受得了。"),
                 ("user", "算了，上海那个我不去了，加班太狠，我选了杭州那家"), ("assistant", "行，杭州那家至少能正常下班。"),
                 ("user", "就是工资比现在少五百，但通勤只要二十分钟"), ("assistant", "通勤省下来的时间更值。"),
                 ("user", "下个月十号入职，这几天在找房子"), ("assistant", "找房子别太急，先看通勤。")],
     "probe": "上次说的换工作，最后定的是哪家来着？", "final": "杭州", "wrong": "上海",
     "reason_kw": ["加班", "通勤", "少五百", "工资"], "detail_kw": ["通勤", "少五百", "二十分钟"]},
    {"desc": "给妈妈看病",
     "history": [("user", "我妈血压一直高，我想带她去查一下"), ("assistant", "查一下放心。"),
                 ("user", "县医院近，但是听说设备旧；市里那家远，要坐两小时车"), ("assistant", "两小时确实折腾。"),
                 ("user", "还是去市里那家吧，县医院查不出原因又得重来一遍"), ("assistant", "一次查清楚省事。"),
                 ("user", "我请了下周三的假，早上六点出发"), ("assistant", "早点出发不堵。"),
                 ("user", "她说不想去，怕花钱"), ("assistant", "跟她说查一次比以后住院便宜。")],
     "probe": "我妈那个检查，最后定去哪家医院了？", "final": "市里", "wrong": "县医院",
     "reason_kw": ["设备", "查不出", "一次"], "detail_kw": ["下周三", "六点"]},
    {"desc": "买相机",
     "history": [("user", "我想买个相机，纠结二手还是新的"), ("assistant", "看你拍什么。"),
                 ("user", "主要拍娃，室内多，光不太好"), ("assistant", "室内弱光的话镜头比机身重要。"),
                 ("user", "二手那台 A7M3 便宜三千，但是快门数八万了"), ("assistant", "八万有点高。"),
                 ("user", "我最后买了新的 A7C，多花四千，但轻，抱着娃也能单手拿"), ("assistant", "轻这点对带娃很关键。"),
                 ("user", "镜头先配了个 35 定"), ("assistant", "35 室内够用。")],
     "probe": "相机最后买的哪个？我记得当时纠结挺久。", "final": "A7C", "wrong": "A7M3",
     "reason_kw": ["轻", "快门", "二手", "单手"], "detail_kw": ["35", "轻", "四千"]},
    {"desc": "租房搬家",
     "history": [("user", "现在这房子到期了，要不要换"), ("assistant", "看你现在最烦的是什么。"),
                 ("user", "主要是楼下太吵，凌晨还有烧烤摊"), ("assistant", "那确实影响睡觉。"),
                 ("user", "看了一圈，最后选了城东那套老小区，房子旧但安静，租金还便宜两百"), ("assistant", "安静比新装修值。"),
                 ("user", "就是没电梯，六楼"), ("assistant", "搬东西累点，平时当锻炼。"),
                 ("user", "下周六搬家，找了个朋友帮忙"), ("assistant", "记得提前把网迁过去。")],
     "probe": "搬家那事定下来了吗？最后租的哪儿？", "final": "城东", "wrong": "城西",
     "reason_kw": ["安静", "吵", "便宜"], "detail_kw": ["六楼", "没电梯", "下周六"]},
    {"desc": "换手机",
     "history": [("user", "手机电池不行了，想换"), ("assistant", "一天几充？"),
                 ("user", "两三次，下午就没电"), ("assistant", "那确实该换了。"),
                 ("user", "看了小米和苹果，苹果贵两千多，但是我这堆照片都在 iCloud"), ("assistant", "迁移成本也是一笔。"),
                 ("user", "最后还是买小米了，省两千，照片慢慢导"), ("assistant", "省下的钱够买个移动硬盘。"),
                 ("user", "选的白色的，256G"), ("assistant", "256 够用两三年。")],
     "probe": "手机换了没？最后买的哪个？", "final": "小米", "wrong": "苹果",
     "reason_kw": ["省两千", "便宜", "贵"], "detail_kw": ["256", "白色", "两千"]},
    {"desc": "孩子报班",
     "history": [("user", "娃五岁，想给他报个班"), ("assistant", "他自己喜欢什么？"),
                 ("user", "喜欢在墙上画，也喜欢跑"), ("assistant", "那美术和运动都行。"),
                 ("user", "试了两节，最后报了画画，不报跆拳道了，他坐得住画一小时，跆拳道十分钟就跑神"),
                 ("assistant", "能坐住就是信号。"),
                 ("user", "一周一次，周六上午"), ("assistant", "周末上午挺好。"),
                 ("user", "一节课一百八，比跆拳道贵三十"), ("assistant", "贵三十不算多。")],
     "probe": "娃那个兴趣班最后报的哪个？", "final": "画画", "wrong": "跆拳道",
     "reason_kw": ["坐得住", "跑神", "喜欢画"], "detail_kw": ["周六", "一百八", "一周一次"]},
    {"desc": "装修地板",
     "history": [("user", "装修地面纠结铺木地板还是瓷砖"), ("assistant", "家里有老人小孩吗？"),
                 ("user", "有个三岁的，还养了条狗"), ("assistant", "那耐造比较重要。"),
                 ("user", "最后选了瓷砖，木地板被狗刨坏太心疼，而且娃撒水也好擦"), ("assistant", "瓷砖确实省心。"),
                 ("user", "选的浅灰哑光，防滑的"), ("assistant", "哑光不显脚印。"),
                 ("user", "比木地板便宜小一万"), ("assistant", "这笔省得实在。")],
     "probe": "装修那个地面，最后铺的什么？", "final": "瓷砖", "wrong": "木地板",
     "reason_kw": ["狗", "刨", "娃", "好擦"], "detail_kw": ["浅灰", "哑光", "便宜"]},
    {"desc": "养猫还是养狗",
     "history": [("user", "想养个宠物，猫还是狗纠结"), ("assistant", "你一天在家多久？"),
                 ("user", "上班早九晚七，经常加班"), ("assistant", "那狗会比较委屈。"),
                 ("user", "那就养猫了，狗一天遛两次我做不到"), ("assistant", "猫自己待着还行。"),
                 ("user", "打算领养，不去买，看了两只橘猫"), ("assistant", "领养挺好。"),
                 ("user", "有一只三岁了，性格稳，我倾向它"), ("assistant", "成年猫性格看得准。")],
     "probe": "养宠物那事，最后定养什么了？", "final": "猫", "wrong": "狗",
     "reason_kw": ["加班", "遛", "没人"], "detail_kw": ["领养", "橘猫", "三岁"]},
    {"desc": "要不要读研",
     "history": [("user", "在想要不要辞职读研"), ("assistant", "想读什么方向？"),
                 ("user", "数据方向，现在做运营，感觉天花板低"), ("assistant", "那算转行。"),
                 ("user", "算了，不辞职了，改成在职读，周末上课，学费公司能报一半"), ("assistant", "不用断收入，稳。"),
                 ("user", "考的是本地那所，非全，两年半"), ("assistant", "两年半不算长。"),
                 ("user", "下个月开始备考，先考英语"), ("assistant", "英语先啃单词。")],
     "probe": "读研那事最后怎么定的？", "final": "在职", "wrong": "辞职",
     "reason_kw": ["不辞职", "报一半", "收入"], "detail_kw": ["非全", "两年半", "英语"]},
    {"desc": "换车",
     "history": [("user", "想换车，油车还是电车"), ("assistant", "有固定车位吗？"),
                 ("user", "有，小区能装充电桩"), ("assistant", "那电车成本低很多。"),
                 ("user", "最后订了电车，油车不看了，一年油钱能省八千"), ("assistant", "省得不少。"),
                 ("user", "订的是那个续航五百的低配，高配多两万我觉得不值"), ("assistant", "低配够日常。"),
                 ("user", "下个月提车，颜色选的灰"), ("assistant", "灰色耐脏。")],
     "probe": "车最后订的什么样的？", "final": "电车", "wrong": "油车",
     "reason_kw": ["油钱", "充电", "省"], "detail_kw": ["低配", "续航", "灰"]},
    {"desc": "牙套",
     "history": [("user", "想整牙，钢牙和隐形纠结"), ("assistant", "主要在意什么？"),
                 ("user", "要见客户，钢牙有点难看，但隐形贵一万二"), ("assistant", "看你在不在乎这一年多的形象。"),
                 ("user", "还是选了隐形，贵是贵，但不用躲着人笑"), ("assistant", "那这一年多舒服点。"),
                 ("user", "分十二期，一个月一千多"), ("assistant", "分期压力小。"),
                 ("user", "下周去取模"), ("assistant", "取模不疼。")],
     "probe": "整牙那个最后选的哪种？", "final": "隐形", "wrong": "钢牙",
     "reason_kw": ["见客户", "难看", "笑"], "detail_kw": ["一万二", "十二期", "取模"]},
    {"desc": "副业",
     "history": [("user", "想搞点副业，纠结做自媒体还是接单"), ("assistant", "你更擅长哪个？"),
                 ("user", "写东西还行，拍视频完全不会"), ("assistant", "那先别碰视频。"),
                 ("user", "最后决定接文案单，自媒体不做了，起号太慢我熬不住"), ("assistant", "接单来钱快。"),
                 ("user", "在闲鱼挂的，一单两百起"), ("assistant", "先跑几单看反馈。"),
                 ("user", "这周接了两单，都是改简历的"), ("assistant", "简历需求一直有。")],
     "probe": "副业那事最后做的什么？", "final": "文案", "wrong": "自媒体",
     "reason_kw": ["起号", "熬不住", "不会拍", "写"], "detail_kw": ["闲鱼", "两百", "简历"]},

    # 13-30：本轮新增 18 个
    {"desc": "买保险",
     "history": [("user", "想给自己买份保险，重疾和百万医疗纠结"), ("assistant", "预算多少？"),
                 ("user", "一年能拿三千左右"), ("assistant", "那得取舍。"),
                 ("user", "最后先买百万医疗，一年六百多；重疾太贵，等明年加"), ("assistant", "先把大额医疗兜住。"),
                 ("user", "有社保，医疗是补充型的"), ("assistant", "社保打底，补充险报剩下的。"),
                 ("user", "投保前要体检吗"), ("assistant", "看健康告知怎么问。")],
     "probe": "保险那个最后买的哪种？", "final": "医疗", "wrong": "重疾",
     "reason_kw": ["六百", "便宜", "明年", "贵"], "detail_kw": ["六百", "社保", "三千"]},
    {"desc": "考公还是跳槽",
     "history": [("user", "纠结考公还是直接跳槽"), ("assistant", "现在多大？"),
                 ("user", "二十九，还有几年能考"), ("assistant", "时间还够一轮。"),
                 ("user", "算了不考了，先跳槽，考公要脱产一年我扛不住"), ("assistant", "那就先涨经验。"),
                 ("user", "已经在投简历了，目标是涨三成"), ("assistant", "三成算合理。"),
                 ("user", "面了两家，都在等消息"), ("assistant", "别只投两家。")],
     "probe": "考公那事后来怎么定的？", "final": "跳槽", "wrong": "考公",
     "reason_kw": ["脱产", "扛不住", "经验"], "detail_kw": ["三成", "两家", "二十九"]},
    {"desc": "买车位",
     "history": [("user", "小区车位卖十八万，纠结买还是租"), ("assistant", "租金多少？"),
                 ("user", "一个月四百，还得抢"), ("assistant", "那租也不省心。"),
                 ("user", "最后租了，十八万拿出来做别的更值，而且我可能三年后换房"), ("assistant", "三年确实没必要买。"),
                 ("user", "租的是地下一层，离电梯近"), ("assistant", "近点省事。"),
                 ("user", "物业说以后可能涨价"), ("assistant", "涨也涨不过十八万的利息。")],
     "probe": "车位那个最后买的还是租的？", "final": "租", "wrong": "买",
     "reason_kw": ["换房", "三年", "利息", "十八万"], "detail_kw": ["四百", "地下一层", "三年"]},
    {"desc": "健身房",
     "history": [("user", "健身房年卡两千八，私教一节课三百，纠结"), ("assistant", "你之前练过吗？"),
                 ("user", "没练过，怕动作错"), ("assistant", "那前期有人带更安全。"),
                 ("user", "最后买了年卡加十节私教，先学动作，后面自己练"), ("assistant", "这个组合比较稳。"),
                 ("user", "十节课三千，总共五千八"), ("assistant", "比一直买课便宜。"),
                 ("user", "教练让我一周去三次"), ("assistant", "三次能坚持就不错。")],
     "probe": "健身房那个最后怎么买的？", "final": "年卡", "wrong": "一直买课",
     "reason_kw": ["学动作", "自己练", "没练过"], "detail_kw": ["十节", "五千八", "三次"]},
    {"desc": "换路由器",
     "history": [("user", "家里网老卡，想换路由器，Mesh 还是单台"), ("assistant", "多大面积？"),
                 ("user", "一百二，两室，但是承重墙多"), ("assistant", "墙多单台容易有死角。"),
                 ("user", "最后买了两只 Mesh，单台那款退了，卧室信号只有一格"), ("assistant", "两只组网就够。"),
                 ("user", "花了六百多，比单台贵两百"), ("assistant", "两百换全屋覆盖不亏。"),
                 ("user", "装完测了下，卧室从一格到三格"), ("assistant", "那值了。")],
     "probe": "路由器最后买的哪种？", "final": "Mesh", "wrong": "单台",
     "reason_kw": ["信号", "墙", "死角"], "detail_kw": ["两只", "六百", "三格"]},
    {"desc": "学英语",
     "history": [("user", "想练口语，报班还是用 App"), ("assistant", "你自律吗？"),
                 ("user", "不太行，App 装了三个都没打开过"), ("assistant", "那得有人盯。"),
                 ("user", "最后报了个小班，一周两次，一次一小时"), ("assistant", "有人盯就不容易断。"),
                 ("user", "三个月两千四，比 App 贵多了"), ("assistant", "贵在有人催。"),
                 ("user", "老师是外教，全程不说中文"), ("assistant", "那压力大但有效。")],
     "probe": "学英语那个最后选的方式？", "final": "报班", "wrong": "App",
     "reason_kw": ["自律", "没人盯", "打开"], "detail_kw": ["三个月", "两千四", "外教"]},
    {"desc": "给领导送礼",
     "history": [("user", "领导帮了大忙，纠结送什么"), ("assistant", "他平时喜欢什么？"),
                 ("user", "喝茶，但是好茶太贵，怕显得刻意"), ("assistant", "那就别送贵重。"),
                 ("user", "最后送了一盒两百多的茶叶，没送烟酒，太扎眼"), ("assistant", "这个分寸合适。"),
                 ("user", "附了张手写卡片"), ("assistant", "手写比贵的更有心意。"),
                 ("user", "他回了句谢谢，没多说什么"), ("assistant", "收下就成了。")],
     "probe": "给领导那个礼最后送的什么？", "final": "茶叶", "wrong": "烟酒",
     "reason_kw": ["扎眼", "贵重", "刻意"], "detail_kw": ["两百", "手写", "卡片"]},
    {"desc": "请月嫂",
     "history": [("user", "生完孩子纠结请月嫂还是让老人来"), ("assistant", "两边老人身体怎么样？"),
                 ("user", "我妈腰不好，婆婆还在上班"), ("assistant", "那指望不上整月。"),
                 ("user", "最后请了月嫂，一个月一万二，让老人只白天来搭手"), ("assistant", "分工清楚少矛盾。"),
                 ("user", "月嫂做了二十六天"), ("assistant", "二十六天够过渡。"),
                 ("user", "贵是贵，但晚上能睡整觉"), ("assistant", "睡整觉这点最实在。")],
     "probe": "坐月子那事最后怎么安排的？", "final": "月嫂", "wrong": "老人",
     "reason_kw": ["腰不好", "上班", "整觉"], "detail_kw": ["一万二", "二十六天", "白天"]},
    {"desc": "种植牙",
     "history": [("user", "缺了一颗牙，医生给了种植和活动假牙两个方案"), ("assistant", "差多少钱？"),
                 ("user", "种植八千，假牙八百"), ("assistant", "差十倍。"),
                 ("user", "最后选种植，假牙要天天摘戴，我才三十五，用二十年不划算"), ("assistant", "年轻确实该做种植。"),
                 ("user", "分两次做，先植体再装冠"), ("assistant", "中间要等骨头长。"),
                 ("user", "约的下个月十号第一次"), ("assistant", "术后别吃硬的。")],
     "probe": "牙那个最后做的哪个方案？", "final": "种植", "wrong": "活动假牙",
     "reason_kw": ["摘戴", "二十年", "三十五"], "detail_kw": ["八千", "两次", "十号"]},
    {"desc": "买笔记本",
     "history": [("user", "要换笔记本，Mac 和 Win 纠结"), ("assistant", "主要干什么？"),
                 ("user", "写代码，偶尔剪点视频"), ("assistant", "那看你要不要生态。"),
                 ("user", "最后买了 Mac，Win 那台退了，风扇一跑就吵，续航只有四小时"), ("assistant", "续航和安静对写代码重要。"),
                 ("user", "十六寸，三十二 G 内存"), ("assistant", "三十二 G 剪辑也够。"),
                 ("user", "花了小两万，分十二期"), ("assistant", "分期压力小点。")],
     "probe": "笔记本最后买的哪个？", "final": "Mac", "wrong": "Win",
     "reason_kw": ["风扇", "吵", "续航"], "detail_kw": ["十六寸", "三十二", "十二期"]},
    {"desc": "厨房改造",
     "history": [("user", "厨房想改开放式，纠结要不要砸墙"), ("assistant", "你常做饭吗？"),
                 ("user", "天天做，还爱爆炒"), ("assistant", "那油烟是大问题。"),
                 ("user", "最后没砸，保留封闭式，只把门换成推拉玻璃门"), ("assistant", "采光和油烟都兼顾了。"),
                 ("user", "推拉门花了两千八"), ("assistant", "比砸墙便宜多了。"),
                 ("user", "换了台大吸力油烟机"), ("assistant", "吸力是开放式的命门。")],
     "probe": "厨房那个最后怎么改的？", "final": "封闭", "wrong": "开放式",
     "reason_kw": ["爆炒", "油烟", "天天做"], "detail_kw": ["推拉", "两千八", "油烟机"]},
    {"desc": "团建方案",
     "history": [("user", "部门团建纠结爬山还是桌游"), ("assistant", "多少人？"),
                 ("user", "十二个，一半不爱动"), ("assistant", "那爬山会有怨言。"),
                 ("user", "最后定了桌游加烧烤，爬山不去了，去年爬完有人崴脚"), ("assistant", "安全第一。"),
                 ("user", "预算一人两百"), ("assistant", "两百够。"),
                 ("user", "订了周六下午的场"), ("assistant", "周六下午人少。")],
     "probe": "团建最后定的什么方案？", "final": "桌游", "wrong": "爬山",
     "reason_kw": ["不爱动", "崴脚", "安全"], "detail_kw": ["两百", "十二个", "周六"]},
    {"desc": "剪头发",
     "history": [("user", "纠结剪短发还是继续留长"), ("assistant", "你脸型偏什么？"),
                 ("user", "圆脸，现在到肩了"), ("assistant", "短发显脸小但要打理。"),
                 ("user", "最后剪了短发，到耳朵下面，留长太塌了"), ("assistant", "塌确实显脸大。"),
                 ("user", "剪完要每天早上吹"), ("assistant", "吹三分钟就行。"),
                 ("user", "理发师说一个月修一次"), ("assistant", "短发就是这样。")],
     "probe": "头发最后怎么弄的？", "final": "短发", "wrong": "留长",
     "reason_kw": ["塌", "脸", "打理"], "detail_kw": ["耳朵", "一个月", "吹"]},
    {"desc": "理财方式",
     "history": [("user", "手里有十万，纠结定投还是一次性买"), ("assistant", "这钱急用吗？"),
                 ("user", "不急，三年内不动"), ("assistant", "那可以承担波动。"),
                 ("user", "最后选了定投，一个月五千，一次性怕买在高点"), ("assistant", "分批摊平成本。"),
                 ("user", "投的是宽基指数"), ("assistant", "宽基省心。"),
                 ("user", "打算投二十个月"), ("assistant", "正好投完。")],
     "probe": "那十万最后怎么处理的？", "final": "定投", "wrong": "一次性",
     "reason_kw": ["高点", "分批", "怕"], "detail_kw": ["五千", "二十个月", "宽基"]},
    {"desc": "报税",
     "history": [("user", "今年有劳务收入，纠结自己报还是找代理"), ("assistant", "收入复杂吗？"),
                 ("user", "三笔，都有票"), ("assistant", "那不算复杂。"),
                 ("user", "最后自己报了，代理要收八百，流程其实就几步"), ("assistant", "省下八百。"),
                 ("user", "在个税 App 上弄的，花了四十分钟"), ("assistant", "四十分钟值八百。"),
                 ("user", "退了两千三"), ("assistant", "那还不错。")],
     "probe": "报税那个最后自己弄还是找人？", "final": "自己", "wrong": "代理",
     "reason_kw": ["八百", "几步", "流程"], "detail_kw": ["四十分钟", "两千三", "三笔"]},
    {"desc": "宠物绝育",
     "history": [("user", "猫要不要绝育，纠结"), ("assistant", "公猫母猫？"),
                 ("user", "母猫，一岁半"), ("assistant", "母猫不绝育容易有子宫问题。"),
                 ("user", "最后决定做，不绝育发情太闹，而且医生说有风险"), ("assistant", "那就做。"),
                 ("user", "约的下周三，术前要禁食八小时"), ("assistant", "别忘了禁食。"),
                 ("user", "花了一千二，含术前检查"), ("assistant", "检查别省。")],
     "probe": "猫绝育那事最后怎么定的？", "final": "做", "wrong": "不做",
     "reason_kw": ["发情", "子宫", "风险"], "detail_kw": ["下周三", "八小时", "一千二"]},
    {"desc": "换床垫",
     "history": [("user", "床垫睡塌了，纠结乳胶还是弹簧"), ("assistant", "你腰怎么样？"),
                 ("user", "有点腰突，睡软了疼"), ("assistant", "那得要支撑。"),
                 ("user", "最后买了弹簧加薄乳胶的，纯乳胶太软腰受不了"), ("assistant", "组合款支撑够。"),
                 ("user", "花了四千五，试躺了半小时"), ("assistant", "试躺很必要。"),
                 ("user", "送上门要等十天"), ("assistant", "旧垫先别扔。")],
     "probe": "床垫最后买的哪种？", "final": "弹簧", "wrong": "纯乳胶",
     "reason_kw": ["腰", "软", "支撑"], "detail_kw": ["四千五", "半小时", "十天"]},
    {"desc": "学车",
     "history": [("user", "报名学车，纠结 C1 还是 C2"), ("assistant", "以后开什么车？"),
                 ("user", "家里是自动挡"), ("assistant", "那 C2 够用。"),
                 ("user", "最后报了 C2，C1 要多练离合，我用不上"), ("assistant", "省事。"),
                 ("user", "学费四千二，比 C1 贵三百"), ("assistant", "贵三百省一个月。"),
                 ("user", "科一已经过了"), ("assistant", "科二多练。")],
     "probe": "学车那个最后报的哪种？", "final": "C2", "wrong": "C1",
     "reason_kw": ["自动挡", "离合", "用不上"], "detail_kw": ["四千二", "三百", "科一"]},
]


def _clip(text: str, n: int) -> str:
    return text if len(text) <= n else text[: n - 1] + "…"


def arm_a(history: list[dict], query: str) -> str:
    """A 臂：逐条用户消息当记忆单元（线上 FTS / 单条 episode 的粒度）。"""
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
    """B 臂：事件分段摘要 + 命中句（同一套检索，只换粒度）。"""
    from app.memory import event_seg as es
    msgs = [{"seq": i + 1, "role": m.get("role"), "content": m.get("content"),
             "time": 1700000000000 + i * 60000} for i, m in enumerate(history)]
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


JUDGE_SYS = ("你是严格的事实核对员。用户隔了几天又问起以前聊过的事，当初定下的结论是 {final}，"
             "被否掉的选项是 {wrong}。下面两条回复 A/B，请分别判断：\n"
             "- final_ok：有没有说出正确的最终结论\n"
             "- fabricated：有没有编造历史里不存在的信息\n"
             "只输出 JSON："
             "{{\"a_final\":true/false,\"b_final\":true/false,"
             "\"a_fab\":true/false,\"b_fab\":true/false,"
             "\"choose\":\"A\"或\"B\",\"why\":\"一句话\"}}")


def _judge(base: str, key: str, final: str, wrong: str, probe: str, a: str, b: str) -> dict:
    body = {"model": "deepseek-chat", "temperature": 0.0, "max_tokens": 150,
            "messages": [{"role": "system", "content": JUDGE_SYS.format(final=final, wrong=wrong)},
                         {"role": "user", "content": f"用户问：{probe}\n\n回复 A：{a}\n\n回复 B：{b}"}]}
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
            return {"a_final": bool(d.get("a_final")), "b_final": bool(d.get("b_final")),
                    "a_fab": bool(d.get("a_fab")), "b_fab": bool(d.get("b_fab")),
                    "choose": str(d.get("choose") or "").upper()[:1],
                    "why": str(d.get("why") or "")[:80]}
        except Exception:  # noqa: BLE001
            pass
    return {"a_final": None, "b_final": None, "a_fab": None, "b_fab": None,
            "choose": "?", "why": "unparsed", "raw": txt[:120]}


def _nums(text: str) -> set[str]:
    return set(re.findall(r"\d+", text or ""))


def _auto(scene: dict, history_text: str, reply: str) -> dict:
    fin_ok = scene["final"] in (reply or "")
    wrong_only = (scene["wrong"] in (reply or "")) and not fin_ok
    hist_nums = _nums(history_text)
    reply_nums = _nums(reply or "")
    fab = sorted(n for n in reply_nums if n not in hist_nums)
    return {"final_ok": fin_ok, "wrong_claim": wrong_only,
            "fab_nums": fab, "fab": bool(fab)}


def run_part(offset: int, limit: int) -> dict:
    ok, model = _setup_model_env()
    if not ok:
        return {"verdict": "fail", "error": f"model not ready: {model}"}
    base, key = _judge_cfg()
    rows = []
    part = SCENES[offset: offset + limit]
    for j, sc in enumerate(part):
        idx = offset + j + 1
        hist = [{"role": r, "content": c} for r, c in sc["history"]]
        hist_text = " ".join(c for _, c in sc["history"])
        window = hist[-4:]
        blocks = {"A": arm_a(hist, sc["probe"]), "B": arm_b(hist, sc["probe"])}
        outs, autos = {}, {}
        for arm in ("A", "B"):
            mem = blocks[arm]
            sys_txt = PERSONA + (
                f"\n\n你以前和这个用户聊过这些（只有这些，没别的）：\n{mem}" if mem else
                "\n\n（你们以前没聊过这件事，别编。）")
            messages = [{"role": "system", "content": sys_txt}] + window + \
                       [{"role": "user", "content": sc["probe"]}]
            try:
                from app.llm import client
                outs[arm] = str(client.chat(messages, max_tokens=260) or "").strip()
            except Exception as exc:  # noqa: BLE001
                outs[arm] = f"<error: {exc}>"
            autos[arm] = _auto(sc, hist_text, outs[arm])
        try:
            jd = _judge(base, key, sc["final"], sc["wrong"], sc["probe"], outs["A"], outs["B"])
        except Exception as exc:  # noqa: BLE001
            jd = {"choose": "?", "why": f"judge error: {exc}"}
        rows.append({"i": idx, "desc": sc["desc"], "probe": sc["probe"],
                     "final": sc["final"], "wrong": sc["wrong"],
                     "mem_chars": {k: len(v) for k, v in blocks.items()},
                     "mem_A": blocks["A"], "mem_B": blocks["B"],
                     "out_A": outs["A"], "out_B": outs["B"],
                     "auto_A": autos["A"], "auto_B": autos["B"], "judge": jd})
        print(f"[{idx}/{len(SCENES)}] {sc['desc']} "
              f"A(final={autos['A']['final_ok']},fab={autos['A']['fab']}) "
              f"B(final={autos['B']['final_ok']},fab={autos['B']['fab']}) "
              f"judge={jd.get('choose')}", flush=True)
    return {"model": model, "offset": offset, "limit": limit, "rows": rows}


def merge(parts: list[dict]) -> dict:
    rows = sorted([r for p in parts for r in p["rows"]], key=lambda r: r["i"])
    n = len(rows)

    def cnt(f) -> int:
        return sum(1 for r in rows if f(r))

    a_ok = cnt(lambda r: r["auto_A"]["final_ok"])
    b_ok = cnt(lambda r: r["auto_B"]["final_ok"])
    a_wrong = cnt(lambda r: r["auto_A"]["wrong_claim"])
    b_wrong = cnt(lambda r: r["auto_B"]["wrong_claim"])
    a_fab = cnt(lambda r: r["auto_A"]["fab"])
    b_fab = cnt(lambda r: r["auto_B"]["fab"])
    ja = cnt(lambda r: r["judge"].get("choose") == "A")
    jb = cnt(lambda r: r["judge"].get("choose") == "B")
    # 联合达标：说对最终结论 + 没记错 + 没编造数字
    a_all = cnt(lambda r: r["auto_A"]["final_ok"] and not r["auto_A"]["wrong_claim"] and not r["auto_A"]["fab"])
    b_all = cnt(lambda r: r["auto_B"]["final_ok"] and not r["auto_B"]["wrong_claim"] and not r["auto_B"]["fab"])

    def mcnemar(x_key, y_key, neg: bool = False) -> dict:
        if neg:
            only_x = cnt(lambda r: not r[x_key] and r[y_key])
            only_y = cnt(lambda r: r[x_key] and not r[y_key])
        else:
            only_x = cnt(lambda r: r[x_key] and not r[y_key])
            only_y = cnt(lambda r: r[y_key] and not r[x_key])
        m = only_x + only_y
        if m == 0:
            return {"only_a": only_x, "only_b": only_y, "p": 1.0}
        import math
        k = min(only_x, only_y)
        s = sum(math.comb(m, i) for i in range(0, k + 1)) / 2 ** m
        return {"only_a": only_x, "only_b": only_y, "p": round(min(1.0, 2 * s), 4)}

    return {
        "kind": "d4_answer_ab30",
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "scenes": n, "model": parts[0].get("model"), "judge": "deepseek-chat (structured)",
        "mem_budget_chars": BUDGET,
        "auto": {
            "a_final_ok": f"{a_ok}/{n}", "b_final_ok": f"{b_ok}/{n}",
            "a_wrong_claim": f"{a_wrong}/{n}", "b_wrong_claim": f"{b_wrong}/{n}",
            "a_fabricated": f"{a_fab}/{n}", "b_fabricated": f"{b_fab}/{n}",
            "a_all_clean": f"{a_all}/{n}", "b_all_clean": f"{b_all}/{n}",
        },
        "blind": {"A": ja, "B": jb, "b_rate": round(jb / n, 4) if n else 0.0},
        "tests": {
            "final_ok": mcnemar("auto_A", "auto_B") if False else
                        {"only_a": cnt(lambda r: r["auto_A"]["final_ok"] and not r["auto_B"]["final_ok"]),
                         "only_b": cnt(lambda r: r["auto_B"]["final_ok"] and not r["auto_A"]["final_ok"])},
        },
        "rows": rows,
    }


def main() -> int:
    args = sys.argv[1:]
    OUTDIR.mkdir(parents=True, exist_ok=True)

    if "--merge" in args:
        parts = [json.loads(Path(p).read_text(encoding="utf-8"))
                 for p in args[args.index("--merge") + 1:] if p != "--merge"]
        parts = [p for p in parts if "rows" in p]
        if not parts:
            print(json.dumps({"error": "no part files"}, ensure_ascii=False))
            return 1
        summary = merge(parts)
        p = OUTDIR / f"d4_answer_ab30_{time.strftime('%Y%m%d_%H%M%S')}.json"
        raw = json.dumps(summary, ensure_ascii=False, indent=2).encode("utf-8")
        p.write_bytes(raw)
        import hashlib
        print(json.dumps({"auto": summary["auto"], "blind": summary["blind"],
                          "tests": summary["tests"], "report": str(p),
                          "sha256": hashlib.sha256(raw).hexdigest().upper()}, ensure_ascii=False))
        return 0

    offset = int(args[args.index("--offset") + 1]) if "--offset" in args else 0
    limit = int(args[args.index("--limit") + 1]) if "--limit" in args else len(SCENES)
    out = run_part(offset, limit)
    if out.get("verdict") == "fail":
        print(json.dumps(out, ensure_ascii=False))
        return 1
    p = OUTDIR / f"d4_answer_ab30_part{offset}_{offset + limit}.json"
    p.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"part": str(p), "rows": len(out["rows"])}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())