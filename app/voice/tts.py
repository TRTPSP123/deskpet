"""豆包 TTS 文本转语音。对应文档 12。

火山引擎 openspeech 单向流式接口：POST /api/v3/tts/unidirectional，
一次性输入文本，HTTP Chunked 流式返回音频字节（mp3）。
鉴权：X-Api-Key + X-Api-Resource-Id(seed-tts-2.0) + X-Api-Request-Id。
必填 speaker（音色ID，从控制台>音色库获取）。
"""
from __future__ import annotations

import base64
import json as jsonlib
import uuid

import httpx

from ..config import config

EMOTION_SPEED = {
    "happy": 1.1,
    "calm": 1.0,
    "low": 0.9,
    "anxious": 1.1,
    "angry": 1.15,
}

# 情绪 → 豆包 TTS 的 emotion 参数（2026-11-19 实测：sad/angry 会真的改变合成音频，
# happy 与该音色默认一致；这是模型整段重新合成，不是硬改音高）
EMOTION_TTS = {
    "happy": "happy",
    "low": "sad",
    "sad": "sad",
    "angry": "angry",
    "anxious": "fear",
    "calm": "",          # 不传 = 音色本来的说话方式
}


def speech_rate_for(emotion: str) -> float:
    """情绪→语速最简映射（文档 12）。豆包 TTS 语速参数名待确认，先保留此映射。"""
    return EMOTION_SPEED.get(emotion, 1.0)


def _settings(key: str, default: str = "") -> str:
    try:
        from .. import settings_store as _st
        return str(_st.get(key, default) or default).strip()
    except Exception:
        return default


VOICE_PROVIDERS = ("system", "doubao", "bailian")


def active_provider() -> str:
    return _settings("voice.provider", config.voice_provider or "doubao") or "doubao"


def _st_set(key: str, value: str) -> None:
    try:
        from .. import settings_store as _st
        _st.set(key, value)
    except Exception:
        pass


def _legacy_owner() -> str:
    """老版本那个全局 voice.api_key 到底属于哪家。

    不能拿"当前选中的厂家"顶替——用户点一下别家验证成功，provider 就跟着变，
    一搬就把百炼的 sk- Key 搬进豆包，豆包立刻 401（2026-12-01 真踩到）。
    两家 Key 形状可区分：百炼 sk- 开头；火山是 UUID / 32 位串。
    """
    legacy = _settings("voice.api_key", "")
    if not legacy:
        return ""
    return "bailian" if legacy.startswith("sk-") else "doubao"


def _legacy_speaker_owner() -> str:
    """老版本全局音色属于哪家：豆包 zh_*_bigtts / ICL_* / S_*；百炼 *_v3.1。"""
    v = _settings("voice.speaker_id", "")
    if not v:
        return ""
    low = v.lower()
    if "_bigtts" in low or low.startswith("icl_") or low.startswith("s_"):
        return "doubao"
    if low.endswith("_v3.1") or low.endswith("_v3"):
        return "bailian"
    return _legacy_owner()


def key_for(pid: str) -> str:
    """每家语音厂家各存各的 Key（2026-12-01 修）。

    以前只有一个全局 voice.api_key：用户从百炼切到豆包，填的 sk- 百炼 Key 被
    豆包通道拿走，火山一律 401，看着就是「两个音色都跑不通」。现在按家分开，
    老库里的全局 Key 一次性搬给它真正的主人。
    """
    pid = (pid or "").strip()
    v = _settings("voice.api_key." + pid, "")
    if v:
        return v
    legacy = _settings("voice.api_key", "")
    if legacy and pid == _legacy_owner():
        _st_set("voice.api_key." + pid, legacy)
        return legacy
    # 配置文件里的兜底只给配置指定的那家
    if pid == (config.voice_provider or "") and config.voice_api_key:
        return str(config.voice_api_key).strip()
    return ""


def speaker_matches_provider(pid: str, speaker: str) -> bool:
    """音色是否属于这家。

    2026-12-13 修：老库把百炼的 ``anxiaolan_v3.1`` 留在全局
    ``voice.speaker_id``，后来厂家切到豆包，设置页「试一下」会拿这个百炼音色
    去调豆包，明明 TTS 能出声却报「音色 ID 不对」。这里只做形状判断，真正
    能不能用仍以合成结果为准。
    """
    s = (speaker or "").strip().lower()
    if not s:
        return True
    if pid == "doubao":
        return not (s.endswith("_v3.1") or s.endswith("_v3"))
    if pid == "bailian":
        return not ("_bigtts" in s or s.startswith("icl_") or s.startswith("s_"))
    return True


def speaker_for(pid: str) -> str:
    """音色同理按家分开：百炼的 longanhuan_v3.1 和豆包的 zh_*_bigtts 不能混用。"""
    pid = (pid or "").strip()
    v = _settings("voice.speaker_id." + pid, "")
    if v:
        return v
    legacy = _settings("voice.speaker_id", "")
    if legacy and pid == _legacy_speaker_owner():
        _st_set("voice.speaker_id." + pid, legacy)
        return legacy
    if pid == (config.voice_provider or "") and config.voice_type:
        return str(config.voice_type).strip()
    return ""


def _voice_conf() -> dict:
    """设置页填的优先于 config。返回当前语音厂家及凭据（按家取）。"""
    prov = active_provider()
    return {"provider": prov, "key": key_for(prov), "speaker": speaker_for(prov)}


# 音色和模型版本（也就是 X-Api-Resource-Id）强绑定，串了就报错：
#   seed-tts-2.0 只认 2.0 音色（uranus / saturn / neptune 结尾）
#   seed-tts-1.0 只认 1.0 音色（mars / moon / jupiter / wvae 结尾）
# 以前写死 seed-tts-2.0，所以从下拉里挑一个 1.0 音色必然合成失败。
_RES_20 = ("_uranus_", "_saturn_", "_neptune_")
_RES_10 = ("_mars_", "_moon_", "_jupiter_", "_wvae_", "_conversation_")


def resource_for(speaker: str) -> str:
    s = (speaker or "").strip().lower()
    if any(t in s for t in _RES_20):
        return "seed-tts-2.0"
    if any(t in s for t in _RES_10):
        return "seed-tts-1.0"
    if s.startswith("s_"):              # 自己训的复刻音色
        return "seed-icl-2.0"
    return config.voice_tts_resource_id or "seed-tts-2.0"


BAILIAN_TTS_URL = "https://dashscope.aliyuncs.com/api/v1/services/audio/tts/SpeechSynthesizer"
# 模型与音色强绑定：音色表来自 qwen-audio-3.1-tts-flash/plus 官方文档（2026-11-30），
# v3.1 后缀的音色配 3.1 模型；换成别的模型音色不通用。官方原话见说明文档。
BAILIAN_MODEL = "qwen-audio-3.1-tts-flash"
BAILIAN_DEFAULT_VOICE = "longanhuan_v3.1"

# 百炼官方音色（voice 参数 → 中文名·特点）。全部来自官方音色列表页，未编造。
# 只收录中文/中英常用音色；英文专用与方言-only 的见官方完整表。
BAILIAN_VOICES = {
    "longanhuan_v3.1": "龙安欢 v3.1（活泼元气女，方言/多语种）",
    "longanlingxin_v3.1": "龙安灵心 v3.1（温柔女，方言/多语种）",
    "longanfengyue_v3.1": "龙安风悦 v3.1（知性女，方言/多语种）",
    "xunanchuan_v3.1": "许南川（磁性男，方言/多语种）",
    "yuxiaoyun_v3.1": "于小云（元气亲切女）",
    "qiaoxiaojiao_v3.1": "乔小娇（俏丽可爱女）",
    "xiaxiaochen_v3.1": "夏小晨（元气明亮女）",
    "anmingyuan_v3.1": "安明远（清亮自然男）",
    "wenhuaiqing_v3.1": "温怀清（清亮柔和女，儿童故事）",
    "anxiaolan_v3.1": "安小岚（清甜纯净女）",
    "xieshurou_v3.1": "谢舒柔（柔和知性女）",
    "baiqinglan_v3.1": "白清岚（明亮清纯女，语音助手）",
    "xuyuyuan_v3.1": "许玉远（知性成熟女，新闻播报）",
    "anruorou_v3.1": "安若柔（气声知性女）",
    "wenhuaizhi_v3.1": "闻怀之（稳重成熟女）",
    "xiaoxingzhi_v3.1": "萧行之（端庄贵气女）",
    "guyunshu_v3.1": "顾云舒（成熟稳重女）",
    "huozhuoshi_v3.1": "霍拙石（清亮男）",
    "yeqinghe_v3.1": "叶清禾（亲切温柔女）",
    "yunhuanhuan_v3.1": "云欢欢（高亢热情女）",
    "xuxiaoqiao_v3.1": "徐小俏（自然俏皮女）",
    "baianran_v3.1": "白安然（低沉浑厚气声女）",
    "xuyanchu_v3.1": "许言初（沉稳磁性女）",
    "yezhiqing_v3.1": "叶知晴（轻快自然女，儿童故事）",
    "andi_v3.1": "安迪（ABC 口音男）",
    "anyuqing_v3.1": "安语晴（甜妹女）",
    "linxiaoling_v3.1": "林小灵（甜妹女）",
    "longfeifei_v3.1": "龙菲菲（甜妹女，社交陪伴）",
    "longjing_v3.1": "龙婧（质感沉稳女，新闻播报）",
    "longqiang_v3.1": "龙嫱（浪漫风情女）",
    "longyan_v3.1": "龙颜（温暖亲切女，社交陪伴）",
    "longxiaobai_v3.1": "龙小白（磁性质感女，新闻播报）",
    "longyue_v3.1": "龙悦（温暖磁性女，有声书）",
    "longcheng_v3.1": "龙橙（智慧磁性男，社交陪伴）",
    "longlaotie_v3.1": "龙老铁（东北直率男，方言）",
    "longshao_v3.1": "龙邵（积极元气男）",
    "longshu_v3.1": "龙书（沉稳磁性男，新闻播报）",
    "longze_v3.1": "龙泽（温暖元气男）",
    "longhao_v3.1": "龙浩（多情忧郁男）",
    "longjin_v3.1": "龙津（优雅温润男，诗词朗诵）",
    "longnan_v3.1": "龙楠（睿智男，有声书）",
    "longshuo_v3.1": "龙硕（博才干练男，新闻播报）",
    "longtian_v3.1": "龙天（磁性理智男）",
    "longxiaocheng_v3.1": "龙小诚（磁性低音男）",
    "longke_v3.1": "龙可（懵懂童声）",
    "loongbella_v3.1": "Bella（干练磁性女，中英）",
    "longanyuanfei_v3.1": "龙安元妃（高傲妃子音）",
    "longjielidou_v3.1": "龙杰力豆（天真男童音）",
    "longanlingxi_v3.1": "龙安灵希（可爱甜美女）",
    "longhuohuo_v3.1": "龙火火（顽皮少年音）",
    "longyingtao_v3.1": "龙应桃（温柔淡定女，客服）",
    "longanya_v3.1": "龙安雅（高雅气质女）",
    "longwan_v3.1": "龙婉（细腻柔声女）",
    "longxing_v3.1": "龙星（温婉邻家女）",
    "longhua_v3.1": "龙华（元气甜美女）",
    "longhan_v3.1": "龙寒（温暖深情男）",
}

# 豆包音色：官方 431 个拿不到完整可靠清单，这里只放能逐一核对过的 ID，
# 其余靠「手动填 ID + 说明文档指向官方音色表」，不编造。
DOUBAO_VOICES = {
    # 豆包语音合成 2.0 官方音色表（2026-12-01 从火山引擎文档抓取，180 个中文音色）。
    # 只列 zh_ 开头的中文音色；外语音色见官方完整表。音色和模型版本绑定。
    "zh_female_tuanzi_uranus_bigtts": "团子 2.0",
    "zh_female_vv_uranus_bigtts": "Vivi 2.0",
    "zh_female_xiaohe_uranus_bigtts": "小何 2.0",
    "zh_male_m191_uranus_bigtts": "云舟 2.0",
    "zh_male_taocheng_uranus_bigtts": "小天 2.0",
    "zh_male_liufei_uranus_bigtts": "刘飞 2.0",
    "zh_female_sophie_uranus_bigtts": "魅力苏菲 2.0",
    "zh_female_qingxinnvsheng_uranus_bigtts": "清新女声 2.0",
    "zh_female_cancan_uranus_bigtts": "知性灿灿 2.0",
    "zh_female_sajiaoxuemei_uranus_bigtts": "撒娇学妹 2.0",
    "zh_female_tianmeixiaoyuan_uranus_bigtts": "甜美小源 2.0",
    "zh_female_tianmeitaozi_uranus_bigtts": "甜美桃子 2.0",
    "zh_female_shuangkuaisisi_uranus_bigtts": "爽快思思 2.0",
    "zh_female_peiqi_uranus_bigtts": "佩奇猪 2.0",
    "zh_female_linjianvhai_uranus_bigtts": "邻家女孩 2.0",
    "zh_male_shaonianzixin_uranus_bigtts": "少年梓辛 2.0",
    "zh_male_sunwukong_uranus_bigtts": "猴哥 2.0",
    "zh_female_yingyujiaoxue_uranus_bigtts": "Tina老师 2.0",
    "zh_female_kefunvsheng_uranus_bigtts": "暖阳女声 2.0",
    "zh_female_xiaoxue_uranus_bigtts": "儿童绘本 2.0",
    "zh_male_dayi_uranus_bigtts": "大壹 2.0",
    "zh_female_mizai_uranus_bigtts": "黑猫侦探社咪仔 2.0",
    "zh_female_jitangnv_uranus_bigtts": "鸡汤女 2.0",
    "zh_female_meilinvyou_uranus_bigtts": "魅力女友 2.0",
    "zh_female_liuchangnv_uranus_bigtts": "流畅女声 2.0",
    "zh_male_ruyayichen_uranus_bigtts": "儒雅逸辰 2.0",
    "zh_female_wenroumama_uranus_bigtts": "温柔妈妈 2.0",
    "zh_male_jieshuoxiaoming_uranus_bigtts": "解说小明 2.0",
    "zh_female_tvbnv_uranus_bigtts": "TVB女声 2.0",
    "zh_male_yizhipiannan_uranus_bigtts": "译制片男 2.0",
    "zh_female_qiaopinv_uranus_bigtts": "俏皮女声 2.0",
    "zh_female_zhishuaiyingzi_uranus_bigtts": "直率英子 2.0",
    "zh_male_linjiananhai_uranus_bigtts": "邻家男孩 2.0",
    "zh_male_silang_uranus_bigtts": "四郎 2.0",
    "zh_male_ruyaqingnian_uranus_bigtts": "儒雅青年 2.0",
    "zh_male_qingcang_uranus_bigtts": "擎苍 2.0",
    "zh_male_xionger_uranus_bigtts": "熊二 2.0",
    "zh_female_yingtaowanzi_uranus_bigtts": "樱桃丸子 2.0",
    "zh_male_wennuanahu_uranus_bigtts": "温暖阿虎 2.0",
    "zh_male_naiqimengwa_uranus_bigtts": "奶气萌娃 2.0",
    "zh_female_popo_uranus_bigtts": "婆婆 2.0",
    "zh_female_gaolengyujie_uranus_bigtts": "高冷御姐 2.0",
    "zh_male_aojiaobazong_uranus_bigtts": "傲娇霸总 2.0",
    "zh_male_lanyinmianbao_uranus_bigtts": "懒音绵宝 2.0",
    "zh_male_fanjuanqingnian_uranus_bigtts": "反卷青年 2.0",
    "zh_female_wenroushunv_uranus_bigtts": "温柔淑女 2.0",
    "zh_female_gufengshaoyu_uranus_bigtts": "古风少御 2.0",
    "zh_male_huolixiaoge_uranus_bigtts": "活力小哥 2.0",
    "zh_male_baqiqingshu_uranus_bigtts": "霸气青叔 2.0",
    "zh_male_xuanyijieshuo_uranus_bigtts": "悬疑解说 2.0",
    "zh_female_mengyatou_uranus_bigtts": "萌丫头 2.0",
    "zh_female_tiexinnvsheng_uranus_bigtts": "贴心女声 2.0",
    "zh_female_jitangmei_uranus_bigtts": "鸡汤妹妹 2.0",
    "zh_male_cixingjieshuonan_uranus_bigtts": "磁性解说男声 2.0",
    "zh_male_liangsangmengzai_uranus_bigtts": "亮嗓萌仔 2.0",
    "zh_female_kailangjiejie_uranus_bigtts": "开朗姐姐 2.0",
    "zh_male_gaolengchenwen_uranus_bigtts": "高冷沉稳 2.0",
    "zh_male_shenyeboke_uranus_bigtts": "深夜播客 2.0",
    "zh_male_lubanqihao_uranus_bigtts": "鲁班七号 2.0",
    "zh_female_jiaochuannv_uranus_bigtts": "娇喘女声 2.0",
    "zh_female_linxiao_uranus_bigtts": "林潇 2.0",
    "zh_female_lingling_uranus_bigtts": "玲玲姐姐 2.0",
    "zh_female_chunribu_uranus_bigtts": "春日部姐姐 2.0",
    "zh_male_tangseng_uranus_bigtts": "唐僧 2.0",
    "zh_male_zhuangzhou_uranus_bigtts": "庄周 2.0",
    "zh_male_kailangdidi_uranus_bigtts": "开朗弟弟 2.0",
    "zh_male_zhubajie_uranus_bigtts": "猪八戒 2.0",
    "zh_female_ganmaodianyin_uranus_bigtts": "感冒电音姐姐 2.0",
    "zh_female_chanmeinv_uranus_bigtts": "谄媚女声 2.0",
    "zh_female_nvleishen_uranus_bigtts": "女雷神 2.0",
    "zh_female_qinqienv_uranus_bigtts": "亲切女声 2.0",
    "zh_male_kuailexiaodong_uranus_bigtts": "快乐小东 2.0",
    "zh_male_kailangxuezhang_uranus_bigtts": "开朗学长 2.0",
    "zh_male_youyoujunzi_uranus_bigtts": "悠悠君子 2.0",
    "zh_female_wenjingmaomao_uranus_bigtts": "文静毛毛 2.0",
    "zh_female_zhixingnv_uranus_bigtts": "知性女声 2.0",
    "zh_male_qingshuangnanda_uranus_bigtts": "清爽男大 2.0",
    "zh_male_yuanboxiaoshu_uranus_bigtts": "渊博小叔 2.0",
    "zh_male_yangguangqingnian_uranus_bigtts": "阳光青年 2.0",
    "zh_female_qingchezizi_uranus_bigtts": "清澈梓梓 2.0",
    "zh_female_tianmeiyueyue_uranus_bigtts": "甜美悦悦 2.0",
    "zh_female_xinlingjitang_uranus_bigtts": "心灵鸡汤 2.0",
    "zh_male_wenrouxiaoge_uranus_bigtts": "温柔小哥 2.0",
    "zh_female_roumeinvyou_uranus_bigtts": "柔美女友 2.0",
    "zh_male_dongfanghaoran_uranus_bigtts": "东方浩然 2.0",
    "zh_female_wenrouxiaoya_uranus_bigtts": "温柔小雅 2.0",
    "zh_male_tiancaitongsheng_uranus_bigtts": "天才童声 2.0",
    "zh_female_wuzetian_uranus_bigtts": "武则天 2.0",
    "zh_female_gujie_uranus_bigtts": "顾姐 2.0",
    "zh_male_guanggaojieshuo_uranus_bigtts": "广告解说 2.0",
    "zh_female_shaoergushi_uranus_bigtts": "少儿故事 2.0",
    "zh_female_vv_jupiter_bigtts": "zh_female_vv_jupiter_bigtts",
    "zh_female_xiaohe_jupiter_bigtts": "小何",
    "zh_male_yunzhou_jupiter_bigtts": "云舟",
    "zh_male_xiaotian_jupiter_bigtts": "小天",
    "zh_male_lengkugege_emo_v2_mars_bigtts": "冷酷哥哥（多情感）",
    "zh_female_tianxinxiaomei_emo_v2_mars_bigtts": "甜心小美（多情感）",
    "zh_male_guangzhoudege_emo_mars_bigtts": "广州德哥（多情感）",
    "zh_male_jingqiangkanye_emo_mars_bigtts": "京腔侃爷（多情感）",
    "zh_female_linjuayi_emo_v2_mars_bigtts": "邻居阿姨（多情感）",
    "zh_male_yourougongzi_emo_v2_mars_bigtts": "优柔公子（多情感）",
    "zh_male_ruyayichen_emo_v2_mars_bigtts": "儒雅男友（多情感）",
    "zh_male_junlangnanyou_emo_v2_mars_bigtts": "俊朗男友（多情感）",
    "zh_male_beijingxiaoye_emo_v2_mars_bigtts": "北京小爷（多情感）",
    "zh_female_roumeinvyou_emo_v2_mars_bigtts": "柔美女友（多情感）",
    "zh_male_yangguangqingnian_emo_v2_mars_bigtts": "阳光青年（多情感）",
    "zh_female_meilinvyou_emo_v2_mars_bigtts": "魅力女友（多情感）",
    "zh_female_shuangkuaisisi_emo_v2_mars_bigtts": "爽快思思（多情感）",
    "zh_male_shenyeboke_emo_v2_mars_bigtts": "深夜播客（多情感）",
    "zh_female_yingyujiaoyu_mars_bigtts": "Tina老师",
    "zh_female_qinqienvsheng_moon_bigtts": "亲切女声",
    "zh_male_qingyiyuxuan_mars_bigtts": "阳光阿辰",
    "zh_male_xudong_conversation_wvae_bigtts": "快乐小东",
    "zh_female_tianmeitaozi_mars_bigtts": "甜美桃子",
    "zh_female_qingxinnvsheng_mars_bigtts": "清新女声",
    "zh_female_zhixingnvsheng_mars_bigtts": "知性女声",
    "zh_male_qingshuangnanda_mars_bigtts": "清爽男大",
    "zh_female_linjianvhai_moon_bigtts": "邻家女孩",
    "zh_male_yuanboxiaoshu_moon_bigtts": "渊博小叔",
    "zh_male_yangguangqingnian_moon_bigtts": "阳光青年",
    "zh_female_tianmeixiaoyuan_moon_bigtts": "甜美小源",
    "zh_female_qingchezizi_moon_bigtts": "清澈梓梓",
    "zh_male_jieshuoxiaoming_moon_bigtts": "解说小明",
    "zh_female_kailangjiejie_moon_bigtts": "开朗姐姐",
    "zh_male_linjiananhai_moon_bigtts": "邻家男孩",
    "zh_female_tianmeiyueyue_moon_bigtts": "甜美悦悦",
    "zh_female_xinlingjitang_moon_bigtts": "心灵鸡汤",
    "zh_male_wenrouxiaoge_mars_bigtts": "温柔小哥",
    "zh_female_cancan_mars_bigtts": "灿灿/Shiny",
    "zh_female_shuangkuaisisi_moon_bigtts": "爽快思思/Skye",
    "zh_male_wennuanahu_moon_bigtts": "温暖阿虎/Alvin",
    "zh_male_shaonianzixin_moon_bigtts": "少年梓辛/Brayan",
    "zh_female_yueyunv_mars_bigtts": "粤语小溏",
    "zh_male_yuzhouzixuan_moon_bigtts": "豫州子轩",
    "zh_female_daimengchuanmei_moon_bigtts": "呆萌川妹",
    "zh_male_guangxiyuanzhou_moon_bigtts": "广西远舟",
    "zh_male_zhoujielun_emo_v2_mars_bigtts": "双节棍小哥",
    "zh_female_wanwanxiaohe_moon_bigtts": "湾湾小何",
    "zh_female_wanqudashu_moon_bigtts": "湾区大叔",
    "zh_male_guozhoudege_moon_bigtts": "广州德哥",
    "zh_male_haoyuxiaoge_moon_bigtts": "浩宇小哥",
    "zh_male_beijingxiaoye_moon_bigtts": "北京小爷",
    "zh_male_jingqiangkanye_moon_bigtts": "京腔侃爷/Harmony",
    "zh_female_meituojieer_moon_bigtts": "妹坨洁儿",
    "zh_male_naiqimengwa_mars_bigtts": "奶气萌娃",
    "zh_female_popo_mars_bigtts": "婆婆",
    "zh_female_gaolengyujie_moon_bigtts": "高冷御姐",
    "zh_male_aojiaobazong_moon_bigtts": "傲娇霸总",
    "zh_female_meilinvyou_moon_bigtts": "魅力女友",
    "zh_male_shenyeboke_moon_bigtts": "深夜播客",
    "zh_female_sajiaonvyou_moon_bigtts": "柔美女友",
    "zh_female_yuanqinvyou_moon_bigtts": "撒娇学妹",
    "zh_male_dongfanghaoran_moon_bigtts": "东方浩然",
    "zh_male_M100_conversation_wvae_bigtts": "外语音色",
    "zh_female_maomao_conversation_wvae_bigtts": "文静毛毛",
    "zh_female_wenrouxiaoya_moon_bigtts": "温柔小雅",
    "zh_male_tiancaitongsheng_mars_bigtts": "天才童声",
    "zh_male_sunwukong_mars_bigtts": "猴哥",
    "zh_male_xionger_mars_bigtts": "熊二",
    "zh_female_peiqi_mars_bigtts": "佩奇猪",
    "zh_female_wuzetian_mars_bigtts": "武则天",
    "zh_female_gujie_mars_bigtts": "顾姐",
    "zh_female_yingtaowanzi_mars_bigtts": "樱桃丸子",
    "zh_male_chunhui_mars_bigtts": "广告解说",
    "zh_female_shaoergushi_mars_bigtts": "少儿故事",
    "zh_male_silang_mars_bigtts": "四郎",
    "zh_female_qiaopinvsheng_mars_bigtts": "俏皮女声",
    "zh_male_lanxiaoyang_mars_bigtts": "懒音绵宝",
    "zh_male_dongmanhaimian_mars_bigtts": "亮嗓萌仔",
    "zh_female_jitangmeimei_mars_bigtts": "鸡汤妹妹/Hope",
    "zh_female_tiexinnvsheng_mars_bigtts": "贴心女声/Candy",
    "zh_female_mengyatou_mars_bigtts": "萌丫头/Cutey",
    "zh_male_changtianyi_mars_bigtts": "悬疑解说",
    "zh_male_ruyaqingnian_mars_bigtts": "儒雅青年",
    "zh_male_baqiqingshu_mars_bigtts": "霸气青叔",
    "zh_male_qingcang_mars_bigtts": "擎苍",
    "zh_male_yangguangqingnian_mars_bigtts": "活力小哥",
    "zh_female_gufengshaoyu_mars_bigtts": "古风少御",
    "zh_female_wenroushunv_mars_bigtts": "温柔淑女",
    "zh_male_fanjuanqingnian_mars_bigtts": "反卷青年",
}


def voices_for(provider: str) -> dict:
    """给某个语音厂家返回可选音色表。优先用自动抓来的官方表，没有就用内置。"""
    try:
        from ..core import autocatalog
        fallback = BAILIAN_VOICES if provider == "bailian" else DOUBAO_VOICES
        return autocatalog.cached_voices(provider, fallback)
    except Exception:
        return dict(BAILIAN_VOICES) if provider == "bailian" else dict(DOUBAO_VOICES)


def _synthesize_bailian(text: str, key: str, voice: str, **kw) -> bytes | None:
    """阿里百炼非实时语音合成：POST SpeechSynthesizer 拿音频 URL，再下载字节。

    两个坑（2026-12-01 实测）：
    1. 返回的音频 URL 可能是 http:// OSS 域名，强制改 https，否则容易被拦/超时；
    2. 用 Authorization Bearer 头再去取一次音频，部分地域要带，带上无害。
    """
    from ..core.safe import log_exc as _log_exc
    if not voice:
        voice = BAILIAN_DEFAULT_VOICE
    # fmt="opus" 只在「发到飞书当语音条」这条路上用。
    # 2026-12-06 实测：百炼 qwen-audio-3.1-tts-flash 给 format=opus 时返回的是
    # 标准 Ogg 容器（头 4 字节 OggS），ffmpeg 解出来是 opus/48000Hz/单声道，
    # 飞书 file_type=opus 直接收。采样率写 24000 也照样出 48k，这里如实写 48000。
    fmt = str(kw.get("fmt") or "mp3")
    payload = {"model": BAILIAN_MODEL, "input": {
        "text": text, "voice": voice, "format": fmt,
        "sample_rate": 48000 if fmt == "opus" else 24000}}
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    resp = httpx.post(BAILIAN_TTS_URL, json=payload, headers=headers, timeout=30)
    resp.raise_for_status()
    obj = resp.json()
    url = (((obj.get("output") or {}).get("audio") or {}).get("url") or "")
    if not url:
        _log_exc('bailian.tts', RuntimeError('没拿到音频地址：' + str(obj)[:200]))
        return None
    if url.startswith("http://"):
        url = "https://" + url[len("http://"):]
    audio = httpx.get(url, headers={"Authorization": f"Bearer {key}"}, timeout=30)
    audio.raise_for_status()
    if len(audio.content) < 100:
        _log_exc('bailian.tts', RuntimeError('音频太小 %d 字节' % len(audio.content)))
        return None
    return audio.content


def _synthesize_doubao(text: str, key: str, speaker: str, emotion: str = "calm",
                       fmt: str = "mp3", timeout: float = 30) -> bytes | None:
    """豆包 openspeech 单向流式（原实现）。Resource-Id 按音色版本自动选。

    timeout 给音色探测用：180 个音色逐个试，不能每个都等 30 秒。
    """
    if not key or not speaker:
        return None
    # 豆包的 ogg_opus 只认 48000；mp3 仍走 24000，别动本地播放那条路。
    opus = str(fmt) == "opus"
    ap = {"format": "ogg_opus" if opus else "mp3",
          "sample_rate": 48000 if opus else 24000}
    emo = EMOTION_TTS.get(emotion, "")
    if emo:
        ap["emotion"] = emo
        ap["emotion_scale"] = 3
    payload = {"req_params": {"text": text, "speaker": speaker, "audio_params": ap}}
    headers = {
        "X-Api-Key": key, "X-Api-Resource-Id": resource_for(speaker),
        "X-Api-Request-Id": uuid.uuid4().hex, "Content-Type": "application/json",
    }
    resp = httpx.post(config.voice_tts_url, json=payload, headers=headers, timeout=timeout)
    resp.raise_for_status()
    return _parse_audio(resp.text)


def synthesize(text: str, emotion: str = "calm", fmt: str = "mp3") -> bytes | None:
    """合成语音，默认返回 mp3 字节；fmt="opus" 返回 Ogg Opus，供飞书语音条用。

    两条路分开是有原因的：本地播放 / 语音气泡全都按 mp3 走（bubble.py 靠
    MP3 帧头估时长），绝不能因为要给飞书发语音条就把全局格式改掉。
    """
    conf = _voice_conf()
    prov, key, speaker = conf["provider"], conf["key"], conf["speaker"]
    if not key:
        return None
    try:
        if prov == "bailian":
            return _synthesize_bailian(text, key, speaker, fmt=fmt)
        if prov == "system":
            return None          # 系统语音由前端 speechSynthesis 直接读，不走服务端
        return _synthesize_doubao(text, key, speaker, emotion, fmt=fmt)
    except Exception as e:
        from ..core.safe import log_exc as _log_exc
        _log_exc('tts.synthesize.' + prov, e)
        return None


def check_voice(provider: str, key: str, speaker: str = "") -> dict:
    """验证语音 key 能不能用。不写库。

    百炼：key 和文字大模型是同一个（同一个百炼账号）。这里只探 key 有效性，
    不做真实合成——真合成要下载返回的音频 URL，那个 URL 在某些网络下取不到，
    会被误报成「连不上」（2026-12-01 用户实测：千问 key 填百炼语音连不上）。
    豆包没有轻量探测接口，仍走极短合成。音色对不对留到真播报时提示。

    2026-12-01 补的三处：
    1. key / speaker 传空就用该家已存的（换音色时不必重贴 Key）；
    2. 先看 Key 形状：百炼是 sk- 开头、火山（豆包）不是 —— 填错家会直接
       报 401，以前一律显示「连不上（HTTPStatusError）」，看不出是填错 Key；
    3. HTTP 报错把火山原话带出来，并按音色版本对一下 Resource-Id。
    """
    provider = (provider or "doubao").strip()
    key = (key or "").strip() or key_for(provider)
    speaker = (speaker or "").strip() or speaker_for(provider)
    if speaker and not speaker_matches_provider(provider, speaker):
        # 老库跨厂家留下的音色，不能拿去这家试；回退到这家自己的音色
        speaker = speaker_for(provider)
    if provider == "system":
        return {"ok": True, "message": "系统语音不用填 Key"}
    if not key:
        if provider == "doubao":
            return {"ok": False, "message": "豆包语音还没填 Key：去火山引擎控制台 → 语音合成大模型，复制 App Key 填进来（百炼的 sk- Key 不能用在这家）"}
        return {"ok": False, "hard": True, "message": "先把语音 API Key 粘进来"}
    # Key 形状先挡一道：两家 Key 不通用，混填是最常见的「跑不通」
    if provider == "doubao" and key.startswith("sk-"):
        return {"ok": False, "hard": True, "message": "这是阿里百炼的 Key（sk- 开头），豆包语音要用火山引擎控制台的 Key；两家 Key 不通用，填错必然 401"}
    if provider == "bailian" and not key.startswith("sk-"):
        return {"ok": False, "hard": True, "message": "百炼（阿里云）的 Key 是 sk- 开头，和文字模型用同一个；现在这串不像百炼 Key"}
    if provider == "bailian":
        # 用只读的模型列表探 key：百炼兼容口，和文字模型同一个 key
        try:
            resp = httpx.get(
                "https://dashscope.aliyuncs.com/compatible-mode/v1/models",
                headers={"Authorization": f"Bearer {key}"}, timeout=15.0)
        except httpx.TimeoutException:
            return {"ok": False, "message": "等太久没回，网络或代理有问题"}
        except Exception as e:
            return {"ok": False, "message": f"连不上（{type(e).__name__}）"}
        if resp.status_code in (401, 403):
            return {"ok": False, "hard": True, "message": "key 不对或没权限，确认是不是百炼控制台的 sk- 开头 Key"}
        if resp.status_code >= 400:
            return {"ok": False, "hard": resp.status_code in (400, 401, 403, 404, 429),
                "message": f"服务端回了 {resp.status_code}，稍后再试"}
        return {"ok": True, "message": "通了（同一个百炼 Key，文字和语音都能用）"}
    # 豆包：极短合成验证
    if not speaker:
        # Key 本身没问题，只是还没选音色。Key 先收下，别让用户卡在「填了 Key 还是灰的」
        return {"ok": True, "need_speaker": True,
                "message": "Key 能用了，接着点「展开」挑一个音色（挑完会自动验证）"}
    try:
        audio = _synthesize_doubao("你好", key, speaker)
    except httpx.HTTPStatusError as e:
        body = ""
        code = 0
        try:
            body = (e.response.text or "").strip().replace("\n", " ")[:240]
            obj = jsonlib.loads(body)
            header = obj.get("header") or {}
            code = int(header.get("code") or obj.get("code") or 0)
        except Exception:
            pass
        res = resource_for(speaker)
        # 45000030 / 403：不是 Key 坏了，是这档资源没开通。以前把火山原文
        # 整段甩给用户，看不懂；现在直接说人话，并给出下一步。
        if code == 45000030 or e.response.status_code == 403:
            if res == "seed-tts-1.0":
                msg = ("这个音色是豆包 1.0 代，当前火山 Key 没开通「语音合成 1.0」资源。"
                       "换一个名字后面带「· 2.0」的音色；或者去火山引擎控制台开通 1.0。")
            else:
                msg = (f"当前火山 Key 没开通 {res} 这档资源（错误码 45000030）。"
                       "换一个 2.0 音色；或者去控制台开通对应服务。")
            return {"ok": False, "hard": True, "code": code or 45000030,
                    "resource": res, "message": msg, "detail": body}
        if e.response.status_code == 401 or code == 401:
            return {"ok": False, "hard": True, "code": 401,
                    "message": "火山 Key 无效或没权限：确认复制的是豆包语音控制台的 API Key，且项目没切错。"}
        if e.response.status_code == 429:
            return {"ok": False, "code": 429, "message": "火山限流了，等几秒再试。"}
        return {"ok": False,
                "hard": e.response.status_code in (400, 401, 403, 404, 429),
                "code": code or e.response.status_code,
                "resource": res,
                "message": f"火山回了 {e.response.status_code}：{body or '没给原因'}｜"
                           f"音色 {speaker} 按 {res} 试的",
                "detail": body}
    except Exception as e:
        return {"ok": False, "message": f"连不上（{type(e).__name__}）"}
    if audio:
        return {"ok": True, "message": "通了"}
    return {"ok": False, "hard": True, "message": "没合成出声音：音色 ID 不对或没开通，检查后重试"}


def _parse_audio(text: str) -> bytes | None:
    """解析流式响应：可能是单个 JSON，也可能是多行 JSON chunk，拼接所有 base64 音频片段。"""
    text = text.strip()
    if not text:
        return None
    chunks: list[str] = []

    def _collect(obj) -> bool:
        if isinstance(obj, dict) and obj.get("code") == 0 and obj.get("data"):
            chunks.append(obj["data"])
            return True
        return False

    try:
        obj = jsonlib.loads(text)
        _collect(obj)
    except jsonlib.JSONDecodeError:
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                _collect(jsonlib.loads(line))
            except jsonlib.JSONDecodeError:
                continue
    if not chunks:
        return None
    return base64.b64decode("".join(chunks))
