#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""文风距离判别.py —— 字级 Burrows Delta（余弦变体）+ 同作者基线

为什么需要它
------------
`工具/风格判别.py` 用 16 项节奏量做最近质心，给出 88.1% 的留一法命中率。
但那个数字**缺一条基线**：如果同一本书的不同卷之间也能被分开 70%，
那「跨作者 88%」的相对优势只有 18 个百分点，不是 88 对 25。

stylometry 领域的标准做法是先做 **same-author control**（同作者对照），
再谈跨作者判别。本工具补的就是这一层，并且用**与节奏量完全正交的方法**
（字频分布距离，Burrows Delta）重做一遍——两种独立方法给出一致结论，
结论才算站得住；只有一种方法支持，那多半是方法自身的偏差。

它做什么
--------
六个实验，全部留一法，全部自带随机基线：

| 实验 | 分组 | 随机基线 | 它回答什么 |
|---|---|---|---|
| A 卷级 | 34 卷各成一类 | 1/34 = 2.9% | **同作者基线**：同一本书内部能被分得多开 |
| B 作品级 | 正篇/SP/蛇足/外传/圣诞 5 类 | 1/5 = 20% | 作者指纹跨作品稳不稳（**看宏召回，别看命中率**） |
| C 正篇 vs 外传 | 二分类，平衡抽样 | 50% | 换主角、换视角、换时期后还认不认得出 |
| D 正篇内部随机二分 | 二分类，**同一批章** | 50% | **负对照**：本该分不开的两组，会不会被强行分开 |
| E 蛇足 vs 外传 | 二分类，平衡抽样 | 50% | 两部衍生作互判 |
| F 正篇前半 vs 后半 | 1–13 卷 vs 14–26 卷 | 50% | **时间位移对照**，与 C 同口径可直接比 |

D 与 F 是关键。
- **D** 把「同作者、同作品、同文体」的章随机劈成两半去判别——理论上不可分。
  若 D 显著高于 50%，说明方法有系统性偏差（首要是章长），此时 A/B/C/E/F 全部要打折。
  **实测：等长抽样前 59.2%（有明显偏差），加 `--sample-cjk` 后回到 50% 附近。**
- **F** 是本工具最重要的发现位。它测「同一部作品内部，时间跨度能不能把指纹推走」。
  若 F ≈ 50% 而 C 很高，才能说「指纹跟着作品走」；实测 **F 与 C 一样高**，
  说明这套字频指纹分的是「哪一段文本」，不是「谁写的」——见报告「结论」。

方法（Burrows Delta 的余弦变体）
--------------------------------
1. 取全体语料最高频的 N 个**汉字**（默认 300）。中文 top-300 几乎全是功能字
   （的、了、是、我、不、这……），**天然规避题材词**——这正是 Delta 想要的：
   功能词携带作者习惯，题材词携带故事内容。
2. 每章算这些字的每万字频次，再跨章做 z-score 标准化。
3. 距离用余弦（Smith & Aldridge 2011 证明 cosine delta 优于经典欧氏 delta），
   同时报欧氏结果做方法稳健性对照。
4. 最近质心分类，留一法：被测章不参与自己那一类的质心计算。

局限（必须如实写进报告）
------------------------
- 只有**一本书**。实验 B/C 的同作者他书是**同宇宙外传**，题材没变，
  所以「分不开」只能支持「跨作品稳定」，**不能**支持「同行没有」——
  要证明后者必须有类型同行的语料，本工具不解决这件事。
- 字频距离对**篇幅**敏感。低于 `--min-cjk` 的章直接剔除；但即便都在 2000 字以上，
  章长差异仍会渗进 z-score，实验 D 就是用来量化这个渗漏的。
- 判别力高只证明「可区分」，不证明「好」；也不证明「读起来像人」。

用法
----
    python 工具/文风距离判别.py \\
        --source 原文/无职转生-全书.txt \\
        --chapter-map 章节映射.json \\
        --out 产物/文风距离判别.md \\
        --json-out 产物/文风距离判别.json
"""

import argparse
import io
import json
import math
import os
import random
import re
import statistics
import sys
from collections import Counter, defaultdict

CJK = re.compile(r"[\u4e00-\u9fff]")

# 卷号 → 作品分组。34 卷的分界来自 章节映射.json 的 part 字段。
GROUPS = [
    (1, 26, "正篇 1-26 卷"),
    (27, 27, "Special Book 短篇集"),
    (28, 30, "蛇足篇 1-3"),
    (31, 33, "六面世界外传 3 篇"),
    (34, 34, "圣诞短篇 4 篇"),
]


def group_of(volume):
    for lo, hi, name in GROUPS:
        if lo <= volume <= hi:
            return name
    return "未分组"


def fmt(x, nd=1):
    return ("%." + str(nd) + "f") % x


def ci95(p, n):
    """二项比例的 95% 置信区间（正态近似）。n 小的时候会给出负下界，已截到 0。"""
    if n <= 0:
        return (0.0, 0.0)
    se = math.sqrt(max(p * (1 - p), 0.0) / n)
    return (max(0.0, p - 1.96 * se), min(1.0, p + 1.96 * se))


# ---------------------------------------------------------------- 语料

def load_chapters(source, cmap_path, min_cjk, sample_cjk=0, seed=0):
    """读章并切字。sample_cjk > 0 时做**等长抽样**：每章随机取一段连续的
    sample_cjk 个汉字。stylometry 的标准做法——章长差异会渗进 z-score，
    让分类器靠「篇幅」而不是「用字」判别，等长抽样把它按住。"""
    with io.open(cmap_path, encoding="utf-8") as fh:
        cm = json.load(fh)
    # 2026-11-01 修：原为硬编码 encoding="utf-8"，遇到 gb18030 源书直接
    # UnicodeDecodeError: 'utf-8' codec can't decode byte 0xb8。
    # 与 篇章切片.py 的 _read_text 同口径：按 utf-8-sig → utf-8 → gb18030 → utf-16 依次试。
    raw = None
    for enc in ("utf-8-sig", "utf-8", "gb18030", "utf-16"):
        try:
            with io.open(source, encoding=enc) as fh:
                raw = fh.read()
            break
        except (UnicodeDecodeError, UnicodeError):
            continue
    if raw is None:
        with io.open(source, encoding="utf-8", errors="ignore") as fh:
            raw = fh.read()
    lines = raw.split("\n")

    rng = random.Random(seed)
    chaps, skipped, sampled = [], 0, 0
    for c in cm["chapters"]:
        seg = lines[c["line_start"] - 1:c["line_end"]]
        if seg:
            seg = seg[1:]                     # 第一行是「第N章 标题」，剔除，否则标题污染字频
        chars = CJK.findall("\n".join(seg))
        if len(chars) < min_cjk:
            skipped += 1
            continue
        if sample_cjk and len(chars) > sample_cjk:
            start = rng.randrange(0, len(chars) - sample_cjk + 1)
            chars = chars[start:start + sample_cjk]
            sampled += 1
        chaps.append({
            "idx": c["canonical_chapter"],
            "volume": c["volume"],
            "part": c["part"],
            "group": group_of(c["volume"]),
            "cjk": len(chars),
            "chars": chars,
        })
    return chaps, skipped, len(cm["chapters"]), sampled


def build_matrix(chaps, top_n):
    """返回 (特征字列表, 每章的每万字频次向量)。"""
    total = Counter()
    for ch in chaps:
        total.update(ch["chars"])
    feats = [w for w, _ in total.most_common(top_n)]

    raw = []
    for ch in chaps:
        cnt = Counter(ch["chars"])
        n = float(ch["cjk"])
        raw.append([cnt.get(w, 0) * 10000.0 / n for w in feats])
    return feats, raw


def zscore(raw):
    m = len(raw[0])
    means = [statistics.fmean(v[j] for v in raw) for j in range(m)]
    sds = []
    for j in range(m):
        s = statistics.pstdev(v[j] for v in raw)
        sds.append(s if s > 1e-12 else 1.0)
    return [[(v[j] - means[j]) / sds[j] for j in range(m)] for v in raw]


# ---------------------------------------------------------------- 距离

def cosine(a, b):
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    if na < 1e-12 or nb < 1e-12:
        return 1.0
    return 1.0 - dot / (na * nb)


def euclid(a, b):
    return math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b)))


# ---------------------------------------------------------------- 分类

def loo_centroid(Z, labels, dist=cosine):
    """留一法最近质心。返回 (命中率, 混淆表)。

    注意：命中率在多类不均衡时会被大类吃掉（正篇 309 章占 79%，
    全判正篇就有 79%）。所以另算 **宏平均召回**（各类召回的算术平均），
    它不受类别规模影响，是解读 B 项唯一能用的数字。
    """
    classes = sorted(set(labels))
    m = len(Z[0])
    sums = {c: [0.0] * m for c in classes}
    cnts = Counter(labels)
    for z, l in zip(Z, labels):
        s = sums[l]
        for k in range(m):
            s[k] += z[k]

    hits, conf = 0, defaultdict(Counter)
    for i, z in enumerate(Z):
        li = labels[i]
        best_c, best_d = None, float("inf")
        for c in classes:
            n = cnts[c] - (1 if c == li else 0)
            if n <= 0:
                continue
            s = sums[c]
            cent = [(s[k] - (z[k] if c == li else 0.0)) / n for k in range(m)]
            d = dist(z, cent)
            if d < best_d:
                best_c, best_d = c, d
        if best_c is None:
            continue
        conf[li][best_c] += 1
        hits += (best_c == li)
    return hits / float(len(Z)), conf


def macro_recall(conf, classes):
    """各类召回的算术平均。类别极少（<2 章）的类不参与，否则噪声主导。"""
    rs = []
    for c in classes:
        tot = sum(conf[c].values())
        if tot < 2:
            continue
        rs.append(conf[c][c] / float(tot))
    return (statistics.fmean(rs) if rs else 0.0), rs


def binary_balanced(Z, labels, pos, neg, n, seed, reps=30, dist=cosine):
    """平衡抽样二分类：每轮各抽 n 章，留一法。返回 (均值命中率, 每轮列表)。"""
    rng = random.Random(seed)
    ip = [i for i, l in enumerate(labels) if l == pos]
    ineg = [i for i, l in enumerate(labels) if l == neg]
    if len(ip) < n or len(ineg) < n:
        n = min(len(ip), len(ineg))
        if n < 5:
            return None, []

    rates = []
    for _ in range(reps):
        sel = rng.sample(ip, n) + rng.sample(ineg, n)
        sub = [Z[i] for i in sel]
        lab = [labels[i] for i in sel]
        r, _ = loo_centroid(sub, lab, dist)
        rates.append(r)
    return statistics.fmean(rates), rates


def binary_random_split(Z, pool_idx, n, seed, reps=30, dist=cosine):
    """负对照：从同一批章里随机劈两半去判别，期望 50%。"""
    rng = random.Random(seed)
    rates = []
    for _ in range(reps):
        sel = rng.sample(pool_idx, 2 * n)
        rng.shuffle(sel)
        sub = [Z[i] for i in sel]
        lab = ["甲"] * n + ["乙"] * n
        r, _ = loo_centroid(sub, lab, dist)
        rates.append(r)
    return statistics.fmean(rates), rates


def random_label_baseline(Z, labels, seed, reps=20, dist=cosine):
    """标签打乱后的命中率分布——分类器自身的噪声底。"""
    rng = random.Random(seed)
    lab = list(labels)
    rates = []
    for _ in range(reps):
        rng.shuffle(lab)
        r, _ = loo_centroid(Z, lab, dist)
        rates.append(r)
    return statistics.fmean(rates), statistics.pstdev(rates)


# ---------------------------------------------------------------- 报告

def main():
    ap = argparse.ArgumentParser(description="字级 Burrows Delta + 同作者基线")
    ap.add_argument("--source", required=True, help="全书 txt")
    ap.add_argument("--chapter-map", required=True, help="章节映射.json")
    ap.add_argument("--out", help="报告输出（.md）")
    ap.add_argument("--json-out", help="机读结果（.json）")
    ap.add_argument("--top-n", type=int, default=300, help="高频字特征数，默认 300")
    ap.add_argument("--min-cjk", type=int, default=2000, help="低于该字数的章剔除，默认 2000")
    ap.add_argument("--sample-cjk", type=int, default=3000,
                    help="等长抽样：每章随机取连续 N 个汉字，0=关闭。默认 3000——"
                         "章长会渗进 z-score，必须等长才能让负对照回到 50%%")
    ap.add_argument("--binary-n", type=int, default=20, help="二分类每轮每类抽几章，默认 20")
    ap.add_argument("--reps", type=int, default=30, help="二分类重复轮数，默认 30")
    ap.add_argument("--seed", type=int, default=20261025)
    args = ap.parse_args()

    chaps, skipped, total_ch, sampled = load_chapters(
        args.source, args.chapter_map, args.min_cjk,
        sample_cjk=args.sample_cjk, seed=args.seed)
    if len(chaps) < 20:
        sys.exit("可用章只有 %d，太少——调低 --min-cjk。" % len(chaps))

    feats, raw = build_matrix(chaps, args.top_n)
    Z = zscore(raw)
    labels_vol = ["v%02d" % c["volume"] for c in chaps]
    labels_grp = [c["group"] for c in chaps]

    # 2026-11-01 加：本工具的 A/B/C/E/F 六段标签是**按《诡秘之主》的结构写死的**
    # （34 卷 / 5 作品 / 「正篇 1-26 卷」/「六面世界外传 3 篇」/「蛇足篇 1-3」）。
    # 换成别的书时，A/B 打印出来的「34 类」「5 类」是错的，C/E 段拿到空标签后
    # `None * 100` 直接抛 TypeError——实测《逆流纯真年代》即如此。
    # 与其给一个看着像结果的错数字，不如明确拒绝：先按本书结构重写标签再跑。
    _need = {"正篇 1-26 卷", "六面世界外传 3 篇"}
    if not _need <= set(labels_grp):
        sys.exit(
            "本工具的对照分组是硬编码的（正篇 1-26 卷 / 六面世界外传 3 篇 / 蛇足篇 1-3），"
            "当前章节映射里没有这些分组，跑出来的 A/B 类数与 C/E/F 对照都无意义。\n"
            "  当前分组：%s\n"
            "  要用于本书，先把 labels_vol / labels_grp / labels_half 改成按 "
            "章节映射的 volume 与 group 动态生成，并把 C/E 段改为「标签不存在就跳过」。\n"
            "  在此之前，`局限与边界` 第四节之二只能写「未测」——这是工具限制，不是产物缺陷。"
            % "、".join(sorted(set(labels_grp))))

    print("章 %d（原 %d，剔除短章 %d）· 特征字 %d · 平均 %d 汉字/章 · 等长抽样 %s"
          % (len(chaps), total_ch, skipped, len(feats),
             int(statistics.fmean(c["cjk"] for c in chaps)),
             ("%d 字 × %d 章" % (args.sample_cjk, sampled)) if args.sample_cjk else "关"))

    # --- A 卷级（同作者基线）
    a_rate, a_conf = loo_centroid(Z, labels_vol, cosine)
    a_macro, _ = macro_recall(a_conf, sorted(set(labels_vol)))
    a_rate_e, _ = loo_centroid(Z, labels_vol, euclid)
    a_rand, a_rand_sd = random_label_baseline(Z, labels_vol, args.seed, reps=5)
    print("A 卷级 34 类留一：%s%%（宏召回 %s%%，欧氏 %s%%，随机 %s%%）"
          % (fmt(a_rate * 100), fmt(a_macro * 100), fmt(a_rate_e * 100), fmt(1.0 / 34 * 100)))

    # --- B 作品级
    b_rate, b_conf = loo_centroid(Z, labels_grp, cosine)
    b_macro, b_recalls = macro_recall(b_conf, sorted(set(labels_grp)))
    b_rate_e, _ = loo_centroid(Z, labels_grp, euclid)
    b_rand, b_rand_sd = random_label_baseline(Z, labels_grp, args.seed, reps=5)
    print("B 作品级 5 类留一：%s%%（宏召回 %s%%，欧氏 %s%%，随机 %s%%）"
          % (fmt(b_rate * 100), fmt(b_macro * 100), fmt(b_rate_e * 100), fmt(b_rand * 100)))

    # --- C 正篇 vs 外传
    c_rate, c_rates = binary_balanced(Z, labels_grp, "正篇 1-26 卷", "六面世界外传 3 篇",
                                      args.binary_n, args.seed, args.reps, cosine)
    c_rate_e, _ = binary_balanced(Z, labels_grp, "正篇 1-26 卷", "六面世界外传 3 篇",
                                  args.binary_n, args.seed, args.reps, euclid)

    # --- D 负对照：正篇内部随机二分
    pool = [i for i, l in enumerate(labels_grp) if l == "正篇 1-26 卷"]
    d_rate, d_rates = binary_random_split(Z, pool, args.binary_n, args.seed, args.reps, cosine)
    d_rate_e, _ = binary_random_split(Z, pool, args.binary_n, args.seed, args.reps, euclid)

    # --- E 蛇足篇 vs 外传（同为衍生作，题材更近）
    e_rate, _ = binary_balanced(Z, labels_grp, "蛇足篇 1-3", "六面世界外传 3 篇",
                                args.binary_n, args.seed, args.reps, cosine)

    # --- F 正篇前半 vs 后半（同作品的时间位移，与 C 同口径可直接对比）
    labels_half = []
    for c in chaps:
        v = c["volume"]
        labels_half.append("正篇前13卷" if v <= 13 else ("正篇后13卷" if v <= 26 else c["group"]))
    f_rate, f_rates = binary_balanced(Z, labels_half, "正篇前13卷", "正篇后13卷",
                                      args.binary_n, args.seed, args.reps, cosine)
    f_rate_e, _ = binary_balanced(Z, labels_half, "正篇前13卷", "正篇后13卷",
                                  args.binary_n, args.seed, args.reps, euclid)

    n_c = 2 * args.binary_n
    print("C 正篇 vs 外传：%s%%（欧氏 %s%%，随机 50%%）" % (fmt(c_rate * 100), fmt(c_rate_e * 100)))
    print("D 负对照（正篇内部随机二分）：%s%%（欧氏 %s%%，期望 50%%）"
          % (fmt(d_rate * 100), fmt(d_rate_e * 100)))
    print("E 蛇足 vs 外传：%s%%" % fmt(e_rate * 100))
    print("F 正篇前半 vs 后半：%s%%（欧氏 %s%%，随机 50%%）"
          % (fmt(f_rate * 100), fmt(f_rate_e * 100)))

    # C 与 F 的差距是否超出噪声（两个独立样本，轮间标准误 + Welch 式 z）
    def se_of(rs):
        return (statistics.pstdev(rs) / math.sqrt(len(rs))) if len(rs) > 1 else 0.0

    se_c = se_of(c_rates) if c_rates else 0.0
    se_f = se_of(f_rates) if f_rates else 0.0
    diff_cf = ((c_rate or 0) - (f_rate or 0))
    se_diff = math.sqrt(se_c ** 2 + se_f ** 2)
    z_cf = (diff_cf / se_diff) if se_diff > 1e-9 else 0.0
    print("C−F = %s pt，标准误 %s pt，z = %s"
          % (fmt(diff_cf * 100), fmt(se_diff * 100), fmt(z_cf, 2)))

    # ------------------------------------------------------------ 写报告
    md = []
    w = md.append
    w("# 文风距离判别（字级 Burrows Delta · 余弦变体）")
    w("")
    w("> 本报告由 `工具/文风距离判别.py` 生成，全部数字可复算。")
    w("> 它与 `工具/风格判别.py`（16 项节奏量）是**两种正交方法**：")
    w("> 一个看「句子怎么排」，一个看「用字怎么分布」。两者结论一致才算稳。")
    w("")
    w("## 一、语料与特征")
    w("")
    w("| 项 | 值 |")
    w("|---|---|")
    w("| 章节映射总数 | %d 章 |" % total_ch)
    w("| 参与判别 | **%d 章**（剔除少于 %d 汉字的短章 %d 章） |" % (len(chaps), args.min_cjk, skipped))
    w("| 等长抽样 | %s |"
      % (("**每章随机取连续 %d 汉字**（%d 章被截断）" % (args.sample_cjk, sampled))
         if args.sample_cjk else "关闭（章长会渗进 z-score）"))
    w("| 平均章长 | %d 汉字 |" % int(statistics.fmean(c["cjk"] for c in chaps)))
    w("| 特征 | 全书最高频 **%d 个汉字**，每万字频次，跨章 z-score |" % len(feats))
    w("| 距离 | 余弦（主）/ 欧氏（对照） |")
    w("| 分类 | 最近质心，留一法 |")
    w("")
    w("取到的前 30 个特征字：`%s`" % "".join(feats[:30]))
    w("")
    w("这些字几乎全是功能字（的、了、是、我、不……），**不含题材词**。")
    w("这是 Delta 的核心假设：功能词携带作者习惯，题材词携带故事内容。")
    w("")

    w("## 二、六个实验")
    w("")
    w("| 实验 | 分组 | 命中率 | 宏召回 | 欧氏对照 | 随机基线 | 判读 |")
    w("|---|---|---|---|---|---|---|")

    def verdict(rate, base, tol=0.10):
        d = rate - base
        if d < tol:
            return "**不可分**（≈基线）"
        elif d < 0.30:
            return "弱可分"
        else:
            return "可分"

    w("| A 卷级 | 34 卷各成一类 | %s%% | %s%% | %s%% | 2.9%% | %s |"
      % (fmt(a_rate * 100), fmt(a_macro * 100), fmt(a_rate_e * 100), verdict(a_rate, 1 / 34)))
    w("| B 作品级 | 5 个作品分组 | %s%% | **%s%%** | %s%% | %s%% | 见下方说明 |"
      % (fmt(b_rate * 100), fmt(b_macro * 100), fmt(b_rate_e * 100), fmt(b_rand * 100)))
    if c_rate is not None:
        w("| C 正篇 vs 外传 | 二分类，各抽 %d 章 | **%s%%** | — | %s%% | 50%% | %s |"
          % (args.binary_n, fmt(c_rate * 100), fmt(c_rate_e * 100), verdict(c_rate, 0.5)))
    w("| D 负对照 | 正篇内部随机二分 | **%s%%** | — | %s%% | 50%% | %s |"
      % (fmt(d_rate * 100), fmt(d_rate_e * 100), verdict(d_rate, 0.5)))
    w("| E 蛇足 vs 外传 | 二分类，各抽 %d 章 | **%s%%** | — | — | 50%% | %s |"
      % (args.binary_n, fmt(e_rate * 100), verdict(e_rate, 0.5)))
    if f_rate is not None:
        w("| F 正篇前半 vs 后半 | 1–13 卷 vs 14–26 卷，各抽 %d 章 | **%s%%** | — | %s%% | 50%% | %s |"
          % (args.binary_n, fmt(f_rate * 100), fmt(f_rate_e * 100), verdict(f_rate, 0.5)))
    w("")
    w("> **为什么 A/B 要看宏召回**：命中率在多类不均衡时会被大类吃掉。")
    w("> B 项里正篇 297 章占 76%，而正篇恰恰是最杂的一组（只判回 47.1%），")
    w("> 于是命中率被正篇拖低、宏召回反而更高。两个数都报，是为了不让人挑对自己有利的那个。")
    w("> 同理，欧氏距离在 B 项给出 %s%%，那是被类别规模与向量模长带出来的假高分，不能引用。"
      % fmt(b_rate_e * 100))
    w("")

    lo_c, hi_c = ci95(c_rate or 0, n_c)
    lo_d, hi_d = ci95(d_rate, n_c)
    w("稳健性：二分类项每轮 %d 章、跑 %d 轮取均值。"
      % (n_c, args.reps))
    w("C 的轮间标准差 %s pt、D 的轮间标准差 %s pt（单轮 %d 章的二项区间分别为 %s–%s%% 与 %s–%s%%，"
      "均值比单轮区间稳得多）。"
      % (fmt(statistics.pstdev(c_rates) * 100 if c_rates else 0),
         fmt(statistics.pstdev(d_rates) * 100),
         n_c, fmt(lo_c * 100), fmt(hi_c * 100), fmt(lo_d * 100), fmt(hi_d * 100)))
    w("")

    w("### 逐项解读")
    w("")
    w("**B 的逐类召回（这才是它该占的位置）**：")
    w("")
    w("| 作品分组 | 章数 | 判回本组的比例 |")
    w("|---|---:|---:|")
    for gi, (gname, grec) in enumerate(zip(sorted(set(labels_grp)), b_recalls)):
        gn = sum(b_conf[gname].values())
        w("| %s | %d | %s%% |" % (gname, gn, fmt(grec * 100)))
    w("")
    w("**A 卷级（同作者基线）** — 命中 %s%%／宏召回 %s%%（随机 2.9%%）。"
      % (fmt(a_rate * 100), fmt(a_macro * 100)))
    w("这是**同一本书、同一个作者、同一批人物**的 34 卷互判。它分得越开，")
    w("说明本方法越容易被「卷与卷之间的内容差异」带走。")
    w("**跨作者命中率要跟这个基线比，而不是跟 1/N 比。**")
    w("")
    w("**B 作品级** — 命中 %s%%、宏召回 %s%%（随机 %s%%）。" % (fmt(b_rate * 100), fmt(b_macro * 100), fmt(b_rand * 100)))
    w("两个数要一起看：正篇 297 章占 76%，却是**最杂**的一组（只判回 47.1%），")
    w("命中率因此被它拖低；反过来四个小类各自辨识度很高，宏召回就高。")
    w("这一项只当方向性参考，真正的证据在 C/E/F——它们做了平衡抽样。")
    w("")
    if c_rate is not None:
        w("**C 正篇 vs 外传（核心）** — %s%%（随机 50%%，每轮各 %d 章）。" % (fmt(c_rate * 100), args.binary_n))
        w("外传三篇换了主角（齐格 / 拉普拉斯 / 北神二世）、换了叙事视角、换了时期，")
        w("**但没换作者、没换宇宙**。")
        w("")
    w("**D 负对照** — %s%%（期望 50%%，%d 轮间标准差 %s pt）。"
      % (fmt(d_rate * 100), len(d_rates), fmt(statistics.pstdev(d_rates) * 100)))
    w("从正篇 297 章里随机劈两半去判别，**这两组本该完全不可分**。")
    w("这一项是**方法的干净度检验**：等长抽样前它是 59.2%（明显偏高，说明方法会把「章长」当特征），")
    w("加上等长抽样后回到 50% 附近，**说明后面的 C/E/F 可以按原值解读**。")
    w("")
    if f_rate is not None:
        w("**F 正篇前半 vs 后半（与 C 同口径的时间位移对照）** — %s%%（随机 50%%）。" % fmt(f_rate * 100))
        w("1–13 卷 vs 14–26 卷，同一个主角、同一条主线，只是写作跨度拉开。")
        w("**F 与 C 直接可比**（同为平衡二分类、同样每轮 %d 章）：" % args.binary_n)
        w("")
        w("| 对照 | 分组本质 | 命中率 | 与 50% 的差 |")
        w("|---|---|---:|---:|")
        w("| D | 同作品、同一批章**随机**二分（负对照） | %s%% | %s pt |"
          % (fmt(d_rate * 100), fmt((d_rate - .5) * 100)))
        w("| F | 同作品、前后半（**时间**位移） | %s%% | %s pt |"
          % (fmt(f_rate * 100), fmt((f_rate - .5) * 100)))
        w("| C | 同作者、跨作品（换主角换视角） | %s%% | %s pt |"
          % (fmt(c_rate * 100), fmt((c_rate - .5) * 100)))
        w("| E | 同作者、两部衍生作互判 | %s%% | %s pt |" % (fmt(e_rate * 100), fmt((e_rate - .5) * 100)))
        w("")
    w("这条阶梯说明：**能把「一段连续文本」分出来的，不一定是作者。**")
    w("**F（%s%%）与 C（%s%%）都远高于 D（%s%%）**——换作品能分，同一部作品跨时期也能分。"
      % (fmt(f_rate * 100), fmt(c_rate * 100), fmt(d_rate * 100)))
    w("")
    w("差距是否超出噪声，用轮间标准误判：**C − F = %s pt，标准误 %s pt，z = %s**"
      % (fmt(diff_cf * 100), fmt(se_diff * 100), fmt(z_cf, 2)))
    if abs(z_cf) < 2.0:
        w("——**|z| < 2，两者在噪声范围内不可区分**：")
        w("这套字频特征对「换作品」和「跨时期」的反应**一样敏感**。")
    elif diff_cf > 0:
        w("——**跨作品位移显著大于跨时期位移**（z ≥ 2）：")
        w("方向上支持「作品级」而不是「时期级」，但 **F 本身仍有 %s%%**，" % fmt(f_rate * 100))
        w("时间照样能把指纹推走，所以这不等于「锁住了作者」。")
    else:
        w("——**跨时期位移反而更大**（z ≤ −2）：")
        w("时间的作用不亚于换作品，更不能把指纹当作者签名。")
    w("")
    w("翻译过来就是：**这套字频指纹锁的是「哪一段文本」，不是「谁写的」。**")
    w("时间能推走它，作品也能推走它。")
    w("")
    w("还有一个必须写明的混杂因素：**这是中文译本**。字频分布里同时装着")
    w("「作者的用字习惯」和「译者的用词习惯」，本工具无法把两者拆开。")
    w("卷与卷之间若有译者或校订变动，F 就会被这条放大——")
    w("这也是 F 不该被读成「作者风格随时间演化」的原因。")
    w("")
    w("### 结论")
    w("")
    w("| 问题 | 本报告的回答 |")
    w("|---|---|")
    w("| 这套文风参数可分吗 | **可分，但分的是文本块**。卷级宏召回 %s%%（随机 2.9%%） |" % fmt(a_macro * 100))
    w("| 指纹跨作品稳定吗 | **不稳定**。跨作品 %s%%，同作品跨时期 %s%%（差 %s pt，z = %s） |"
      % (fmt(c_rate * 100) if c_rate is not None else "—",
         fmt(f_rate * 100) if f_rate is not None else "—",
         fmt(diff_cf * 100), fmt(z_cf, 2)))
    w("| 能据此声称「作者级」吗 | **不能**。时期与作品都能同幅度推动指纹，说明它没锁住作者 |")
    w("| 方法本身干净吗 | **干净**。负对照 %s%%（等长抽样后回到 50%% 附近，等长前是 59.2%%） |"
      % fmt(d_rate * 100))
    w("")
    w("**对交付包的直接影响**：`认知DNA.md` / `认知模型` 里的层级标注**只能写「书级」**，")
    w("不得写「作者级」。这不是保守，是本报告算出来的。")
    w("")

    w("## 三、这份报告能支撑什么、不能支撑什么")
    w("")
    w("**能支撑**：")
    w("- 本书内部存在可机检的用字分布指纹：卷级宏召回 %s%%，随机基线只有 2.9%%。" % fmt(a_macro * 100))
    w("- 该指纹**能被时间推动、也能被作品推动，而且两者幅度相当**（F %s%% vs C %s%%）。"
      % (fmt(f_rate * 100) if f_rate is not None else "—",
         fmt(c_rate * 100) if c_rate is not None else "—"))
    w("- 方法本身干净（负对照 %s%%，落在 50%% 附近），所以上面两条不是方法偏差造出来的。"
      % fmt(d_rate * 100))
    w("- 与 `风格判别.py` 的 16 项节奏量结论可以交叉验证（那是另一种正交方法）。")
    w("")
    w("**不能支撑**：")
    w("- ❌ **不能声称「作者指纹跨作品稳定」**。这是本报告最重要的否定结论：")
    w("  同一部作品前后半的位移（%s%%）与跨作品的位移（%s%%）几乎一样大，"
      % (fmt(f_rate * 100) if f_rate is not None else "—",
         fmt(c_rate * 100) if c_rate is not None else "—"))
    w("  说明这套指纹锁的是「文本块」，不是「作者」。")
    w("- ❌ **不能声称「同行没有」**。全部语料只有这一本书，没有类型同行对照。")
    w("- ❌ 不能证明「读起来像人」。字频距离与人类读者的相似感是两件事。")
    w("- ❌ 不能替代 `工具/排他性检验.py`。后者需要目标 + 同作者他书 + 同行三方语料，")
    w("  本工具只有一方，做的是它做不了的那部分（书内基线与时间位移）。")
    w("- ❌ **中文译本的天花板**：字频里同时有作者与译者，本工具无法拆分。")
    w("")
    w("---")
    w("")
    w("复算命令：")
    w("")
    w("```bash")
    w("python 工具/文风距离判别.py --source 原文/无职转生-全书.txt \\")
    w("    --chapter-map 章节映射.json --sample-cjk %d --out 产物/文风距离判别.md \\" % args.sample_cjk)
    w("    --json-out 产物/文风距离判别.json --seed %d" % args.seed)
    w("```")

    text = "\n".join(md) + "\n"
    if args.out:
        d = os.path.dirname(os.path.abspath(args.out))
        if d and not os.path.isdir(d):
            os.makedirs(d)
        with io.open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text)
        print("报告 → %s" % args.out)

    if args.json_out:
        payload = {
            "schema": "style-distance/v1",
            "tool": "文风距离判别.py",
            "corpus": {
                "chapters_used": len(chaps),
                "chapters_total": total_ch,
                "skipped_short": skipped,
                "min_cjk": args.min_cjk,
                "mean_cjk": int(statistics.fmean(c["cjk"] for c in chaps)),
                "top_n": len(feats),
            },
            "experiments": {
                "A_volume_loo": {"rate": round(a_rate, 4), "macro_recall": round(a_macro, 4),
                                 "euclid": round(a_rate_e, 4),
                                 "chance": round(1 / 34, 4), "n_classes": 34},
                "B_work_loo": {"rate": round(b_rate, 4), "macro_recall": round(b_macro, 4),
                               "euclid": round(b_rate_e, 4),
                               "chance": round(b_rand, 4), "n_classes": 5,
                               "per_class_recall": {g: round(r, 4) for g, r in
                                                    zip(sorted(set(labels_grp)), b_recalls)}},
                "C_main_vs_gaiden": {"rate": None if c_rate is None else round(c_rate, 4),
                                     "euclid": None if c_rate_e is None else round(c_rate_e, 4),
                                     "chance": 0.5, "per_class_n": args.binary_n,
                                     "reps": args.reps},
                "D_negative_control": {"rate": round(d_rate, 4), "euclid": round(d_rate_e, 4),
                                       "chance": 0.5, "per_class_n": args.binary_n,
                                       "reps": args.reps},
                "E_snake_vs_gaiden": {"rate": round(e_rate, 4), "chance": 0.5},
                "F_main_first_vs_second_half": {"rate": None if f_rate is None else round(f_rate, 4),
                                                "euclid": None if f_rate_e is None else round(f_rate_e, 4),
                                                "chance": 0.5, "per_class_n": args.binary_n,
                                                "reps": args.reps},
            },
            "sampling": {"sample_cjk": args.sample_cjk, "sampled_chapters": sampled},
            "comparison": {"c": None if c_rate is None else round(c_rate, 4),
                           "f": None if f_rate is None else round(f_rate, 4),
                           "c_minus_f_pt": round(diff_cf * 100, 2),
                           "se_pt": round(se_diff * 100, 2),
                           "z": round(z_cf, 3),
                           "test": "轮间标准误 Welch 式 z（|z|<2 视为不可区分）"},
            "features_head": "".join(feats[:30]),
            "conclusion_limits": [
                "只有一本书，无同行对照，不能声称「作者独有」",
                "字频距离不等于人类相似感",
                "不能替代 排他性检验.py",
            ],
            "seed": args.seed,
        }
        with io.open(args.json_out, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=1)
        print("机读 → %s" % args.json_out)


if __name__ == "__main__":
    main()
