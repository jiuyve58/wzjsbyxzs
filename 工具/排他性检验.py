# -*- coding: utf-8 -*-
"""排他性检验：回答「蒸馏出来的手法，是这位作者的签名，还是网文类型里的通行做法？」

为什么需要这个工具
------------------
逐章证据账本能证明条目**有据**（引证逐字可核），但证明不了**独特**。
一条「游戏化叙述」在本书出现 160 次、覆盖 89 批，仍然可能是整个类型（无限流、
系统文、克苏鲁序列文）的通货——那样它就不该被写成「这位作者的文风」。

判据必须是可机算的，不能是评审的印象。本工具提供两级判据：

1. **率比 R**（每万字归一化后的频次比）：目标书 / 对照书。
   只说明「多还是少」，是必要条件，不是充分条件。
2. **判别力**（本工具的主判据）：以逐章特征向量做留出法分类。
   若仅凭文体特征就能把一章判回正确作者，说明存在可机检的作者指纹。
   关键对照组是**同一作者的另外几本书**——它能拆开「作者」与「题材」两个变量：

   | 现象 | 结论 |
   |---|---|
   | 目标 vs 同作者他书 分不开，目标 vs 类型同行 分得开 | **作者签名**（手法跨书稳定、同行没有） |
   | 目标 vs 同作者他书 也分得开 | **本书/题材特有**，不能称作作者签名 |
   | 目标 vs 类型同行 分不开 | **类型通用**，是网文通行做法，非个人签名 |

三级语料
--------
    --target        目标书
    --same-author   同一作者的其它作品（分离「题材」变量所必需）
    --peer          同类型、不同作者（分离「作者」变量所必需）
    --distant       跨类型、不同作者（提供距离基准）

只给 --peer 不给 --same-author 时，第五节会显式声明**作者签名结论不成立**
（无法排除题材解释）。

局限（必须在报告里如实声明）
----------------------------
- **标点必须先规范化。** 同一部网文在不同来源的 txt 里会用不同码位表示同一标点。
  实测《大奉打更人》把一个省略号写成 8 个 ASCII 点（`........`，全书 35,230 个点），
  而对照书都用标准 `……`。不规范化就会把「文本格式差异」算成「文风差异」，
  得到「省略号密度差 130 倍 ＝ 作者签名」这种数量级虚高的假结论。
  本工具在任何特征提取之前统一收敛为 `……`，并在报告第一节留痕。
- 词组特征测的是**表层词汇**。内容词（人物名、专有设定名）不计入，但题材词汇
  （如「副本」「序列」）会随题材漂移，所以单看率比会把题材差误读成作者差。
  判别力测试为此把语料按作者分层，同作者他书即是题材对照。
- 11 个受控组（道具第二声音、视角切换、复现与回声、人设装置、社会讽喻、
  结构与框架、节奏与剪辑、多方博弈、话术交锋、断章与预叙、作者创作自述）
  **无法用词表测**，本工具不给出这几组的结论，报告中列为「本方法不可测」。
- 判别力高只证明「可区分」，不证明「好」。取舍标准仍属人工判断。

用法
----
    python 排他性检验.py --target 灵境行者.txt --author 卖报小郎君 \
        --same-author 大奉打更人.txt --same-author 原来我是妖二代.txt \
        --peer 惊悚乐园.txt --peer 我在精神病院学斩神.txt \
        --distant 凡人修仙传.txt --out 排他性检验报告.md
"""

import argparse
import collections
import importlib.util
import math
import os
import random
import re
import statistics
import sys

CJK = re.compile(r"[\u4e00-\u9fff]")


def load_splitter():
    """复用 篇章切片.py 的编码判定与切章逻辑，避免第二套切法带来口径差。"""
    here = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(here, "篇章切片.py")
    spec = importlib.util.spec_from_file_location("pianzhang_splitter", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# 特征词表
# ---------------------------------------------------------------------------
# 逐词列出而非逐组列出，是为了让报告能给出**单词级**率比——组级均值会把
# 真正有判别力的词和噪音词平均掉。词表本身可审计：报告会列出零命中词。
LEX = collections.OrderedDict([
    ("游戏化叙述", ["副本", "任务", "技能", "面板", "属性", "等级", "经验值", "天赋",
                "掉落", "刷新", "状态栏", "加点", "技能点", "存档", "读档", "通关",
                "支线", "主线", "血条", "蓝条", "增益", "减益", "冷却", "结算",
                "组队", "玩家", "NPC", "BOSS", "buff", "攻略", "教程", "数值", "词条",
                "规则漏洞"]),
    ("伪媒介嵌体", ["论坛", "帖子", "楼主", "弹幕", "直播", "热搜", "微博", "朋友圈",
                "群聊", "聊天群", "网民", "网友", "评论区", "置顶", "榜单", "档案",
                "公文", "匿名", "头像", "昵称", "发帖", "公告"]),
    ("元叙事介入", ["其实", "说白了", "某种意义上", "话说回来", "不得不说", "事实上",
                "换言之", "众所周知", "显而易见", "总而言之", "说到底", "严格来说",
                "作者", "读者", "剧透", "伏笔", "第四面墙", "旁白"]),
    ("听觉叙事", ["响起", "传来", "音乐", "歌声", "喇叭", "广播", "回响", "轰鸣",
               "铃声", "音效", "录音", "音频", "BGM", "音响"]),
    ("恐怖与留白", ["诡异", "惊悚", "恐怖", "阴森", "阴冷", "毛骨悚然", "头皮发麻",
                "脊背发凉", "死寂", "诡谲", "怪谈", "渗人", "寒意", "颤栗", "汗毛"]),
    ("喜剧反差", ["吐槽", "无语", "尴尬", "哭笑不得", "滑稽", "荒诞", "嘴角抽搐",
               "满头黑线", "憋笑", "忍俊不禁", "啼笑皆非", "愣了愣", "翻白眼",
               "嘴角一抽"]),
    ("内心戏外化", ["心想", "暗道", "腹诽", "心声", "内心", "暗自", "暗忖", "心中一动",
                "默默", "想道", "琢磨"]),
    ("互文引用", ["俗话说", "正如", "所谓", "典故", "台词", "歌词", "诗句", "电影",
               "网络", "主播", "明星", "广告"]),
    ("信息差操控", ["殊不知", "却不知", "浑然不知", "原来", "真相", "秘密", "伪装", "身份"]),
    ("能力机制", ["代价", "反噬", "副作用", "禁忌", "封印", "剥夺", "献祭",
               "后遗症", "诅咒"]),
])

BY_FIRST = {}
for _g, _terms in LEX.items():
    for _t in _terms:
        BY_FIRST.setdefault(_t[0], []).append(_t)
for _c in BY_FIRST:
    BY_FIRST[_c].sort(key=len, reverse=True)   # 最长优先，保证跨书口径一致

LEX_INDEX = {t: g for g, ts in LEX.items() for t in ts}
LEX_KEYS = list(LEX_INDEX)

SENT_SPLIT = re.compile(r"[。！？!?…\.]+")
# 引号字符必须**逐字符**判断。Python 的 str.count / in 对多字符字符串做的是子串匹配，
# 写成 body.count("“「") 会永远返回 0 —— 本工具第一版即栽在这里，导致「引号密度」和
# 「对话段占比」恒为 0，「仅文体」判别默认少了两个特征。不要再用双字符常量。
OPEN_Q = "“「『" + '"'      # 开引号：直角引号与 ASCII 双引号一并计入，否则低估该书
CLOSE_Q = "”」』"
OPENSET = set(OPEN_Q)

# 标点规范化。**必须在提取任何特征之前做**。
# 起因：不同来源的 txt 对同一个标点会用不同码位。实测《大奉打更人》把一个省略号
# 写成 8 个 ASCII 点（`........`），全书 35,230 个点、U+2026 只有 188 个；而
# 《灵境行者》《原来我是妖二代》《惊悚乐园》都用标准 `……`。不规范化就会把
# 「文本格式差异」算成「文风差异」，得出「省略号密度差 130 倍＝作者签名」这种假结论。
DOT_RUN = re.compile(r"\.{2,}")
CJK_DOT_RUN = re.compile(r"。{2,}")
ELL_RUN = re.compile(r"…+")
PUNCT_PROBES = [("…", "\u2026"), ("...", "."), ("。。。", "。"), ("……", "\u2026\u2026")]


def normalize_punct(text):
    """把各种省略号写法收敛到唯一的 `……`，使跨书标点统计可比。"""
    text = DOT_RUN.sub("……", text)
    text = CJK_DOT_RUN.sub("……", text)
    return ELL_RUN.sub("……", text)


# 本方法明确测不了的受控组——必须在报告中原样列出，避免"未检验"被误读成"已否定"
UNTESTABLE = ["道具第二声音", "视角切换", "复现与回声", "人设装置", "社会讽喻",
              "结构与框架", "节奏与剪辑", "多方博弈", "话术交锋", "断章与预叙",
              "作者创作自述"]


def count_terms(text, counter):
    """单次线性扫描做最长优先计数。逐章调用，避免 150 次全文 str.count 的组合爆炸。"""
    i, n = 0, len(text)
    while i < n:
        cands = BY_FIRST.get(text[i])
        if cands:
            for t in cands:
                if text.startswith(t, i):
                    counter[t] += 1
                    i += len(t)
                    break
            else:
                i += 1
        else:
            i += 1


def style_features(body):
    """文体特征：不依赖内容词，纯结构量。这是「作者指纹」最可能的载体。"""
    paras = [p.strip() for p in body.split("\n") if p.strip()]
    if not paras:
        return None
    cjk = len(CJK.findall(body))
    if cjk == 0:
        return None
    plens = [len(CJK.findall(p)) for p in paras]
    plens = [x for x in plens if x > 0]
    if not plens:
        return None
    # 按段切句，不跨段：原文换行是段落边界，不是句内换行。
    # 在整章文本上切句会把「多行帖子/分行对白」拼成一个超长句（实测最长虚高到 290 字），
    # 既污染平均句长，也让「最长句」这一锚点名不副实。
    sents = []
    for p in paras:
        sents.extend(s for s in SENT_SPLIT.split(p) if CJK.search(s))
    slens = [len(CJK.findall(s)) for s in sents] or [0]
    # p[0] 是单字符，`in OPEN_Q` 是正确的成员判断（OPEN_Q 内含 ASCII 双引号）
    dial = sum(1 for p in paras if p[0] in OPEN_Q) / len(paras)
    per_k = 1000.0 / cjk
    return {
        "平均段长": statistics.mean(plens),
        "短段占比": sum(1 for x in plens if x <= 12) / len(plens),
        "单行段占比": sum(1 for x in plens if x <= 6) / len(plens),
        "平均句长": statistics.mean(slens),
        "短句占比": sum(1 for x in slens if x <= 8) / len(slens),
        "对话段占比": dial,
        # 只为「处」计数：ASCII 双引号左右不分，成对出现时按半数折算，否则会高估一倍
        "引号密度": (sum(body.count(c) for c in "“「『") + body.count('"') / 2.0) * per_k,
        # 计「处」而非「字符」：规范化后每处固定是 `……`，跨书才可比
        "省略号密度": body.count("……") * per_k,
        "感叹号密度": (body.count("！") + body.count("!")) * per_k,
        "问号密度": (body.count("？") + body.count("?")) * per_k,
        "逗号句号比": (body.count("，") + 1.0) / (body.count("。") + 1.0),
        "破折号密度": body.count("——") * per_k,
        "章末省略号": 1.0 if "…" in paras[-1] else 0.0,
        "章末问号": 1.0 if ("？" in paras[-1] or "?" in paras[-1]) else 0.0,
    }


STYLE_KEYS = ["平均段长", "短段占比", "单行段占比", "平均句长", "短句占比",
              "对话段占比", "引号密度", "省略号密度", "感叹号密度", "问号密度",
              "逗号句号比", "破折号密度", "章末省略号", "章末问号"]


def read_book(path, splitter, min_cjk):
    """返回 (per_chapter, term_tot, cjk_total, enc, n_all, n_used, punct)。"""
    text, enc = splitter.read_source(path)
    # 原始标点画像：规范化前先记下来，供报告里的「标点校验」表对照。
    # 任何一本书的点串写法与其它书不一致时，这里会显形，不会被当成文风差。
    punct = {
        "U+2026 单字符": text.count("\u2026"),
        "ASCII 点串(处)": len(DOT_RUN.findall(text)),
        "句号串(处)": len(CJK_DOT_RUN.findall(text)),
        "规范化后省略号(处)": 0,
    }
    text = normalize_punct(text)
    punct["规范化后省略号(处)"] = text.count("……")
    lines, volumes, _warn = splitter.build_index(text, 120)
    term_tot = collections.Counter()
    per_chapter, cjk_total, n_all, n_used = [], 0, 0, 0
    # 走统一适配器，不要直接索引 vol["units"]（见 篇章切片.iter_vol_jis）。
    for _vlabel, units in splitter.iter_vol_jis(volumes):
        for u in units:
            if u["is_sec"]:
                continue
            n_all += 1
            body = "\n".join(lines[u["start"] + 1:u["end"]])
            c = len(CJK.findall(body))
            cjk_total += c
            if c < min_cjk:
                continue
            cnt = collections.Counter()
            count_terms(body, cnt)
            term_tot.update(cnt)
            st = style_features(body)
            if st is None:
                continue
            n_used += 1
            per_chapter.append((c, {k: cnt.get(k, 0) for k in LEX_KEYS}, st))
    del text, lines
    return per_chapter, term_tot, cjk_total, enc, n_all, n_used, punct


def pooled_rate(term_tot, cjk_total):
    """每万字频次。补齐词表里未出现的词为 0，避免调用方 KeyError。"""
    k = 10000.0 / max(1, cjk_total)
    return {t: term_tot.get(t, 0) * k for t in LEX_KEYS}


def cohen_d(a, b):
    if len(a) < 2 or len(b) < 2:
        return 0.0
    ma, mb = statistics.mean(a), statistics.mean(b)
    va, vb = statistics.variance(a), statistics.variance(b)
    n1, n2 = len(a), len(b)
    sp = math.sqrt(((n1 - 1) * va + (n2 - 1) * vb) / max(1, n1 + n2 - 2))
    return 0.0 if sp == 0 else (ma - mb) / sp


# ---------------------------------------------------------------------------
# 判别力：最近质心分类器 + 分层 k 折
# ---------------------------------------------------------------------------

def standardize(train, test):
    """用训练集统计量标准化测试集。尺度必须同源，否则准确率虚高。"""
    dim = len(train[0])
    mus, sds = [], []
    for j in range(dim):
        col = [x[j] for x in train]
        mus.append(statistics.mean(col))
        sds.append(statistics.pstdev(col) or 1.0)
    return ([[(x[j] - mus[j]) / sds[j] for j in range(dim)] for x in train],
            [[(x[j] - mus[j]) / sds[j] for j in range(dim)] for x in test])


def centroids(X, y):
    cent = {}
    for x, l in zip(X, y):
        cent.setdefault(l, [0.0] * len(x))
        for j, v in enumerate(x):
            cent[l][j] += v
    for l in cent:
        m = sum(1 for yy in y if yy == l)
        cent[l] = [v / m for v in cent[l]]
    return cent


def predict(cent, X):
    res = []
    for x in X:
        best, bl = None, None
        for cl, c in cent.items():
            d = sum((x[j] - c[j]) ** 2 for j in range(len(x)))
            if best is None or d < best:
                best, bl = d, cl
        res.append(bl)
    return res


def centroid_cv(vectors, labels, dims, k=5, seed=7, repeats=2):
    """分层 k 折交叉验证的最近质心准确率。返回 (acc, baseline, n)。"""
    idx_by_lab = collections.defaultdict(list)
    for i, l in enumerate(labels):
        idx_by_lab[l].append(i)
    labs = sorted(idx_by_lab)
    accs, bases = [], []
    for r in range(repeats):
        rnd = random.Random(seed + r)
        folds = collections.defaultdict(list)
        for l in labs:
            ids = list(idx_by_lab[l])
            rnd.shuffle(ids)
            for i, ix in enumerate(ids):
                folds[i % k].append((ix, l))
        for f in range(k):
            te = folds[f]
            tr = [(i, l) for g in folds for (i, l) in folds[g] if g != f]
            if not te or not tr:
                continue
            Xtr = [[vectors[i][j] for j in dims] for i, _ in tr]
            ytr = [l for _, l in tr]
            Xte = [[vectors[i][j] for j in dims] for i, _ in te]
            yte = [l for _, l in te]
            Xtr, Xte = standardize(Xtr, Xte)
            cent = centroids(Xtr, ytr)
            pred = predict(cent, Xte)
            accs.append(sum(1 for p, t in zip(pred, yte) if p == t) / len(yte))
            bases.append(max(collections.Counter(ytr).values()) / len(ytr))
    return statistics.mean(accs), statistics.mean(bases), sum(len(v) for v in idx_by_lab.values())


def fmt(x, nd=2):
    return ("%." + str(nd) + "f") % x


def main():
    ap = argparse.ArgumentParser(description="作者手法排他性检验")
    ap.add_argument("--target", required=True, help="目标书路径")
    ap.add_argument("--author", help="目标书作者名（文件名里没有「作者：」时必须给，否则作者分层会失败）")
    ap.add_argument("--same-author", action="append", default=[], help="同作者他书（可多次）")
    ap.add_argument("--peer", action="append", default=[], help="同类型不同作者（可多次）")
    ap.add_argument("--distant", action="append", default=[], help="跨类型不同作者（可多次）")
    ap.add_argument("--out", help="报告输出路径（.md）")
    ap.add_argument("--max-per-book", type=int, default=300, help="每书抽样章数上限（判别测试）")
    ap.add_argument("--min-cjk", type=int, default=500, help="低于该汉字数的章不计入（滤掉单章说明）")
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()

    books = [("目标", args.target)]
    books += [("同作者", p) for p in args.same_author]
    books += [("同类型", p) for p in args.peer]
    books += [("跨类型", p) for p in args.distant]
    for _, p in books:
        if not os.path.isfile(p):
            raise SystemExit("文件不存在：%s" % p)

    splitter = load_splitter()
    log = []

    def out(s=""):
        log.append(s)
        print(s)

    data = {}
    for tag, path in books:
        name = os.path.splitext(os.path.basename(path))[0]
        print("[读取] %s ..." % name, file=sys.stderr)
        pc, tot, cjkt, enc, nall, nused, punct = read_book(path, splitter, args.min_cjk)
        data[path] = dict(tag=tag, name=name, pc=pc, tot=tot, cjkt=cjkt,
                          enc=enc, nall=nall, nused=nused, punct=punct)
        print("  -> 章 %d/%d 用上，汉字 %d，编码 %s，省略号 %d 处（原始 U+2026 %d / ASCII点串 %d 处）"
              % (nused, nall, cjkt, enc, punct["规范化后省略号(处)"],
                 punct["U+2026 单字符"], punct["ASCII 点串(处)"]), file=sys.stderr)

    def author_name(path):
        nm = data[path]["name"]
        if path == args.target and args.author:
            return args.author
        return nm.split("作者：")[-1].replace(".txt", "").strip() if "作者：" in nm else nm

    def title_of(path):
        nm = data[path]["name"]
        return nm.split("作者：")[0].strip() if "作者：" in nm else nm

    tgt = data[args.target]
    out("# 排他性检验报告")
    out("")
    out("方法：率比（每万字归一化频次比）+ 判别力（逐章特征向量的分层 5 折最近质心分类）。")
    out("率比只说明「多/少」；**判别力才是签名判据**——能判回正确作者，才算存在可机检指纹。")
    out("")
    out("## 一、语料")
    out("")
    out("| 角色 | 作品 | 作者 | 计入章 | 汉字 | 编码 |")
    out("|---|---|---|---|---|---|")
    for tag, path in books:
        d = data[path]
        out("| %s | %s | %s | %d / %d | %d | %s |" % (
            tag, title_of(path), author_name(path), d["nused"], d["nall"], d["cjkt"], d["enc"]))

    out("")
    out("### 标点校验（为什么必须先做这一步）")
    out("")
    out("同一部网文在不同来源的 txt 里会用不同码位表示同一个标点。若不规范化，")
    out("**文本格式差异会被算成文风差异**。逐项精确统计极易被这个方法学缺陷污染，")
    out("所以本工具在任何特征提取之前先把所有省略号写法收敛为 `……`，并在此留痕。")
    out("")
    out("| 作品 | U+2026 单字符 | ASCII 点串(处) | 句号串(处) | 规范化后省略号(处) | 每千汉字 |")
    out("|---|---|---|---|---|---|")
    suspects = []
    for tag, path in books:
        d = data[path]
        p = d["punct"]
        per_k = p["规范化后省略号(处)"] * 1000.0 / max(1, d["cjkt"]) * 2  # 每处=|……|2字符
        out("| %s | %d | %d | %d | %d | %.3f |" % (
            title_of(path), p["U+2026 单字符"], p["ASCII 点串(处)"], p["句号串(处)"],
            p["规范化后省略号(处)"], per_k))
        if p["ASCII 点串(处)"] > 0:
            suspects.append(title_of(path))
    if suspects:
        out("")
        out("**报警**：以下作品使用了非标准省略号写法（ASCII 点串 / 句号串）：%s。"
            % "、".join(suspects))
        out("已自动规范化。若不做这一步，「省略号密度」一项会给出数量级虚高的假差异。")

    peer_paths = [p for _, p in books if data[p]["tag"] in ("同类型", "跨类型")]
    same_paths = [p for _, p in books if data[p]["tag"] == "同作者"]
    peer_only = [p for _, p in books if data[p]["tag"] == "同类型"]
    dist_only = [p for _, p in books if data[p]["tag"] == "跨类型"]

    def merge_tot(paths):
        t = collections.Counter()
        c = 0
        for p in paths:
            t.update(data[p]["tot"])
            c += data[p]["cjkt"]
        return t, c

    p_tot, p_cjk = merge_tot(peer_paths)
    tgt_rate = pooled_rate(tgt["tot"], tgt["cjkt"])
    peers_rate = pooled_rate(p_tot, p_cjk)
    same_rate = pooled_rate(*merge_tot(same_paths)) if same_paths else None

    def chap_rates(path, term):
        return [lx[term] * 10000.0 / c for c, lx, _st in data[path]["pc"]]

    out("")
    out("## 二、单词级率比（目标 vs 同类型+跨类型对照池）")
    out("")
    out("R = 目标每万字频次 / 对照每万字频次。d = 逐章率的标准均差（效应量，|d|>0.8 为大）。")
    out("`同作者R` 是目标对同作者他书的 R——它与 R 的**方向差**是拆开作者/题材的关键。")
    out("")
    out("| 受控组 | 词 | 目标/万 | 对照/万 | R | d | 同作者/万 | 同作者R |")
    out("|---|---|---|---|---|---|---|---|")

    rows = []
    for term, grp in LEX_INDEX.items():
        t = tgt_rate[term]
        p = peers_rate[term]
        s = None if same_rate is None else same_rate[term]
        if p > 0:
            R = t / p
        else:
            R = float("inf") if t > 0 else 0.0
        allhit = tgt["tot"].get(term, 0) + sum(data[q]["tot"].get(term, 0)
                                             for q in peer_paths + same_paths)
        d = cohen_d(chap_rates(args.target, term),
                    [r for q in peer_paths for r in chap_rates(q, term)])
        rows.append((term, grp, t, p, s, R, d, allhit))

    def sort_key(r):
        return r[5] if r[5] != float("inf") else 1e18

    for term, grp, t, p, s, R, d, allhit in sorted(rows, key=sort_key, reverse=True):
        if allhit == 0:
            continue
        Rv = "∞" if R == float("inf") else fmt(R, 2)
        sv = "—" if s is None else fmt(s, 2)
        sR = "—" if (s is None or s == 0) else fmt(t / s, 2)
        out("| %s | %s | %s | %s | %s | %s | %s | %s |" % (
            grp, term, fmt(t, 2), fmt(p, 2), Rv, fmt(d, 2), sv, sR))

    zero = [r[0] for r in rows if r[7] == 0]
    out("")
    out("零命中词（词表需修正，未参与结论）：%s" % ("、".join(zero) if zero else "无"))
    out("")
    out("注：「其实」「原来」「身份」「秘密」等通用高频词命中量大但判别力低，属正常——")
    out("高频不等于有辨识度，这正是率比必须配判别力测试的原因。")

    # ---------- 三、文体特征 ----------
    out("")
    out("## 三、文体特征（不依赖内容词，是作者指纹的主要候选载体）")
    out("")
    out("| 指标 | 目标 | 同作者 | 同类型 | 跨类型 | 目标/同类型 |")
    out("|---|---|---|---|---|---|")

    def mean_style(paths, key):
        vals = []
        for p in paths:
            vals += [st[key] for _c, _lx, st in data[p]["pc"]]
        return statistics.mean(vals) if vals else 0.0

    for key in STYLE_KEYS:
        tv = mean_style([args.target], key)
        sv = mean_style(same_paths, key) if same_paths else None
        pv = mean_style(peer_only, key) if peer_only else None
        dv = mean_style(dist_only, key) if dist_only else None
        out("| %s | %s | %s | %s | %s | %s |" % (
            key, fmt(tv, 3), "—" if sv is None else fmt(sv, 3),
            "—" if pv is None else fmt(pv, 3), "—" if dv is None else fmt(dv, 3),
            "—" if not pv else fmt(tv / pv, 2)))

    # ---------- 四、判别力 ----------
    out("")
    out("## 四、判别力测试（主判据）")
    out("")
    out("每章一个特征向量（词表 10 组共 %d 词 + 文体 %d 项），log1p 变换后标准化，"
        % (len(LEX_KEYS), len(STYLE_KEYS)))
    out("分层 5 折 × 2 次重复，最近质心分类。基线 = 多数类占比（二类均衡即 50%）。")
    out("")

    rnd = random.Random(args.seed)
    samp = {}
    for _, p in books:
        picks = list(range(len(data[p]["pc"])))
        rnd.shuffle(picks)
        samp[p] = sorted(picks[:args.max_per_book])

    ALL_DIMS = list(range(len(LEX_KEYS) + len(STYLE_KEYS)))
    STY_DIMS = list(range(len(LEX_KEYS), len(LEX_KEYS) + len(STYLE_KEYS)))

    def build_vec(p, i):
        c, lx, st = data[p]["pc"][i]
        return ([math.log1p(lx[k] * 10000.0 / c) for k in LEX_KEYS]
                + [st[k] for k in STYLE_KEYS])

    def run(name, pos_paths, neg_paths, dims, note):
        vecs, labs = [], []
        for p in pos_paths:
            for i in samp[p]:
                vecs.append(build_vec(p, i))
                labs.append("POS")
        for p in neg_paths:
            for i in samp[p]:
                vecs.append(build_vec(p, i))
                labs.append("NEG")
        a, b, n = centroid_cv(vecs, labs, dims, seed=args.seed)
        out("| %s | %d | %s | %s | %s |" % (name, n, fmt(a * 100, 1) + "%",
                                            fmt(b * 100, 1) + "%", note))
        return a

    author_of = {p: author_name(p) for _, p in books}
    target_author = author_of[args.target]
    same_au = [p for _, p in books if p != args.target and author_of[p] == target_author]
    other_au = [p for _, p in books if p != args.target and author_of[p] != target_author]

    out("| 测试 | 样本 | 全特征准确率 | 基线 | 说明 |")
    out("|---|---|---|---|---|")
    res = {}
    if other_au:
        res["vs_others"] = run("目标 vs 全部对照（全特征）", [args.target], other_au,
                               ALL_DIMS, "含题材词，会偏高")
        res["vs_others_sty"] = run("目标 vs 全部对照（仅文体）", [args.target], other_au,
                                   STY_DIMS, "去掉题材词后的纯文体判别")
    if peer_only:
        res["vs_peer"] = run("目标 vs 同类型同行（全特征）", [args.target], peer_only,
                             ALL_DIMS, "作者效应")
        res["vs_peer_sty"] = run("目标 vs 同类型同行（仅文体）", [args.target], peer_only,
                                 STY_DIMS, "作者效应（纯文体）")
    if same_au:
        res["vs_same"] = run("目标 vs 同作者他书（全特征）", [args.target], same_au,
                             ALL_DIMS, "题材/本书效应")
        res["vs_same_sty"] = run("目标 vs 同作者他书（仅文体）", [args.target], same_au,
                                 STY_DIMS, "题材/本书效应（纯文体）")
    elif same_paths:
        res["vs_same"] = run("目标 vs 同作者他书（全特征）", [args.target], same_paths,
                             ALL_DIMS, "题材/本书效应")
        res["vs_same_sty"] = run("目标 vs 同作者他书（仅文体）", [args.target], same_paths,
                                 STY_DIMS, "题材/本书效应（纯文体）")

    # 跨书泛化：最强测试。训练集里**不含**目标书。
    if same_au and other_au:
        out("")
        out("**跨书泛化（最强测试）**：训练集只用同作者他书 + 同行（不含目标书任何一章），")
        out("然后逐个判别目标书的章。这是对「作者指纹能否跨书复现」的直接检验。")
        out("")
        vecs, labs = [], []
        for p in same_au:
            for i in samp[p]:
                vecs.append(build_vec(p, i)); labs.append("AU")
        for p in other_au:
            for i in samp[p]:
                vecs.append(build_vec(p, i)); labs.append("OT")
        tvecs = [build_vec(args.target, i) for i in samp[args.target]]
        cells = []
        for dims in (ALL_DIMS, STY_DIMS):
            Xtr = [[v[j] for j in dims] for v in vecs]
            Xte = [[v[j] for j in dims] for v in tvecs]
            Xtr, Xte = standardize(Xtr, Xte)
            pred = predict(centroids(Xtr, labs), Xte)
            cells.append(sum(1 for p in pred if p == "AU") / max(1, len(pred)))
        base = sum(1 for l in labs if l == "AU") / len(labs)
        out("| 测试 | 测试章 | 被判回「同作者」 | 仅文体 | 基线 |")
        out("|---|---|---|---|---|")
        out("| 目标书全部抽样章 | %d | %s | %s | %s |" % (
            len(tvecs), fmt(cells[0] * 100, 1) + "%", fmt(cells[1] * 100, 1) + "%",
            fmt(base * 100, 1) + "%"))
        out("")
        out("基线含义：若盲猜「同作者」，按训练集类别比例能拿到 %s%%；" % fmt(base * 100, 1))
        out("显著高于基线才说明特征真的携带作者信息。")

    # ---------- 五、裁定 ----------
    out("")
    out("## 五、裁定")
    out("")
    if not same_paths:
        out("**未提供同作者他书语料 → 本报告不能支撑「作者签名」结论。**")
        out("只能判断该批手法是否「类型通用」。原因是无法排除题材解释：目标书独有的")
        out("题材词汇会被误读成作者特征。请补 `--same-author` 后复跑。")
        out("")
    gaps = []
    if res.get("vs_peer") is not None and res.get("vs_same") is not None:
        gaps.append(("目标vs同行（全特征）", res["vs_peer"], "目标vs同作者他书（全特征）", res["vs_same"]))
    if res.get("vs_peer_sty") is not None and res.get("vs_same_sty") is not None:
        gaps.append(("目标vs同行（仅文体）", res["vs_peer_sty"], "目标vs同作者他书（仅文体）", res["vs_same_sty"]))
    for a_name, a, b_name, b in gaps:
        diff = a - b
        out("- %s = **%s%%** ｜ %s = **%s%%** ｜ 差 **%s** 个百分点" % (
            a_name, fmt(a * 100, 1), b_name, fmt(b * 100, 1), fmt(diff * 100, 1)))
        if diff > 0.10:
            out("  → 同行比同作者他书更难分离：本批特征**指向作者层**（题材不是主因）。")
        elif diff < -0.10:
            out("  → 同作者他书比同行更难分离：本批特征**指向题材/本书层**，不宜称为作者签名。")
        else:
            out("  → 两者相当，**无法把作者与题材分开**，本批特征不足以支撑作者签名结论。")
    if not gaps:
        out("- 语料不足以构成作者/题材对照，仅输出率比与文体均值，不下签名结论。")

    out("")
    out("## 六、本方法明确测不了的组")
    out("")
    out("以下受控组需要阅读理解，词表法给不出可信数字。**不要**用本报告结论覆盖它们，")
    out("也不要因为「没被验证」就当作「不成立」——它们是**未被检验**，不是**已被否定**。")
    out("")
    for g in UNTESTABLE:
        out("- %s" % g)

    out("")
    out("## 七、局限")
    out("")
    out("1. **标点已规范化**，但仅规范化了省略号一类的点串写法；其它标点若各来源码位不一致，"
        "仍可能污染文体项。第一节的标点校验表用于暴露这类问题。")
    out("2. 词组特征只测表层词汇，题材词汇会随题材漂移；判别测试按作者分层后已尽量剥离。")
    out("3. 判别力高＝可区分，不等于写得好，也不等于读者能感知。")
    out("4. 最近质心是低容量分类器；准确率高说明特征强，不高则可能是分类器容量不足。")
    out("5. 目标书与同作者他书的写作年代不同，其距离可顺带观察分期漂移，但本样本量不支持严格分期结论。")

    if args.out:
        with open(args.out, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(log) + "\n")
        print("报告已写出：%s" % args.out, file=sys.stderr)


if __name__ == "__main__":
    main()
