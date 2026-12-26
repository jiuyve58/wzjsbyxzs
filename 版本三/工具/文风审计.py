#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
文风审计.py —— 写后回测器（写 → 测 → 修 闭环里的「测」）

它补的是既有验收体系完全测不到的一环。
既有的门禁（四动作测试 / 证据可追溯率 / 保真度盲测）全部跑在**交付之前**；
真正写文那一刻，没有任何东西约束模型，它会滑回自己的先验——通用文学腔。
本脚本把「写后回测」变成可执行的机械步骤：拿一段生成出来的正文（草稿），
对照该书语料的**实测区间**与文风指纹逐项判定，不合格返回非零退出码。

判据来源（可只用其一）
    --baseline 原文文件      直接用原文现算区间（最可靠）。多书用逗号分隔。
    --fingerprint 指纹.json  读 文风指纹.py --json-out 产出的机读指纹，
                             额外提供必现词表 / 禁用词表 / 对话动词表。

防抄写（原文锚点）
    --anchors 原文锚点/ 目录。锚点是**原作原文摘录**，写文时整篇推进上下文；
    模型很容易顺手抄下来。本项机械检查草稿与任一锚点的**最长连续重合**，
    超过 --anchor-overlap-limit（默认 15 汉字）即判 FAIL；
    另查 4-gram 重合率（--anchor-ngram-limit，默认 0.08），抓碎片式抄袭。
    比较前同样享受白名单遮蔽——登记过的作者保留写法不算抄袭。

白名单遮蔽
    --whitelist 文件，每行一条**作者明确要保留的写法**（可写正则）。
    审计前先把这些写法从草稿里遮蔽掉再跑词表检查，避免把作者特征当「AI 味」误杀。
    机制借自 oh-story-claudecode 的 .deslop-whitelist + style-whitelist.js。
    注意：遮蔽**只作用于词表检查**，不影响句长 / 段长等结构量的计算。

退出码
    0 = 全部 PASS
    1 = 存在 FAIL（须重写）
    2 = 输入错误

用法
    python 文风审计.py --draft 草稿.md --baseline 原文.txt \
        --fingerprint 文风指纹.json --whitelist .文风白名单 --round 1
"""

import argparse
import difflib
import glob
import hashlib
import importlib.util
import io
import json
import os
import re
import statistics
import sys

CJK = re.compile(r"[\u4e00-\u9fff]")
SENT_SPLIT = re.compile(r"[。！？…]+")
PARA_SPLIT = re.compile(r"\n+")
QUOTE_SPAN = re.compile(r"[「『“\"][^」』”\"]*[」』”\"]")
PUNCT_MARKS = "！？…"

# 口语标记词表：与 `文风指纹.py` 的 ORAL_MARKERS **逐字一致**（同源判据）。
# 用途：这是「口语痞气」唯一可机算的载体。盲测里评分体判「无的口语痞气」，
# 不是玄学——实测原书 60.6 处/万字，仿写稿只有 15.3 处/万字，差 4 倍。
ORAL_MARKERS = frozenset("""
吧 呢 啊 啦 嘛 哦 嗯 呀 呗 喂 哎 唉 哈 嘿 哎哟 嗨 咋 啥 甭 俺 咱
罢了 算了 得了 也罢 不成 不成想 老头儿 丫头 小子 家伙 混账 该死
""".split())

# 括号吐槽（内心戏外化）：中文括号内 1–80 字。原书 6.1 处/万字。
BRACK_SPAN = re.compile(r"[（(][^）)]{1,80}[）)]")

# 比喻标记：六词口径（不含「一般/一样」——那两个词多义，会把普通比较算成比喻）。
# 原书 15.11 处/万字（=1.51/千字）。
SIM_MARKS = re.compile(r"像|仿佛|如同|好似|似的|宛如|犹如")

# 顶针链：「很平，平得没有起伏」「凉的，凉得不像室内」——同一个字在相邻两个分句里
# 复现，后一句还带「得」。第一版只写了「X得A，A…」，漏掉了更常见的「A，A得B」，
# 实测漏检 22 处（把 57/万字漏成 0）。**两种都要抓**，所以正则按「同字 + 逗号 + 同字得」。
# 这是「照着数值填」最典型的痕迹（为了拉长句长，把形容词接成串）。
# 实测原书 0.06/万字（近乎为零），而按指标硬写的稿子到 4.99/万字。
DINGZHEN = re.compile(r"([\u4e00-\u9fff])[的了]?，\1得")

# 文学腔比喻收尾：只数「宛如/犹如/好似/似的/宛若/恍若」六个书面比喻词。
# **2026-10-22 修**：本项自 2026-10-19 起就写在 STRUCT_CHECKS 里，但 compute_metrics
# 从未计算它 → 草稿侧恒取 0.0，区间下界也恒为 0 → 永远是 PASS。这是「判据没报错
# ≠ 判据在跑」的第二个实例（第一个是包体自检的清单门禁）。现补上计算。
SIM_LIT_MARKS = ("宛如", "犹如", "好似", "似的", "宛若", "恍若")

# ---- 去 AI 腔三件（与 `文风指纹.py` 逐字同源；取舍理由见该文件同名注释） ----
# 翻案腔：AI 0.73 / 人类 0.22（3.4 倍，lieflat 283 万字对照研究）。
# 2026-10-22 扩了三种同义变体。**刻意不含「不是 X，是 Y」**——实测原著 8.1/万字
# （AI 腔对照组 0），那是作者自己的转折句式；抓它等于把作者风格判成 AI 腔。
# 这条是「用户报的漏检 6 条」里唯一一条查完决定不抓的。
FANAN_RE = re.compile(
    r"不是[^，。！？…]{1,20}[，]?而是|并非[^，。！？…]{1,20}[，]?而是"
    r"|这不是[^，。！？…]{1,20}[，]?这(?:就)?是"
    r"|与其说[^。！？…]{1,25}(?:不如|更像|倒不如)"
    r"|不在于[^。！？…]{1,20}(?:而)?在于")
# 抽象收尾与说不清式：原著 0–8.1/万字，AI 腔对照组 317.5（40 倍），本轮最强两条。
ABS_TAIL_RE = re.compile(
    r"一种[^，。！？…]{0,14}?(?:感觉|情绪|力量|滋味|东西|气氛|悲伤|孤独|恐惧|温暖|感动)"
    r"|(?:涌上|蔓延|弥漫|笼罩|升腾)(?:心头|全身|四周|心间)")
VAGUE_RE = re.compile(r"(?:难以名状|说不清|道不明|莫名的|说不出的)")
# ④ 故事层两项（2026-10-22 第三批）：顿悟式转折 / 巧合解围。
# 文本层管「句子像不像 AI」，这两项管「故事是不是 AI 编的」。
# 原著 24 篇锚点：0–4.1/万字；AI 腔对照组 75.2 / 225.6（18 倍 / 55 倍）。
# 「竟然／居然」不算巧合——原著最高 28.7/万字，那是辰东的高频词。
EPIPHANY_RE = re.compile(r"终于(?:明白|懂了|知道)|这才明白|恍然大悟|忽然明白"
                         r"|明白过来|瞬间明白|一下子明白|总算明白")
COINCIDENCE_RE = re.compile(r"正好|恰好|正巧|凑巧|碰巧|没想到|不料|偏偏")

# ⑤ 篇内聚集（2026-10-22 第三批）：密度判据在 3000 字一章上不成立（见局限与边界附二），
# 所以改成看「聚不聚」。同一段里出现 ≥2 种 AI 标记，或连续多段都有标记，才是真信号。
# 实测：原著 24 篇锚点「段内 ≥2 种」**全部为 0**、最长连续有标段 **≤1**；
# AI 腔对照组 40/百段、最长连 4。零误杀、40 倍区分。
AI_FLAG_FNS = ('FANAN_RE', 'ABS_TAIL_RE', 'VAGUE_RE')
# 拟人化喻体：AI 0.018 / 人类 0.002（7.3 倍）。**只治抽象喻体，不压总比喻量**
# （同研究实测人类用比喻是 AI 的 2.4 倍，一刀切压比喻会反向失真）。
SIM_ABS_RE = re.compile(r"像|仿佛|如同|好似|似的|宛如|犹如")
SIM_ABS_WORDS = tuple("""
记忆 时间 命运 情绪 灵魂 意义 存在 孤独 欲望 真相 历史 时代 秩序 规则 文明
温度 重量 颜色 形状 答案 问题 选择 代价 慈悲 永恒 虚无 恐惧 希望 悲伤 喜悦
痛苦 沉默 距离 边界 逻辑 体系 结构 本质 洪流 长河 牢笼 齿轮 剧场 棋局
""".split())
# 层叠的「的」：一句「的」≥4 次。本书原文 24 篇锚点全为 0，AI 腔对照组 44.2/万字。
DE_SEG_SPLIT = re.compile(r"[，。！？…；\n]")
# 层叠的「的」判据的另一半：**分句必须够长**。实测反例——
# 「不是驿里的钟——驿里的钟是铁的」13 字里 3 个「的」，是正常短句，不是 AI 腔。
# 加 ≥15 字门槛后：原著 24 篇最高 4.1/万字、AI 腔对照组 303/万字、该误杀样本归 0。
DE_STACK_MIN_LEN = 15
MASK_CHAR = "\u3000"

# ---- 签名保护带（2026-10-22 第四批）----
# 通用去 AI 清单里有一批「禁止项」，在网文里恰恰是作者签名。照清单硬删，
# 换来的是「干净」和「不像」。折中档不判「禁」，判「带」：
#   上限 = 该作者单章最大值 × 1.15（超了像 AI 的堆砌，FAIL）
#   下限 = 该作者章节分布的 p05（低了是被清单削平了，只 WARN）
# 带子来自指纹里的 `sig_bands`（由 补算语感指标.py 从源书逐章算出），此处不写死。
DUN3_RE = re.compile(r"[\u4e00-\u9fff]{1,6}、[\u4e00-\u9fff]{1,6}、[\u4e00-\u9fff]{1,6}")
FANAN_PLAIN_RE = re.compile(r"不是[^，。！？…]{1,20}[，]?[是这]")
SUBJ_HEAD_RE = re.compile(
    r"^(他|她|它|我|你|那|这|一|两|三|四|五|六|七|八|九|十|百|千|万|"
    r"众人|所有人|其他|有人|没人|谁)")
HALF_PUNCT_RE = re.compile(r"(?<=[\u4e00-\u9fff])[,\.\?\!\:;]|[,\.\?\!\:;](?=[\u4e00-\u9fff])")
SIG_UPPER_FACTOR = 1.15
SIG_UPPER_FLOOR_PER_10K = 3.33

# ---- 碎句化聚集（2026-10-22 第五批，判据 37 → 38）----
# 单项全都不超标、八项长度量却**同时**朝「越写越碎」的方向偏出 —— 这是 AI 稿
# 唯一稳定的形状：一句一段、段长十几字、逗号少、四十字以上的长句绝迹。
# 单项判据抓不到它：每一项都只是「略微偏出」，量级不够触发 FAIL。
# 标定全部是实测，且**没有一份用于调参**：
#   《遮天》随机 30 个完整章                     最大 6/8（2 章），中位 1–3，≥7 的 0 章
#   包内原创示例 2 章                            0/8、0/8
#   无包 AI 稿 4 篇（战斗/日常/心理/群像）        8/8、8/8、7/8、7/8
# 故：≥7 判 FAIL，=6 判 WARN，短稿（<1500 汉字）不判 —— 长度量在短稿上噪声过大。
FRAG_KEYS = (
    "sent_mean",          # 平均句长（偏短）
    "sent_short_ratio",   # 短句占比（偏高）
    "para_med",           # 段长中位数（偏短）
    "short_para_ratio",   # 短段占比（偏高）
    "comma_period",       # 逗号/句号比（偏低）
    "sent_long_ratio",    # 长句占比（偏低）
    "quote_para_ratio",   # 引号段占比（偏高）
    "dialog_ratio",       # 对话字数占比（偏高，一句一段的伴随症状）
)
FRAG_FAIL_N = 7
FRAG_MIN_CJK = 1500

# (key, 中文名, 单位, 判哪一侧, 阅读后果)
# 「阅读后果」不是类别名——读者感到什么是它唯一的意义（取自 story-deslop 的报告格式）。
SIG_CHECKS = [
    ("dash_per_10k", "破折号密度", "/万字", "upper",
     "破折号是「解释性停顿」，一章里反复用，读起来像作者在给自己加注解"),
    ("ellip_per_10k", "省略号密度", "/万字", "upper",
     "省略号连着用，等于每句都在拖长音，情绪被稀释成背景噪音"),
    ("quest_per_10k", "问号密度", "/万字", "upper",
     "满篇反问读起来像说教，人物像在跟读者吵架而不是跟对手说话"),
    ("dun3_per_10k", "三连顿号密度", "/万字", "upper",
     "三连顿号是列举腔，用多了像在报菜名，气势变成清单"),
    ("fanan_plain_per_10k", "「不是X是Y」密度", "/万字", "upper",
     "每句话都在替读者下结论，叙述者抢了人物的戏"),
    ("stru_same_pct", "相邻句同构率", "%", "upper",
     "相邻两句结构一样，读起来像表格的两行，节奏被压平"),
    ("head_nosubj_pct", "段首零主语率", "%", "lower",
     "段首**不带主语**（场景 / 物件 / 动作起句）的段落占比。这个比例低了，说明段首多是「他…」「这…」，"
     "读起来像流水账；原著 84% 的段落是不带主语开场的"),
]


def sig_locate(raw, key):
    """定位到具体段落——报告写「第几段」而不是「密度超标」，人才改得动。"""
    pats = {
        "dash_per_10k": r"——",
        "ellip_per_10k": r"……",
        "quest_per_10k": r"[？?]",
        "dun3_per_10k": DUN3_RE.pattern,
        "fanan_plain_per_10k": FANAN_PLAIN_RE.pattern,
    }
    pat = pats.get(key)
    if not pat:
        return ""
    hits = []
    for i, p in enumerate([x.strip().lstrip("\u3000") for x in raw.split("\n") if x.strip()], 1):
        if re.search(pat, p):
            hits.append(i)
    if not hits:
        return ""
    more = "" if len(hits) <= 3 else "、…共 %d 段" % len(hits)
    return "第 " + "、".join(str(i) for i in hits[:3]) + " 段" + more


def sig_metrics(raw):
    """签名保护带七项 + 半角标点计数。与 `文风指纹.py` 同名函数逐行同源。"""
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


# 结构量判据：key -> (中文名, 相对容差, 绝对容差下限, 单位)
# 场景相关度高的项（对话占比 / 短段占比）自然波动大，容差放宽到 0.40，避免误报。
# 判据总数（**唯一出处**）。加/删判据时改这里——
# `作者Skill组装.py` 的「局限与边界」会读这个数，不再各处手写 37/38。
TOTAL_CHECKS = 38

STRUCT_CHECKS = [
    ("sent_mean",         "平均句长",          0.30, 0.50, "字"),
    ("sent_sd",           "句长标准差",        0.40, 0.50, ""),
    ("sent_short_ratio",  "短句占比（≤8 字）", 0.30, 0.02, ""),
    ("para_med",          "段长中位数",        0.30, 1.00, "字"),
    ("short_para_ratio",  "短段占比（≤12 字）", 0.40, 0.02, ""),
    ("punct_per_10k",     "！？… 每万字密度",  0.50, 1.00, "/万字"),
    ("dialog_ratio",      "对话字数占比",      0.40, 0.02, ""),
    ("comma_period",      "逗号/句号比",       0.40, 0.05, ""),
    # 口语层与标点层（2026-10-19 新增）。
    # 起因：两轮六维盲测里，评分体对带包稿的判词稳定落在「无的口语痞气、句子过匀」，
    # 而旧版 8 项结构判据全是句长/段落/对白类，没有一项能抓到「语感层」。
    # 实测带包稿：口语标记 15.3/万字（原书 60.6）、括号 0（原书 6.1）、感叹号 0（原书 24.0）。
    ("oral_per_10k",      "口语标记密度",      0.30, 6.00, "/万字"),
    ("brack_per_10k",     "括号吐槽密度",      0.50, 1.50, "/万字"),
    ("em_per_10k",        "感叹号密度",        0.50, 1.50, "/万字"),
    ("sim_per_10k",       "比喻标记密度",      0.50, 2.00, "/万字"),
    ("sim_lit_per_10k",   "文言比喻词密度",    0.80, 0.50, "/万字"),
    ("sent_long_ratio",   "长句占比（>40 字）", 0.30, 0.02, ""),
    # 引号段占比：对白「嵌在叙述里」还是「一句一段」。
    # 原书 22.9%；实测「一句一段」的稿子到 50%，段长中位与平均句长会被同时拖垮，
    # 而这两项自己只会报「偏短」，不会告诉你根因是分段方式。
    ("quote_para_ratio",  "引号段占比",        0.35, 0.03, ""),
    # 顶针链（「X的，X得Y」「X，X得Y」）：原书 0.02/万字（230 万字里 4 处），近乎为零。
    # 容差 0.80 + 绝对容差 5.0 是「短稿统计噪声」——3000–4000 字的稿子允许 2 处，3 处即 FAIL。
    # 此项专治「为拉长句长把形容词接成串」：硬写一稿实测 56.97/万字，差 2800 倍。
    ("dingzhen_per_10k",  "同字接龙密度",        0.80, 5.00, "/万字"),
    # ---- 去 AI 腔三件（2026-10-22）----
    # 三项的判据线都**由本书原文基准推出**（相对容差 + 绝对容差），不写死外部阈值。
    # 实测：辰东 24 篇锚点 翻案 0–4.1、拟喻 0–4.1、的叠 0；AI 腔对照组 177 / 44.2 / 44.2。
    # 翻案腔容差 0.80 + 绝对 2.0：原著 4.1 时上限 9.4，对照组 177 → 判 FAIL，余量 19 倍。
    ("fanan_per_10k",     "翻案腔密度",        0.80, 8.00, "/万字"),
    ("sim_abs_per_10k",   "抽象喻体密度（像＋抽象词）", 0.80, 8.00, "/万字"),
    # 的叠：原著全 0，容差 0 + 绝对 2.0 就是「几千字里最多 1 处」的噪声带。
    ("de_stack_per_10k",  "层叠的「的」密度",  0.80, 8.00, "/万字"),
    # 2026-10-22 第二批：抽象收尾 / 说不清式。原著 24 篇锚点 0–8.1/万字，
    # AI 腔对照组 317.5/万字（40 倍）——比第一批三项区分度更高。
    #
    # **绝对容差 6.0，不是 2.0**（2026-10-22 晚修正）。原因：密度判据在短稿上不稳。
    # 实测拿原著自己的 24 篇锚点（各约 2450 字）跑闸门，绝对容差 2.0 时 **10 篇被判 FAIL（42%）**——
    # 因为 1 处在 2450 字里就是 4.1/万字，正好顶破区间上限。那是统计噪声，不是 AI 腔。
    # **8.0 是怎么定的：扫描出来，不是拍出来的。** 试 6 / 8 / 10 / 12 / 14 / 18 六档，
    # 只有 ≥8 时 24/24 原著锚点全过；而 AI 腔对照组在每一档都稳定 5 项全 FAIL。
    # 也就是说 8 是「零误杀」的最小值，再往上放只会削弱检出，不会提高准确率。
    # 这也说明一件更根本的事：**密度判据在 2500 字的样本上本来就不稳**——
    # 特征在篇内是聚集的，不是泊松均匀分布。要真正稳，得改成计数制 + 篇内聚集度，
    # 那是下一轮的事；这一轮先用「零误杀的最小容差」把假警报压下去。
    ("abs_tail_per_10k",  "抽象收尾密度",      0.80, 8.00, "/万字"),
    ("vague_per_10k",     "说不清式密度",      0.80, 8.00, "/万字"),
    # 故事层（2026-10-22 第三批）。容差与上面五项同口径 = 短稿噪声带。
    ("epiphany_per_10k",  "顿悟式转折密度",    0.80, 8.00, "/万字"),
    ("coincidence_per_10k", "巧合标记密度",    0.80, 8.00, "/万字"),
]

# 必现词命中的最低保留比例：草稿达到基准密度的这个比例即算 PASS
MUST_KEEP = 0.60

# 禁用词容错：每 N 个汉字允许 1 处命中。
# 理由：禁用词判据是「全书近乎零命中（< 0.02/万字）」，在几千字的草稿上，
# 作者本身偶发的 1–2 次使用就是纯统计噪声（实测：真实《剑来》片段 9811 字里
# 命中 2 处，而其全书频次低于判定线）。硬性要求 0 会让真稿恒判 FAIL。
# AI 腔的量级完全不同（实测 238 字里命中 19 处），所以按长度缩放仍能干净区分。
BANNED_ALLOW_PER_CHARS = 2000

# 防抄写：草稿与任一原文锚点的**最长连续重合**不得超过 N 个汉字。
# 15 字是「短语级借用」与「整句搬运」的分界；超出即判不合格。
# 实测正常原创 11 篇对全部锚点的最大连续重合是 5 汉字 → 15 有 3 倍余量，不要再往下调，
# 调到 8–10 会开始把「深吸一口气」「他抬起头，看见」这类高频短语算成抄袭。
ANCHOR_OVERLAP_LIMIT = 15

# 防抄写第二道：4-gram 重合率（草稿的 4 字片段有多大比例出现在该锚点里）。
# 唯一能抓「碎片式抄袭」的指标——每抄十几个字改几个字，连续重合永远压在 15 以内。
# 实测：正常原创最大 0.0058（截到 100 汉字时 0.0103）；碎片抄袭 0.398–0.457；整段搬运 1.000。
ANCHOR_NGRAM_LIMIT = 0.08
NGRAM_N = 4

# ---- 哪些结构量是「阻断型」（2026-10-23 修）----
# `STRUCT_CHECKS` 里前 16 项是节奏量：测的是「像不像这一种场景」，不阻断（scene 差异大）。
# 后 7 项是去 AI 腔 5 + 故事层 2：测的是「是不是 AI 的写法」，**必须阻断**。
# 原来它们挤在同一个 for 循环里，被统一写成 status="WARN", soft=True，于是**永不 FAIL**。
# 实测后果：厚段 AI 稿「抽象收尾 12.7/万字」（上限 9.1）、「说不清式 16.9」（上限 8.7）
# 两项都超限，报告只给 WARN、结论仍是「通过」——而文档写的却是「去 AI 腔 5 → FAIL」。
# 判据不阻断，等于没接上。
HARD_FAIL_KEYS = {
    "fanan_per_10k", "sim_abs_per_10k", "de_stack_per_10k",
    "abs_tail_per_10k", "vague_per_10k",
    "epiphany_per_10k", "coincidence_per_10k",
}
HARD_ADVICE = {
    "fanan_per_10k": "「不是A而是B」「与其说A不如B」——每句都在替读者下结论。"
                     "改成让人物用动作或对白把结论演出来，别让叙述者宣布。",
    "sim_abs_per_10k": "拿抽象概念当喻体（像命运一样、像时间一样）。删掉喻体，直接写眼前那个具体的东西。",
    "de_stack_per_10k": "一句里堆三个以上的「的」（他那件洗得发白的旧棉袄的袖口）。"
                        "砍掉中间那一层，保留最具体的名词。",
    "abs_tail_per_10k": "段末收在抽象名词上（一种说不出的感觉涌上心头）。换成具体的动作或物件收尾。",
    "vague_per_10k": "「难以名状」「说不清」「莫名的」——写不清就别写，写清那一件事。",
    "epiphany_per_10k": "「终于明白」「恍然大悟」——顿悟要由事件推出来，不能让叙述者直接宣布。",
    "coincidence_per_10k": "「正好」「恰好」「不料」——巧合解围是 AI 编情节的典型手法，"
                           "改成前文埋过的因果。",
}


# --------------------------------------------------------------------------
# 读写与清洗
# --------------------------------------------------------------------------
def load_module(fname, modname):
    here = os.path.dirname(os.path.abspath(__file__))
    spec = importlib.util.spec_from_file_location(modname, os.path.join(here, fname))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


try:
    SPLIT = load_module("篇章切片.py", "wfa_splitter")
except Exception:
    SPLIT = None


def read_text(path):
    """优先复用 篇章切片.py 的稳健编码判定（章节标题 + 汉字占比双判据）。

    自带兜底：按 BOM 判定 → 逐编码全量解码（**不用按字节切片**，切片会切断
    多字节字符导致 utf-8 误判失败、进而被 gb18030/utf-16 抢走产生乱码）。
    """
    if SPLIT is not None and hasattr(SPLIT, "read_source"):
        try:
            return SPLIT.read_source(path)
        except Exception:
            pass
    with open(path, "rb") as f:
        raw = f.read()
    if raw[:3] == b"\xef\xbb\xbf":
        return raw.decode("utf-8-sig"), "utf-8-sig"
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16"), "utf-16"
    for enc in ("utf-8", "gb18030"):
        try:
            return raw.decode(enc), enc
        except (UnicodeDecodeError, UnicodeError):
            continue
    return raw.decode("utf-8", "ignore"), "utf-8(ignore)"


def normalize(text):
    return text.replace("\r\n", "\n").replace("\r", "\n")


def load_whitelist(path):
    """每行一条写法（可正则）。空行与 # 开头跳过。"""
    if not path:
        return []
    pats = []
    with io.open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            pats.append(line)
    return pats


def mask_text(text, pats):
    """把白名单写法替换为等长占位符。返回 (masked, 命中数, 命中项计数)。"""
    if not pats:
        return text, 0, {}
    detail = {}
    for p in pats:
        try:
            rx = re.compile(p)
        except re.error:
            rx = re.compile(re.escape(p))
        text, n = rx.subn(lambda m: MASK_CHAR * max(1, len(m.group(0))), text)
        if n:
            detail[p] = detail.get(p, 0) + n
    return text, sum(detail.values()), detail


# --------------------------------------------------------------------------
# 原文锚点防抄写
# --------------------------------------------------------------------------
ANCHOR_STRIP = re.compile(r"^\s*(#|>|```)")


def load_anchors(dirpath):
    """读 原文锚点/ 下所有 *.md 的正文（去掉标题行 / 引用行 / 代码围栏）。"""
    if not dirpath:
        return []
    if os.path.isfile(dirpath):
        files = [dirpath]
    elif os.path.isdir(dirpath):
        files = [os.path.join(dirpath, f) for f in sorted(os.listdir(dirpath))
                 if f.lower().endswith(".md") and f not in ("索引.md", "README.md")]
    else:
        return []
    out = []
    for p in files:
        t, _enc = read_text(p)
        t = normalize(t)
        body = "\n".join(ln for ln in t.split("\n")
                         if ln.strip() and not ANCHOR_STRIP.match(ln)).strip()
        if body:
            out.append((os.path.basename(p), body))
    return out


def ngram_set(s, n=NGRAM_N):
    """汉字 n-gram 集合（去标点，含跨句 n-gram）。"""
    t = "".join(CJK.findall(s))
    return set(t[i:i + n] for i in range(len(t) - n + 1))


def anchor_overlap(draft, anchors, limit, ngram_limit=ANCHOR_NGRAM_LIMIT):
    """逐锚点求两项重合指标。任一超限即 FAIL。

    ① 最长连续重合（按汉字计）——抓「整段搬运」。
    ② 4-gram 重合率——抓「碎片式抄袭」：每抄十来个字就改掉几个字，
       每段连续重合都压在 15 以内，但累计有大量 4 字片段与锚点相同。

    为什么必须补 ②（2026-10-21 对抗实测，锚点 03 前 12 段 380 汉字）：
        臂                  汉字  最长重合  4-gram
        原样搬运             380     74     1.000
        轻度换词 ~10%        377     74     0.848
        中度换词 ~40%        369     34     0.573
        换词 + 乱序          369     26     0.524
        碎片抄袭（每 14 字改 6）407      8     0.398   ← 仅靠 ① 会漏
        碎片抄袭（每 18 字改 8）401     10     0.457   ← 仅靠 ① 会漏
        完全重写             334      3     0.006
    正常原创 11 篇（示例 + 项目第 001 章 + 沉号 001–009）对全部 11 篇锚点取最大：
        4-gram 中位 0.0034、最大 0.0058；截到 100 汉字时最大 0.0103。
    所以 0.08 这个阈值对正常文本有 8 倍余量，对碎片抄袭隔着 5 倍距离。
    """
    res = []
    dset = ngram_set(draft)
    for name, body in anchors:
        best_n, best_seg = 0, ""
        sm = difflib.SequenceMatcher(None, draft, body, autojunk=False)
        pos, rounds = 0, 0
        while pos < len(draft) and rounds < 5:
            blk = sm.find_longest_match(pos, len(draft), 0, len(body))
            if blk.size == 0:
                break
            seg = draft[blk.a:blk.a + blk.size]
            n = len(CJK.findall(seg))
            if n > best_n:
                best_n, best_seg = n, seg
            pos = blk.a + blk.size
            rounds += 1
        aset = ngram_set(body)
        cont = (len(dset & aset) / len(dset)) if dset else 0.0
        ok = best_n <= limit and cont <= ngram_limit
        res.append({"name": name, "best": best_n, "seg": best_seg,
                    "ngram": round(cont, 4), "ngram_limit": ngram_limit,
                    "limit": limit, "status": "PASS" if ok else "FAIL"})
    res.sort(key=lambda r: (-r["ngram"], -r["best"]))
    return res


# --------------------------------------------------------------------------
# 写前锚点加载回执（强制项）
#
# 锚点是写之前的语感样本，但"读了没有"无法自证。开写准备.py 把加载这个动作
# 固化成一份带哈希与时间的回执；本段校验四件事，缺一件即 FAIL：
#   ① 回执存在；② 锚点文件哈希与加载时一致；③ 回执绑定的正是这份草稿；
#   ④ 草稿的落盘时间晚于锚点加载时间（否则说明是先写后补的回执）。
# --------------------------------------------------------------------------
RECEIPT_NAME = "开写准备回执.json"
RECEIPT_SCHEMA = "anchor-receipt/v1"
RECEIPT_MIN_CJK = 400


def find_receipt(explicit, draft_path):
    d = os.path.dirname(os.path.abspath(draft_path)) if draft_path else os.getcwd()
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def _bound(path):
        try:
            rec = json.loads(read_text(path)[0])
        except Exception:
            return None
        return rec.get("draft") or ""

    # ① 显式路径：相对路径可能相对 cwd、相对草稿目录、相对包根——三处都试。
    #    旧实现只试 cwd，检查清单里照抄 `--receipt 开写准备回执.json` 直接判「回执不存在」。
    if explicit:
        cands = [explicit] if os.path.isabs(explicit) else [
            explicit, os.path.join(d, explicit), os.path.join(root, explicit)]
        for c in cands:
            if os.path.isfile(c):
                return c
        # 显式给了但找不到，不回空：落到自动查找，别让一个过时的文件名废掉整篇稿

    def _abs_bound(bound):
        """把回执里的草稿路径补成绝对路径。

        回执存的是**相对包根**的路径。若审计是在另一个包根/沙箱里跑的（照抄了别处的命令、
        或者从别的目录调本脚本），只按本包根拼接会得到一个不存在的路径，于是「绑定草稿」
        判 FAIL，而报错里两边 basename 一模一样，看不出问题在哪。
        所以：包根拼接不存在的，再按**草稿所在目录**拼一次。
        """
        if not bound or os.path.isabs(bound):
            return bound
        cand = os.path.join(root, bound.replace("/", os.sep))
        if os.path.isfile(cand) or not draft_path:
            return cand
        alt = os.path.join(os.path.dirname(os.path.abspath(draft_path)),
                           os.path.basename(bound.replace("/", os.sep)))
        return alt if os.path.isfile(alt) else cand

    def _match(path):
        """这份回执绑定的是不是本次草稿。"""
        bound = _bound(path) or ""
        if not bound or not draft_path:
            return False
        return _norm_path(_abs_bound(bound)) == _norm_path(draft_path)

    # ② 同目录多份回执（每稿一份，名字带草稿名）时，**先按绑定草稿挑**。
    #    旧实现先认固定名 `开写准备回执.json`，多稿并存时它绑的是别的稿，
    #    于是先写的那篇永远判「绑定草稿不符」——四动作测试实测踩到。
    for cand in sorted(glob.glob(os.path.join(d, "开写准备回执*.json"))):
        if _match(cand):
            return cand
    for cand in (os.path.join(d, RECEIPT_NAME),
                 os.path.join(os.getcwd(), RECEIPT_NAME)):
        if os.path.isfile(cand) and _match(cand):
            return cand

    # ③ 都不匹配：退回任一份（让校验把「绑定不符」如实报出来，而不是说「回执不存在」）
    for cand in (os.path.join(d, RECEIPT_NAME),
                 os.path.join(os.getcwd(), RECEIPT_NAME)):
        if os.path.isfile(cand):
            return cand
    got = sorted(glob.glob(os.path.join(d, "开写准备回执*.json")))
    return got[0] if got else ""


def _norm_path(p):
    return os.path.normcase(os.path.abspath(p))


def _resolve_anchor(name, book, anchors_dir):
    if anchors_dir:
        p = os.path.join(anchors_dir, name)
        if os.path.isfile(p):
            return p
    if book:
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        p = os.path.join(root, book, "原文锚点", name)
        if os.path.isfile(p):
            return p
    return ""


def check_receipt(receipt_path, draft_path, book, anchors_dir):
    """返回 (rows, fail_notes)。rows: [{name,status,note}]；fail_notes: [str]"""
    rows = []
    fails = []

    def ok(name, note):
        rows.append({"name": name, "status": "PASS", "note": note})

    def bad(name, note):
        rows.append({"name": name, "status": "FAIL", "note": note})
        fails.append("%s —— %s" % (name, note))

    if not receipt_path:
        bad("回执存在", "未找到 `%s`。写之前必须先运行 `工具/开写准备.py`"
                        "（加 --draft 绑定本次草稿）" % RECEIPT_NAME)
        return rows, fails

    try:
        rec = json.loads(read_text(receipt_path)[0])
    except Exception as e:
        bad("回执可解析", "`%s` 解析失败：%s" % (receipt_path, e))
        return rows, fails

    if rec.get("schema") != RECEIPT_SCHEMA:
        bad("回执版本", "schema 应为 `%s`，实为 `%s`" % (RECEIPT_SCHEMA, rec.get("schema")))
        return rows, fails
    ok("回执存在", os.path.basename(receipt_path))

    # ② 绑定草稿（回执里可能是包内相对路径，先补成绝对路径再比）
    #    与 find_receipt._abs_bound 同一口径：包根拼接不存在时，改按草稿所在目录拼。
    bound = rec.get("draft") or ""
    if bound and not os.path.isabs(bound):
        _root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        _cand = os.path.join(_root, bound.replace("/", os.sep))
        if not os.path.isfile(_cand) and draft_path:
            _alt = os.path.join(os.path.dirname(os.path.abspath(draft_path)),
                                os.path.basename(bound.replace("/", os.sep)))
            bound = _alt if os.path.isfile(_alt) else _cand
        else:
            bound = _cand
    if not bound:
        bad("绑定草稿", "回执没有绑定草稿路径——请用 `--draft <草稿>` 重跑 开写准备.py")
    elif _norm_path(bound) != _norm_path(draft_path):
        if os.path.basename(bound) == os.path.basename(draft_path):
            # 同名不同地：几乎都是「在另一个包根/沙箱里跑审计」。原来的报错两边名字一样，
            # 读者只会看到「回执绑定的是 D3-新稿.md，本次审计的是 D3-新稿.md」，等于没说。
            bad("绑定草稿", "回执与草稿**同名但不是同一个文件**：回执解析到 `%s`，本次草稿是 `%s`。"
                            "多半是在别的包根/沙箱里跑本脚本——请 `cd` 到回执所在的那个包根再跑"
                            % (os.path.dirname(bound) or ".", os.path.dirname(os.path.abspath(draft_path))))
        else:
            bad("绑定草稿", "回执绑定的是 `%s`，本次审计的是 `%s`"
                            % (os.path.basename(bound), os.path.basename(draft_path)))
    else:
        ok("绑定草稿", os.path.basename(draft_path))

    # ③ 锚点哈希与字数
    rec_anchors = rec.get("anchors") or []
    if not rec_anchors:
        bad("锚点清单", "回执里没有锚点记录")
    names = []
    # 没传 --anchors 时，_resolve_anchor 必然失败，于是每篇锚点都报
    # 「在包里找不到——改过目录？」。实测三个读者都问过同一句：我根本没改目录啊。
    # 真实原因是命令行少了 --anchors，跟回执无关。这里分开报，别让人去翻目录。
    if not anchors_dir:
        bad("锚点可定位", "没传 `--anchors` —— 这次无法核验锚点有没有真的加载过（不是回执坏了）。"
                          "补上：--anchors 作品/<编号>/原文锚点/")
    for item in rec_anchors:
        name = item.get("file") or ""
        names.append(name)
        if not anchors_dir:
            continue
        p = _resolve_anchor(name, rec.get("book") or book, anchors_dir)
        if not p:
            bad("锚点可定位", "`%s` 在 --anchors 目录里找不到——改过目录？请重跑 开写准备.py" % name)
            continue
        h = hashlib.sha256(io.open(p, "rb").read()).hexdigest()
        if h != item.get("sha256"):
            bad("锚点未变更", "`%s` 的哈希与加载时不一致——锚点被改过，回执失效，请重新加载" % name)
        elif int(item.get("cjk") or 0) < RECEIPT_MIN_CJK:
            bad("锚点足量", "`%s` 只有 %s 汉字（下限 %d）" % (name, item.get("cjk"), RECEIPT_MIN_CJK))
        else:
            ok("锚点 %s" % name, "%s 汉字，哈希一致" % item.get("cjk"))

    # ④ 时间序：草稿必须晚于加载
    ts = rec.get("loaded_at_ts") or 0
    if ts:
        mtime = os.path.getmtime(draft_path)
        if mtime + 2 < ts:  # 容 2 秒文件系统抖动
            bad("草稿晚于加载",
                "草稿落盘时间早于锚点加载时间 %d 秒——说明是先写稿、后补回执。"
                "请先跑 开写准备.py 再写" % int(ts - mtime))
        else:
            ok("草稿晚于加载", "序正确")

    # 与本次 --anchors 口径一致性
    if anchors_dir and names:
        present = set(f for f in os.listdir(anchors_dir) if f.endswith(".md"))
        miss = [n for n in names if n not in present]
        if miss:
            bad("口径一致", "回执里的 %s 不在本次 --anchors 目录内" % "、".join(miss))
        else:
            ok("口径一致", "与 --anchors 同一套锚点")

    return rows, fails


# --------------------------------------------------------------------------
# 结构量
# --------------------------------------------------------------------------
def compute_metrics(text):
    paras = [p.strip() for p in PARA_SPLIT.split(text) if p.strip()]
    sents = []
    for p in paras:
        for s in SENT_SPLIT.split(p):
            s = s.strip()
            if CJK.search(s):
                sents.append(s)
    sl = [len(CJK.findall(s)) for s in sents]
    pl = [len(CJK.findall(p)) for p in paras]
    n = max(1, len(CJK.findall(text)))
    punct = sum(text.count(c) for c in PUNCT_MARKS)
    quoted = sum(len(CJK.findall(m)) for m in QUOTE_SPAN.findall(text))
    commas = text.count("，") + text.count(",")
    periods = text.count("。")
    oral = sum(text.count(w) for w in ORAL_MARKERS)
    brack = len(BRACK_SPAN.findall(text))
    sim = len(SIM_MARKS.findall(text))
    # 引号段占比：段首即引号的段落 ÷ 全部段落。
    # 这是「对白是否嵌在叙述里」的唯一结构判据：原书 22.9%，而「一句一段」的
    # 现代网文写法会到 50% 以上，直接把段长中位数与平均句长一起拖垮。
    q_paras = sum(1 for p in paras if p[:1] in "「『“\"")
    dingzhen = len(DINGZHEN.findall(text))
    sim_lit = sum(text.count(w) for w in SIM_LIT_MARKS)
    fanan = len(FANAN_RE.findall(text))
    abs_tail = len(ABS_TAIL_RE.findall(text))
    vague = len(VAGUE_RE.findall(text))
    epiphany = len(EPIPHANY_RE.findall(text))
    coincidence = len(COINCIDENCE_RE.findall(text))
    sim_abs = 0
    for _m in SIM_ABS_RE.finditer(text):
        if any(a in text[_m.end(): _m.end() + 10] for a in SIM_ABS_WORDS):
            sim_abs += 1
    de_stack = sum(1 for s in DE_SEG_SPLIT.split(text)
             if s.count("的") >= 3 and len(CJK.findall(s)) >= DE_STACK_MIN_LEN)
    return {
        "chars": n,
        "sent_n": len(sl),
        "para_n": len(pl),
        "sent_mean": statistics.mean(sl) if sl else 0.0,
        "sent_sd": statistics.pstdev(sl) if len(sl) > 1 else 0.0,
        "sent_short_ratio": (sum(1 for x in sl if x <= 8) / len(sl)) if sl else 0.0,
        "sent_long_ratio": (sum(1 for x in sl if x > 40) / len(sl)) if sl else 0.0,
        "para_mean": statistics.mean(pl) if pl else 0.0,
        "para_med": float(statistics.median(pl)) if pl else 0.0,
        "short_para_ratio": (sum(1 for x in pl if x <= 12) / len(pl)) if pl else 0.0,
        "punct_per_10k": punct * 10000.0 / n,
        "dialog_ratio": quoted / float(n),
        "comma_period": (commas / periods) if periods else 0.0,
        "oral_per_10k": oral * 10000.0 / n,
        "brack_per_10k": brack * 10000.0 / n,
        "sim_per_10k": sim * 10000.0 / n,
        "em_per_10k": (text.count("！") + text.count("!")) * 10000.0 / n,
        "qm_per_10k": (text.count("？") + text.count("?")) * 10000.0 / n,
        "quote_para_ratio": (q_paras / float(len(pl))) if pl else 0.0,
        "dingzhen_per_10k": dingzhen * 10000.0 / n,
        "sim_lit_per_10k": sim_lit * 10000.0 / n,
        "fanan_per_10k": fanan * 10000.0 / n,
        "sim_abs_per_10k": sim_abs * 10000.0 / n,
        "de_stack_per_10k": de_stack * 10000.0 / n,
        "abs_tail_per_10k": abs_tail * 10000.0 / n,
        "vague_per_10k": vague * 10000.0 / n,
        "epiphany_per_10k": epiphany * 10000.0 / n,
        "coincidence_per_10k": coincidence * 10000.0 / n,
    }


def interval(base, tol, abs_tol):
    lo = max(0.0, base * (1.0 - tol) - abs_tol)
    hi = base * (1.0 + tol) + abs_tol
    return lo, hi


def fmt_val(v, unit):
    if unit == "/万字":
        return "%.1f" % v
    if unit == "字":
        return "%.1f" % v
    return ("%.3f" % v) if abs(v) < 1 else ("%.2f" % v)


# --------------------------------------------------------------------------
# 指纹
# --------------------------------------------------------------------------
def load_fingerprint(path):
    if not path:
        return None
    with io.open(path, encoding="utf-8") as f:
        return json.load(f)


def baseline_metrics(files, max_chars):
    """把若干原文文件合并后现算区间基准。"""
    merged = []
    total = 0
    for fp in files:
        t, _enc = read_text(fp)
        t = normalize(t)
        if max_chars and total >= max_chars:
            break
        if max_chars:
            t = t[: max(0, max_chars - total)]
        merged.append(t)
        total += len(CJK.findall(t))
    return compute_metrics("\n".join(merged))


# --------------------------------------------------------------------------
# 审计
# --------------------------------------------------------------------------
def audit(draft, base_kind, base_metrics, fp, wl_pats, tol_scale,
          anchors=None, overlap_limit=ANCHOR_OVERLAP_LIMIT,
          ngram_limit=ANCHOR_NGRAM_LIMIT):
    masked, mask_hits, mask_detail = mask_text(draft, wl_pats)
    dm = compute_metrics(draft)
    ch_bands = (fp or {}).get("chapter_bands") or {}

    rows = []
    missing = []
    for key, name, tol, abs_tol, unit in STRUCT_CHECKS:
        if key not in base_metrics:
            # 2026-10-22 修：原来这里直接 continue，基准缺项就静默不跑，
            # 报告照样打印「全部 PASS」。实测被这条坑过两次（多书版指纹缺语感七项，
            # 19 项只跑 12 项仍报全 PASS）。现在缺一项就记一笔，统一报 WARN。
            missing.append(name)
            continue
        b = base_metrics[key]
        # 带子优先用「该作者章节级分布」（指纹的 chapter_bands），没有才退回全书均值 ±容差。
        # 原因：±30% 是把全书均值当中心，而战斗章/对话章/日常章天然差得远——
        # 实测《遮天》自己的 20 个完整章，旧带子判死 17 个（85%）。
        if key in ch_bands:
            lo, hi = ch_bands[key]["p05"], ch_bands[key]["p95"]
            band_src = "章节 p05–p95"
        else:
            tol = tol * tol_scale
            lo, hi = interval(b, tol, abs_tol)
            band_src = "全书均值"
        v = dm.get(key, 0.0)
        ok = (lo <= v <= hi)
        _hard = key in HARD_FAIL_KEYS
        rows.append({
            "key": key, "name": name, "unit": unit,
            "base": b, "lo": lo, "hi": hi, "value": v,
            # 节奏量不阻断（测的是「像不像这一种场景」）；去 AI 腔与故事层必须阻断。
            # 这条分界原来没有——七项都按 WARN 处理，等于 5 项主判据没接上闸门。
            "status": "PASS" if ok else ("FAIL" if _hard else "WARN"),
            "soft": not _hard,
            "advice": HARD_ADVICE.get(key, ""),
            "band_src": band_src,
        })

    # ---- 碎句化聚集（2026-10-22 第五批，判据 37 → 38）----
    # 上面每一行都可能是 PASS，但「八项长度量同时偏出」本身就是一条判据。
    # 单项判定与聚集判定必须分开写：把阈值压进单项会立刻误杀原著（30 章里
    # 有 2 章在 6 项上偏出），而聚集形状在原著里 0 章出现。
    _frag_hits = [r for r in rows if r.get("key") in FRAG_KEYS and r["status"] != "PASS"]
    _frag_n = len(_frag_hits)
    _frag_cjk = len(CJK.findall(draft))
    if _frag_cjk < FRAG_MIN_CJK:
        _frag_status = "WARN"
        _frag_note = ("本稿 %d 汉字，短于 %d —— 长度量在短稿上噪声过大，本判据不适用"
                      % (_frag_cjk, FRAG_MIN_CJK))
    elif _frag_n >= FRAG_FAIL_N:
        _frag_status = "FAIL"
        _frag_note = ("八项长度量有 **%d 项**同时偏出（原著 30 章最多 6 项、包内示例 0 项），"
                      "是「一句一段」的成组形状，不是场景差异" % _frag_n)
    elif _frag_n >= FRAG_FAIL_N - 1:
        _frag_status = "WARN"
        _frag_note = "八项长度量有 %d 项同时偏出，贴近碎句化上限（原著最多 6 项）" % _frag_n
    else:
        _frag_status = "PASS"
        _frag_note = "八项长度量同时偏出 %d 项（原著 30 章最大 6）" % _frag_n
    rows.append({
        "key": "frag_cluster", "name": "碎句化聚集（8 项长度量）", "unit": "项",
        "base": 6.0, "lo": 0.0, "hi": float(FRAG_FAIL_N), "value": float(_frag_n),
        "status": _frag_status, "note": _frag_note, "side": "frag",
        "advice": (
            "八项长度量（平均句长 / 短句占比 / 段长中位 / 短段占比 / 逗号句号比 / 长句占比 / "
            "引号段占比 / 对话占比）同时朝「越写越碎」的方向偏出 —— 这就是 AI 稿最常见的形状："
            "一句话一个自然段，段长十几字，逗号少，四十字以上的长句几乎绝迹。"
            "改法不是逐句拉长，是**把短段并回叙述段**：对白挂进动作里"
            "（`他抬手一指，指头在空气里点了一下又收回：「就这条。」`），"
            "**并段必补段** —— 并掉几个短段的同时补回同等数量的长段，"
            "否则段数掉了、字数控不住。"
        ) if _frag_status == "FAIL" else "",
    })

    # ---- 签名保护带 + 半角标点（2026-10-22 第四批，判据 29 → 37）----
    # 上限 FAIL：超过作者自己单章最大值 1.15 倍 = 堆砌，属 AI 味，阻断。
    # 下限 WARN：低于作者章节分布 p05 = 被通用清单削平，属「不像」，提示不阻断。
    # 这条分工是折中档的全部立场：**去 AI 腔的事 FAIL，像不像的事 WARN。**
    sig_m = sig_metrics(draft)
    sig_bands = (fp or {}).get("sig_bands") or {}
    sig_missing = []
    for key, name, unit, side, advice in SIG_CHECKS:
        band = sig_bands.get(key)
        if not band:
            sig_missing.append(name)
            continue
        v = sig_m.get(key, 0.0)
        # FAIL 线用 p99，不用 max（2026-10-23 修）。
        # 实测：同一本书从 276 章扩到 1375 章，dash 的 max 从 16.75 涨到 26.77，
        # 上限跟着从 19.26 松到 30.8——「犯 6 次判 FAIL」变成「犯 9 次判 FAIL」。
        # 样本越多，max 越大，判据越废。p99 与样本量基本脱钩，且仍留 1% 的原著余量。
        up = band.get("p99", band["max"]) * SIG_UPPER_FACTOR
        if unit == "/万字":
            up = max(up, SIG_UPPER_FLOOR_PER_10K)
        low = band["p05"] if side == "lower" else 0.0
        p95 = band.get("p95")
        soft_sig = False
        if side == "lower":
            status = "PASS" if v >= low else "WARN"
            # 百分比项的上限就是 100% —— 显示 110.6% 是算出来的噪声，不是判据。
            lo, hi = low, (100.0 if unit == "%" else up)
        else:
            # 三档，不是两档（2026-10-23 修）：
            #   超过 max×1.15        → FAIL（堆砌，属 AI 味）
            #   超过 p95 但未到堆砌  → WARN（比作者自己 95% 的章都多，值得看一眼）
            #   否则                 → PASS
            # 只有 FAIL 一条线时的实测后果：3000 字的一章要犯破折号 6 次、三连顿号 12 次、
            # 省略号 36 次才吱声——一章犯 2–3 次完全静默，等于这七项里有一半是摆设。
            # 加 p95 软线后破折号 2 次、三连顿号 6 次即 WARN，而 FAIL 线一丝不动（不新增误杀）。
            if v > up:
                status = "FAIL"
            elif p95 is not None and v > p95:
                status = "WARN"
                soft_sig = True
            else:
                status = "PASS"
            lo, hi = 0.0, up
        rows.append({
            "key": key, "name": name, "unit": unit,
            "base": band.get("p50", band["max"]), "lo": lo, "hi": hi, "value": v,
            "status": status, "advice": advice, "side": side, "p95": p95,
            "soft_sig": soft_sig,
            "loc": sig_locate(draft, key) if status != "PASS" else "",
        })

    hp = sig_m["half_punct"]
    rows.append({
        "key": "half_punct", "name": "半角标点混入", "unit": "处",
        "base": 0.0, "lo": 0.0, "hi": 0.0, "value": hp,
        "status": "PASS" if hp == 0 else "FAIL",
        "advice": "中文行文里混入 ASCII 逗号/句号/问号/分号/冒号/引号——排版级破绽，读者一眼看出是机器拼的",
    })
    if sig_missing:
        word_rows_missing_sig = sig_missing
    else:
        word_rows_missing_sig = []

    word_rows = []
    if word_rows_missing_sig:
        word_rows.append({
            "name": "签名保护带缺基准", "value": len(word_rows_missing_sig), "unit": "项",
            "status": "WARN", "detail": word_rows_missing_sig,
            "note": ("以下 %d 项无逐章分布（指纹缺 `sig_bands`）而**未运行**：%s。补算："
                     "`python 工具/补算语感指标.py --source <原文> --json <文风指纹.json>`"
                     % (len(word_rows_missing_sig), "、".join(word_rows_missing_sig))),
        })

    # 基准缺项：必须显式报出来。缺项 = 该项没跑，而「没跑」不等于「合格」。
    if missing:
        word_rows.append({
            "name": "结构量基准缺项", "value": len(missing), "unit": "项",
            "status": "WARN",
            "detail": missing,
            "note": ("以下 %d 项因指纹缺基准而**未运行**：%s。补算："
                     "`python 工具/补算语感指标.py --source <原文> --json <文风指纹.json>`"
                     % (len(missing), "、".join(missing))),
        })

    # 禁用词：必须为 0（长稿按字数给统计噪声容限）
    banned_list = []
    if fp:
        banned_list = fp.get("banned_list") or []
    if banned_list:
        n_cjk = max(1, len(CJK.findall(draft)))
        allowed = int(n_cjk // BANNED_ALLOW_PER_CHARS)
        hit_items = []
        for item in banned_list:
            w = item.get("w") if isinstance(item, dict) else str(item)
            if not w:
                continue
            c = masked.count(w)
            if c:
                hit_items.append({"w": w, "n": c,
                                  "replace": (item.get("replace") if isinstance(item, dict) else "") or ""})
        total_hits = sum(h["n"] for h in hit_items)
        word_rows.append({
            "name": "禁用词命中", "value": total_hits, "allowed": allowed,
            "detail": hit_items,
            "status": "PASS" if total_hits <= allowed else "FAIL",
            "note": "必须为 0；长稿按每 %d 汉字容 1 处统计噪声（本稿允许 ≤ %d 处）"
                    % (BANNED_ALLOW_PER_CHARS, allowed),
        })

    # 章末 AI 腔（位置判据，2026-10-22）。
    # 密度判据的盲点：3500 字里 1 处 = 2.9/万字，会被全章平均掉；但落在最后三句就是
    # 「一处毁全章」——AI 腔最集中、读者最记得的就是章末。所以这里不做密度，做**绝对计数**。
    # 原著 24 篇锚点章末实测**全为 0**；给 1 处容差防误杀，2 处即 FAIL。
    # **翻案腔不算在内**：原著章末出现过 1 次「并非…而是」，是作者句式，交给密度判据管。
    _paras = [p for p in masked.split("\n") if p.strip()]
    if _paras:
        _tail = "\n".join(_paras[-3:])
        _tail_detail = []
        for _name, _n in (
                ("抽象收尾", len(ABS_TAIL_RE.findall(_tail))),
                ("说不清式", len(VAGUE_RE.findall(_tail))),
                ("拟人化喻体", sum(1 for _m in SIM_ABS_RE.finditer(_tail)
                                   if any(a in _tail[_m.end(): _m.end() + 10] for a in SIM_ABS_WORDS))),
                ("层叠的「的」", sum(1 for _s in DE_SEG_SPLIT.split(_tail)
                                  if _s.count("的") >= 3 and len(CJK.findall(_s)) >= DE_STACK_MIN_LEN))):
            if _n:
                _tail_detail.append({"w": _name, "n": _n})
        _tail_total = sum(x["n"] for x in _tail_detail)
        word_rows.append({
            "name": "章末 AI 腔（最后 3 段）", "value": _tail_total, "unit": "处",
            "detail": _tail_detail,
            "status": "PASS" if _tail_total <= 1 else "FAIL",
            "note": ("最后 3 段（%d 汉字）命中 %d 处；原著 24 篇锚点章末全为 0，"
                     "上限 1 处防误杀，2 处即 FAIL" % (len(CJK.findall(_tail)), _tail_total)),
        })

    # 篇内聚集（2026-10-22 第三批）。
    # 起因：密度判据在 3000 字一章上不成立——容差 2.0 时 42% 假警报，放到 8.0 又全放过。
    # 特征在篇内是**聚集分布**，所以换形态：不看全章平均，看「有没有扎堆」。
    # 实测原著 24 篇锚点：段内 ≥2 种标记 **全部为 0**、最长连续有标段 **≤1**；
    # AI 腔对照组 40/百段、最长连 4。零误杀，区分 40 倍。
    _pl = [p for p in masked.split("\n") if p.strip()]
    if _pl:
        _types = []
        for _p in _pl:
            _s = set()
            if FANAN_RE.search(_p):
                _s.add("翻案腔")
            if ABS_TAIL_RE.search(_p):
                _s.add("抽象收尾")
            if VAGUE_RE.search(_p):
                _s.add("说不清式")
            if any(a in _p[_m.end(): _m.end() + 10]
                   for _m in SIM_ABS_RE.finditer(_p) for a in SIM_ABS_WORDS):
                _s.add("抽象喻体")
            if any(len(CJK.findall(x)) >= DE_STACK_MIN_LEN and x.count("的") >= 3
                   for x in DE_SEG_SPLIT.split(_p)):
                _s.add("层叠的「的」")
            # 故事层两项也算「标记」：一段里「忽然明白」+「一种…的情绪」是双重 AI 味，
            # 只统计文本层会低估聚集。实测加进来后，连续 4 段 AI 味的稿子才判得出来。
            if EPIPHANY_RE.search(_p):
                _s.add("顿悟式转折")
            if COINCIDENCE_RE.search(_p):
                _s.add("巧合标记")
            _types.append(_s)
        _multi = [i + 1 for i, s in enumerate(_types) if len(s) >= 2]
        _best = _cur = 0
        for _s in _types:
            _cur = _cur + 1 if _s else 0
            _best = max(_best, _cur)
        word_rows.append({
            "name": "段内多标记（≥2 种同段）", "value": len(_multi), "unit": "处",
            "detail": [{"w": "第 %d 段" % i, "n": 1} for i in _multi[:10]],
            "status": "PASS" if not _multi else "FAIL",
            "note": ("同一段里出现 ≥2 种 AI 标记的段数；原著 24 篇锚点**全部为 0**。"
                     "这是「密度看不出来、人一眼看出」的那种稿子的唯一机检形状"),
        })
        word_rows.append({
            "name": "连续聚集（最长连续有标段）", "value": _best, "unit": "段",
            "status": "PASS" if _best <= 2 else "FAIL",
            "note": "连续多段都带 AI 标记；原著最长 1 段，上限放到 2 段，≥3 段即 FAIL",
        })

    # 必现词命中密度
    must_list = []
    if fp:
        must_list = fp.get("must_list") or []
    if must_list:
        n_cjk = max(1, len(CJK.findall(draft)))
        hits = sum(masked.count(w) for w in must_list if w)
        per_k = hits * 1000.0 / n_cjk
        base_per_k = None
        if fp.get("metrics", {}).get("must_hit_per_k") is not None:
            base_per_k = fp["metrics"]["must_hit_per_k"]
        if n_cjk <= 1000:
            # Continuous-check §三: density metrics on <=1000 CJK must be
            # downgraded to absolute counts; a per-k lower bound is noise here.
            word_rows.append({
                "name": "必现词命中次数（短稿）", "value": hits, "unit": "处",
                "status": "WARN", "base": None,
                "note": "本稿 %d 汉字，短稿，密度不可判；仅报告命中绝对次数，不作 PASS/FAIL 密度结论" % n_cjk,
            })
        elif base_per_k and base_per_k > 0:
            need = base_per_k * MUST_KEEP
            ok = per_k >= need
            word_rows.append({
                "name": "必现词命中密度", "value": per_k, "unit": "/千字",
                "base": base_per_k, "need": need,
                "status": "PASS" if ok else "FAIL",
                "note": ("基准 %.2f/千字，最低须 %.2f/千字；必现词表 %s 条"
                         % (base_per_k, need,
                            (fp.get("metrics") or {}).get("must_size") or len(must_list))),
            })
        else:
            word_rows.append({
                "name": "必现词命中密度", "value": per_k, "unit": "/千字",
                "status": "WARN", "note": "指纹未提供基准密度，仅报实测值",
                "base": None,
            })
    else:
        # 2026-10-23：必现词表为空时整行消失，报告看起来「词表全 PASS」。
        # 实测来源：3205 汉字单篇，专名剔除后 must_list=0，这行就没了。
        # 空表等于没有辨识度判据，必须显式说，不能当作通过。
        word_rows.append({
            "name": "必现词命中密度", "value": 0.0, "unit": "/千字",
            "status": "WARN", "base": None,
            "note": "**必现词表为空（0 条）：本判据未判定** —— 指纹里 must_list 为空，"
                    "通常是源文本太短、候选短语全被判成专名/碎片；此稿的辨识度没有任何词层证据",
        })

    # 对话动词：表内命中
    dverbs = []
    if fp:
        dverbs = fp.get("dialog_verbs") or []
    if dverbs:
        n_cjk = max(1, len(CJK.findall(draft)))
        hit = []
        for item in dverbs:
            v = item.get("v") if isinstance(item, dict) else str(item)
            if not v:
                continue
            c = masked.count(v)
            if c:
                hit.append({"v": v, "n": c})
        total = sum(h["n"] for h in hit)
        per_k = total * 1000.0 / n_cjk
        word_rows.append({
            "name": "对话动词命中", "value": per_k, "unit": "/千字",
            "status": "PASS" if total > 0 else "WARN",
            "note": ("命中 %d 种：%s" % (len(hit), "、".join(h["v"] for h in hit[:8]))
                     if hit else "草稿未命中作者对话动词表——对白可能写成了通用腔"),
            "detail": hit,
        })

    # 原文锚点防抄写：在**遮蔽后**的草稿上比，避免作者保留写法被算成抄袭
    anchor_rows = anchor_overlap(masked, anchors or [], overlap_limit, ngram_limit)

    fails = [r for r in rows if r["status"] == "FAIL"] + \
            [r for r in word_rows if r["status"] == "FAIL"] + \
            [r for r in anchor_rows if r["status"] == "FAIL"]
    return dm, rows, word_rows, anchor_rows, fails, mask_hits, mask_detail


# --------------------------------------------------------------------------
# 报告
# --------------------------------------------------------------------------
def render(title, draft_path, draft_m, base_desc, rows, word_rows, anchor_rows,
           fails, mask_hits, mask_detail, round_no, base_kind, receipt_rows=None):
    L = []
    w = L.append
    w("# 文风审计报告%s" % ("（第 %d 轮）" % round_no if round_no else ""))
    w("")
    w("- 草稿：`%s`（%d 汉字 / %d 句 / %d 段）"
      % (os.path.basename(draft_path), draft_m["chars"], draft_m["sent_n"], draft_m["para_n"]))
    w("- 基准：%s" % base_desc)
    w("- 判据：核心节奏量相对容差 ±30%（句长标准差/短段占比/对话占比/逗号句号比放宽至 ±40%，标点密度 ±50%）；禁用词必须为 0")
    w("")
    if receipt_rows is not None:
        w("## 零、写前锚点加载回执")
        w("")
        w("| 项 | 判定 | 说明 |")
        w("|---|---|---|")
        for r in receipt_rows:
            w("| %s | %s | %s |" % (
                r["name"],
                "PASS" if r["status"] == "PASS" else "**FAIL**",
                r["note"]))
        if any(r["status"] != "PASS" for r in receipt_rows):
            w("")
            w("> 回执不合格 = 这一稿没有证据表明写之前加载过原文锚点。"
              "先跑 `python 工具/开写准备.py --book <书> --scene <场景> --draft <本稿>`，再写。")
        w("")
    w("## 一、结构量对照（含签名保护带）")
    w("")
    w("| 项 | 基准 | 允许区间 | 草稿实测 | 带子来源 | 判定 |")
    w("|---|---|---|---|---|---|")
    for r in rows:
        u = (" " + r["unit"]) if r["unit"] else ""
        st = "PASS" if r["status"] == "PASS" else ("WARN" if r["status"] == "WARN" else "**FAIL**")
        def _f(x):
            return ("%d" % x) if r["unit"] in ("处", "项", "段") else fmt_val(x, r["unit"])
        w("| %s | %s%s | %s – %s%s | **%s%s** | %s | %s |" % (
            r["name"], _f(r["base"]), u, _f(r["lo"]), _f(r["hi"]), u, _f(r["value"]), u,
            r.get("band_src", ""), st))

    # 2026-10-23：`band_src` 一直只算不打印，用户看不出这 16 项是「章节间 p05–p95」
    # 还是「全书均值 ±30%」——后者在长篇上实测误杀 85% 的章。单章源（p05=p95）时
    # chapter_bands 为空，会静默退回旧带子，必须明说。
    if not any(r.get("band_src") == "章节 p05–p95" for r in rows):
        w("")
        w("> ⚠️ **本节没有任何一项用到章节级区间带**：指纹 `chapter_bands` 为空"
          "（源文本只有一章，p05=p95，章节间分布不存在）。全部行退回「全书均值 ±容差」，"
          "**这是长篇上误杀率 85% 的旧口径**；单章源只能这样，但结论强度要按此打折。")

    w("")
    w("> **签名保护带**（破折号 / 省略号 / 问号 / 三连顿号 / 「不是X是Y」 / 相邻句同构 / 段首零主语）："
      "上限 = 该作者单章实测最大值 ×1.15，**超了判 FAIL**（堆砌感）；"
      "**超过作者章节 p95 判 WARN**（比他自己 95% 的章都多，但还没到堆砌——"
      "只有 FAIL 一条线时，3000 字的章要犯三连顿号 12 次、省略号 36 次才吱声，一半的项等于摆设）；"
      "下限 = 该作者章节分布 p05，**低了只判 WARN**（被通用去 AI 清单削平了，属「不像」不属「是 AI」）。"
      "带子由 `作品/<编号>/文风指纹.json` 的 `sig_bands` 给出，逐书不同，不是通用阈值。")
    w("")
    w("## 二、词表对照")
    w("")
    w("| 项 | 实测 | 判定 | 说明 |")
    w("|---|---|---|---|")
    for r in word_rows:
        vb = fmt_val(r["value"], r.get("unit", ""))
        if r.get("unit"):
            vb += " " + r["unit"]
        if r["name"] == "禁用词命中":
            vb = "%d 处（允许 ≤ %d）" % (r["value"], r.get("allowed", 0))
        if r["name"] == "结构量基准缺项":
            vb = "%d 项" % r["value"]
        if r.get("unit") in ("处", "段"):
            vb = "%d %s" % (r["value"], r["unit"])
        w("| %s | %s | %s | %s |" % (
            r["name"], vb,
            "PASS" if r["status"] == "PASS" else ("**FAIL**" if r["status"] == "FAIL" else "WARN"),
            r.get("note", "")))
    if not word_rows:
        w("| （未提供指纹 JSON，跳过词表检查） | — | WARN | 加 `--fingerprint 文风指纹.json` 启用 |")
    w("")
    if anchor_rows:
        w("## 三、原文锚点重合检查（防抄写）")
        w("")
        w("两道判据，任一超限即 FAIL：**最长连续重合**抓整段搬运（上限 %d 汉字）；"
          "**4-gram 重合率**抓碎片式抄袭（每抄十几个字改几个字，连续重合永远压在限内，"
          "只有 4 字片段重合率会露出来，上限 %.2f）。"
          % (anchor_rows[0]["limit"], anchor_rows[0]["ngram_limit"]))
        w("")
        w("| 锚点 | 最长连续重合 | 上限 | 4-gram 重合率 | 上限 | 判定 |")
        w("|---|---|---|---|---|---|")
        for r in anchor_rows:
            w("| %s | %d 汉字 | %d 汉字 | %.4f | %.2f | %s |"
              % (r["name"], r["best"], r["limit"], r["ngram"], r["ngram_limit"],
                 "PASS" if r["status"] == "PASS" else "**FAIL**"))
        over = [r for r in anchor_rows if r["status"] == "FAIL"]
        if over:
            w("")
            w("超限项（**必须改写**，锚点只用于对齐语感，不得搬运文本）：")
            for r in over:
                why = []
                if r["best"] > r["limit"]:
                    why.append("连续重合 %d 汉字" % r["best"])
                if r["ngram"] > r["ngram_limit"]:
                    why.append("4-gram 重合率 %.2f（碎片式抄袭的特征）" % r["ngram"])
                w("- `%s`：%s" % (r["name"], "；".join(why)))
                if r["best"] > r["limit"]:
                    w("  - 重合片段：%s" % r["seg"][:80])
        w("")
    if mask_hits:
        w("## 四、白名单遮蔽")
        w("")
        w("已遮蔽 %d 处作者保留写法（不计入检测）：%s"
          % (mask_hits, "、".join("`%s`×%d" % (k, v) for k, v in list(mask_detail.items())[:10])))
        w("")
    w("## 结论")
    w("")
    if not fails:
        # WARN 不阻断，但结论里必须报出来：只写「全部 PASS」会让使用者漏看「对话动词 0 命中」这类
        # 单项掉队的信号（实测发生过：示例的对白不挂动词，报告结论仍写「全部 PASS」）。
        _warns = [r for r in (rows + word_rows + anchor_rows) if r.get("status") == "WARN"]
        if _warns:
            w("**全部 PASS，另有 %d 项 WARN** —— 本稿通过写后回测，但下面几项值得看一眼（不阻断）："
              % len(_warns))
            w("")
            for r in _warns:
                w("- **%s**：%s" % (r["name"], r.get("note") or "见上表"))
        else:
            w("**全部 PASS** —— 本稿通过写后回测。")
    else:
        w("**%d 项 FAIL → 须重写。**" % len(fails))
        w("")
        w("### 重写提示")
        w("")
        for r in fails:
            if r["name"] == "锚点加载回执":
                w("- **锚点未加载 / 回执不合格**：%s" % r.get("why", ""))
            elif r["name"] == "禁用词命中":
                items = "、".join(
                    "%s（%d 处%s）" % (h["w"], h["n"], "，改：" + h["replace"] if h.get("replace") else "")
                    for h in r["detail"][:15])
                w("- **禁用词**：%s —— 逐一替换或删除" % items)
            elif r["name"] == "必现词命中密度":
                w("- **必现词命中 %.2f/千字，低于最低 %.2f/千字** —— 直接多用必现词表头部条目，不要用同义词替换"
                  % (r["value"], r["need"]))
            elif r["name"] == "章末 AI 腔（最后 3 段）":
                _it = "、".join("%s %d 处" % (h["w"], h["n"]) for h in (r.get("detail") or []))
                w("- **章末 3 段命中 %d 处**（%s）—— 最后三句是读者记得最牢的地方，"
                  "把这几种句子换成具体动作或对白，不要用情绪名词收尾" % (r["value"], _it))
            elif "best" in r:
                w("- **与原文锚点重合 %d 汉字（上限 %d）**：`%s` —— 改写该片段；锚点只用于对齐语感，不得搬运文本"
                  % (r["best"], r["limit"], r["seg"][:40]))
            elif r.get("advice"):
                # 签名保护带：给「位置 + 阅读后果」，不给类别名。
                # 位置来自 sig_locate()——只说「密度超标」人是改不动的。
                _loc = ("，%s" % r["loc"]) if r.get("loc") else ""
                if r.get("side") == "lower":
                    w("- **%s 偏低**（实测 %s，本作者章节 p05 是 %s）%s —— %s"
                      % (r["name"], fmt_val(r["value"], r["unit"]),
                         fmt_val(r["lo"], r["unit"]), _loc, r["advice"]))
                else:
                    w("- **%s 超标**（实测 %s，上限 %s%s）%s —— %s"
                      % (r["name"], fmt_val(r["value"], r["unit"]),
                         fmt_val(r["hi"], r["unit"]),
                         (" " + r["unit"]) if r["unit"] else "", _loc, r["advice"]))
            elif "hi" not in r:
                # 兜底：新增判据若忘了给 lo/hi，不能让报告直接崩。
                # 注意顺序——这一支必须放在 "best" 之后，否则防抄写行（有 best、无 hi）
                # 会被吞进来并撞 KeyError: 'value'（2026-10-22 实际踩过）。
                _v = r.get("value", 0)
                _u = r.get("unit", "")
                _vs = ("%d %s" % (_v, _u)) if _u in ("处", "段") else fmt_val(_v, _u)
                w("- **%s 未通过**（实测 %s）：见上表" % (r["name"], _vs))
            else:
                direction = "偏" + ("长" if r["value"] > r["hi"] else "短") if r["unit"] == "字" else (
                    "偏高" if r["value"] > r["hi"] else "偏低")
                w("- **%s %s**（实测 %s，应落在 %s – %s）"
                  % (r["name"], direction, fmt_val(r["value"], r["unit"]),
                     fmt_val(r["lo"], r["unit"]), fmt_val(r["hi"], r["unit"])))
    _warn = [r for r in rows if r["status"] == "WARN"]
    # 碎句化聚集判 FAIL 时，上面那批「多为场景类型差异，不是缺陷」的措辞会反过来误导使用者：
    # 同一份数据被两处用相反的话解释（一处说「成组偏移，须重写」，一处说「不是缺陷」）。
    # 有这一条 FAIL 就统一改口，让 8 条 WARN 读起来是「证据」而不是「噪声」。
    _frag_failed = any(r.get("key") == "frag_cluster" and r["status"] == "FAIL" for r in rows)
    if _warn:
        w("")
        w("### 走样提示（WARN，不阻断）")
        w("")
        for _wi, r in enumerate(_warn):
            if r.get("soft"):
                _tail = ""
                if _frag_failed:
                    # 只在第一条上说一次。九条 WARN 各挂一句同样的话，报告会被自己的注解淹掉。
                    _tail = ("—— **本稿这几项是成组偏移，已被「碎句化聚集」判 FAIL**，"
                             "不要再按「场景差异」单条消化；按上面那条重写提示改。" if _wi == 0
                             else "—— 同上，属成组偏移")
                else:
                    _tail = "—— 多为**场景类型差异**（战斗章/对话章/日常章的节奏本来就不同），不是缺陷。"
                w("- **%s 偏出作者章节区间**（实测 %s，作者章间 p05–p95 = %s – %s）%s"
                  % (r["name"], fmt_val(r["value"], r["unit"]),
                     fmt_val(r["lo"], r["unit"]), fmt_val(r["hi"], r["unit"]), _tail))
            else:
                if r.get("side") == "frag":
                    # 碎句化的 WARN 有两种含义（=6 项贴近上限 / 短稿不判），
                    # 两者都只能用 note 说清；不能套「偏多（作者 p95 …）」，那里没有 p95。
                    w("- **%s**：%s" % (r["name"], r.get("note") or "见上表"))
                elif r.get("side") == "lower":
                    w("- **%s 偏低**（实测 %s，本作者章节 p05 = %s）—— %s"
                      % (r["name"], fmt_val(r["value"], r["unit"]),
                         fmt_val(r["lo"], r["unit"]), r.get("advice", "")))
                else:
                    w("- **%s 偏多**（实测 %s；作者 95%% 的章不超过 %s，堆砌线 %s）—— %s"
                      % (r["name"], fmt_val(r["value"], r["unit"]),
                         fmt_val(r.get("p95") or 0.0, r["unit"]),
                         fmt_val(r["hi"], r["unit"]), r.get("advice", "")))
        w("")
        w("> WARN 不阻断交稿：它说的是「这一项被通用去 AI 清单削平了」，"
          "也就是「不像他」，不是「像 AI」。要不要补，你定。")
        w(">")
        w("> **校准参考**：拿**原著自己**的 30 个完整章跑同一套闸门，**0 章 FAIL**、多数章有 1–5 项 WARN。"
          "所以节奏量的 WARN 在**没有 FAIL** 时是常态；一旦「碎句化聚集」判 FAIL，"
          "上面这批 WARN 就不再是场景差异，而是同一条证据的八个侧面。")
    w("")
    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser(description="写后文风回测：草稿 vs 语料实测区间")
    ap.add_argument("--draft", required=True, help="待检草稿（.md / .txt）")
    ap.add_argument("--baseline", default="", help="原文文件，多书逗号分隔")
    ap.add_argument("--fingerprint", default="", help="文风指纹.py --json-out 产出的机读指纹")
    ap.add_argument("--whitelist", default="", help="白名单文件，每行一条作者保留写法（可正则）")
    ap.add_argument("--anchors", default="", help="原文锚点/ 目录（或单个 .md），启用防抄写检查")
    ap.add_argument("--receipt", default="",
                    help="锚点加载回执（默认自动找草稿同目录的 %s）；"
                         "缺回执即判 FAIL，用以强制写前加载锚点" % RECEIPT_NAME)
    ap.add_argument("--anchor-overlap-limit", type=int, default=ANCHOR_OVERLAP_LIMIT,
                    help="与锚点的最长连续重合上限（汉字），默认 %d" % ANCHOR_OVERLAP_LIMIT)
    ap.add_argument("--anchor-ngram-limit", type=float, default=ANCHOR_NGRAM_LIMIT,
                    help="与单篇锚点的 %d-gram 重合率上限，默认 %.2f（抓碎片式抄袭）"
                         % (NGRAM_N, ANCHOR_NGRAM_LIMIT))
    ap.add_argument("--out", default="", help="报告输出路径（默认打印到 stdout）")
    ap.add_argument("--json", dest="json_out", default="", help="机读结果输出路径")
    ap.add_argument("--book", default="")
    ap.add_argument("--round", type=int, default=0, help="迭代轮次，仅用于报告标题")
    ap.add_argument("--tol-scale", type=float, default=1.0,
                    help="整体容差缩放；<1 更严，>1 更松。默认 1.0")
    ap.add_argument("--baseline-max-chars", type=int, default=1500000,
                    help="现算基准时的原文统计上限汉字数，0=全书")
    args = ap.parse_args()

    if not os.path.exists(args.draft):
        sys.exit("错误：草稿不存在 %s" % args.draft)

    fp = load_fingerprint(args.fingerprint) if args.fingerprint else None

    base_kind = None
    base_metrics = None
    base_desc = "（未提供）"
    if args.baseline:
        files = [p for p in args.baseline.split(",") if p.strip()]
        missing = [p for p in files if not os.path.exists(p)]
        if missing:
            sys.exit("错误：基准原文不存在 %s" % "、".join(missing))
        base_metrics = baseline_metrics(files, args.baseline_max_chars)
        base_kind = "baseline"
        base_desc = "%s（%d 汉字现算）" % (
            "、".join(os.path.basename(p) for p in files), base_metrics["chars"])
    elif fp and fp.get("metrics"):
        base_metrics = fp["metrics"]
        base_kind = "fingerprint"
        base_desc = "指纹 `%s`（%s）" % (
            os.path.basename(args.fingerprint),
            fp.get("book") or args.book or "未署名")
    else:
        sys.exit("错误：至少提供 --baseline 或 --fingerprint（含 metrics）之一")

    draft, _enc = read_text(args.draft)
    draft = normalize(draft)
    wl_pats = load_whitelist(args.whitelist)

    anchors = load_anchors(args.anchors) if args.anchors else []
    if args.anchors and not anchors:
        sys.stderr.write("警告：--anchors %s 未读到任何锚点正文，防抄写检查已跳过\n" % args.anchors)

    dm, rows, word_rows, anchor_rows, fails, mask_hits, mask_detail = audit(
        draft, base_kind, base_metrics, fp, wl_pats, args.tol_scale,
        anchors, args.anchor_overlap_limit, args.anchor_ngram_limit)

    # 写前锚点加载回执：强制项，缺了直接进 fails
    books = fp.get("book") if fp else ""
    receipt_path = find_receipt(args.receipt, args.draft)
    receipt_rows, receipt_fails = check_receipt(
        receipt_path, args.draft, books, args.anchors)
    if receipt_fails:
        fails = fails + [{"name": "锚点加载回执", "why": n} for n in receipt_fails]

    title = ("《%s》" % (fp.get("book") if fp and fp.get("book") else args.book)) if (fp or args.book) else ""
    report = render(title, args.draft, dm, base_desc, rows, word_rows, anchor_rows,
                    fails, mask_hits, mask_detail, args.round, base_kind,
                    receipt_rows)

    if args.out:
        with io.open(args.out, "w", encoding="utf-8", newline="\n") as f:
            f.write(report + "\n")
        print("已写出报告 %s" % args.out)
    else:
        sys.stdout.write(report + "\n")

    if args.json_out:
        payload = {
            "schema": "style-audit/v1",
            "book": fp.get("book") if fp else args.book,
            "round": args.round,
            "draft": os.path.abspath(args.draft),
            "draft_metrics": dm,
            "structural": rows,
            "word_lists": word_rows,
            "anchor_overlap": [{"name": r["name"], "best": r["best"],
                                "limit": r["limit"], "status": r["status"]}
                               for r in anchor_rows],
            "anchor_receipt": {
                "path": receipt_path or "",
                "checks": receipt_rows,
                "pass": not receipt_fails,
            },
            "whitelist_masked": mask_hits,
            "fail_count": len(fails),
            "pass": not fails,
        }
        with io.open(args.json_out, "w", encoding="utf-8", newline="\n") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        print("已写出机读结果 %s" % args.json_out)

    if fails:
        sys.stderr.write("\n审计未通过：%d 项 FAIL（%s）\n"
                         % (len(fails), "、".join(r["name"] for r in fails)))
        sys.exit(1)
    _wn = [r for r in (rows + word_rows + anchor_rows) if r.get("status") == "WARN"]
    if _wn:
        sys.stderr.write("\n审计通过（另有 %d 项 WARN：%s）。\n"
                         % (len(_wn), "、".join(r["name"] for r in _wn)))
    else:
        sys.stderr.write("\n审计通过。\n")


if __name__ == "__main__":
    main()
