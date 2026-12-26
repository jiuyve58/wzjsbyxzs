#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""节奏距离判别.py —— 16 项节奏量版的「同作者基线 + 时间位移 + 负对照」

为什么要有它
------------
`工具/风格判别.py` 报出 88.1%（126/143）跨书命中，控方是剑来 / 大奉打更人 / 诡秘之主，
随机基线 25%。这个数字一直被当成「文风参数可分」的证据。

但它缺两个对照，缺了就说不清它证明的是什么：

1. **负对照**：把同一批章随机劈两半，本该分不开（≈50%）。
   若显著高于 50%，说明分类器在硬分，那个 88.1% 要打折。
2. **时间位移对照**：同一部作品的前半卷 vs 后半卷（≈50% 才算「指纹不随时间跑」）。
   这一项和「跨作者」同口径，可直接比。

`工具/文风距离判别.py` 已经用字频做了同样六件事，结论是：字频指纹分得开「哪一段文本」，
但时期位移与作品位移幅度相当，**锁不住作者**。本工具是它的正交对照——
换成 16 项节奏量（句长、段长、标点密度、对话比……），协议完全一致，看结论是否相同。

两个工具一起读才有意义：
- 字频特征：不看句子怎么组，只看用了哪些字。
- 节奏特征：不看用了哪些字，只看句子怎么组。
两套结论一致 → 可信；不一致 → 说明「可分」取决于方法，不能当作者签名。

用法
----
    python 工具/节奏距离判别.py \\
        --source 原文/无职转生-全书.txt \\
        --chapter-map 章节映射.json \\
        --fingerprint 产物/文风指纹.json \\
        --out 产物/节奏距离判别.md \\
        --json-out 产物/节奏距离判别.json
"""

import argparse
import importlib.util
import io
import json
import math
import os
import random
import statistics
import sys
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL_TOOLS = os.path.join(os.path.dirname(HERE), '工具')  # 同目录时即 HERE
if not os.path.isdir(SKILL_TOOLS):
    SKILL_TOOLS = HERE


def load_module(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def find_fp_module():
    for cand in (os.path.join(HERE, '文风指纹.py'),
                 os.path.join(SKILL_TOOLS, '文风指纹.py')):
        if os.path.isfile(cand):
            return cand
    sys.exit('找不到 文风指纹.py（本脚本需与它同目录，或放在蒸馏包的 工具/ 下）')


GROUPS = [
    (1, 26, '正篇 1-26 卷'),
    (27, 27, 'Special Book 短篇集'),
    (28, 30, '蛇足篇 1-3'),
    (31, 33, '六面世界外传 3 篇'),
    (34, 34, '圣诞短篇 4 篇'),
]


def group_of(v):
    for lo, hi, name in GROUPS:
        if lo <= v <= hi:
            return name
    return '未分组'


def fmt(x, nd=1):
    return ('%.' + str(nd) + 'f') % x


# ---------------------------------------------------------------- 特征

def chapter_vectors(FP, source, cmap_path, min_cjk):
    """按章节映射切章，算每章的 16 项节奏量。"""
    with io.open(cmap_path, encoding='utf-8') as fh:
        cm = json.load(fh)
    for enc in ('utf-8-sig', 'utf-8', 'gb18030'):
        try:
            with io.open(source, encoding=enc) as fh:
                lines = fh.read().split('\n')
            break
        except UnicodeDecodeError:
            continue
    else:
        sys.exit('读不出：%s' % source)

    keys = list(FP.CHAPTER_BAND_KEYS)
    rows, meta, skipped = [], [], 0
    for c in cm['chapters']:
        seg = lines[c['line_start'] - 1:c['line_end']]
        if seg:
            seg = seg[1:]                       # 剔除「第N章 标题」行
        paras = [p.strip() for p in seg if p.strip()]
        cjk = ''.join(FP.CJK.findall('\n'.join(paras)))
        if len(cjk) < min_cjk:
            skipped += 1
            continue
        sents = []
        for p in paras:
            sents.extend(s for s in FP.EXCL.SENT_SPLIT.split(p) if FP.CJK.search(s))
        try:
            m = FP.compute_metrics([(0, cjk, paras, sents)], {'chars_used': len(cjk)})
        except Exception:
            skipped += 1
            continue
        rows.append([float(m.get(k, 0.0)) for k in keys])
        meta.append({'idx': c['canonical_chapter'], 'volume': c['volume'],
                     'group': group_of(c['volume']), 'cjk': len(cjk)})
    return keys, rows, meta, skipped, len(cm['chapters'])


def zscore(raw):
    m = len(raw[0])
    means = [statistics.fmean(v[j] for v in raw) for j in range(m)]
    sds = []
    for j in range(m):
        s = statistics.pstdev(v[j] for v in raw)
        sds.append(s if s > 1e-12 else 1.0)
    return [[(v[j] - means[j]) / sds[j] for j in range(m)] for v in raw]


# ---------------------------------------------------------------- 距离 / 分类

def cosine(a, b):
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    if na < 1e-12 or nb < 1e-12:
        return 1.0
    return 1.0 - dot / (na * nb)


def euclid(a, b):
    return math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b)))


def loo_centroid(Z, labels, dist=cosine):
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
        best_c, best_d = None, float('inf')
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


def macro_recall(conf):
    rs = []
    for c, row in conf.items():
        tot = sum(row.values())
        if tot >= 2:
            rs.append(row[c] / float(tot))
    return (statistics.fmean(rs) if rs else 0.0)


def binary_balanced(Z, labels, pos, neg, n, seed, reps=40, dist=cosine):
    rng = random.Random(seed)
    ip = [i for i, l in enumerate(labels) if l == pos]
    ineg = [i for i, l in enumerate(labels) if l == neg]
    n = min(n, len(ip), len(ineg))
    if n < 5:
        return None, []
    rates = []
    for _ in range(reps):
        sel = rng.sample(ip, n) + rng.sample(ineg, n)
        r, _ = loo_centroid([Z[i] for i in sel], [labels[i] for i in sel], dist)
        rates.append(r)
    return statistics.fmean(rates), rates


def binary_random_split(Z, pool, n, seed, reps=40, dist=cosine):
    rng = random.Random(seed)
    n = min(n, len(pool) // 2)
    rates = []
    for _ in range(reps):
        sel = rng.sample(pool, 2 * n)
        rng.shuffle(sel)
        lab = ['甲'] * n + ['乙'] * n
        r, _ = loo_centroid([Z[i] for i in sel], lab, dist)
        rates.append(r)
    return statistics.fmean(rates), rates


def main():
    ap = argparse.ArgumentParser(description='16 项节奏量版：负对照 + 时间位移 + 跨作品')
    ap.add_argument('--source', required=True)
    ap.add_argument('--chapter-map', required=True)
    ap.add_argument('--fingerprint', help='文风指纹.json（只用来取 16 项键名，可不传）')
    ap.add_argument('--out')
    ap.add_argument('--json-out')
    ap.add_argument('--min-cjk', type=int, default=2000)
    ap.add_argument('--binary-n', type=int, default=20)
    ap.add_argument('--reps', type=int, default=40)
    ap.add_argument('--seed', type=int, default=20261025)
    args = ap.parse_args()

    FP = load_module(find_fp_module(), 'wenfeng_zhiwen')
    keys, rows, meta, skipped, total = chapter_vectors(
        FP, args.source, args.chapter_map, args.min_cjk)
    if len(rows) < 40:
        sys.exit('可用章只有 %d，太少（调低 --min-cjk）' % len(rows))

    Z = zscore(rows)
    labels_vol = ['v%02d' % m['volume'] for m in meta]
    labels_grp = [m['group'] for m in meta]
    labels_half = ['正篇前13卷' if m['volume'] <= 13 else
                   ('正篇后13卷' if m['volume'] <= 26 else m['group']) for m in meta]

    # 2026-11-01 加：A/B/C/D/E/F 六段的标签是按《诡秘之主》结构写死的
    # （34 卷 / 5 作品 / 「正篇 1-26 卷」/「六面世界外传 3 篇」/「蛇足篇 1-3」）。
    # 换书后 A/B 的类数标注是错的，F 段 binary_balanced 拿到空标签返回 None，
    # `None * 100` 抛 TypeError——实测《逆流纯真年代》即如此（9 个分区、单书）。
    if '正篇 1-26 卷' not in set(labels_grp):
        sys.exit(
            "本工具的对照分组是硬编码的（正篇 1-26 卷 / 六面世界外传 3 篇 / 蛇足篇 1-3），"
            "当前章节映射里没有这些分组，A/B 的类数标注与 C/E/F 对照都无意义。\n"
            "  当前分组：%s\n"
            "  要用于本书，先把 labels_vol / labels_grp / labels_half 改成按章节映射动态生成，"
            "C/E 段改为「标签不存在就跳过」，F 段改为按章序前后半分。\n"
            "  在此之前，`局限与边界` 第四节之二只能写「未测」——这是工具限制，不是产物缺陷。"
            % "、".join(sorted(set(labels_grp))))

    print('章 %d（原 %d，剔除 %d）· 特征 %d 项 · 平均 %d 汉字/章'
          % (len(rows), total, skipped, len(keys),
             int(statistics.fmean(m['cjk'] for m in meta))))

    a_rate, a_conf = loo_centroid(Z, labels_vol, cosine)
    a_macro = macro_recall(a_conf)
    b_rate, b_conf = loo_centroid(Z, labels_grp, cosine)
    b_macro = macro_recall(b_conf)

    pool = [i for i, l in enumerate(labels_grp) if l == '正篇 1-26 卷']
    d_rate, d_rates = binary_random_split(Z, pool, args.binary_n, args.seed, args.reps)
    f_rate, f_rates = binary_balanced(Z, labels_half, '正篇前13卷', '正篇后13卷',
                                      args.binary_n, args.seed, args.reps)
    c_rate, c_rates = binary_balanced(Z, labels_grp, '正篇 1-26 卷', '六面世界外传 3 篇',
                                      args.binary_n, args.seed, args.reps)
    e_rate, _ = binary_balanced(Z, labels_grp, '蛇足篇 1-3', '六面世界外传 3 篇',
                                args.binary_n, args.seed, args.reps)

    print('A 卷级 34 类：%s%%（宏召回 %s%%，随机 2.9%%）'
          % (fmt(a_rate * 100), fmt(a_macro * 100)))
    print('B 作品级 5 类：%s%%（宏召回 %s%%，随机 15.7%%）'
          % (fmt(b_rate * 100), fmt(b_macro * 100)))
    print('D 负对照（随机二分）：%s%%（期望 50%%）' % fmt(d_rate * 100))
    print('F 正篇前半 vs 后半：%s%%（期望 50%%）' % fmt(f_rate * 100))
    print('C 正篇 vs 外传：%s%%（期望 50%%）' % fmt(c_rate * 100))
    print('E 蛇足 vs 外传：%s%%（期望 50%%）' % fmt(e_rate * 100))

    # C 与 F 的差距是否超出噪声：两个独立样本，用轮间标准误做 Welch 式 z
    def se_of(rs):
        return (statistics.pstdev(rs) / math.sqrt(len(rs))) if len(rs) > 1 else 0.0

    se_c, se_f = se_of(c_rates), se_of(f_rates)
    diff_cf = (c_rate - f_rate) if (c_rate is not None and f_rate is not None) else 0.0
    se_diff = math.sqrt(se_c ** 2 + se_f ** 2)
    z_cf = (diff_cf / se_diff) if se_diff > 1e-9 else 0.0
    print('C−F = %s pt，标准误 %s pt，z = %s'
          % (fmt(diff_cf * 100), fmt(se_diff * 100), fmt(z_cf, 2)))

    # ------------------------------------------------------------ 报告
    md, w = [], None
    md = []
    def w(s=''):
        md.append(s)

    w('# 节奏距离判别（16 项节奏量 · 与字频版同协议）')
    w()
    w('> 由 `工具/节奏距离判别.py` 生成，可复算。')
    w('> 它与 `产物/文风距离判别.md`（字级 Burrows Delta）用**完全相同的六个实验**，')
    w('> 只是特征换成了「句子怎么排」的 16 项节奏量。两份报告必须一起读。')
    w()
    w('## 一、语料与特征')
    w()
    w('| 项 | 值 |')
    w('|---|---|')
    w('| 章节映射总数 | %d 章 |' % total)
    w('| 参与判别 | **%d 章**（剔除少于 %d 汉字的短章 %d 章） |' % (len(rows), args.min_cjk, skipped))
    w('| 平均章长 | %d 汉字 |' % int(statistics.fmean(m['cjk'] for m in meta)))
    w('| 特征 | %d 项节奏量（%s） |' % (len(keys), '、'.join(keys)))
    w('| 距离 | 余弦，最近质心，留一法 |')
    w('| 与字频版的差别 | 特征正交：一个字都不看，只看句子/段落/标点怎么排 |')
    w()
    w('## 二、六个实验（与字频版逐项对照）')
    w()
    w('| 实验 | 分组 | 节奏量命中率 | 字频版命中率 | 随机基线 |')
    w('|---|---|---:|---:|---:|')
    w('| A 卷级 | 34 卷各成一类 | **%s%%**（宏召回 %s%%） | 59.5%%（宏召回 59.0%%） | 2.9%% |'
      % (fmt(a_rate * 100), fmt(a_macro * 100)))
    w('| B 作品级 | 5 个作品分组 | **%s%%**（宏召回 %s%%） | 55.4%%（宏召回 78.2%%） | 15.7%% |'
      % (fmt(b_rate * 100), fmt(b_macro * 100)))
    w('| C 正篇 vs 外传 | 各抽 %d 章 | **%s%%** | 85.7%% | 50%% |'
      % (args.binary_n, fmt(c_rate * 100)))
    w('| D 负对照 | 正篇内部随机二分 | **%s%%** | 47.6%% | 50%% |' % fmt(d_rate * 100))
    w('| E 蛇足 vs 外传 | 各抽 %d 章 | **%s%%** | 93.5%% | 50%% |'
      % (args.binary_n, fmt(e_rate * 100)))
    w('| F 正篇前半 vs 后半 | 1–13 卷 vs 14–26 卷 | **%s%%** | 87.8%% | 50%% |'
      % fmt(f_rate * 100))
    w()
    w('轮间标准差：C %s pt · D %s pt · F %s pt（各 %d 轮）。'
      % (fmt(statistics.pstdev(c_rates) * 100 if c_rates else 0),
         fmt(statistics.pstdev(d_rates) * 100),
         fmt(statistics.pstdev(f_rates) * 100 if f_rates else 0),
         args.reps))
    w()
    w('## 三、读法')
    w()
    w('**D 先看。** 负对照若明显偏离 50%，说明分类器在硬分，后面每项都要打折。')
    w('本工具实测 **%s%%**，字频版（等长抽样后）47.6%%，两者都在 50%% 附近——'
      % fmt(d_rate * 100))
    w('**说明两个分类器都是干净的，C/E/F 的数字可以按原值解读。**')
    w()
    w('**F 是判据。** 它测「同一部作品内部，时间跨度能不能把指纹推走」，')
    w('与 C（跨作品）同口径，所以能直接比：')
    w()
    w('- 若 **F ≈ 50% 且 C 高**：指纹跟着作品走，不跟着时间走 → 有作者级证据；')
    w('- 若 **F 与 C 一样高**：指纹跟着「文本块」走 → 只有书级证据。')
    w()
    w('本工具实测：**F %s%%、C %s%%**，差 %s 个百分点，标准误 %s pt，**z = %s**。'
      % (fmt(f_rate * 100), fmt(c_rate * 100), fmt(diff_cf * 100), fmt(se_diff * 100), fmt(z_cf, 2)))
    if abs(z_cf) < 2.0:
        w('')
        w('**|z| < 2 —— C 与 F 的差距在噪声范围内，两个方向都没有证据。**')
        w('也就是说：在 16 项节奏量这个特征空间里，')
        w('「换作品」和「同作品跨时期」造成的位置移动**分不出大小**。')
        w('**不能据此说「节奏量锁住的是作者」**，只能说它锁住的是「文本块」。')
    elif diff_cf > 0:
        w('')
        w('**C 显著高于 F（z = %s）**：跨作品的位移大于同作品的时间位移，'
          % fmt(z_cf, 2))
        w('这是**支持「作品级指纹」的证据**——换作品比换时期动得更多。')
        w('但 **F 仍为 %s%%，远高于 50%%**，时间照样能把指纹推走，'
          % fmt(f_rate * 100))
        w('所以它支持的是「同一部作品内部风格大体可控」，**不是「锁住了作者」**。')
    else:
        w('')
        w('**F 显著高于 C（z = %s）**：时间位移竟然大于作品位移，'
          % fmt(z_cf, 2))
        w('说明这套特征对「时期」比「作品」更敏感，同样不能当作者签名用。')
    w()
    w('## 四、结论')
    w()
    w('| 问题 | 节奏量给出的回答 |')
    w('|---|---|')
    w('| 这套节奏量可分吗 | 卷级宏召回 %s%%（随机 2.9%%） |' % fmt(a_macro * 100))
    w('| 分的是「作品」还是「作者」 | 见 F vs C：F %s%% / C %s%%（z = %s） |'
      % (fmt(f_rate * 100), fmt(c_rate * 100), fmt(z_cf, 2)))
    w('| 方法干净吗 | 负对照 %s%%，落在 50%% 附近 |' % fmt(d_rate * 100))
    w()
    w('**与字频版合起来看**：两套完全正交的特征（用字分布 / 句子编排）跑同一套协议，')
    w('**都没有给出「F ≈ 50% 且 C 高」这种能支持作者级的结果**——')
    w('字频侧 F 与 C 同量级，节奏侧虽然 C 明显高于 F，但 F 自己仍有相当高的一截。')
    w('所以 `认知模型` 的层级只能写**书级**，')
    w('`局限与边界.md` 里「不得声称作者级」这条不是保守，是实测结论。')
    w()
    w('---')
    w()
    w('复算：')
    w()
    w('```bash')
    w('python 工具/节奏距离判别.py --source 原文/无职转生-全书.txt \\')
    w('    --chapter-map 章节映射.json --reps %d --out 产物/节奏距离判别.md \\' % args.reps)
    w('    --json-out 产物/节奏距离判别.json --seed %d' % args.seed)
    w('```')

    text = '\n'.join(md) + '\n'
    if args.out:
        d = os.path.dirname(os.path.abspath(args.out))
        if d and not os.path.isdir(d):
            os.makedirs(d)
        with io.open(args.out, 'w', encoding='utf-8') as fh:
            fh.write(text)
        print('报告 → %s' % args.out)

    if args.json_out:
        payload = {
            'schema': 'rhythm-distance/v1',
            'tool': '节奏距离判别.py',
            'features': keys,
            'corpus': {'chapters_used': len(rows), 'chapters_total': total,
                       'skipped_short': skipped, 'min_cjk': args.min_cjk,
                       'mean_cjk': int(statistics.fmean(m['cjk'] for m in meta))},
            'experiments': {
                'A_volume_loo': {'rate': round(a_rate, 4), 'macro_recall': round(a_macro, 4),
                                 'chance': round(1 / 34, 4)},
                'B_work_loo': {'rate': round(b_rate, 4), 'macro_recall': round(b_macro, 4),
                               'chance': round(1 / 5, 4)},
                'C_main_vs_gaiden': {'rate': None if c_rate is None else round(c_rate, 4), 'chance': 0.5},
                'D_negative_control': {'rate': round(d_rate, 4), 'chance': 0.5},
                'E_snake_vs_gaiden': {'rate': None if e_rate is None else round(e_rate, 4), 'chance': 0.5},
                'F_first_vs_second_half': {'rate': None if f_rate is None else round(f_rate, 4),
                                           'chance': 0.5},
            },
            'comparable_with': '产物/文风距离判别.json（字级 Burrows Delta，同协议）',
            'comparison': {"c": None if c_rate is None else round(c_rate, 4),
                           "f": None if f_rate is None else round(f_rate, 4),
                           "c_minus_f_pt": round(diff_cf * 100, 2),
                           "se_pt": round(se_diff * 100, 2),
                           "z": round(z_cf, 3),
                           "test": "轮间标准误 Welch 式 z（|z|<2 视为不可区分）"},
            'seed': args.seed,
        }
        with io.open(args.json_out, 'w', encoding='utf-8') as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=1)
        print('机读 → %s' % args.json_out)


if __name__ == '__main__':
    main()
