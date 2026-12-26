#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
盲测三选一.py —— 人类读者闸门的出题器与统计器

为什么需要它
    写后闸门（文风审计 22 项 + 篇幅四量 + 防抄写）能证明「参数在带内」，
    **证明不了「读起来像」**。本包实测反例：第002章第一代 19 项全 PASS，仍被判定
    「不像辰东」。唯一能开口说「像」的证据，是让真人在不知道顺序的情况下挑。

它做什么
    --build   生成 N 组三选一题目（每组三份正文，匿名打乱），外加给受试者的说明与答卷模板
    --tally   读回答卷 CSV，按臂统计命中率并判定是否达标

三臂是哪三份
    原文   从该书 原文锚点/ 里随机取**中段**连续原文（不用开篇章——开篇章对全书指纹
           的偏离极大，拿它当原文臂会让原文自己看起来最不像）
    带包   本包按自身参数写的原创稿
    无包   同一题目、**不给本包**、由同一个模型写的稿。**必须由你提供**（--arm3）：
           这一臂不能用工具现造，否则「不给包」就不成立，测试失去意义。

达标线（写在 SKILL.md 里，此处同源）
    带包臂命中率 **≥40%**，且比无包臂 **领先 ≥15 个百分点**。
    三臂随机猜的期望是 33.3%，所以 40% 只略高于运气——这条线是**下限**，不是好成绩。

用法
    python 工具/盲测三选一.py --build --anchors 作品/作品-01/原文锚点/ \\
        --draft 03-原创示例/ --arm3 <不给包写的稿目录或文件> --out 盲测/ --items 5 --seed 20261022

    python 工具/盲测三选一.py --tally 盲测/答卷.csv --answer 盲测/答案.json
"""

import argparse
import csv
import glob
import io
import json
import os
import random
import re
import sys

CJK = re.compile(r"[\u4e00-\u9fff]")
WIN_MIN, WIN_MAX = 280, 420          # 每份稿子的目标字数（300–400 汉字，够看语感、又不至于读累）
PASS_RATE = 0.40                     # 带包臂命中率下限
PASS_MARGIN = 0.15                   # 相对无包臂的领先幅度下限


def nchar(s):
    return len(CJK.findall(s))


def read_paras(path):
    """读正文，丢掉标题/引用/表格行，返回段落列表。"""
    t = io.open(path, encoding="utf-8", errors="replace").read()
    out = []
    for line in t.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or s.startswith(">") or s.startswith("|") or s.startswith("```"):
            continue
        out.append(s.lstrip("\u3000 "))
    return out


def pick_window(paras, rng, lo_frac=0.25, hi_frac=0.85):
    """从段落中段取一个 280–420 字的连续窗口。

    刻意避开开头（开篇章/开场段对全书文风的偏离最大，见 SKILL.md 2026-10-19 晚的实测）
    与结尾（章末常常是刻意的留白，句长分布异常）。
    """
    n = len(paras)
    if n < 3:
        return None
    lo = int(n * lo_frac)
    hi = max(lo + 1, int(n * hi_frac))
    starts = list(range(lo, hi))
    rng.shuffle(starts)
    for st in starts:
        buf, tot = [], 0
        for p in paras[st:]:
            buf.append(p)
            tot += nchar(p)
            if tot >= WIN_MIN:
                break
        if WIN_MIN <= tot <= WIN_MAX + 120:
            return "\n".join("\u3000\u3000" + b for b in buf)
    return None


SKIP_NAME = ("README", "报告", "说明", "写法", "清单", "索引", "复盘", "指南", "局限")


def collect(dir_or_file):
    """收正文文件。目录里混着报告/README 是常态，按文件名剔掉——
    它们的段落会被当成正文臂，受试者一眼就看出「这不是小说」。"""
    if os.path.isdir(dir_or_file):
        fs = sorted(glob.glob(os.path.join(dir_or_file, "*.md")))
    else:
        fs = [dir_or_file]
    return [f for f in fs if os.path.isfile(f)
            and not any(k in os.path.basename(f) for k in SKIP_NAME)]


def build(a):
    rng = random.Random(a.seed)
    arms = {
        "原文": collect(a.anchors) if os.path.isdir(a.anchors) else collect(a.anchors),
        "带包": collect(a.draft),
        "无包": collect(a.arm3),
    }
    for k, v in arms.items():
        if not v:
            raise SystemExit("臂「%s」没有可用文件：%s" % (k, {"原文": a.anchors, "带包": a.draft, "无包": a.arm3}[k]))

    os.makedirs(a.out, exist_ok=True)
    answer = {}
    made = 0
    for i in range(1, a.items + 1):
        picks = {}
        for arm, files in arms.items():
            f = files[(i - 1) % len(files)]
            w = pick_window(read_paras(f), rng)
            if w is None:
                break
            picks[arm] = (os.path.basename(f), w)
        if len(picks) < 3:
            print("第 %d 组凑不齐三臂，跳过（检查文件长度是否 ≥3 段）" % i)
            continue

        labels = ["A", "B", "C"]
        rng.shuffle(labels)
        order = dict(zip(labels, picks.keys()))
        answer["第%d组" % i] = {lab: arm for lab, arm in order.items()}

        lines = ["# 第 %d 组" % i, ""]
        for lab in labels:
            lines += ["## %s" % lab, "", picks[order[lab]][1], ""]
        io.open(os.path.join(a.out, "第%d组.md" % i), "w", encoding="utf-8", newline="\n").write("\n".join(lines))
        made += 1

    io.open(os.path.join(a.out, "答案.json"), "w", encoding="utf-8", newline="\n").write(
        json.dumps(answer, ensure_ascii=False, indent=2))

    # 答卷模板
    with io.open(os.path.join(a.out, "答卷.csv"), "w", encoding="utf-8", newline="\n") as f:
        wr = csv.writer(f)
        wr.writerow(["读者", "组", "最像该作家的一份", "备注"])
        for r in range(1, a.readers + 1):
            for i in range(1, made + 1):
                wr.writerow(["读者%d" % r, "第%d组" % i, "", ""])

    io.open(os.path.join(a.out, "说明.md"), "w", encoding="utf-8", newline="\n").write(
        "# 盲测说明（给受试者看，不要给他们看 `答案.json`）\n\n"
        "下面有 %d 组文本，每组三段，都是同一个故事类型的片段。\n\n"
        "**每组里只有一段是这位作家本人写的，其余两段是别人仿写的。**\n"
        "请每组选出一段，你认为**最像这位作家亲笔**的那一段。\n\n"
        "要求：\n"
        "1. 凭语感判断，不要查资料、不要互相讨论；\n"
        "2. 每组必须选一个，不允许「都差不多」；\n"
        "3. 如果实在选不出，选最不别扭的那一份，并在备注里写「蒙的」。\n\n"
        "把答案填进 `答卷.csv`（组号 + A/B/C）。\n\n"
        "> 说明：三份文本的**字数与题材**已对齐，长度差异不作为判断依据。\n"
        "> 但**人称、专名、标点习惯没有做统一**（原文臂保留原作真实人名，仿写臂一般不含真名）。\n"
        "> 请只按**语感**判断，不要因为「出现了熟悉的人名」或「用了某一种引号」就选它——\n"
        "> 那不是文风，是线索。若你发现自己是靠这类线索在选，请在备注里注明。\n" % made)

    print("已生成 %d 组 → %s" % (made, a.out))
    print("  题目：第1组.md … 第%d组.md" % made)
    print("  说明：说明.md（发给受试者）")
    print("  答卷：答卷.csv（%d 位读者 × %d 组）" % (a.readers, made))
    print("  答案：答案.json（**不要给受试者**）")
    print("")
    print("找 ≥3 位读过该作家的人，各自独立填一份答卷，然后：")
    print("  python 工具/盲测三选一.py --tally %s/答卷.csv --answer %s/答案.json"
          % (a.out, a.out))


def tally(a):
    ans = json.load(io.open(a.answer, encoding="utf-8"))
    rows = list(csv.DictReader(io.open(a.tally_path, encoding="utf-8-sig")))
    if not rows:
        raise SystemExit("答卷为空")

    # 口径：每行是「一位读者判一组」，三臂在每组各出现一次，
    # 所以每臂的**机会数 = 有效行数 ÷ 3**，命中率 = 被选次数 ÷ 机会数。
    # （第一版把「被选次数」当成机会数，导致只有原文臂有命中、另两臂恒 0。）
    chosen = {"原文": 0, "带包": 0, "无包": 0}
    valid = 0
    readers = set()
    for r in rows:
        g = (r.get("组") or "").strip()
        pick = (r.get("最像该作家的一份") or "").strip().upper()
        if g not in ans or pick not in ans[g]:
            continue
        valid += 1
        readers.add((r.get("读者") or "").strip())
        chosen[ans[g][pick]] += 1
    if not valid:
        raise SystemExit("答卷里没有有效选项（检查组号与 A/B/C 写法）")

    opp = valid / 3.0
    print("有效作答 %d 条 / %d 位读者 / %d 组（每臂机会数 %.0f）"
          % (valid, len(readers), len(ans), opp))
    print("%-6s %6s %6s %8s" % ("臂", "被选", "机会", "命中率"))
    rate = {}
    for k in ("原文", "带包", "无包"):
        rate[k] = chosen[k] / opp if opp else 0.0
        print("%-6s %6d %6.0f %7.1f%%" % (k, chosen[k], opp, rate[k] * 100))

    m = rate["带包"] - rate["无包"]
    print("")
    print("带包 %.1f%% vs 无包 %.1f%%，领先 %.1f 个百分点（三臂随机期望 33.3%%）"
          % (rate["带包"] * 100, rate["无包"] * 100, m * 100))

    ok_rate = rate["带包"] >= PASS_RATE
    ok_margin = m >= PASS_MARGIN
    if ok_rate and ok_margin:
        print("判定：PASS —— 可以声称「像该作者」。")
    else:
        why = []
        if not ok_rate:
            why.append("带包命中率 %.1f%% 低于下限 %.0f%%" % (rate["带包"] * 100, PASS_RATE * 100))
        if not ok_margin:
            why.append("领先幅度 %.1f 个百分点，低于下限 %.0f" % (m * 100, PASS_MARGIN * 100))
        print("判定：FAIL —— " + "；".join(why) + "。不得写成「像该作者」。")
    print("")
    print("> 读者数少于 3 人时，结论只能当参考：%d 位读者、%d 组的情况下，"
          "一次误判就能让命中率跳 20 个百分点以上。" % (len(readers), len(ans)))


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="人类读者闸门：三选一盲测出题与统计")
    ap.add_argument("--build", action="store_true", help="生成题目")
    ap.add_argument("--anchors", default="", help="原文锚点目录（原文臂）")
    ap.add_argument("--draft", default="", help="本包示例稿目录或文件（带包臂）")
    ap.add_argument("--arm3", default="", help="不给包写的那份稿（无包臂，**必须由你提供**）")
    ap.add_argument("--out", default="盲测", help="输出目录")
    ap.add_argument("--items", type=int, default=5, help="组数（默认 5）")
    ap.add_argument("--readers", type=int, default=3, help="预计读者数（生成答卷行数）")
    ap.add_argument("--seed", type=int, default=20261022, help="打乱顺序的种子，可复现")
    ap.add_argument("--tally", dest="tally_path", default="", help="回答卷 CSV")
    ap.add_argument("--answer", default="", help="答案.json")
    a = ap.parse_args()

    if a.tally_path:
        if not a.answer:
            raise SystemExit("--tally 需要同时给 --answer 答案.json")
        tally(a)
    elif a.build:
        if not (a.anchors and a.draft):
            raise SystemExit("--build 需要 --anchors 与 --draft")
        if not a.arm3:
            raise SystemExit(
                "缺 --arm3（无包臂）。这一臂**不能由本工具生成**：\n"
                "  做法：拿同一道写文题目，用同一个模型、**不给本包**写一遍，存成 .md 再传进来。\n"
                "  理由：没有「不给包」这一臂，就只能证明「像不像原文」，证明不了「是不是包起的作用」。")
        build(a)
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
