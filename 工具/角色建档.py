#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""角色建档：把一个角色的全部证据聚合到一张卡上。

解决的问题：
  手工翻 `analysis/` 的 1879 条找「林七夜出现过哪些地方」，一次要半小时。
  本脚本把这批证据一次性摊到卡上，人只需写「解读」那几段。

**它不写档案。** 档案里的判断（性格、执念、弧光）必须人写——机器写出来的
"性格：外冷内热" 是形容词，不是证据。

用法：
  python 工具/角色建档.py --name 林七夜
  python 工具/角色建档.py --all --names 项目/设定/角色/_人名种子.md
  python 工具/角色建档.py --all --names ... --force    # 覆盖已有卡（默认跳过）

退出码：0 正常；3 输入不合法
"""
from __future__ import annotations

import argparse
import collections
import io
import os
import re
import sys

CJK = re.compile(r"[\u4e00-\u9fff]")
ENTRY = re.compile(r"^### (\S+?)-(\d{3,4}) · (.+?)\s*$", re.M)
SRC = re.compile(r"^- Sources:\s*(.+)$", re.M)
FIELD = re.compile(r"^- ([^：:\n]{1,20})[：:]\s*(.*)$")

MAX_PER_GROUP = 6
MAX_TOTAL = 36


def project_root(arg):
    if arg:
        return os.path.abspath(arg)
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.dirname(here)


def load_entries(root):
    """返回 [{eid, title, group, chapter, quote, desc, file}]"""
    adir = os.path.join(root, "analysis")
    # analysis/ 是**蒸馏期**目录：交付包里本来就不带它。
    # 买家侧跑 --name 时会走到这里，旧代码直接 os.listdir 抛 FileNotFoundError（未捕获，10 行堆栈）。
    # 改成：没有证据库就生成「空档卡」，把「证据要回原文核」写在卡里，而不是崩掉。
    if not os.path.isdir(adir):
        sys.stderr.write("没有 %s（蒸馏期目录，交付包不带）——本次不聚合证据，只生成空档卡。\n" % adir)
        sys.stderr.write("  用法不变：卡里「依据一览」为空，判断与引证要自己回原文补。\n")
        return []
    out = []
    for fn in sorted(os.listdir(adir)):
        if not fn.endswith(".md"):
            continue
        with io.open(os.path.join(adir, fn), encoding="utf-8") as f:
            text = f.read()
        marks = list(ENTRY.finditer(text))
        for i, m in enumerate(marks):
            end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
            blk = text[m.start():end]
            cut = blk.find("\n## ")
            if cut > 0:
                blk = blk[:cut]
            d = {}
            for line in blk.split("\n")[1:]:
                fm = FIELD.match(line)
                if fm:
                    d[fm.group(1).strip()] = fm.group(2).strip()
            ch = 0
            if "Sources" in d:
                cm = re.search(r"第\s*(\d{1,4})\s*章", d["Sources"])
                ch = int(cm.group(1)) if cm else 0
            out.append({
                "eid": "%s-%s" % (m.group(1), m.group(2)),
                "title": m.group(3).strip(),
                "group": d.get("归入受控组", "未归组"),
                "chapter": ch,
                "quote": d.get("引证", ""),
                "desc": d.get("描述", ""),
                "file": fn,
                "raw": blk,
            })
    return out


def build_card(name, entries, others):
    hits = [e for e in entries if name in e["raw"]]
    if not hits:
        return None

    by_group = collections.defaultdict(list)
    for e in hits:
        by_group[e["group"]].append(e)
    for g in by_group:
        by_group[g].sort(key=lambda x: x["chapter"] or 10 ** 6)

    # ---- 语域线索：含引号且出现名字的句子
    voices = []
    for e in hits:
        q = e["quote"]
        if not q or name not in q:
            continue
        for mm in re.finditer(r"[“\"「]([^”\"」]{2,40})[”\"」]", q):
            v = mm.group(1).strip()
            # 只有「像台词」的才留：含标点（说明是句子），或长度 ≥6。
            # 否则会把「星夜舞者」「无端之因」这类技能名当成他说的话。
            if re.search(r"[，。？！、…—]", v) or len(CJK.findall(v)) >= 6:
                voices.append((v, e["eid"]))
    seen = set()
    v_uniq = []
    for v, eid in voices:
        if v in seen:
            continue
        seen.add(v)
        v_uniq.append((v, eid))

    # ---- 关系候选：同一条目里还出现了谁
    rel = collections.Counter()
    rel_ev = {}
    for e in hits:
        for o in others:
            if o != name and o in e["raw"]:
                rel[o] += 1
                rel_ev.setdefault(o, e["eid"])

    # ---- 首次出场
    chs = [e["chapter"] for e in hits if e["chapter"]]
    first = min(chs) if chs else 0

    L = []
    L.append("# %s" % name)
    L.append("")
    L.append("> **骨架卡**：由 `工具/角色建档.py` 聚合证据生成。")
    L.append("> 下面「依据一览」是逐条可回源的证据；**档案正文必须你自己写**——")
    L.append("> 机器只会堆形容词，而卡片要的是能演出来的东西。")
    L.append("")
    L.append("## 一、定位")
    L.append("")
    L.append("| 项 | 值 |")
    L.append("|---|---|")
    L.append("| 档位 | ☐ 主角　☐ 反派　☐ 核心配角　☐ 功能角色（按 `_角色索引.md` 五档判） |")
    L.append("| 首次出场 | %s |" % ("第 %04d 章" % first if first else "未定位"))
    L.append("| 证据条数 | %d 条（跨 %d 个受控组） |" % (len(hits), len(by_group)))
    L.append("")
    L.append("## 二、档案（**待写**，200–500 字）")
    L.append("")
    L.append("> 写这六项，写不出的留「原文未明确」，不要编：")
    L.append("> 身份背景（1–2 句）→ 核心经历（3–5 句，按时序）→ 性格特质（1–2 句，**从行为归纳**）")
    L.append("> → 能力特长 → 人际关系 → 成长轨迹")
    L.append("")
    L.append("（待写）")
    L.append("")
    L.append("## 三、语域（自动抽取的引语，**选 2–3 条最像他的**）")
    L.append("")
    if v_uniq:
        L.append("| # | 他/别人说的话 | 出处 |")
        L.append("|---|---|---|")
        for i, (v, eid) in enumerate(v_uniq[:12], 1):
            L.append("| %d | %s | `%s` |" % (i, v.replace("|", "｜"), eid))
        L.append("")
        L.append("> 从上面挑：**自称**（他怎么称呼自己）、**口头禅**（会重复的那句）、**语气底色**（冷/懒/横）。")
    else:
        L.append("（本包引证里没有他的直接引语——语域需从正文另行观察）")
    L.append("")
    L.append("| 项 | 内容 |")
    L.append("|---|---|")
    L.append("| 自称 | 待填 |")
    L.append("| 口头禅 | 待填 |")
    L.append("| 语气底色 | 待填 |")
    L.append("")
    L.append("## 四、关系候选（同条目共现，**需回原文确认**）")
    L.append("")
    if rel:
        L.append("| 对方 | 共现条目数 | 示例条目 | 关系待填 |")
        L.append("|---|---:|---|---|")
        for o, n in rel.most_common(10):
            L.append("| %s | %d | `%s` | |" % (o, n, rel_ev[o]))
        L.append("")
        L.append("> 共现**不等于**有关系：可能只是同一场戏里各干各的。")
        L.append("> 确认后写进 `关系.md`，**每个方向一行**。")
    else:
        L.append("（无明显共现对象）")
    L.append("")
    L.append("## 五、依据一览（按受控组）")
    L.append("")
    total = 0
    for g in sorted(by_group, key=lambda x: -len(by_group[x])):
        group = by_group[g]
        L.append("### %s（%d 条）" % (g, len(group)))
        L.append("")
        L.append("| 条目 | 章 | 标题 | 引证 |")
        L.append("|---|---:|---|---|")
        for e in group[:MAX_PER_GROUP]:
            total += 1
            q = (e["quote"] or e["desc"] or "")[:46].replace("|", "｜")
            L.append("| `%s` | %s | %s | %s |"
                     % (e["eid"], e["chapter"] or "-", e["title"][:22], q))
        if len(group) > MAX_PER_GROUP:
            L.append("")
            L.append("> 另有 %d 条未列出。查全部：`grep -n \"%s\" analysis/%s`"
                     % (len(group) - MAX_PER_GROUP, name, group[0]["file"]))
        L.append("")
        if total >= MAX_TOTAL:
            L.append("> （已达展示上限 %d 条，其余组略）" % MAX_TOTAL)
            break
    L.append("---")
    L.append("")
    L.append("## 六、写卡自检")
    L.append("")
    L.append("- [ ] 档位定了吗？（拿不准就归低一级）")
    L.append("- [ ] 语域三栏填了吗？至少填出「自称」")
    L.append("- [ ] 档案里有没有出现纯形容词（「他很聪明」）？有就换成行为")
    L.append("- [ ] 关系写进 `关系.md` 了吗？每个方向各一行")
    L.append("- [ ] 证据不足的地方标「原文未明确」了吗？")
    return "\n".join(L) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description="按角色聚合证据，生成骨架卡")
    ap.add_argument("--name", help="单个角色名")
    ap.add_argument("--all", action="store_true", help="处理种子表里全部人名")
    ap.add_argument("--names", help="人名种子文件（--all 时必填）")
    ap.add_argument("--root")
    ap.add_argument("--force", action="store_true", help="覆盖已有卡")
    args = ap.parse_args(argv)

    root = project_root(args.root)
    names = []
    if args.all:
        if not args.names or not os.path.isfile(args.names):
            sys.stderr.write("--all 需要 --names 指向人名种子文件\n")
            return 3
        with io.open(args.names, encoding="utf-8") as f:
            names = [l.strip() for l in f if l.strip() and not l.startswith("#")]
    elif args.name:
        names = [args.name]
    else:
        sys.stderr.write("需要 --name 或 --all\n")
        return 3

    entries = load_entries(root)
    others = names[:]
    outdir = os.path.join(root, "项目", "设定", "角色")
    os.makedirs(outdir, exist_ok=True)

    made, skipped, empty = 0, 0, []
    for nm in names:
        card = build_card(nm, entries, others)
        if card is None:
            empty.append(nm)
            continue
        p = os.path.join(outdir, "%s.md" % nm)
        if os.path.isfile(p) and not args.force:
            skipped += 1
            continue
        with io.open(p, "w", encoding="utf-8", newline="\n") as f:
            f.write(card)
        made += 1

    print("生成 %d 张骨架卡 · 跳过 %d 张（已存在，加 --force 覆盖）" % (made, skipped))
    if empty:
        print("无证据、未生成：%s" % "、".join(empty))
    print("\n下一步：逐张补「档案」与「语域」，档位打勾，关系确认后写进 关系.md。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
