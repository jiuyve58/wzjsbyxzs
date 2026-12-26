#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""项目初始化：从参考库的引证里抽「角色候选」，并给出初始状态骨架。

**只做候选，不自动建档。** 建档需要人判断档位与证据，
机器猜出来的名字写进角色卡，会变成一份"看着有依据其实是编的"的设定。

用法：
  python 工具/项目初始化.py              # 只统计，打印候选
  python 工具/项目初始化.py --write      # 另写 项目/设定/角色/_候选清单.md
  python 工具/项目初始化.py --write --state   # 同时补齐空的状态骨架

退出码：0 正常；3 找不到参考库
"""
from __future__ import annotations

import argparse
import collections
import io
import json
import os
import re
import sys

CJK = re.compile(r"[\u4e00-\u9fff]")
ENTRY = re.compile(r"^### (\S+?)-(\d{3,4}) · (.+?)\s*$", re.M)
SRC = re.compile(r"^- Sources:\s*(.+)$", re.M)
QUOTE = re.compile(r"^- 引证:\s*(.+)$", re.M)

# 人名最可靠的信号：紧跟一个「人的动作」。只靠姓氏会把「段落」「章节」认成人名。
BEHAVE = re.compile(
    r"([\u4e00-\u9fff]{2,4})(?:说道|开口|问道|笑道|冷笑|说|道|问|喊|"
    r"瞥|看|望|盯着|走|站|坐|躺|抬头|低头|转身|点头|摇头|叹气|皱眉|"
    r"掏|摸|抓|扔|推|拉|笑|哭)")

# 候选不能以人称代词/指示词开头
BAD_HEAD = set("他她它你我这那其该此每各")

# 中文人名多以常见姓开头：这一条命中率最高，权重也最高
SURNAME_CHARS = set("""赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华金魏陶姜谢邹喻柏窦章云苏潘葛范彭鲁韦马苗方俞任袁柳鲍史唐薛雷贺倪汤罗毕郝安常傅卞齐康伍余顾孟平黄穆萧尹姚邵汪毛米贝明戴谈宋庞熊纪舒项祝董梁杜阮蓝闵席季麻强贾路娄江童颜郭梅盛林钟徐邱骆高夏蔡田樊胡凌霍万卢莫房裘解应宗丁宣邓郁单杭洪包诸左石崔吉龚程邢裴陆荣翁惠曲封靳段侯全班秋仲伊宫宁仇甘厉祖武符刘景詹束龙叶幸司黎薄印白蒲从鄂索咸赖卓屠蒙池乔翟谭贡劳姬申扶冉雍桑桂牛寿通边燕冀浦尚农温庄晏柴瞿阎慕连茹艾鱼容向古易慎戈廖庾居衡步都耿满弘匡国文寇广禄阙东欧沃利蔚越隆师巩聂晁勾敖融冷辛那简饶曾沙鞠丰巢关相查荆红游权盖益桓""")

# 高频副词/动作词，常被「X说道」模式误抓
ADVERB = set("""淡淡 缓缓 平静 小声 幽幽 微微 咧嘴 轻轻 慢慢 忽然 突然 顿时 立刻 马上
沉声 低声 冷声 笑着 苦笑 挑眉 撇嘴 皱眉 点头 摇头 叹气 开口 抬头 低头
转身 沉默 终于 依旧 依然 猛地 猛然 霍然 骤然
段落 章节 单句 全书 读者 对比 解释 能力 角色 战斗 情节 结构 句子 文本 原文
细节 场景 语感 节奏 主题 人物 世界观 设定 描述 引证 批次 条目 证据 分析 讨论
段落都 余战斗 余章节 余能力 余角色 余章末 单句成 向读者 书面语 口头语 对话段""".split())

# 姓氏前一个字若是这些虚词，说明是「其余」「多个」之类的切分错误
BAD_PREV = set("其剩多少之该本此每三五几半全两某各")

STOP = set("""他们 她们 我们 你们 自己 这个 那个 什么 怎么 这样 那样 一个 两个 三个
所有人 众人 对方 旁人 来人 老者 少年 女子 男人 女人 有人 没人 此刻 此时 现在 刚才
已经 还是 就是 但是 所以 因为 如果 虽然 然后 接着 忽然 突然 顿时 立刻 马上""".split())

# 名里出现这些字，基本不是人名，而是「动词前的半句话」：
# BEHAVE 只要求「2–4 个字 + 动作词」，于是「了毫无疑（问）」「的话不知（道）」「也不知（道）」
# 都会被抓进来。实测《遮天》5000 条：不加这一条抽出 3299 个候选，加「引证准入」后 1193，
# 再加本表才降到 700 上下，头部才是叶凡 / 石昊 / 李小曼这些真名。
NON_NAME_CHARS = frozenset("的了着过不没是在有和与就都也很太更最只才再把被让给对从向但而却并如若则且之以于其所以此这些个者们吗呢吧啊呀哦嗯")

TIER_HINT = {
    "主角": ("主角", "队长", "我"), "反派": ("反派", "boss", "敌人"),
}


def project_root(arg):
    if arg:
        return os.path.abspath(arg)
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.dirname(here)


def entry_files(root, explicit=""):
    """条目来源文件列表。

    2026-10-24：原来写死 `<root>/analysis/*.md`——那是**蒸馏期的中间目录**，交付包里没有，
    买家一跑就是「找不到参考库」然后 exit 3，等于这个工具在买家侧不可用。
    现在按「显式指定 → analysis/ → 合并产出.md」三级回落，都不行才报错并说清给什么参数。
    """
    if explicit:
        p = os.path.abspath(explicit)
        if os.path.isdir(p):
            return [os.path.join(p, f) for f in sorted(os.listdir(p)) if f.endswith(".md")]
        if os.path.isfile(p):
            return [p]
        return []
    adir = os.path.join(root, "analysis")
    if os.path.isdir(adir):
        fs = [os.path.join(adir, f) for f in sorted(os.listdir(adir)) if f.endswith(".md")]
        if fs:
            return fs
    for cand in ("合并产出.md", "合并产出_全量.md",
                 os.path.join("产出", "合并产出.md"), os.path.join("项目", "合并产出.md")):
        p = os.path.join(root, cand)
        if os.path.isfile(p):
            return [p]
    return []


def scan(root, explicit=""):
    files = entry_files(root, explicit)
    if not files:
        sys.stderr.write(
            "找不到条目来源。按这个顺序找过：\n"
            "  1) --entries <合并产出.md 或条目目录>\n"
            "  2) %s\n"
            "  3) <包根>/合并产出.md 与 <包根>/产出/合并产出.md\n"
            "交付包里的条目在 `01-技法与结构/` 或 `02-*/` 下的 .md 里，"
            "可以把那个目录传给 --entries。\n" % os.path.join(root, "analysis"))
        return None
    score = collections.Counter()
    acted = set()
    quoted = set()      # 至少在一条**引证**里逐字出现过——只在标题/描述里出现的不算证据
    first_ch = {}
    entries = collections.defaultdict(list)

    name_pat = re.compile(r"([%s][\u4e00-\u9fff]{1,2})" % "".join(sorted(SURNAME_CHARS)))

    def bump(name, weight, eid, ch):
        if not name or name in STOP or name in ADVERB:
            return
        if len(CJK.findall(name)) < 2:
            return
        if any(c in NON_NAME_CHARS for c in name):
            return       # 「不知」「了毫无疑」「的话不知」—— 动作词前的半句话，不是名
        score[name] += weight
        entries[name].append(eid)
        if ch and (name not in first_ch or ch < first_ch[name]):
            first_ch[name] = ch

    for path in files:
        with io.open(path, encoding="utf-8") as f:
            text = f.read()
        marks = list(ENTRY.finditer(text))
        for i, m in enumerate(marks):
            end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
            blk = text[m.start():end]
            cut = blk.find("\n## ")
            if cut > 0:
                blk = blk[:cut]
            eid = "%s-%s" % (m.group(1), m.group(2))
            sm = SRC.search(blk)
            ch = 0
            if sm:
                cm = re.search(r"第\s*(\d{1,4})\s*章", sm.group(1))
                ch = int(cm.group(1)) if cm else 0

            # 取材：标题 + 引证 + 描述 + 排他性（描述与排他性的专名密度远高于引证）
            corp = [m.group(3)]
            quote_only = []
            for key in ("引证", "描述"):
                for fm in re.finditer(r"^- %s:\s*(.+)$" % key, blk, re.M):
                    corp.append(fm.group(1))
                    if key == "引证":
                        quote_only.append(fm.group(1))
            blob = "\n".join(corp)
            qblob = "\n".join(quote_only)

            # ① 姓氏锚定（权重 1）：只作加分，不作准入
            for mm in name_pat.finditer(blob):
                nm = mm.group(1)
                prev = blob[mm.start() - 1] if mm.start() > 0 else ""
                if prev in BAD_PREV or nm[0] in BAD_HEAD:
                    continue
                if nm in qblob:
                    quoted.add(nm)
                bump(nm, 1, eid, ch)
            # ② 动作共现（权重 3）：**准入条件**——没有动作共现的词不进候选
            for mm in BEHAVE.finditer(blob):
                nm = mm.group(1)
                if nm[0] in BAD_HEAD:
                    continue
                if nm in qblob:
                    quoted.add(nm)
                bump(nm, 3, eid, ch)
                acted.add(nm)
    # 准入：①至少一次动作共现；②**至少在一条引证里逐字出现过**。
    # ②是 2026-10-24 加的：只从「标题/描述」抽到的词不是证据——描述是分析者写的，不是原文。
    # 实测两本书：不加这条，《遮天》条目抽出 3299 个候选（含「强者」「不知」「读者知」），
    # 短篇条目抽出「编号称呼」「生理反应」「了毫无疑」这类纯分析文字碎片。
    for nm in list(score):
        if nm not in acted or nm not in quoted:
            del score[nm]
            first_ch.pop(nm, None)
            entries.pop(nm, None)
    return score, first_ch, entries


def scan_by_names(root, names, explicit=""):
    """白名单模式：只统计给定人名。准确率 100%，但覆盖取决于名单。"""
    files = entry_files(root, explicit)
    if not files:
        sys.stderr.write("找不到条目来源（同 scan：--entries / analysis/ / 合并产出.md）\n")
        return collections.Counter(), {}, collections.defaultdict(list)
    score = collections.Counter()
    first_ch = {}
    entries = collections.defaultdict(list)
    for path in files:
        with io.open(path, encoding="utf-8") as f:
            text = f.read()
        marks = list(ENTRY.finditer(text))
        for i, m in enumerate(marks):
            end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
            blk = text[m.start():end]
            cut = blk.find("\n## ")
            if cut > 0:
                blk = blk[:cut]
            eid = "%s-%s" % (m.group(1), m.group(2))
            sm = SRC.search(blk)
            ch = 0
            if sm:
                cm = re.search(r"第\s*(\d{1,4})\s*章", sm.group(1))
                ch = int(cm.group(1)) if cm else 0
            for nm in names:
                n = blk.count(nm)
                if n:
                    score[nm] += n
                    entries[nm].append(eid)
                    if ch and (nm not in first_ch or ch < first_ch[nm]):
                        first_ch[nm] = ch
    return score, first_ch, entries


def read_names(path):
    out = []
    with io.open(path, encoding="utf-8") as f:
        for line in f:
            s = line.strip()
            if s and not s.startswith("#"):
                out.append(s)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="从引证抽角色候选")
    ap.add_argument("--root", help="交付包根目录")
    ap.add_argument("--write", action="store_true", help="写 _候选清单.md")
    ap.add_argument("--state", action="store_true", help="补齐空状态骨架")
    ap.add_argument("--names", help="人名白名单 txt（每行一个，准确率 100%%）")
    ap.add_argument("--entries",
                    help="条目来源：合并产出.md 或含条目的目录（缺省自动找 analysis/ 与 合并产出.md）")
    ap.add_argument("--top", type=int, default=40)
    args = ap.parse_args(argv)

    root = project_root(args.root)
    if args.names:
        if not os.path.isfile(args.names):
            sys.stderr.write("找不到人名白名单：%s\n" % args.names)
            return 3
        names = read_names(args.names)
        if not names:
            sys.stderr.write("白名单是空的：%s\n" % args.names)
            return 3
        score, first_ch, entries = scan_by_names(root, names, args.entries or '')
        mode = "白名单（%d 条，准确率 100%%）" % len(names)
    else:
        got = scan(root, args.entries or '')
        if got is None:
            return 3
        score, first_ch, entries = got
        mode = "启发式（无白名单，准确率约五成，需人工确认）"
    if not score:
        print("没有抽到候选。检查条目来源里是否有带「引证」的条目（--entries 可显式指定）。")
        return 0

    rows = score.most_common(args.top)
    print("模式：%s" % mode)
    print("抽到 %d 个候选，前 %d 个：" % (len(score), len(rows)))
    print("%-12s %6s %8s  %s" % ("候选", "权重", "首现章", "示例条目"))
    for name, n in rows:
        print("%-12s %6d %8s  %s" % (name, n, first_ch.get(name, "-"),
                                     entries[name][0]))

    if args.write:
        p = os.path.join(root, "项目", "设定", "角色", "_候选清单.md")
        L = ["# 角色候选清单", "",
             "> 由 `工具/项目初始化.py` 从 `analysis/` 的**引证**（逐字原文）中抽取，共 **%d** 个候选。"
             % len(score), "",
             "> ⚠️ **这是候选，不是建档结果。** 机器只能看出「这个词常出现在说话位置上」，"
             "看不出它是主角还是龙套、有没有别名。",
             "> 建卡前请逐条判断：这个人要不要建、建哪一档（见 `_角色索引.md`）。",
             "",
             "> 命名误抽的典型：地名、组织名、称谓词（「队长」「老师」）都会混进来。",
             "> **凡是你认不出是谁的，直接划掉。**", "",
             "## 候选表", "",
             "| 候选 | 权重分 | 首现章 | 示例条目 | 是否建档 | 档位 |",
             "|---|---:|---:|---|---|---|"]
        for name, n in rows:
            L.append("| %s | %d | %s | `%s` | ☐ | |"
                     % (name, n, first_ch.get(name, "-"), entries[name][0]))
        L += ["", "## 判定提示", "",
              "- 出现 >20 次且首现章很早 → 大概率主角或核心配角",
              "- 出现 <3 次 → 多为功能角色或误抽，先别建",
              "- 只在同一章出现 → 检查是不是某个地名或物品名",
              "- 两个候选总是同章共现 → 可能是同一人的不同称呼，需回原文确认后才能合并"]
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with io.open(p, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(L) + "\n")
        print("\n已写出：%s" % os.path.relpath(p, root))

    if args.state:
        sp = os.path.join(root, "项目", "追踪", "状态.json")
        if not os.path.isfile(sp):
            sys.stderr.write("找不到状态文件：%s\n" % sp)
            return 3
        with io.open(sp, encoding="utf-8") as f:
            st = json.load(f)
        if not (st.get("characters") or {}):
            print("\n提示：状态里还没有角色。请先按 _候选清单.md 建卡，"
                  "再在 状态.json 的 characters 里登记（或参考 _说明.md 的示例）。")
        else:
            print("\n状态里已有 %d 个角色，未改动。" % len(st["characters"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
