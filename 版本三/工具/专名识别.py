# -*- coding: utf-8 -*-
"""专名识别：把「哪些词是这本书的专名」从人工列举变成可复算的统计判定。

为什么需要这个工具
------------------
SKILL 原先把两件事留给人工，而且**每一本新书都要重做一遍**：

  1. 「人工列出 10–20 个核心专有名词」——门禁 5 靠它判设计文本有没有泄漏原作专名；
  2. 「必现词表清洗（去专名、去通用词）」——专名留在必现词里，买家写原创时会被
     引着去复用「五色祭坛」「不死神药」，直接撞原作；而写后审计又会因为原创稿
     不含专名而判必现词密度 FAIL。

两件事其实是同一个问题：**判断一个词是不是这本书独有的名字**。人工做靠眼力，
换书就失效。本工具把它变成一条统计判据：

    一个词在**目标书**里高频出现，却在**若干本与本项目无关的作者的书**里
    近乎不出现 → 它属于这本书（人名 / 地名 / 组织 / 境界 / 功法 / 物品）。

基线（`通俗词白名单.json`）随 skill 分发，取四位与本项目无交集的作者：
忘语 / 杀虫队队员 / 会说话的肘子 / 萧鼎。四本里 ≥2 本出现过，就算通用词。

口径与偏置
----------
- **宁可错杀，不可放过**：只要在四本基线书里一次都没出现，就按专名处理。
  代价是个别生僻写法（含错别字搭配，如「无以伦比」）会被一起剔掉——它们本来
  也不该出现在「优先复用」的必现词表里。
- 判据只回答「这个词是否本书专属」，**不回答「这个词好不好」**。高置信档另给
  启发式依据（姓氏开头 / 地名后缀 / 段首高频 / 设定字），供人工复核时快速定位。
- 基线是**四位无关作者**，不是通用汉语词表。若你要蒸馏的正是这四位之一，
  用 `--build-baseline` 换一批别的作者重建，否则他们的专属名词会被当成通用词。

用法
----
    # 每本新书（零参数可用，基线随 skill 走）
    python 专名识别.py --source "遮天 作者：辰东.txt" --book 遮天 --author 辰东 \
        --out-dir 项目/设定

    # 维护者：重建基线（换成与本项目无关的作者）
    python 专名识别.py --build-baseline "凡人修仙传.txt" "十日终焉.txt" \
        "大王饶命.txt" "诛仙.txt" --out 通俗词白名单.json

产出
----
    专名表.txt      每行一个词，可直接喂 `--proper-nouns`（门禁 5）/ `--exclude-words`
    专名候选.json   机读：词 / 目标书频次 / 每万字 / 基线命中书数 / 档位 / 依据
    专名候选.md     人读：按频次排序的表格 + 判定依据
"""

import argparse
import collections
import io
import json
import os
import re
import sys

CJK = re.compile(r"[\u4e00-\u9fff]")
NON_CJK_RUN = re.compile(r"[^\u4e00-\u9fff]+")

BASELINE_NAME = "通俗词白名单.json"
BASELINE_DIR = "参考语料"

# 地名 / 组织 / 境界 / 器物后缀（与 文风指纹.py 的 PLACE_ORG_SUFFIX 同源，另加器物类）
SUFFIX = frozenset(
    "山 洲 城 宗 门 派 殿 阁 堂 谷 岛 海 国 家 族 氏 峰 岭 洞 府 界 域 地 "
    "营 寨 堡 院 楼 塔 河 江 湖 潭 崖 坡 关 郡 县 州 仙 祖 宫 境 阶 士 "
    "坛 鼎 珠 印 钟 剑 刀 枪 弓 甲 袍 丹 符 阵 诀 经 术 法 身 体 血 骨 魂 "
    "者 使 众 徒 兵 将 君 侯 公 子 老 叟 僧 道 尼 妃 后 姬 郎 娘".split())

# 设定名词常见字（「五色祭坛」「不死神药」「太古皇」这类没有地名后缀也能认出来）
SETTING_CHARS = frozenset(
    "神 魔 仙 妖 帝 皇 圣 尊 王 主 宗 祖 灵 魂 血 骨 丹 符 阵 诀 经 塔 鼎 珠 印 "
    "天 地 玄 黄 宇 宙 洪 荒 太 古 上 九 幽 冥 虚 空 阴 阳 乾 坤 龙 凤 麒 麟".split())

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


# ---------------------------------------------------------------- 语料与计数

def read_text(path, max_chars=1500000):
    """读原文；超预算时**全书等距抽样**，不是头部截断。

    2026-10-23 实测踩到：遮天前 150 万汉字里「仙台」只出现 1 次、「狠人大帝」0 次
    （都在后段），头部截断会把后段的设定名整批漏掉——`文风指纹.py` 早就改成等距抽样，
    这里当时没跟上。
    """
    raw = None
    for enc in ("utf-8-sig", "utf-8", "gb18030", "utf-16"):
        try:
            with io.open(path, "r", encoding=enc) as fh:
                raw = fh.read()
            break
        except (UnicodeDecodeError, UnicodeError):
            continue
    if raw is None:
        sys.exit("读不出文件（编码无法判定）：%s" % path)
    if max_chars <= 0 or len(raw) <= max_chars:
        return raw
    lines = raw.split("\n")
    k = max(1, len(raw) // max_chars)
    out, used = [], 0
    for i, ln in enumerate(lines):
        if i % k:
            continue
        out.append(ln)
        used += len(ln) + 1
        if used >= max_chars:
            break
    return "\n".join(out)


def cjk_runs(text):
    """按非汉字切分成连续汉字串——跨标点/换行不算同一个 n-gram，避免拼出假词。"""
    return [s for s in NON_CJK_RUN.split(text) if s]


def count_ngrams(runs, max_n=5, min_count=8):
    """Apriori 剪枝计数：长 gram 只从已过阈值的短 gram 扩展。"""
    res = {}
    cur = collections.Counter()
    for s in runs:
        cur.update(s[i:i + 2] for i in range(len(s) - 1))
    res[2] = cur
    keep = {g for g, v in cur.items() if v >= min_count}
    for n in range(3, max_n + 1):
        nxt = collections.Counter()
        pl = n - 1
        for s in runs:
            L = len(s)
            for i in range(L - n + 1):
                if s[i:i + pl] in keep:
                    nxt[s[i:i + n]] += 1
        if not nxt:
            break
        res[n] = nxt
        keep = {g for g, v in nxt.items() if v >= min_count}
        if not keep:
            break
    return res


# ---------------------------------------------------------------- 基线

def baseline_path(explicit=None):
    here = os.path.dirname(os.path.abspath(__file__))
    cands = [explicit,
             os.path.join(here, BASELINE_NAME),
             os.path.join(here, BASELINE_DIR, BASELINE_NAME),
             os.path.join(os.path.dirname(here), BASELINE_DIR, BASELINE_NAME)]
    for p in cands:
        if p and os.path.isfile(p):
            return p
    return None


def load_baseline(explicit=None, quiet=False):
    """返回 (词→命中书数, 书单, 路径)。缺基线时返回 (None, [], None) 并**显式提示**。"""
    p = baseline_path(explicit)
    if not p:
        if not quiet:
            sys.stderr.write(
                "⚠️  未找到通用词基线（%s）——本次跳过「统计剔专名」，只用电面启发式。\n"
                "    重建：python 专名识别.py --build-baseline <4 本无关作者的书> "
                "--out %s\n" % (BASELINE_NAME, os.path.join(BASELINE_DIR, BASELINE_NAME)))
        return None, [], None
    with io.open(p, encoding="utf-8") as fh:
        d = json.load(fh)
    return d.get("words", {}), d.get("books", []), p


def build_baseline(paths, out, max_chars=1500000, min_count=3, min_books=2):
    books, words = [], {}
    for i, p in enumerate(paths):
        text = read_text(p, max_chars)
        runs = cjk_runs(text)
        counts = count_ngrams(runs, max_n=5, min_count=min_count)
        toks = set()
        for n, c in counts.items():
            toks.update(g for g, v in c.items() if v >= min_count)
        name = os.path.basename(p)
        books.append({"idx": i, "file": name, "tokens": len(toks),
                      "chars": len(CJK.findall(text))})
        for g in toks:
            words[g] = words.get(g, 0) + 1
        print("  基线书 %d/%d：%s → %d 个词形（≥%d 次）" % (i + 1, len(paths), name, len(toks), min_count))
    general = {g: n for g, n in words.items() if n >= min_books}
    os.makedirs(os.path.dirname(os.path.abspath(out)) or ".", exist_ok=True)
    payload = {"schema": "common-word-whitelist/v1",
               "note": "四本与本项目无关的作者的通俗小说，统计词形共现；命中 ≥min_books 本即视为通用词。",
               "min_count": min_count, "min_books": min_books, "books": books,
               "words": general}
    with io.open(out, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    print("已写出：%s（通用词 %d 个 / 出现过的词形 %d 个 / %.1f KB）"
          % (out, len(general), len(words), os.path.getsize(out) / 1024.0))
    return payload


# ---------------------------------------------------------------- 判定

def head_prefixes(runs, top=20):
    """段首高频前缀——人名最爱起句（「叶凡道」「陈平安笑道」）。"""
    c = collections.Counter()
    for s in runs:
        if len(s) >= 2:
            c[s[:2]] += 1
    return [g for g, _v in c.most_common(top)]


# 动作字：含这类字的短语是**笔法标记**，不是名字。必须单独一档，
# 否则「挣断」这种词会被「四本零命中」误判成专名、从必现词表里剔掉。
ACT_CHARS = frozenset(
    "断 裂 碎 爆 炸 轰 杀 死 冲 撞 斩 劈 穿 撕 燃 烧 塌 崩 沉 浮 落 升 降 转 扭 "
    "挥 甩 踢 踏 踩 跌 扯 拉 推 拽 抓 拿 放 抬 低 皱 叹 喝 喊 叫 骂 问 答 应 "
    "看 望 听 说 笑 想 站 坐 走 跑 觉 察 知 认 起 让 使 给 受 变 做 用 带 等 停 动 "
    "哭 愣 怔 瞥 盯 扫 翻 抿 咧 咬 吐 咽 喘 颤 抖 摇 摆 握 捏 按 拍 敲 砸 扫 蹬".split())

# 碎片特征：n-gram 跨词边界的产物（「楚风的」「楚风说」「级生物」）。
# 它们对写作零价值，必须剔除；但**不能算专名**——否则专名表会被碎片灌满。
JUNK_CHARS = frozenset("的了着过们个么呢吧啊呀嘛哦嗯之")

# 只保留「几乎不可能作为名字开头」的几个字。
# 「不/一/有/在」不进这张表——「不死天皇」「太古王」这类名字正好以它们开头，
# 判成碎片就躲过了剔除（2026-10-23 实测：这两个专名一度留在必现词表里）。
JUNK_HEAD = frozenset("个 这 那")

# 出现在这些字上的短语几乎不可能是名字（「上个」「主人」「王子」「不是」）。
HIGH_FREQ_CHARS = frozenset("的了着过们个一不有在是和就都也很太更最只才再没"
                            "我你他她它这那上下来去会能要想说看时要对给让从向"
                            "把被为与及或如若则而且但却并到得地之其所以如此")


def _is_junk(tok):
    if tok[0] in JUNK_HEAD:
        return True
    if any(ch in JUNK_CHARS for ch in tok):
        return True
    if tok[-1] in "说道问笑喊答":        # 「楚风说」「叶凡道」= 名字+动词，已由长词覆盖
        return True
    return False


def classify(tok, hits, nbooks, heads):
    """返回 (档位, 依据列表)。

    档位：碎片-剔除 / 专名-高置信 / 动作词-保留 / 通用词 / 专名-统计。
    **专名表只收后两档里的「专名-*」**；动作词与通用词不许进表——它们是写作时要复用的东西。
    """
    # 「名字 + 虚词/动词」的碎片（「与庞博」「楚风说」「叶凡心中」）：名字在里面，
    # 它在原创稿里同样不能用，所以判专名而不是判碎片。
    # 只在**名字样**的段首前缀上匹配（首字是姓氏），否则「所有人」这种段首高频短语
    # 会被当成含人名、从必现词表里误剔。
    for h in heads:
        if h and len(h) >= 2 and h[0] in COMMON_SURNAMES and h in tok and tok != h:
            return "专名-高置信", ["含人名「%s」" % h]
    # 「虚词 + 姓名」（与庞博 / 对叶凡 / 跟楚风）：段首 Top20 覆盖不到的二线角色靠这条兜住。
    if len(tok) >= 3 and tok[0] in "与和跟对向被从把但而却又也就都便这才再很更最只" \
            and tok[1] in COMMON_SURNAMES:
        return "专名-高置信", ["虚词+姓名「%s」" % tok[:3]]
    if _is_junk(tok):
        return "碎片-剔除", ["跨词边界碎片"]
    why = []
    if len(tok) >= 3 and tok[0] in COMMON_SURNAMES:
        why.append("姓氏开头")
    if tok[-1] in SUFFIX:
        why.append("地名/器物后缀「%s」" % tok[-1])
    if len(tok) == 3 and tok[1] == tok[2]:
        why.append("叠字名")
    if any(h and tok.startswith(h) for h in heads):
        why.append("段首高频")
    # 「含设定字」只在 ≥3 字短语上生效，且短语里不能有高频通用字。
    # 不收紧的话「上个」「主人」「王子」全被判成专名——2026-10-23 实测：
    # 去掉 top-N 窗口后高置信档一度涨到 10 万条，整张表失效。
    if len(tok) >= 3 and not (set(tok) & HIGH_FREQ_CHARS) \
            and any(ch in SETTING_CHARS for ch in tok):
        why.append("含设定字")
    # 判「通用词」的门槛是 **≥1 本**，不是 ≥2 本。2026-10-23 实测：4 本 ×120 万字的
    # 基线里，大量通用词只在一本里出现（「大家」「手里」），用 ≥2 会漏判，
    # 高置信档虚高到 1700 条。成本是「昆仑」「北斗」这类两边都有的词会被当通用词——
    # 对门禁 5 是可接受的漏，对「必现词剔除」无影响（那边只剔高置信且本来也不含这些）。
    if nbooks and hits >= 1:
        return "通用词", ["基线 %d 本命中" % hits]
    if why:
        return "专名-高置信", why
    # 只有**动作字收尾**才算动作词（挣断 / 挡住 / 笑）。判「含动作字」会把
    # 「摇光」「北斗」这类名字误判成动作词——它们恰好以动作字开头。
    if tok[-1] in ACT_CHARS:
        return "动作词-保留", ["动作字收尾，非专名"]
    return "专名-统计", ["四本基线书零命中"]


def detect(source, book, author, top=40, max_chars=1500000, min_count=8,
           baseline=None, min_len=2, max_len=5, quiet=False):
    text = read_text(source, max_chars)
    runs = cjk_runs(text)
    chars = len(CJK.findall(text))
    counts = count_ngrams(runs, max_n=max_len, min_count=min_count)
    heads = head_prefixes(runs)
    words, bnames, bpath = load_baseline(baseline, quiet=quiet)

    flat = {}
    for n, c in counts.items():
        if n < min_len:
            continue
        for g, v in c.items():
            flat[g] = v

    # 长短重复消除：短词若被「含它的长词」覆盖（频次几乎相等），说明那个位置是同一个词。
    # 用「含前缀/后缀」一次遍历判定，**不做 top-N 截断**——2026-10-23 实测：
    # 原实现只在频次前 4000 条里做去重，遮天的「仙台」「命泉」「化龙」直接掉出窗口，
    # 而它们是 116 条人工专名表里的词，等于漏检。
    covered = set()
    for g, v in flat.items():
        L = len(g)
        for i in range(2, L - 1):
            pre, suf = g[:i], g[i:]
            if len(pre) >= 2 and pre in flat and flat[pre] <= 1.05 * v:
                covered.add(pre)
            if len(suf) >= 2 and suf in flat and flat[suf] <= 1.05 * v:
                covered.add(suf)
    cand = sorted(((v, g) for g, v in flat.items() if g not in covered),
                  key=lambda t: (-t[0], -len(t[1])))
    picked = cand          # 不再截断：covered 去重已改成 O(n)，窗口截断会漏掉中频设定名

    rows = []
    for v, g in picked:
        hits = words.get(g, 0) if words else None
        tier, why = classify(g, hits or 0, len(bnames), heads)
        rows.append({"word": g, "n": v, "per_10k": round(v * 10000.0 / max(1, chars), 3),
                     "baseline_hits": hits, "tier": tier, "why": why})
    rows.sort(key=lambda r: (-r["n"], -len(r["word"])))

    # 同一位置的滑动窗口（「圣诞老人」→「圣诞老」→「诞老」）在候选表里是三条不同记录，
    # 频次几乎相等。留着会把门禁 5 和必现词剔除都搞得一团糟（2026-10-24 实测：
    # 高置信 5 条里 3 条是同一个词的滑窗）。规则：短词被长词包含且频次 ≤1.05 倍 → 丢掉短的。
    def _dedup(rs):
        kept = []
        for r in sorted(rs, key=lambda x: (-len(x["word"]), -x["n"])):
            if any(r["word"] != k["word"] and r["word"] in k["word"]
                   and r["n"] <= 1.05 * k["n"] for k in kept):
                continue
            kept.append(r)
        return kept

    hi = _dedup([r for r in rows if r["tier"] == "专名-高置信" and r["n"] >= 15])
    # 统计档守**频次**而不是条数：按条数截断会让「命泉（88 次）」这种中等频设定名掉出表，
    # 而门禁 5 是查漏，宁可多收。默认 ≥15 次。
    # 统计档里「包着已知专名的滑窗」一律丢：'诞老人会''诞老人来' 这类是跨词边界的产物，
    # 既不是词也不是名，留着只会让门禁 5 的命中列表变得读不懂（2026-10-24 实测）。
    _hiw = [h["word"] for h in hi]

    def _is_window(w):
        """是不是已知专名的「错位滑窗」：去掉首字或尾字后仍是已知专名的一部分。"""
        if len(w) < 3:
            return False
        for t in (w[1:], w[:-1]):
            if any(t and t in h and t != h for h in _hiw):
                return True
        return False

    st = [r for r in _dedup([r for r in rows if r["tier"] == "专名-统计"])
          if not any(w in r["word"] and w != r["word"] for w in _hiw)
          and not _is_window(r["word"])][:max(50, top)]
    proper = hi + st
    general = [r for r in rows if r["tier"] == "通用词"]
    return {"schema": "proper-noun/v1", "book": book, "author": author,
            "source": os.path.basename(source), "chars": chars,
            "baseline": {"path": os.path.basename(bpath) if bpath else None,
                         "books": [b["file"] for b in bnames if isinstance(b, dict)] or bnames},
            "proper": proper, "n_proper": len(proper),
            "n_high": len(hi), "n_stat": len(st),
            "n_general": len(general), "heads": heads}


def write_outputs(res, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    # 2026-10-24 拆两个文件：
    #   专名表.txt      = **只放高置信**（姓氏/后缀/段首高频/含人名/虚词+姓名）。
    #                     门禁 5 与必现词剔除直接吃这份——统计档在短文本上全是
    #                     「孩子就」「莉丝也」这类跨词滑窗，会把门禁 5 刷成噪声。
    #   专名表-含统计.txt = 高置信 + 统计档，用于追查漏检（召回优先）。
    tpath = os.path.join(out_dir, "专名表.txt")
    hi_words = [r for r in res["proper"] if r["tier"] == "专名-高置信"]
    with io.open(tpath, "w", encoding="utf-8", newline="\n") as fh:
        for r in (hi_words or res["proper"]):
            fh.write(r["word"] + "\n")
    if len(hi_words) < len(res["proper"]):
        with io.open(os.path.join(out_dir, "专名表-含统计.txt"), "w",
                     encoding="utf-8", newline="\n") as fh:
            for r in res["proper"]:
                fh.write(r["word"] + "\n")
    jpath = os.path.join(out_dir, "专名候选.json")
    with io.open(jpath, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(res, ensure_ascii=False, indent=1))
    L = []
    L.append("# 专名候选 · 《%s》（%s）" % (res["book"], res["author"]))
    L.append("")
    L.append("> 由 `工具/专名识别.py` 机械判定：**在本书高频、在四本无关作者的书里近乎不出现** → 本书专属名。")
    L.append("> 基线：%s（%s）。语料 %d 汉字。"
             % (res["baseline"]["path"] or "**缺**", "、".join(res["baseline"]["books"]) or "-", res["chars"]))
    L.append(">")
    L.append("> 这张表有两个用途：① `--proper-nouns` 门禁 5（查设计文本有没有泄漏原作专名）；")
    L.append("> ② 从必现词表里剔掉它们（专名必须替换，留在表里买家会照抄）。**无需人工列举。**")
    L.append("")
    L.append("| # | 词 | 频次 | 每万字 | 基线命中 | 档位 | 依据 |")
    L.append("|---|---|---:|---:|---:|---|---|")
    for i, r in enumerate(res["proper"], 1):
        L.append("| %d | **%s** | %d | %s | %s | %s | %s |" % (
            i, r["word"], r["n"], r["per_10k"],
            "—" if r["baseline_hits"] is None else r["baseline_hits"],
            r["tier"].replace("专名-", ""), "、".join(r["why"]) or "-"))
    L.append("")
    L.append("> 「基线命中」= 该词在四本基线书的几本里出现过。0 = 只属于本书。")
    L.append("> 档位 `统计` 表示没有电面特征、纯靠「四本零命中」判定——复核时优先看这几条。")
    L.append("")
    mpath = os.path.join(out_dir, "专名候选.md")
    with io.open(mpath, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(L))
    return tpath, jpath, mpath


def main():
    ap = argparse.ArgumentParser(description="专名识别（统计判定，替代人工列举）")
    ap.add_argument("--source", help="目标书 txt")
    ap.add_argument("--book", default="")
    ap.add_argument("--author", default="")
    ap.add_argument("--out-dir", default="项目/设定", help="输出目录（默认 项目/设定）")
    ap.add_argument("--top", type=int, default=200,
                    help="统计档（无电面线索）保留条数，默认 200；高置信档按频次 ≥15 输出")
    ap.add_argument("--max-chars", type=int, default=1500000, help="0 = 全书（慢）")
    ap.add_argument("--min-count", type=int, default=8)
    ap.add_argument("--baseline", help="显式指定通俗词白名单.json")
    ap.add_argument("--build-baseline", nargs="+", metavar="TXT",
                    help="重建基线：给 4 本与本项目无关作者的书")
    ap.add_argument("--out", help="--build-baseline 的输出路径")
    args = ap.parse_args()

    if args.build_baseline:
        out = args.out or os.path.join(BASELINE_DIR, BASELINE_NAME)
        build_baseline(args.build_baseline, out)
        return

    if not args.source:
        ap.error("要么给 --source，要么给 --build-baseline")
    if not os.path.isfile(args.source):
        sys.exit("源书不存在：%s" % args.source)

    res = detect(args.source, args.book or os.path.splitext(os.path.basename(args.source))[0],
                 args.author, top=args.top, max_chars=args.max_chars,
                 min_count=args.min_count, baseline=args.baseline)
    t, j, m = write_outputs(res, args.out_dir)
    hi = sum(1 for r in res["proper"] if r["tier"].endswith("高置信"))
    print("专名 %d 条（高置信 %d / 统计 %d）· 通用词 %d 条 · 语料 %d 汉字"
          % (res["n_proper"], hi, res["n_proper"] - hi, res["n_general"], res["chars"]))
    print("已写出：%s\n        %s\n        %s" % (t, j, m))


if __name__ == "__main__":
    main()
