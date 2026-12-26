# -*- coding: utf-8 -*-
"""文风指纹：把「像不像」从形容词变成四张可复算的硬清单。

为什么需要这个工具
------------------
《文风控制台》只给出十维**宏观比例**（句长、段长、对话占比……）。这些比例能约束
节奏，但**不承载辨识度**：任何作者都可能「平均句长 22 字、对话占 24%」。实测
《天蚕土豆三部曲》交付包即栽在这里——产物里写的可执行控制是「用短段落保持阅读
流畅」「用副词精确限定动作」，属通用写作教材级规则，给任何作者都成立，因此谁都不像。

真正决定「像不像」的是三样东西，本工具逐样从原文机械提取：

  1. **必现词表** —— 这位作者反复用的实词/短语（不是「比例」，是**具体的词**）
  2. **句式骨架** —— 段落怎么开头、怎么收尾、多长、句末怎么标
  3. **禁用词表** —— 本书几乎不用的一批通用书面腔（AI 写起来最容易带进来的）
  4. **样本库** —— 跨章复现的短语与骨架，带出处定位

方法
----
- 短语发现：汉字 n-gram（2–5）+ **PMI 内部凝聚度 + 左右邻字熵** 无监督过滤。
  纯频次会捞出「个人」「一个」这类无信息串；PMI 保证「这几个字黏在一起不是巧合」，
  左右熵保证「它两侧能自由搭配、是独立单位」。两道闸门合起来才近似「词」。
- 计数加速：Apriori 剪枝——长 gram 的前缀短 gram 频次必然不低于它，故只从
  已过阈值的短 gram 扩展，不必统计全部 n-gram（4M 汉字全量统计会吃掉数 GB）。

口径与诚实边界
--------------
- 本工具产出的是**统计与素材文件**，不是结论条目，**不进入「证据可追溯率」分母**。
- 短语发现是启发式：低频标志词会漏、书名/人名的组合可能混入。**输出表仅供人工
  复核后写入 `文风DNA.md`，不得直接当作者签名声称。**
- 默认只取前 N 汉字（统计量在百万字级已收敛）；要全书请显式给 `--max-chars 0`。

用法
----
    python 文风指纹.py --source "斗破苍穹.txt" --book 斗破苍穹 --author 天蚕土豆 \
        --out "文风指纹.md" --samples "样本库.md"

    --max-chars 0        全书（慢，长书建议保留默认 120 万）
    --top-phrases 60     必现词表条数
"""

import argparse
import collections
import importlib.util
import json
import math
import os
import re
import statistics
import sys

CJK = re.compile(r"[\u4e00-\u9fff]")
SEP = "\x00"


def load_module(fname, modname):
    here = os.path.dirname(os.path.abspath(__file__))
    spec = importlib.util.spec_from_file_location(modname, os.path.join(here, fname))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


SPLIT = load_module("篇章切片.py", "wfp_splitter")
EXCL = load_module("排他性检验.py", "wfp_exclusive")


# --------------------------------------------------------------------------
# 禁用词库：AI 腔 / 通用书面套话 / 不该出现在本类型的现代词
# 判定方式不是「这些词不好」，而是**本书实测频次**——本书不用，写作时就该禁。
#
# 每条为 (词, 替换建议)。替换建议是**动作指引**，不是同义词：
# 单纯禁用会把模型逼向更平的通用腔，必须同时告诉它「换成什么」。
# 替换优先从本书「必现词表」取同类词；表内给的是当没有同类词时的兜底写法。
# --------------------------------------------------------------------------
BANNED_TIERS = collections.OrderedDict([
    ("通用书面腔（AI 最容易带入）", [
        ("如诗如画", "删；写具体景物，不写评语"),
        ("美轮美奂", "删；写器物与光线的具体样子"),
        ("叹为观止", "删；用人物反应替代"),
        ("令人叹为观止", "删；用人物反应替代"),
        ("淋漓尽致", "删；写具体打到什么程度"),
        ("不言而喻", "删；直接陈述事实"),
        ("油然而生", "删；写触发它的那个动作"),
        ("如梦初醒", "改「一怔」或「回过神来」"),
        ("意味深长", "删；写表情或停顿本身"),
        ("岁月静好", "删；写具体的一段日常"),
        ("无与伦比", "删；写出比较对象"),
        ("别具一格", "删；写出具体差异在哪"),
        ("总而言之", "删；直接下判断"),
        ("由此可见", "删；直接给结论"),
        ("值得一提的是", "删；直接说那件事"),
        ("不得不说", "删"),
        ("不禁", "改具体动作，如「手一抖」"),
        ("不知所措", "写具体反应，不写状态词"),
        ("如释重负", "改「长出一口气」"),
        ("不寒而栗", "写身体反应，如「后背一凉」"),
        ("惊心动魄", "删；写事件本身"),
        ("毛骨悚然", "写身体反应"),
        ("令人毛骨悚然", "写身体反应"),
        ("美不胜收", "删；写具体景物"),
        ("浑然一体", "删"),
        ("相得益彰", "删"),
        ("恰如其分", "删"),
        ("引人入胜", "删"),
    ]),
    ("描写腔（模板化 AI 描写）", [
        ("空气中弥漫着", "删；直接写气味从哪来"),
        ("弥漫着", "删；直接写气味从哪来"),
        ("散发出", "写具体动作或状态"),
        ("眼中闪过一丝", "删；写眼睛具体做了什么"),
        ("嘴角勾起一抹", "删；写嘴部具体动作"),
        ("眼神深邃", "删；写眼神在看什么"),
        ("意味深长地", "删；写停顿或动作"),
        ("若有所思地", "删；写具体动作"),
        ("静静地", "删"),
        ("轻轻地", "删"),
        ("深深地", "删"),
        ("缓缓地", "改「慢慢」或直接删"),
        ("仿佛时间静止", "删"),
        ("宛如一幅", "删"),
        ("恍如隔世", "删"),
        ("五味杂陈", "写具体是哪些情绪"),
    ]),
    ("现代网络词（异界/古风不该有）", [
        ("内卷", "删（该类型不适用）"),
        ("破防", "删（该类型不适用）"),
        ("情绪价值", "删（该类型不适用）"),
        ("治愈系", "删（该类型不适用）"),
        ("天花板", "删（该类型不适用）"),
        ("拉满", "删（该类型不适用）"),
        ("上头", "删（该类型不适用）"),
        ("出圈", "删（该类型不适用）"),
        ("社死", "删（该类型不适用）"),
        ("打工人", "删（该类型不适用）"),
        ("躺平", "删（该类型不适用）"),
        ("佛系", "删（该类型不适用）"),
        ("复盘", "删（该类型不适用）"),
        ("闭环", "删（该类型不适用）"),
        ("赋能", "删（该类型不适用）"),
        ("颗粒度", "删（该类型不适用）"),
    ]),
])

# 判定分档（每千字频次）
# §3.3 用：与 `排他性检验.SENT_SPLIT` 同一套字符，但**捕获**分隔符。
_SENT_KEEP = re.compile(r"([。！？!?…\.]+)")

# §3.4b 用：这些字开头的 2–3 字组合几乎不可能是人名。
_STOP_HEAD = set("的了在是就都也又很还不没有这那个一上下中里外前后之其而且但如果因为所以虽然"
                 "被把将从对向于以为所则即乃皆悉俱每各自本此该彼哪啥谁多少几两三四五六七八九十"
                 "百千万你我他她它咱您当随闻言见听想说道问答走来看去来回起落坐站转抬低点摇叹笑"
                 "哭怒愣怔皱咬伸缩望盯瞥扫接顿略猛稍隐片整半静寂沉突骤渐")
_STOP_HEAD |= set("的了着过地得是在有和与就都也又还很更最不没无")


def baseline_words(explicit=None):
    """通用词基线的词集合；拿不到就返回空集（判名会偏松，但不报错）。"""
    try:
        pr = load_module("专名识别.py", "proper_noun_detector")
        words, _names, _path = pr.load_baseline(explicit)
        return set(words.keys()) if hasattr(words, "keys") else set(words)
    except Exception:
        return set()


def find_names(head, base_words=None, top=30):
    """从段首频次表里反推主导人名（§3.4b 用）。

    四条同时满足才算：① 同一 2–3 字开头在 Top30 段首里被 ≥2 条共享、累计频次 ≥6；
    ② 不在通用词基线里（基线收「闻言」「微微」「目光」这类普通词，不收人名）；
    ③ 首字不在 _STOP_HEAD；④ 它后面接的字 ≥2 种（「徐凤」后只接「年」→ 不成立，
    「徐凤年」后什么都接 → 成立）。这条判据不依赖任何外部专名表，可复算。
    """
    base = base_words or set()
    stat = {}
    for g, v in head.most_common(top):
        for k in (2, 3):
            if len(g) < k:
                continue
            p = g[:k]
            if p[0] in _STOP_HEAD or p in base:
                continue
            rec = stat.setdefault(p, [0, 0, set()])
            rec[0] += 1
            rec[1] += v
            if len(g) > k:
                rec[2].add(g[k])
    cand = [(p, a, b) for p, (a, b, nxt) in stat.items()
            if a >= 2 and b >= 6 and len(nxt) >= 2]
    cand.sort(key=lambda x: (len(x[0]), -x[2]))   # 短名优先：先认「萧炎」，不再认「萧炎微」
    names = []
    for p, _a, _b in cand:
        if any(p.startswith(q) for q in names):
            continue
        names.append(p)
    return names


def mask_names(text, names):
    """把串内所有专名换成等长 ○（长名优先，避免「萧炎」先吃掉「萧炎哥哥」）。"""
    if not names:
        return text
    pat = re.compile("|".join(re.escape(n) for n in sorted(names, key=len, reverse=True)))
    return pat.sub(lambda m: "○" * len(m.group(0)), text)


FREQ_BAN = 0.02       # 低于此：本书基本不用 → 写作禁用
FREQ_CARE = 0.30      # 低于此：本书很少用 → 慎用


# --------------------------------------------------------------------------
# 皮肤五件套：语域 / 对话动词 / 标点密度 / 时间词 / 段落节奏
# 这五类是「语言皮」的成套体现——只取其中一类会串味，必须成套加载（见
# 参考规范/原文锚点规范.md 第八节）。它们不承载内容，只承载读起来像不像。
# --------------------------------------------------------------------------
# 口语标记（B 层代理：按显式词表计，未分词，属启发式）
ORAL_MARKERS = frozenset("""
吧 呢 啊 啦 嘛 哦 嗯 呀 呗 喂 哎 唉 哈 嘿 哎哟 嗨 咋 啥 甭 俺 咱
罢了 算了 得了 也罢 不成 不成想 老头儿 丫头 小子 家伙 混账 该死
""".split())
# 书面 / 文言标记
LITERARY_MARKERS = frozenset("""
之 其 乃 亦 矣 焉 哉 兮 岂 莫 弗 皆 咸 悉 甚 颇 殊 尤 尚 苟
是以 是故 故而 继而 因而 纵然 诚然 果然 何曾 何等 何以 岂非 岂料
岂知 莫非 未尝 无乃 尚且 遂 故 方 盖
""".split())

# ---- 去 AI 腔三件（2026-10-22 接入，来源与取舍见 SKILL.md「去 AI 腔判据」） ----
# 判据来源：larashero3-dotcom/lieflat-less-ai-tone 的 283 万字对照研究
#   （629 篇 / 95,551 句，生成侧五模型各 60 篇）+ op7418/Humanizer-zh 的中文补充。
# 收与不收一律以**本书原文实测**为准，不直接采信对方阈值：对方语料是议论文体，
# 网文基率完全不同（实测「段首零主语评论」辰东原文最高 7.61%，
# 而该研究给的人类值是 0.14%——差 50 倍，直接套用会把原著自己判成 AI）。
#
# ① 翻案腔「不是 A，而是 B」：该研究实测 AI 0.73 / 人类 0.22（3.4 倍）。
#    本书原文 24 篇锚点 0–4.1/万字 → 判据线由本书基准推出，不写死。
#    2026-10-22 扩了三种同义变体（「这不是…这就是」「与其说…更像」「不在于…在于」），
#    **刻意不含「不是 X，是 Y」**——实测原著 8.1/万字（对照组 0），那是辰东自己的转折句式，
#    抓它等于把作者风格判成 AI 腔。
FANAN_RE = re.compile(
    r"不是[^，。！？…]{1,20}[，]?而是|并非[^，。！？…]{1,20}[，]?而是"
    r"|这不是[^，。！？…]{1,20}[，]?这(?:就)?是"
    r"|与其说[^。！？…]{1,25}(?:不如|更像|倒不如)"
    r"|不在于[^。！？…]{1,20}(?:而)?在于")
# ①b 抽象收尾（2026-10-22）：把情绪/意义包装成名词收束句子。
#    原著 0–8.1/万字，AI 腔对照组 317.5 —— 40 倍区分，是本轮最强的一条。
ABS_TAIL_RE = re.compile(
    r"一种[^，。！？…]{0,14}?(?:感觉|情绪|力量|滋味|东西|气氛|悲伤|孤独|恐惧|温暖|感动)"
    r"|(?:涌上|蔓延|弥漫|笼罩|升腾)(?:心头|全身|四周|心间)")
# ①c 说不清式（2026-10-22）：「难以名状」「说不清道不明」「莫名的」——
#    作者不写「是什么」，只写「说不清是什么」。原著 0–8.1，对照组 317.5。
VAGUE_RE = re.compile(r"(?:难以名状|说不清|道不明|莫名的|说不出的)")
# ④ 故事层两项（2026-10-22 第三批）。文本层判据管「句子像不像 AI」，
#    这两项管「故事是不是 AI 编的」——买家真正骂的「一看就是 AI 写的」，大半在这里。
#    实测原著 24 篇锚点：顿悟 0–4.1/万字、巧合 0–4.1/万字；
#    AI 腔对照组 75.2 / 225.6（18 倍 / 55 倍）。
#    **「竟然」「居然」刻意不算巧合**：原著最高 28.7/万字，那本来就是辰东的高频词，
#    算进去会把作者习惯判成 AI 腔。
EPIPHANY_RE = re.compile(r"终于(?:明白|懂了|知道)|这才明白|恍然大悟|忽然明白"
                         r"|明白过来|瞬间明白|一下子明白|总算明白")
COINCIDENCE_RE = re.compile(r"正好|恰好|正巧|凑巧|碰巧|没想到|不料|偏偏")
# ② 拟人化喻体（用抽象概念做喻体）：该研究实测 AI 0.018 / 人类 0.002（7.3 倍），
#    是「比喻包装抽象概念」这一条唯一被证实的部分。
#    注意：**总比喻频率不能压**——同研究实测人类用比喻是 AI 的 2.4 倍。
SIM_ABS_RE = re.compile(r"像|仿佛|如同|好似|似的|宛如|犹如")
SIM_ABS_WORDS = tuple("""
记忆 时间 命运 情绪 灵魂 意义 存在 孤独 欲望 真相 历史 时代 秩序 规则 文明
温度 重量 颜色 形状 答案 问题 选择 代价 慈悲 永恒 虚无 恐惧 希望 悲伤 喜悦
痛苦 沉默 距离 边界 逻辑 体系 结构 本质 洪流 长河 牢笼 齿轮 剧场 棋局
""".split())
# ③ 层叠的「的」（中文补充）：一句里「的」≥4 次，是「定语套定语」的典型 AI 长句。
#    本书原文 24 篇锚点实测**全为 0**；AI 腔对照组 44.2/万字。
DE_SEG_SPLIT = re.compile(r"[，。！？…；\n]")
# 层叠的「的」判据的另一半：**分句必须够长**。实测反例——
# 「不是驿里的钟——驿里的钟是铁的」13 字里 3 个「的」，是正常短句，不是 AI 腔。
# 加 ≥15 字门槛后：原著 24 篇最高 4.1/万字、AI 腔对照组 303/万字、该误杀样本归 0。
DE_STACK_MIN_LEN = 15

# ---- 签名保护带（2026-10-22 第四批）----
# 外部的通用去 AI 清单（Humanizer / no-ai-slop / story-deslop）有一批「禁止项」，
# 在这类网文里恰恰是**作者签名**：破折号、省略号、问号、三连排比、「不是X是Y」、
# 段首零主语。照清单硬删会把作者的声音削平（实测：三条清单一禁，问号与省略号归零，
# 而原著每章 15 个省略号、26 个问号）。
#
# 折中档的做法不是「禁」，而是**按作者自己的章节分布划一条带**：
#   上限 = 该作者单章实测最大值 × 1.15（超了 = 不像他，判 FAIL）
#   下限 = 该作者章节分布的 p05（低了 = 被削平了，只判 WARN——「不像」不等于「是 AI」）
# 带子由 `sig_profile()` 从源书逐章算出，存进指纹的 `sig_bands`，**不写死任何阈值**。
DUN3_RE = re.compile(r"[\u4e00-\u9fff]{1,6}、[\u4e00-\u9fff]{1,6}、[\u4e00-\u9fff]{1,6}")
FANAN_PLAIN_RE = re.compile(r"不是[^，。！？…]{1,20}[，]?[是这]")
SUBJ_HEAD_RE = re.compile(
    r"^(他|她|它|我|你|那|这|一|两|三|四|五|六|七|八|九|十|百|千|万|"
    r"众人|所有人|其他|有人|没人|谁)")
HALF_PUNCT_RE = re.compile(r"(?<=[\u4e00-\u9fff])[,\.\?\!\:;]|[,\.\?\!\:;](?=[\u4e00-\u9fff])")
SIG_UPPER_FACTOR = 1.15
SIG_LOWER_PCT = 0.05
SIG_MIN_CHARS = 800
# 上限的地板：一稿 3000 字里允许出现 1 处（=3.3/万字）。
# 否则源书里一次都没用过的项（如破折号 max=0）会把任何一处用法判死。
SIG_UPPER_FLOOR_PER_10K = 3.33
SIG_KEYS = ("dash_per_10k", "ellip_per_10k", "quest_per_10k", "dun3_per_10k",
            "fanan_plain_per_10k", "stru_same_pct", "head_nosubj_pct")

# 节奏量 16 项：与 `文风审计.py` 的 STRUCT_CHECKS 同键。
# 它们的带子也要按章算——见 chapter_bands() 的注释（旧带子把作者自己 85% 的章判死）。
CHAPTER_BAND_KEYS = (
    "sent_mean", "sent_sd", "sent_short_ratio", "para_med", "short_para_ratio",
    "punct_per_10k", "dialog_ratio", "comma_period", "oral_per_10k", "brack_per_10k",
    "em_per_10k", "sim_per_10k", "sim_lit_per_10k", "sent_long_ratio",
    "quote_para_ratio", "dingzhen_per_10k",
)

# 对话动词：以「X道」「X说」为核心。
# **必须要求「道/说」后面紧跟标点**：否则「化成一道光芒」「青同道友」「他说完就走」
# 这类会被误抓（实测：不加这条，「一道」「道友」会污染整个对话动词表）。
#
# 2026-11-06 扩：原版只认「X道」。这对修仙/章回体成立（「笑道」「喝道」），
# 对都市/青春/翻译腔小说**完全失灵**——实测《龙族》150 万字，只抓出「问道 3 次」，
# 而这本书的对白几乎全靠「X说」（轻声说、低声说、淡淡地说、路明非说）。
# 皮肤五件套的「对话动词体系」自称「硬穿帮项」，却对现代口语小说输出一张空表，
# 等于这一栏在最需要它的书上失效。故把「说」并进来，并用 stop 表挡住泛用词。
DIALOG_VERB_RE = re.compile(
    r"([\u4e00-\u9fff]{1,4})(?:道|说)(?=[：，。？！、；…」』”\"\n]|$)")
DIALOG_VERB_STOP = frozenset("""
知道 味道 难道 通道 地道 一道 得道 天道 大道 悟道 家道 门道 世道 王道
霸道 人道 正道 邪道 公道 厚道 街道 跑道 轨道 干道 商道 医道 剑道
刀道 武道 术道 阵道 丹道 空道 同道 此道 何道 有道 无道 传道 布道 学道
老道 小道 同道 说道道 知道不 不知道
说明 虽说 就是说 也就 就是说 再说 却说 听说 小说 胡说 瞎说 据说 按说
论说 不好说 不用说 老实说 应该说 可以说 就是说 换句话说 也就是说 这么
那么 怎么 什么 为什么 要是 于是 或者 但是 因为 所以 如果 虽然 然后
""".split())
DIALOG_VERB_SEED = ["说道", "问道", "答道", "笑道", "喝道", "喊道", "叹道",
                    "沉吟道", "冷声道", "沉声道", "淡淡道", "轻声道", "摇头道",
                    "点头道", "开口道", "继续道", "接着道"]

# 时间词（叙事节奏的地基）
TIME_WORDS = ["忽然", "突然", "旋即", "片刻", "转眼", "半晌", "良久", "一时",
              "顿时", "骤然", "随后", "不久", "须臾", "眨眼", "顷刻", "霎时",
              "刹那", "此际", "此刻", "此时", "当时", "当年", "往昔", "少顷",
              "俄而", "转而", "继而", "方才", "方才", "早已", "早已"]

# 标点密度
PUNCT_KEYS = ["！", "？", "。", "，", "、", "；", "：", "……", "——", "“", "”"]

# 功能字（虚词/代词/数词）。汉字 n-gram 没有分词，会把「了一」「一个」「在这」
# 这类跨词边界的组合捞出来；用「过半数非功能字」把双字表分成实词表与虚词搭配表。
# 注意**不能直接丢弃虚词搭配**——「便是」「旋即」是这位作者的笔法标记，
# 只是它们属「句式」而非「用词」，分开列更诚实。
FUNC_CHARS = set(
    "的了着过们个么呢吧啊呀嘛哦嗯之乎者也矣焉哉兮"
    "我你他她它咱咱一二三四五六七八九十百千万"
    "就都也还又很太更最只才再没不有是在和与及或如若则而且但却并"
    "到把被从对向以于为这那哪什么谁怎如此同一"
)


def _content_ratio(gram):
    """非功能字占比。"""
    if not gram:
        return 0.0
    return sum(1 for ch in gram if ch not in FUNC_CHARS) / float(len(gram))


# --------------------------------------------------------------------------
# 文本准备
# --------------------------------------------------------------------------
def build_body(u, lines):
    return "\n".join(lines[u["start"] + 1:u["end"]])


def collect_chapters(args):
    """返回 (chapters, meta)。

    chapters: list[(global_no, cjk_seq, paras, sents)]

    抽样策略（v2）：`--max-chars` 不再从**头部**截断。旧版按累计字数到顶即停，
    会把统计全压在第一本书、甚至只压在前几十章——多书时后两本零覆盖，分卷漂移表
    因此失真。新版改为**全书等距抽样**：按全书总字数算步长，均匀取章。
    """
    text, enc = SPLIT.read_source(args.source)
    text = EXCL.normalize_punct(text)
    lines, volumes, warn = SPLIT.build_index(text, 120)

    total_all = len(CJK.findall(text))
    stride = 1
    if args.max_chars and total_all > args.max_chars:
        stride = max(1, int(math.ceil(total_all / float(args.max_chars))))

    chapters = []
    n_units = 0
    n_used = 0
    n_elig = 0
    used = 0
    stop = False
    for _vlabel, units in SPLIT.iter_vol_jis(volumes):
        if stop:
            break
        for u in units:
            if u["is_sec"]:
                continue
            n_units += 1
            body = build_body(u, lines)
            cjk = "".join(CJK.findall(body))
            if len(cjk) < 120:
                continue
            take = (n_elig % stride == 0)
            n_elig += 1
            if not take:
                continue
            paras = [p.strip() for p in body.split("\n") if p.strip()]
            sents = []
            for p in paras:
                sents.extend(s for s in EXCL.SENT_SPLIT.split(p) if CJK.search(s))
            if not paras or not sents:
                continue
            gno = u.get("global_no") or u.get("parent_global") or 0
            chapters.append((gno, cjk, paras, sents))
            n_used += 1
            used += len(cjk)
            if args.max_chars and used >= args.max_chars:
                stop = True
                break

    if not chapters:
        sys.exit("没有可用章节（都低于 120 汉字，或 --max-chars 过小）")

    meta = dict(enc=enc, warn=warn, chapters_used=n_used,
                chapters_total=n_units, chars_used=used,
                chars_total=total_all, stride=stride,
                sampled=(stride > 1), max_chars=args.max_chars)
    return chapters, meta


# --------------------------------------------------------------------------
# 短语发现：PMI + 左右邻字熵
# --------------------------------------------------------------------------
def count_ngrams(seqs, max_n=5, min_count=8):
    """Apriori 剪枝计数：长 gram 只从已过阈值的短 gram 扩展。"""
    result = {}
    cur = collections.Counter()
    for s in seqs:
        cur.update(s[i:i + 2] for i in range(len(s) - 1))
    result[2] = cur
    keep = {g for g, v in cur.items() if v >= min_count}
    for n in range(3, max_n + 1):
        nxt = collections.Counter()
        prev_len = n - 1
        for s in seqs:
            L = len(s)
            for i in range(L - n + 1):
                pre = s[i:i + prev_len]
                if pre in keep:
                    nxt[s[i:i + n]] += 1
        if not nxt:
            break
        result[n] = nxt
        keep = {g for g, v in nxt.items() if v >= min_count}
        if not keep:
            break
    return result


def _ncount(counts, gram):
    """取某个 n-gram 的频次；未统计到（被前缀剪枝排除）时返回 0。"""
    if len(gram) == 1:
        return _unigram(counts, gram)
    c = counts.get(len(gram))
    if c is None:
        return 0
    return c.get(gram, 0)


def pmi_bits(gram, counts, total):
    """内部凝聚度：对每个切分点取最小的 log2(p(g)/(p(a)p(b)))。"""
    n = len(gram)
    if n < 2:
        return 0.0
    cg = _ncount(counts, gram)
    if cg <= 0:
        return 0.0
    best = None
    for k in range(1, n):
        a, b = gram[:k], gram[k:]
        ca, cb = _ncount(counts, a), _ncount(counts, b)
        if not ca or not cb:
            return 0.0
        # pg/(pa·pb) = (cg/T)/((ca/T)(cb/T)) = cg·T/(ca·cb)
        v = math.log2(cg * total / (ca * cb))
        best = v if best is None else min(best, v)
    return best or 0.0


_UNI_CACHE = {}


def _unigram(counts, ch):
    if not _UNI_CACHE:
        _UNI_CACHE.update(counts["_uni"])
    return _UNI_CACHE.get(ch, 0)


def context_entropy(seqs, candidates):
    """只对候选短语统计左右邻字熵（BOS/EOS 计入）。"""
    by_len = collections.defaultdict(set)
    for g in candidates:
        by_len[len(g)].add(g)
    lens = sorted(by_len)
    left = collections.defaultdict(collections.Counter)
    right = collections.defaultdict(collections.Counter)
    for s in seqs:
        L = len(s)
        for n in lens:
            if L < n:
                continue
            pool = by_len[n]
            for i in range(L - n + 1):
                g = s[i:i + n]
                if g in pool:
                    left[g][s[i - 1] if i > 0 else "\x01"] += 1
                    right[g][s[i + n] if i + n < L else "\x02"] += 1

    def ent(counter):
        tot = sum(counter.values())
        if tot <= 0:
            return 0.0
        return -sum((v / tot) * math.log2(v / tot) for v in counter.values())

    return ({g: ent(c) for g, c in left.items()},
            {g: ent(c) for g, c in right.items()})


def discover_phrases(chapters, min_count, max_n=5):
    seqs = [c[1] for c in chapters]
    uni = collections.Counter()
    for s in seqs:
        uni.update(s)

    ng = count_ngrams(seqs, max_n=max_n, min_count=min_count)
    # 单字频次挂在 n-gram 容器上：_ncount/_unigram 只接受一个 counts 参数，
    # 分开传会让 pmi_bits 取不到单字（曾 KeyError: '_uni'）。
    ng["_uni"] = uni
    total = sum(ng[2].values()) + 1

    # 候选：n>=2 且过频次阈值
    cands = {}
    for n, c in ng.items():
        for g, v in c.items():
            if v >= min_count:
                cands[g] = v
    # 去掉是更长候选子串、且频次接近的冗余项（「深吸一口」vs「深吸一口气」）
    ordered = sorted(cands, key=len, reverse=True)
    redundant = set()
    for g in ordered:
        if g in redundant:
            continue
        for k in range(2, len(g)):
            for pre in (g[:k], g[-k:]):
                if pre in cands and cands[pre] <= cands[g] * 1.15:
                    redundant.add(pre)
    cands = {g: v for g, v in cands.items() if g not in redundant}

    le, re_ = context_entropy(seqs, list(cands))
    scored = []
    for g, v in cands.items():
        p = pmi_bits(g, ng, total)
        e = min(le.get(g, 0.0), re_.get(g, 0.0))
        if p >= 2.0 and e >= 0.8 and len(g) >= 2:
            scored.append((v, g, p, e))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return scored, ng, uni, total


def phrase_locations(chapters, phrases):
    """给每个短语记录出现章号与首次出现。"""
    loc = collections.OrderedDict()
    want = set(phrases)
    for gno, cjk, _p, _s in chapters:
        for g in want:
            if g in cjk:
                d = loc.setdefault(g, [])
                d.append(gno)
    return loc


# --------------------------------------------------------------------------
# 句式骨架
# --------------------------------------------------------------------------
def skeleton(chapters, top=30):
    head = collections.Counter()
    tail = collections.Counter()
    head_loc = {}
    tail_loc = {}
    para_len_bins = collections.Counter()
    sent_end = collections.Counter()
    para_lens = []
    sent_lens = []

    for gno, _cjk, paras, sents in chapters:
        for p in paras:
            cs = CJK.findall(p)
            n = len(cs)
            para_lens.append(n)
            if n <= 12:
                para_len_bins["≤12 字（极短）"] += 1
            elif n <= 30:
                para_len_bins["13–30 字"] += 1
            elif n <= 60:
                para_len_bins["31–60 字"] += 1
            elif n <= 100:
                para_len_bins["61–100 字"] += 1
            else:
                para_len_bins[">100 字（长段）"] += 1
            if n >= 8:
                h = "".join(cs[:8])
                head[h] += 1
                head_loc.setdefault(h, gno)
                t = "".join(cs[-8:])
                tail[t] += 1
                tail_loc.setdefault(t, gno)
        for s in sents:
            sent_lens.append(len(CJK.findall(s)))
        # 2026-10-30 / 10-31 两次修：`sents` 来自 `EXCL.SENT_SPLIT`（`[。！？!?…\.]+`），
        # 切分时**把标点吃掉了**，拿它匹配 `([。！？…”』」]+)\s*$` 必然 99.9% 落进「（无）」
        # ——§3.3「句末标点分布」整张表等于没写。
        # 现在的做法：用**同一个 SENT_SPLIT** 切（所以句数必然等于 §3.2 的 sent_n），
        # 但保留分隔符——切出来的段带上自己的标点，才统计得出句末标记。
        # 后引号 / 后书名号紧跟句号时并给本句（「。”」算一个标记）。
        for p in paras:
            parts = _SENT_KEEP.split(p)
            for _i in range(0, len(parts), 2):
                seg = parts[_i]
                sep = parts[_i + 1] if _i + 1 < len(parts) else ""
                if _i + 2 < len(parts):
                    _m = re.match(r"^[”』」]+", parts[_i + 2])
                    if _m:
                        sep += _m.group(0)
                        parts[_i + 2] = parts[_i + 2][_m.end():]
                if not CJK.search(seg):
                    continue
                sent_end[sep.strip() or "（无）"] += 1
    return dict(head=head, tail=tail, head_loc=head_loc, tail_loc=tail_loc,
                para_len_bins=para_len_bins, sent_end=sent_end,
                para_lens=para_lens, sent_lens=sent_lens)


# --------------------------------------------------------------------------
# 禁用词
# --------------------------------------------------------------------------
def banned_report(chapters, per_k):
    text = "".join(c[1] for c in chapters)
    rows = []
    for tier, words in BANNED_TIERS.items():
        for pair in words:
            if isinstance(pair, (tuple, list)):
                w, hint = pair[0], (pair[1] if len(pair) > 1 else "")
            else:
                w, hint = pair, ""
            n = text.count(w)
            rows.append(dict(tier=tier, word=w, n=n, freq=n * per_k, hint=hint))
    rows.sort(key=lambda r: (r["freq"], -len(r["word"])))
    return rows


def collect_text(chapters):
    """纯汉字串（无标点）。用于词频 / 短语统计。"""
    return "".join(c[1] for c in chapters)


def collect_raw(chapters):
    """带标点的正文（由 paras 拼回）。

    **标点与引号必须从原始正文取**：`c[1]` 是 `CJK.findall` 的结果，标点已被剥掉，
    拿它数标点密度会得到恒 0（实测踩过：5.3 节整张表全是 0.000）。
    """
    return "\n".join(p for ch in chapters for p in ch[2])


def compute_metrics(chapters, meta):
    """结构量。与 `文风审计.py` 的 `compute_metrics` 口径一致（同源判据）。"""
    text = collect_text(chapters)
    raw = collect_raw(chapters)
    n = max(1, len(CJK.findall(text)))
    sent_lens = []
    para_lens = []
    for _g, _cjk, paras, sents in chapters:
        for s in sents:
            L = len(CJK.findall(s))
            if L:
                sent_lens.append(L)
        for p in paras:
            L = len(CJK.findall(p))
            if L:
                para_lens.append(L)
    punct = sum(raw.count(k) for k in ("！", "？", "…"))
    quoted = 0
    for m in re.findall(r"[「『“\"][^」』”\"]*[」』”\"]", raw):
        quoted += len(CJK.findall(m))
    commas = raw.count("，") + raw.count(",")
    periods = raw.count("。")
    oral = sum(text.count(w) for w in ORAL_MARKERS)
    brack = len(re.findall(r"[（(][^）)]{1,80}[）)]", raw))
    sim = len(re.findall(r"像|仿佛|如同|好似|似的|宛如|犹如", raw))
    sim_lit = sum(raw.count(w) for w in ("宛如", "犹如", "好似", "似的", "宛若", "恍若"))
    dingzhen = len(re.findall(r"([\u4e00-\u9fff])[的了]?，\1得", raw))
    fanan = len(FANAN_RE.findall(raw))
    abs_tail = len(ABS_TAIL_RE.findall(raw))
    vague = len(VAGUE_RE.findall(raw))
    epiphany = len(EPIPHANY_RE.findall(raw))
    coincidence = len(COINCIDENCE_RE.findall(raw))
    sim_abs = 0
    for _m in SIM_ABS_RE.finditer(raw):
        _w = raw[_m.end(): _m.end() + 10]
        if any(a in _w for a in SIM_ABS_WORDS):
            sim_abs += 1
    # 2026-10-22：阈值由 4 降到 3。原著 24 篇锚点两种阈值都是 0–4.1/万字
    # （命中的是同一批句子），所以「区分度」没变；降阈值的收益是**覆盖面**——
    # 三个「的」的定语链在 AI 腔里更常见，4 个才抓会漏掉一截。
    de_stack = sum(1 for s in DE_SEG_SPLIT.split(raw)
             if s.count("的") >= 3 and len(CJK.findall(s)) >= DE_STACK_MIN_LEN)
    q_paras = 0
    for p in raw.split("\n"):
        if p.strip() and p.strip()[:1] in "「『“\"":
            q_paras += 1
    return {
        "chars": n,
        "sent_n": len(sent_lens),
        "para_n": len(para_lens),
        "sent_mean": statistics.mean(sent_lens) if sent_lens else 0.0,
        "sent_sd": statistics.pstdev(sent_lens) if len(sent_lens) > 1 else 0.0,
        "sent_short_ratio": (sum(1 for x in sent_lens if x <= 8) / float(len(sent_lens))) if sent_lens else 0.0,
        "sent_long_ratio": (sum(1 for x in sent_lens if x > 40) / float(len(sent_lens))) if sent_lens else 0.0,
        "para_mean": statistics.mean(para_lens) if para_lens else 0.0,
        "para_med": float(statistics.median(para_lens)) if para_lens else 0.0,
        "short_para_ratio": (sum(1 for x in para_lens if x <= 12) / float(len(para_lens))) if para_lens else 0.0,
        "punct_per_10k": punct * 10000.0 / n,
        "dialog_ratio": quoted / float(n),
        "comma_period": (commas / float(periods)) if periods else 0.0,
        # 以下五项为 2026-10-19 新增：口语层与标点层的可机检载体。
        # 起因是盲测判「无的口语痞气 / 句子过匀」，而这四类在旧版里没有任何判据。
        "oral_per_10k": oral * 10000.0 / n,
        "brack_per_10k": brack * 10000.0 / n,
        "sim_per_10k": sim * 10000.0 / n,
        "sim_lit_per_10k": sim_lit * 10000.0 / n,
        "em_per_10k": (raw.count("！") + raw.count("!")) * 10000.0 / n,
        "quote_para_ratio": (q_paras / float(len(para_lens))) if para_lens else 0.0,
        "dingzhen_per_10k": dingzhen * 10000.0 / n,
        # 去 AI 腔三件（2026-10-22）。三项的分母统一用汉字数，与其余密度项一致。
        "fanan_per_10k": fanan * 10000.0 / n,
        "sim_abs_per_10k": sim_abs * 10000.0 / n,
        "de_stack_per_10k": de_stack * 10000.0 / n,
        "abs_tail_per_10k": abs_tail * 10000.0 / n,
        "vague_per_10k": vague * 10000.0 / n,
        "epiphany_per_10k": epiphany * 10000.0 / n,
        "coincidence_per_10k": coincidence * 10000.0 / n,
    }


def chapter_bands(chapters, meta, min_chars=SIG_MIN_CHARS):
    """节奏量（16 项）的**章节级分布**。

    为什么必须按章算：那套 `均值 ± 30%` 的带子是拿全书均值推的，而战斗章、对话章、
    日常章天然差得远。实测拿《遮天》自己的 20 个完整章跑旧带子，**17 章被判不合格（85%）**
    ——判据把自己作者的文字判成了不像自己。带子只能来自「作者自己写过的章节范围」。

    返回 p05 / p50 / p95 / max，审计用它判「是否落在作者自己的章间范围里」。
    """
    per = {k: [] for k in CHAPTER_BAND_KEYS}
    for ch in chapters:
        raw = "\n".join(ch[2])
        if len(CJK.findall(raw)) < min_chars:
            continue
        try:
            m = compute_metrics([ch], meta)
        except Exception:
            continue
        for k in CHAPTER_BAND_KEYS:
            per[k].append(float(m.get(k, 0.0)))
    out = {}
    for k in CHAPTER_BAND_KEYS:
        v = sorted(per[k])
        if len(v) < 20:
            continue
        def _p(q):
            i = max(0, min(len(v) - 1, int(round(q * (len(v) - 1)))))
            return v[i]
        out[k] = {"n": len(v), "p05": round(_p(0.05), 6), "p50": round(_p(0.50), 6),
                  "p95": round(_p(0.95), 6), "max": round(v[-1], 6)}
    out["_n_chapters"] = len(per[CHAPTER_BAND_KEYS[0]])
    return out


def sig_metrics(raw):
    """签名保护带的七项。`raw` 是纯文本，段落用换行分隔。

    与 `文风审计.py` 的同名函数**逐行同源**——同一判据不能有两套实现。
    """
    n = max(1, len(CJK.findall(raw)))
    paras = [p.strip().lstrip("\u3000") for p in raw.split("\n")]
    paras = [p for p in paras if p]
    sents = [s for s in re.split(r"[。！？…]+", raw) if s.strip() and CJK.findall(s)]

    def shape(s):
        nc = len(re.findall(r"[，、；]", s)) + 1
        return (nc, len(CJK.findall(s)))
    same = 0
    for i in range(len(sents) - 1):
        a, b = shape(sents[i]), shape(sents[i + 1])
        if a[0] == b[0] and abs(a[1] - b[1]) <= 2:
            same += 1

    return {
        "dash_per_10k": raw.count("——") * 10000.0 / n,
        "ellip_per_10k": raw.count("……") * 10000.0 / n,
        "quest_per_10k": (raw.count("？") + raw.count("?")) * 10000.0 / n,
        "dun3_per_10k": len(DUN3_RE.findall(raw)) * 10000.0 / n,
        "fanan_plain_per_10k": len(FANAN_PLAIN_RE.findall(raw)) * 10000.0 / n,
        "stru_same_pct": (same * 100.0 / (len(sents) - 1)) if len(sents) > 1 else 0.0,
        "head_nosubj_pct": (sum(1 for p in paras if not SUBJ_HEAD_RE.match(p))
                            / float(len(paras)) * 100) if paras else 0.0,
        "half_punct": len(HALF_PUNCT_RE.findall(raw)),
        "chars": n,
    }


def sig_profile(chapters, min_chars=SIG_MIN_CHARS):
    """逐章算签名七项，返回分布（n / p05 / p50 / p95 / max）。

    **为什么按章而不是按全书**：保护带要管的是「一章写下来像不像他」。
    按全书求均值会把章间差异抹平（省略号 0–61/万字，均值毫无意义）。
    """
    per = {k: [] for k in SIG_KEYS}
    for _g, _cjk, paras, _s in chapters:
        raw = "\n".join(paras)
        if len(CJK.findall(raw)) < min_chars:
            continue
        m = sig_metrics(raw)
        for k in SIG_KEYS:
            per[k].append(m[k])
    out = {}
    for k in SIG_KEYS:
        v = sorted(per[k])
        if not v:
            continue
        def _p(q):
            i = max(0, min(len(v) - 1, int(round(q * (len(v) - 1)))))
            return v[i]
        out[k] = {"n": len(v),
                  "p05": round(_p(SIG_LOWER_PCT), 3),
                  "p50": round(_p(0.50), 3),
                  "p95": round(_p(0.95), 3),
                  # 2026-10-23 补 p99：FAIL 线原来用 max，是错的。
                  # 实测：遮天抽样 276 章时 dash max=16.75（上限 19.26，约 6 次/3000 字才 FAIL）；
                  # 换成全量 1375 章后 max=26.77（上限 30.8，约 9 次）——**样本越多，max 越大，线越松**。
                  # 一个被极端章撑起来的阈值，不叫阈值。改用 p99 后与样本量基本脱钩。
                  "p99": round(_p(0.99), 3),
                  "max": round(v[-1], 3)}
    out["_n_chapters"] = len(per[SIG_KEYS[0]])
    return out


def skin_report(chapters, per_k, proper_nouns=()):
    """皮肤五件套：语域 / 对话动词 / 标点密度 / 时间词 / 段落节奏。

    这五类是「语言皮」的成套体现，只取其中一类会串味，必须成套加载。
    除语域为 B 层代理（按显式词表计，未分词）外，其余均为 A 层纯结构量。

    `proper_nouns` 用于**剥掉对话动词里的人物名**：DIALOG_VERB_RE 的 group(1) 是
    「说/道」前面 1–4 个汉字，在第三人称小说里绝大多数是人名（「路明非说」）。
    不剥，「对话动词表」实际输出的是人物排行榜，动词层（轻声说/低声说/淡淡地说）
    被挤到 12 名之后，这张表就失去了它唯一的用途。剥完为空记作「〔专名〕说」。
    """
    nouns = sorted({w for w in proper_nouns if w}, key=len, reverse=True)
    text = collect_text(chapters)
    raw = collect_raw(chapters)
    n = max(1, len(CJK.findall(text)))

    oral_hits = collections.Counter()
    for w in ORAL_MARKERS:
        c = text.count(w)
        if c:
            oral_hits[w] = c
    lit_hits = collections.Counter()
    for w in LITERARY_MARKERS:
        c = text.count(w)
        if c:
            lit_hits[w] = c
    n_oral = sum(oral_hits.values())
    n_lit = sum(lit_hits.values())

    dv = collections.Counter()
    # 2026-11-06 修（严重）：这里原先扫的是 `text`——而 `collect_text()` 返回的是
    # **纯汉字串，标点已被剥掉**。DIALOG_VERB_RE 带「后面必须紧跟标点」的前瞻，
    # 在无标点文本上永远不成立（只有字符串末尾的 `$` 例外），于是正则部分**恒不生效**，
    # 整张表只剩下面 SEED 兜底的几个词。实测《龙族》：150 万字只输出「问道 3 次」。
    # 这是「判据没报错 ≠ 判据在跑」的第三个实例。改为扫带标点的 `raw`。
    # 先把专名替换成占位字「〇」再跑正则。
    # 不这么做的话，「楚子航淡淡地说」的 group(1) 会取到「航淡淡地」（正则只吃 4 字，
    # 正好跨在人名与修饰语中间），剥后缀永远剥不干净，实测会输出「航淡淡地说」
    # 「明非轻声说」这类残词，把动词层再次挤掉。
    raw_dv = raw
    for nm in nouns:
        if nm in raw_dv:
            raw_dv = raw_dv.replace(nm, "〇")
    for m in DIALOG_VERB_RE.finditer(raw_dv):
        head = m.group(1).replace("〇", "")
        if head in DIALOG_VERB_STOP:
            continue
        tail = m.group(0)[len(m.group(1)):]     # 「道」或「说」
        v = (head or "〔专名〕") + tail
        if v in DIALOG_VERB_STOP:
            continue
        dv[v] += 1
    for v in DIALOG_VERB_SEED:
        if v in dv:
            continue
        if v[:-1] in DIALOG_VERB_STOP:
            continue
        c = text.count(v)
        if c:
            dv[v] = c
    dv_list = dv.most_common(40)

    punct = [dict(mark=k, n=raw.count(k), per_10k=raw.count(k) * 10000.0 / n)
             for k in PUNCT_KEYS]

    tw = collections.Counter()
    for w in TIME_WORDS:
        c = text.count(w)
        if c:
            tw[w] += c
    tw_list = tw.most_common(25)

    para_lens = sorted(len(CJK.findall(p)) for _g, _c, paras, _s in chapters
                       for p in paras if CJK.findall(p))

    def q(qq):
        if not para_lens:
            return 0
        return para_lens[min(len(para_lens) - 1, int(len(para_lens) * qq))]

    rhythm = {
        "para_n": len(para_lens),
        "mean": statistics.mean(para_lens) if para_lens else 0.0,
        "median": statistics.median(para_lens) if para_lens else 0.0,
        "p10": q(0.10), "p90": q(0.90),
        "short_ratio": (sum(1 for x in para_lens if x <= 12) / float(len(para_lens))) if para_lens else 0.0,
        "long_ratio": (sum(1 for x in para_lens if x > 100) / float(len(para_lens))) if para_lens else 0.0,
    }

    return {
        "register": {
            "oral_hits": n_oral, "literary_hits": n_lit,
            "oral_per_10k": n_oral * 10000.0 / n,
            "literary_per_10k": n_lit * 10000.0 / n,
            "oral_top": oral_hits.most_common(20),
            "literary_top": lit_hits.most_common(20),
        },
        "dialog_verbs": dv_list,
        "punctuation": punct,
        "time_words": tw_list,
        "paragraph_rhythm": rhythm,
    }


# --------------------------------------------------------------------------
# 输出
# --------------------------------------------------------------------------
def fmt(n):
    return ("%.2f" % n) if n >= 1 else ("%.3f" % n)


# 通用汉语高频功能词：本身无语料特异性，任何现代中文小说都高频。
# 它们混进「虚词黏合」表会**稀释辨识度信号**（实测：《惊悚乐园》虚词表 Top10
# 原为「一个／什么／没有／这个／就是／他们…」——全是通用词，一个签名都不是）。
# 判定依据是**语言通用性**，不是主观好恶；与 BANNED_TIERS 互补——
# 那里是「本书零命中的书面腔」，这里是「谁都有的通用词」。
COMMON_FUNC_WORDS = frozenset("""
一个 什么 没有 这个 那个 他们 我们 你们 可以 就是 已经 但是 因为 所以 如果
还是 这些 那些 时候 知道 起来 出来 这样 那样 现在 应该 可能 只是 不能 不是
并且 而且 或者 虽然 于是 然后 不过 而是 才是 也是 还有 只有 忽然 突然
一下 一起 一定 一样 一直 一般 一边 一切 一点 过来 回去 下来 上去 出去
只见 便见 这时 此时 已经 什么 怎么 那么 这么 多少 几个 一些 有些 这些 那些
""".split())


def split_tables(phrases, pmi_long=4.5, pmi_bi=4.5, per_k=0.0, min_bi_per_k=0.10):
    """按长度与实/虚字切三张表。

    PMI 门槛专门用来剔除**跨词边界的碎片**：汉字 n-gram 不分词，靠频次混进来的
    「着萧炎」（2.59 bit）、「是能够」（3.81）、「有着一」（3.66）、「的实力」（3.05）
    频次都不低，但凝聚度远低于真词（「点了点头」7.97、「炼药师」8.82、「美杜莎」9.69）。
    4.5 bit 这条线实测能干净分开两类。

    虚词表（`bi_f`）额外过四道闸：PMI 门槛（早先漏写，导致通用词大举混入）、
    [COMMON_FUNC_WORDS] 通用功能词黑名单、**每千字频次下限**（`min_bi_per_k`），
    以及**按 PMI 降序取头部**。前三道把「一个／什么／没有」这类通用词、
    以及「姑且（10 次）／彼此（8 次）」这类低频偶发词清出去；
    第四道是因为虚词表要的是**高凝聚度的笔法标记**（「便是」「旋即」「此刻」），
    不是「高频搭配」——按频次排会让「看到／以后／第一」这种低凝聚度通用搭配占据头部（实测过）。
    `per_k=0` 时频次闸不生效（兼容旧调用）。
    """
    long_ = [t for t in phrases
             if len(t[1]) >= 3 and t[2] >= pmi_long and _content_ratio(t[1]) >= 0.5]
    bi_c = [t for t in phrases
            if len(t[1]) == 2 and t[2] >= pmi_bi and _content_ratio(t[1]) > 0.5]
    bi_f = [t for t in phrases
            if len(t[1]) == 2 and _content_ratio(t[1]) <= 0.5
            and t[2] >= pmi_bi and t[1] not in COMMON_FUNC_WORDS
            and t[0] * per_k >= min_bi_per_k]
    bi_f.sort(key=lambda t: -t[2])
    return long_, bi_c, bi_f


# 专名后缀：网文里的人名 / 地名 / 组织名 / 境界名常以这些字结尾。
PLACE_ORG_SUFFIX = frozenset(
    "山 洲 城 宗 门 派 殿 阁 堂 谷 岛 海 国 家 族 氏 峰 岭 洞 府 界 域 地 "
    "营 寨 堡 院 楼 塔 河 江 湖 潭 崖 坡 关 郡 县 州 仙 祖 宫 境 阶 士".split())

# 百家姓：≥3 字短语若以姓氏字起头，判为疑似人名。
# 单靠叠字/后缀漏掉的三字人名（倪月蓉 / 曹耕心 / 郭竹酒…），这条基本能兜住。
COMMON_SURNAMES = frozenset(
    "赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华金魏陶姜戚谢邹喻"
    "柏水窦章云苏潘葛奚范彭郎鲁韦昌马苗凤花方俞任袁柳鲍史唐费廉岑薛雷贺倪汤滕"
    "殷罗毕郝邬安常乐于时傅皮卞齐康伍余元卜顾孟平黄和穆萧尹姚邵湛汪祁毛禹狄米"
    "贝明臧计伏成戴谈宋茅庞熊纪舒屈项祝董梁杜阮蓝闵席季麻强贾路娄危江童颜郭梅"
    "盛林刁钟徐邱骆高夏蔡田樊胡凌霍虞万支柯昝管卢莫经房裘缪干解应宗丁宣贲邓郁"
    "单杭洪包诸左石崔吉钮龚程嵇邢滑裴陆荣翁荀羊惠甄曲家封芮羿储靳汲邴糜松井段"
    "富巫乌焦巴弓牧隗山谷车侯宓蓬全郗班仰秋仲伊宫宁仇栾暴甘钭厉戎祖武符刘景詹"
    "束龙叶幸司韶郜黎蓟薄印宿白怀蒲邰从鄂索咸籍赖卓蔺屠蒙池乔阴胥能苍双闻莘党"
    "翟谭贡劳逄姬申扶堵冉宰郦雍璩桑桂濮牛寿通边扈燕冀郏浦尚农温别庄晏柴瞿阎充"
    "慕连茹习宦艾鱼容向古易慎戈廖庾终暨居衡步都耿满弘匡国文寇广禄阙东欧殳沃利"
    "蔚越夔隆师巩厍聂晁勾敖融冷訾辛阚那简饶空曾毋沙乜养鞠须丰巢关蒯相查后荆红"
    "游竺权逯盖益桓")


# 动词 / 动作字提示：**笔法标记必然含动词或功能字**，纯名词性短语（人名 / 地名 /
# 组织名 / 称号）不含。这条判据比姓氏表更泛化——「浩然天下」「酡颜夫人」「境剑修」
# 这类残留专名一个动词都不带，直接出局；而「点点头」「微笑道」「看了眼」保留。
VERB_HINTS = frozenset(
    "点 笑 看 望 听 说 道 想 念 站 坐 摇 摆 抬 低 皱 叹 喝 喊 叫 骂 问 答 应 "
    "抓 拿 放 转 回 觉 察 知 认 走 跑 落 开 关 起 让 使 给 受 成 变 做 用 带 "
    "跟 随 等 待 停 动 哭 愣 怔 瞥 盯 扫 翻 皱 抿 咧 咬 吐 咽 喘".split())

# 设定 / 称号 / 器物类后缀（2026-10-30 新增）。
# 起因：`must_list` 里残留「不朽之王」「禁区之主」「太古遗种」这类**四字设定专名**。
# 旧启发式漏掉它们的路径很清楚：
#   「不朽之王」末字「王」不在 PLACE_ORG_SUFFIX 里，首字「不」不在百家姓里，
#   而「之」恰好是功能字 → `no_verb` 判据反而把它**保**了下来（含功能字 = 有动词）。
# 新判据两条，都只在 len≥3 的长短语上生效，且要求「不含任何动词提示」：
#   7) 含「之」且末字属设定后缀——网文设定名的典型构词法（X之Y），笔法标记里几乎不出现；
#   8) len≥4 且末字属设定后缀——四字以上的纯名词短语基本是称号 / 器物 / 种族名。
# 为什么不会误伤笔法标记：「取而代之」「总而言之」末字不在后缀集里；
# 「第一时间」「一口气」「个地方」的末字（间 / 气 / 方）也刻意没进集合。
SETTING_SUFFIX = frozenset(
    "王 主 种 帝 皇 尊 祖 圣 神 魔 妖 兽 禽 族 宗 派 教 殿 阁 堂 宫 府 洞 界 域 洲 城 "
    "山 海 谷 峰 岭 崖 渊 墓 陵 塔 楼 台 桥 关 术 诀 阵 丹 符 印 器 剑 刀 枪 弓 甲 袍 "
    "冠 珠 玉 石 铁 魂 骨 翼 爪 角 鳞 纹 图 经 典 令 旗 碑 卷 榜 钟 鼓 笛 琴 棋".split())


def filter_proper_nouns(long_, sk, extra=None):
    """从长短语里剔除疑似专有名词，只留下**可迁移的笔法标记**。

    为什么必须过滤：机读指纹的「必现词命中密度」会被写后审计当成硬判据，而
    **专名在原创稿里必须被替换**（本包的边界要求）。专名留在表里，原创稿的
    命中密度必然趋近 0，审计会永远误判 FAIL。因此**基准密度与草稿密度必须用
    同一张过滤后的表**计算，判据才成立。

    机械判据（启发式，非完备，五条取并集）：
      1) 命中用户给的 --exclude-words 专名表；
      2) 是「段首模式 Top20」中任一条的前缀——人名爱起句（「陈平安笑道」）；
      3) ≥3 字且末字属地名 / 组织 / 境界后缀（山 / 洲 / 城 / 宗 / 殿 / 境 / 士…）；
      4) 3 字且第 2、3 字叠字（芸芸 / 柔柔 这类叠字名）；
      5) ≥3 字且首字是百家姓用字（倪月蓉 / 曹耕心 / 郭竹酒 这类三字人名）；
      6) **不含任何动词 / 功能字**（纯名词性短语 = 人名 / 地名 / 称号，全部出局）。
      7) ≥3 字、含「之」、末字属设定后缀（王 / 主 / 种 / 帝 / 尊…）、且不含动词提示
         ——「不朽之王」「禁区之主」这类四字设定名（旧版反而被「含功能字」保住）。
      8) ≥4 字、末字属设定后缀、且不含动词提示——「太古遗种」这类称号 / 器物 / 种族名。
    残留碎片由 `--exclude-words` 兜底，该表取本包已要求人工列出的「核心专名表」。
    """
    ex = set(extra or [])
    heads = [g for g, _v in sk["head"].most_common(20)]
    kept, dropped = [], []
    name_like = []          # 由 7)/8)/9) 判掉的「真专名」，用来回头清碎片
    for _v, g, _p, _e in long_:
        no_verb = not any(ch in FUNC_CHARS or ch in VERB_HINTS for ch in g)
        # 7) / 8) 两条设定专名判据：只在「一个动词提示都没有」时生效，
        # 避免把「不得已而行之」这类真笔法当成专名（含动词 → 保留）。
        no_verb_hint = not any(ch in VERB_HINTS for ch in g)
        setting_like = (len(g) >= 3 and g[-1] in SETTING_SUFFIX
                        and no_verb_hint
                        and (len(g) >= 4 or "之" in g))
        # 9) 以专名表条目为前缀的搭配（「楚风说道」「石昊说道」）：
        # 专名在原创稿里必须替换，留着会让命中密度永远不达标；可复用的只有后半截的
        # 对话动词，而那部分在 5.2「对话动词体系」里已单列，这里剔掉不损失信息。
        # 只认 ≥2 字的条目，避免「地」「的」这类单字把整表带走。
        name_prefixed = any(g != n and len(n) >= 2 and g.startswith(n) for n in ex)
        bad = (g in ex
               or name_prefixed
               or (len(g) >= 3 and any(h.startswith(g) for h in heads))
               or (len(g) >= 3 and g[-1] in PLACE_ORG_SUFFIX)
               or (len(g) == 3 and g[1] == g[2])
               or (len(g) >= 3 and g[0] in COMMON_SURNAMES)
               or no_verb
               or setting_like)
        if bad:
            dropped.append(g)
            if setting_like or name_prefixed:
                name_like.append(g)
        else:
            kept.append(g)
    # 10) 清碎片：若某条是「真专名」的前缀（「不死天」之于「不死天皇」），一并剔除。
    # **只对 7)/8)/9) 判掉的真专名做**，不碰其它规则——否则「所有人」会因
    # 「所有人都」被判掉而连带消失，那是真笔法标记（实测《遮天》必现词第 1 位）。
    # 且只认「差 1 个字」的截断：「巨大的」之于「巨大的宫殿」差 2 字，那是正常搭配，
    # 不是碎片（实测被这条误杀过）。
    if name_like:
        frag = [g for g in kept
                if len(g) >= 3
                and not g.endswith(('的', '地', '得'))
                and any(0 < len(n) - len(g) <= 1 and n.startswith(g) for n in name_like)]
        if frag:
            fs = set(frag)
            kept = [g for g in kept if g not in fs]
            dropped.extend(frag)
    return kept, dropped


def write_fingerprint(path, args, meta, long_, bi_c, bi_f, loc, sk, banned,
                      top_phrases, skin=None, metrics=None,
                      must_list=None, must_dropped=None):
    per_k = 1000.0 / max(1, meta["chars_used"])
    L = []
    w = L.append
    title = ("《%s》" % args.book) if args.book else ""
    w("# %s文风指纹" % title)
    w("")
    w("> 本文件由 蒸馏器脚本 `文风指纹.py` 从原文**机械提取**，数值可逐项复算。")
    w("> 语料：%d 章 / %d 汉字 / 编码 %s%s" % (
        meta["chapters_used"], meta["chars_used"], meta["enc"],
        "（**抽样**：上限 %d 汉字，统计量在百万字级已收敛）" % meta["max_chars"]
        if meta["sampled"] else "（全书）"))
    if args.author:
        w("> 作者：%s" % args.author)
    w("")
    w("> **性质：统计与素材文件，不是结论条目，不进入「证据可追溯率」分母。**"
      "表内短语是启发式发现结果，须人工复核后才可写入 `文风DNA.md`，"
      "**不得直接当作作者签名对外声称**。")
    w("")
    w("## 一、必现词表")
    w("")
    w("> 由 PMI 内部凝聚度（≥2.0 bit）+ 左右邻字熵（≥0.8）+ 频次阈值 三道闸门筛出。"
      "这一节是**「像不像」的主承重墙**：写作时优先复用这些词与搭配，"
      "**不要用同义词替换**——替换即失去辨识度。")
    w("")
    def table(rows, note):
        if not rows:
            w("（无）")
            w("")
            return
        w(note)
        w("")
        w("| # | 短语 | 字数 | 频次 | 每千字 | 覆盖章数 | 首次出现 | 凝聚度(bit) |")
        w("|---|---|---|---|---|---|---|---|")
        for i, (v, g, p, e) in enumerate(rows, 1):
            chs = loc.get(g, [])
            w("| %d | **%s** | %d | %d | %s | %d | 第%04d章 | %.2f |" % (
                i, g, len(g), v, fmt(v * per_k), len(chs),
                chs[0] if chs else 0, p))
        w("")

    w("### 1.1 三字及以上短语（辨识度最高，优先照用）")
    w("")
    table(long_[:top_phrases],
          "长短语承载的是**句式与搭配习惯**，是「像」的最强信号。"
          "表中仍可能混入**跨词边界的碎片**（如「色火焰」「个家伙」——它们是"
          "「紫色火焰」「这个家伙」的片段，因长词被拆散计数而单独过闸）；"
          "**本节是原始发现，含专名与碎片，不可直接照用**——"
          "剔名后可直接执行的那一份见 1.4 节（与机读 `must_list` 同源）。")
    w("### 1.2 双字实词（用词偏好）")
    w("")
    table(bi_c[:top_phrases],
          "名词/动词/形容词类。含**专有名词**（人名、地名、组织、功法），"
          "写原创时**必须替换**。")
    w("### 1.3 虚词性搭配（笔法标记，非内容）")
    w("")
    table(bi_f[:max(20, top_phrases // 3)],
          "连接词/副词类（如「便是」「旋即」）。它们不携带内容，但**高凝聚度 = 笔法指纹**；"
          "这正是一般仿写最容易漏掉的一层。"
          "本表已剔除**通用功能词**（一个 / 什么 / 没有 / 就是 …——谁都有，无区分度）"
          "与**低频偶发词**（每千字不足 0.1 次），并按凝聚度降序排列。")
    w("**硬清单用法**：1.1 与 1.3 的头部条目是「必现」——写作时每千字至少命中 3–5 条；"
      "1.2 是「常用」，自然出现即可，但其中专有名词必须替换。")
    w("")
    # 1.4 可执行必现词：与机读 文风指纹.json 的 must_list 同源（同一份 list，不另算）
    if must_list:
        w("### 1.4 可执行必现词（与机读 `文风指纹.json` 的 `must_list` 逐条一致）")
        w("")
        w("> 上表 1.1–1.3 是**原始发现**，含专有名词与跨词碎片，不能直接照用；"
          "本节是**剔名后可执行的那一份**，与机读 `must_list`（%d 条）完全同源——"
          "写原创时照这一节用，写后闸门的「必现词命中密度」也是按这一份算的。"
          % len(must_list))
        if must_dropped:
            w("> 已剔除疑似专名/纯名词短语 **%d 条**（例：%s）。"
              % (len(must_dropped), "、".join(must_dropped[:12])))
        w("")
        w("｜".join("`%s`" % g for g in must_list))
        w("")
        w("**判定口径**：草稿的必现词命中密度 ≥ 基准密度的 60% 才算「像」；"
          "本节词表即基准，替换同义词会让密度直接掉下去。")
        w("")
    w("## 二、高频单字（用字偏好）")
    w("")
    w("| 排名 | 字 | 频次 | 每千字 |")
    w("|---|---|---|---|")
    for i, (ch, v) in enumerate(args._unigrams[:40], 1):
        w("| %d | %s | %d | %s |" % (i, ch, v, fmt(v * per_k)))
    w("")
    w("## 三、句式骨架")
    w("")
    w("### 3.1 段落长度分布（%d 段）" % len(sk["para_lens"]))
    w("")
    w("| 档位 | 段数 | 占比 |")
    w("|---|---|---|")
    tot_p = max(1, sum(sk["para_len_bins"].values()))
    for k in ("≤12 字（极短）", "13–30 字", "31–60 字", "61–100 字", ">100 字（长段）"):
        if k in sk["para_len_bins"]:
            v = sk["para_len_bins"][k]
            w("| %s | %d | %.1f%% |" % (k, v, 100.0 * v / tot_p))
    if sk["para_lens"]:
        w("")
        w("平均段长 **%.0f 字** · 中位 **%d 字** · 最长 %d 字" % (
            statistics.mean(sk["para_lens"]),
            int(statistics.median(sk["para_lens"])), max(sk["para_lens"])))
    w("")
    w("### 3.2 句长分布")
    w("")
    if sk["sent_lens"]:
        sl = sk["sent_lens"]
        w("平均句长 **%.1f 字** · 中位 %d 字 · 标准差 %.1f · 最长 %d 字；"
          "短句（≤8 字）占 **%.1f%%**，长句（>40 字）占 **%.1f%%**" % (
              statistics.mean(sl), int(statistics.median(sl)),
              statistics.pstdev(sl) if len(sl) > 1 else 0.0, max(sl),
              100.0 * sum(1 for x in sl if x <= 8) / len(sl),
              100.0 * sum(1 for x in sl if x > 40) / len(sl)))
    w("")
    w("### 3.3 句末标点分布")
    w("")
    tot_e = max(1, sum(sk["sent_end"].values()))
    w("| 句末标记 | 句数 | 占比 |")
    w("|---|---|---|")
    for k, v in sk["sent_end"].most_common(8):
        w("| %s | %d | %.1f%% |" % (k, v, 100.0 * v / tot_e))
    w("")
    w("### 3.4 段首模式 Top 20（前 8 汉字）")
    w("")
    w("| # | 段首片段 | 频次 | 首见 |")
    w("|---|---|---|---|")
    for i, (g, v) in enumerate(sk["head"].most_common(20), 1):
        w("| %d | %s…… | %d | 第%04d章 |" % (i, g, v, sk["head_loc"].get(g, 0)))
    w("")
    _names = find_names(sk["head"], baseline_words(getattr(args, "baseline", None)))
    _agg = collections.Counter()
    _loc = {}
    for _g, _v in sk["head"].items():
        _m = mask_names(_g, _names)
        _agg[_m] += _v
        _loc.setdefault(_m, sk["head_loc"].get(_g, 0))
    w("### 3.4b 可迁移段首骨架 Top 20（已剔专名）")
    w("")
    w("> 上一张表是**原文事实**，人名照原样保留；这张表把段首里的专名换成「○」，"
      "同一起句方式下不同人名并成一行——**写原创稿时该抄的是这张**。")
    w("")
    w("> 剔名判据：同一 2–3 字开头在 Top30 段首里被 ≥2 条共享、累计频次 ≥6、"
      "**且不在通用词基线内**，即认定为人名。本书判定出 %d 个：%s。"
      % (len(_names), "、".join(_names) or "**无**（本书段首没有主导性人名，下表与上表同构）"))
    w("")
    w("> 若某条骨架来自游戏面板 / 系统提示（如「载入已完成」「请选择您要加入的」），"
      "它属于本书的**设定文本**，写正文时不要当成叙述句照抄。")
    w("")
    w("| # | 骨架（段首 8 字，○ = 专名） | 频次 | 首见 |")
    w("|---|---|---|---|")
    for i, (g, v) in enumerate(_agg.most_common(20), 1):
        w("| %d | %s…… | %d | 第%04d章 |" % (i, g, v, _loc.get(g, 0)))
    w("")
    w("### 3.5 段尾模式 Top 20（后 8 汉字）")
    w("")
    w("| # | 段尾片段 | 频次 | 首见 |")
    w("|---|---|---|---|")
    for i, (g, v) in enumerate(sk["tail"].most_common(20), 1):
        w("| %d | ……%s | %d | 第%04d章 |" % (i, g, v, sk["tail_loc"].get(g, 0)))
    w("")
    w("## 四、禁用词表（负清单）")
    w("")
    w("> 判定方式不是「这些词不好」，而是**本书实测频次**——本书不用，写作时就不该用。"
      "AI 生成最容易在这里露馅：它会把训练语料里的通用书面腔带进来。")
    w("")
    ban = [r for r in banned if r["freq"] < FREQ_BAN]
    care = [r for r in banned if FREQ_BAN <= r["freq"] < FREQ_CARE]
    w("> **这是「禁用 → 替换」配对，不是纯禁用清单。** 只禁不给替代，模型只会退化成"
      "更平的通用腔。替换优先从本书「必现词表」取同类词；下表给的是没有同类词时的兜底写法。")
    w("")
    w("### 4.1 本书零命中 / 近乎零命中 → **写作禁用**（%d 个）" % len(ban))
    w("")
    if ban:
        w("| 词 | 所属档 | 本书频次 | 每千字 | 替换建议 |")
        w("|---|---|---|---|---|")
        for r in ban:
            w("| **%s** | %s | %d | %s | %s |" % (
                r["word"], r["tier"], r["n"], fmt(r["freq"]), r.get("hint") or "删"))
    else:
        w("（无——本书大量使用通用书面腔，需人工判定是否属作者风格）")
    w("")
    w("### 4.2 本书极少用 → **慎用**（%d 个）" % len(care))
    w("")
    if care:
        w("| 词 | 所属档 | 本书频次 | 每千字 | 替换建议 |")
        w("|---|---|---|---|---|")
        for r in care:
            w("| %s | %s | %d | %s | %s |" % (
                r["word"], r["tier"], r["n"], fmt(r["freq"]), r.get("hint") or "删"))
    else:
        w("（无）")
    w("")
    if skin:
        w("## 五、皮肤五件套（**成套加载，不得拆用**）")
        w("")
        w("> 「骨头像、皮肤不像」是仿写失败的典型形态。这五件是同一层语言皮，"
          "**必须成套加载**——只取其中一件会串味。写文前按本章基调加载对应场景锚点，"
          "连同本节一并读入；锚点机制见 `参考规范/原文锚点规范.md`。")
        w("")
        w("### 5.1 语域（B 层代理，按显式词表计）")
        w("")
        reg = skin["register"]
        w("| 项 | 命中 | 每万字 |")
        w("|---|---|---|")
        w("| 口语标记 | %d | %s |" % (reg["oral_hits"], fmt(reg["oral_per_10k"])))
        w("| 书面/文言标记 | %d | %s |" % (reg["literary_hits"], fmt(reg["literary_per_10k"])))
        w("")
        if reg["oral_top"]:
            w("- 口语标记 Top：%s" % "、".join("%s(%d)" % (a, b) for a, b in reg["oral_top"][:12]))
        if reg["literary_top"]:
            w("- 书面标记 Top：%s" % "、".join("%s(%d)" % (a, b) for a, b in reg["literary_top"][:12]))
        w("")
        w("### 5.2 对话动词体系（硬穿帮项）")
        w("")
        w("> 对白由什么动词引出，是辨识度最高的表面特征之一——同一作者「笑道」上万次、"
          "另一作者个位数，**用错动词立刻穿帮**。")
        w("> **人物层级归属须人工补**：脚本给全书频次表；谁对谁用哪个动词由人工判读后写入 `对话系统.md`。")
        w("")
        if skin.get("dialog_verbs_note"):
            w("> **%s**" % skin["dialog_verbs_note"])
            w("")
        w("| # | 对话动词 | 频次 | 每千字 |")
        w("|---|---|---|---|")
        if skin["dialog_verbs"]:
            for i, (v, c) in enumerate(skin["dialog_verbs"], 1):
                w("| %d | %s | %d | %s |" % (i, v, c, fmt(c * per_k)))
        else:
            w("| — | （未识别到对白引出动词，检查标点规范化是否吞掉了引号） | 0 | 0 |")
        w("")
        w("### 5.3 标点密度（每万字）")
        w("")
        w("| 标点 | 次数 | 每万字 |")
        w("|---|---|---|")
        for p in skin["punctuation"]:
            w("| %s | %d | %s |" % (p["mark"], p["n"], fmt(p["per_10k"])))
        w("")
        w("### 5.4 时间词")
        w("")
        if skin["time_words"]:
            w("| # | 时间词 | 频次 | 每千字 |")
            w("|---|---|---|---|")
            for i, (t, c) in enumerate(skin["time_words"], 1):
                w("| %d | %s | %d | %s |" % (i, t, c, fmt(c * per_k)))
        else:
            w("（无——本书几乎不用时间副词，写文时应避免「忽然 / 旋即」类词）")
        w("")
        w("### 5.5 段落节奏")
        w("")
        rh = skin["paragraph_rhythm"]
        w("- 段数 **%d** · 平均段长 **%.0f 字** · 中位 **%d 字** · P10 **%d 字** · P90 **%d 字**"
          % (rh["para_n"], rh["mean"], int(rh["median"]), rh["p10"], rh["p90"]))
        w("- 短段（≤12 字）占 **%.1f%%** · 长段（>100 字）占 **%.1f%%**"
          % (100.0 * rh["short_ratio"], 100.0 * rh["long_ratio"]))
        w("")
    w("## 六、复算命令")
    w("")
    w("```bash")
    w("python \"文风指纹.py\" --source \"%s\" --book \"%s\"%s \\" % (
        args.source, args.book,
        (" --author \"%s\"" % args.author) if args.author else ""))
    # 2026-10-30 修：复算命令漏了 `--exclude-words`，照着敲出来的 must_list 与本节不一致
    # （实测《完美世界》少了 24 条专名剔除，`小不点`「石昊说道」会重新进必现词表）。
    # 复算命令必须把**实际用过的**参数全写出来，否则它不是复算命令，只是示例。
    if getattr(args, "exclude_words", None):
        w("    --exclude-words \"%s\" \\" % args.exclude_words)
    if getattr(args, "max_chars", None) and meta.get("sampled"):
        w("    --max-chars %d \\" % args.max_chars)
    w("    --out \"文风指纹.md\" --samples \"样本库.md\" --json-out \"文风指纹.json\"")
    w("")
    w("# 机读指纹还要补算签名保护带与逐章分位（缺了写后闸门会静默降级）：")
    w("python \"补算语感指标.py\" --source \"%s\" --json \"文风指纹.json\"%s" % (
        args.source,
        (" --max-chars %d" % args.max_chars) if getattr(args, "max_chars", None) else ""))
    w("")
    w("# 写后回测（写 → 测 → 修 闭环，判据与本节同源）：")
    w("python \"文风审计.py\" --draft <草稿> --fingerprint \"文风指纹.json\" \\")
    w("    --whitelist \".文风白名单\" --out \"审计报告.md\"")
    w("```")
    w("")
    w("## 七、本文件证明不了什么")
    w("")
    w("- **不证明独有性。** 本表是本书的实测频次，不是作者签名——"
      "哪些属作者、哪些属题材，须跑 蒸馏器脚本 `排他性检验.py`。")
    w("- **必现词表不等于写作清单。** 它同时也包含书名、人名、专有名词的组合，"
      "写原创时**必须替换**（边界见 `来源清单.md`）。")
    w("- PMI 是启发式：低频但高辨识度的标志词会漏检，需人工补。")
    w("- 第 3.4/3.5 节的段首段尾片段是**统计高频串**，不是语法定式。")
    w("- 第五节 5.1 语域为 **B 层代理**（按显式词表计，未分词），5.2 对话动词的"
      "**人物层级归属靠人工补**，脚本只给全书频次。")
    w("")
    if meta["warn"]:
        w("> 解析警告：%s" % "；".join(meta["warn"][:5]))
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(L) + "\n")
    return len(L)


def write_samples(path, args, meta, phrases, long_, bi_c, loc, sk, excl=None):
    per_k = 1000.0 / max(1, meta["chars_used"])
    L = []
    w = L.append
    w("# 样本库（骨架与短语）")
    w("")
    w("> 由 蒸馏器脚本 `文风指纹.py` 机械提取。**本文件不是原文摘录库**："
      "收录的是跨章复现的**短语**与**段落骨架**，单条不超过 20 汉字，"
      "不得拼接成可替代原文阅读的片段流。")
    w("> 入库标准为**三重验证**（跨域复现 / 生成力 / 排他性），见 参考规范/样本库规范.md。"
      "脚本自动判可机检的两项，生成力须人工判读。")
    w("")
    w("## 一、常驻短语（跨章复现）")
    w("")
    w("> 覆盖章数 ≥3 者标「跨域复现 ✓」。**带专有名词的条目在写原创时必须替换**——"
      "纯专名已剔除，含专名的给出「可复用写法」（专名换成占位符），照着占位符写即可。")
    w("")
    w("| # | 短语 | 频次 | 覆盖章数 | 每千字 | 跨域复现 | 生成力 | 排他性 | 可复用写法 |")
    w("|---|---|---|---|---|---|---|---|---|")
    excl = [x for x in (excl or []) if x]
    def _is_pure_noun(g):
        """整条短语就是专名（或其拼接）→ 对原创零价值，剔掉。"""
        rest = g
        for w0 in sorted(excl, key=len, reverse=True):
            rest = rest.replace(w0, "")
        return len(rest) < 2
    def _mask(g):
        out = g
        for w0 in sorted(excl, key=len, reverse=True):
            if w0 in out:
                out = out.replace(w0, "〔专名〕")
        return out
    cand = [t for t in (long_ + bi_c) if len(loc.get(t[1], [])) >= 2]
    kept = [t for t in cand if not _is_pure_noun(t[1])][:40]
    dropped_nouns = len(cand[:40]) - len(kept)
    for i, (v, g, p, e) in enumerate(kept, 1):
        chs = loc.get(g, [])
        w("| %d | `%s` | %d | %d | %s | %s | 待人工判读 | 未验证 | `%s` |" % (
            i, g, v, len(chs), fmt(v * per_k),
            "✓" if len(chs) >= 3 else "—", _mask(g)))
    if dropped_nouns > 0:
        w("")
        w("> 已从候选前 40 条中剔除 **%d 条纯专名短语**（人名 / 地名 / 组织名 / 设定名）。"
          "它们频次最高但写原创时一条都用不上——留在表里只会把写手引向照抄专名。" % dropped_nouns)
    w("")
    w("## 二、段落骨架（复用模板）")
    w("")
    w("> 段首/段尾的高频串，是这位作者**开段与收段**的惯性写法。"
      "每条给出定位与原文片段（≤20 汉字），可回原文复核。")
    w("")
    skel_items = []
    for g, v in sk["head"].most_common(15):
        if v >= 2:
            skel_items.append(("段首", g, v, sk["head_loc"].get(g, 0)))
    for g, v in sk["tail"].most_common(15):
        if v >= 2:
            skel_items.append(("段尾", g, v, sk["tail_loc"].get(g, 0)))
    def _mask_sk(g):
        out = g
        for w0 in sorted([x for x in (excl or []) if x], key=len, reverse=True):
            if w0 in out:
                out = out.replace(w0, "〔专名〕")
        return out
    for i, (kind, g, v, gno) in enumerate(skel_items, 1):
        w("### 骨架 %d · %s模式" % (i, kind))
        w("")
        w("- Sources: 作品-01 / 第%04d章" % gno)
        w("- 可复用骨架: %s" % _mask_sk(g))
        w("- 引证: %s" % g)
        w("- Evidence type: 作品呈现")
        w("- 频次: %d 次（每千字 %s）" % (v, fmt(v * per_k)))
        w("- 生成力: 待人工判读")
        w("- 排他性(未验证): 本包未跑对照语料；不得据此声称作者独有")
        w("- Confidence: high（频次与定位可机械复算）")
        w("")
    w("## 三、使用边界")
    w("")
    w("- 本库条目供**化用**，不得整段照抄；单条 ≤20 汉字。")
    w("- 含原作人物、地名、组织、专有设定、标志性意象的条目，"
      "写原创时**必须替换**。")
    w("- 「排他性」列在跑过 蒸馏器脚本 `排他性检验.py` 之前一律为「未验证」，"
      "**不得对外声称这些是该作者独有**。")
    w("")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(L) + "\n")
    return len(skel_items)


def write_json(path, args, meta, must_list, banned, skin, metrics, chapters=None):
    """机读指纹。供 `工具/文风审计.py` 的写后回测消费，口径与 `文风指纹.md` 完全一致。

    不解析 Markdown 表格——表格是给人看的，格式一改就断；机读与人类可读分开存。

    **2026-10-23：签名保护带与节奏量带子必须在这一次就写出来。**
    `sig_profile()` / `chapter_bands()` 早就定义在本文件里，但 main 从不调用，
    于是按 SKILL.md 第 6 步（只需跑一次 `文风指纹.py`）产出的 json 只有 metrics，
    没有 `sig_bands` / `chapter_bands`；装配器门禁 7 随即拒装，必须再手工跑一次
    `补算语感指标.py` 才能过——而 SKILL.md 的流程里没有这一步。
    实测证据：skill 自带的 `自检v2.py` 因此直接崩在门禁 7（2026-10-23）。
    现在两个带子在这里一并算出；`补算语感指标.py` 只留给 2026-10-23 之前的旧指纹。
    """
    ban = [{"w": r["word"], "n": r["n"], "tier": r["tier"],
            "replace": r.get("hint") or ""}
           for r in banned if r["freq"] < FREQ_BAN]
    care = [{"w": r["word"], "n": r["n"], "tier": r["tier"],
             "replace": r.get("hint") or ""}
            for r in banned if FREQ_BAN <= r["freq"] < FREQ_CARE]
    payload = {
        "schema": "style-fingerprint/v1",
        "book": args.book,
        "author": args.author,
        "source": os.path.basename(args.source),
        "corpus": {
            "chapters_used": meta["chapters_used"],
            "chapters_total": meta.get("chapters_total"),
            "chars_used": meta["chars_used"],
            "chars_total": meta.get("chars_total"),
            "enc": meta["enc"],
            "sampled": meta.get("sampled", False),
            "stride": meta.get("stride", 1),
            "max_chars": meta.get("max_chars", 0),
        },
        "metrics": metrics,
        "must_list": must_list,
        "banned_list": ban,
        "care_list": care,
        "dialog_verbs": [{"v": v, "n": c} for v, c in (skin["dialog_verbs"] if skin else [])],
        "skin": skin,
        "generated_by": "文风指纹.py",
    }
    # 两个带子：逐章分布，不是全书均值。缺任一项，写后审计会静默降级（保护带全跳过、
    # 节奏量退回「全书均值±30%」——那套带子实测把作者自己的 20 章判死 17 章）。
    if chapters:
        _sig = sig_profile(chapters)
        _chb = chapter_bands(chapters, meta)
        if _sig:
            payload["sig_bands"] = _sig
        if _chb:
            payload["chapter_bands"] = _chb
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    return payload


def main():
    ap = argparse.ArgumentParser(
        description="从原文机械提取文风指纹（必现词 / 骨架 / 禁用词 / 皮肤五件套）")
    ap.add_argument("--source", required=True, help="原文本文件")
    ap.add_argument("--book", default="")
    ap.add_argument("--author", default="")
    ap.add_argument("--out", required=True, help="文风指纹.md 输出路径")
    ap.add_argument("--samples", default="", help="样本库.md 输出路径（可省）")
    ap.add_argument("--json-out", dest="json_out", default="",
                    help="机读指纹 JSON 输出路径（供 文风审计.py 消费）")
    ap.add_argument("--max-chars", type=int, default=1200000,
                    help="统计上限汉字数，默认 120 万（0=全书）。超限时按**全书等距抽样**，"
                         "不是头部截断——多书 / 长篇才不会只覆盖开头")
    ap.add_argument("--exclude-words", default="",
                    help="专名表文件（每行一个），用于把专有名词从**机读必现词表**里剔除；"
                         "专名在原创稿里必须替换，留在表里会让写后审计永远误判。"
                         "缺省时会自动用 `专名识别.py` 的统计判定（见 --no-baseline）")
    ap.add_argument("--baseline", help="通用词基线路径（缺省取 工具/参考语料/通俗词白名单.json）")
    ap.add_argument("--no-baseline", action="store_true",
                    help="关掉统计剔专名，只用电面启发式（审计历史结果时用）")
    ap.add_argument("--min-count", type=int, default=8, help="短语频次下限")
    ap.add_argument("--top-phrases", type=int, default=60)
    ap.add_argument("--max-n", type=int, default=5, help="短语最长字数")
    args = ap.parse_args()

    chapters, meta = collect_chapters(args)

    sys.stderr.write("已载入 %d 章 / %d 汉字%s，开始短语发现……\n"
                     % (meta["chapters_used"], meta["chars_used"],
                        ("（全书等距抽样，步长 %d）" % meta["stride"])
                        if meta.get("stride", 1) > 1 else "（全书）"))
    phrases, _ng, uni, _total = discover_phrases(
        chapters, args.min_count, max_n=args.max_n)
    if not phrases:
        sys.stderr.write("警告：没有短语通过 PMI/熵 闸门，请下调 --min-count\n")

    per_k = 1000.0 / max(1, meta["chars_used"])
    long_, bi_c, bi_f = split_tables(phrases, per_k=per_k)
    n_long = args.top_phrases
    n_bi = args.top_phrases
    n_func = max(20, args.top_phrases // 3)
    sel = [g for _v, g, _p, _e in (long_[:n_long] + bi_c[:n_bi] + bi_f[:n_func])]
    loc = phrase_locations(chapters, sel)

    sk = skeleton(chapters)
    banned = banned_report(chapters, per_k)
    _excl_for_verbs = []
    if args.exclude_words:
        with open(args.exclude_words, encoding="utf-8") as f:
            _excl_for_verbs = [ln.strip() for ln in f
                               if ln.strip() and not ln.startswith("#")]
    skin = skin_report(chapters, per_k, _excl_for_verbs)
    # 2026-11-06 加固：对话动词表「看起来正常其实没跑」的看门狗。
    # 原实现扫的是无标点纯汉字串，而 DIALOG_VERB_RE 带「后面紧跟标点」的前瞻 →
    # 正则部分恒不生效，整张表只剩 SEED 兜底的 1–3 个词（《龙族》150 万字只出「问道 3 次」），
    # 而 md 照样渲染成一张有表头有数字的正常表格，没人会怀疑它。
    # 现在：条数 < 3 一律显式告警，并在 md 的 5.2 节里写明「本表可能未生效」。
    _dv_n = len(skin.get("dialog_verbs") or [])
    if _dv_n < 3:
        _w = ("⚠️  对话动词表仅 %d 条——DIALOG_VERB_RE 很可能没有生效。"
              "该正则要求「说/道」后紧跟标点，只能扫**带标点原文**（collect_raw），"
              "扫纯汉字串会恒不命中；若确属对话极少、以叙述为主的作品，可忽略本告警。"
              % _dv_n)
        sys.stderr.write(_w + "\n")
        skin["dialog_verbs_note"] = _w
    metrics = compute_metrics(chapters, meta)

    must_list = []
    _seen = set()
    excl = []
    if args.exclude_words:
        with open(args.exclude_words, encoding="utf-8") as f:
            excl = [ln.strip() for ln in f if ln.strip() and not ln.startswith("#")]
    kept_long, dropped = filter_proper_nouns(long_, sk, excl)
    # 2026-10-19 修：`must_list` 的后半段取自「双字实词」，而这一段**原先完全没过滤**，
    # 于是两个字的人名 / 地名照样进必现词（实测《斩神》的 `百里`、`曹渊`、`迦蓝`
    # 都列在 must_list 里——它们在原创稿里必须替换，留着会让命中密度永远不达标）。
    # 这里只按专名表**精确排除**，不套用 filter_proper_nouns 的其它启发式：
    # 双字词里「眼眸」「眼角」这类纯名词同样是有效笔法标记，过度删除会削弱指纹。
    _ex = set(excl)
    bi_kept = [x for x in bi_f if x[1] not in _ex]
    dropped.extend(x[1] for x in bi_f if x[1] in _ex)

    # 2026-10-23：统计剔专名（`专名识别.py`）。启发式（姓氏/后缀/无动词）漏掉的那批
    # 设定专名（「五色祭坛」「不死神药」「太古皇」）在这里被「四本无关作者的书零命中」
    # 抓住。为什么必须剔：专名在原创稿里必须替换，留着会让「必现词命中密度」永远不达标，
    # 而且会把买家引去照抄原作的名字。
    # **动作词不许剔**：「挣断」「深吸」这类是笔法标记，只是恰好没出现在基线书里。
    bl_dropped = []
    if not getattr(args, "no_baseline", False):
        try:
            PR = load_module("专名识别.py", "proper_noun_detector")
            _words, _bnames, _bpath = PR.load_baseline(getattr(args, "baseline", None))
        except Exception as _e:                    # 无基线不阻断，但必须说出来
            _words, _bnames = None, []
            sys.stderr.write("⚠️  基线剔除不可用（%s）——只用电面启发式\n" % _e)
        if _words:
            _heads = [g for g, _v in sk["head"].most_common(20)]

            def _not_proper(tok):
                tier, _why = PR.classify(tok, _words.get(tok, 0), len(_bnames), _heads)
                # 只剔**高置信**专名。统计档（无任何电面线索、仅凭「基线零命中」）
                # 太容易误伤「宛若」「太阳」这类真签名词，留给门禁 5 去用，不进必现词表。
                if tier == "专名-高置信":
                    bl_dropped.append(tok)
                    return False
                return True

            kept_long = [g for g in kept_long if _not_proper(g)]
            bi_kept = [x for x in bi_kept if _not_proper(x[1])]
            dropped.extend(bl_dropped)

    for g in (kept_long[:n_long] + [g for _v, g, _p, _e in bi_kept[:n_func]]):
        if g not in _seen:
            _seen.add(g)
            must_list.append(g)
    text_all = collect_text(chapters)
    metrics["must_hit_per_k"] = (
        sum(text_all.count(w) for w in must_list) * 1000.0
        / max(1, len(CJK.findall(text_all))))
    metrics["must_size"] = len(must_list)
    metrics["proper_nouns_dropped"] = len(dropped)
    metrics["proper_nouns_baseline_dropped"] = len(bl_dropped)

    args._unigrams = [(c, v) for c, v in uni.most_common() if CJK.match(c)]

    write_fingerprint(args.out, args, meta, long_, bi_c, bi_f, loc, sk, banned,
                      args.top_phrases, skin=skin, metrics=metrics,
                      must_list=must_list, must_dropped=dropped)
    print("已写出 %s" % args.out)
    if args.samples:
        n = write_samples(args.samples, args, meta, phrases, long_, bi_c, loc, sk, excl + dropped)
        print("已写出 %s（段落骨架 %d 条）" % (args.samples, n))
    if args.json_out:
        write_json(args.json_out, args, meta, must_list, banned, skin, metrics, chapters)
        print("已写出机读指纹 %s" % args.json_out)
    print("短语 %d 条通过闸门（长 %d / 双字实词 %d / 虚词搭配 %d）· 段 %d · 句 %d "
          "· 禁用候选 %d · 对话动词 %d · 机读必现词 %d（剔专名 %d，其中基线剔 %d）"
          % (len(phrases), len(long_), len(bi_c), len(bi_f),
             len(sk["para_lens"]), len(sk["sent_lens"]), len(banned),
             len(skin["dialog_verbs"]), len(must_list), len(dropped), len(bl_dropped)))
    if long_:
        print("Top 长短语：" + "、".join(g for _v, g, _p, _e in long_[:12]))


if __name__ == "__main__":
    main()
